"""Private customer conversion. All commercial inputs remain server-owned."""
import hashlib
import hmac
import json
import re
from unicodedata import category as unicode_category, name as unicode_name
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from smtplib import SMTPException
from urllib.parse import urlencode, urlsplit

from django import forms
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import validate_email
from django.db import transaction
from django.http import FileResponse, Http404, QueryDict
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import Quote, CustomerBookingLink, CustomerBookingSettings
from .localization import presentation_for, translate_text
from .child_seat_details import child_seat_age


def config():
    return CustomerBookingSettings.objects.order_by('pk').first()


def baseline(quote):
    fields = ('customer_id', 'language', 'pickup_datetime', 'return_datetime', 'pickup_city', 'return_city', 'pickup_service',
              'return_service', 'pickup_address', 'return_address', 'driver_count', 'driver_requirements',
              'extra_requests', 'cross_border_requested', 'rental_country', 'sub_agent_id', 'local_rental_branch_id')
    data = {field: getattr(quote, field) for field in fields}
    data['options'] = list(quote.options.filter(is_included=True).order_by('pk').values(
        'pk', 'supplier_id', 'vehicle_group_id', 'total_price_gross', 'currency', 'deposit_amount',
        'deposit_currency', 'manual_adjustment_label', 'manual_adjustment_amount', 'calculation_snapshot'))
    data['terms'] = list(quote.document_blocks.order_by('pk').values('block_key', 'title', 'content', 'is_enabled'))
    return hashlib.sha256(json.dumps(data, cls=DjangoJSONEncoder, sort_keys=True).encode()).hexdigest()


def secret(link):
    return hmac.new(settings.SECRET_KEY.encode(), f'customer-booking:{link.pk}'.encode(), hashlib.sha256).hexdigest()


def prepare_offer(quote, options, *, presentation=None):
    """Called in the authorised offer preview, never from a public GET."""
    cfg = config()
    if not cfg or not cfg.enabled or not cfg.owner_email or not cfg.wording.get(quote.language):
        return None
    base = urlsplit(cfg.public_base_url)
    if (base.scheme != 'https' or not base.netloc or base.query or base.fragment
            or base.username or base.password or base.path not in ('', '/')):
        return None
    with transaction.atomic():
        quote = Quote.objects.select_for_update().get(pk=quote.pk)
        link = CustomerBookingLink.objects.filter(quote=quote).order_by('-created_at').first()
        if link and (link.revoked or link.booking_id):
            return None
        current = baseline(quote)
        if link and (link.baseline != current or link.token_digest != hashlib.sha256(secret(link).encode()).hexdigest()):
            link.revoked = True
            link.save(update_fields=['revoked'])
            link = None
        if link is None:
            link = CustomerBookingLink(quote=quote, baseline=current,
                expires_at=quote.valid_until or timezone.now() + timedelta(days=quote.validity_days))
            link.token_digest = hashlib.sha256(secret(link).encode()).hexdigest()
            link.save()
        if link.revoked or link.baseline != baseline(quote) or link.expires_at <= timezone.now():
            return None
    for option in options:
        option.customer_booking_url = cfg.public_base_url.rstrip('/') + reverse(
            'quotes:customer_booking', args=[secret(link), option.pk])
    return cfg.wording[quote.language]


class DetailsForm(forms.Form):
    def __init__(self, *args, quote, labels, operator_review=False, website_copy=None,
                 include_email=False, driver_limit=None, priced_drivers=False, **kwargs):
        self.quote, self.labels = quote, labels
        self.operator_review = operator_review
        self.priced_drivers = priced_drivers and not operator_review
        self.driver_mismatch = False
        super().__init__(*args, **kwargs)
        initial = {'phone': quote.customer.phone_1, 'address': quote.customer.address,
                   'pickup_address': quote.pickup_address, 'return_address': quote.return_address}
        placeholders = {value.strip().casefold() for value in labels.get('address_placeholders', [])}
        for side in ('pickup_address', 'return_address'):
            if initial[side].strip().casefold() in placeholders:
                initial[side] = ''
        if include_email:
            self.fields['email'] = forms.EmailField(label=website_copy['fields']['customer_email'], max_length=254,
                help_text=website_copy['booking_email_help'],
                widget=forms.EmailInput(attrs={'autocomplete': 'email', 'dir': 'ltr'}))
        allow_no_flight = bool(website_copy and quote.pickup_service == 'AIRPORT')
        no_flight = False
        if allow_no_flight:
            flag = forms.BooleanField(label=website_copy['no_flight'], required=False, help_text=website_copy['no_flight_hint'],
                widget=forms.CheckboxInput(attrs={'data-no-flight': ''}))
            self.fields['no_flight'] = flag
            no_flight = flag.to_python(self.data.get('no_flight')) if self.is_bound else False
        for name in ('phone', 'address', 'flight', 'pickup_address', 'return_address'):
            required = name == 'phone' or (
                name == 'flight' and quote.pickup_service == 'AIRPORT') or (
                name == 'pickup_address' and quote.pickup_service == 'ADDRESS') or (
                name == 'return_address' and quote.return_service == 'ADDRESS')
            if required or name == 'address':
                skipped_flight = name == 'flight' and no_flight
                self.fields[name] = forms.CharField(label=labels[name],
                    required=required and not (name == 'flight' and allow_no_flight),
                    disabled=skipped_flight, max_length=250, initial=initial.get(name, ''))
                if name == 'flight' and allow_no_flight:
                    self.fields[name].widget.attrs.update({'data-flight-number': '', 'dir': 'ltr'})
        self.fields['phone'].widget.input_type = 'tel'
        self.fields['phone'].widget.attrs.update(dir='ltr', autocomplete='tel')
        maximum = min(max(quote.driver_count, 3), 20)
        if driver_limit is not None and not operator_review:
            maximum = min(max(quote.driver_count, driver_limit), 20)
        if self.priced_drivers:
            maximum = min(quote.driver_count, 20)
            self.use_priced_drivers(maximum)
        self.driver_count_hint = website_copy.get('booking_driver_hint') if website_copy else ''
        self.fields['driver_count'] = forms.TypedChoiceField(label=labels['driver_count'], coerce=int,
            choices=[(i, i) for i in range(1, maximum + 1)], initial=quote.driver_count,
            widget=forms.Select(attrs={'data-driver-count': ''}))
        if not operator_review:
            from .website_quote_pilot import pilot_copy
            hebrew = getattr(quote, 'language', '') == 'Hebrew'
            self.counter_copy = website_copy or pilot_copy()['he' if hebrew else 'en']
            language_hint = 'באנגלית' if hebrew else 'in English'
            self.label_suffix = ''
            # Keep the same server-side choice limits as the operator's select.
            self.fields['driver_count'].widget = forms.NumberInput(attrs={
                'data-driver-count': '', 'min': 1, 'max': maximum, 'inputmode': 'numeric',
                'aria-describedby': 'driver-count-hint',
            })
        try:
            count = int(self.data.get('driver_count', quote.driver_count)) if self.is_bound else quote.driver_count
        except (ValueError, TypeError):
            count = quote.driver_count
        self.selected_count = min(max(count, 1), maximum)
        if self.is_bound and 'driver_count' not in self.data:
            self.data = self.data.copy()
            self.data['driver_count'] = str(quote.driver_count)
        for index in range(1, maximum + 1):
            active = index <= self.selected_count
            name = ' '.join(filter(None, [quote.customer.first_name, quote.customer.last_name])) if index == 1 else ''
            self.fields[f'driver_{index}_name'] = forms.CharField(label=f'{index}. {labels["name"]}',
                max_length=100 if include_email and index == 1 else 200, initial=name,
                required=active, disabled=not active, widget=forms.TextInput(attrs={'data-driver-name': '', 'dir': 'ltr'}))
            rows = (quote.driver_requirements or {}).get('drivers', [])
            known = rows[index - 1] if index <= len(rows) else {}
            try:
                legacy_count = int(quote.extra_requests.get('YOUNG_DRIVER', 0) or 0)
            except (TypeError, ValueError):
                legacy_count = int(bool(quote.extra_requests.get('YOUNG_DRIVER')))
            if not rows and quote.driver_requirements.get('exception'):
                legacy_count = max(legacy_count, 1)
            initial_marked = bool(known) or index <= legacy_count
            flag = f'driver_{index}_young'
            initial_marked = self.initial.get(flag, initial_marked)
            self.fields[flag] = forms.BooleanField(label=labels.get('driver_exception', labels['profile_error']),
                required=False, disabled=not active, initial=initial_marked, widget=forms.CheckboxInput(attrs={'data-driver-exception': ''}))
            marked = active and (self.fields[flag].to_python(self.data.get(flag)) if self.is_bound else initial_marked)
            self.fields[f'driver_{index}_age'] = forms.IntegerField(label=labels['age'], min_value=18, max_value=100,
                required=marked, disabled=not marked, initial=known.get('age'))
            self.fields[f'driver_{index}_license_months'] = forms.IntegerField(label=labels['months'], min_value=0, max_value=1019,
                required=marked, disabled=not marked, initial=known.get('license_months'))
        if not operator_review:
            self.fields['consent'] = forms.BooleanField(label=labels['consent'])
            self.fields['review_message'] = forms.CharField(label=labels['review_message'], required=False, max_length=2000,
                widget=forms.Textarea(attrs={'rows': 3}))
        try:
            self.seat_count = max(0, int(quote.extra_requests.get('CHILD_SEAT', 0) or 0))
        except (ValueError, TypeError):
            self.seat_count = 0
        self.seat_groups = []
        for index in range(1, min(self.seat_count, 10) + 1):
            prefix = f'child_seat_{index}_'
            self.fields[prefix+'age_years'] = forms.DecimalField(label=labels['seat_age_years'], required=False,
                min_value=0, max_value=18, max_digits=4, decimal_places=2)
            for suffix in ('height', 'weight'):
                self.fields[prefix+suffix] = forms.DecimalField(label=labels['seat_'+suffix],
                    min_value=Decimal('0.1'), max_value=300, max_digits=5, decimal_places=1, required=False)
            self.fields[prefix+'type_number'] = forms.CharField(label=labels['seat_type'], max_length=100, required=False)
            for suffix in ('age_years', 'height', 'weight', 'type_number'):
                self.fields[prefix+suffix].widget.attrs['data-seat-detail'] = ''
            # A form opened before the update may still submit the old months field.
            if self.is_bound and self.data.get(prefix+'age_months') not in (None, ''):
                self.fields[prefix+'age_months'] = forms.IntegerField(label=labels['seat_age_months'],
                    min_value=0, max_value=216, required=False,
                    widget=forms.HiddenInput(attrs={'data-seat-detail': ''}))
        for field in self.fields.values():
            for code in ('required', 'invalid', 'min_value', 'max_value', 'max_length'):
                field.error_messages[code] = labels['invalid']
        for index in range(1, maximum + 1):
            self.fields[f'driver_{index}_name'].error_messages['required'] = labels['latin_error']
        for key, field in self.fields.items():
            if not operator_review and language_hint in field.label:
                title = field.label.replace(f'({language_hint})', '').replace(f' {language_hint}', '').rstrip(' ,')
                field.label = format_html('{} <strong class="booking-language">{}</strong>', title, language_hint)
            if key.startswith('child_seat_'):
                continue  # These fields share one group requirement, not four separate requirements.
            conditional = key.endswith(('_age', '_license_months'))
            required = field.required or key.endswith('_name')
            if key == 'flight' and allow_no_flight:
                marker = website_copy['flight_requirement']
            else:
                marker = labels.get('field_conditional' if conditional else 'field_required' if required else 'field_optional', '')
            if marker and key != 'no_flight':
                field.label = format_html('{} ({})' if operator_review else
                                          '{} <span class="booking-requirement">{}</span>', field.label, marker)
            if key == 'address':
                field.help_text = labels.get('home_address_hint', '')
            elif key in ('pickup_address', 'return_address'):
                field.help_text = labels.get('handover_address_hint', '')
            if field.help_text:
                field.widget.attrs['aria-describedby'] = f'id_{key}_helptext'
        for index in range(1, min(self.seat_count, 10) + 1):
            self.seat_groups.append({'index': index, 'error': '', 'fields': [self[f'child_seat_{index}_{suffix}']
                for suffix in ('age_years', 'height', 'weight', 'type_number')],
                'legacy_age': self[f'child_seat_{index}_age_months'] if f'child_seat_{index}_age_months' in self.fields else None})
        self.contact_fields = [self[key] for key in ('email', 'phone', 'address', 'flight', 'pickup_address', 'return_address')
                               if key in self.fields]
        self.driver_groups = [{'index': i, 'active': i <= self.selected_count, 'name': self[f'driver_{i}_name'], 'flag': self[f'driver_{i}_young'],
            'age': self[f'driver_{i}_age'], 'months': self[f'driver_{i}_license_months'],
            'marked': bool(self[f'driver_{i}_young'].value())} for i in range(1,maximum+1)]

    def use_priced_drivers(self, count):
        # Only the signed selection or the stored offer supplies eligibility data.
        # Keep the original driver indices, including standard drivers between younger ones.
        if not self.is_bound:
            return
        self.data = self.data.copy()
        values = {'driver_count': str(count)}
        for i in range(1, count + 1):
            prefix = f'driver_{i}_'
            marked = self.initial.get(prefix + 'young')
            values[prefix + 'young'] = 'on' if marked else ''
            for key in ('age', 'license_months'):
                value = self.initial.get(prefix + key) if marked else None
                values[prefix + key] = '' if value is None else str(value)
        for key, value in values.items():
            if key in self.data and str(self.data[key]) != value:
                self.driver_mismatch = True
            self.data[key] = value

    def clean_phone(self):
        phone = ''.join(
            character for character in self.cleaned_data['phone']
            if not character.isspace() and character not in '().−'
            and unicode_category(character) not in ('Cf', 'Pd')
        )
        # A leading plus can end up at the end when copied from right-to-left text.
        if phone.endswith('+'):
            phone = '+' + phone[:-1]
        digits = phone.removeprefix('+')
        if not digits.isdecimal() or len(digits) < 7 or len(phone) > 30:
            raise forms.ValidationError(self.labels['phone_error'])
        return phone

    def clean(self):
        data = super().clean()
        if self.driver_mismatch:
            self.add_error(None, self.counter_copy['driver_reprice'])
        for seat in self.seat_groups:
            fields = seat['fields'] + ([seat['legacy_age']] if seat['legacy_age'] is not None else [])
            if (all(data.get(field.name) in (None, '') for field in fields)
                    and not any(field.name in self._errors for field in fields)):
                seat['error'] = self.labels['seat_required']
                self.add_error(None, f'{self.labels["seat"]} {seat["index"]}: {seat["error"]}')
        if data.get('review_message', '').strip() and self.data.get('action') not in ('review', 'manual'):
            self.add_error('review_message', self.labels['use_review'])
        for name, value in list(data.items()):
            if name.startswith('child_seat_') and name.endswith('_type_number') and not value.isascii():
                self.add_error(name, self.labels['seat_type_error'])
            if name.endswith('_name') and value:
                parts = value.replace('’', "'").split()
                if len(parts) < 2 or not all(re.fullmatch(r"[A-Za-z]+(?:['-][A-Za-z]+)*", part) for part in parts):
                    self.add_error(name, self.labels['latin_error'])
                else:
                    data[name] = ' '.join(parts)
        if data.get('no_flight'):
            data['flight'] = ''
        elif ('flight' in data
              and not re.fullmatch(r'[A-Za-z0-9]{2,3}\s?\d{1,5}', data['flight'])):
            self.add_error('flight', self.labels['flight_error'])
        placeholders = {value.strip().casefold() for value in self.labels.get('address_placeholders', [])}
        for side in ('pickup_address', 'return_address'):
            address = data.get(side, '')
            if address.strip().casefold() in placeholders:
                self.add_error(side, self.labels['address_error'])
            elif self.operator_review and any(char.isalpha() and 'LATIN' not in unicode_name(char, '') for char in address):
                self.add_error(side, _('Укажите адрес латиницей. Польские буквы допустимы.'))
        from config.driver_eligibility import validate_driver_profile
        known_rows = (self.quote.driver_requirements or {}).get('drivers', [])
        try:
            known_count = int(self.quote.extra_requests.get('YOUNG_DRIVER', 0) or 0)
        except (TypeError, ValueError):
            known_count = int(bool(self.quote.extra_requests.get('YOUNG_DRIVER')))
        known_count = max(len(known_rows), known_count, int(bool(self.quote.driver_requirements.get('exception'))))
        count = data.get('driver_count', self.quote.driver_count)
        marked_count = sum(bool(data.get(f'driver_{i}_young')) for i in range(1, count + 1))
        if marked_count < known_count:
            raise forms.ValidationError(self.labels['invalid'])
        for index in range(1, count + 1):
            if not data.get(f'driver_{index}_young'):
                data[f'driver_{index}_age'] = data[f'driver_{index}_license_months'] = None
                continue
            age, months = data.get(f'driver_{index}_age'), data.get(f'driver_{index}_license_months')
            if age is not None and months is not None:
                try:
                    validate_driver_profile(age, months)
                except ValueError:
                    self.add_error(f'driver_{index}_license_months', self.labels['profile_error'])
        return data


def matches_offer_price(option, result):
    return (result['total'] == option.total_price_gross and result['currency'] == option.currency
            and result['deposit_amount'] is not None and result['deposit_amount'] == option.deposit_amount
            and result.get('deposit_currency', option.deposit_currency) == option.deposit_currency)


def validated_calculation(option, details, *, require_offer_price=True):
    from .views import _quote_form_initial
    from bookings.quote_conversion import BookingFromOfferForm, calculate
    quote = option.quote
    supplier = option.supplier
    for index in range(1, details['driver_count'] + 1):
        if not details.get(f'driver_{index}_young'):
            # The unchecked declaration establishes only the standard profile.
            # Stricter or missing supplier limits need the operator's review.
            if (supplier.minimum_driver_age is None or supplier.minimum_license_months is None
                    or supplier.minimum_driver_age > 24 or supplier.minimum_license_months > 12):
                raise forms.ValidationError('Driver requirements need review', code='driver_review')
            continue
        if (supplier.minimum_driver_age is None or supplier.minimum_license_months is None
                or details[f'driver_{index}_age'] < supplier.minimum_driver_age
                or details[f'driver_{index}_license_months'] < supplier.minimum_license_months):
            raise forms.ValidationError('Driver requirements need review', code='driver_review')
    try:
        seat_count = max(0, int(quote.extra_requests.get('CHILD_SEAT', 0) or 0))
    except (ValueError, TypeError):
        raise forms.ValidationError('Child seat quantity needs review', code='seat_review')
    if seat_count > 10:
        raise forms.ValidationError('Child seat quantity needs review', code='seat_review')
    raw = _quote_form_initial(quote)
    raw.update(vehicle_group=option.vehicle_group_id, driver_detail_mode='conditional',
        full_name=details['driver_1_name'], phone_1=details['phone'],
        address=details['address'], flight_number=details.get('flight', ''),
        manual_adjustment_label=option.manual_adjustment_label,
        manual_adjustment_amount=option.manual_adjustment_amount or '')
    raw.update({k: v for k, v in details.items() if (k == 'driver_count' or
        any(k.startswith(f'driver_{i}_') for i in range(1, details['driver_count'] + 1)))
        or k in ('pickup_address', 'return_address')})
    from config.driver_fees import YOUNG_DRIVER_CODES
    raw['extra_choices'] = [code for code in raw['extra_choices'] if code not in YOUNG_DRIVER_CODES]
    for index in range(1, seat_count + 1):
        prefix = f'child_seat_{index}_'
        age = child_seat_age(details, prefix)
        if not age and all(details.get(prefix+suffix) in (None, '') for suffix in ('height', 'weight', 'type_number')):
            raise forms.ValidationError('Child seat details need review', code='seat_review')
        raw[prefix+'age'] = age
        for suffix in ('height', 'weight', 'type_number'):
            value = details.get(prefix+suffix)
            raw[prefix+suffix] = '' if value in (None, '') else str(value)
    # Do not let the public request alter prices, dates, services, agents or quantities.
    bound = QueryDict(mutable=True)
    for key, value in raw.items():
        if isinstance(value, list):
            bound.setlist(key, [str(item) for item in value])
        elif isinstance(value, dict):
            bound[key] = json.dumps(value)
        elif isinstance(value, bool):
            bound[key] = 'on' if value else ''
        else:
            bound[key] = '' if value is None else str(value)
    form = BookingFromOfferForm(bound, initial=raw)
    if not form.is_valid():
        raise forms.ValidationError('Internal booking validation failed')
    try:
        result = calculate(option, form.cleaned_data)
    except forms.ValidationError as error:
        raise forms.ValidationError('Calculated conditions need review', code='calculation_review') from error
    if require_offer_price and not matches_offer_price(option, result):
        raise forms.ValidationError('Offer price or deposit needs manual review', code='price_review')
    return form.cleaned_data, result


def blocking_reason(link, option, *, operator_review=False):
    """One eligibility check for both the form and the locked submission."""
    q = link.quote
    now = timezone.now()
    if link.state == CustomerBookingLink.DISMISSED or (link.state == CustomerBookingLink.OWNER_REVIEW and not operator_review):
        return 'manual_review'
    if link.revoked or q.status in ('CANCELLED', 'CLOSED', 'REJECTED'):
        return 'unavailable'
    if link.expires_at <= now or (q.valid_until is not None and q.valid_until <= now) or q.pickup_datetime <= now:
        return 'expired'
    if baseline(q) != link.baseline:
        return 'changed'
    if q.local_rental_branch_id:
        return 'local_review'
    if not option.vehicle_group.is_active or option.supplier.status != 'ACTIVE' or option.supplier_id != option.vehicle_group.supplier_id:
        return 'unavailable'
    if not 1 <= q.driver_count <= 20:
        return 'driver_review'
    if option.calculation_snapshot.get('requires_manual_booking', False):
        return 'manual_review'
    if q.created_by_user_id is None:
        from .models import WebsiteQuoteSubmission
        if not WebsiteQuoteSubmission.objects.filter(quote=q, public_at__isnull=False, has_prices=True).exists():
            return 'manual_review'
    # Cross-border stays fixed to the saved offer. The shared booking calculator
    # checks its tariff/conditions; the public payload cannot toggle it.
    return ''


def allowed(link, option):
    return not blocking_reason(link, option)


def send_reserved(booking, delivery, cfg, *, operator_review=False):
    """Never retry an uncertain SMTP outcome automatically."""
    from bookings.customer_submission_email import send_submission_receipt
    from bookings.models import Booking, BookingHistoryEvent
    from bookings.supplier_format import new_booking_html
    from config.email_addresses import parse_email_addresses
    try:
        if any(word in settings.MAILERS['default']['BACKEND'] for word in ('console', 'dummy')):
            raise SMTPException('No delivery backend')
        owner_email = [cfg.owner_email] if cfg.owner_email else []
        message = EmailMultiAlternatives(subject=delivery.subject, body=delivery.body,
            to=parse_email_addresses(delivery.recipient), cc=[] if operator_review else owner_email,
            reply_to=owner_email)
        html = new_booking_html(booking, 'NEW', delivery.body)
        if html:
            message.attach_alternative(html, 'text/html')
        if message.send() != 1:
            raise SMTPException('No message accepted')
    except (SMTPException, OSError, ValueError, forms.ValidationError):
        delivery.status = 'FAILED'
        delivery.save(update_fields=['status'])
        CustomerBookingLink.objects.filter(booking=booking).update(state='REVIEW')
        return
    with transaction.atomic():
        delivery.status, delivery.sent_at = 'SENT', timezone.now()
        delivery.save(update_fields=['status', 'sent_at'])
        Booking.objects.filter(pk=booking.pk, status=Booking.Status.DRAFT).update(
            status=Booking.Status.WAITING_CONFIRMATION, updated_at=timezone.now())
        CustomerBookingLink.objects.filter(booking=booking).update(state='SENT')
        description = 'Operator sent customer review request to supplier' if operator_review else 'Customer request sent directly to supplier'
        booking.log_history(BookingHistoryEvent.EventType.NOTE, description,
            changes={'delivery_id': delivery.pk, 'cc': '' if operator_review else cfg.owner_email})
        transaction.on_commit(lambda: send_submission_receipt(booking, delivery, cfg), robust=True)


def saved_price_rows(option, labels, *, presentation=None):
    """Display saved customer amounts only when they reconcile with the offer."""
    snapshot = option.calculation_snapshot or {}
    try:
        base = Decimal(str(snapshot['base'])) + Decimal(str(snapshot.get('subagent_adjustment', 0)))
        rows = [(labels.get('rental_price', ''), base)]
        for line in snapshot.get('lines', []):
            rows.append((translate_text(line['name'], presentation or {}), Decimal(str(line['price']))))
        if sum((amount for _, amount in rows[1:]), Decimal(0)) != Decimal(str(snapshot['extras_total'])):
            return []
        if option.manual_adjustment_amount:
            rows.append((option.manual_adjustment_label or labels.get('price_adjustment', ''), option.manual_adjustment_amount))
        if any(not amount.is_finite() for _, amount in rows) or sum((amount for _, amount in rows), Decimal(0)) != option.total_price_gross:
            return []
        return [{'label': label, 'amount': format(amount, '.2f')} for label, amount in rows]
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return []


def owner_review(link, option, cfg, labels, form):
    """Save the request for the operator and optionally notify by email."""
    if not form.is_valid():
        raise forms.ValidationError(labels['invalid'])
    with transaction.atomic():
        quote = Quote.objects.select_for_update().get(pk=link.quote_id)
        locked = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
        if locked.booking_id or quote.bookings.exists() or locked.state in CustomerBookingLink.REVIEW_STATES:
            return
        values = {key: ('on' if value else '') if isinstance(value, bool) else
                  ('' if value is None else str(value))
                  for key, value in form.cleaned_data.items() if key != 'consent' and not form.fields[key].disabled}
        values['driver_count'] = str(form.selected_count)
        from .models import WebsiteQuoteSubmission
        public = WebsiteQuoteSubmission.objects.filter(quote=quote, public_at__isnull=False).update(requested_review=True)
        notify = cfg.email_owner_on_review or public
        values['_review_delivery'] = 'SENDING' if notify else 'SKIPPED'
        values['_option_id'] = option.pk
        locked.draft_data, locked.state = values, CustomerBookingLink.OWNER_REVIEW
        locked.save(update_fields=['draft_data', 'state'])
    if not notify:
        return
    review_url = cfg.public_base_url.rstrip('/') + reverse('quotes:customer_review', args=[link.pk])
    pickup = timezone.localtime(quote.pickup_datetime)
    returned = timezone.localtime(quote.return_datetime)
    lines = [f'{quote.quote_number} · {option.supplier_name_snapshot} · {option.customer_vehicle_name}',
             f'{pickup:%d.%m.%Y %H:%M} — {returned:%d.%m.%Y %H:%M}',
             f'{labels["total"]}: {option.total_price_gross} {option.currency}', '', review_url]
    state = 'FAILED'
    try:
        validate_email(cfg.owner_email)
        if getattr(settings, 'WORK_MAIL_MODE', 'live') != 'live':
            raise SMTPException('Owner notification disabled by mail mode')
        if any(word in settings.MAILERS['default']['BACKEND'] for word in ('console', 'dummy')):
            raise SMTPException('No delivery backend')
        message = EmailMultiAlternatives(subject=f'Customer review request {quote.quote_number}',
            body='\n'.join(lines), to=[cfg.owner_email])
        if message.send() == 1:
            state = 'SENT'
    except (SMTPException, OSError, ValueError, forms.ValidationError):
        pass
    # Preserve a draft the operator may already have linked to a booking.
    with transaction.atomic():
        locked = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
        locked.draft_data = {**locked.draft_data, '_review_delivery': state}
        locked.save(update_fields=['draft_data'])


def reserve_customer_request(link, option_id, cfg, details):
    """Store and reserve one supplier request before contacting the mail server."""
    from bookings.models import Booking
    from bookings.quote_conversion import create_draft, review_snapshot
    from bookings.message_content import booking_price_error
    from bookings.supplier_format import render_supplier_booking
    from bookings.supplier_delivery import reserve_supplier_delivery
    validate_email(cfg.owner_email)
    # Lock in the same order as the operator flow.
    with transaction.atomic():
        quote = Quote.objects.select_for_update().get(pk=link.quote_id)
        link = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
        link.quote = quote
        list(quote.options.select_for_update().values_list('pk', flat=True))
        list(quote.document_blocks.select_for_update().values_list('pk', flat=True))
        option = quote.options.select_related('quote__customer', 'vehicle_group__supplier', 'supplier').get(pk=option_id)
        if link.booking_id:
            return None, None
        reason = blocking_reason(link, option)
        if reason or Booking.all_objects.filter(source_quote=quote).exists():
            raise forms.ValidationError('Existing order or changed quote', code=reason or 'manual_review')
        from config.email_addresses import validate_email_addresses
        validate_email_addresses(option.supplier.booking_email)
        if not option.supplier.booking_email.strip():
            raise forms.ValidationError('No supplier recipient')
        data, result = validated_calculation(option, details)
        snapshot = review_snapshot(option, data, result)
        snapshot['conversion_nonce'] = str(link.pk)
        snapshot['customer_submission'] = True
        booking = create_draft(option, data, result, snapshot, quote.created_by_user)
        extras = list(booking.extras.all())
        body = render_supplier_booking(booking, kind='NEW', extras=extras)
        if booking_price_error(booking, extras=extras, body=body):
            raise forms.ValidationError('Supplier message price mismatch')
        delivery, blocked = reserve_supplier_delivery(booking, quote.created_by_user, str(link.pk), {
            'recipient': option.supplier.booking_email,
            'subject': f'Car rental booking request {booking.booking_number} - {booking.customer_name_snapshot}', 'body': body})
        if blocked:
            raise forms.ValidationError('Delivery blocked')
        booking.log_history('NOTE', 'Customer submitted booking request',
            changes={'customer_submission': True, 'delivery_id': delivery.pk, 'cc': cfg.owner_email})
        link.booking, link.state, link.draft_data = booking, 'SENDING', {}
        link.save(update_fields=['booking', 'state', 'draft_data'])
        quote.status = Quote.Status.ACCEPTED
        quote.save(update_fields=['status', 'updated_at'])
    return booking, delivery


def booking_seat_guide(form, option):
    if form.seat_groups:
        from .email_tools import seat_guides_for_suppliers
        company = option.supplier
        guides = seat_guides_for_suppliers([(company.supplier_code, company.supplier_name)])
        return next((guide for guide in guides if guide['path'].is_file()), None)


@never_cache
@require_http_methods(['GET', 'POST'])
def customer_booking(request, token, option_id):
    cfg = config()
    if not cfg or not cfg.enabled or not re.fullmatch(r'[0-9a-f]{64}', token):
        raise Http404
    link = CustomerBookingLink.objects.select_related('quote__customer').filter(
        token_digest=hashlib.sha256(token.encode()).hexdigest()).first()
    if not link or link.revoked or not hmac.compare_digest(token, secret(link)):
        raise Http404
    quote = link.quote
    labels = cfg.wording.get(quote.language)
    if not labels:
        raise Http404
    option = quote.options.filter(pk=option_id, is_included=True).select_related('vehicle_group__supplier', 'supplier').first()
    if not option:
        raise Http404
    form = DetailsForm(request.POST if request.method == 'POST' else None, quote=quote, labels=labels,
                       **website_booking_form_options(option, quote))
    guide = booking_seat_guide(form, option)
    if request.method == 'GET' and request.GET.get('guide') == 'child-seat':
        # Resolve the supplier from this authenticated option, never from a URL parameter.
        if not guide or not allowed(link, option) or link.booking_id or quote.bookings.exists():
            raise Http404
        response = FileResponse(guide['path'].open('rb'), content_type='application/pdf', filename=guide['filename'])
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        response['Referrer-Policy'] = 'no-referrer'
        return response
    status = ''
    blocked_reason = labels['blocked']
    if link.booking_id:
        status = 'sent' if link.state == 'SENT' else 'pending'
    elif quote.bookings.exists():
        status = 'pending'
    elif link.state == CustomerBookingLink.OWNER_REVIEW:
        status = 'owner_review'
    elif link.state == CustomerBookingLink.DISMISSED:
        status = 'owner_review_dismissed'
    elif request.method == 'POST' and request.POST.get('action') == 'review' and form.is_valid():
        owner_review(link, option, cfg, labels, form)
        return redirect(request.path)
    elif not allowed(link, option):
        status = 'blocked'
        blocked_reason = labels.get('blocked_' + blocking_reason(link, option), labels['blocked'])
    elif request.method == 'POST' and request.POST.get('action') == 'manual':
        # An explicit save for manual help, never an implicit GET side effect.
        with transaction.atomic():
            Quote.objects.select_for_update().get(pk=quote.pk)
            locked = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
            if not locked.booking_id:
                locked.draft_data = {key: form.data.get(key, '')[:250] for key in form.fields if key != 'consent'}
                locked.draft_data['driver_count'] = str(form.selected_count)
                locked.save(update_fields=['draft_data'])
        status = 'manual_saved'
    elif request.method == 'POST' and form.is_valid():
        try:
            booking, delivery = reserve_customer_request(link, option_id, cfg, form.cleaned_data)
            if delivery:
                send_reserved(booking, delivery, cfg)
            return redirect(request.path)
        except forms.ValidationError as error:
            blocked_reason = labels.get('blocked_' + (getattr(error, 'code', '') or ''), labels['blocked'])
            # The client explicitly submitted these details. Retain them for
            # the operator rather than requiring the same data again by email.
            with transaction.atomic():
                Quote.objects.select_for_update().get(pk=quote.pk)
                saved = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
                if not saved.booking_id:
                    saved.draft_data = {
                        key: '' if value is None else str(value)[:250]
                        for key, value in form.cleaned_data.items() if key != 'consent'
                    }
                    saved.save(update_fields=['draft_data'])
            status = 'blocked'
    elif request.method == 'POST':
        status = 'invalid'
    mailto = 'mailto:' + cfg.owner_email + '?' + urlencode({'subject': quote.quote_number})
    manual = request.path + '?mode=email#manual-contact'
    website = website_booking_display(request, option)
    response = render(request, 'quotes/customer_booking.html', {'labels': labels, 'form': form,
        'quote': quote, 'option': option, 'status': status, 'manual': manual,
        'blocked_reason': blocked_reason, 'price_rows': saved_price_rows(option, labels, presentation=presentation_for(quote.language)),
        'contact_mode': request.GET.get('mode') == 'email' or status == 'manual_saved',
        'contact_email': cfg.owner_email, 'mailto': mailto, 'return_url': request.path,
        'pickup_service_label': labels.get('locations', {}).get(quote.pickup_service, quote.pickup_service),
        'return_service_label': labels.get('locations', {}).get(quote.return_service, quote.return_service),
        'pickup_address_display': display_handover_address(quote.pickup_address, labels),
        'return_address_display': display_handover_address(quote.return_address, labels),
        'website': website, 'seat_guide': guide,
        'rtl': quote.language == 'Hebrew', 'booking': link.booking if link.booking_id else None})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'same-origin'
    response['Content-Security-Policy'] = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    return response


def website_booking_display(request, option):
    presentation = option.calculation_snapshot.get('website_presentation')
    if not presentation:
        return None
    from .website_quote_checkout import RETURN_SESSION_KEY
    from .website_quote_pilot import pilot_copy, trip_details

    quote = option.quote
    lang = 'he' if quote.language == 'Hebrew' else 'en'
    wording = pilot_copy()[lang]
    data = {field: getattr(quote, field) for field in ('pickup_city', 'return_city', 'pickup_service', 'return_service')}
    if quote.pickup_service not in wording['services'] or quote.return_service not in wording['services']:
        return None
    overview = trip_details(quote, data, wording)
    back_url = ''
    entry = request.session.get(RETURN_SESSION_KEY, {}).get(str(quote.pk))
    if entry and entry.get('public'):
        back_url = f'{reverse("quotes:website_quote")}?resume={quote.pk}#results'
    elif entry and request.user.is_staff:
        back_url = f'{reverse("quotes:website_quote_pilot")}?resume={quote.pk}#results'
    return {'copy': wording, 'title': option.customer_vehicle_name, 'overview': overview, 'back_url': back_url}


def website_booking_form_options(option, quote):
    presentation = option.calculation_snapshot.get('website_presentation')
    if not presentation:
        return {}
    from .website_quote_pilot import pilot_copy
    lang = 'he' if quote.language == 'Hebrew' else 'en'
    return {'website_copy': pilot_copy()[lang], 'initial': presentation.get('driver_fields', {}),
            'priced_drivers': presentation.get('priced_drivers', False),
            'driver_limit': presentation.get('passengers')}


def display_handover_address(value, labels):
    placeholders = {text.strip().casefold() for text in labels.get('address_placeholders', [])}
    return '' if value.strip().casefold() in placeholders else value


@never_cache
def csrf_failure(request, reason=''):
    """Show a safe, explicit retry form; never process a rejected submission."""
    from django.views.csrf import csrf_failure as default_failure
    match = getattr(request, 'resolver_match', None)
    if not match or match.url_name != 'customer_booking':
        return default_failure(request, reason=reason)
    cfg = config()
    token = match.kwargs.get('token', '')
    if not cfg or not cfg.enabled or not re.fullmatch(r'[0-9a-f]{64}', token):
        return default_failure(request, reason=reason)
    link = CustomerBookingLink.objects.select_related('quote__customer').filter(
        token_digest=hashlib.sha256(token.encode()).hexdigest(), revoked=False).first()
    if not link or not hmac.compare_digest(token, secret(link)):
        return default_failure(request, reason=reason)
    q = link.quote
    labels = cfg.wording.get(q.language)
    option = q.options.filter(pk=match.kwargs.get('option_id'), is_included=True).first()
    if not labels or not option:
        return default_failure(request, reason=reason)
    # Binding only renders the submitted values with escaping. It neither
    # creates an order nor invokes the public POST handler.
    form = DetailsForm(request.POST, quote=q, labels=labels, **website_booking_form_options(option, q))
    status = ('sent' if link.state == 'SENT' else 'pending') if link.booking_id else 'csrf_error'
    response = render(request, 'quotes/customer_booking.html', {'labels': labels, 'form': form,
        'quote': q, 'option': option, 'status': status, 'contact_mode': False,
        'price_rows': saved_price_rows(option, labels, presentation=presentation_for(q.language)),
        'manual': request.path + '?mode=email#manual-contact', 'rtl': q.language == 'Hebrew',
        'pickup_service_label': labels.get('locations', {}).get(q.pickup_service, q.pickup_service),
        'return_service_label': labels.get('locations', {}).get(q.return_service, q.return_service),
        'pickup_address_display': display_handover_address(q.pickup_address, labels),
        'return_address_display': display_handover_address(q.return_address, labels),
        'website': website_booking_display(request, option),
        'seat_guide': booking_seat_guide(form, option),
        'booking': link.booking if link.booking_id else None}, status=403)
    response['Referrer-Policy'] = 'same-origin'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Content-Security-Policy'] = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    return response

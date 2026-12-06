"""Private customer conversion. All commercial inputs remain server-owned."""
import hashlib
import hmac
import json
import re
from datetime import timedelta
from smtplib import SMTPException
from urllib.parse import urlencode, urlsplit

from django import forms
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import validate_email
from django.db import transaction
from django.http import Http404, QueryDict
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import Quote, CustomerBookingLink, CustomerBookingSettings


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
        Quote.objects.select_for_update().get(pk=quote.pk)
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
    def __init__(self, *args, quote, labels, **kwargs):
        self.quote, self.labels = quote, labels
        super().__init__(*args, **kwargs)
        initial = {'phone': quote.customer.phone_1, 'address': quote.customer.address,
                   'pickup_address': quote.pickup_address, 'return_address': quote.return_address}
        placeholders = {value.strip().casefold() for value in labels.get('address_placeholders', [])}
        for side in ('pickup_address', 'return_address'):
            if initial[side].strip().casefold() in placeholders:
                initial[side] = ''
        for name in ('phone', 'address', 'postcode', 'flight', 'pickup_address', 'return_address'):
            required = name in ('phone', 'address', 'postcode') or (
                name == 'flight' and quote.pickup_service == 'AIRPORT') or (
                name == 'pickup_address' and quote.pickup_service == 'ADDRESS') or (
                name == 'return_address' and quote.return_service == 'ADDRESS')
            if required:
                self.fields[name] = forms.CharField(label=labels[name], required=True, max_length=250,
                    initial=initial.get(name, ''))
        for index in range(1, min(quote.driver_count, 20) + 1):
            name = ' '.join(filter(None, [quote.customer.first_name, quote.customer.last_name])) if index == 1 else ''
            self.fields[f'driver_{index}_name'] = forms.CharField(label=f'{index}. {labels["name"]}', max_length=200, initial=name)
            self.fields[f'driver_{index}_age'] = forms.IntegerField(label=f'{index}. {labels["age"]}', min_value=18, max_value=100)
            self.fields[f'driver_{index}_license_months'] = forms.IntegerField(label=f'{index}. {labels["months"]}', min_value=0, max_value=1019)
        self.fields['consent'] = forms.BooleanField(label=labels['consent'])
        for field in self.fields.values():
            for code in ('required', 'invalid', 'min_value', 'max_value', 'max_length'):
                field.error_messages[code] = labels['invalid']

    def clean(self):
        data = super().clean()
        for name, value in list(data.items()):
            if name.endswith('_name') or name == 'address':
                if not value.isascii() or (name.endswith('_name') and not re.fullmatch(r"[A-Za-z][A-Za-z '\-]+ [A-Za-z][A-Za-z '\-]*", value)):
                    self.add_error(name, self.labels['latin_error'])
        if 'phone' in data and not re.fullmatch(r'\+\d[\d ()-]{6,28}', data['phone']):
            self.add_error('phone', self.labels['phone_error'])
        if 'flight' in data and not re.fullmatch(r'[A-Za-z0-9]{2,3}\s?\d{1,5}', data['flight']):
            self.add_error('flight', self.labels['flight_error'])
        placeholders = {value.strip().casefold() for value in self.labels.get('address_placeholders', [])}
        for side in ('pickup_address', 'return_address'):
            if data.get(side, '').strip().casefold() in placeholders:
                self.add_error(side, self.labels['address_error'])
        from config.driver_eligibility import validate_driver_profile
        for index in range(1, min(self.quote.driver_count, 20) + 1):
            age, months = data.get(f'driver_{index}_age'), data.get(f'driver_{index}_license_months')
            if age is not None and months is not None:
                try:
                    validate_driver_profile(age, months)
                except ValueError:
                    self.add_error(f'driver_{index}_license_months', self.labels['profile_error'])
        return data


def validated_calculation(option, details):
    from .views import _quote_form_initial
    from bookings.quote_conversion import BookingFromOfferForm, calculate
    quote = option.quote
    supplier = option.supplier
    for index in range(1, quote.driver_count + 1):
        if (supplier.minimum_driver_age is None or supplier.minimum_license_months is None
                or details[f'driver_{index}_age'] < supplier.minimum_driver_age
                or details[f'driver_{index}_license_months'] < supplier.minimum_license_months):
            raise forms.ValidationError('Driver requirements need review')
    if quote.extra_requests.get('CHILD_SEAT'):
        # Seat type/age/height require the operator's seat guidance flow.
        # Never dispatch a request with missing safety-seat details.
        raise forms.ValidationError('Child seat details need review')
    raw = _quote_form_initial(quote)
    raw.update(vehicle_group=option.vehicle_group_id, driver_detail_mode='all',
        full_name=details['driver_1_name'], phone_1=details['phone'],
        address=details['address'] + ', ' + details['postcode'], flight_number=details.get('flight', ''),
        manual_adjustment_label=option.manual_adjustment_label,
        manual_adjustment_amount=option.manual_adjustment_amount or '')
    raw.update({k: v for k, v in details.items() if k.startswith('driver_') or k in ('pickup_address', 'return_address')})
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
    result = calculate(option, form.cleaned_data)
    if (result['total'] != option.total_price_gross or result['currency'] != option.currency
            or result['deposit_amount'] is None or result['deposit_amount'] != option.deposit_amount
            or result.get('deposit_currency', option.deposit_currency) != option.deposit_currency):
        raise forms.ValidationError('Offer price or deposit needs manual review')
    return form.cleaned_data, result


def allowed(link, option):
    q = link.quote
    return (not link.revoked and link.expires_at > timezone.now() and baseline(q) == link.baseline
        and (q.valid_until is None or q.valid_until > timezone.now()) and q.pickup_datetime > timezone.now()
        and q.status not in ('CANCELLED', 'CLOSED', 'REJECTED') and not q.local_rental_branch_id
        and option.vehicle_group.is_active and option.supplier.status == 'ACTIVE'
        and not q.cross_border_requested
        and 1 <= q.driver_count <= 20 and option.supplier_id == option.vehicle_group.supplier_id
        and not option.calculation_snapshot.get('requires_manual_booking', False)
        and q.created_by_user_id is not None)


def send_reserved(booking, delivery, cfg):
    """Never retry an uncertain SMTP outcome automatically."""
    from bookings.models import Booking, BookingHistoryEvent
    from bookings.supplier_format import new_booking_html
    from config.email_addresses import parse_email_addresses
    try:
        if any(word in settings.MAILERS['default']['BACKEND'] for word in ('console', 'dummy')):
            raise SMTPException('No delivery backend')
        message = EmailMultiAlternatives(subject=delivery.subject, body=delivery.body,
            to=parse_email_addresses(delivery.recipient), cc=[cfg.owner_email], reply_to=[cfg.owner_email])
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
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.WAITING_CONFIRMATION)
        CustomerBookingLink.objects.filter(booking=booking).update(state='SENT')
        booking.log_history(BookingHistoryEvent.EventType.NOTE, 'Customer request sent directly to supplier',
            changes={'delivery_id': delivery.pk, 'cc': cfg.owner_email})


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
    form = DetailsForm(request.POST if request.method == 'POST' else None, quote=quote, labels=labels)
    status = ''
    if link.booking_id:
        status = 'sent' if link.state == 'SENT' else 'pending'
    elif quote.bookings.exists():
        status = 'pending'
    elif not allowed(link, option):
        status = 'blocked'
    elif request.method == 'POST' and request.POST.get('action') == 'manual':
        # An explicit save for manual help, never an implicit GET side effect.
        with transaction.atomic():
            Quote.objects.select_for_update().get(pk=quote.pk)
            locked = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
            if not locked.booking_id:
                locked.draft_data = {key: request.POST.get(key, '')[:250] for key in form.fields if key != 'consent'}
                locked.save(update_fields=['draft_data'])
        status = 'manual_saved'
    elif request.method == 'POST' and form.is_valid():
        from bookings.models import Booking
        from bookings.quote_conversion import create_draft, review_snapshot
        from bookings.message_content import booking_price_error
        from bookings.supplier_format import render_supplier_booking
        from bookings.supplier_delivery import reserve_supplier_delivery
        try:
            validate_email(cfg.owner_email)
            # Lock in the same order as the operator flow.
            with transaction.atomic():
                quote = Quote.objects.select_for_update().get(pk=quote.pk)
                link = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
                link.quote = quote
                list(quote.options.select_for_update().values_list('pk', flat=True))
                list(quote.document_blocks.select_for_update().values_list('pk', flat=True))
                option = quote.options.select_related('quote__customer', 'vehicle_group__supplier', 'supplier').get(pk=option_id)
                if link.booking_id:
                    return redirect(request.path)
                if not allowed(link, option) or Booking.all_objects.filter(source_quote=quote).exists():
                    raise forms.ValidationError('Existing order or changed quote')
                from config.email_addresses import validate_email_addresses
                validate_email_addresses(option.supplier.booking_email)
                if not option.supplier.booking_email.strip():
                    raise forms.ValidationError('No supplier recipient')
                data, result = validated_calculation(option, form.cleaned_data)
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
            # Persist the reservation before SMTP so a timeout cannot create duplicates.
            send_reserved(booking, delivery, cfg)
            return redirect(request.path)
        except forms.ValidationError:
            # The client explicitly submitted these details. Retain them for
            # the operator rather than requiring the same data again by email.
            with transaction.atomic():
                Quote.objects.select_for_update().get(pk=quote.pk)
                saved = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
                if not saved.booking_id:
                    saved.draft_data = {key: str(value)[:250] for key, value in form.cleaned_data.items() if key != 'consent'}
                    saved.save(update_fields=['draft_data'])
            status = 'blocked'
    elif request.method == 'POST':
        status = 'invalid'
    mailto = 'mailto:' + cfg.owner_email + '?' + urlencode({'subject': quote.quote_number})
    manual = request.path + '?mode=email#manual-contact'
    response = render(request, 'quotes/customer_booking.html', {'labels': labels, 'form': form,
        'quote': quote, 'option': option, 'status': status, 'manual': manual,
        'contact_mode': request.GET.get('mode') == 'email' or status == 'manual_saved',
        'contact_email': cfg.owner_email, 'mailto': mailto, 'return_url': request.path,
        'rtl': quote.language == 'Hebrew', 'booking': link.booking if link.booking_id else None})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'no-referrer'
    response['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    return response

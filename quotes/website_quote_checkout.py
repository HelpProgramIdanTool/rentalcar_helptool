"""Use the existing offer and booking paths for an explicitly selected price."""

import hashlib
import json
from smtplib import SMTPAuthenticationError, SMTPException, SMTPRecipientsRefused, SMTPSenderRefused
from uuid import uuid4

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect

from customers.models import Customer
from config.work_mail import WorkMailBlocked
from .customer_booking import owner_review, prepare_offer, reserve_customer_request, secret, send_reserved
from .models import CustomerBookingLink, Quote, WebsiteQuoteSubmission
from .offer_options import save_calculated_option
from .price_validation import quote_price_issues
from .services import ensure_quote_document_blocks
from .views import _quote_preview_context, build_quote_email, record_quote_email


SELECTION_SALT = 'quotes.website_quote_pilot.selection'
SELECTION_LIFETIME = 30 * 60
RETURN_SESSION_KEY = 'website_quote_returns'


class QuoteSelectionForm(forms.Form):
    customer_name = forms.CharField(max_length=100)
    customer_email = forms.EmailField(max_length=254)
    selected_options = forms.MultipleChoiceField()

    def __init__(self, *args, wording, results, require_contact=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['selected_options'].choices = [(str(row['group'].pk), row['category_name']) for row in results]
        self.fields['customer_name'].widget.attrs['autocomplete'] = 'name'
        self.fields['customer_email'].widget.attrs.update(autocomplete='email', dir='ltr')
        for name, field in self.fields.items():
            field.label = wording['fields'][name]
            field.error_messages.update(wording['errors'])
            if not require_contact and name != 'selected_options':
                field.required = False
        self.fields['selected_options'].error_messages['required'] = wording[
            'choose_for_email' if require_contact else 'one_for_booking'
        ]
        self.fields['customer_email'].error_messages['invalid'] = wording['invalid_email']


def _price_stamp(option):
    lines = sorted((line['extra'].pk, str(line['price']), str(line.get('quantity', '1')))
                   for line in option['extra_lines'])
    amount = [str(option['total']), option['currency'], str(option['deposit_amount']),
              option['deposit_currency'], option['vehicle_rate'].pk, lines]
    return hashlib.sha256(json.dumps(amount).encode()).hexdigest()


def selection_token(user, lang, trip_data, results, *, calculation=None):
    trip = dict(trip_data)
    for side in ('pickup', 'return'):
        trip[f'{side}_date'] = trip[f'{side}_date'].isoformat()
        trip[f'{side}_time'] = trip[f'{side}_time'].strftime('%H:%M')
    return signing.dumps({
        'calculation': str(calculation or uuid4()), 'user': str(user.pk), 'lang': lang, 'trip': trip,
        'prices': {str(row['group'].pk): _price_stamp(row) for row in results},
    }, salt=SELECTION_SALT, compress=True)


def open_selection(token, user, *, max_age=SELECTION_LIFETIME):
    data = signing.loads(token, salt=SELECTION_SALT, max_age=max_age)
    if data['user'] != str(user.pk):
        raise signing.BadSignature
    return data


def still_current(payload, options):
    return all(payload['prices'].get(str(row['group'].pk)) == _price_stamp(row) for row in options)


def quoted_driver_fields(trip_data):
    if trip_data['driver_profile'] != 'review':
        return {}
    return {f'driver_{index}_{suffix}': trip_data.get(f'driver_{index}_{suffix}')
            for index in range(1, trip_data['driver_count'] + 1) for suffix in ('young', 'age', 'license_months')}


@transaction.atomic
def store_website_offer(payload, user, trip, recipient, options, wording, *, booking=False):
    if user is not None:
        WebsiteQuoteSubmission.objects.get_or_create(pk=payload['calculation'])
    selection = WebsiteQuoteSubmission.objects.select_for_update().get(pk=payload['calculation'])
    if (selection.public_at is not None) != (user is None):
        raise ValidationError(wording['selection_expired'])
    if selection.quote_id:
        quote = selection.quote
        if booking and user is None and selection.email_state == 'SENT':
            choice, = options
            if (quote.created_by_user_id is not None
                    or quote.customer.email.casefold() != recipient['customer_email'].casefold()
                    or not quote.options.filter(vehicle_group=choice['group'], is_included=True,
                        total_price_gross=choice['total'], currency=choice['currency'],
                        deposit_amount=choice['deposit_amount'], deposit_currency=choice['deposit_currency']).exists()):
                raise ValidationError(wording['selection_already_used'])
            return quote
        if (quote.created_by_user_id != (user.pk if user else None)
                or quote.customer.email != recipient['customer_email']
                or quote.customer.first_name != recipient['customer_name']
                or set(quote.options.filter(is_included=True).values_list('vehicle_group_id', flat=True))
                != {option['group'].pk for option in options}):
            raise ValidationError(wording['selection_already_used'])
        return quote

    trip.customer = Customer.objects.create(first_name=recipient['customer_name'], last_name='',
        email=recipient['customer_email'], preferred_language=trip.language)
    trip.created_by_user = user
    trip.pickup_location_text = f'{trip.pickup_city} · {wording["services"][trip.pickup_service]}'
    trip.return_location_text = f'{trip.return_city} · {wording["services"][trip.return_service]}'
    trip.internal_notes = 'Website quote pilot' if user else 'Website self-service'
    luggage = payload['trip'].get('luggage', 0)
    if luggage:
        trip.customer_notes = f'{wording["fields"]["luggage"]} — {luggage}'
    trip.save()
    trip.requested_vehicle_groups.set(option['group'] for option in options)
    trip.requested_vehicle_classes.set({option['comparison'] for option in options})
    trip.requested_suppliers.set({option['supplier'] for option in options})
    for order, option in enumerate(options, start=1):
        title = ' · '.join(filter(None, (
            option['category_name'], wording['hybrid'] if option['hybrid'] else '', option['transmission'],
        )))
        save_calculated_option(trip, option, order, presentation={
            'photo': option['photo'], 'title': title,
            'photo_example': wording['model_example'],
            'driver_fields': quoted_driver_fields(payload['trip']),
            'priced_drivers': True,
            'passengers': payload['trip']['passengers'],
        })
    selection.quote = trip
    selection.save(update_fields=['quote'])
    return trip


def submit_website_booking(request, payload, trip, choice, form, cfg, labels, wording, *, public=False):
    details = form.cleaned_data
    recipient = {'customer_name': details['driver_1_name'], 'customer_email': details['email']}
    quote = store_website_offer(payload, None if public else request.user, trip, recipient, [choice], wording,
                                booking=True)
    option = quote.options.get(vehicle_group=choice['group'], is_included=True)
    link = CustomerBookingLink.objects.filter(quote=quote, revoked=False).first()
    if not link or not (link.booking_id or link.state in CustomerBookingLink.REVIEW_STATES):
        if public and WebsiteQuoteSubmission.objects.filter(quote=quote, email_state='SENT').exists():
            from .customer_booking import blocking_reason
            if not link or blocking_reason(link, option):
                raise ValidationError(wording['booking_unavailable'])
        else:
            ensure_quote_document_blocks(quote)
            if not prepare_offer(quote, [option]):
                raise ValidationError(wording['booking_unavailable'])
            link = CustomerBookingLink.objects.get(quote=quote, revoked=False)
        if request.POST.get('action') == 'review':
            owner_review(link, option, cfg, labels, form)
        else:
            try:
                booking, delivery = reserve_customer_request(link, option.pk, cfg, details)
            except ValidationError as error:
                code = getattr(error, 'code', '')
                raise ValidationError(labels.get(f'blocked_{code}', labels['blocked'])) from error
            if delivery:
                send_reserved(booking, delivery, cfg)
    token = request.POST['selection']
    remember_website_return(request, quote, token, {str(choice['group'].pk)}, public=public)
    return redirect('quotes:customer_booking', token=secret(link), option_id=option.pk)


def send_website_offer(quote, user):
    with transaction.atomic():
        submission = WebsiteQuoteSubmission.objects.select_for_update().get(quote=quote)
        if submission.email_state == 'SENT' or quote.email_deliveries.exists():
            return 'sent'
        if submission.email_state == 'SENDING':
            return 'pending'
        if quote.status != Quote.Status.DRAFT or quote_price_issues(quote):
            return 'unavailable'
        context = _quote_preview_context(quote, is_email=True)
        if not context['customer_booking'] or not all(
            getattr(option, 'customer_booking_url', '') for option in context['options']
        ):
            return 'unavailable'
        try:
            message, html, attachments = build_quote_email(quote, quote.customer.email, context)
        except OSError:
            return 'failed'
        submission.email_state = 'SENDING'
        submission.save(update_fields=['email_state'])

    try:
        if message.send(fail_silently=False) != 1:
            raise SMTPRecipientsRefused({})
    except (WorkMailBlocked, SMTPAuthenticationError, SMTPRecipientsRefused, SMTPSenderRefused):
        WebsiteQuoteSubmission.objects.filter(pk=submission.pk).update(email_state='')
        return 'failed'
    except (SMTPException, OSError):
        # A lost SMTP response can mean the email was accepted. Do not retry automatically.
        return 'pending'

    with transaction.atomic():
        quote = Quote.objects.select_for_update().get(pk=quote.pk)
        record_quote_email(quote, user, quote.customer.email, message.subject, html, attachments)
        WebsiteQuoteSubmission.objects.filter(pk=submission.pk).update(email_state='SENT')
    if submission.public_at:
        from .website_report import notify_offer
        transaction.on_commit(lambda: notify_offer(quote), robust=True)
    return 'sent'


def remember_website_return(request, quote, token, selected, *, sent=False, public=False):
    key = str(quote.pk)
    entries = dict(request.session.get(RETURN_SESSION_KEY, {}))
    entries.pop(key, None)
    entries[key] = {'selection': token, 'selected_options': sorted(selected), 'sent': sent, 'public': public}
    request.session[RETURN_SESSION_KEY] = dict(list(entries.items())[-8:])

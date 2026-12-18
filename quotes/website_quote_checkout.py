"""Use the existing offer and booking paths for an explicitly selected price."""

import hashlib
import json
from uuid import uuid4

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction

from customers.models import Customer
from .models import WebsiteQuoteSubmission
from .offer_options import save_calculated_option


SELECTION_SALT = 'quotes.website_quote_pilot.selection'
SELECTION_LIFETIME = 30 * 60


class QuoteSelectionForm(forms.Form):
    customer_name = forms.CharField(max_length=100)
    customer_email = forms.EmailField(max_length=254)
    selected_options = forms.MultipleChoiceField()

    def __init__(self, *args, wording, results, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['selected_options'].choices = [(str(row['group'].pk), row['category_name']) for row in results]
        self.fields['customer_name'].widget.attrs['autocomplete'] = 'name'
        self.fields['customer_email'].widget.attrs.update(autocomplete='email', dir='ltr')
        for name, field in self.fields.items():
            field.label = wording['fields'][name]
            field.error_messages.update(wording['errors'])


def _price_stamp(option):
    lines = sorted((line['extra'].pk, str(line['price']), str(line.get('quantity', '1')))
                   for line in option['extra_lines'])
    amount = [str(option['total']), option['currency'], str(option['deposit_amount']),
              option['deposit_currency'], option['vehicle_rate'].pk, lines]
    return hashlib.sha256(json.dumps(amount).encode()).hexdigest()


def selection_token(user, lang, trip_data, results):
    trip = dict(trip_data)
    for side in ('pickup', 'return'):
        trip[f'{side}_date'] = trip[f'{side}_date'].isoformat()
        trip[f'{side}_time'] = trip[f'{side}_time'].strftime('%H:%M')
    return signing.dumps({
        'calculation': str(uuid4()), 'user': str(user.pk), 'lang': lang, 'trip': trip,
        'prices': {str(row['group'].pk): _price_stamp(row) for row in results},
    }, salt=SELECTION_SALT, compress=True)


def open_selection(token, user):
    data = signing.loads(token, salt=SELECTION_SALT, max_age=SELECTION_LIFETIME)
    if data['user'] != str(user.pk):
        raise signing.BadSignature
    return data


def still_current(payload, options):
    return all(payload['prices'].get(str(row['group'].pk)) == _price_stamp(row) for row in options)


@transaction.atomic
def store_website_offer(payload, user, trip, recipient, options, wording):
    selection, _ = WebsiteQuoteSubmission.objects.get_or_create(pk=payload['calculation'])
    selection = WebsiteQuoteSubmission.objects.select_for_update().get(pk=selection.pk)
    if selection.quote_id:
        quote = selection.quote
        if (quote.created_by_user_id != user.pk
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
    trip.internal_notes = 'Website quote pilot'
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
        })
    selection.quote = trip
    selection.save(update_fields=['quote'])
    return trip

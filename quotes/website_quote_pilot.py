"""Staff preview of a standalone, read-only quote form for customers."""

import json
import unicodedata
from datetime import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from suppliers.models import OfferCity, Supplier, VehicleGroup
from .airport_pickup import airport_service_messages
from .company_comparison import offer_company_comparison
from .customer_booking import prepare_offer
from .email_tools import seat_guides_for_suppliers
from .forms import FirstInquiryForm
from .inquiry_import import suitable_group
from .localization import presentation_for, translate_text
from .location_catalog import city_choices
from .models import CustomerBookingSettings, QuoteOption
from .price_preview import complete_preview_price, quote_for_price_preview
from .services import calculate_quote_options, ensure_quote_document_blocks
from .website_quote_checkout import (
    RETURN_SESSION_KEY, QuoteSelectionForm, open_selection, remember_website_return, selection_token,
    send_website_offer, still_current, store_website_offer,
)
from .website_vehicle_catalogue import PREMIUM_SUV_SIZES, catalogue


EXAMPLE = {
    'pickup_city': 'Kraków', 'pickup_service': 'AIRPORT',
    'pickup_date': '19-04-2027', 'pickup_time': '08:00',
    'return_city': 'Kraków', 'return_service': 'AIRPORT',
    'return_date': '28-04-2027', 'return_time': '19:00',
    'passengers': 3, 'driver_count': 1, 'driver_profile': 'standard',
    'transmission': 'AUTOMATIC', 'cross_border_requested': True,
    'categories': ['midsize-suv'],
}
SUV_TYPES = {'small-suv', 'midsize-suv', 'large-suv'}
PREMIUM_TYPES = {'premium-saloon', *PREMIUM_SUV_SIZES}
MULTISEAT_TYPES = {'seven-seat-minivan', 'seven-seat-suv', 'nine-seat-minibus'}
EXTRA_KEYS = ('CROSS_BORDER', 'CHILD_SEAT', 'SNOW_CHAINS')
ENGLISH_CITY_NAMES = {
    'Warszawa': 'Warsaw', 'Wiedeń': 'Vienna', 'Praha': 'Prague', 'Praga': 'Prague',
    'Budapeszt': 'Budapest', 'Monachium': 'Munich',
}


@lru_cache(maxsize=1)
def pilot_copy():
    content = json.loads(Path(__file__).with_name('website_quote_pilot_copy.json').read_text(encoding='utf-8'))
    return {lang: {**content[lang], 'category_examples': content['category_examples']} for lang in ('he', 'en')}


def english_city_name(city):
    plain = unicodedata.normalize('NFKD', city.translate(str.maketrans('łŁ', 'lL')))
    return ENGLISH_CITY_NAMES.get(city, ''.join(char for char in plain if not unicodedata.combining(char)))


class WebsiteQuotePilotForm(forms.Form):
    passengers = forms.IntegerField(min_value=1, max_value=9, initial=2)
    driver_count = forms.IntegerField(min_value=1, max_value=9, initial=1)
    driver_profile = forms.ChoiceField()
    transmission = forms.ChoiceField(required=False)
    cross_border_requested = forms.BooleanField(required=False)
    luggage = forms.IntegerField(required=False, min_value=0, max_value=20, initial=0)
    child_seat_quantity = forms.IntegerField(required=False, min_value=0, max_value=8, initial=0)
    snow_chains = forms.BooleanField(required=False)
    categories = forms.MultipleChoiceField(widget=forms.CheckboxSelectMultiple)

    def __init__(self, data=None, *, wording, categories, **kwargs):
        if data is not None:
            data = data.copy()
            for name in ('pickup_date', 'return_date'):
                value = data.get(name, '')
                if isinstance(value, str) and len(value) == 10 and value[4] == '-' and value[7] == '-':
                    data[name] = '-'.join(reversed(value.split('-')))
            selected = data.getlist('categories') if hasattr(data, 'getlist') else data.get('categories', [])
            if 'premium-suv' in selected:
                updated = [code for code in selected if code != 'premium-suv'] + list(PREMIUM_SUV_SIZES)
                if hasattr(data, 'setlist'):
                    data.setlist('categories', updated)
                else:
                    data['categories'] = updated
        super().__init__(data, **kwargs)
        cities = city_choices(FirstInquiryForm.CITY_CHOICES, list(OfferCity.objects.all()))
        cities = [('', wording['choose_city'])] + [
            (value, english_city_name(value)) for value, _ in cities if value and value != 'OTHER'
        ]
        for side in ('pickup', 'return'):
            services = [('', wording['choose_service'])] + [
                (code, wording['return_address_service'] if side == 'return' and code == 'ADDRESS'
                 else wording['services'][code])
                for code, _ in FirstInquiryForm.SERVICE_CHOICES
            ]
            self.fields[f'{side}_city'] = forms.ChoiceField(choices=cities)
            self.fields[f'{side}_service'] = forms.ChoiceField(choices=services)
            self.fields[f'{side}_date'] = forms.DateField(
                input_formats=['%d-%m-%Y'],
                widget=forms.DateInput(format='%d-%m-%Y', attrs={
                    'dir': 'ltr', 'placeholder': 'DD-MM-YYYY', 'autocomplete': 'off', 'data-rental-date': side,
                }),
            )
            self.fields[f'{side}_time'] = forms.TypedChoiceField(
                coerce=time.fromisoformat, choices=[('', wording['choose_time']), *FirstInquiryForm.TIME_CHOICES],
                widget=forms.Select(attrs={'dir': 'ltr'}),
            )
        self.fields['driver_profile'].choices = list(wording['driver_profiles'].items())
        self.fields['transmission'].choices = list(wording['transmissions'].items())
        self.fields['categories'].choices = [(item['code'], item['label']) for item in categories]
        self.wording = wording
        for name, field in self.fields.items():
            field.label = wording['fields'][name]
            field.error_messages.update(wording['errors'])
            if name in wording['hints']:
                field.help_text = wording['hints'][name]
                field.widget.attrs['aria-describedby'] = f'hint-{name}'

    def clean(self):
        data = super().clean()
        people = data.get('passengers')
        if people is not None and (data.get('driver_count') or 0) > people:
            self.add_error('driver_count', self.wording['errors']['too_many_drivers'])
        if people is not None and (data.get('child_seat_quantity') or 0) > max(people - (data.get('driver_count') or 1), 0):
            self.add_error('child_seat_quantity', self.wording['errors']['too_many_seats'])
        if data.get('pickup_date') and data['pickup_date'] < timezone.localdate():
            self.add_error('pickup_date', self.wording['errors']['past'])
        if all(data.get(f'{side}_{part}') is not None for side in ('pickup', 'return') for part in ('date', 'time')):
            if (data['return_date'], data['return_time']) <= (data['pickup_date'], data['pickup_time']):
                self.add_error('return_date', self.wording['errors']['return_before_pickup'])
        return data

    def pricing_form(self, suppliers):
        data = self.cleaned_data
        fields = {
            'suppliers': [supplier.pk for supplier in suppliers],
            'driver_count': data['driver_count'],
            'cross_border_requested': data['cross_border_requested'],
            'extra_choices': [],
        }
        for side in ('pickup', 'return'):
            fields[f'{side}_city'] = data[f'{side}_city']
            fields[f'{side}_service'] = data[f'{side}_service']
            fields[f'{side}_date'] = data[f'{side}_date'].strftime('%d-%m-%Y')
            fields[f'{side}_time'] = data[f'{side}_time'].strftime('%H:%M')
        if data['child_seat_quantity']:
            fields['extra_choices'].append('CHILD_SEAT')
            fields['child_seat_quantity'] = data['child_seat_quantity']
        if data['snow_chains']:
            fields['extra_choices'].append('SNOW_CHAINS')
        return FirstInquiryForm(fields, pricing_only=True)


def priced_options(quote, data, choices, wording):
    presentation = presentation_for(quote.language)
    requirements = {
        'passengers': data['passengers'],
        'automatic': data['transmission'] == VehicleGroup.Transmission.AUTOMATIC,
        'manual': data['transmission'] == VehicleGroup.Transmission.MANUAL,
    }
    results = []
    requested = set(data['categories'])
    for choice in choices:
        if choice.web_kind not in requested or choice.request_only:
            continue
        group = choice.vehicle_group
        if not suitable_group(group, requirements, website_choice=choice):
            continue
        supplier = group.supplier
        if (supplier.minimum_driver_age or 0) > 24 or (supplier.minimum_license_months or 0) > 12:
            continue
        options = calculate_quote_options(quote, vehicle_group=group)
        option = options[0] if options else None
        if not complete_preview_price(option, cross_border=quote.cross_border_requested):
            continue
        if quote.driver_count > supplier.included_driver_count and not any(
            line['extra'].extra_code == 'ADDITIONAL_DRIVER' for line in option['extra_lines']
        ):
            continue
        option.update(category_name=choice.web_label, category_order=choice.category_id,
                      photo=choice.photo, hybrid=choice.hybrid)
        option['example_models'] = choice.display_models[:3]
        option['seats'] = choice.seats if choice.seats is not None else group.seats
        option['transmission'] = wording['transmissions'].get(choice.transmission or group.transmission, '')
        option['supplier_code'] = supplier.supplier_code
        for line in option['extra_lines']:
            code = line['extra'].extra_code
            line['display_name'] = wording['extras'].get(code) or translate_text(line['name'], presentation)
        results.append(option)
    return sorted(results, key=lambda item: (item['hybrid'], item['category_order'], item['currency'], item['total']))


def describe_companies(trip, results):
    companies = offer_company_comparison((QuoteOption(supplier=row['supplier']) for row in results), trip.language)
    by_name = {}
    if companies:
        for firm in companies['companies']:
            by_name[firm['name']] = [row for key, row in zip(companies['keys'], firm['rows'])
                                    if key in ('age', 'fuel') and row['value'] != companies['unknown']]
    handover = airport_service_messages(trip, {row['supplier'].pk for row in results}, trip.language)
    for row in results:
        row['company_facts'] = by_name.get(row['supplier'].supplier_name, [])
        row['handover'] = handover.get(row['supplier'].pk, '').splitlines()
    return companies


def _pilot_only(request):
    if not request.user.is_staff:
        raise PermissionDenied


def trip_details(trip, data, wording):
    extras = dict(trip.extra_requests)
    if trip.cross_border_requested:
        extras['CROSS_BORDER'] = 1
    requested = [{'label': wording['extras'][code], 'quantity': extras[code]} for code in EXTRA_KEYS if code in extras]
    excluded = [wording['extras'][code] for code in EXTRA_KEYS if code not in extras]
    stops = []
    for side in ('pickup', 'return'):
        service = data[f'{side}_service']
        label = wording['return_address_service'] if side == 'return' and service == 'ADDRESS' else wording['services'][service]
        stops.append({'label': wording[side], 'city': english_city_name(data[f'{side}_city']),
                      'datetime': getattr(trip, f'{side}_datetime'), 'service': label})
    return {'stops': stops, 'requested': requested, 'excluded': excluded}


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def website_quote_pilot(request):
    _pilot_only(request)
    post = request.POST if request.method == 'POST' else None
    return_key = request.GET.get('resume') or request.GET.get('sent')
    returning = request.session.get(RETURN_SESSION_KEY, {}).get(return_key) if post is None else None
    offer_sent = bool(returning and returning['sent'] and request.GET.get('sent'))
    action = post.get('action') if post is not None else 'results' if returning else None
    selecting = action in ('offer', 'book', 'choose', 'edit', 'results')
    payload = None
    token_source = post if post is not None else returning or {}
    if selecting:
        try:
            if action in ('edit', 'results'):
                payload = open_selection(token_source.get('selection', ''), request.user, max_age=8 * 60 * 60)
            else:
                payload = open_selection(token_source.get('selection', ''), request.user)
        except signing.BadSignature:
            pass
    lang = payload['lang'] if payload else ('en' if request.GET.get('lang') == 'en' else 'he')
    hebrew = lang == 'he'
    wording = pilot_copy()[lang]
    regular, hybrids, special, memberships = catalogue(hebrew, wording)
    initial = EXAMPLE if request.GET.get('example') == 'krakow' else None
    incoming = payload['trip'] if payload else None if selecting else post
    form = WebsiteQuotePilotForm(incoming, initial=initial, wording=wording, categories=[*regular, *hybrids, *special])
    manual = {card['code'] for card in special if card.get('request_only')}
    manual_selected = False
    results, days, notice, trip = [], None, wording['selection_expired'] if selecting and not payload else '', None
    if action != 'edit' and not offer_sent and form.is_bound and form.is_valid():
        manual_selected = bool(manual.intersection(form.cleaned_data['categories']))
        if form.cleaned_data['driver_profile'] != 'standard':
            notice = wording['driver_review']
        else:
            suppliers = list(Supplier.objects.filter(status=Supplier.Status.ACTIVE))
            if suppliers:
                pricing = form.pricing_form(suppliers)
                if pricing.is_valid():
                    trip = quote_for_price_preview(pricing.cleaned_data, language='Hebrew' if hebrew else 'English')
                    days = trip.rental_days
                    if trip.pickup_datetime > timezone.now():
                        results = priced_options(trip, form.cleaned_data, memberships, wording)
                else:
                    notice = wording['route_review']
            if not results and not notice:
                notice = wording['special_help'] if manual_selected else wording['no_prices']
    feedback = action in ('offer', 'book', 'choose') and bool(payload)
    previous_choices = token_source.getlist('selected_options') if post is not None else token_source.get('selected_options', [])
    selection_data = post.copy() if feedback else None
    if action == 'choose' and selection_data is not None:
        for field in ('customer_name', 'customer_email'):
            selection_data.pop(field, None)
    selection = QuoteSelectionForm(selection_data, wording=wording, results=results,
        require_contact=action != 'choose', initial={'selected_options': previous_choices})
    token = ''
    comparison = None
    booking_choice = None
    if results:
        token = token_source['selection'] if feedback else selection_token(request.user, lang, form.cleaned_data, results)
        comparison = describe_companies(trip, results)
    if feedback and results and selection.is_valid():
        ids = set(selection.cleaned_data['selected_options'])
        chosen = [option for option in results if str(option['group'].pk) in ids]
        if not still_current(payload, chosen):
            notice = wording['price_changed']
            token = selection_token(request.user, lang, form.cleaned_data, results)
        elif action in ('book', 'choose') and len(chosen) != 1:
            notice = wording['one_for_booking']
        elif action == 'choose':
            booking_choice, = chosen
        else:
            try:
                saved = store_website_offer(payload, request.user, trip, selection.cleaned_data, chosen, wording)
            except ValidationError as error:
                notice = error.messages[0]
            else:
                if action == 'book':
                    ensure_quote_document_blocks(saved)
                    option, = saved.options.filter(is_included=True)
                    if prepare_offer(saved, [option]):
                        remember_website_return(request, saved, token, ids)
                        return redirect(option.customer_booking_url)
                    notice = wording['offer_email_unavailable']
                else:
                    state = send_website_offer(saved, request.user)
                    if state == 'sent':
                        remember_website_return(request, saved, token, ids, sent=True)
                        return redirect(f'{reverse("quotes:website_quote_pilot")}?sent={saved.pk}#results')
                    notice = wording[f'offer_email_{state}']
    if action == 'book' and results and selection.errors and len(previous_choices) == 1:
        booking_choice = next((row for row in results if str(row['group'].pk) in previous_choices), None)
    if results and trip.extra_requests.get('CHILD_SEAT'):
        selected = {(option['supplier_code'], option['supplier'].supplier_name) for option in results}
        guides = {item['code']: item for item in seat_guides_for_suppliers(sorted(selected)) if item['path'].is_file()}
        for option in results:
            option['seat_guide'] = guides.get(option['supplier_code'])
    owner_email = CustomerBookingSettings.objects.values_list('owner_email', flat=True).first()
    selected_codes = set(form['categories'].value() or [])
    selected_options = set(selection['selected_options'].value() or [])
    for card in [*regular, *hybrids, *special]:
        card['checked'] = card['code'] in selected_codes
    for row in results:
        row['checked'] = str(row['group'].pk) in selected_options
    category_sections = [
        {'title': wording['car_types'],
         'cards': [card for card in regular if card['code'] not in SUV_TYPES | MULTISEAT_TYPES | PREMIUM_TYPES]},
        {'title': wording['suv_types'],
         'cards': [card for card in regular if card['code'] in SUV_TYPES]},
        {'title': wording['multiseat_types'],
         'cards': [card for card in regular if card['code'] in MULTISEAT_TYPES]},
        {'title': wording['hybrid_title'], 'cards': hybrids, 'style': 'hybrids'},
        {'title': wording['premium_title'], 'cards': [card for card in regular if card['code'] in PREMIUM_TYPES]},
        {'title': wording['special_title'], 'cards': special, 'style': 'specials'},
    ]
    details = trip_details(trip, form.cleaned_data, wording) if results else None
    special_mailto = ''
    if owner_email and manual_selected:
        data = form.cleaned_data
        route = [f'{english_city_name(data[f"{side}_city"])} · {data[f"{side}_date"]:%d-%m-%Y} {data[f"{side}_time"]:%H:%M}'
                 for side in ('pickup', 'return')]
        labels = [card['label'] for card in special if card['code'] in selected_codes and card.get('request_only')]
        special_mailto = 'mailto:' + owner_email + '?' + urlencode({
            'subject': wording['request_only'], 'body': '\n'.join([*labels, *route]),
        })
    response = render(request, 'quotes/website_quote_pilot.html', {
        'lang': lang, 'direction': 'rtl' if hebrew else 'ltr', 'copy': wording,
        'form': form, 'results': results, 'days': days, 'notice': notice, 'trip': trip,
        'comparison': comparison, 'selection': selection, 'selection_token': token, 'manual_selected': manual_selected,
        'owner_email': owner_email, 'example': bool(initial), 'today': timezone.localdate().isoformat(),
        'date_fields': ('pickup_date', 'return_date'), 'trip_summary': details, 'special_mailto': special_mailto,
        'offer_sent': offer_sent, 'resume_url': f'?resume={return_key}#results' if offer_sent else '',
        'booking_choice': booking_choice,
        'partner_names': ('Kaizen Rent', 'Car Free', 'MM Cars', 'One Rent'),
        'show_result_section': (form.is_bound and action != 'edit') or bool(notice),
        'handover_fields': [
            (wording[side], [form[f'{side}_{part}'] for part in ('city', 'service', 'date', 'time')])
            for side in ('pickup', 'return')
        ],
        'journey_fields': [form[name] for name in ('passengers', 'driver_count', 'luggage', 'child_seat_quantity', 'transmission', 'driver_profile')],
        'number_fields': {'passengers', 'driver_count', 'luggage', 'child_seat_quantity'},
        'category_sections': [section for section in category_sections if section['cards']],
    })
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'same-origin'
    return response


@never_cache
@login_required
@require_GET
def website_quote_pilot_seat_guide(request, code):
    _pilot_only(request)
    suppliers = Supplier.objects.filter(
        supplier_code=code, status=Supplier.Status.ACTIVE,
    ).values_list('supplier_code', 'supplier_name')
    for guide in seat_guides_for_suppliers(suppliers):
        if guide['path'].is_file():
            response = FileResponse(
                guide['path'].open('rb'), content_type='application/pdf', filename=guide['filename'],
            )
            response['X-Robots-Tag'] = 'noindex, nofollow'
            return response
    raise Http404

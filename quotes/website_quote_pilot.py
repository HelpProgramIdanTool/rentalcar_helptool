"""Separate employee and customer entry points to the same pricing flow."""

import json
import re
import unicodedata
from uuid import uuid4
from datetime import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from config.driver_eligibility import assess_supplier_drivers, conditional_driver_details
from config.driver_fees import YOUNG_DRIVER_CODES
from customers.models import Customer
from suppliers.models import OfferCity, RentalCountry, Supplier, SupplierLocation, VehicleGroup
from .airport_pickup import airport_code_for_city
from .company_comparison import offer_company_comparison
from .country_rules import country_code, location_country, location_country_name, route_flags
from .customer_booking import DetailsForm, config as booking_settings
from .email_tools import seat_guides_for_suppliers
from .forms import FirstInquiryForm
from .inquiry_import import suitable_group
from .localization import presentation_for, translate_text
from .location_catalog import city_choices
from .models import CustomerBookingSettings, QuoteOption, WebsiteQuoteSubmission
from .website_access import allow_request, allow_unverified_request, visitor, verify
from .price_preview import complete_preview_price, quote_for_price_preview
from .services import calculate_quote_options
from .website_quote_checkout import (
    RETURN_SESSION_KEY, QuoteSelectionForm, open_selection, quoted_driver_fields, remember_website_return,
    selection_token, send_website_offer, still_current, store_website_offer, submit_website_booking,
)
from .website_vehicle_catalogue import PREMIUM_SUV_SIZES, catalogue


EXAMPLE = {
    'pickup_city': 'Kraków', 'pickup_service': 'AIRPORT',
    'pickup_date': '19.04.2027', 'pickup_time': '08:00',
    'return_city': 'Kraków', 'return_service': 'AIRPORT',
    'return_date': '28.04.2027', 'return_time': '19:00',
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
    maximum_drivers = 9

    def __init__(self, data=None, *, wording, categories, **kwargs):
        if data is not None:
            data = data.copy()
            for name in ('pickup_date', 'return_date'):
                value = data.get(name, '')
                if not isinstance(value, str):
                    continue
                value = value.strip()
                if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                    data[name] = '.'.join(reversed(value.split('-')))
                elif match := re.fullmatch(r'([0-9]{1,2})([./-])([0-9]{1,2})\2([0-9]{2}|[0-9]{4})', value):
                    day, _, month, year = match.groups()
                    if len(year) == 2:
                        year = '20' + year
                    data[name] = f'{day.zfill(2)}.{month.zfill(2)}.{year}'
            selected = data.getlist('categories') if hasattr(data, 'getlist') else data.get('categories', [])
            if 'premium-suv' in selected:
                updated = [code for code in selected if code != 'premium-suv'] + list(PREMIUM_SUV_SIZES)
                if hasattr(data, 'setlist'):
                    data.setlist('categories', updated)
                else:
                    data['categories'] = updated
        super().__init__(data, **kwargs)
        configured_cities = list(OfferCity.objects.all())
        countries = list(RentalCountry.objects.all())
        self.prepaid_pickup_cities = [
            city.name for city in configured_cities if city.is_active
            and route_flags('PL', country_code(city.country, countries=countries) or city.country, '')['prepayment']
        ]
        cities = city_choices(FirstInquiryForm.CITY_CHOICES, configured_cities)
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
                input_formats=['%d.%m.%Y', '%d-%m-%Y'],
                widget=forms.DateInput(format='%d.%m.%Y', attrs={
                    'dir': 'ltr', 'placeholder': wording['calendar'], 'autocomplete': 'off', 'data-rental-date': side,
                    'readonly': True, 'inputmode': 'none', 'role': 'button', 'aria-haspopup': 'dialog',
                    'aria-controls': 'rental-calendar',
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
            if isinstance(field, forms.DateField):
                field.error_messages['invalid'] = wording['invalid_date']
            if name in wording['hints']:
                field.help_text = wording['hints'][name]
                field.widget.attrs['aria-describedby'] = f'hint-{name}'
        self.fields['categories'].error_messages['required'] = wording['choose_categories']
        self.add_driver_fields()

    def add_driver_fields(self):
        source = self.data if self.is_bound else self.initial
        try:
            count = max(1, min(int(source.get('driver_count', 1)), self.maximum_drivers))
        except (ValueError, TypeError):
            count = 1
        self.show_driver_details = source.get('driver_profile') == 'review'
        self.multiple_drivers = count > 1
        self.driver_rows = []
        for index in range(1, self.maximum_drivers + 1):
            prefix = f'driver_{index}_'
            flag_name = prefix + 'young'
            active = self.show_driver_details and index <= count
            # Preserve the driver index for checkout. Zero months is a valid entry.
            has_details = any(source.get(prefix + key) not in (None, '') for key in ('age', 'license_months'))
            marked = active and (count == 1 or has_details or source.get(flag_name) in (True, 'on'))
            for name, label, low, high in (
                ('age', 'driver_age', 16, 100), ('license_months', 'driver_months', 0, 1200),
            ):
                field = forms.IntegerField(label=self.wording[label], required=marked, disabled=not active,
                                           min_value=low, max_value=high, widget=forms.NumberInput(attrs={'dir': 'ltr', 'inputmode': 'numeric'}))
                field.error_messages.update(self.wording['errors'])
                self.fields[prefix + name] = field
            self.driver_rows.append({
                'index': index, 'age': self[prefix + 'age'], 'months': self[prefix + 'license_months'],
                'active': active, 'marked': marked,
            })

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
        data['driver_requirements'] = self.clean_driver_details(data)
        return data

    def clean_driver_details(self, data):
        count = data.get('driver_count')
        if data.get('driver_profile') != 'review' or not count:
            return {}
        for row in self.driver_rows:
            data[f"driver_{row['index']}_young"] = row['marked']
        selected = [row['index'] for row in self.driver_rows if row['marked']]
        if not selected:
            self.add_error('driver_profile', self.wording['driver_details_required'])
            return {}
        for index in selected:
            age, months = data.get(f'driver_{index}_age'), data.get(f'driver_{index}_license_months')
            if age is None or months is None:
                return {}
            if age >= 24 and months >= 12:
                self.add_error(f'driver_{index}_age', self.wording['driver_profile_mismatch'])
                return {}
        try:
            return conditional_driver_details(data, count)
        except ValueError:
            self.add_error('driver_profile', self.wording['driver_profile_invalid'])
            return {}

    def pricing_form(self, suppliers):
        data = self.cleaned_data
        fields = {
            'suppliers': [supplier.pk for supplier in suppliers],
            'driver_count': data['driver_count'],
            'driver_requirements': data['driver_requirements'],
            'cross_border_requested': data['cross_border_requested'],
            'extra_choices': [],
        }
        for side in ('pickup', 'return'):
            fields[f'{side}_city'] = data[f'{side}_city']
            fields[f'{side}_service'] = data[f'{side}_service']
            fields[f'{side}_date'] = data[f'{side}_date'].strftime('%d.%m.%Y')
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
    driver_reasons = {}
    declared = len(quote.driver_requirements.get('drivers', []))
    requested = set(data['categories'])
    for choice in choices:
        if choice.web_kind not in requested or choice.request_only:
            continue
        group = choice.vehicle_group
        if not suitable_group(group, requirements, website_choice=choice):
            continue
        supplier = group.supplier
        company = supplier.supplier_name
        age, months = supplier.minimum_driver_age, supplier.minimum_license_months
        limited_standard_profile = declared < quote.driver_count and (
            age is None or months is None or age > 24 or months > 12)
        assessment = assess_supplier_drivers(supplier, quote.driver_requirements, quote.language)
        if limited_standard_profile or not assessment.eligible:
            driver_reasons[company] = (wording['driver_limits'].format(age=age, months=months)
                                       if (limited_standard_profile or assessment.driver_number) and age is not None and months is not None
                                       else wording['driver_conditions_missing'])
            continue
        options = calculate_quote_options(quote, vehicle_group=group)
        option = options[0] if options else None
        if not complete_preview_price(option, cross_border=quote.cross_border_requested):
            if assessment.charged_drivers and option and (
                'YOUNG_DRIVER' in option.get('unavailable_requests', ())
                or any(line.get('warning') and line['extra'].extra_code in YOUNG_DRIVER_CODES
                       for line in option.get('extra_lines', ()))
            ):
                driver_reasons[company] = wording['driver_tariff_missing']
            continue
        if quote.driver_count > supplier.included_driver_count and not any(
            line['extra'].extra_code == 'ADDITIONAL_DRIVER' for line in option['extra_lines']
        ):
            continue
        option.update(category_name=choice.web_label, category_order=choice.category_id,
                      photo=choice.photo, hybrid=choice.hybrid)
        option['example_models'] = choice.display_models[:3]
        option['models'] = ', '.join(choice.display_models[:4])
        option['seats'] = choice.seats if choice.seats is not None else group.seats
        option['show_seats'] = choice.web_kind not in MULTISEAT_TYPES
        option['transmission'] = wording['transmissions'].get(choice.transmission or group.transmission, '')
        option['supplier_code'] = supplier.supplier_code
        option['addons'] = [
            {'label': wording['extras'][code], 'per_seat': code == 'CHILD_SEAT',
             'price': option['optional_prices'][code]}
            for code in EXTRA_KEYS if code in option['optional_prices']
        ]
        for line in option['extra_lines']:
            code = line['extra'].extra_code
            line['display_name'] = wording['extras'].get(code) or translate_text(line['name'], presentation)
        results.append(option)
    return sorted(results, key=lambda item: (item['hybrid'], item['category_order'], item['currency'], item['total'])), driver_reasons


def describe_companies(trip, results, wording):
    companies = offer_company_comparison((QuoteOption(supplier=row['supplier']) for row in results), trip.language)
    by_name = {}
    if companies:
        for firm in companies['companies']:
            by_name[firm['name']] = [row for key, row in zip(companies['keys'], firm['rows'])
                                    if key in ('age', 'fuel') and row['value'] != companies['unknown']]
    airports = {side: airport_code_for_city(getattr(trip, f'{side}_city'))
                for side in ('pickup', 'return') if getattr(trip, f'{side}_service') == 'AIRPORT'}
    locations = SupplierLocation.objects.filter(
        supplier_id__in={row['supplier'].pk for row in results}, is_active=True,
        location_type=SupplierLocation.LocationType.AIRPORT, has_rental_desk=True,
        airport_code__in=list(airports.values()),
    ).only('supplier_id', 'airport_code', 'supports_pickup', 'supports_return')
    desks = {(location.supplier_id, location.airport_code, side)
             for location in locations for side in airports if getattr(location, f'supports_{side}')}
    for row in results:
        supplier = row['supplier']
        row['company_facts'] = by_name.get(supplier.supplier_name, [])
        name = ''.join(supplier.supplier_name.casefold().split())
        row['coverage'] = wording['coverage'].get(name, '')
        for side in ('pickup', 'return'):
            code = airports.get(side)
            row[f'{side}_desk'] = code if code and (supplier.pk, code, side) in desks else ''
    return companies


def _pilot_only(request):
    if not request.user.is_staff:
        raise PermissionDenied


def trip_details(trip, data, wording):
    extras = dict(trip.extra_requests)
    if trip.cross_border_requested:
        extras['CROSS_BORDER'] = 1
    requested = [{'label': wording['extras'][code], 'quantity': extras[code]} for code in EXTRA_KEYS if code in extras]
    stops = []
    for side in ('pickup', 'return'):
        service = data[f'{side}_service']
        label = wording['return_address_service'] if side == 'return' and service == 'ADDRESS' else wording['services'][service]
        stops.append({'label': wording[side], 'city': english_city_name(data[f'{side}_city']),
                      'datetime': getattr(trip, f'{side}_datetime'), 'service': label})
    pickup_country = location_country(trip.pickup_city) or location_country_name(trip.pickup_city)
    prepayment = wording['prepayment_text'] if route_flags('PL', pickup_country, '')['prepayment'] else ''
    return {'stops': stops, 'requested': requested, 'prepayment': prepayment}


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def website_quote_pilot(request):
    _pilot_only(request)
    return quote_flow(request, public=False)


@never_cache
@require_http_methods(['GET', 'POST'])
def website_quote(request):
    if request.method == 'POST' and not allow_request(request, visitor(request)):
        lang = 'en' if request.GET.get('lang') == 'en' else 'he'
        return HttpResponse(pilot_copy()[lang]['request_limit'], status=429,
                            headers={'Retry-After': '60'}, content_type='text/plain; charset=utf-8')
    return quote_flow(request, public=True)


def quote_flow(request, *, public):
    identity = visitor(request) if public else request.user
    author = None if public else request.user
    verification = None
    post = request.POST if request.method == 'POST' else None
    return_key = request.GET.get('resume') or request.GET.get('sent')
    returning = request.session.get(RETURN_SESSION_KEY, {}).get(return_key) if post is None else None
    if returning and bool(returning.get('public')) != public:
        returning = None
    offer_sent = bool(returning and returning['sent'] and request.GET.get('sent'))
    action = post.get('action') if post is not None else 'results' if returning else None
    if public and action == 'resend_send_booking':
        action = action.removeprefix('resend_')
    booking_action = action in ('choose', 'book', 'send_booking', 'review', 'reprice_drivers')
    selecting = booking_action or action in ('offer', 'edit', 'results')
    payload = None
    token_source = post if post is not None else returning or {}
    if selecting:
        try:
            if action in ('edit', 'results'):
                payload = open_selection(token_source.get('selection', ''), identity, max_age=8 * 60 * 60)
            else:
                payload = open_selection(token_source.get('selection', ''), identity)
        except signing.BadSignature:
            pass
    lang = payload['lang'] if payload else ('en' if request.GET.get('lang') == 'en' else 'he')
    hebrew = lang == 'he'
    wording = pilot_copy()[lang]
    regular, hybrids, special, memberships = catalogue(hebrew, wording)
    # Test data is opt-in even when the same template is used for a customer.
    staff_example = not public and request.user.is_staff and request.method == 'GET' and request.GET.get('example') == 'krakow'
    initial = EXAMPLE if staff_example else None
    incoming = payload['trip'] if payload else None if selecting else post
    form = WebsiteQuotePilotForm(incoming, initial=initial, wording=wording, categories=[*regular, *hybrids, *special])
    manual = {card['code'] for card in special if card.get('request_only')}
    manual_selected = False
    driver_reasons = {}
    results, days, notice, trip = [], None, wording['selection_expired'] if selecting and not payload else '', None
    if action != 'edit' and not offer_sent and form.is_bound and form.is_valid():
        manual_selected = bool(manual.intersection(form.cleaned_data['categories']))
        suppliers = list(Supplier.objects.filter(status=Supplier.Status.ACTIVE))
        if suppliers:
            pricing = form.pricing_form(suppliers)
            if pricing.is_valid():
                trip = quote_for_price_preview(pricing.cleaned_data, language='Hebrew' if hebrew else 'English')
                days = trip.rental_days
                if trip.pickup_datetime > timezone.now():
                    results, driver_reasons = priced_options(trip, form.cleaned_data, memberships, wording)
            else:
                notice = wording['route_review']
        if not results and not notice:
            key = 'special_help' if manual_selected else 'driver_no_prices' if form.cleaned_data['driver_profile'] == 'review' else 'no_prices'
            notice = wording[key]
    calculation = payload['calculation'] if public and payload else uuid4()
    if public and not selecting and post and form.is_valid():
        WebsiteQuoteSubmission.objects.create(pk=calculation, public_at=timezone.now(), has_prices=bool(results))
    feedback = (action == 'offer' or booking_action) and bool(payload)
    previous_choices = token_source.getlist('selected_options') if post is not None else token_source.get('selected_options', [])
    selection_data = post.copy() if feedback else None
    if booking_action and selection_data is not None:
        for field in ('customer_name', 'customer_email'):
            selection_data.pop(field, None)
    selection = QuoteSelectionForm(selection_data, wording=wording, results=results,
        require_contact=not booking_action, initial={'selected_options': previous_choices})
    token = ''
    comparison = None
    booking_choice = None
    booking_form = None
    booking_labels = {}
    driver_editor = form
    driver_error = ''
    repriced = False
    details = None
    if results:
        token = token_source['selection'] if feedback else selection_token(identity, lang, form.cleaned_data, results, calculation=calculation)
        comparison = describe_companies(trip, results, wording)
        details = trip_details(trip, form.cleaned_data, wording)
        if details['prepayment']:
            for option in results:
                option['prepayment_notice'] = {trip.language: details['prepayment']}
    if feedback and results and selection.is_valid():
        ids = set(selection.cleaned_data['selected_options'])
        chosen = [option for option in results if str(option['group'].pk) in ids]
        if not still_current(payload, chosen):
            notice = wording['price_changed']
            token = selection_token(identity, lang, form.cleaned_data, results, calculation=calculation)
        elif booking_action and len(chosen) != 1:
            selection.add_error('selected_options', wording['one_for_booking'])
        elif booking_action:
            cfg = booking_settings()
            booking_labels = cfg.wording.get(trip.language) if cfg and cfg.enabled and cfg.owner_email else None
            if not booking_labels:
                notice = wording['booking_unavailable']
            else:
                booking_choice, = chosen
                if action == 'reprice_drivers':
                    # Preserve the signed route, extras and categories. Only driver inputs may change.
                    revised = {key: value for key, value in payload['trip'].items() if not key.startswith('driver_')}
                    revised.update({key: value for key, value in post.items()
                                    if key.startswith('driver_') and key in form.fields})
                    driver_editor = WebsiteQuotePilotForm(revised, wording=wording, categories=[*regular, *hybrids, *special])
                    driver_error = wording['driver_edit_error']
                    if driver_editor.is_valid():
                        pricing = driver_editor.pricing_form(suppliers)
                        if pricing.is_valid():
                            candidate = quote_for_price_preview(pricing.cleaned_data, language=trip.language)
                            offers, reasons = priced_options(candidate, driver_editor.cleaned_data, memberships, wording)
                            same = next((item for item in offers if item['group'].pk == booking_choice['group'].pk), None)
                            if same:
                                trip, results, booking_choice, form = candidate, offers, same, driver_editor
                                details = trip_details(trip, form.cleaned_data, wording)
                                calculation = uuid4()
                                if public:
                                    WebsiteQuoteSubmission.objects.create(pk=calculation, public_at=timezone.now(), has_prices=True)
                                token = selection_token(identity, lang, form.cleaned_data, results, calculation=calculation)
                                driver_error = ''
                                repriced = True
                            else:
                                driver_error = reasons.get(booking_choice['supplier'].supplier_name, wording['driver_edit_unavailable'])
                trip.customer = Customer()
                booking_initial = quoted_driver_fields(form.cleaned_data)
                if action == 'reprice_drivers':
                    for key, value in post.items():
                        if (key in ('email', 'phone', 'address', 'pickup_address', 'return_address', 'flight',
                                    'no_flight', 'review_message') or key.startswith('child_seat_')
                                or (key.startswith('driver_') and key.endswith('_name'))):
                            booking_initial[key] = value
                if action == 'book':
                    # Forms opened just before rollout can carry the former contact step.
                    booking_initial.update(driver_1_name=post.get('customer_name', ''), email=post.get('customer_email', ''))
                sending = action in ('send_booking', 'review')
                booking_form = DetailsForm(post if sending else None, quote=trip, labels=booking_labels,
                    include_email=True, website_copy=wording, priced_drivers=True,
                    initial=booking_initial)
                ready = sending and booking_form.is_valid()
                if ready and public and action == 'send_booking':
                    verification = verify(request, booking_form.cleaned_data['email'], wording,
                                          order=f"{payload['calculation']}:{booking_choice['group'].pk}")
                elif ready and public and not allow_unverified_request(request, booking_form.cleaned_data['email']):
                    ready = False
                    notice = wording['request_limit']
                if ready and not verification:
                    try:
                        return submit_website_booking(request, payload, trip, booking_choice,
                            booking_form, cfg, booking_labels, wording, public=public)
                    except ValidationError as error:
                        notice = error.messages[0]
        elif public and not allow_unverified_request(request, selection.cleaned_data['customer_email']):
            notice = wording['request_limit']
        else:
            try:
                saved = store_website_offer(payload, author, trip, selection.cleaned_data, chosen, wording)
            except ValidationError as error:
                notice = error.messages[0]
            else:
                state = send_website_offer(saved, author)
                if state == 'sent':
                    remember_website_return(request, saved, token, ids, sent=True, public=public)
                    return redirect(f'{request.path}?sent={saved.pk}#results')
                notice = wording[f'offer_email_{state}']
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
    special_mailto = ''
    if owner_email and manual_selected:
        data = form.cleaned_data
        route = [f'{english_city_name(data[f"{side}_city"])} · {data[f"{side}_date"]:%d.%m.%Y} {data[f"{side}_time"]:%H:%M}'
                 for side in ('pickup', 'return')]
        labels = [card['label'] for card in special if card['code'] in selected_codes and card.get('request_only')]
        special_mailto = 'mailto:' + owner_email + '?' + urlencode({
            'subject': wording['request_only'], 'body': '\n'.join([*labels, *route]),
        })
    response = render(request, 'quotes/website_quote_pilot.html', {
        'public': public, 'verification': verification, 'requested_action': action,
        'lang': lang, 'direction': 'rtl' if hebrew else 'ltr', 'copy': wording,
        'form': form, 'results': results, 'days': days, 'notice': notice, 'trip': trip,
        'driver_reasons': driver_reasons if not results else {},
        'comparison': comparison, 'selection': selection, 'selection_token': token, 'manual_selected': manual_selected,
        'owner_email': owner_email, 'example': bool(initial), 'today': timezone.localdate().isoformat(),
        'date_fields': ('pickup_date', 'return_date'), 'trip_summary': details, 'special_mailto': special_mailto,
        'offer_sent': offer_sent, 'resume_url': f'?resume={return_key}#results' if offer_sent else '',
        'booking_choice': booking_choice, 'booking_form': booking_form, 'booking_labels': booking_labels,
        'driver_editor': driver_editor, 'driver_error': driver_error, 'repriced': repriced,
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
    response['Content-Language'] = lang
    response['Referrer-Policy'] = 'same-origin'
    return response


@never_cache
@login_required
@require_GET
def website_quote_pilot_seat_guide(request, code):
    _pilot_only(request)
    return website_seat_guide(request, code)


@never_cache
@require_GET
def website_seat_guide(request, code):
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

"""Staff preview of a standalone, read-only quote form for customers."""

import json
from functools import lru_cache
from pathlib import Path

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from suppliers.models import OfferCity, Supplier, VehicleGroup, WebsiteVehicleCategory
from suppliers.website_categories import CATALOGUE_MARKER, HYBRID_CHOICE, website_group_choices
from .email_tools import seat_guides_for_suppliers
from .forms import FirstInquiryForm
from .inquiry_import import suitable_group
from .localization import presentation_for, translate_text
from .location_catalog import city_choices
from .models import CustomerBookingSettings
from .price_preview import complete_preview_price, quote_for_price_preview
from .services import calculate_quote_options


EXAMPLE = {
    'pickup_city': 'Kraków', 'pickup_service': 'AIRPORT',
    'pickup_date': '2027-04-19', 'pickup_time': '08:00',
    'return_city': 'Kraków', 'return_service': 'AIRPORT',
    'return_date': '2027-04-28', 'return_time': '19:00',
    'passengers': 3, 'driver_count': 1, 'driver_profile': 'standard',
    'transmission': 'AUTOMATIC', 'cross_border_requested': True,
    'categories': ['midsize-suv'],
}

# These are illustrations for finding a category, not descriptions of the
# specific model the rental company assigns at pickup.
SHAPES = {
    'small-car': 'compact', 'family-car': 'sedan',
    'family-estate': 'estate', 'large-estate': 'estate',
    'executive-saloon': 'sedan', 'premium-saloon': 'sedan',
    'small-suv': 'suv', 'midsize-suv': 'suv', 'large-suv': 'suv', 'premium-suv': 'suv',
    'seven-seat-minivan': 'minivan', 'seven-seat-suv': 'suv', 'nine-seat-minibus': 'minibus',
}


@lru_cache(maxsize=1)
def pilot_copy():
    return json.loads(Path(__file__).with_name('website_quote_pilot_copy.json').read_text(encoding='utf-8'))


class WebsiteQuotePilotForm(forms.Form):
    passengers = forms.IntegerField(min_value=1, max_value=9, initial=2)
    driver_count = forms.IntegerField(min_value=1, max_value=9, initial=1)
    driver_profile = forms.ChoiceField()
    transmission = forms.ChoiceField(required=False)
    cross_border_requested = forms.BooleanField(required=False)
    child_seat_quantity = forms.IntegerField(required=False, min_value=0, max_value=8, initial=0)
    snow_chains = forms.BooleanField(required=False)
    hybrid_only = forms.BooleanField(required=False)
    categories = forms.MultipleChoiceField(widget=forms.CheckboxSelectMultiple)

    def __init__(self, *args, wording, categories, hebrew, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate().isoformat()
        cities = city_choices(FirstInquiryForm.CITY_CHOICES, list(OfferCity.objects.all()))
        cities = [('', wording['choose_city'])] + [
            (value, label if hebrew else value) for value, label in cities if value and value != 'OTHER'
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
                input_formats=['%Y-%m-%d'],
                widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'min': today}),
            )
            self.fields[f'{side}_time'] = forms.TimeField(
                input_formats=['%H:%M'], widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
            )
        self.fields['driver_profile'].choices = list(wording['driver_profiles'].items())
        self.fields['transmission'].choices = list(wording['transmissions'].items())
        self.fields['categories'].choices = [
            (item.code, item.name_he if hebrew else item.name_en) for item in categories
        ]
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
        if people is not None and (data.get('child_seat_quantity') or 0) >= people:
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


def priced_options(quote, data, suppliers, categories, wording, *, hebrew):
    codes = [CATALOGUE_MARKER, *data['categories']]
    if data['hybrid_only']:
        codes.append(HYBRID_CHOICE)
    choices = website_group_choices({'category_codes': codes}, {})
    groups = VehicleGroup.objects.filter(
        pk__in=choices, supplier__in=suppliers, is_active=True, show_in_offers=True,
    ).select_related('supplier')
    category_by_id = {item.pk: item for item in categories}
    presentation = presentation_for(quote.language)
    requirements = {
        'passengers': data['passengers'],
        'automatic': data['transmission'] == VehicleGroup.Transmission.AUTOMATIC,
        'manual': data['transmission'] == VehicleGroup.Transmission.MANUAL,
    }
    results = []
    for group in groups:
        choice = choices[group.pk]
        if not suitable_group(group, requirements, website_choice=choice):
            continue
        supplier = group.supplier
        if (supplier.minimum_driver_age or 0) > 24 or (supplier.minimum_license_months or 0) > 12:
            continue
        options = calculate_quote_options(quote, vehicle_group=group)
        option = options[0] if options else None
        if not complete_preview_price(option, cross_border=quote.cross_border_requested):
            continue
        category = category_by_id[choice.category_id]
        option['category_name'] = category.name_he if hebrew else category.name_en
        option['shape'] = SHAPES.get(category.code)
        option['seats'] = choice.seats if choice.seats is not None else group.seats
        option['transmission'] = wording['transmissions'].get(choice.transmission or group.transmission, '')
        option['supplier_code'] = supplier.supplier_code
        for line in option['extra_lines']:
            code = line['extra'].extra_code
            line['display_name'] = wording['extras'].get(code) or translate_text(line['name'], presentation)
        results.append(option)
    return sorted(results, key=lambda item: (item['currency'], item['total'], item['category_name']))


def _pilot_only(request):
    if not request.user.is_staff:
        raise PermissionDenied


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def website_quote_pilot(request):
    _pilot_only(request)
    hebrew = request.GET.get('lang') != 'en'
    lang = 'he' if hebrew else 'en'
    wording = pilot_copy()[lang]
    categories = list(WebsiteVehicleCategory.objects.order_by('pk'))
    initial = EXAMPLE if request.GET.get('example') == 'krakow' else None
    form = WebsiteQuotePilotForm(
        request.POST if request.method == 'POST' else None, initial=initial,
        wording=wording, categories=categories, hebrew=hebrew,
    )
    results, days, notice, trip = [], None, '', None
    if form.is_bound and form.is_valid():
        if form.cleaned_data['driver_profile'] != 'standard':
            notice = wording['driver_review']
        else:
            suppliers = list(Supplier.objects.filter(status=Supplier.Status.ACTIVE))
            if suppliers:
                pricing = form.pricing_form(suppliers)
                if pricing.is_valid():
                    trip = quote_for_price_preview(pricing.cleaned_data, language='Hebrew' if hebrew else 'English')
                    days = trip.rental_days
                    results = priced_options(trip, form.cleaned_data, suppliers, categories, wording, hebrew=hebrew)
                else:
                    notice = wording['route_review']
            if not results and not notice:
                notice = wording['no_prices']
    if results and trip.extra_requests.get('CHILD_SEAT'):
        selected = {(option['supplier_code'], option['supplier'].supplier_name) for option in results}
        guides = {item['code']: item for item in seat_guides_for_suppliers(sorted(selected)) if item['path'].is_file()}
        for option in results:
            option['seat_guide'] = guides.get(option['supplier_code'])
    owner_email = CustomerBookingSettings.objects.values_list('owner_email', flat=True).first()
    selected_codes = set(form['categories'].value() or [])
    response = render(request, 'quotes/website_quote_pilot.html', {
        'lang': lang, 'direction': 'rtl' if hebrew else 'ltr', 'copy': wording,
        'form': form, 'results': results, 'days': days, 'notice': notice, 'trip': trip,
        'owner_email': owner_email, 'example': bool(initial),
        'handover_fields': [
            (wording[side], [form[f'{side}_{part}'] for part in ('city', 'service', 'date', 'time')])
            for side in ('pickup', 'return')
        ],
        'journey_fields': [form[name] for name in ('passengers', 'driver_count', 'transmission', 'driver_profile')],
        'category_cards': [
            (code, label, SHAPES.get(code), code in selected_codes) for code, label in form.fields['categories'].choices
        ],
    })
    response['X-Robots-Tag'] = 'noindex, nofollow'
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

"""Public handover choices. Never export supplier prices or private locations."""
from django.http import JsonResponse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET
from suppliers.models import OfferCity, RentalCountry


def city_choices(legacy_choices, cities=None):
    cities = list(OfferCity.objects.all()) if cities is None else cities
    configured = {city.name for city in cities}
    return [item for item in legacy_choices if item[0] not in configured] + [
        (city.name, city.label) for city in cities if city.is_active]


@require_GET
@cache_control(public=True, max_age=300)
def public_locations(request):
    from .forms import FirstInquiryForm
    from .country_rules import country_code
    from .models import CustomerBookingSettings
    cities = list(OfferCity.objects.all())
    countries = list(RentalCountry.objects.all())
    names = {city.name: city for city in cities}
    entries = []
    for name, label in city_choices(FirstInquiryForm.CITY_CHOICES, cities):
        if not name or name == 'OTHER':
            continue
        city = names.get(name)
        code = country_code(city.country, countries=countries) if city else ''
        entries.append({'value': name, 'label': str(label),
                        'foreign': bool(city and code != 'PL' and city.cross_border_required)})
    config = CustomerBookingSettings.objects.first()
    wording = (config.wording if config else {})
    # Explicit public subset: no owner contact, tokens, supplier terms or prices.
    keys = ('choose', 'other', 'details', 'unavailable', 'invalid', 'AIRPORT', 'ADDRESS', 'CITY_BRANCH')
    copy = {language: {key: value for key, value in words.get('locations', {}).items() if key in keys}
            for language, words in wording.items()
            if language in ('Hebrew', 'English')}
    response = JsonResponse({'version': 1, 'cities': entries,
        'services': [code for code, label in FirstInquiryForm.SERVICE_CHOICES], 'wording': copy})
    response['X-Robots-Tag'] = 'noindex'
    return response

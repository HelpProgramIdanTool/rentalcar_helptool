"""Read-only prices beside vehicle choices, using the final quote calculator."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.utils import timezone

from config.rental_duration import calculate_rental_days
from suppliers.models import VehicleGroup, Supplier
from .forms import FirstInquiryForm, filter_transmission
from .models import Quote
from .services import calculate_quote_options


def quote_for_price_preview(data, *, language=''):
    quote = Quote(**{key: data[key] for key in (
        'pickup_datetime', 'return_datetime', 'pickup_city', 'return_city',
        'pickup_service', 'return_service', 'pickup_address', 'return_address',
        'driver_count', 'driver_requirements', 'cross_border_requested', 'sub_agent', 'rental_country', 'local_rental_branch',
    )}, language=language)
    quote.rental_days = calculate_rental_days(quote.pickup_datetime, quote.return_datetime)
    quote.extra_requests = {code: data['child_seat_quantity'] if code == 'CHILD_SEAT'
                           else data['young_driver_quantity'] if code == 'YOUNG_DRIVER' else 1
                           for code in data['extra_choices']}
    return quote


def complete_preview_price(option, *, cross_border):
    if not option or not option['available'] or option['unavailable_requests']:
        return False
    lines = option['extra_lines']
    if any(line.get('warning') for line in lines):
        return False
    return not cross_border or any(line['extra'].extra_code == 'CROSS_BORDER' for line in lines)


@login_required
@require_POST
@never_cache
def preview_prices(request):
    form = FirstInquiryForm(request.POST, pricing_only=True)
    if not form.is_valid():
        return JsonResponse({'prices': {}, 'errors': form.errors.get_json_data()}, status=400)
    data = form.cleaned_data
    quote = quote_for_price_preview(data)
    groups = VehicleGroup.objects.filter(supplier__in=data['suppliers'],
        supplier__status=Supplier.Status.ACTIVE, is_active=True, show_in_offers=True).select_related('supplier')
    groups = filter_transmission(groups, data.get('transmission_filter'))
    if 'preview_groups' in request.POST:
        # Empty after import means no category matched, not the entire catalogue.
        ids = request.POST['preview_groups'].split(',')
        groups = groups.filter(pk__in=[int(pk) for pk in ids if pk.isdecimal() and len(pk) <= 18])
    prices = {}
    for group in groups:
        if group.available_from and timezone.localtime(quote.pickup_datetime).date() < group.available_from:
            prices[str(group.pk)] = {'available': False, 'not_offered': True,
                'reason': f'Доступно с {group.available_from:%d.%m.%Y} по дате получения.'}
            continue
        options = calculate_quote_options(quote, vehicle_group=group)
        option = options[0] if options else None
        complete = complete_preview_price(option, cross_border=quote.cross_border_requested)
        prices[str(group.pk)] = ({'available': True, 'total': str(option['total']), 'currency': option['currency']}
            if complete else {'available': False, 'not_offered': bool(option and option.get('driver_ineligible')), 'reason': (option.get('reason') if option else '')
                             or 'Нет полного расчёта для выбранных дат, услуг или режима сабагента.'})
    return JsonResponse({'prices': prices, 'days': quote.rental_days})

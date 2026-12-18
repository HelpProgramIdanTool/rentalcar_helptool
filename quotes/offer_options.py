from decimal import Decimal

from .models import QuoteOption


def save_calculated_option(quote, option, order, *, presentation=None):
    """Save the calculated option in the format shared with booking and mail."""
    amount = option.get('adjustment_amount', Decimal('0'))
    label = option.get('manual_label', '')
    lines = [{
        'extra_id': line['extra'].pk if line.get('extra') else None,
        'rate_id': line['rate'].pk if line.get('rate') else None,
        'quantity': str(line.get('quantity', '1')),
        'name': line['name'],
        'price': str(line.get('price', '')),
        'warning': line.get('warning', ''),
    } for line in option['extra_lines']]
    snapshot = {
        'vehicle_rate_id': option['vehicle_rate'].pk,
        'daily_rate': str(option['daily_rate']),
        'days': option['days'],
        'base': str(option['base']),
        'extras_total': str(option['extras_total']),
        'subagent_adjustment': str(option['subagent_adjustment']),
        'season': option['season'],
        'day_range': option['day_range'],
        'lines': lines,
        'manual_adjustment_label': label,
        'manual_adjustment_amount': str(amount),
        'rental_country': option.get('rental_country', 'PL'),
        'prepayment_notice': option.get('prepayment_notice', {}),
        'route_warnings': option.get('route_warnings', []),
    }
    snapshot.update({key: option[key] for key in (
        'subagent_pricing_method', 'price_audience', 'hebrew_vehicle_class', 'body_type_label',
        'fuel_type_label', 'transmission_label', 'luggage_info', 'included_items', 'excluded_items',
    )})
    if presentation:
        snapshot['website_presentation'] = presentation
    saved, _ = QuoteOption.objects.update_or_create(
        quote=quote, vehicle_group=option['group'],
        defaults={
            'supplier': option['supplier'],
            'comparison_class': option['comparison'],
            'supplier_name_snapshot': option['supplier'].supplier_name,
            'vehicle_group_name_snapshot': option['group'].group_name,
            'vehicle_models_snapshot': option['models'],
            'total_price_gross': option['total'] + amount,
            'manual_adjustment_label': label,
            'manual_adjustment_amount': amount,
            'currency': option['currency'],
            'deposit_amount': option['deposit_amount'],
            'deposit_currency': option['deposit_currency'],
            'calculation_snapshot': snapshot,
            'display_order': order,
            'is_included': True,
        },
    )
    return saved

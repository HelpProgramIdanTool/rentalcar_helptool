"""Use the agreed tariff version for supplier-approved price protection."""
from datetime import timedelta
from django import forms
from django.utils import timezone
from suppliers.models import PriceList, VehicleRate


def within_guarantee(issued_at, now, days):
    return issued_at is not None and issued_at <= now <= issued_at + timedelta(days=days)


def protected_quote_tariff(option, now=None):
    supplier = option.vehicle_group.supplier
    quote = option.quote
    conditions = supplier.customer_conditions
    use_offer_validity = conditions.get('preserve_tariff_until_offer_expires')
    days = quote.validity_days if use_offer_validity else conditions.get('price_guarantee_days')
    if not days:
        return None
    issued = quote.sent_at or (None if use_offer_validity else option.created_at)
    if quote.valid_until:
        issued = quote.valid_until - timedelta(days=quote.validity_days)
    if not within_guarantee(issued, now or timezone.now(), int(days)):
        return None
    snapshot = option.calculation_snapshot
    rate = VehicleRate.objects.filter(pk=snapshot.get('vehicle_rate_id'),
        season__price_list__supplier=supplier).select_related('season__price_list').first()
    if rate:
        return rate.season.price_list_id
    # Legacy offers stored a daily price but no rate ID. Match it against the
    # untouched archived tariffs, never replace it with a current price.
    old_rate = VehicleRate.objects.filter(vehicle_group=option.vehicle_group.effective_rate_group,
        daily_rate_gross=snapshot.get('daily_rate'), season__season_name=snapshot.get('season'),
        day_range__label=snapshot.get('day_range'), season__price_list__status='ARCHIVED',
        season__price_list__audience=snapshot.get('price_audience', 'STANDARD'),
        season__price_list__effective_from__lte=timezone.localtime(option.quote.pickup_datetime).date()
        ).select_related('season__price_list').order_by('-season__price_list__effective_from').first()
    if old_rate:
        return old_rate.season.price_list_id
    raise forms.ValidationError('Не найдена сохранённая версия тарифа действующей оферты. Требуется проверка; новый прайс не применён.')


def protected_booking_tariff(booking, supplier):
    if supplier.pk != booking.supplier_id or not supplier.customer_conditions.get('preserve_booking_tariff'):
        return None
    if booking.vehicle_rate_id:
        return booking.vehicle_rate.season.price_list_id
    version = booking.price_list_version_snapshot
    price_list = PriceList.objects.filter(supplier=supplier, version=version).first() if version else None
    if price_list:
        return price_list.pk
    raise forms.ValidationError('У заказа нет сохранённой версии тарифа. Уточните исходную цену; новый прайс автоматически не применён.')

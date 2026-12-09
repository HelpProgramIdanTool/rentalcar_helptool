from decimal import Decimal, InvalidOperation
import re
from django.utils.translation import gettext as _
from config.driver_fees import YOUNG_DRIVER_CODES


def young_driver_names(booking, *, drivers=None):
    return [' '.join(filter(None, (driver.first_name, driver.last_name))).strip() or '[driver name missing]'
            for driver in (booking.drivers.all() if drivers is None else drivers) if driver.young_driver_status]


def young_driver_price_error(booking, extras, *, drivers=None):
    if drivers is None:
        manager = getattr(booking, 'drivers', None)
        if manager is None:
            return ''
        drivers = manager.all()
    count = sum(driver.young_driver_status for driver in drivers)
    request = booking.source_quote_snapshot.get('request', {})
    declared = sum(value is True for key, value in request.items()
                   if key.startswith('driver_') and key.endswith('_young'))
    fees = [item for item in extras if item.included_in_total
            and getattr(getattr(item, 'extra', None), 'extra_code', '') in YOUNG_DRIVER_CODES]
    if not count and not declared and not fees:
        return ''
    error = _('Доплата за молодых/новых водителей не соответствует отмеченным водителям. Проверьте тариф и пересчитайте заказ перед отправкой.')
    if not count or (declared and declared != count) or len(fees) != 1:
        return error
    fee = fees[0]
    if fee.quantity != count or not booking.rental_days:
        return error
    from types import SimpleNamespace
    from quotes.services import _quoted_extra_price
    rate = SimpleNamespace(calculation_type=fee.calculation_type_snapshot,
        amount_gross=fee.unit_price_gross_snapshot, minimum_amount_gross=fee.minimum_amount_gross_snapshot,
        maximum_amount_gross=fee.maximum_amount_gross_snapshot, formula_config=fee.formula_snapshot)
    try:
        expected = _quoted_extra_price(fee.extra, rate, Decimal(booking.rental_days), Decimal(count))
        if fee.calculated_price_gross != expected:
            return error
    except (InvalidOperation, TypeError, ValueError):
        return error
    return ''


def booking_price_error(booking, *, extras=None, drivers=None, body=''):
    error = 'Итог заказа не совпадает с расчётом или расчёт не завершён. Пересчитайте заказ перед передачей поставщику. Письмо не отправлено.'
    if '[please verify breakdown]' in body or '[price requires confirmation]' in body:
        return error
    extras = list(booking.extras.all()) if extras is None else extras
    young_error = young_driver_price_error(booking, extras, drivers=drivers)
    if young_error:
        return young_error
    if body:
        names = young_driver_names(booking, drivers=drivers) if drivers is not None or getattr(booking, 'drivers', None) is not None else []
        if names:
            required = f'Young/new drivers ({len(names)}): ' + ' // '.join(names)
            if required not in body:
                return _('В письме отсутствует описание молодых/новых водителей. Добавьте строку:') + ' ' + required
    if any(item.included_in_total and not item.calculation_complete for item in extras):
        return error
    try:
        expected = booking.vehicle_price_gross + sum((item.calculated_price_gross for item in extras if item.included_in_total),Decimal(0)) + booking.manual_adjustment_amount + booking.subagent_price_adjustment_amount
        if not expected.is_finite() or expected != booking.total_price_gross:
            return error
        reviewed = booking.source_quote_snapshot.get('total')
        if reviewed is not None and Decimal(str(reviewed)) != booking.total_price_gross:
            return error
        if booking.source_quote_snapshot.get('currency',booking.currency) != booking.currency:
            return error
    except (InvalidOperation, TypeError, ValueError):
        return error
    return ''


def amount_text(value):
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def price_breakdown(booking, extras):
    """Describe saved prices only; never reprice a supplier request."""
    base = booking.vehicle_price_gross
    daily = booking.vehicle_daily_rate_gross_snapshot
    days = booking.rental_days
    parts = [amount_text(base)]
    if daily is not None and days and days > 1 and daily * days == base:
        parts = [f"{days}x{amount_text(daily)}"]
    included = [item.calculated_price_gross for item in extras
                if item.included_in_total and item.calculation_complete]
    included.extend([booking.manual_adjustment_amount, booking.subagent_price_adjustment_amount])
    if base + sum(included, Decimal("0")) != booking.total_price_gross:
        return f"Total: {amount_text(booking.total_price_gross)} {booking.currency} [please verify breakdown]"
    parts.extend(amount_text(price) for price in included if price != 0)
    return "+".join(parts) + "=" + amount_text(booking.total_price_gross) + " " + booking.currency


def _location_placeholder_key(value):
    # Ignore direction marks and formatting around a placeholder, not real words.
    value = str(value or '').translate(dict.fromkeys(map(ord, '\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff')))
    return ' '.join(value.split()).strip(' .,;:—-\'"').casefold()


def supplier_location(booking, side, *, presentation=None):
    presentation = presentation or {}
    values = presentation.get('supplier_address_placeholders', []) or []
    values = [values] if isinstance(values, str) else values
    placeholders = {_location_placeholder_key(value) for value in values if isinstance(value, str) and value.strip()}
    pending = presentation.get('supplier_pending_hotel_address') or '[street address]'
    clean = lambda value: '' if _location_placeholder_key(value) in placeholders else str(value or '').strip()
    request = booking.source_quote_snapshot.get("request", {})
    city = request.get(f"{side}_city", "")
    service = request.get(f"{side}_service", "")
    address = clean(getattr(booking, f"{side}_address"))
    hotel_field = 'hotel_name' if side == 'pickup' else 'return_hotel_name'
    hotel = clean(getattr(booking, hotel_field, ''))
    if city and service == "AIRPORT":
        return f"{city} Airport"
    if city and service == "CITY_BRANCH":
        return f"{city} city branch"
    if service == "ADDRESS":
        parts = list(dict.fromkeys(part.strip() for part in (hotel, address, city) if part and part.strip()))
        if not hotel and not address:
            parts.insert(0, pending)
        return ', '.join(parts)
    raw_location = str(getattr(booking, f"{side}_location_text", '') or '').strip()
    chunks = re.split(r'\s*(?:,|;|:|\n|—| – )\s*', raw_location)
    has_placeholder = any(_location_placeholder_key(part) in placeholders for part in chunks)
    location = ', '.join(filter(None, (clean(part) for part in chunks))) if has_placeholder else clean(raw_location)
    parts = [location, hotel, address]
    if not address and not hotel and has_placeholder:
        parts.append(pending)
    return ', '.join(dict.fromkeys(part for part in parts if part))

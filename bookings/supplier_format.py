"""Supplier-configured NEW letters; UPDATE and other suppliers keep legacy text."""
from string import Template

from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.utils import timezone, translation
from django.utils.dateformat import format as format_date
from django.utils.html import escape

from config.driver_fees import YOUNG_DRIVER_CODES
from quotes.localization import presentation_for, translate_text
from suppliers.booking_email_format import validate_booking_email_format
from .message_content import price_breakdown, supplier_location, young_driver_names, amount_text


def supplier_extra_name(extra, presentation):
    """Use the English dictionary, with a service-code fallback for Hebrew names."""
    import re
    original = extra.supplier_visible_name
    translated = translate_text(original, presentation)
    if re.search(r'[\u0590-\u05ff]', translated):
        code = getattr(getattr(extra, 'extra', None), 'extra_code', '')
        translated = presentation.get('supplier_service_names', {}).get(code, translated)
    return translated


def has_new_booking_format(booking, kind):
    return kind == 'NEW' and bool(booking.supplier.new_booking_email_template.strip())


def _with_invoice(booking, body):
    if not booking.wants_invoice_snapshot:
        return body
    address = ', '.join(value for value in (booking.invoice_address_snapshot,
        booking.invoice_city_snapshot,booking.invoice_postal_code_snapshot,
        booking.invoice_country_snapshot) if value)
    invoice = render_to_string('bookings/supplier_invoice.txt',
        {'booking':booking,'invoice_address':address}).strip()
    return body+'\n\n'+invoice


def _english_datetime(value):
    if value is None:
        return '[please specify]'
    with translation.override('en'):
        return format_date(timezone.localtime(value),'j F Y, H:i')


def _airport(booking, side):
    request = booking.source_quote_snapshot.get('request',{})
    location = getattr(booking,side+'_location',None)
    return request.get(side+'_service') == 'AIRPORT' or bool(location and location.location_type == 'AIRPORT')


def _location(booking, side, options, presentation):
    city = booking.source_quote_snapshot.get('request',{}).get(side+'_city','')
    translated = options.get('city_names',{}).get(city)
    if translated and _airport(booking,side):
        return translated+' Airport'
    return supplier_location(booking,side,presentation=presentation)


def _services(booking, extras, options, young=None):
    services = list(options.get('included_services',[]))
    labels = options.get('service_names',{})
    skip = set(options.get('skip_service_codes',[]))
    airport_label = options.get('airport_service_label','')
    if airport_label and (any(_airport(booking,side) for side in ('pickup','return'))
                         or any(e.extra.extra_code=='AIRPORT_FEE' and e.included_in_total for e in extras)):
        services.append(airport_label)
    for extra in extras:
        if not extra.included_in_total or (extra.quantity <= 0 and extra.calculated_price_gross == 0):
            continue
        code = extra.extra.extra_code
        if code in skip or code in YOUNG_DRIVER_CODES:
            continue
        name = labels.get(code,extra.supplier_visible_name)
        if code in ('CHILD_SEAT','BABY_SEAT_BOOSTER'):
            # Each saved entry describes one physical seat, not a group to
            # multiply by the total quantity again.
            count = int(extra.quantity)
            for index in range(count):
                seat = booking.child_seat_details[index] if index < len(booking.child_seat_details) else {}
                parts = [str(seat.get('type_number') or '[please specify]')]
                if seat.get('age'):
                    parts.append('age '+str(seat['age']))
                if seat.get('height'):
                    parts.append('height '+str(seat['height'])+' cm')
                if seat.get('weight'):
                    parts.append('weight '+str(seat['weight'])+' kg')
                position = f' (seat {index + 1} of {count})' if count > 1 else ''
                services.append(name+' '+', '.join(parts)+' x 1'+position)
            continue
        if extra.quantity > 1:
            name += ' x '+amount_text(extra.quantity)
        services.append(name)
    if booking.source_quote_snapshot.get('request',{}).get('cross_border_requested') and labels.get('CROSS_BORDER'):
        services.append(labels['CROSS_BORDER'])
    if young is None:
        young = young_driver_names(booking)
    if young:
        services.append(f'Young/new drivers ({len(young)}): '+' // '.join(young))
    if booking.manual_adjustment_amount:
        services.append(f'Manual surcharge: {booking.manual_adjustment_label}: {booking.manual_adjustment_amount} {booking.currency}')
    prepayment = booking.source_quote_snapshot.get('prepayment_notice',{}).get('English','')
    if prepayment:
        services.append(prepayment)
    return '\n'.join('- '+service for service in dict.fromkeys(services) if service)


def render_supplier_booking(booking, *, kind='NEW', extras=None, drivers=None, driver_fallback=''):
    extras = list(booking.extras.all()) if extras is None else extras
    english = presentation_for('English')
    for extra in extras:
        extra.supplier_visible_name = supplier_extra_name(extra, english)
    drivers = list(booking.drivers.all()) if drivers is None else drivers
    names = [' '.join(filter(None, (driver.first_name, driver.last_name))).strip() for driver in drivers]
    young = young_driver_names(booking, drivers=drivers)
    if not has_new_booking_format(booking,kind):
        body = render_to_string('bookings/supplier_message.txt',dict(booking=booking,
            driver_names=' // '.join(names) or booking.customer_name_snapshot or driver_fallback,
            young_driver_names=young,price_breakdown=price_breakdown(booking,extras),
            pickup_location=supplier_location(booking,'pickup',presentation=english),return_location=supplier_location(booking,'return',presentation=english),
            extras=[extra for extra in extras if extra.included_in_total])).strip()
        return _with_invoice(booking,body)
    options = booking.supplier.new_booking_email_options
    if options is None:
        options = {}
    try:
        validate_booking_email_format(booking.supplier.new_booking_email_template,options)
    except ValueError as error:
        raise ValidationError('Проверьте формат нового заказа поставщика: '+str(error))
    group = booking.vehicle_group
    raw = booking.source_quote_snapshot.get('historical_import',{}).get('raw',{})
    vehicle = f'{group.supplier_display_name.upper()} ({group.group_code})' if group else str(raw.get('D',''))
    deposit = booking.source_quote_snapshot.get('deposit')
    deposit = (str(deposit)+' '+booking.source_quote_snapshot.get('deposit_currency',booking.currency)
               if deposit is not None and str(deposit) not in ('','None') else '[please specify]')
    values = dict(customer=booking.customer_name_snapshot,
        driver_names=' / '.join(names) or '[please specify driver names]',
        address=', '.join(value for value in [booking.customer_address_snapshot,booking.customer_city_snapshot,
                    booking.customer_country_snapshot,booking.customer_postal_code_snapshot] if value),
        phone=' // '.join(value for value in [booking.customer_phone_1_snapshot,booking.customer_phone_2_snapshot,
                    booking.customer_phone_3_snapshot] if value), email=booking.customer_email_snapshot,
        pickup_date=_english_datetime(booking.pickup_datetime),pickup_location=_location(booking,'pickup',options,english),
        flight_number=booking.flight_number,return_date=_english_datetime(booking.return_datetime),
        return_location=_location(booking,'return',options,english),vehicle_class=vehicle,days=str(booking.rental_days or ''),
        services=_services(booking,extras,options,young),deposit=deposit,price_calculation=price_breakdown(booking,extras))
    body = Template(booking.supplier.new_booking_email_template).substitute(values).strip()
    return _with_invoice(booking,body)


def new_booking_html(booking, kind, body):
    if not has_new_booking_format(booking,kind):
        return None
    lines = []
    for line in body.splitlines():
        if line.startswith('- '):
            lines.append('&#8226; '+str(escape(line[2:])))
        elif ': ' in line:
            label,value = line.split(': ',1)
            lines.append('<strong>'+str(escape(label))+':</strong> '+str(escape(value)))
        elif line in ('Rental Details','Additional Services','Invoice details'):
            lines.append('<strong>'+str(escape(line))+'</strong>')
        else:
            lines.append(str(escape(line)))
    return '<div dir="ltr" style="font:14px/1.6 Arial,sans-serif;text-align:left">'+'<br>'.join(lines)+'</div>'

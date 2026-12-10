from collections import defaultdict

from django.utils import timezone

from reconciliation.models import Row
from reconciliation.parsing import date_value, identifier

from .models import Booking


PAID = "Оплачено"
CANCELLED = "Отменён"
NO_SHOW = "Неявка"


def payment_label(batch):
    if batch.state != "CLOSED":
        return "Сверка в работе"
    if batch.supplier_paid:
        return PAID
    if batch.received > 0:
        return "Частично оплачено"
    if batch.invoice_number and batch.invoice_amount and batch.invoice_amount > 0:
        return "Ожидает оплаты"
    return "Оплата не подтверждена"


def _order_reference(order):
    return ("booking", order["booking"]) if order.get("booking") else ("excel", order["key"])


def _matches_report_dates(values, lines):
    dates = {(date_value(line.get("pickup")), date_value(line.get("return"))) for line in lines}
    dates.discard(("", ""))
    if len(dates) > 1:
        return False
    return all(
        not actual or not reported or actual == reported
        for pickup, end in dates
        for actual, reported in ((date_value(values["pickup"]), pickup), (date_value(values["return"]), end))
    )


def annotate_payments(orders, bookings, batches, *, pickup_date):
    by_number = defaultdict(dict)
    for order in orders:
        values = order["values"]
        booking = bookings.get(order.get("booking"))
        if booking:
            firm = booking.supplier.working_file_code or booking.supplier.supplier_code
            number = identifier(booking.supplier_booking_number)
        else:
            firm, number = values["firm"], identifier(values["number"])
        if number:
            by_number[firm, number][_order_reference(order)] = values

    payments = defaultdict(dict)
    accepted = Row.objects.filter(
        reconciliation_id__in=batches, decision__in=("INCLUDE", "DIRECT", "STATEMENT"),
    ).exclude(supplier_lines=[])
    for batch_id, booking_id, number, lines in accepted.values_list(
        "reconciliation_id", "booking_id", "number", "supplier_lines",
    ):
        if not lines:
            continue
        batch = batches[batch_id]
        if booking_id:
            reference = ("booking", str(booking_id))
        else:
            firm = batch.supplier.working_file_code or batch.supplier.supplier_code
            matching = by_number[firm, identifier(number)]
            if len(matching) != 1:
                continue
            reference, values = next(iter(matching.items()))
            if not _matches_report_dates(values, lines):
                continue
        payments[reference][batch.month] = payment_label(batch)

    now = timezone.now()
    for order in orders:
        booking = bookings.get(order.get("booking"))
        start = (booking.pickup_datetime if booking else None) or pickup_date(order["values"]["pickup"])
        evidence = payments[_order_reference(order)]
        paid_periods = [month for month, label in sorted(evidence.items()) if label == PAID]
        order["paid_period"] = "; ".join(month.strftime("%m.%Y") for month in paid_periods)
        if booking and booking.status == Booking.Status.NO_SHOW:
            order["payment_status"] = NO_SHOW
        elif order["values"]["status"] == CANCELLED or (booking and booking.status == Booking.Status.CANCELLED):
            order["payment_status"] = CANCELLED
        elif paid_periods:
            order["payment_status"] = PAID if len(paid_periods) == len(evidence) else "Оплачено за часть периодов"
        elif evidence:
            order["payment_status"] = evidence[max(evidence)]
        elif start and start > now:
            order["payment_status"] = "Предстоящая аренда"
        else:
            order["payment_status"] = "Оплата не подтверждена"

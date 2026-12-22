"""Private context for the operator. Matching a contact never merges customer records."""
from django.db.models import Exists, OuterRef, Q
from .attention import visible_bookings
from .models import Booking, BookingNote, BookingTask


def phone_key(value):
    digits = ''.join(c for c in value or '' if c.isdecimal())
    if digits.startswith('00'):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith('05'):
        digits = '972' + digits[1:]
    return digits if 8 <= len(digits) <= 15 else ''


def mark_customer_history(user, page):
    """One scoped query for the whole list. Only show exact customer matches here."""
    rows = list(page)
    if not rows:
        return
    orders = visible_bookings(user).filter(customer_id__in={r.customer_id for r in rows})
    statuses = orders.filter(
        Q(status=Booking.Status.NO_SHOW) | Q(followups__isnull=False)
    ).values_list('customer_id', 'status', 'followups__pk', 'followups__resolved_at')
    no_shows, issues, pending = set(), set(), set()
    for customer_id, status, task_id, closed in statuses:
        if status == Booking.Status.NO_SHOW:
            no_shows.add(customer_id)
        if task_id:
            issues.add(customer_id)
            if not closed:
                pending.add(customer_id)
    for record in rows:
        record.has_no_show = record.customer_id in no_shows
        record.has_tasks = record.customer_id in issues
        record.has_open_tasks = record.customer_id in pending


def customer_flags(user, customer=None, *, email='', phones=(), exclude=None):
    emails = {s.strip().casefold() for s in (email, customer.email if customer else '') if s}
    emails.discard('')
    numbers = {phone_key(p) for p in phones}
    if customer:
        numbers.update(phone_key(getattr(customer, f'phone_{i}')) for i in range(1, 4))
    numbers.discard('')
    if not (customer or emails or numbers):
        return {}
    relevant = visible_bookings(user).exclude(pk=exclude).filter(
        Q(status=Booking.Status.NO_SHOW) | Exists(BookingTask.objects.filter(booking_id=OuterRef('pk')))
        | Exists(BookingNote.objects.filter(booking_id=OuterRef('pk')))
    ).values('pk', 'booking_number', 'customer_id', 'status', 'customer_email_snapshot', 'customer__email',
             *[f'customer_phone_{i}_snapshot' for i in range(1, 4)], *[f'customer__phone_{i}' for i in range(1, 4)])
    no_shows, possible, ids = [], False, []
    for row in relevant:
        same = customer and row['customer_id'] == customer.pk
        if not same:
            matches = any((row[key] or '').strip().casefold() in emails for key in ('customer__email', 'customer_email_snapshot'))
            if not matches and not any(phone_key(row[key]) in numbers for key in row if 'phone_' in key):
                continue
        if row['status'] == Booking.Status.NO_SHOW:
            no_shows.append(row)
        possible |= not bool(same)
        ids.append(row['pk'])
    if not ids:
        return {}
    tasks = BookingTask.objects.filter(booking_id__in=ids).select_related('booking').order_by('-created_at')
    notes = BookingNote.objects.filter(booking_id__in=ids).select_related('booking').only(
        'text', 'supplier_name', 'reservation', 'vehicle', 'created_at', 'booking__booking_number')
    return {'no_shows': no_shows, 'possible': possible, 'tasks': list(tasks), 'notes': list(notes)}

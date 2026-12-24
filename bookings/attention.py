"""The operator's queue; reading it never changes booking prices."""
from django.db.models import Exists, Q, F, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from employees.models import Employee
from quotes.models import CustomerBookingLink
from .models import Booking, BookingTask, SupplierEmailDelivery


def review_option_id(link):
    value = link.draft_data.get('_option_id')
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and 0 < value < 2**63 else None


def _manages_all_bookings(user, employee):
    return user.is_superuser or (user.is_staff and employee is None) or (
        employee and employee.status == Employee.Status.ACTIVE
        and employee.role in [Employee.Role.OWNER_ADMIN, Employee.Role.ADMIN]
    )


def visible_bookings(user):
    bookings = Booking.objects.all()
    employee = Employee.objects.filter(login_user=user).first()
    if _manages_all_bookings(user, employee):
        return bookings
    if employee and employee.status != Employee.Status.ACTIVE:
        return bookings.none()
    return bookings.filter(Q(created_by_user=user) | Q(salesperson_employee__login_user=user))


def visible_customer_requests(user):
    requests = CustomerBookingLink.objects.all()
    employee = Employee.objects.filter(login_user=user).first()
    if _manages_all_bookings(user, employee):
        return requests
    if employee and employee.status != Employee.Status.ACTIVE:
        return requests.none()
    return requests.filter(quote__created_by_user=user)


def attention_customer_requests(user, *, dismissed=False):
    reviews = visible_customer_requests(user).filter(state__in=CustomerBookingLink.REVIEW_STATES, booking__isnull=True)
    latest = reviews.filter(quote_id=OuterRef('quote_id')).order_by('-created_at', '-pk')
    orders = Booking.all_objects.filter(source_quote_id=OuterRef('quote_id'))
    state = CustomerBookingLink.DISMISSED if dismissed else CustomerBookingLink.OWNER_REVIEW
    return reviews.filter(pk=Subquery(latest.values('pk')[:1]), state=state).filter(~Exists(orders)).order_by('quote__pickup_datetime', 'pk')


def attention_bookings(user):
    sent = SupplierEmailDelivery.objects.filter(
        booking_id=OuterRef('pk'), status__in=['SENT', 'MANUAL'], sent_at__isnull=False,
    ).order_by('-sent_at')
    return visible_bookings(user).filter(
        Q(status=Booking.Status.UPDATE_PENDING)
        | Q(status=Booking.Status.WAITING_CONFIRMATION, supplier_booking_number__regex=r'^\s*$')
        | Q(status=Booking.Status.DRAFT, source_quote_snapshot__owner_review=True,
            customer_booking_link__state__in=['SENDING', 'REVIEW'])
    ).annotate(waiting_since=Coalesce(Subquery(sent.values('sent_at')[:1]), 'updated_at')
    ).select_related('supplier', 'salesperson_employee', 'created_by_employee').prefetch_related('drivers').order_by(F('pickup_datetime').asc(nulls_last=True), 'pk')


def open_tasks(user):
    return BookingTask.objects.filter(booking__in=visible_bookings(user), resolved_at__isnull=True)


def attention_count(request):
    if not request.user.is_authenticated:
        return {}
    reviews = attention_customer_requests(request.user).count()
    due = open_tasks(request.user).filter(due__lte=timezone.localdate()).count()
    return {'booking_attention_count': attention_bookings(request.user).count() + reviews + due}

"""Operator-only status of the latest supplier message and initial customer notice."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from employees.models import Employee
from .attention import _manages_all_bookings
from .customer_submission_email import receipt_event, send_submission_receipt
from .models import Booking


def can_retry(user):
    return _manages_all_bookings(user, Employee.objects.filter(login_user=user).first())


def mail_panel(user, booking):
    deliveries = booking.supplier_deliveries.order_by('-created_at', '-pk')
    latest = deliveries.first()
    status = booking.submission_email_status
    event = receipt_event(booking, status)
    waiting = booking.status == Booking.Status.WAITING_CONFIRMATION
    missing = (not status and waiting and not booking.sub_agent_id and
               deliveries.filter(status__in=['SENT', 'MANUAL']).exists())
    retry = (status == 'FAILED' and waiting and event and booking.customer_email_snapshot
             and can_retry(user))
    return {'latest': latest, 'event': event, 'missing': missing, 'retry': retry}


@login_required
@require_POST
def retry_receipt(request, pk, event_id):
    from quotes.customer_booking import config
    if not can_retry(request.user):
        raise PermissionDenied
    booking = get_object_or_404(Booking.objects, pk=pk)
    event = receipt_event(booking, 'FAILED')
    result = None
    if event and event.pk == event_id and booking.customer_email_snapshot:
        delivery = booking.supplier_deliveries.filter(pk=event.changes.get('delivery_id'),
                                                       status__in=('SENT', 'MANUAL')).first()
        if delivery:
            result = send_submission_receipt(booking, delivery, config(), retry_event=event)
    if not result:
        messages.warning(request, 'Повторная отправка не выполнена. Проверьте статус заказа и письма.')
    return redirect('quotes:booking_detail', pk=pk)

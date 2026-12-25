"""Private counts of public calculations and their eventual outcomes."""
from datetime import timedelta
from smtplib import SMTPException

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db.models import Count, Q
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from bookings.models import Booking
from bookings.statistics import can_view_statistics
from .models import CustomerBookingSettings, WebsiteQuoteSubmission


def notify_offer(quote):
    submission = WebsiteQuoteSubmission.objects.filter(quote=quote, public_at__isnull=False)
    if not submission.filter(owner_notice='').update(owner_notice='SENDING'):
        return
    cfg = CustomerBookingSettings.objects.first()
    status = 'FAILED'
    if cfg and cfg.owner_email:
        url = cfg.public_base_url.rstrip('/') + reverse('quotes:inquiry_saved', args=[quote.quote_number])
        body = (f'{quote.pickup_city} · {timezone.localtime(quote.pickup_datetime):%d.%m.%Y %H:%M}\n'
                f'{quote.return_city} · {timezone.localtime(quote.return_datetime):%d.%m.%Y %H:%M}\n\n{url}')
        try:
            if send_mail(f'Оферта отправлена с сайта · {quote.quote_number}', body, None, [cfg.owner_email]):
                status = 'SENT'
        except (SMTPException, OSError, ValueError):
            pass
    submission.update(owner_notice=status)


@login_required
@never_cache
@require_GET
def report(request):
    if not can_view_statistics(request.user):
        raise PermissionDenied
    days = {'7': 7, '30': 30, '90': 90, 'all': None}.get(request.GET.get('days'), 30)
    rows = WebsiteQuoteSubmission.objects.filter(public_at__isnull=False)
    if days:
        rows = rows.filter(public_at__date__gte=timezone.localdate() - timedelta(days=days-1))
    orders = Booking.objects.filter(source_quote_id__in=rows.values('quote_id'))
    confirmed = [Booking.Status.CONFIRMED, Booking.Status.ACTIVE, Booking.Status.COMPLETED,
                 Booking.Status.SETTLED, Booking.Status.UPDATE_PENDING]
    totals = rows.aggregate(
        calculations=Count('pk'), missing=Count('pk', filter=Q(has_prices=False)),
        sent=Count('pk', filter=Q(email_state='SENT')),
        reviews=Count('pk', filter=Q(requested_review=True)),
        requests=Count('pk', filter=Q(requested_review=True) | Q(email_state='SENT')
                       | Q(quote_id__in=orders.values('source_quote_id'))),
    )
    totals.update(orders.aggregate(waiting=Count('pk', filter=Q(status=Booking.Status.WAITING_CONFIRMATION)),
                                   confirmed=Count('pk', filter=Q(status__in=confirmed))))
    alerts = rows.filter(Q(owner_notice__in=['FAILED', 'SENDING']) | Q(email_state='SENDING')
                         | Q(quote__customer_booking_links__draft_data___review_delivery='FAILED')).distinct()
    return render(request, 'quotes/website_report.html', {
        'totals': totals, 'days': days, 'alerts': alerts.select_related('quote').order_by('-public_at')[:30],
        'public_url': request.build_absolute_uri(reverse('quotes:website_quote')),
    })

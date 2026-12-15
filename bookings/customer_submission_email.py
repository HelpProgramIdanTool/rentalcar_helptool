"""Build the customer receipt for a request awaiting supplier confirmation."""
import json
from pathlib import Path
from smtplib import SMTPException
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.template.loader import render_to_string
from django.utils import timezone

from quotes.country_rules import country_code
from suppliers.models import SupplierLocation

from .models import Booking, BookingHistoryEvent


COPY_PATH = Path(__file__).resolve().parents[1] / 'quotes' / 'booking_submission_copy_he.json'


def load_submission_copy():
    return json.loads(COPY_PATH.read_text(encoding='utf-8'))


def payment_on_pickup_for(booking):
    snapshot = booking.source_quote_snapshot
    if country_code(booking.pickup_country) != 'PL' or snapshot.get('prepayment_notice'):
        return False
    if booking.pickup_location:
        return not booking.pickup_location.requires_prepayment
    city = snapshot.get('request', {}).get('pickup_city')
    if not city:
        return False
    locations = booking.supplier.locations.filter(city__iexact=city, is_active=True, supports_pickup=True)
    return (
        locations.filter(location_type__in=(SupplierLocation.LocationType.BRANCH, SupplierLocation.LocationType.AIRPORT)).exists()
        and not locations.filter(requires_prepayment=True).exists()
    )


def submission_email(booking, copy, recipient, *, reply_to='', payment_on_pickup=False, is_test=False):
    request = booking.source_quote_snapshot.get('request', {})
    pickup_service = request.get('pickup_service')
    return_service = request.get('return_service')
    city = request.get('pickup_city') or (booking.pickup_location.city if booking.pickup_location else '')
    location_parts = [city, copy['locations'].get(pickup_service, '')]
    if pickup_service == 'ADDRESS':
        location_parts.extend([booking.hotel_name, booking.pickup_address])
    elif booking.pickup_location:
        location_parts.append(booking.pickup_location.location_name)
    location = ' · '.join(dict.fromkeys(filter(None, location_parts)))

    details = []
    for key, value, direction in (
        ('number', booking.booking_number, 'ltr'),
        ('supplier', booking.supplier.supplier_name, 'auto'),
        ('pickup', booking.pickup_datetime, 'ltr'),
        ('return', booking.return_datetime, 'ltr'),
        ('location', location, 'auto'),
    ):
        if not value:
            continue
        if key in ('pickup', 'return'):
            value = timezone.localtime(value).strftime('%d.%m.%Y %H:%M')
        details.append({'label': copy['summary'][key], 'value': value, 'direction': direction})

    video_url = copy.get('video', {}).get('url', '')
    video = urlsplit(video_url)
    if video.scheme != 'https' or not video.netloc or video.username or video.password:
        video_url = ''
    context = {
        'copy': copy, 'details': details, 'is_test': is_test, 'video_url': video_url,
        'payment_on_pickup': payment_on_pickup,
        'address_pickup': pickup_service == 'ADDRESS',
        'airport_return': return_service == 'AIRPORT',
    }
    subject = ('[בדיקה] ' if is_test else '') + copy['subject']
    message = EmailMultiAlternatives(
        subject=subject, body=render_to_string('bookings/customer_submission_email.txt', context).strip(),
        to=[recipient], reply_to=[reply_to] if reply_to else [],
    )
    message.attach_alternative(render_to_string('bookings/customer_submission_email.html', context), 'text/html')
    return message


def send_submission_receipt(booking, delivery, cfg):
    """Send once after a new supplier transmission has been recorded."""
    if (delivery.status not in ('SENT', 'MANUAL') or delivery.booking_id != booking.pk
            or not cfg or not cfg.submission_email_copy
            or getattr(settings, 'WORK_MAIL_MODE', 'live') != 'live'
            or any(word in settings.MAILERS['default']['BACKEND'] for word in ('console', 'dummy'))):
        return
    # A supplier switch can put an existing reservation back in draft.
    if booking.amendments.filter(before__fields__supplier_booking_number__isnull=False).exclude(
        before__fields__supplier_booking_number='',
    ).exists():
        return
    order = Booking.all_objects.filter(pk=booking.pk)
    state = Booking.SubmissionEmailStatus
    if not order.filter(submission_email_status='', status=Booking.Status.WAITING_CONFIRMATION,
                        is_archived=False).update(submission_email_status=state.SENDING):
        return

    recipient = booking.customer_email_snapshot.strip()
    try:
        validate_email(recipient)
        message = submission_email(
            booking, cfg.submission_email_copy, recipient, reply_to=cfg.owner_email,
            payment_on_pickup=payment_on_pickup_for(booking),
        )
        if message.send() != 1:
            raise SMTPException('No message accepted')
    except (SMTPException, OSError, ValidationError, TypeError, ValueError, KeyError):
        status = state.FAILED
        description = 'Customer booking receipt delivery not confirmed'
    else:
        status = state.SENT
        description = 'Customer booking receipt sent'
    order.update(submission_email_status=status)
    booking.log_history(BookingHistoryEvent.EventType.NOTE, description, changes={'delivery_id': delivery.pk})

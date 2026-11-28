"""Reserve a supplier send once, even when two browser pages use different tokens."""
from .models import Booking, SupplierEmailDelivery
from django.db import transaction
from config.email_addresses import parse_email_addresses


def reserve_supplier_delivery(booking, user, token, message, *, allow_resend=False):
    recipients = sorted(address.lower() for address in parse_email_addresses(message['recipient']))
    with transaction.atomic():
        # Serialise requests for this booking; do not hold the lock during SMTP.
        Booking.objects.select_for_update().get(pk=booking.pk)
        if SupplierEmailDelivery.objects.filter(token=token).exists():
            return None, 'processed'
        previous = SupplierEmailDelivery.objects.filter(
            booking=booking, subject=message['subject'], body=message['body'],
        ).order_by('-pk')
        duplicate = False
        for delivery in previous:
            if sorted(address.lower() for address in parse_email_addresses(delivery.recipient)) != recipients:
                continue
            if delivery.status == 'SENDING':
                return None, 'sending'
            duplicate = True
        if duplicate and not allow_resend:
            return None, 'duplicate'
        delivery = SupplierEmailDelivery.objects.create(
            token=token, booking=booking, created_by=user, **message)
        return delivery, ''

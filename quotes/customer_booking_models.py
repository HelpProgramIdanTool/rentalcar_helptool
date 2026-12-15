"""Private customer links and editable settings for booking an emailed offer."""
import uuid
from django.db import models


class CustomerBookingSettings(models.Model):
    enabled = models.BooleanField(default=False)
    public_base_url = models.URLField(blank=True)
    owner_email = models.EmailField(blank=True)
    email_owner_on_review = models.BooleanField(default=False, verbose_name='Уведомлять Идана о новых заявках по email')
    wording = models.JSONField(default=dict)
    submission_email_copy = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return 'Customer booking configuration'


class CustomerBookingLink(models.Model):
    OWNER_REVIEW = 'OWNER_REVIEW'
    DISMISSED = 'DISMISSED'
    REVIEW_STATES = (OWNER_REVIEW, DISMISSED)

    class SubmissionEmailStatus(models.TextChoices):
        SENDING = 'SENDING', 'Sending'
        SENT = 'SENT', 'Sent'
        FAILED = 'FAILED', 'Delivery not confirmed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    quote = models.ForeignKey('quotes.Quote', on_delete=models.CASCADE, related_name='customer_booking_links')
    token_digest = models.CharField(max_length=64, unique=True)
    baseline = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    revoked = models.BooleanField(default=False)
    booking = models.OneToOneField('bookings.Booking', on_delete=models.PROTECT, null=True, blank=True,
                                  related_name='customer_booking_link')
    state = models.CharField(max_length=20, default='OPEN')
    draft_data = models.JSONField(default=dict, blank=True)
    submission_email_status = models.CharField(max_length=10, choices=SubmissionEmailStatus, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['quote'], condition=models.Q(revoked=False),
                                               name='one_active_customer_booking_link')]

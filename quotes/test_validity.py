from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.template.loader import render_to_string

from customers.models import Customer
from .models import Quote, QuoteTemplate
from .views import _quote_preview_context


class OfferValidityTests(TestCase):
    def test_customer_price_guarantee_uses_database_wording_and_selected_days(self):
        QuoteTemplate.objects.update_or_create(language='English', defaults={
            'is_active': True, 'presentation': {'price_guarantee': 'TEST-PRICE held for {days} days.'}})
        self.quote.language = 'English'
        for days in (7, 10, 14):
            self.quote.validity_days = days
            for email in (False, True):
                context = _quote_preview_context(self.quote, is_email=email)
                expected = f'TEST-PRICE held for {days} days.'
                self.assertIn(expected, render_to_string('quotes/quote_preview.html', context))
                self.assertIn(expected, render_to_string('quotes/quote_email.txt', context))

    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('owner', password='test')
        self.agent = get_user_model().objects.create_user('agent', password='test')
        customer = Customer.objects.create(first_name='TEST')
        start = timezone.now() + timedelta(days=30)
        self.quote = Quote.objects.create(customer=customer, pickup_datetime=start,
            return_datetime=start + timedelta(days=3))
        self.url = reverse('quotes:quote_validity', args=[self.quote.quote_number])

    def test_default_and_owner_choice_are_saved_per_offer(self):
        self.assertEqual(self.quote.validity_days, 7)
        self.client.force_login(self.owner)
        for days in (10, 14, 7):
            self.assertEqual(self.client.post(self.url, {'validity_days':days}).status_code, 302)
            self.quote.refresh_from_db()
            self.assertEqual(self.quote.validity_days, days)
            self.assertIsNone(self.quote.valid_until)
        self.client.post(self.url, {'validity_days': 7})
        self.assertEqual(self.quote.edits.count(), 3)

    def test_agent_cannot_change_validity_even_by_direct_post(self):
        self.client.force_login(self.agent)
        self.assertEqual(self.client.post(self.url, {'validity_days':14}).status_code, 403)
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.validity_days, 7)

    def test_invalid_choice_does_not_change_offer(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.url, {'validity_days':365}).status_code, 400)
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.validity_days, 7)

    def test_changing_sent_offer_keeps_original_start(self):
        issued = timezone.now() - timedelta(days=2)
        self.quote.valid_until = issued + timedelta(days=7)
        self.quote.save()
        self.client.force_login(self.owner)
        self.client.post(self.url, {'validity_days':14})
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.valid_until, issued + timedelta(days=14))

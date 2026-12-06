import importlib
from types import SimpleNamespace
from django.apps import apps
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from suppliers.models import OfferCity, RentalCountry
from .location_catalog import city_choices
from .models import CustomerBookingSettings


class CityChoicesTests(SimpleTestCase):
    def test_import_accepts_new_program_city_without_treating_it_as_other(self):
        from .inquiry_import import parse_inquiry
        from .test_inquiry_import import SAMPLE
        text = SAMPLE.replace('קרקוב', 'TEST-NEW-CITY')
        data, _, _ = parse_inquiry(text, city_names=['TEST-NEW-CITY'])
        self.assertEqual(data['pickup_city'], 'TEST-NEW-CITY')
        self.assertEqual(data['return_city'], 'TEST-NEW-CITY')

    def test_inactive_configured_city_does_not_reappear_from_legacy_list(self):
        cities = [SimpleNamespace(name='OLD', label='OLD LABEL', is_active=False),
                  SimpleNamespace(name='NEW', label='TEST PUBLIC LABEL', is_active=True)]
        self.assertEqual(city_choices([('', 'CHOOSE'), ('OTHER', 'OTHER'), ('OLD', 'OLD')], cities),
                         [('', 'CHOOSE'), ('OTHER', 'OTHER'), ('NEW', 'TEST PUBLIC LABEL')])


class PublicLocationsTests(TestCase):
    def test_public_catalog_uses_database_labels_and_does_not_export_private_settings(self):
        RentalCountry.objects.update_or_create(code='PL', defaults={'name': 'TEST COUNTRY', 'aliases': []})
        OfferCity.objects.update_or_create(name='TEST-CITY', defaults={'label': 'TEST CITY LABEL', 'country': 'PL', 'is_active': True})
        OfferCity.objects.update_or_create(name='Warszawa', defaults={'label': 'INACTIVE CITY', 'country': 'PL', 'is_active': False})
        config = CustomerBookingSettings.objects.first() or CustomerBookingSettings()
        config.owner_email = 'PRIVATE@example.invalid'
        config.wording = {'English': {'locations': {'choose': 'TEST CHOOSE'}, 'private': 'PRIVATE WORDING'}}
        config.save()
        response = self.client.get(reverse('quotes:public_locations'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn({'value': 'TEST-CITY', 'label': 'TEST CITY LABEL', 'foreign': False}, data['cities'])
        self.assertNotIn('Warszawa', [c['value'] for c in data['cities']])
        self.assertEqual(data['wording']['English']['choose'], 'TEST CHOOSE')
        self.assertNotContains(response, 'PRIVATE')
        self.assertIn('public', response['Cache-Control'])
        self.assertEqual(self.client.post(reverse('quotes:public_locations')).status_code, 405)

    def test_wording_migration_preserves_custom_text_and_enabled_state(self):
        config = CustomerBookingSettings.objects.first() or CustomerBookingSettings()
        config.enabled = False
        config.wording = {'English': {'csrf_error': 'TEST CUSTOM', 'locations': {'choose': 'TEST CUSTOM CITY'}}}
        config.save()
        migration = importlib.import_module('quotes.migrations.0040_customer_booking_form_help')
        migration.add_wording(apps, None)
        config.refresh_from_db()
        self.assertFalse(config.enabled)
        self.assertEqual(config.wording['English']['csrf_error'], 'TEST CUSTOM')
        self.assertEqual(config.wording['English']['locations']['choose'], 'TEST CUSTOM CITY')
        self.assertIn('AIRPORT', config.wording['English']['locations'])
        self.assertIn('driver_exception', config.wording['English'])

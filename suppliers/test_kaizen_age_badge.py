from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from django.test import TestCase
from suppliers.models import Supplier


class KaizenAgeBadgeTests(TestCase):
    def test_badge_is_added_once_in_every_language_without_replacing_other_badges(self):
        migration = import_module('suppliers.migrations.0066_kaizen_vehicle_age_badge')
        supplier = Supplier.objects.create(supplier_code='TEST-K', supplier_name='Kaizen Rent',
            offer_badges={'Hebrew': ['TEST-EXISTING'], 'Russian': ['TEST-OTHER']})
        other = Supplier.objects.create(supplier_code='TEST-OTHER', supplier_name='TEST OTHER',
            offer_badges={'English': ['TEST-KEEP']})
        for _ in range(2):
            migration.add_badge(apps, SimpleNamespace(connection=connection))
        supplier.refresh_from_db()
        other.refresh_from_db()
        self.assertIn('TEST-EXISTING', supplier.offer_badges['Hebrew'])
        self.assertIn('TEST-OTHER', supplier.offer_badges['Russian'])
        for language, badge in migration.BADGES.items():
            self.assertEqual(supplier.offer_badges[language].count(badge), 1)
        self.assertEqual(other.offer_badges, {'English': ['TEST-KEEP']})

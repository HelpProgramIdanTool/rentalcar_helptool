from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

from django.test import SimpleTestCase


class InsuranceBadgeMigrationTests(SimpleTestCase):
    def test_adds_missing_languages_preserves_custom_badges_and_is_repeatable(self):
        migration = import_module('suppliers.migrations.0067_offer_insurance_badges')
        supplier = SimpleNamespace(offer_badges={
            'English': ['TEST-AGE', 'Custom insurance guarantee'],
            'Hebrew': ['TEST-AGE-HE'],
        }, save=Mock())
        model = Mock()
        model.objects.using.return_value.filter.return_value = [supplier]
        apps = Mock()
        apps.get_model.return_value = model
        schema = SimpleNamespace(connection=SimpleNamespace(alias='default'))
        migration.add_badges(apps, schema)
        migration.add_badges(apps, schema)
        self.assertEqual(supplier.offer_badges['English'],
                         ['TEST-AGE', 'Custom insurance guarantee'])
        self.assertEqual(supplier.offer_badges['Hebrew'],
                         ['TEST-AGE-HE', migration.BADGES['Hebrew']])
        for language in ('Polish', 'Russian'):
            self.assertEqual(supplier.offer_badges[language], [migration.BADGES[language]])
        model.objects.using.return_value.filter.assert_called_with(
            supplier_name__in=['MM Cars', 'Kaizen Rent', 'One Rent', 'Car Free'])

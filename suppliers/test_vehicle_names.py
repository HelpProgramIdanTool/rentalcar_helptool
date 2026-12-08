from importlib import import_module
from types import SimpleNamespace
from django.apps import apps
from django.db import connection
from django.test import SimpleTestCase, TestCase
from quotes.models import Quote, QuoteOption, QuoteTemplate
from .models import Supplier, VehicleGroup


class VehicleNameSmallTests(SimpleTestCase):
    def test_customer_and_supplier_names_read_configured_data(self):
        supplier = Supplier(supplier_name='TEST SUPPLIER')
        group = VehicleGroup(supplier=supplier,group_name='INTERNAL',group_code='TEST',
            customer_name_he='TEST-NINE-SEATS-HE',customer_name_en='TEST-NINE-SEATS-EN')
        option = QuoteOption(quote=Quote(language='Hebrew'),vehicle_group=group,
            vehicle_group_name_snapshot='OLD INTERNAL',calculation_snapshot={'hebrew_vehicle_class':'OLD'})
        self.assertEqual(option.customer_vehicle_name,'TEST-NINE-SEATS-HE')
        option.quote.language='English'
        self.assertEqual(option.customer_vehicle_name,'TEST-NINE-SEATS-EN')
        self.assertIn('TEST-NINE-SEATS-EN',str(group))
        group.customer_name_en=''
        self.assertEqual(group.supplier_display_name,'INTERNAL')


class VehicleNameCorrectionTests(TestCase):
    def test_only_confirmed_groups_change_and_translation_is_repeatable(self):
        supplier,_=Supplier.objects.get_or_create(supplier_name='Kaizen Rent',defaults={'supplier_code':'TEST'})
        groups=[]
        for code in ('FVMR','FVAR','OTHER'):
            group,_=VehicleGroup.objects.get_or_create(supplier=supplier,group_code=code,defaults={'group_name':'TEST-ORIGINAL'})
            groups.append(group)
        migration=import_module('suppliers.migrations.0068_kaizen_nine_seat_names')
        schema=SimpleNamespace(connection=connection)
        migration.correct_names(apps,schema)
        migration.correct_names(apps,schema)
        for group in groups[:2]:
            group.refresh_from_db()
            self.assertEqual(group.seats,9)
            self.assertEqual(group.customer_name_he,migration.NAMES[group.group_code][1])
            self.assertEqual(group.customer_name_en,migration.NAMES[group.group_code][2])
        groups[2].refresh_from_db()
        self.assertEqual(groups[2].group_name,'TEST-ORIGINAL')

    def test_russian_and_polish_names_read_template_translations(self):
        group=VehicleGroup(customer_name_he='TEST HE NINE',customer_name_en='TEST EN NINE')
        for language,source in [('Russian','TEST HE NINE'),('Polish','TEST EN NINE')]:
            QuoteTemplate.objects.filter(language=language).update(is_active=False)
            QuoteTemplate.objects.create(name='TEST '+language,language=language,is_active=True,
                presentation={'translations':{source:'TEST '+language+' NINE SEATS'}})
            option=QuoteOption(quote=Quote(language=language),vehicle_group=group,calculation_snapshot={})
            self.assertEqual(option.customer_vehicle_name,'TEST '+language+' NINE SEATS')

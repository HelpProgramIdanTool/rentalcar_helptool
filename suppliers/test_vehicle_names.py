from importlib import import_module
from types import SimpleNamespace
from django.apps import apps
from django.db import connection
from django.test import SimpleTestCase, TestCase
from quotes.forms import vehicle_group_section
from quotes.inquiry_import import suitable_group
from quotes.models import Quote, QuoteOption, QuoteTemplate
from .form_categories import LEGACY_NINE_SEAT_CATEGORY, NINE_SEAT_CATEGORY, category_map
from .models import FormVehicleCategory, Supplier, VehicleComparisonClass, VehicleGroup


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

    def test_r_groups_move_from_legacy_eight_nine_and_seven_seat_choices(self):
        kaizen = Supplier.objects.create(supplier_name='Kaizen Rent', supplier_code='KAIZEN')
        one_rent = Supplier.objects.create(supplier_name='One Rent', supplier_code='ONE')
        car_free = Supplier.objects.create(supplier_name='Car Free', supplier_code='CARFREE')
        legacy = FormVehicleCategory.objects.create(name=LEGACY_NINE_SEAT_CATEGORY)
        seven = FormVehicleCategory.objects.create(name='רכב של 7 מקומות')
        seven_comparison = VehicleComparisonClass.objects.get(code='SUV_7_AUTO')
        kaizen_r = VehicleGroup.objects.create(supplier=kaizen, group_code='FVMR',
            group_name='TEST R', transmission='MANUAL')
        one_r = VehicleGroup.objects.create(supplier=one_rent, group_code='FVAR',
            group_name='TEST 7 SEATS', transmission='AUTOMATIC', seats=7, body_type='SUV')
        one_v = VehicleGroup.objects.create(supplier=one_rent, group_code='PVAD',
            group_name='TEST 8 SEATS', transmission='AUTOMATIC', seats=8)
        free_r = VehicleGroup.objects.create(supplier=car_free, group_code='BUS-9-SEATER-AUTOMATIC',
            group_name='TEST BUS', transmission='AUTOMATIC')
        actual_seven = VehicleGroup.objects.create(supplier=one_rent, group_code='SVAD',
            group_name='TEST REAL SEVEN', seats=7, transmission='AUTOMATIC')
        legacy.vehicle_groups.add(one_v)
        seven.vehicle_groups.add(one_r, actual_seven)
        seven_comparison.vehicle_groups.add(one_r, actual_seven)

        migration = import_module('suppliers.migrations.0069_nine_seat_vehicle_groups')
        schema = SimpleNamespace(connection=connection)
        migration.correct_groups(apps, schema)
        migration.correct_groups(apps, schema)
        mapping = category_map()
        expected = {group.pk for group in (kaizen_r, one_r, one_v, free_r)}
        self.assertEqual(mapping[NINE_SEAT_CATEGORY], expected)
        self.assertEqual(mapping[LEGACY_NINE_SEAT_CATEGORY], expected)
        self.assertEqual(mapping[seven.name], {actual_seven.pk})
        self.assertEqual(set(seven_comparison.vehicle_groups.values_list('pk', flat=True)), {actual_seven.pk})
        for group in (kaizen_r, one_r, one_v, free_r):
            with self.subTest(group=group.group_code):
                group.refresh_from_db()
                self.assertEqual(group.seats, 9)
                self.assertEqual(vehicle_group_section(group), 'NINE_SEAT')
                self.assertIn('כולל נהג', group.customer_name_he)
                self.assertIn('including driver', group.customer_name_en)
                self.assertTrue(suitable_group(group, {'passengers': 9, 'automatic': False,
                    'categories': [LEGACY_NINE_SEAT_CATEGORY]}, mapping))
                option = QuoteOption(quote=Quote(language='English'), vehicle_group=group,
                    vehicle_group_name_snapshot='TEST OLD 8/9')
                self.assertEqual(option.customer_vehicle_name, group.customer_name_en)
        self.assertEqual(kaizen_r.comparison_classes.get().code, 'PASSENGER_VAN_MANUAL')
        self.assertEqual(one_r.comparison_classes.get().code, 'PASSENGER_VAN_AUTO')
        actual_seven.refresh_from_db()
        self.assertEqual(actual_seven.seats, 7)

    def test_nine_seat_fallback_respects_confirmed_capacity(self):
        requirements = {'passengers': 7, 'automatic': True, 'categories': [NINE_SEAT_CATEGORY]}
        # A category can also be evaluated before a database mapping is loaded.
        group = SimpleNamespace(seats=9, transmission='AUTOMATIC',
            comparison_classes=SimpleNamespace(all=lambda: [SimpleNamespace(code='SUV_7_AUTO')]))
        self.assertTrue(suitable_group(group, requirements))
        self.assertFalse(suitable_group(group, {**requirements, 'categories': ['רכב של 7 מקומות']}))

from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace
from django.apps import apps
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from customers.models import Customer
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
    def test_short_titles_follow_supplier_mapping_and_preserve_original_offer(self):
        from .models import WebsiteVehicleCategory, WebsiteVehicleGroup
        migration = import_module('suppliers.migrations.0074_short_passenger_group_titles')
        one = Supplier.objects.create(supplier_name='One Rent', supplier_code='TEST-ONE')
        kaizen = Supplier.objects.create(supplier_name='Kaizen Rent', supplier_code='TEST-K')
        mm = Supplier.objects.create(supplier_name='MM Cars', supplier_code='TEST-MM')
        mappings = [
            (one, 'FVAR', 7, 'seven-seat-suv'), (one, 'SVAD', 7, 'seven-seat-minivan'),
            (one, 'PVAD', 9, 'nine-seat-minibus'), (kaizen, 'FVAR', 9, 'nine-seat-minibus'),
            (mm, 'R', 9, 'nine-seat-minibus'),
        ]
        groups = []
        for supplier, code, seats, category in mappings:
            group = VehicleGroup.objects.create(supplier=supplier, group_code=code, seats=seats,
                group_name='TEST', transmission='AUTOMATIC')
            groups.append(group)
            WebsiteVehicleGroup.objects.create(vehicle_group=group,
                category=WebsiteVehicleCategory.objects.get(code=category), seats=seats)
        old = FormVehicleCategory.objects.create(name='מיניבוס 9 מקומות כולל נהג')
        old.vehicle_groups.add(groups[-1])
        for language in ('Russian', 'Polish'):
            QuoteTemplate.objects.update_or_create(language=language, defaults={'is_active': True,
                'presentation': {'translations': {'TEST': 'TEST SAVED'}}})
        for _ in range(2):
            migration.short_titles(apps, SimpleNamespace(connection=connection))
        self.assertEqual(category_map()[NINE_SEAT_CATEGORY], {groups[-1].pk})
        for group, (_, code, seats, category) in zip(groups, mappings):
            group.refresh_from_db()
            self.assertEqual((group.group_code, group.seats), (code, seats))
            for language, title in zip(('Hebrew','English','Russian','Polish'), migration.TITLES[category]):
                option = QuoteOption(quote=Quote(language=language), vehicle_group=group)
                self.assertTrue(option.customer_vehicle_name.startswith(title), (code, language, option.customer_vehicle_name))
        snapshot = {'website_presentation': {'title': '9-seat minibus including driver · Automatic'}}
        option = QuoteOption(quote=Quote(language='English'), vehicle_group=groups[-1], calculation_snapshot=snapshot)
        self.assertEqual(option.customer_vehicle_name, '9-seat minibus · Automatic')
        self.assertEqual(option.calculation_snapshot['website_presentation']['title'], '9-seat minibus including driver · Automatic')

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

    def test_one_rent_fvar_returns_to_seven_seats_and_old_incorrect_offers_require_review(self):
        kaizen = Supplier.objects.create(supplier_name='Kaizen Rent', supplier_code='KAIZEN')
        one_rent = Supplier.objects.create(supplier_name='One Rent', supplier_code='ONE')
        passenger_van = VehicleComparisonClass.objects.get(code='PASSENGER_VAN_AUTO')
        one_fvar = VehicleGroup.objects.create(supplier=one_rent, group_code='FVAR',
            group_name='TEST SUV', seats=9, body_type='MINIVAN', category='NINE_SEAT', transmission='AUTOMATIC')
        one_pvad = VehicleGroup.objects.create(supplier=one_rent, group_code='PVAD',
            group_name='TEST MINIBUS', seats=9, category='NINE_SEAT', transmission='AUTOMATIC')
        kaizen_fvar = VehicleGroup.objects.create(supplier=kaizen, group_code='FVAR',
            group_name='TEST R', seats=9, category='NINE_SEAT', transmission='AUTOMATIC')
        passenger_van.vehicle_groups.add(one_fvar, one_pvad, kaizen_fvar)
        nine = FormVehicleCategory.objects.create(name='מיניבוס 9 מקומות כולל נהג')
        seven = FormVehicleCategory.objects.create(name='רכב של 7 מקומות')
        nine.vehicle_groups.add(one_fvar, one_pvad, kaizen_fvar)

        now = timezone.now()
        customer = Customer.objects.create(first_name='TEST CAPACITY')
        dates = {'pickup_datetime': now + timedelta(days=2), 'return_datetime': now + timedelta(days=3)}
        draft = Quote.objects.create(customer=customer, **dates)
        draft.requested_vehicle_groups.add(one_fvar)
        draft.requested_vehicle_classes.add(passenger_van)
        sent = Quote.objects.create(customer=customer, status=Quote.Status.SENT, **dates)
        migration = import_module('suppliers.migrations.0070_restore_one_rent_fvar_seven_seats')
        old_snapshot = {'hebrew_vehicle_class': migration.INCORRECT_TITLE, 'base': '100'}
        incorrect = QuoteOption.objects.create(quote=sent, supplier=one_rent, vehicle_group=one_fvar,
            comparison_class=passenger_van, total_price_gross=100, calculation_snapshot=old_snapshot)
        correct = QuoteOption.objects.create(quote=sent, supplier=one_rent, vehicle_group=one_pvad,
            comparison_class=passenger_van, total_price_gross=100, calculation_snapshot=old_snapshot)

        schema = SimpleNamespace(connection=connection)
        migration.restore_one_rent_fvar(apps, schema)
        migration.restore_one_rent_fvar(apps, schema)
        one_fvar.refresh_from_db()
        self.assertEqual((one_fvar.seats, one_fvar.body_type, vehicle_group_section(one_fvar)),
            (7, 'SUV', 'SEVEN_SEAT'))
        self.assertEqual(one_fvar.comparison_classes.get().code, 'SUV_7_AUTO')
        self.assertEqual(set(draft.requested_vehicle_classes.values_list('code', flat=True)),
            {'SUV_7_AUTO', 'PASSENGER_VAN_AUTO'})
        mapping = category_map()
        self.assertEqual(mapping[seven.name], {one_fvar.pk})
        self.assertEqual(mapping[NINE_SEAT_CATEGORY], {one_pvad.pk, kaizen_fvar.pk})
        for group in (one_pvad, kaizen_fvar):
            group.refresh_from_db()
            self.assertEqual(group.seats, 9)
            self.assertEqual(group.comparison_classes.get().code, 'PASSENGER_VAN_AUTO')
        incorrect.refresh_from_db()
        correct.refresh_from_db()
        self.assertEqual(incorrect.calculation_snapshot, {**old_snapshot, 'requires_manual_booking': True})
        self.assertEqual(incorrect.total_price_gross, 100)
        self.assertEqual(correct.calculation_snapshot, old_snapshot)
        self.assertEqual(incorrect.customer_vehicle_name, migration.TITLE_EN)

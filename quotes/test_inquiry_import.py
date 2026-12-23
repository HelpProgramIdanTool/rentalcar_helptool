from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .inquiry_import import parse_inquiry, suitable_group
from .models import Quote
from suppliers.models import (
    FormVehicleCategory, PriceDayRange, PriceList, PriceSeason, Supplier, VehicleGroup, VehicleRate,
    WebsiteVehicleCategory, WebsiteVehicleGroup,
)


SAMPLE = '''מספר פנייה: TEST-123
שם: Test Person
טלפון / וואטסאפ: 123456789
דוא״ל: test@example.com
כל נהג מעל גיל 24 ועם לפחות שנה רישיון: כן
קבלת הרכב:
עיר: קרקוב
מקום: שדה תעופה
תאריך: 2026-09-26
שעה: 15:00
החזרת הרכב:
עיר: קרקוב
מקום: שדה תעופה
תאריך: 2026-10-03
שעה: 11:30
מספר נוסעים כולל הנהג: 6
מספר מזוודות משוער: 5
תיבת הילוכים: אוטומטית בלבד
קבוצות רכב שנבחרו:
- רכב סטיישן
- רכב של 7 מקומות
- רכב 8/9 מקומות
יציאה מחוץ לפולין:
לא
כיסאות / בוסטרים: לא
מספר כיסאות / בוסטרים:
GPS: לא
שרשראות שלג: לא
הערות הלקוח:
ילדים; מביאים כיסא תינוק אחד
'''


COMPACT_SAMPLE = '''שם ושם משפחה: Test Customer

קבלת הרכב: Kraków · שדה תעופה · 11/08/2027 10:00
החזרת הרכב: Kraków · שדה תעופה · 22/08/2027 16:00

ימי השכרה: 12

קבוצות רכב: מיניוואן עם 7 מקומות · רכב 9 מקומות · רכבים מיוחדים

תוספות: כיסאות / בוסטרים × 3 · יציאה מחוץ לפולין — סלובקיה

מה חשוב ללקוח: מחיר נמוך, פיקדון נמוך, רכב גדול יותר, נוחות

פתיחת הבקשה המלאה: https://example.invalid/wp-admin/post.php?post=123&action=edit
'''


class ParserTests(SimpleTestCase):
    def test_compact_driver_rows_precede_notes_and_preserve_zero_months(self):
        raw = '\u200f' + COMPACT_SAMPLE.replace('ימי השכרה: 12', 'ימי השכרה: 12\n'
            '**נהגים צעירים או חדשים:** 2\nנהג 1: גיל 21 · ותק רישיון בחודשים: 18\n'
            'נהג 2: גיל 32 · ותק רישיון בחודשים: \u200e0\u200f\n')
        data, _, warnings = parse_inquiry(raw)
        self.assertEqual(data['driver_count'], 2)
        self.assertEqual(data['driver_requirements'], {'exception': True, 'drivers': [
            {'age': 21, 'license_months': 18}, {'age': 32, 'license_months': 0}]})
        self.assertFalse(any('возраст и стаж' in w for w in warnings))

    def test_compact_driver_normal_and_incomplete_declarations(self):
        def read(block):
            return parse_inquiry(COMPACT_SAMPLE.replace('ימי השכרה: 12', 'ימי השכרה: 12\n' + block))
        label = 'נהגים צעירים או חדשים: '
        standard, _, _ = read(label + 'אין')
        self.assertEqual(standard['driver_requirements'], {'exception': False, 'drivers': []})
        for block in (label + 'יש לבדוק', label + '2\nנהג 1: גיל 21 · ותק רישיון בחודשים: 18',
                      label + '1\nנהג 1: גיל 24 · ותק רישיון בחודשים: 12',
                      label + '1\nהערות הלקוח:\nנהג 1: גיל 21 · ותק רישיון בחודשים: 18'):
            with self.subTest(block=block):
                data, _, warnings = read(block)
                self.assertEqual(data['driver_requirements'], {'exception': True, 'drivers': []})
                self.assertTrue(any('до расчёта' in w for w in warnings))

    def test_compact_request_imports_route_and_extras_without_guessing_details(self):
        data, requirements, warnings = parse_inquiry(COMPACT_SAMPLE)
        self.assertEqual(data['full_name'], 'Test Customer')
        self.assertEqual((data['pickup_city'], data['return_city']), ('Kraków', 'Kraków'))
        self.assertEqual((data['pickup_service'], data['return_service']), ('AIRPORT', 'AIRPORT'))
        self.assertEqual((data['pickup_date'], data['pickup_time']), ('11.08.2027', '10:00'))
        self.assertEqual((data['return_date'], data['return_time']), ('22.08.2027', '16:00'))
        self.assertEqual(data['extra_choices'], ['CHILD_SEAT'])
        self.assertEqual(data['child_seat_quantity'], '3')
        self.assertTrue(data['cross_border_requested'])
        self.assertEqual(data['customer_notes'], COMPACT_SAMPLE)
        self.assertEqual(data['preferred_language'], '')
        self.assertEqual(data['email'], '')
        self.assertEqual(data['driver_requirements'], {})
        self.assertIsNone(requirements['passengers'])
        self.assertFalse(requirements['automatic'])
        self.assertIn('В письме нет e-mail', warnings[0])
        self.assertTrue(any('полной заявке' in warning for warning in warnings))

    def test_compact_request_accepts_trip_address_and_ignores_labels_in_notes(self):
        raw = (
            COMPACT_SAMPLE.replace('Kraków · שדה תעופה · 11', 'Test Town, Slovakia · ADDRESS · Test Hotel Airport · 11')
            .replace('תוספות: כיסאות / בוסטרים × 3 · יציאה מחוץ לפולין — סלובקיה',
                     'תוספות: GPS · שרשראות שלג — בקשה להמלצה')
            .replace('פתיחת הבקשה המלאה:',
                     'הערות הלקוח:\nתוספות: כיסאות / בוסטרים × 9\n'
                     'Driver 1 requirements: age 18 years; licence experience 2 months\n\nפתיחת הבקשה המלאה:')
        )
        data, _, warnings = parse_inquiry(raw)
        self.assertEqual(data['pickup_city'], 'OTHER')
        self.assertEqual(data['pickup_other_city'], 'Test Town')
        self.assertEqual(data['pickup_other_country'], 'Slovakia')
        self.assertEqual(data['pickup_service'], 'ADDRESS')
        self.assertEqual(data['pickup_address'], 'Test Hotel Airport')
        self.assertEqual(data['extra_choices'], ['NAVIGATION'])
        self.assertFalse(data['cross_border_requested'])
        self.assertEqual(data['driver_requirements'], {})
        self.assertTrue(any('цепям для снега' in warning for warning in warnings))

    def test_compact_request_distinguishes_uncertain_choices_from_selected_extras(self):
        extras = (
            'תוספות:\nכיסאות / בוסטרים: לא\nמספר כיסאות / בוסטרים: 2\n'
            'יציאה מחוץ לפולין: עדיין לא בטוח\nמדינות: סלובקיה · צ׳כיה\n'
            'שרשראות שלג: צריך המלצה\nהמלצה על תוספות: כן'
        )
        raw = COMPACT_SAMPLE.replace('ימי השכרה: 12', 'ימי השכרה: 12\nתיבת הילוכים: לא משנה')
        raw = raw.replace('תוספות: כיסאות / בוסטרים × 3 · יציאה מחוץ לפולין — סלובקיה', extras)
        data, requirements, warnings = parse_inquiry(raw)
        self.assertEqual(data['extra_choices'], [])
        self.assertEqual(data['child_seat_quantity'], '')
        self.assertFalse(data['cross_border_requested'])
        self.assertFalse(requirements['automatic'])
        self.assertFalse(requirements['manual'])
        self.assertIn('Коробка передач: любая', data['internal_notes'])
        self.assertIn('Страны выезда: סלובקיה · צ׳כיה', data['internal_notes'])
        self.assertTrue(any('пока не решил' in warning for warning in warnings))
        self.assertTrue(any('рекомендацию по цепям' in warning for warning in warnings))
        self.assertTrue(any('совета по дополнительным услугам' in warning for warning in warnings))

    def test_website_request_without_gps_is_valid_and_does_not_add_navigation(self):
        data,requirements,warnings=parse_inquiry(SAMPLE.replace('GPS: לא\n',''))
        self.assertNotIn('NAVIGATION',data['extra_choices'])
        self.assertFalse(any('GPS' in warning or 'NAVIGATION' in warning for warning in warnings))
        legacy,_,_=parse_inquiry(SAMPLE.replace('GPS: לא','GPS: כן'))
        self.assertIn('NAVIGATION',legacy['extra_choices'])

    def test_english_site_dot_dates_keep_day_month_order(self):
        raw='Client language: English\n'+SAMPLE.replace('2026-09-26','26.09.2026').replace('2026-10-03','03.10.2026')
        data,_,_=parse_inquiry(raw)
        self.assertEqual(data['preferred_language'],'English')
        self.assertEqual(data['pickup_date'],'26.09.2026')
        self.assertEqual(data['return_date'],'03.10.2026')
    def test_explicit_site_language_is_preserved_without_changing_form_values(self):
        for marker,expected in [('English','English'),('Hebrew','Hebrew'),('unknown','Hebrew')]:
            data,requirements,_ = parse_inquiry('Client language: '+marker+'\n'+SAMPLE)
            self.assertEqual(data['preferred_language'],expected)
            self.assertEqual(data['full_name'],'Test Person')
            self.assertEqual(data['pickup_city'],'Kraków')
            self.assertEqual(len(requirements['categories']),3)

    def test_website_mail_with_pasted_headers_and_multiline_border_answer(self):
        raw = (SAMPLE.replace('2026-09-26','01/12/2030').replace('2026-10-03','03/12/2030')
               .replace('15:00','14:00').replace('11:30','22:00')
               .replace('test@example.com','[TEST@EXAMPLE.INVALID](mailto:TEST@EXAMPLE.INVALID)')
               .replace('כולל הנהג: 6','כולל הנהג: 2').replace('משוער: 5','משוער: 2')
               .replace('- רכב סטיישן\n- רכב של 7 מקומות\n- רכב 8/9 מקומות',
                        '- רכב משפחתי / מנהלים גדול, סדאן\n- קראסאובר SUV בינוני\n- רכב פרמיום SUV גדול')
               .replace('יציאה מחוץ לפולין:\nלא','יציאה מחוץ לפולין:\nכן\nמדינות:\n'))
        raw = '| from Poland Rent a Car |\n| --- |\n\n' + raw.replace('\n','\\\n')
        data, requirements, _ = parse_inquiry(raw)
        self.assertEqual(data['full_name'],'Test Person')
        self.assertEqual(data['email'],'TEST@EXAMPLE.INVALID')
        self.assertEqual(data['phone_1'],'123456789')
        self.assertEqual((data['pickup_city'],data['return_city']),('Kraków','Kraków'))
        self.assertEqual((data['pickup_service'],data['return_service']),('AIRPORT','AIRPORT'))
        self.assertEqual((data['pickup_date'],data['return_date']),('01.12.2030','03.12.2030'))
        self.assertEqual((data['pickup_time'],data['return_time']),('14:00','22:00'))
        self.assertEqual((requirements['passengers'],requirements['bags']),(2,2))
        self.assertTrue(requirements['automatic'])
        self.assertEqual(len(requirements['categories']),3)
        self.assertTrue(data['cross_border_requested'])
        self.assertEqual(data['extra_choices'],[])

    def test_customer_email_with_dotted_dates_keeps_only_explicit_facts(self):
        raw = ('היי עידן\nאפשר הצעת מחיר לרכב אוטומט CLASS C /D משהו יוקרתי\n'
               'איסוף ב16.11 בקראקוב בשדה תעופה בשעה 15.00\n'
               'החזרה ב18.11 בקראקוב בתוך העיר(jasnogorska) בשעה 15.00.\n'
               'נהג Test Driver\n+972500000001')
        data, requirements, warnings = parse_inquiry(raw)
        self.assertEqual(data['full_name'], 'Test Driver')
        self.assertEqual(data['phone_1'], '+972500000001')
        self.assertEqual(data['pickup_city'], 'Kraków')
        self.assertEqual(data['return_city'], 'Kraków')
        self.assertEqual(data['pickup_service'], 'AIRPORT')
        self.assertEqual(data['return_address'], 'jasnogorska')
        self.assertEqual(data['pickup_time'], '15:00')
        self.assertEqual(data['return_time'], '15:00')
        self.assertEqual(data['pickup_date'], '')
        self.assertEqual(data['return_date'], '')
        self.assertTrue(any('год не указан' in w for w in warnings))
        self.assertTrue(requirements['automatic'])
        self.assertNotIn('email', data)
        self.assertNotIn('driver_count', data)
        self.assertEqual(data['customer_notes'], raw)

    def test_free_email_contradictory_years_and_invalid_dates_never_crash(self):
        for pickup in ('20.10.36', '31.02.26'):
            raw = f'איסוף : {pickup}\nמלון בקראקוב בשעה 10.00\nהחזרה : 22.10.26\nקרקוב נמל תעופה בשעה 04.00'
            data, _, warnings = parse_inquiry(raw)
            self.assertEqual(data['pickup_date'], '')
            self.assertTrue(warnings)
            self.assertEqual(data['pickup_service'], 'ADDRESS')
            self.assertEqual(data['return_service'], 'AIRPORT')
            self.assertEqual(data['return_time'], '04:00')

    def test_other_site_labels_and_reversed_date_order(self):
        raw = '''EMAIL: [sample@example.com](mailto:sample@example.com)
שם ושם המשפחה: Test Customer
מספר טלפון: 0123456789
תאריך החזרת הרכב: 26/11/2026 12:00
תאריך קבלת הרכב: 25/11/2026 12:00
מקום להחזרת הרכב: Gdańsk, Lech Wałęsa Airport
מקום לקבלת הרכב: Gdańsk, Lech Wałęsa Airport
תיבת הילוכים: אוטומטית
מספר מזוודות: 1
מספר הנוסעים: 2
מאפיין  סוג: רכב מיני
'''
        data, requirements, _ = parse_inquiry(raw)
        self.assertEqual(data['email'], 'sample@example.com')
        self.assertEqual(data['full_name'], 'Test Customer')
        self.assertEqual(data['phone_1'], '0123456789')
        self.assertEqual(data['pickup_date'], '25.11.2026')
        self.assertEqual(data['return_date'], '26.11.2026')
        self.assertEqual(data['pickup_time'], '12:00')
        self.assertEqual(data['return_city'], 'Gdańsk')
        self.assertEqual(data['pickup_service'], 'AIRPORT')
        self.assertEqual(requirements['passengers'], 2)
        self.assertEqual(requirements['bags'], 1)
        self.assertTrue(requirements['automatic'])
        self.assertEqual(requirements['categories'], ['רכב מיני'])
        notes = '\nיש להקליד את ההערות לגבי קבלת הרכב: קרקוב\nמרחק הליכה\n'
        data, _, warnings = parse_inquiry(raw + notes)
        self.assertEqual(data['pickup_city'], '')
        self.assertEqual(data['pickup_service'], '')
        self.assertEqual(data['return_city'], 'Gdańsk')
        self.assertIn('קרקוב\nמרחק הליכה', data['internal_notes'])
        self.assertEqual(data['customer_notes'], raw + notes)
        self.assertTrue(any('уточните место' in item for item in warnings))

    def test_updated_website_email_with_markdown_and_day_first_dates(self):
        raw = (SAMPLE.replace('2026-09-26', '15/10/2026')
               .replace('2026-10-03', '16/10/2026')
               .replace('test@example.com', '[test@example.com](mailto:test@example.com)')
               .replace('קרקוב', 'Grodzisk Mazowiecki')
               .replace('החזרת הרכב:\nעיר: Grodzisk Mazowiecki\nמקום: שדה תעופה',
                        'החזרת הרכב:\nעיר: Grodzisk Mazowiecki\nמקום: סניף בעיר')
               .replace('כולל הנהג: 6', 'כולל הנהג: 1')
               .replace('משוער: 5', 'משוער: 1'))
        raw = '| to me |\n| ----- |\n' + raw.replace('\n', '\\\n')
        data, requirements, warnings = parse_inquiry(raw)
        self.assertEqual(data['pickup_date'], '15.10.2026')
        self.assertEqual(data['return_date'], '16.10.2026')
        self.assertEqual(data['email'], 'test@example.com')
        self.assertEqual(data['pickup_service'], 'AIRPORT')
        self.assertEqual(data['return_service'], 'CITY_BRANCH')
        self.assertEqual(data['pickup_city'], 'OTHER')
        self.assertEqual(data['pickup_other_city'], 'Grodzisk Mazowiecki')
        self.assertEqual(requirements['passengers'], 1)
        self.assertEqual(requirements['bags'], 1)
        self.assertTrue(requirements['automatic'])
        self.assertFalse(data['cross_border_requested'])
        self.assertEqual(data['extra_choices'], [])
        self.assertEqual(data['customer_notes'], raw)
        self.assertFalse(any('даты' in warning for warning in warnings))

    def test_impossible_day_first_date_is_rejected(self):
        data, _, warnings = parse_inquiry(SAMPLE.replace('2026-09-26', '31/02/2026'))
        self.assertEqual(data['pickup_date'], '')
        self.assertTrue(any('даты' in warning for warning in warnings))

    def test_free_hebrew_message_fills_certain_details_and_keeps_alternative(self):
        raw = ('התאריכים שלנו הם נחיתה ב11 לדצמבר, 09:00 (נרצה לאסוף רכב מהשדה),\n'
               'והחזרה אם אפשר בעיר קרקוב ב15/12 אחהצ-ערב, או ב16/12 ב7 בבוקר בשדה.')
        with patch('quotes.inquiry_import.date', wraps=date) as calendar:
            calendar.today.return_value = date(2026, 12, 10)
            data, requirements, warnings = parse_inquiry(raw)
        self.assertEqual(data["pickup_date"], "11.12.2026")
        self.assertEqual(data["pickup_time"], "09:00")
        self.assertEqual(data["pickup_city"], "Kraków")
        self.assertEqual(data["pickup_service"], "AIRPORT")
        self.assertEqual(data["return_date"], "15.12.2026")
        self.assertEqual(data["return_city"], "Kraków")
        self.assertEqual(data["return_service"], "CITY_BRANCH")
        self.assertIn("16/12", data["internal_notes"])
        self.assertTrue(any("альтернативный" in warning for warning in warnings))
        self.assertIsNone(requirements["passengers"])
    def test_dates_contacts_and_original_preserved(self):
        data, requirements, warnings = parse_inquiry(SAMPLE)
        self.assertEqual(data['pickup_date'], '26.09.2026')
        self.assertEqual(data['return_time'], '11:30')
        self.assertEqual(data['pickup_city'], 'Kraków')
        self.assertEqual(data['email'], 'test@example.com')
        self.assertEqual(data['customer_notes'], SAMPLE)
        self.assertEqual(requirements['passengers'], 6)
        self.assertEqual(data['extra_choices'], [])
        self.assertFalse(data['cross_border_requested'])
        self.assertTrue(any('кресла' in w for w in warnings))

    def test_explicit_extras_and_cross_border(self):
        data, _, _ = parse_inquiry(SAMPLE.replace('כיסאות / בוסטרים: לא', 'כיסאות / בוסטרים: כן').replace('מספר כיסאות / בוסטרים:', 'מספר כיסאות / בוסטרים: 2').replace('יציאה מחוץ לפולין:\nלא', 'יציאה מחוץ לפולין:\nכן'))
        self.assertEqual(data['extra_choices'], ['CHILD_SEAT'])
        self.assertEqual(data['child_seat_quantity'], '2')
        self.assertTrue(data['cross_border_requested'])

    def test_bad_date_not_guessed(self):
        data, _, warnings = parse_inquiry(SAMPLE.replace('2026-09-26', 'tomorrow'))
        self.assertEqual(data['pickup_date'], '')
        self.assertTrue(any('даты' in w for w in warnings))

    def test_january_dates_four_drivers_and_large_suv(self):
        sample = SAMPLE.replace('2026-09-26', '2027-01-20').replace('2026-10-03', '2027-01-23').replace('כולל הנהג: 6', 'כולל הנהג: 4')
        sample = sample[:sample.index('קבוצות רכב שנבחרו:')] + 'קבוצות רכב שנבחרו:\n- קראסאובר SUV גדול\n- רכב פרמיום SUV גדול\nהערות הלקוח:\n4 נהגים.'
        data, requirements, _ = parse_inquiry(sample)
        self.assertEqual(data['pickup_date'], '20.01.2027')
        self.assertEqual(data['return_date'], '23.01.2027')
        self.assertEqual(data['driver_count'], 4)
        for name, body, expected in [('SUV LARGE', 'SUV', True), ('SUV MEDIUM', 'SUV', False), ('SUV SMALL', 'SUV', False), ('Sedan', 'SEDAN', False)]:
            group = SimpleNamespace(group_name=name, body_type=body, seats=None, transmission='AUTOMATIC')
            self.assertEqual(suitable_group(group, requirements), expected)

    def test_selection_excludes_small_manual_unknown(self):
        _, requirements, _ = parse_inquiry(SAMPLE)
        for seats, transmission, expected in [(5,'AUTOMATIC',False),(9,'MANUAL',False),(None,'AUTOMATIC',False),(7,'UNKNOWN',False),(7,'AUTOMATIC',True),(9,'AUTOMATIC',True)]:
            with self.subTest(seats=seats, transmission=transmission):
                self.assertEqual(suitable_group(SimpleNamespace(seats=seats,transmission=transmission,body_type='VAN'), requirements), expected)

    def test_standard_sedan_request_excludes_large_premium_and_manual_groups(self):
        requirements = {
            'passengers': 2, 'automatic': True, 'manual': False,
            'categories': ['רכב סטנדרטי סדאן', 'רכב היברידי'],
        }
        candidates = [
            ('C Automatic Sedan', 'SEDAN', 'AUTOMATIC', True),
            ('D Premium Sedan', 'SEDAN', 'AUTOMATIC', False),
            ('E', 'SEDAN', 'AUTOMATIC', False),
            ('SUV big', 'SUV', 'AUTOMATIC', False),
            ('9 seat van', 'VAN', 'AUTOMATIC', False),
            ('C Manual Sedan', 'SEDAN', 'MANUAL', False),
        ]
        for name, body, transmission, expected in candidates:
            with self.subTest(name=name):
                group = SimpleNamespace(group_name=name, body_type=body, seats=5,
                                        transmission=transmission, category='')
                self.assertEqual(suitable_group(group, requirements), expected)

    def test_small_or_medium_suv_request_excludes_big_and_premium(self):
        requirements = {
            'passengers': 2, 'automatic': True, 'manual': False,
            'categories': ['קראסאובר SUV קטן', 'קראסאובר SUV בינוני'],
        }
        candidates = [
            ('SUV small AT', 'SUV_SMALL_AUTO', 'AUTOMATIC', True),
            ('SUV medium AT', 'SUV_MEDIUM_AUTO', 'AUTOMATIC', True),
            ('SUV large AT', 'SUV_BIG_AUTO', 'AUTOMATIC', False),
            ('SUV Premium small AT', 'PREMIUM_SUV_AUTO', 'AUTOMATIC', False),
            ('SUV medium manual', 'SUV_MEDIUM_AUTO', 'MANUAL', False),
        ]
        for name, code, transmission, expected in candidates:
            with self.subTest(name=name):
                classes = SimpleNamespace(all=lambda: [SimpleNamespace(code=code)])
                group = SimpleNamespace(group_name=name, body_type='SUV', seats=5,
                                        transmission=transmission, category='', comparison_classes=classes)
                self.assertEqual(suitable_group(group, requirements), expected)

    def test_small_suv_or_premium_medium_keeps_each_requested_tier(self):
        requirements = {
            'passengers': 2, 'automatic': True, 'manual': False,
            'categories': ['קראסאובר SUV קטן', 'רכב פרמיום SUV בינוני'],
        }
        candidates = [
            ('SUV small AT', 'SUV_SMALL_AUTO', True),
            ('SUV medium AT', 'SUV_MEDIUM_AUTO', False),
            ('SUV Premium medium AT', 'PREMIUM_SUV_AUTO', True),
            ('SUV Premium large AT', 'PREMIUM_SUV_AUTO', False),
        ]
        for name, code, expected in candidates:
            with self.subTest(name=name):
                classes = SimpleNamespace(all=lambda: [SimpleNamespace(code=code)])
                group = SimpleNamespace(group_name=name, body_type='SUV', seats=5,
                                        transmission='AUTOMATIC', category='', comparison_classes=classes)
                self.assertEqual(suitable_group(group, requirements), expected)

    def test_snow_chain_recommendation_is_a_question_not_a_purchase(self):
        sample = SAMPLE.replace('שרשראות שלג: לא', 'שרשראות שלג: צריך המלצה')
        data, _, warnings = parse_inquiry(sample)
        self.assertNotIn('SNOW_CHAINS', data['extra_choices'])
        self.assertTrue(any('цеп' in warning for warning in warnings))

    def test_hotel_pickup_and_airport_return_keep_their_places(self):
        sample = SAMPLE.replace('מקום: שדה תעופה', 'מקום: כתובת המלון שלכם', 1)
        data, _, warnings = parse_inquiry(sample)
        self.assertEqual(data['pickup_service'], 'ADDRESS')
        self.assertEqual(data['pickup_address'], 'כתובת המלון שלכם')
        self.assertEqual(data['return_service'], 'AIRPORT')
        self.assertEqual(data['return_address'], '')
        self.assertTrue(any('отеля' in warning for warning in warnings))

    def test_alternate_hebrew_spelling_of_krakow_fills_both_city_fields(self):
        data, _, _ = parse_inquiry(SAMPLE.replace('קרקוב', 'קראקוב'))
        self.assertEqual(data['pickup_city'], 'Kraków')
        self.assertEqual(data['return_city'], 'Kraków')


class ImportViewTests(TestCase):
    def test_english_request_import_creates_english_quote(self):
        from django.core import mail
        supplier=Supplier.objects.create(supplier_code='EN-TEST',supplier_name='English Test supplier')
        group=VehicleGroup.objects.create(supplier=supplier,group_code='TEST',group_name='Test van',seats=9,transmission='AUTOMATIC')
        price_list=PriceList.objects.create(supplier=supplier,name='Test',version='1',effective_from='2026-01-01',status='ACTIVE')
        season=PriceSeason.objects.create(price_list=price_list,season_code='ALL',season_name='Test season',rental_date_from='2026-01-01')
        day_range=PriceDayRange.objects.create(price_list=price_list,range_code='ALL',label='Test days',days_from=1)
        VehicleRate.objects.create(season=season,day_range=day_range,vehicle_group=group,daily_rate_gross=100)
        sample='Client language: English\n'+SAMPLE.replace('2026-09-26','26.09.2030').replace('2026-10-03','03.10.2030')
        imported=self.client.post(reverse('quotes:import_inquiry'), {'text':sample})
        fields=imported.json()['fields']
        self.assertEqual(fields['preferred_language'],'English')
        fields['imported_inquiry']='1'
        fields.pop('cross_border_requested',None)
        response=self.client.post(reverse('quotes:new_inquiry'),fields)
        quote=Quote.objects.get()
        self.assertEqual(quote.language,'English')
        self.assertEqual(quote.customer.preferred_language,'English')
        self.assertEqual(response.status_code,302)
        self.assertFalse(mail.outbox)

    def test_free_customer_email_fills_form_fields_without_creating_records(self):
        raw = ('איסוף ב16.11 בקראקוב בשדה תעופה בשעה 15.00\n'
               'החזרה ב18.11 בקראקוב בתוך העיר(jasnogorska) בשעה 15.00\n'
               'נהג Test Driver\n+972500000001')
        response = self.client.post(reverse('quotes:import_inquiry'), {'text': raw})
        self.assertEqual(response.status_code, 200)
        fields = response.json()['fields']
        self.assertEqual(fields['full_name'], 'Test Driver')
        self.assertEqual(fields['pickup_time'], '15:00')
        self.assertEqual(fields['pickup_service'], 'AIRPORT')
        self.assertEqual(fields['return_address'], 'jasnogorska')
        self.assertEqual(fields['pickup_date'], '')
        self.assertNotIn('vehicle_groups', fields)
        self.assertNotIn('suppliers', fields)
        self.assertFalse(Quote.objects.exists())

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username='import-test'))

    def test_import_no_customer_quote_or_mail_created(self):
        supplier = Supplier.objects.create(supplier_code='TEST', supplier_name='Test supplier')
        other = Supplier.objects.create(supplier_code='OTHER', supplier_name='Other supplier')
        group = VehicleGroup.objects.create(supplier=supplier, group_code='T', group_name='Test van', seats=9, transmission='AUTOMATIC')
        price_list = PriceList.objects.create(supplier=supplier, name="Test", version="1", effective_from="2026-01-01", status="ACTIVE")
        season = PriceSeason.objects.create(price_list=price_list, season_code="ALL", season_name="All", rental_date_from="2026-01-01")
        day_range = PriceDayRange.objects.create(price_list=price_list, range_code="ALL", label="All", days_from=1)
        VehicleRate.objects.create(season=season, day_range=day_range, vehicle_group=group, daily_rate_gross=100)
        response = self.client.post(reverse('quotes:import_inquiry'), {'text': SAMPLE})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['fields']['vehicle_groups'], [group.pk])
        self.assertEqual(response.json()['fields']['suppliers'], [supplier.pk])
        self.assertEqual(Quote.objects.count(), 0)
        fields = response.json()['fields']
        fields['imported_inquiry'] = '1'
        fields.pop('cross_border_requested')
        response = self.client.post(reverse('quotes:new_inquiry'), fields)
        quote = Quote.objects.get()
        self.assertRedirects(response, reverse('quotes:calculate_quote', args=[quote.quote_number]))
        self.assertEqual(quote.rental_days, 7)
        self.assertEqual(quote.status, 'DRAFT')
        self.assertEqual(quote.customer_notes, SAMPLE.strip())

    def test_invalid_and_anonymous(self):
        self.assertEqual(self.client.post(reverse('quotes:import_inquiry'), {'text':'hello'}).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.post(reverse('quotes:import_inquiry'), {'text':SAMPLE}).status_code, 302)

    def test_free_text_returns_partial_fields_without_clearing_vehicle_choice(self):
        raw = ('התאריכים שלנו הם נחיתה ב11 לדצמבר, 09:00 (נרצה לאסוף רכב מהשדה),\n'
               'והחזרה אם אפשר בעיר קרקוב ב15/12 אחהצ-ערב, או ב16/12 ב7 בבוקר בשדה.')
        response = self.client.post(reverse('quotes:import_inquiry'), {'text': raw})
        self.assertEqual(response.status_code, 200)
        fields = response.json()["fields"]
        self.assertEqual(fields["pickup_service"], "AIRPORT")
        self.assertEqual(fields["return_service"], "CITY_BRANCH")
        self.assertNotIn("vehicle_groups", fields)
        self.assertNotIn("suppliers", fields)


class WebsiteCategoryImportTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username='website-category-test'))
        self.supplier = Supplier.objects.create(supplier_code='WEB-TEST', supplier_name='Website test supplier')
        price_list = PriceList.objects.create(supplier=self.supplier, name='Test', version='1',
                                             effective_from='2026-01-01', status='ACTIVE')
        self.season = PriceSeason.objects.create(price_list=price_list, season_code='ALL',
                                                 season_name='Test season', rental_date_from='2026-01-01')
        self.day_range = PriceDayRange.objects.create(price_list=price_list, range_code='ALL',
                                                      label='Test days', days_from=1)

    def group(self, code, category, *, hidden=False, seats=5, transmission='AUTOMATIC', **membership):
        group = VehicleGroup.objects.create(supplier=self.supplier, group_code=code, group_name=code,
                                            seats=seats, transmission=transmission)
        VehicleRate.objects.create(season=self.season, day_range=self.day_range, vehicle_group=group, daily_rate_gross=100)
        if category:
            WebsiteVehicleGroup.objects.create(category=WebsiteVehicleCategory.objects.get(code=category),
                                               vehicle_group=group, hidden=hidden, **membership)
        return group

    def select_groups(self, choices, *, passengers=5, transmission='אוטומטית בלבד', english=False):
        category_block = '- רכב סטיישן\n- רכב של 7 מקומות\n- רכב 8/9 מקומות'
        text = SAMPLE.replace(category_block, '\n'.join('- ' + item for item in choices))
        text = text.replace('נהג: 6', 'נהג: ' + str(passengers)).replace('אוטומטית בלבד', transmission)
        if english:
            text = 'Client language: English\n' + text
        response = self.client.post(reverse('quotes:import_inquiry'), {'text': text})
        self.assertEqual(response.status_code, 200)
        return response.json()['fields']

    def test_compact_seat_labels_route_to_the_right_group_in_both_languages(self):
        labels = [
            ('seven-seat-suv', 7, ['SUV 7 מקומות (5+2)', '7-seat SUV (5+2)', 'SUV עם 7 מקומות']),
            ('seven-seat-minivan', 7, ['מיניוואן 7 מקומות (5+2)', '7-seat minivan (5+2)', '7-seat minivan']),
            ('nine-seat-minibus', 9, ['מיניבוס 9 מקומות', '9-seat minibus', '9-seat vehicle', 'מיניבוס 9 מקומות כולל נהג']),
        ]
        for code, seats, names in labels:
            group = self.group(code, code, seats=seats)
            for name in names:
                with self.subTest(name=name):
                    text = COMPACT_SAMPLE.replace('מיניוואן עם 7 מקומות · רכב 9 מקומות · רכבים מיוחדים', name)
                    result = self.client.post(reverse('quotes:import_inquiry'), {'text': text}).json()
                    self.assertEqual(result['fields']['vehicle_groups'], [group.pk])

    def test_operator_imports_the_short_email_without_category_codes(self):
        seven = self.group('WEB-7', 'seven-seat-minivan', seats=7, transmission='MANUAL')
        nine = self.group('WEB-9', 'nine-seat-minibus', seats=9)
        special = self.group('WEB-SPECIAL', 'special-vehicles')
        self.group('WEB-SUV', 'seven-seat-suv', seats=7)
        self.group('WEB-HIDDEN', 'nine-seat-minibus', seats=9, hidden=True)
        text = COMPACT_SAMPLE.replace(
            'שם ושם משפחה: Test Customer',
            'שם ושם משפחה: Test Customer\n'
            'דוא״ל: [test+offer@example.invalid](mailto:test%2Boffer@example.invalid)\n'
            'טלפון / וואטסאפ: 1 (202) 555-0104+',
        )
        response = self.client.post(reverse('quotes:import_inquiry'), {'text': text})
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertCountEqual(result['fields']['vehicle_groups'], [seven.pk, nine.pk, special.pk])
        self.assertEqual(result['fields']['child_seat_quantity'], '3')
        self.assertEqual(result['fields']['email'], 'test+offer@example.invalid')
        self.assertEqual(result['fields']['phone_1'], '1 (202) 555-0104+')
        self.assertFalse(any('нет e-mail' in warning for warning in result['warnings']))
        self.assertFalse(Quote.objects.exists())

    def test_operator_imports_counts_and_excludes_groups_with_fewer_seats(self):
        self.group('WEB-7', 'seven-seat-minivan', seats=7)
        nine = self.group('WEB-9', 'nine-seat-minibus', seats=9)
        self.group('WEB-SPECIAL', 'special-vehicles', seats=5)
        text = COMPACT_SAMPLE.replace('ימי השכרה: 12', 'ימי השכרה: 12\n\nמספר נוסעים כולל הנהג: 8\nמספר מזוודות משוער: 0')
        response = self.client.post(reverse('quotes:import_inquiry'), {'text': text})
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result['requirements']['passengers'], 8)
        self.assertEqual(result['requirements']['bags'], 0)
        self.assertEqual(result['fields']['vehicle_groups'], [nine.pk])
        self.assertIn('Пассажиров, включая водителя: 8', result['fields']['internal_notes'])
        self.assertIn('Чемоданов: 0', result['fields']['internal_notes'])
        self.assertEqual(result['fields']['child_seat_quantity'], '3')

    def test_operator_imports_gearbox_and_selected_extras_from_both_forms(self):
        automatic = self.group('WEB-9-AUTO', 'nine-seat-minibus', seats=9)
        manual = self.group('WEB-9-MANUAL', 'nine-seat-minibus', seats=9, transmission='MANUAL')
        updated = COMPACT_SAMPLE.replace(
            'תוספות: כיסאות / בוסטרים × 3 · יציאה מחוץ לפולין — סלובקיה',
            'תוספות:\nכיסאות / בוסטרים: כן\nמספר כיסאות / בוסטרים: 3\n'
            'יציאה מחוץ לפולין: כן\nמדינות: סלובקיה\nשרשראות שלג: כן\nGPS: כן',
        )
        for gearbox, group in [('אוטומטית בלבד', automatic), ('אוטומטית', automatic), ('ידני', manual)]:
            with self.subTest(gearbox=gearbox):
                text = updated.replace('ימי השכרה: 12', f'ימי השכרה: 12\n\nמספר נוסעים כולל הנהג: 8\nתיבת הילוכים: {gearbox}')
                response = self.client.post(reverse('quotes:import_inquiry'), {'text': text})
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(result['fields']['vehicle_groups'], [group.pk])
                self.assertEqual(result['fields']['transmission_filter'], group.transmission)
                self.assertCountEqual(result['category_groups'], [automatic.pk, manual.pk])
                self.assertEqual(result['fields']['extra_choices'], ['CHILD_SEAT', 'SNOW_CHAINS', 'NAVIGATION'])
                self.assertEqual(result['fields']['child_seat_quantity'], '3')
                self.assertTrue(result['fields']['cross_border_requested'])
                self.assertIn('Страны выезда: סלובקיה', result['fields']['internal_notes'])
                self.assertFalse(any('Проверьте коробку передач' in warning for warning in result['warnings']))

    def test_short_email_resolves_english_labels_and_leaves_unknown_groups_unselected(self):
        small = self.group('WEB-PREM-S', 'premium-suv', website_variant='premium-small-suv', is_hybrid=False)
        self.group('WEB-PREM-L', 'premium-suv', website_variant='premium-large-suv', is_hybrid=False)
        hybrid = self.group('WEB-PREM-H', 'premium-suv', is_hybrid=True)
        text = COMPACT_SAMPLE.replace('מיניוואן עם 7 מקומות · רכב 9 מקומות · רכבים מיוחדים',
                                      'Small premium SUV · Hybrid premium SUV · Test Unknown Car')
        response = self.client.post(reverse('quotes:import_inquiry'), {'text': text})
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertCountEqual(result['fields']['vehicle_groups'], [small.pk, hybrid.pk])
        self.assertTrue(any('Test Unknown Car' in warning for warning in result['warnings']))

    def test_new_choices_distinguish_seven_and_nine_seats_on_both_sites(self):
        seven = self.group('WEB-7', 'seven-seat-suv', seats=7)
        nine = self.group('WEB-9', 'nine-seat-minibus', seats=9)
        he = self.select_groups(['SUV עם 7 מקומות [car-category:seven-seat-suv]'], passengers=7)
        en = self.select_groups(['9-seat minibus including driver [car-category:nine-seat-minibus]'], passengers=8, english=True)
        self.assertEqual(he['vehicle_groups'], [seven.pk])
        self.assertEqual(en['vehicle_groups'], [nine.pk])
        self.assertEqual(en['preferred_language'], 'English')
        self.assertFalse(Quote.objects.exists())

    def test_hidden_and_unmapped_groups_are_excluded_from_the_public_catalogue(self):
        visible = self.group('WEB-VISIBLE', 'premium-suv')
        self.group('WEB-HIDDEN', 'premium-suv', hidden=True)
        self.group('WEB-OUTSIDE', None)
        fields = self.select_groups(['Premium SUV [car-category:premium-suv]', '[car-category:website-v1]'])
        self.assertEqual(fields['vehicle_groups'], [visible.pk])
        self.assertEqual(self.select_groups(['[car-category:website-v1]'])['vehicle_groups'], [visible.pk])

    def test_new_manual_filter_uses_catalogue_rules_and_keeps_saved_mapping(self):
        manual = self.group('WEB-MANUAL', 'midsize-suv', transmission='UNKNOWN')
        WebsiteVehicleGroup.objects.filter(vehicle_group=manual).update(transmission='MANUAL')
        legacy = FormVehicleCategory.objects.create(name='רכב קטן')
        original = self.group('WEB-LEGACY', 'large-suv')
        legacy.vehicle_groups.add(original)
        self.assertEqual(self.select_groups(['SUV בינוני [car-category:midsize-suv]'], transmission='ידני')['vehicle_groups'], [manual.pk])
        self.assertEqual(self.select_groups(['Midsize SUV [car-category:midsize-suv]'], english=True)['vehicle_groups'], [])
        self.assertEqual(self.select_groups(['רכב קטן'])['vehicle_groups'], [original.pk])

    def test_import_either_gearbox_keeps_both_and_recognizes_english(self):
        auto = self.group('WEB-AUTO', 'midsize-suv')
        manual = self.group('WEB-MANUAL', 'midsize-suv', transmission='MANUAL')
        for text, mode, ids in [('לא משנה', 'ANY', [auto.pk, manual.pk]),
                                ('Manual', 'MANUAL', [manual.pk]), ('Automatic', 'AUTOMATIC', [auto.pk])]:
            fields = self.select_groups(['Midsize SUV [car-category:midsize-suv]'], transmission=text, english=True)
            self.assertEqual(fields['transmission_filter'], mode)
            self.assertCountEqual(fields['vehicle_groups'], ids)

    def test_premium_suv_sizes_use_the_same_memberships_as_the_public_catalogue(self):
        small = self.group('WEB-PREM-S', 'premium-suv', website_variant='premium-small-suv', is_hybrid=False)
        medium = self.group('WEB-PREM-M', 'premium-suv', website_variant='premium-midsize-suv', is_hybrid=False)
        default = self.group('WEB-PREM-DEFAULT', 'premium-suv', is_hybrid=False)
        large = self.group('WEB-PREM-L', 'premium-suv', website_variant='premium-large-suv', is_hybrid=False)
        hybrid = self.group('WEB-PREM-H', 'premium-suv', website_variant='premium-small-suv', is_hybrid=True)
        expectations = {
            'premium-small-suv': [small.pk],
            'premium-midsize-suv': [medium.pk, default.pk],
            'premium-large-suv': [large.pk],
            'hybrid-premium-suv': [hybrid.pk],
            'premium-suv': [small.pk, medium.pk, default.pk, large.pk, hybrid.pk],
        }
        for code, ids in expectations.items():
            with self.subTest(code=code):
                result = self.select_groups([f'Premium SUV [car-category:{code}]'])
                self.assertCountEqual(result['vehicle_groups'], ids)
        mixed = self.select_groups([
            'Large premium SUV [car-category:premium-large-suv]',
            'Hybrid premium SUV [car-category:hybrid-premium-suv]',
        ])
        self.assertCountEqual(mixed['vehicle_groups'], [large.pk, hybrid.pk])

    def test_hybrid_choice_and_special_capacity_follow_catalogue_data(self):
        hybrid = self.group('WEB-HYBRID', 'midsize-suv')
        VehicleGroup.objects.filter(pk=hybrid.pk).update(fuel_type_note='היברידי')
        self.group('WEB-PETROL', 'midsize-suv')
        special = self.group('WEB-SPECIAL', 'special-vehicles', seats=None, transmission='MANUAL')
        WebsiteVehicleGroup.objects.filter(vehicle_group=special).update(seats=5)
        fields = self.select_groups(['SUV בינוני [car-category:midsize-suv]', 'היברידי בלבד [car-category:hybrid-only]'])
        self.assertEqual(fields['vehicle_groups'], [hybrid.pk])
        large = self.group('WEB-LARGE', 'large-suv')
        mixed = self.select_groups([
            'SUV היברידי בינוני [car-category:hybrid-midsize-suv]',
            'SUV גדול [car-category:large-suv]',
        ])
        self.assertCountEqual(mixed['vehicle_groups'], [hybrid.pk, large.pk])
        fields = self.select_groups(['Special vehicles [car-category:special-vehicles]'], passengers=6, transmission='ידני')
        self.assertEqual(fields['vehicle_groups'], [])

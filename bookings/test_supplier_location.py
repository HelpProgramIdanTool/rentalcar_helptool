from types import SimpleNamespace
from django.test import SimpleTestCase
from .message_content import supplier_location


class SupplierHotelLocationTests(SimpleTestCase):
    def presentation(self):
        return {'supplier_pending_hotel_address':'TEST ADDRESS WILL FOLLOW',
                'supplier_address_placeholders':['TEST PLACEHOLDER','כתובת של המלון שלך','כתובת המלון שלכם']}

    def booking(self, hotel='', address=''):
        return SimpleNamespace(source_quote_snapshot={'request': {
            'return_city': 'TEST-CITY', 'return_service': 'ADDRESS',
            'pickup_city': 'TEST-CITY', 'pickup_service': 'ADDRESS'}},
            return_address=address, return_hotel_name=hotel,
            pickup_address=address, hotel_name=hotel)

    def test_return_hotel_and_address_are_in_location(self):
        self.assertEqual(supplier_location(self.booking('TEST-HOTEL', 'TEST-STREET'), 'return'),
                         'TEST-HOTEL, TEST-STREET, TEST-CITY')

    def test_hotel_without_street_does_not_show_placeholder(self):
        self.assertEqual(supplier_location(self.booking('TEST-HOTEL'), 'return'),
                         'TEST-HOTEL, TEST-CITY')

    def test_pickup_uses_pickup_hotel(self):
        self.assertEqual(supplier_location(self.booking('TEST-HOTEL', 'TEST-STREET'), 'pickup'),
                         'TEST-HOTEL, TEST-STREET, TEST-CITY')

    def test_missing_location_still_requests_address(self):
        self.assertEqual(supplier_location(self.booking(), 'return'), '[street address], TEST-CITY')

    def test_empty_and_hebrew_placeholder_addresses_use_configured_english_notice(self):
        for side in ('pickup','return'):
            for value in ('','TEST PLACEHOLDER','כתובת של המלון שלך','\u200fכתובת המלון שלכם  '):
                with self.subTest(side=side,value=value):
                    result=supplier_location(self.booking(address=value),side,presentation=self.presentation())
                    self.assertEqual(result,'TEST ADDRESS WILL FOLLOW, TEST-CITY')

    def test_real_hotel_and_street_are_preserved_when_other_field_is_a_placeholder(self):
        self.assertEqual(supplier_location(self.booking('TEST-HOTEL','TEST PLACEHOLDER'),'pickup',presentation=self.presentation()),
                         'TEST-HOTEL, TEST-CITY')
        self.assertEqual(supplier_location(self.booking('TEST PLACEHOLDER','TEST-STREET'),'return',presentation=self.presentation()),
                         'TEST-STREET, TEST-CITY')

    def test_airport_and_branch_do_not_get_a_missing_hotel_notice(self):
        for service,label in [('AIRPORT','Airport'),('CITY_BRANCH','city branch')]:
            booking=self.booking(address='TEST PLACEHOLDER')
            booking.source_quote_snapshot['request']['pickup_service']=service
            self.assertEqual(supplier_location(booking,'pickup',presentation=self.presentation()),'TEST-CITY '+label)

    def test_legacy_location_placeholder_is_removed_and_real_address_wins(self):
        booking=self.booking()
        booking.source_quote_snapshot={}
        booking.return_location_text='TEST-CITY — כתובת של המלון שלך'
        self.assertEqual(supplier_location(booking,'return',presentation=self.presentation()),
                         'TEST-CITY, TEST ADDRESS WILL FOLLOW')
        booking.return_address='TEST-STREET'
        self.assertEqual(supplier_location(booking,'return',presentation=self.presentation()),'TEST-CITY, TEST-STREET')

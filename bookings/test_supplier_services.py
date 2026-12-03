from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import SimpleTestCase


class SupplierServiceSummaryTests(SimpleTestCase):
    def test_two_seats_are_listed_individually_without_multiplying_types(self):
        from .supplier_format import _services
        booking = SimpleNamespace(child_seat_details=[{'type_number':'#2'}, {'type_number':'#4'}],
            source_quote_snapshot={}, manual_adjustment_amount=0, drivers=SimpleNamespace(all=lambda: []))
        extra = SimpleNamespace(extra=SimpleNamespace(extra_code='CHILD_SEAT'),
            included_in_total=True, quantity=2, calculated_price_gross=100,
            supplier_visible_name='TEST-SEAT')
        text = _services(booking, [extra], {'service_names':{'CHILD_SEAT':'TEST-GROUP'}})
        self.assertIn('- TEST-GROUP #2 x 1', text)
        self.assertIn('- TEST-GROUP #4 x 1', text)
        self.assertNotIn('x 2', text)
        booking.child_seat_details = [{'type_number':'#2'}, {'type_number':'#2'}]
        text = _services(booking, [extra], {'service_names':{'CHILD_SEAT':'TEST-GROUP'}})
        self.assertIn('(seat 1 of 2)', text)
        self.assertIn('(seat 2 of 2)', text)

    def test_missing_seat_detail_still_lists_exact_requested_quantity(self):
        from .supplier_format import _services
        booking = SimpleNamespace(child_seat_details=[{'type_number':'#2'}],
            source_quote_snapshot={}, manual_adjustment_amount=0, drivers=SimpleNamespace(all=lambda: []))
        extra = SimpleNamespace(extra=SimpleNamespace(extra_code='CHILD_SEAT'),
            included_in_total=True, quantity=2, calculated_price_gross=100,
            supplier_visible_name='TEST-SEAT')
        text = _services(booking, [extra], {})
        self.assertIn('TEST-SEAT [please specify] x 1', text)

    def test_hebrew_extra_reads_english_label_from_service_code(self):
        from .supplier_format import supplier_extra_name
        extra = SimpleNamespace(supplier_visible_name='שם לבדיקה', extra=SimpleNamespace(extra_code='TEST-SEAT'))
        self.assertEqual(supplier_extra_name(extra, {'supplier_service_names': {'TEST-SEAT':'TEST-ENGLISH-SEAT'}}), 'TEST-ENGLISH-SEAT')

    def test_translated_custom_name_is_not_replaced_by_generic_code_label(self):
        from .supplier_format import supplier_extra_name
        extra = SimpleNamespace(supplier_visible_name='שם לבדיקה', extra=SimpleNamespace(extra_code='TEST-SEAT'))
        result = supplier_extra_name(extra, {'translations': {'שם לבדיקה':'TEST-CUSTOM-NAME'},
            'supplier_service_names': {'TEST-SEAT':'TEST-GENERIC-NAME'}})
        self.assertEqual(result, 'TEST-CUSTOM-NAME')

    def test_all_selected_services_share_summary_line_and_keep_details(self):
        booking = SimpleNamespace(source_quote_snapshot={'request': {'cross_border_requested': True}},
            child_seat_details=[{'age': '3', 'height': '95', 'type_number': 'TEST-TYPE'}])
        extras = [SimpleNamespace(supplier_visible_name=name, quantity=quantity,
                                  calculation_complete=True)
                  for name, quantity in [('TEST-SEAT', 2), ('TEST-GPS', 1), ('TEST-BOOSTER', 1)]]
        text = render_to_string('bookings/supplier_message.txt', {'booking': booking, 'extras': extras})
        summary = next(line for line in text.splitlines() if line.startswith('Additional driver'))
        self.assertIn('border crossing to EU countries', summary)
        for extra in extras:
            self.assertIn(f'{extra.supplier_visible_name} x {extra.quantity}', summary)
        self.assertIn('Child seat 1: age 3, height 95 cm, type/number TEST-TYPE', text)
        self.assertIn('\nTEST-SEAT x 2\n', text)

    def test_no_optional_services_has_no_trailing_separator(self):
        text = render_to_string('bookings/supplier_message.txt', {'booking': {}, 'extras': []})
        summary = next(line for line in text.splitlines() if line.startswith('Additional driver'))
        self.assertTrue(summary.endswith('unlimited mileage'))

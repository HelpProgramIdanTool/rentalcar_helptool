from copy import deepcopy
from datetime import date
from decimal import Decimal
import tempfile

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from bookings.models import Booking
from customers.models import Customer
from suppliers.models import Supplier
from .confirmed_import import validate_reports, import_confirmed
from .models import Reconciliation, Row
from .history import prior_rows


def report():
    return {'supplier':'TEST Supplier','month':'2026-11-01','source_file':'TEST.json','source_sha256':'test',
        'net_total':'200','gross_total':None,'lines':[
            {'number':'REF-A','net':'100','gross':None,'invoice':'TEST-1'},
            {'number':'REF-A','net':'50','gross':None,'invoice':'TEST-2'},
            {'number':'REF-B','net':'50','gross':None,'invoice':'TEST-3'}]}


class ReportValidationTests(SimpleTestCase):
    def test_exact_total_and_repeated_invoice_lines_are_retained(self):
        validate_reports([report()])
        changed = report()
        changed['net_total'] = '199'
        with self.assertRaises(ValidationError):
            validate_reports([changed])
        with self.assertRaises(ValidationError):
            validate_reports([report(), report()])

    def test_import_command_parser_accepts_explicit_confirmation(self):
        from .management.commands.import_confirmed_statements import Command
        args = Command().create_parser('manage.py','import_confirmed_statements').parse_args(
            ['--payload','TEST','--confirm-reviewed-and-paid'])
        self.assertTrue(args.confirm_reviewed_and_paid)


class ConfirmedStatementImportTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        override = override_settings(RECONCILIATION_EXPORT_ROOT=directory.name)
        override.enable()
        self.addCleanup(override.disable)
        self.supplier = Supplier.objects.create(supplier_code='TEST',supplier_name='TEST Supplier')
        self.customer = Customer.objects.create(first_name='TEST')
        self.booking = Booking.objects.create(supplier=self.supplier,customer=self.customer,
            supplier_booking_number='REF-A',status='CONFIRMED',manual_vehicle_price_gross=500)

    def test_closed_paid_report_keeps_source_lines_without_inventing_payment_or_changing_orders(self):
        data = report()
        old = Reconciliation.objects.create(month=date(2026,10,1),supplier=self.supplier)
        before = (self.booking.status,self.booking.total_price_gross,self.customer.first_name)
        import_confirmed([data],actor='TEST owner',confirm_reviewed_and_paid=True)
        batch = Reconciliation.objects.get(month=date(2026,11,1))
        self.assertEqual(batch.state,'CLOSED')
        self.assertTrue(batch.payment_confirmed_by_owner)
        self.assertEqual(batch.received,0)
        self.assertEqual(batch.employee_paid,0)
        self.assertEqual(batch.invoice_number,'')
        self.assertIsNone(batch.invoice_amount)
        self.assertIsNone(batch.received_date)
        batch.full_clean()
        self.assertEqual(batch.rows.count(),2)
        self.assertEqual(sum(len(r.supplier_lines) for r in batch.rows.all()),3)
        self.assertEqual(batch.rows.get(number='REF-B').decision,'STATEMENT')
        self.assertEqual(batch.rows.get(number='REF-A').booking_id,self.booking.pk)
        self.booking.refresh_from_db()
        self.customer.refresh_from_db()
        self.assertEqual((self.booking.status,self.booking.total_price_gross,self.customer.first_name),before)
        old.refresh_from_db()
        self.assertEqual(old.state,'DRAFT')
        import_confirmed([data],actor='TEST owner',confirm_reviewed_and_paid=True)
        self.assertEqual(batch.rows.count(),2)
        self.assertEqual(batch.revisions.count(),1)
        following = Reconciliation.objects.create(month=date(2026,12,1),supplier=self.supplier)
        self.assertEqual(prior_rows(following)['REF-B'].decision,'STATEMENT')

    def test_internal_number_in_other_supplier_does_not_link_a_statement(self):
        other = Supplier.objects.create(supplier_code='OTHER',supplier_name='TEST OTHER')
        unrelated = Booking.objects.create(supplier=other,customer=self.customer,supplier_booking_number='REF-B')
        data = report()
        data['lines'][2]['number'] = unrelated.booking_number
        import_confirmed([data],actor='TEST owner',confirm_reviewed_and_paid=True)
        row = Row.objects.get(number=unrelated.booking_number)
        self.assertIsNone(row.booking_id)
        self.assertEqual(row.decision,'STATEMENT')

    def test_reused_number_across_rental_dates_does_not_force_one_booking_link(self):
        data = report()
        data['lines'][0].update(pickup='2026-11-01',return_date='2026-11-02')
        data['lines'][1].update(pickup='2026-11-03',return_date='2026-11-04')
        import_confirmed([data],actor='TEST owner',confirm_reviewed_and_paid=True)
        row = Row.objects.get(number='REF-A')
        self.assertIsNone(row.booking_id)
        self.assertEqual(row.decision,'STATEMENT')

    def test_confirmation_is_required_and_existing_work_is_not_overwritten(self):
        with self.assertRaises(ValidationError):
            import_confirmed([report()],actor='TEST owner')
        self.assertFalse(Reconciliation.objects.exists())
        batch = Reconciliation.objects.create(month=date(2026,11,1),supplier=self.supplier)
        Row.objects.create(reconciliation=batch,number='KEEP',note='TEST WORK')
        with self.assertRaises(ValidationError):
            import_confirmed([report()],actor='TEST owner',confirm_reviewed_and_paid=True)
        self.assertEqual(batch.rows.get().note,'TEST WORK')

    def test_invalid_second_report_rolls_back_whole_transfer(self):
        bad = deepcopy(report())
        bad['supplier'] = 'MISSING'
        bad['net_total'] = '1'
        with self.assertRaises(ValidationError):
            import_confirmed([report(),bad],actor='TEST owner',confirm_reviewed_and_paid=True)
        self.assertFalse(Reconciliation.objects.exists())

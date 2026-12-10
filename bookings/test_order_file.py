import tempfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from customers.models import Customer
from reconciliation.models import Reconciliation, Row
from suppliers.models import Supplier
from .models import Booking, OrderFileSync
from .order_file import (FIELDS, merge_fields, trip_date, workbook_bytes, read_file, prepare_sync,
                         apply_sync, export_sync, create_snapshot)


def values(**kwargs):
    return {**dict.fromkeys(FIELDS,''),'firm':'T','name':'TEST CLIENT','gross':'123.00',
        'number':'TEST-001','status':'Обычный','pickup':'10/11/2026, 12:00, TEST AIRPORT',
        'return':'12/11/2026, 12:00, TEST AIRPORT',**kwargs}


def file_bytes(field):
    with field.open('rb') as handle:
        return handle.read()


def excel(row):
    return workbook_bytes([{'values':row,'key':'TEST-ROW','currency':'PLN'}])


class MergeTests(SimpleTestCase):
    def test_orders_accept_iso_dates_preserved_from_excel(self):
        parsed=timezone.localtime(trip_date('2026-11-10T12:15:00, TEST AIRPORT'))
        self.assertEqual((parsed.year,parsed.month,parsed.day,parsed.hour,parsed.minute),(2026,11,10,12,15))
        self.assertIsNone(trip_date('2026-02-31T12:15:00'))

    def test_numeric_zero_in_excel_is_a_known_gross_amount(self):
        rows,_=read_file(excel(values(gross='0.00')))
        self.assertEqual(rows[0]['values']['gross'],'0.00')

    def test_three_way_preserves_independent_changes_and_reports_collision(self):
        base=values()
        left={**base,'email':'excel@example.test'}
        right={**base,'phone':'123'}
        merged,conflicts=merge_fields(base,left,right)
        self.assertEqual(conflicts,[])
        self.assertEqual(merged['email'],'excel@example.test')
        self.assertEqual(merged['phone'],'123')
        _,conflicts=merge_fields(base,{**base,'gross':'246.00'},{**base,'gross':'369.00'})
        self.assertEqual(conflicts,['gross'])

    def test_first_merge_never_overwrites_different_nonempty_values(self):
        merged,conflicts=merge_fields(None,values(email='x@example.test'),values(email='y@example.test'))
        self.assertEqual(conflicts,['email'])


class OrderFileTests(TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.setting=override_settings(MEDIA_ROOT=self.temp.name)
        self.setting.enable()
        self.addCleanup(self.setting.disable)
        self.backup=patch('bookings.order_file.database_backup',return_value=self.temp.name+'/test-backup.sqlite3')
        self.backup.start()
        self.addCleanup(self.backup.stop)
        self.user=get_user_model().objects.create_user('sync-owner',is_staff=True)
        self.supplier=Supplier.objects.create(supplier_name='TEST SUPPLIER',supplier_code='TEST',working_file_code='T')

    def test_preview_then_apply_historical_once_and_no_mail(self):
        run=prepare_sync(self.user,excel(values()))
        self.assertEqual(Booking.objects.count(),0)
        self.assertEqual(run.plan['rows'][0]['action'],'create')
        applied=apply_sync(run,self.user)
        self.assertEqual(Booking.objects.count(),1)
        booking=Booking.objects.get()
        self.assertEqual(booking.total_price_gross,Decimal('123'))
        self.assertEqual(booking.customer_name_snapshot,'TEST CLIENT')
        self.assertTrue(applied.result)
        with self.assertRaises(ValidationError):
            apply_sync(applied,self.user)
        again=prepare_sync(self.user,file_bytes(applied.result))
        self.assertEqual(again.plan['rows'][0]['action'],'same')
        from django.core import mail
        self.assertEqual(len(mail.outbox),0)

    def test_stale_preview_and_dual_price_edits_block_changes(self):
        run=apply_sync(prepare_sync(self.user,excel(values())),self.user)
        content=file_bytes(run.result)
        book=load_workbook(BytesIO(content))
        book['Заказы']['F2']=246
        output=BytesIO();book.save(output)
        preview=prepare_sync(self.user,output.getvalue())
        self.assertEqual(preview.plan['rows'][0]['action'],'update')
        Booking.objects.update(total_price_gross=369)
        with self.assertRaises(ValidationError):
            apply_sync(preview,self.user)
        preview=prepare_sync(self.user,output.getvalue())
        self.assertEqual(preview.plan['rows'][0]['action'],'conflict')
        self.assertEqual(Booking.objects.get().total_price_gross,Decimal('369'))

    def test_price_update_is_audited_and_preserves_price_components(self):
        run=apply_sync(prepare_sync(self.user,excel(values())),self.user)
        book=load_workbook(BytesIO(file_bytes(run.result)))
        book['Заказы']['F2']=150
        output=BytesIO();book.save(output)
        updated=apply_sync(prepare_sync(self.user,output.getvalue()),self.user)
        booking=Booking.objects.get()
        self.assertEqual(booking.vehicle_price_gross,Decimal('123'))
        self.assertEqual(booking.manual_adjustment_amount,Decimal('27'))
        self.assertEqual(booking.total_price_gross,Decimal('150'))
        self.assertEqual(booking.history_events.filter(description__contains='Excel').count(),2)

    def test_export_retains_unmatched_rows_and_never_imports_them(self):
        row=values(number='')
        first=export_sync(self.user,excel(row))
        self.assertEqual(Booking.objects.count(),0)
        second=export_sync(self.user)
        retained,_=read_file(file_bytes(second.result))
        self.assertEqual(len(retained),1)
        self.assertEqual(retained[0]['values']['name'],'TEST CLIENT')
        self.assertEqual(Booking.objects.count(),0)
        target=Path(self.temp.name)/'nightly.xlsx'
        create_snapshot(target)
        self.assertTrue(target.exists())

    def test_export_includes_past_future_archive_and_actual_supplier_payments(self):
        from datetime import date, timedelta

        now = timezone.now()
        customer = Customer.objects.create(first_name='TEST')

        def booking(number, days, status):
            pickup = now + timedelta(days=days)
            return Booking.objects.create(
                supplier=self.supplier, customer=customer, supplier_booking_number=number,
                pickup_datetime=pickup, return_datetime=pickup + timedelta(days=1), status=status,
            )

        paid = booking('TEST-PAID', -12, 'COMPLETED')
        unconfirmed = booking('TEST-UNCONFIRMED', -11, 'COMPLETED')
        booking('TEST-FUTURE', 12, 'CONFIRMED')
        booking('TEST-NO-SHOW', -10, 'NO_SHOW')
        carry = booking('TEST-CARRY', -10, 'COMPLETED')
        archived = booking('TEST-ARCHIVE', -50, 'CANCELLED')
        Booking.all_objects.filter(pk=archived.pk).update(is_archived=True)
        settled = Reconciliation.objects.create(
            month=date(2026, 11, 1), supplier=self.supplier, state='CLOSED', payment_confirmed_by_owner=True,
        )
        settled.rows.create(number='PREVIOUS-SUPPLIER-NUMBER', booking=paid, decision='INCLUDE',
                            supplier_lines=[{'number':'PREVIOUS-SUPPLIER-NUMBER'}])
        settled.rows.create(number='TEST-CARRY', booking=carry, decision='CARRY')
        Reconciliation.objects.create(
            month=date(2026, 10, 1), supplier=self.supplier, state='CLOSED',
        ).rows.create(number='TEST-UNCONFIRMED', booking=unconfirmed, decision='INCLUDE',
                      supplier_lines=[{'number':'TEST-UNCONFIRMED'}])

        run = export_sync(self.user)
        content = file_bytes(run.result)
        book = load_workbook(BytesIO(content))
        statuses = {row[9]:row[25:27] for row in book['Заказы'].iter_rows(min_row=2,values_only=True)}
        self.assertEqual(statuses['TEST-PAID'], ('Оплачено','11.2026'))
        self.assertEqual(statuses['TEST-UNCONFIRMED'][0], 'Оплата не подтверждена')
        self.assertEqual(statuses['TEST-CARRY'][0], 'Оплата не подтверждена')
        self.assertEqual(statuses['TEST-FUTURE'][0], 'Предстоящая аренда')
        self.assertEqual(statuses['TEST-NO-SHOW'][0], 'Неявка')
        self.assertEqual(book['Архив заказов']['J2'].value, 'TEST-ARCHIVE')
        self.assertEqual(book['Сверки и оплата']['D2'].value, 'Оплачено')
        self.assertEqual(len(book['Заказы'].conditional_formatting), 1)
        preview = prepare_sync(self.user,content)
        self.assertTrue(all(row['action']=='same' for row in preview.plan['rows']))
        self.assertEqual(Booking.all_objects.count(),6)

        target=Path(self.temp.name)/'nightly.xlsx'
        create_snapshot(target)
        snapshot=load_workbook(target,read_only=True)
        self.assertEqual(snapshot['Сверки и оплата']['D2'].value, 'Оплачено')
        snapshot.close()

    def test_unlinked_statement_needs_an_unambiguous_number_and_matching_dates(self):
        from datetime import date

        report = Reconciliation.objects.create(
            month=date(2026, 11, 1), supplier=self.supplier,state='CLOSED',payment_confirmed_by_owner=True,
        )
        for number, day in [('MATCH','2026-11-10'),('WRONG-DAY','2026-11-01'),('DUPLICATE','2026-11-10')]:
            report.rows.create(number=number, decision='STATEMENT', supplier_lines=[{'pickup':day}])
        original = workbook_bytes([
            {'key':str(i),'values':values(number=number)}
            for i,number in enumerate(('MATCH','WRONG-DAY','DUPLICATE','DUPLICATE'))
        ])
        exported = export_sync(self.user,original)
        book = load_workbook(BytesIO(file_bytes(exported.result)))
        status = {}
        for row in book['Заказы'].iter_rows(min_row=2,values_only=True):
            status.setdefault(row[9],[]).append(row[25])
        self.assertEqual(status['MATCH'], ['Оплачено'])
        self.assertEqual(status['WRONG-DAY'], ['Оплата не подтверждена'])
        self.assertEqual(status['DUPLICATE'], ['Оплата не подтверждена'] * 2)

    def test_duplicate_rows_and_formula_text(self):
        content=workbook_bytes([{'values':values(),'key':'A'}, {'values':values(),'key':'B'}])
        run=prepare_sync(self.user,content)
        self.assertTrue(all(r['action']=='conflict' for r in run.plan['rows']))
        row=values(name='=TEST-NAME')
        parsed,_=read_file(excel(row))
        self.assertEqual(parsed[0]['values']['name'],'=TEST-NAME')

    def test_access_and_csrf_get_does_not_write(self):
        url=reverse('quotes:order_file')
        self.assertEqual(self.client.get(url).status_code,302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code,200)
        self.assertEqual(OrderFileSync.objects.count(),0)
        ordinary=get_user_model().objects.create_user('ordinary')
        self.client.force_login(ordinary)
        self.assertEqual(self.client.get(url).status_code,403)

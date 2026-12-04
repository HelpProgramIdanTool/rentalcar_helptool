"""Transfer owner-reviewed statements without inventing invoice/payment details."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
import hashlib
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from bookings.models import Booking
from suppliers.models import Supplier
from .models import Reconciliation, Row, Upload
from .parsing import identifier
from .history import prior_rows
from .services import close, is_direct


def validate_reports(reports):
    keys = set()
    for report in reports:
        month = date.fromisoformat(report['month'])
        key = (report['supplier'], month)
        if month.day != 1 or key in keys or not report['lines']:
            raise ValidationError('Invalid or duplicate supplier period')
        keys.add(key)
        for line in report['lines']:
            if not identifier(line['number']):
                raise ValidationError('Statement number is required')
            for field in ('net', 'gross'):
                if line.get(field) is not None and not Decimal(str(line[field])).is_finite():
                    raise ValidationError('Invalid statement amount')
            if line.get('net') is None:
                raise ValidationError('A documented net amount is required')
        net = sum((Decimal(str(line['net'])) for line in report['lines']), Decimal(0))
        if net != Decimal(report['net_total']):
            raise ValidationError('Statement net total does not match source rows')
        if report.get('gross_total') is not None:
            if any(line.get('gross') is None for line in report['lines']):
                raise ValidationError('Incomplete gross amounts')
            if sum((Decimal(str(line['gross'])) for line in report['lines']), Decimal(0)) != Decimal(report['gross_total']):
                raise ValidationError('Statement gross total does not match source rows')


@transaction.atomic
def import_confirmed(reports, *, actor, confirm_reviewed_and_paid=False):
    if not confirm_reviewed_and_paid:
        raise ValidationError('Explicit owner confirmation is required')
    validate_reports(reports)
    result = []
    for report in reports:
        supplier = Supplier.objects.get(supplier_name__iexact=report['supplier'])
        # Serialize imports for this supplier before creating the monthly batch.
        Supplier.objects.select_for_update().get(pk=supplier.pk)
        batch, created = Reconciliation.objects.get_or_create(supplier=supplier, month=date.fromisoformat(report['month']))
        content = json.dumps(report, sort_keys=True, ensure_ascii=False).encode('utf-8')
        digest = hashlib.sha256(content).hexdigest()
        if not created and (batch.rows.exists() or batch.uploads.exists()):
            if batch.uploads.filter(digest=digest).exists() and batch.state == 'CLOSED' and batch.payment_confirmed_by_owner:
                result.append((str(batch), 'already imported'))
                continue
            raise ValidationError(f'{batch}: existing data will not be overwritten')
        if batch.state != 'DRAFT' or batch.received or batch.employee_paid:
            raise ValidationError(f'{batch}: unexpected existing state')
        Upload.objects.create(reconciliation=batch, kind='SUPPLIER',
            name=report['source_file']+'.confirmed.json', digest=digest, content=content,
            mapping={'source_workbook': report['source_file'], 'source_sha256': report['source_sha256'],
                     'owner_reviewed': True, 'owner_confirmed_paid': True})
        batch.direct_orderer = report.get('direct_orderer', '')
        batch.direct_prefixes = report.get('direct_prefixes', '')
        batch.direct_rate = Decimal(str(report.get('direct_rate', 0)))
        batch.payment_confirmed_by_owner = True
        batch.save()
        known = defaultdict(list)
        for booking in Booking.all_objects.filter(supplier=supplier).exclude(supplier_booking_number=''):
            known[identifier(booking.supplier_booking_number)].append(booking)
        grouped = defaultdict(list)
        for line in report['lines']:
            grouped[identifier(line['number'])].append(line)
        history = prior_rows(batch)
        for number, lines in grouped.items():
            matches = {b.pk: b for b in known.get(number, [])}
            for line in lines:
                for booking in known.get(identifier(line.get('alternate_number', '')), []):
                    matches[booking.pk] = booking
            booking = next(iter(matches.values())) if len(matches) == 1 else None
            periods = {(line.get('pickup'), line.get('return')) for line in lines}
            if len(periods) > 1 and number not in report.get('employee_numbers', []):
                # Reused external numbers across different rentals are not
                # proof that all source rows belong to one database booking.
                booking = None
            decision = 'STATEMENT'
            previous = history.get(number)
            if previous and previous.decision in ('INCLUDE', 'DIRECT', 'STATEMENT'):
                decision = 'PREVIOUS'
            elif is_direct(batch, lines):
                decision = 'DIRECT'
            elif booking and not booking.is_archived and booking.status not in ('CANCELLED', 'NO_SHOW'):
                decision = 'INCLUDE'
            Row.objects.create(reconciliation=batch, number=number, supplier_lines=lines,
                booking=booking, decision=decision, previous_row=previous if decision == 'PREVIOUS' else None,
                employee_data={'number': number, 'owner_confirmed_employee_list': True}
                    if number in report.get('employee_numbers', []) else {},
                note='Owner confirmed the supplier statement reconciled and paid. Payment details not supplied. '
                     'No booking prices, statuses, customers or employee payments changed.')
        for number in report.get('carry_numbers', []):
            if identifier(number) in grouped:
                raise ValidationError('A supplier statement row cannot also be carried forward')
            matches = known.get(identifier(number), [])
            Row.objects.create(reconciliation=batch, number=identifier(number),
                booking=matches[0] if len(matches) == 1 else None, decision='CARRY',
                own={'number': number, 'owner_confirmed_carry': True},
                note='Owner explicitly carried this reservation to the next reporting month.')
        close(batch, actor)
        result.append((str(batch), len(report['lines'])))
    return result

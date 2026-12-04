"""Read versioned Comfort tariffs without relying on fixed Excel row numbers."""
import re
from datetime import date
from decimal import Decimal

from django.core.management.base import CommandError
from django.db import transaction
from openpyxl import load_workbook

from .models import PriceList, Supplier, VehicleGroup, VehicleModel, VehicleComparisonClass
from .management.commands.import_vehicle_groups import split_models, transmission_from_acriss, body_type_from_acriss
from .management.commands.import_vehicle_rates import upsert_ranges, upsert_season, upsert_rate


def read_comfort_workbook(path):
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        dates = re.findall(r'\d{4}-\d{2}-\d{2}', str(workbook['Dates']['B1'].value))
        if len(dates) != 2 or dates[0] > dates[1]:
            raise CommandError('Invalid high season dates')
        payload = {'high_start': dates[0], 'high_end': dates[1], 'sheets': {}}
        for name in ('Idan', 'Subagents'):
            seasons = {'high': [], 'low': []}
            section = None
            for row in workbook[name].iter_rows(values_only=True):
                title = str(row[0] or '').upper()
                if 'SEASON' in title:
                    section = ('high' if 'HIGH SEASON' in title else 'low') if 'WITH COMFORT PACKAGE' in title else None
                    continue
                if section is None or len(row) < 10 or not re.fullmatch(r'[A-Z]{4}', str(row[1] or '')):
                    continue
                rates = list(row[4:9])
                unavailable = str(row[3] or '').strip().upper() == 'BRAK AUT'
                if not unavailable and any(type(x) not in (int, float) or x <= 0 for x in rates):
                    raise CommandError(f'Invalid Comfort prices: {name}, {row[1]}')
                seasons[section].append({'code': row[1], 'name': row[0], 'fleet': row[3],
                    'prices': rates if not unavailable else [], 'deposit': row[9], 'available': not unavailable})
            if not seasons['high'] or {r['code'] for r in seasons['high']} != {r['code'] for r in seasons['low']}:
                raise CommandError(f'Incomplete Comfort sections: {name}')
            payload['sheets'][name] = seasons
        return payload
    finally:
        workbook.close()


def validate_payload(payload):
    start, end = date.fromisoformat(payload['high_start']), date.fromisoformat(payload['high_end'])
    if start > end:
        raise CommandError('Invalid season dates')
    expected = None
    for name in ('Idan', 'Subagents'):
        for season in ('high', 'low'):
            rows = payload['sheets'][name][season]
            codes = [r['code'] for r in rows]
            if not rows or len(set(codes)) != len(codes):
                raise CommandError('Empty or duplicate groups')
            signature = {r['code']: (r['available'], Decimal(str(r['deposit']))) for r in rows}
            if expected is not None and signature != expected:
                raise CommandError('Group availability/deposits differ between sections; manual review required')
            expected = signature
            for row in rows:
                if row['available'] and (len(row['prices']) != 5 or any(Decimal(str(x)) <= 0 for x in row['prices'])):
                    raise CommandError('Invalid daily prices')
                if row['deposit'] is None or Decimal(str(row['deposit'])) < 0:
                    raise CommandError('Invalid deposit')
    return start, end


@transaction.atomic
def apply_price_list(payload, *, supplier, version, effective_from, source_file):
    high_start, high_end = validate_payload(payload)
    if supplier.price_lists.filter(version__in=(version, version + '-SUBAGENT')).exists():
        raise CommandError('Version already exists; existing tariffs must not be overwritten')
    groups = {}
    source = payload['sheets']['Idan']['low']
    present_codes = {r['code'] for r in source}
    supplier.vehicle_groups.exclude(group_code__in=present_codes).update(is_active=False, show_in_offers=False)
    for order, row in enumerate(source, 1):
        code = row['code']
        group, _ = VehicleGroup.objects.get_or_create(supplier=supplier, group_code=code)
        group.group_name = row['name']
        group.transmission = transmission_from_acriss(code)
        group.body_type = body_type_from_acriss(code) or group.body_type
        group.is_active = group.show_in_offers = row['available']
        group.deposit_amount = Decimal(str(row['deposit']))
        group.deposit_currency = 'PLN'
        group.excess_amount = 0
        group.display_order = order
        group.rate_source_group = None
        group.save()
        group.models.update(is_active=False)
        if row['available']:
            for index, (brand, model) in enumerate(split_models(row['fleet'], with_counts=True)):
                VehicleModel.objects.update_or_create(vehicle_group=group, brand=brand, model=model,
                    defaults={'is_active': True, 'display_order': index})
        groups[code] = group
    # Keep category labels editable; merge only membership for the new groups.
    related = {'CFMR': ('IFMR', 'SUV_SMALL_MANUAL'), 'CFAR': ('IFAR', 'SUV_SMALL_AUTO'),
               'CFAH': ('CFAR', 'SUV_SMALL_AUTO'), 'IFAH': ('IFAR', 'SUV_MEDIUM_AUTO'),
               'CLAH': ('CLAR', 'C_AUTO_SEDAN')}
    for code, (sibling_code, comparison_code) in related.items():
        group = groups.get(code)
        if not group:
            continue
        comparison, _ = VehicleComparisonClass.objects.get_or_create(code=comparison_code,
            defaults={'name': group.group_name, 'display_order': group.display_order * 10})
        comparison.vehicle_groups.add(group)
        sibling = supplier.vehicle_groups.filter(group_code=sibling_code).first()
        if sibling:
            categories = sibling.form_categories.all()
            if code in ('CFMR', 'CFAR', 'CFAH'):
                categories = categories.filter(name__contains='SUV קטן')
            elif code == 'IFAH':
                categories = categories.filter(name__contains='SUV בינוני')
            group.form_categories.add(*categories)
    hybrid_category = supplier.vehicle_groups.filter(group_code='CLAH').first()
    if hybrid_category:
        for code in ('CFAH', 'IFAH'):
            if code in groups:
                groups[code].form_categories.add(*hybrid_category.form_categories.filter(name__contains='היברידי'))
                groups[code].fuel_type_note = 'היברידי'
                groups[code].save(update_fields=['fuel_type_note'])
    results = []
    for sheet, audience in (('Idan', 'STANDARD'), ('Subagents', 'SUBAGENT')):
        supplier.price_lists.filter(audience=audience, status='ACTIVE').update(status='ARCHIVED')
        price_list = PriceList.objects.create(supplier=supplier, version=version if sheet == 'Idan' else version + '-SUBAGENT',
            name=f'Comfort {version} — {sheet}', effective_from=effective_from,
            repeat_annually=False, status='ACTIVE', source_type='EXCEL', source_file=source_file,
            audience=audience, note='Comfort only; season determined by pickup date.')
        ranges = upsert_ranges(price_list, [('D1','1',1,1),('D2','2',2,2),('D3_6','3–6',3,6),
            ('D7_14','7–14',7,14),('D15_PLUS','15+',15,None)])
        low = upsert_season(price_list, 'LOW', 'Low season', effective_from, None)
        high = upsert_season(price_list, 'HIGH', 'High season', high_start, high_end)
        high.priority = 10
        high.save(update_fields=['priority'])
        count = 0
        for key, season in (('low', low), ('high', high)):
            for row in payload['sheets'][sheet][key]:
                if row['available']:
                    for band, price in zip(ranges, row['prices']):
                        upsert_rate(season, groups[row['code']], band, price, 'Comfort package')
                        count += 1
        results.append((price_list, count))
    conditions = dict(supplier.customer_conditions or {})
    conditions.update(preserve_booking_tariff=True, price_guarantee_days=10)
    supplier.customer_conditions = conditions
    supplier.save(update_fields=['customer_conditions'])
    return results

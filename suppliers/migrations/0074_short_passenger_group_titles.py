"""Only wording changes. Do not change seats, memberships, prices or stored offers."""
from django.db import migrations
from django.db.models import Q


TITLES = {
    'nine-seat-minibus': ('מיניבוס 9 מקומות', '9-seat minibus', 'Минибус 9 мест', 'Minibus 9-osobowy'),
    'seven-seat-minivan': ('מיניוואן 7 מקומות (5+2)', '7-seat minivan (5+2)', 'Минивэн 7 мест (5+2)', 'Minivan 7-osobowy (5+2)'),
    'seven-seat-suv': ('SUV 7 מקומות (5+2)', '7-seat SUV (5+2)', 'SUV 7 мест (5+2)', 'SUV 7-osobowy (5+2)'),
}
GEARBOX = {
    'MANUAL': ('ידני', 'manual', 'механика', 'manualny'),
    'AUTOMATIC': ('אוטומטי', 'automatic', 'автомат', 'automatyczny'),
}
# Cover a catalogue imported after the website mapping migration, too.
GROUPS = {
    'Kaizen Rent': {'FVMR': 'nine-seat-minibus', 'FVAR': 'nine-seat-minibus', 'SVAR': 'seven-seat-minivan'},
    'One Rent': {'PVMD': 'nine-seat-minibus', 'PVAD': 'nine-seat-minibus',
                 'FVAR': 'seven-seat-suv', 'SVAD': 'seven-seat-minivan'},
    'Car Free': {'BUS-9-SEATER-AUTOMATIC': 'nine-seat-minibus', 'BUS-9-SEATER-MANUAL': 'nine-seat-minibus',
                 'SUV-7-SEATER-AUTOMATIC': 'seven-seat-suv'},
    'MM Cars': {'R': 'nine-seat-minibus'},
}


def short_titles(apps, schema_editor):
    alias = schema_editor.connection.alias
    def rows(model):
        return apps.get_model('suppliers', model).objects.using(alias)

    for code, (he, en, _, _) in TITLES.items():
        rows('WebsiteVehicleCategory').filter(code=code).update(name_he=he, name_en=en)
    names = rows('FormVehicleCategory')
    for old in names.filter(name__in=['מיניבוס 9 מקומות כולל נהג', 'מיניבוס 9 מקומות כולל הנהג']):
        current = names.filter(name=TITLES['nine-seat-minibus'][0]).first()
        if not current:
            old.name = TITLES['nine-seat-minibus'][0]
            old.save(update_fields=['name'])
        elif old.is_active:
            current.vehicle_groups.add(*old.vehicle_groups.all())
            current.is_active = True
            current.save(update_fields=['is_active'])
            old.is_active = False
            old.save(update_fields=['is_active'])

    mapped = dict(rows('WebsiteVehicleGroup').values_list('vehicle_group_id', 'category__code'))
    selected = Q(category='NINE_SEAT') | Q(pk__in=[pk for pk, code in mapped.items() if code in TITLES])
    for supplier, codes in GROUPS.items():
        selected |= Q(supplier__supplier_name__iexact=supplier, group_code__in=list(codes))
    known = {(supplier.casefold(), code): value for supplier, codes in GROUPS.items() for code, value in codes.items()}
    for group in rows('VehicleGroup').filter(selected).select_related('supplier'):
        key = (group.supplier.supplier_name.casefold(), group.group_code)
        category = mapped.get(group.pk, known.get(key, 'nine-seat-minibus'))
        if category not in TITLES:
            continue
        he, en, _, _ = TITLES[category]
        if category == 'nine-seat-minibus' and group.transmission in GEARBOX:
            suffix = GEARBOX[group.transmission]
            he, en = he + ' — ' + suffix[0], en + ' — ' + suffix[1]
        group.customer_name_he, group.customer_name_en = he, en
        group.save(update_fields=['customer_name_he', 'customer_name_en'])

    for code, title in [('PASSENGER_VAN_AUTO', 'Минибус 9 мест — автомат'),
                        ('PASSENGER_VAN_MANUAL', 'Минибус 9 мест — механика'),
                        ('SUV_7_AUTO', 'SUV 7 мест (5+2)'), ('SEVEN_SEAT_AUTO', 'Минивэн 7 мест (5+2)')]:
        rows('VehicleComparisonClass').filter(code=code).update(name=title)
    templates = apps.get_model('quotes', 'QuoteTemplate').objects.using(alias)
    for template in templates.filter(language__in=['Russian', 'Polish']):
        index = 2 if template.language == 'Russian' else 3
        presentation = dict(template.presentation or {})
        translations = dict(presentation.get('translations', {}))
        for titles in TITLES.values():
            translations.update(dict.fromkeys(titles[:2], titles[index]))
        for suffix in GEARBOX.values():
            titles = [a + ' — ' + b for a, b in zip(TITLES['nine-seat-minibus'], suffix)]
            translations.update(dict.fromkeys(titles[:2], titles[index]))
        presentation['translations'] = translations
        template.presentation = presentation
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0073_website_premium_suv_sizes'), ('quotes', '0058_website_quote_email_state')]
    operations = [migrations.RunPython(short_titles, migrations.RunPython.noop)]

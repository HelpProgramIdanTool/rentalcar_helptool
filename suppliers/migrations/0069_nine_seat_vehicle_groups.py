"""Correct the owner-confirmed R and former 8/9-seat catalogue groups."""

from django.db import migrations
from django.db.models import Q


LEGACY_CATEGORY = 'רכב 8/9 מקומות'
NINE_SEAT_CATEGORY = 'מיניבוס 9 מקומות כולל נהג'
SUPPLIER_GROUPS = {
    'Kaizen Rent': ('FVMR', 'FVAR'),
    'One Rent': ('FVMR', 'FVAR', 'PVMD', 'PVAD'),
    'Car Free': ('BUS-9-SEATER-AUTOMATIC', 'BUS-9-SEATER-MANUAL'),
}
TITLES = {
    'Hebrew': NINE_SEAT_CATEGORY,
    'English': '9-seat minibus including driver',
    'Russian': 'Микроавтобус на 9 мест, включая водителя',
    'Polish': 'Minibus 9-osobowy łącznie z kierowcą',
}
TRANSMISSIONS = {
    'MANUAL': ('ידני', 'manual', 'механика', 'manualny'),
    'AUTOMATIC': ('אוטומטי', 'automatic', 'автомат', 'automatyczny'),
}


def correct_groups(apps, schema_editor):
    alias = schema_editor.connection.alias
    Group = apps.get_model('suppliers', 'VehicleGroup')
    Comparison = apps.get_model('suppliers', 'VehicleComparisonClass')
    Category = apps.get_model('suppliers', 'FormVehicleCategory')
    Template = apps.get_model('quotes', 'QuoteTemplate')

    match = Q(form_categories__name=LEGACY_CATEGORY)
    for supplier, codes in SUPPLIER_GROUPS.items():
        match |= Q(supplier__supplier_name__iexact=supplier) & (
            Q(group_code__in=codes) | Q(group_name__iregex=r'^r($|[ _–-])')
            | Q(category='NINE_SEAT') | Q(seats=8)
            | Q(comparison_classes__code='PASSENGER_VAN_AUTO')
        )
    groups = list(Group.objects.using(alias).filter(match).distinct())
    if not groups:
        return

    comparisons = Comparison.objects.using(alias)
    automatic, _ = comparisons.get_or_create(code='PASSENGER_VAN_AUTO', defaults={'display_order': 160})
    automatic.name = TITLES['Russian'] + ' — автомат'
    automatic.save(update_fields=['name'])
    if any(group.transmission == 'MANUAL' for group in groups):
        manual, _ = comparisons.get_or_create(code='PASSENGER_VAN_MANUAL', defaults={
            'display_order': 159, 'name': TITLES['Russian'] + ' — механика',
        })

    localized = {language: {} for language in ('Russian', 'Polish')}
    old_classes = list(comparisons.filter(code__in=('SUV_7_AUTO', 'SEVEN_SEAT_AUTO')))
    for group in groups:
        titles = dict(TITLES)
        for language, suffix in zip(titles, TRANSMISSIONS.get(group.transmission, ())):
            titles[language] += ' — ' + suffix
        group.seats = 9
        group.category = 'NINE_SEAT'
        if group.body_type not in ('MINIVAN', 'VAN'):
            group.body_type = 'MINIVAN'
        group.customer_name_he = titles['Hebrew']
        group.customer_name_en = titles['English']
        group.save(update_fields=['seats', 'category', 'body_type', 'customer_name_he', 'customer_name_en'])
        group.comparison_classes.remove(*old_classes)
        if group.transmission == 'AUTOMATIC':
            group.comparison_classes.add(automatic)
        elif group.transmission == 'MANUAL':
            group.comparison_classes.remove(automatic)
            group.comparison_classes.add(manual)
        for language in localized:
            for source in (titles['Hebrew'], titles['English']):
                localized[language][source] = titles[language]

    categories = Category.objects.using(alias)
    if categories.filter(is_active=True).exists():
        category, _ = categories.update_or_create(name=NINE_SEAT_CATEGORY, defaults={'is_active': True})
        category.vehicle_groups.add(*groups)
        categories.filter(name=LEGACY_CATEGORY).update(is_active=False)
        for seven_seats in categories.filter(name__contains='7 מקומות'):
            seven_seats.vehicle_groups.remove(*groups)

    for template in Template.objects.using(alias).filter(language__in=localized):
        presentation = dict(template.presentation or {})
        translations = dict(presentation.get('translations', {}))
        translations.update(localized[template.language])
        presentation['translations'] = translations
        template.presentation = presentation
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0068_kaizen_nine_seat_names')]
    operations = [migrations.RunPython(correct_groups, migrations.RunPython.noop)]

"""Restore One Rent's original seven-seat SUV classification for FVAR."""

from django.db import migrations
from django.db.models import Q
from django.utils import timezone


TITLE_HE = 'SUV עם 7 מקומות כולל נהג — אוטומטי'
TITLE_EN = '7-seat SUV including driver — automatic'
TITLE_TRANSLATIONS = {
    'Russian': '7-местный SUV, включая водителя — автомат',
    'Polish': 'SUV 7-osobowy łącznie z kierowcą — automatyczny',
}
SEVEN_SEAT_CATEGORY = 'רכב של 7 מקומות'
NINE_SEAT_CATEGORIES = ('רכב 8/9 מקומות', 'מיניבוס 9 מקומות כולל נהג')
INCORRECT_TITLE = 'מיניבוס 9 מקומות כולל נהג — אוטומטי'


def restore_one_rent_fvar(apps, schema_editor):
    alias = schema_editor.connection.alias
    Group = apps.get_model('suppliers', 'VehicleGroup')
    group = Group.objects.using(alias).filter(
        supplier__supplier_name__iexact='One Rent', group_code='FVAR'
    ).first()
    if group is None:
        return

    group.seats = 7
    group.body_type = 'SUV'
    group.category = 'SEVEN_SEAT'
    group.customer_name_he = TITLE_HE
    group.customer_name_en = TITLE_EN
    group.save(update_fields=['seats', 'body_type', 'category', 'customer_name_he', 'customer_name_en'])

    Comparison = apps.get_model('suppliers', 'VehicleComparisonClass')
    seven_seat, _ = Comparison.objects.using(alias).get_or_create(
        code='SUV_7_AUTO', defaults={'name': 'SUV, 7 мест — автомат', 'display_order': 130},
    )
    group.comparison_classes.remove(*group.comparison_classes.filter(
        code__in=('PASSENGER_VAN_AUTO', 'PASSENGER_VAN_MANUAL'),
    ))
    group.comparison_classes.add(seven_seat)

    group.form_categories.remove(*group.form_categories.filter(name__in=NINE_SEAT_CATEGORIES))
    Category = apps.get_model('suppliers', 'FormVehicleCategory')
    category = Category.objects.using(alias).filter(name=SEVEN_SEAT_CATEGORY, is_active=True).first()
    if category is not None:
        category.vehicle_groups.add(group)

    Quote = apps.get_model('quotes', 'Quote')
    drafts = Quote.objects.using(alias).filter(
        status='DRAFT', requested_vehicle_groups=group,
        requested_vehicle_classes__code='PASSENGER_VAN_AUTO',
    )
    for quote in drafts:
        quote.requested_vehicle_classes.add(seven_seat)

    # A customer who received the incorrect capacity needs a fresh review.
    # Changing this option's snapshot uses the existing changed-offer check.
    QuoteOption = apps.get_model('quotes', 'QuoteOption')
    now = timezone.now()
    affected = QuoteOption.objects.using(alias).filter(
        vehicle_group=group, is_included=True, quote__status='SENT',
        quote__pickup_datetime__gt=now, calculation_snapshot__hebrew_vehicle_class=INCORRECT_TITLE,
    ).filter(Q(quote__valid_until__isnull=True) | Q(quote__valid_until__gt=now))
    review_count = 0
    for option in affected.iterator():
        if option.calculation_snapshot.get('requires_manual_booking'):
            continue
        option.calculation_snapshot = {**option.calculation_snapshot, 'requires_manual_booking': True}
        option.save(update_fields=['calculation_snapshot'])
        review_count += 1
    print(f'ONE_RENT_FVAR_OFFERS_FOR_REVIEW: {review_count}')

    Template = apps.get_model('quotes', 'QuoteTemplate')
    for template in Template.objects.using(alias).filter(language__in=TITLE_TRANSLATIONS):
        presentation = dict(template.presentation or {})
        translations = dict(presentation.get('translations', {}))
        translations.update(dict.fromkeys((TITLE_HE, TITLE_EN), TITLE_TRANSLATIONS[template.language]))
        template.presentation = {**presentation, 'translations': translations}
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0069_nine_seat_vehicle_groups')]
    operations = [migrations.RunPython(restore_one_rent_fvar, migrations.RunPython.noop)]

"""Explicit owner-approved website category membership, never guessed from names."""
from django.db import transaction
from .models import FormVehicleCategory, VehicleGroup


LEGACY_NINE_SEAT_CATEGORY = 'רכב 8/9 מקומות'
NINE_SEAT_CATEGORY = 'מיניבוס 9 מקומות כולל נהג'


def category_map():
    categories = list(FormVehicleCategory.objects.filter(is_active=True).prefetch_related('vehicle_groups'))
    mapping = {c.name: {g.pk for g in c.vehicle_groups.all()} for c in categories}
    nine_seats = mapping.get(NINE_SEAT_CATEGORY, mapping.get(LEGACY_NINE_SEAT_CATEGORY))
    if nine_seats is not None:
        mapping[NINE_SEAT_CATEGORY] = mapping[LEGACY_NINE_SEAT_CATEGORY] = nine_seats
    return mapping or None


def validate_mapping(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('mappings'), list):
        raise ValueError('Нужен файл утверждённых соответствий.')
    result = {}
    seen = set()
    for item in payload['mappings']:
        name = str(item['category']).strip()
        if name == LEGACY_NINE_SEAT_CATEGORY:
            name = NINE_SEAT_CATEGORY
        if not name or len(name)>200:
            raise ValueError('Некорректное название категории.')
        group = VehicleGroup.objects.get(supplier__supplier_name=item['supplier'], group_code=item['group_code'])
        key = (name, group.pk)
        if key in seen:
            raise ValueError('Повтор соответствия в файле.')
        seen.add(key)
        result.setdefault(name, set()).add(group.pk)
    if not result:
        raise ValueError('В файле нет соответствий.')
    return result


@transaction.atomic
def apply_mapping(payload):
    mapping = validate_mapping(payload)
    # Replace only this configuration; bookings, prices and historical offers stay intact.
    FormVehicleCategory.objects.exclude(name__in=mapping).update(is_active=False)
    for name, groups in mapping.items():
        category, _ = FormVehicleCategory.objects.update_or_create(name=name, defaults={'is_active':True})
        category.vehicle_groups.set(groups)
    approved_groups = set().union(*mapping.values())
    VehicleGroup.objects.filter(pk__in=approved_groups, is_active=True).update(show_in_offers=True)
    return {'categories':len(mapping), 'memberships':sum(map(len,mapping.values()))}

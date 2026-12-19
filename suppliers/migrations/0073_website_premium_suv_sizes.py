from django.db import migrations


VARIANTS = (
    ('One Rent', 'RGAR', 'premium-small-suv', 'Volvo XC40'),
    ('One Rent', 'PFBD', 'premium-midsize-suv', 'Volvo XC60'),
    ('One Rent', 'LFBD', 'premium-large-suv', 'Audi Q7'),
    ('Car Free', 'SUV-MEDIUM-PREMIUM-AUTOMATIC', 'premium-midsize-suv', 'Lexus NX350h'),
    ('MM Cars', 'PREMIUM SUV', 'premium-midsize-suv', 'Volvo XC60'),
    ('Kaizen Rent', 'PFAR', 'premium-midsize-suv', ''),
    ('Kaizen Rent', 'LFAR', 'premium-large-suv', ''),
)


def set_premium_sizes(apps, schema_editor):
    memberships = apps.get_model('suppliers', 'WebsiteVehicleGroup').objects.using(schema_editor.connection.alias)
    for supplier, code, variant, model in VARIANTS:
        rows = memberships.filter(category__code='premium-suv',
            vehicle_group__supplier__supplier_name__iexact=supplier, vehicle_group__group_code=code)
        rows.filter(website_variant='').update(website_variant=variant)
        if model:
            rows.filter(featured_model='').update(featured_model=model)


def clear_premium_sizes(apps, schema_editor):
    memberships = apps.get_model('suppliers', 'WebsiteVehicleGroup').objects.using(schema_editor.connection.alias)
    for supplier, code, variant, model in VARIANTS:
        rows = memberships.filter(category__code='premium-suv', website_variant=variant,
            vehicle_group__supplier__supplier_name__iexact=supplier, vehicle_group__group_code=code)
        if model:
            rows.filter(featured_model=model).update(featured_model='')
        rows.update(website_variant='')


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0072_website_group_fleet_details')]
    operations = [migrations.RunPython(set_premium_sizes, clear_premium_sizes)]

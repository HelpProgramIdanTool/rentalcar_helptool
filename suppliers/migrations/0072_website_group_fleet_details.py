from django.db import migrations, models


def configure_website_fleet(apps, schema_editor):
    alias = schema_editor.connection.alias
    memberships = apps.get_model('suppliers', 'WebsiteVehicleGroup').objects.using(alias)
    categories = dict(apps.get_model('suppliers', 'WebsiteVehicleCategory').objects.using(alias).values_list('code', 'pk'))
    for code, category, transmission, hybrid, model in (
        ('CLAH', 'family-car', 'AUTOMATIC', True, 'Toyota Corolla'),
        ('CFAH', 'small-suv', 'AUTOMATIC', True, 'Toyota Yaris Cross'),
        ('IFMR', 'midsize-suv', 'MANUAL', False, 'Nissan Qashqai'),
        ('IFAR', 'midsize-suv', 'AUTOMATIC', False, 'Nissan Qashqai'),
        ('IFAH', 'midsize-suv', 'AUTOMATIC', True, 'Toyota C-HR'),
        ('PFAH', 'premium-suv', 'AUTOMATIC', True, 'Lexus NX'),
    ):
        memberships.filter(
            vehicle_group__supplier__supplier_name__iexact='Kaizen Rent',
            vehicle_group__group_code=code,
        ).update(category_id=categories[category], transmission=transmission, is_hybrid=hybrid, featured_model=model)
    for supplier, code, variant in (
        ('Kaizen Rent', 'SPAR', 'special-pickup'),
        ('Kaizen Rent', 'CVMR', 'special-m-passenger'),
        ('Kaizen Rent', 'CKMR', 'special-m-cargo'),
        ('Kaizen Rent', 'OKMR', 'special-n-cargo'),
        ('One Rent', 'SKMD', 'special-n-cargo'),
    ):
        memberships.filter(
            vehicle_group__supplier__supplier_name__iexact=supplier,
            vehicle_group__group_code=code,
        ).update(website_variant=variant)
    for supplier, code in (
        ('Kaizen Rent', 'FFMR'), ('Kaizen Rent', 'FFAR'),
        ('One Rent', 'FFAR'), ('Car Free', 'SUV-BIG-AUTOMATIC'), ('MM Cars', 'SUV AUT'),
    ):
        memberships.filter(
            category__code='large-suv',
            vehicle_group__supplier__supplier_name__iexact=supplier,
            vehicle_group__group_code=code,
        ).update(is_hybrid=False)


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0071_website_vehicle_categories')]

    operations = [
        migrations.AddField('websitevehiclegroup', 'is_hybrid', models.BooleanField(blank=True, null=True)),
        migrations.AddField('websitevehiclegroup', 'featured_model', models.CharField(blank=True, max_length=100)),
        migrations.AddField('websitevehiclegroup', 'website_variant', models.SlugField(blank=True, max_length=40)),
        migrations.RunPython(configure_website_fleet, migrations.RunPython.noop),
    ]

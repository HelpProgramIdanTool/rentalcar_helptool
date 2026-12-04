"""Owner confirmed Kaizen's two-year vehicle age guarantee for all groups."""
from django.db import migrations


BADGES = {
    'Hebrew': 'התחייבות לרכב עד גיל שנתיים',
    'English': 'Vehicles up to 2 years old',
    'Russian': 'Автомобили до 2 лет',
    'Polish': 'Samochody do 2 lat',
}


def add_badge(apps, schema_editor):
    Supplier = apps.get_model('suppliers', 'Supplier')
    for supplier in Supplier.objects.using(schema_editor.connection.alias).filter(supplier_name__iexact='Kaizen Rent'):
        badges = dict(supplier.offer_badges or {})
        for language, text in BADGES.items():
            values = list(badges.get(language, []))
            if text not in values:
                values.append(text)
            badges[language] = values
        supplier.offer_badges = badges
        supplier.save(update_fields=['offer_badges'])


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0065_country_handover_rules')]
    operations = [migrations.RunPython(add_badge, migrations.RunPython.noop)]

"""Display the agreed insured package consistently for the four rental partners."""
from django.db import migrations


BADGES = {
    'Hebrew': 'ביטוח מלא עם ביטול השתתפות עצמית',
    'English': 'Full insurance with zero excess',
    'Russian': 'Полная страховка без франшизы',
    'Polish': 'Pełne ubezpieczenie bez udziału własnego',
}


def add_badges(apps, schema_editor):
    Supplier = apps.get_model('suppliers', 'Supplier')
    for supplier in Supplier.objects.using(schema_editor.connection.alias).filter(
        supplier_name__in=['MM Cars', 'Kaizen Rent', 'One Rent', 'Car Free']
    ):
        badges = dict(supplier.offer_badges or {})
        for language, text in BADGES.items():
            values = list(badges.get(language, []))
            # Existing insurance wording remains editable and is never duplicated.
            keywords = {'Hebrew': 'ביטוח', 'English': 'insurance',
                        'Russian': 'страхов', 'Polish': 'ubezpieczen'}
            if not any(keywords[language] in value.lower() for value in values):
                values.append(text)
            badges[language] = values
        supplier.offer_badges = badges
        supplier.save(update_fields=['offer_badges'])


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0066_kaizen_vehicle_age_badge')]
    operations = [migrations.RunPython(add_badges, migrations.RunPython.noop)]

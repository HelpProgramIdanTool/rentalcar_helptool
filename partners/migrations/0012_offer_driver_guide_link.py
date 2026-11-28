from django.db import migrations


def seed(apps, schema_editor):
    Configuration = apps.get_model('partners', 'PortalConfiguration')
    labels = {
        'Hebrew': 'נהג צעיר או חדש? תנאים ותוספות לפי חברת ההשכרה',
        'English': 'Young or new driver? Conditions and fees (guide in Hebrew)',
        'Polish': 'Młody lub nowy kierowca? Warunki i opłaty (poradnik po hebrajsku)',
        'Russian': 'Молодой или новый водитель: условия и доплаты (статья на иврите)',
    }
    for config in Configuration.objects.all():
        content = dict(config.content or {})
        comparison = dict(content.get('offer_comparison', {}))
        for language, label in labels.items():
            if language not in comparison:
                continue
            values = dict(comparison[language])
            values.setdefault('driver_guide_url', 'https://poland-rent-car.com/young-new-drivers/')
            values.setdefault('driver_guide_label', label)
            comparison[language] = values
        config.content = {**content, 'offer_comparison': comparison}
        config.save(update_fields=['content'])


class Migration(migrations.Migration):
    dependencies = [('partners', '0011_updated_kaizen_child_seat_guide')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]

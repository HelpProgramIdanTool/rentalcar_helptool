from django.db import migrations


def configure(apps, schema_editor):
    Template = apps.get_model('quotes', 'QuoteTemplate')
    for template in Template.objects.filter(language='English'):
        presentation = dict(template.presentation or {})
        translations = dict(presentation.get('translations', {}))
        translations.setdefault('כיסא תינוק / בוסטר', 'Child seat / booster')
        translations.setdefault('כיסא תינוק/בוסטר', 'Child seat / booster')
        presentation['translations'] = translations
        names = dict(presentation.get('supplier_service_names', {}))
        for code in ('CHILD_SEAT', 'BABY_SEAT_BOOSTER'):
            names.setdefault(code, 'Child seat / booster')
        presentation['supplier_service_names'] = names
        template.presentation = presentation
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0032_driver_fee_translations')]
    operations = [migrations.RunPython(configure, migrations.RunPython.noop)]

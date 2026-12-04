from django.db import migrations


def update_age(apps, schema_editor):
    Summary = apps.get_model('partners', 'SupplierSummary')
    for summary in Summary.objects.filter(name__iexact='Kaizen Rent'):
        facts = dict(summary.facts or {})
        facts['age'] = 'עד שנתיים ✓'
        translations = dict(facts.get('translations', {}))
        for language, value in [('English', 'Up to 2 years'), ('Russian', 'До 2 лет'), ('Polish', 'Do 2 lat')]:
            translations[language] = {**translations.get(language, {}), 'age': value}
        facts['translations'] = translations
        summary.facts = facts
        summary.save(update_fields=['facts'])


class Migration(migrations.Migration):
    dependencies = [('partners', '0012_offer_driver_guide_link')]
    operations = [migrations.RunPython(update_age, migrations.RunPython.noop)]

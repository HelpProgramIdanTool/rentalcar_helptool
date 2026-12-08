"""Owner-confirmed nine-seat Kaizen minibuses, including the driver's seat."""
from django.db import migrations


NAMES = {
    'FVMR': ('R — 9 seats', 'מיניבוס 9 מקומות כולל נהג — ידני', '9-seat minibus including driver — manual'),
    'FVAR': ('R aut — 9 seats', 'מיניבוס 9 מקומות כולל נהג — אוטומטי', '9-seat minibus including driver — automatic'),
}


def correct_names(apps, schema_editor):
    Group = apps.get_model('suppliers', 'VehicleGroup')
    for code, (name, hebrew, english) in NAMES.items():
        Group.objects.using(schema_editor.connection.alias).filter(
            supplier__supplier_name__iexact='Kaizen Rent', group_code=code
        ).update(seats=9, group_name=name, customer_name_he=hebrew, customer_name_en=english)
    Template = apps.get_model('quotes', 'QuoteTemplate')
    for template in Template.objects.using(schema_editor.connection.alias).filter(language__in=['Russian', 'Polish']):
        presentation = dict(template.presentation or {})
        translations = dict(presentation.get('translations', {}))
        for code, (name, hebrew, english) in NAMES.items():
            if template.language == 'Russian':
                title = 'Микроавтобус на 9 мест, включая водителя — ' + ('механика' if code == 'FVMR' else 'автомат')
            else:
                title = 'Minibus 9-osobowy łącznie z kierowcą — ' + ('manualny' if code == 'FVMR' else 'automatyczny')
            for source in (name, hebrew, english):
                translations.setdefault(source, title)
        presentation['translations'] = translations
        template.presentation = presentation
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('suppliers', '0067_offer_insurance_badges'), ('quotes', '0045_offer_booking_guidance')]
    operations = [migrations.RunPython(correct_names, migrations.RunPython.noop)]

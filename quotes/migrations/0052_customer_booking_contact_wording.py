from django.db import migrations


CONTACT_WORDING = {
    'English': {
        'home_address_hint': 'You can provide your home address when you collect the car.',
        'phone_error': 'Enter a telephone number with at least seven digits.',
    },
    'Hebrew': {
        'home_address_hint': 'אפשר למסור את כתובת המגורים בעת קבלת הרכב.',
        'phone_error': 'יש למלא מספר טלפון ובו לפחות שבע ספרות.',
    },
}
PREVIOUS_PHONE_ERRORS = {
    'English': 'Enter a complete telephone number including country code.',
    'Hebrew': 'יש למלא מספר טלפון מלא כולל קידומת מדינה.',
}


def update_contact_wording(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for settings in Settings.objects.all():
        wording = dict(settings.wording)
        for language, additions in CONTACT_WORDING.items():
            if language not in wording:
                continue
            labels = dict(wording[language])
            labels.setdefault('home_address_hint', additions['home_address_hint'])
            if labels.get('phone_error') in (None, '', PREVIOUS_PHONE_ERRORS[language]):
                labels['phone_error'] = additions['phone_error']
            wording[language] = labels
        if wording != settings.wording:
            settings.wording = wording
            settings.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0051_dismissed_customer_review_copy')]
    operations = [migrations.RunPython(update_contact_wording, migrations.RunPython.noop)]

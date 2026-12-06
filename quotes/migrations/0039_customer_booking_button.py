from django.db import migrations


BUTTONS = {
    'Hebrew': {
        'old': ('להזמנת אפשרות זו', 'לבחירת ההצעה ומילוי הפרטים'),
        'button': 'אני בוחר בהצעה הזו ורוצה להזמין',
        'button_hint': 'בשלב הבא תמלאו את הפרטים ותאשרו את שליחת בקשת ההזמנה לחברת ההשכרה.',
    },
    'English': {
        'old': ('Book this option', 'Choose this option and fill in booking details'),
        'button': 'I choose this offer and want to book',
        'button_hint': 'Next: complete your details and confirm sending the booking request.',
    },
}


def update_button(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for config in Settings.objects.all():
        wording = dict(config.wording)
        for language, data in BUTTONS.items():
            if language not in wording:
                continue
            values = dict(wording[language])
            if 'button' not in values or values['button'] in data['old']:
                values['button'] = data['button']
            values.setdefault('button_hint', data['button_hint'])
            wording[language] = values
        config.wording = wording
        config.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0038_customer_booking_wording')]
    operations = [migrations.RunPython(update_button, migrations.RunPython.noop)]

from django.db import migrations, models


REVIEW_RECEIVED = {
    'English': 'Idan received your request for review. He will check the details before sending it to the rental company.',
    'Hebrew': 'הבקשה התקבלה אצל עידן לבדיקה. עידן יבדוק את הפרטים לפני העברת הבקשה לחברת ההשכרה.',
}


def add_receipt(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for settings in Settings.objects.all():
        for language, text in REVIEW_RECEIVED.items():
            if language in settings.wording:
                settings.wording[language].setdefault('owner_review_received', text)
        settings.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0049_offer_reading_guidance')]
    operations = [
        migrations.AddField(
            model_name='customerbookingsettings', name='email_owner_on_review',
            field=models.BooleanField(default=False, verbose_name='Уведомлять Идана о новых заявках по email'),
        ),
        migrations.RunPython(add_receipt, migrations.RunPython.noop),
    ]

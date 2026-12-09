from django.db import migrations


DISMISSED_COPY = {
    'English': 'This request was closed. To continue, reply to your offer email.',
    'Hebrew': 'הבקשה נסגרה. אם תרצו להמשיך, השיבו למייל עם ההצעה.',
}


def add_dismissed_copy(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for settings in Settings.objects.all():
        for language, text in DISMISSED_COPY.items():
            if language in settings.wording:
                settings.wording[language].setdefault('owner_review_dismissed', text)
        settings.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0050_customer_review_queue')]
    operations = [migrations.RunPython(add_dismissed_copy, migrations.RunPython.noop)]

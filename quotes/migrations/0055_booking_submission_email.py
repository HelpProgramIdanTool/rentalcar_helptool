import json
from pathlib import Path

from django.db import migrations, models


def seed_submission_copy(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    path = Path(__file__).resolve().parents[1] / 'booking_submission_copy_he.json'
    copy = json.loads(path.read_text(encoding='utf-8'))
    Settings.objects.using(schema_editor.connection.alias).filter(submission_email_copy={}).update(
        submission_email_copy=copy,
    )


class Migration(migrations.Migration):
    dependencies = [('quotes', '0054_offer_order_details')]
    operations = [
        migrations.AddField(
            model_name='customerbookingsettings', name='submission_email_copy',
            field=models.JSONField(default=dict, blank=True),
        ),
        migrations.AddField(
            model_name='customerbookinglink', name='submission_email_status',
            field=models.CharField(max_length=10, blank=True, default='', choices=[
                ('SENDING', 'Sending'), ('SENT', 'Sent'), ('FAILED', 'Delivery not confirmed'),
            ]),
        ),
        migrations.RunPython(seed_submission_copy, migrations.RunPython.noop),
    ]

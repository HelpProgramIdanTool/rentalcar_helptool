from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('bookings', '0026_driver_age_and_experience')]
    operations = [
        migrations.AddField(
            model_name='booking', name='submission_email_status',
            field=models.CharField(max_length=10, blank=True, default='', editable=False, choices=[
                ('SENDING', 'Sending'), ('SENT', 'Sent'), ('FAILED', 'Delivery not confirmed'),
            ]),
        ),
    ]

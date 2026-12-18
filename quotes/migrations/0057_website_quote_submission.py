import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('quotes', '0056_store_booking_email_status_on_order')]

    operations = [
        migrations.CreateModel(
            name='WebsiteQuoteSubmission',
            fields=[
                ('id', models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ('quote', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                                              to='quotes.quote')),
            ],
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('quotes', '0057_website_quote_submission')]
    operations = [
        migrations.AddField('websitequotesubmission', 'email_state', models.CharField(blank=True, max_length=10)),
    ]

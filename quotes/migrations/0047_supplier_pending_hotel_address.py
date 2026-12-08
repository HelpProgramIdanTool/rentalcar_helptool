"""Editable English supplier wording for a hotel address not yet provided."""
from django.db import migrations


PENDING = 'Hotel address will be provided by the client later'
PLACEHOLDERS = [
    'כתובת של המלון שלך', 'כתובת המלון שלכם', 'כתובת המלון שלך',
    'כתובת המלון', 'כתובת בית המלון שלכם', 'כתובת בית המלון',
    'Your hotel address', 'Hotel address', '[street address]',
]


def configure_address_wording(apps, schema_editor):
    Template = apps.get_model('quotes', 'QuoteTemplate')
    for template in Template.objects.filter(language='English', is_active=True):
        presentation = dict(template.presentation or {})
        presentation.setdefault('supplier_pending_hotel_address', PENDING)
        existing = presentation.get('supplier_address_placeholders', [])
        values = [existing] if isinstance(existing, str) else list(existing or [])
        presentation['supplier_address_placeholders'] = list(dict.fromkeys([*values, *PLACEHOLDERS]))
        template.presentation = presentation
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0046_hebrew_value_first_offer')]
    operations = [migrations.RunPython(configure_address_wording, migrations.RunPython.noop)]

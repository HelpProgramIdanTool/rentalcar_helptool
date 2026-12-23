from django.db import migrations


CHANGES = (
    ("English", "required_fields_hint",
     "Fields marked required must be completed to send directly to the rental company. You can send incomplete details to Idan for review.",
     "Complete all required fields before sending your request to Idan or the rental company. Enter each driver’s first and last name in English as shown on their licence."),
    ("English", "latin_error",
     "Enter the full name or address in Latin characters.",
     "Enter the driver’s first and last name in English, exactly as shown on the driving licence."),
    ("Hebrew", "required_fields_hint",
     "כדי לשלוח ישירות לחברת ההשכרה, יש למלא את השדות המסומנים כחובה. אפשר לשלוח לעידן לבדיקה גם עם פרטים חסרים.",
     "לפני ששולחים את הבקשה לעידן לבדיקה או ישירות לחברת ההשכרה, יש למלא את כל שדות החובה. כתבו את השם הפרטי ואת שם המשפחה של כל נהג באנגלית, בדיוק כפי שהם מופיעים ברישיון הנהיגה."),
    ("Hebrew", "latin_error",
     "יש למלא שם מלא או כתובת באותיות לטיניות.",
     "כתבו שם פרטי ושם משפחה באנגלית, בדיוק כפי שהם מופיעים ברישיון הנהיגה."),
)


def update(apps, schema_editor, reverse=False):
    settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for row in settings.objects.using(schema_editor.connection.alias).all():
        changed = False
        for language, key, old, new in CHANGES:
            wording = row.wording.get(language, {})
            if wording.get(key) == (new if reverse else old):
                wording[key] = old if reverse else new
                changed = True
        if changed:
            row.save(update_fields=['wording'])


def revert(apps, schema_editor):
    update(apps, schema_editor, reverse=True)


class Migration(migrations.Migration):
    dependencies = [('quotes', '0060_websiteinquirylink')]
    operations = [migrations.RunPython(update, revert)]

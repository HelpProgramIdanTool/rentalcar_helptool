"""Clarify the one-of-four seat requirement without replacing custom customer copy."""
from django.db import migrations


ADDITIONS = {
    'English': {
        'seat_age_years': "Child's age (in years; for example, 0.5 for six months)",
        'seat_required': 'Fill in at least one field for this seat: age in years, weight, height or seat number.',
        'seats_hint': "For each seat, fill in at least one detail: the child's age in years, weight in kg, height in cm or the seat number from the rental company's guide. You may fill in more than one.",
    },
    'Hebrew': {
        'seat_age_years': 'גיל הילד בשנים — למשל 0.5 לחצי שנה',
        'seat_required': 'יש למלא לפחות שדה אחד לכיסא זה: גיל בשנים, משקל, גובה או מספר כיסא.',
        'seats_hint': 'לכל כיסא יש למלא לפחות פרט אחד: גיל הילד בשנים, משקל בק״ג, גובה בס״מ או מספר הכיסא מהטבלה של חברת ההשכרה. אפשר למלא יותר מפרט אחד.',
    },
}
OLD_HINTS = {
    'English': "For each seat, enter the child's age, height, weight and the type/number chosen from the attached guide. Unsure which to choose? Send to Idan for review.",
    'Hebrew': 'לכל כיסא: מלאו גיל, גובה, משקל וסוג או מספר לפי המדריך המצורף. לא בטוחים איזה כיסא לבחור? שלחו לעידן לבדיקה.',
}


def update_wording(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for config in Settings.objects.all():
        wording = dict(config.wording)
        for language, additions in ADDITIONS.items():
            if language not in wording:
                continue
            words = dict(wording[language])
            for key, value in additions.items():
                if key not in words or (key == 'seats_hint' and words[key] == OLD_HINTS[language]):
                    words[key] = value
            wording[language] = words
        config.wording = wording
        config.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0047_supplier_pending_hotel_address')]
    operations = [migrations.RunPython(update_wording, migrations.RunPython.noop)]

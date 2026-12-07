from django.db import migrations


ADDITIONS = {'English': {'field_required': 'required',
             'field_optional': 'optional',
             'field_conditional': 'required when this driver condition is selected',
             'required_fields_hint': 'Fields marked required must be completed to send directly to the '
                                     'rental company. You can send incomplete details to Idan for review.',
             'handover_address_hint': 'Exact address not known yet? Enter, for example, hotel in Krakow. '
                                      'Please provide the full hotel name and address before collection or '
                                      'return.',
             'price_breakdown': 'Price breakdown from your offer',
             'rental_price': 'Car rental',
             'price_adjustment': 'Price adjustment',
             'price_breakdown_unavailable': 'This saved offer has no complete price breakdown. The agreed '
                                            'total is shown below; Idan can clarify the details.',
             'cross_border_not_requested': 'Travel abroad: not requested in this offer.'},
 'Hebrew': {'field_required': 'חובה',
            'field_optional': 'לא חובה',
            'field_conditional': 'חובה אם סומן תנאי זה עבור הנהג',
            'required_fields_hint': 'כדי לשלוח ישירות לחברת ההשכרה, יש למלא את השדות המסומנים כחובה. אפשר '
                                    'לשלוח לעידן לבדיקה גם עם פרטים חסרים.',
            'handover_address_hint': 'הכתובת המדויקת עדיין לא ידועה? אפשר לכתוב למשל hotel in Krakow. יש '
                                     'להעביר את שם המלון והכתובת המלאה לפני קבלת הרכב או החזרתו.',
            'price_breakdown': 'פירוט המחיר מההצעה שלכם',
            'rental_price': 'השכרת הרכב',
            'price_adjustment': 'התאמת מחיר',
            'price_breakdown_unavailable': 'בהצעה השמורה אין פירוט מחיר מלא. המחיר הכולל שסוכם מופיע למטה; '
                                           'אפשר לבקש מעידן הבהרה.',
            'cross_border_not_requested': 'יציאה לחו״ל: לא התבקשה בהצעה הזו.'}}


def add_wording(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for config in Settings.objects.all():
        wording = dict(config.wording)
        for language, additions in ADDITIONS.items():
            if language not in wording:
                continue
            words = dict(wording[language])
            for key, value in additions.items():
                words.setdefault(key, value)
            wording[language] = words
        config.wording = wording
        config.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0043_customer_booking_eligibility_reasons')]
    operations = [migrations.RunPython(add_wording, migrations.RunPython.noop)]

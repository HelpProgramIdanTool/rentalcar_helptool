from django.db import migrations


PATCHES = {'English': {'button': {'before': 'I choose this offer and want to book', 'after': 'Choose this car and book'}, 'address': {'before': 'Home address in English (one line)', 'after': 'Permanent home address in Israel or another country (in English)'}, 'pickup_address': {'before': 'Collection address / hotel', 'after': 'Collection address / hotel (in English)'}, 'return_address': {'before': 'Return address / hotel', 'after': 'Return address / hotel (in English)'}, 'driver_exception': {'before': 'This driver is under 24 or has held a driving licence for less than 12 months.', 'after': 'This driver is under 24 or has held a driving licence for less than a year.'}}, 'Hebrew': {'button': {'before': 'אני בוחר בהצעה הזו ורוצה להזמין', 'after': 'בחירת הרכב והמשך להזמנה'}, 'address': {'before': 'כתובת מגורים באנגלית — בשורה אחת', 'after': 'כתובת מגורי קבע (בישראל או במדינה אחרת), באנגלית'}, 'pickup_address': {'before': 'כתובת קבלת הרכב / מלון', 'after': 'כתובת קבלת הרכב / מלון (באנגלית)'}, 'return_address': {'before': 'כתובת החזרת הרכב / מלון', 'after': 'כתובת החזרת הרכב / מלון (באנגלית)'}, 'driver_exception': {'before': 'הנהג צעיר מגיל 24 או בעל רישיון פחות מ־12 חודשים.', 'after': 'הנהג מתחת לגיל 24 או עם רישיון פחות משנה.'}}}
ADDITIONS = {'English': {'seats_title': 'Child seats requested in this offer', 'seat': 'Seat', 'seats_hint': "For each seat, enter the child's age, height, weight and the type/number chosen from the attached guide. Unsure which to choose? Send to Idan for review.", 'seat_age_months': "Child's age (in months)", 'seat_height': "Child's height (cm)", 'seat_weight': "Child's weight (kg)", 'seat_type': 'Chosen seat type / number from the guide (in English)', 'seat_type_error': 'Enter the chosen seat number or its description in English.', 'blocked_seat_review': "The child-seat details need Idan's review. Your entered details are saved; use Send to Idan for review below. Nothing was sent to the rental company.", 'blocked_price_review': 'The calculated price or deposit no longer matches this offer. Your entered details are saved; send them to Idan for review. Nothing was sent to the rental company.'}, 'Hebrew': {'seats_title': 'כיסאות הבטיחות שבהצעה', 'seat': 'כיסא', 'seats_hint': 'לכל כיסא: מלאו גיל, גובה, משקל וסוג או מספר לפי המדריך המצורף. לא בטוחים איזה כיסא לבחור? שלחו לעידן לבדיקה.', 'seat_age_months': 'גיל הילד בחודשים', 'seat_height': 'גובה הילד בס״מ', 'seat_weight': 'משקל הילד בק״ג', 'seat_type': 'סוג הכיסא / מספרו במדריך (באנגלית)', 'seat_type_error': 'יש למלא את מספר הכיסא או את תיאורו באנגלית.', 'blocked_seat_review': 'פרטי כיסא הבטיחות דורשים בדיקה של עידן. הפרטים שמילאתם נשמרו; בחרו למטה בשליחה לעידן לבדיקה. דבר לא נשלח לחברת ההשכרה.', 'blocked_price_review': 'המחיר או הפיקדון שחושבו אינם תואמים להצעה. הפרטים שמילאתם נשמרו; שלחו אותם לעידן לבדיקה. דבר לא נשלח לחברת ההשכרה.'}}


def update_wording(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for config in Settings.objects.all():
        wording = dict(config.wording)
        for language, additions in ADDITIONS.items():
            if language not in wording:
                continue
            words = dict(wording[language])
            for key, value in additions.items():
                words.setdefault(key, value)
            for key, patch in PATCHES[language].items():
                if words.get(key) == patch['before']:
                    words[key] = patch['after']
            wording[language] = words
        config.wording = wording
        config.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0041_customer_booking_review_choices')]
    operations = [migrations.RunPython(update_wording, migrations.RunPython.noop)]

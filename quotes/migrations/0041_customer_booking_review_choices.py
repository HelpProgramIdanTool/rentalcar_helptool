from django.db import migrations


PATCHES = {'English': {'intro': {'before': 'Choose an option and complete your request online. Prefer me to handle it? Reply to this email with the chosen option number. You only need to use one method. Your booking is confirmed only after the rental company approves it and issues a voucher.', 'after': 'Choose your car below and click its booking button.'}, 'consent': {'before': 'I have checked the offer and the details. Send my request to the rental company with a copy to Idan.', 'after': 'I have checked the selected offer and the details I entered.'}, 'send': {'before': 'Send booking request', 'after': 'Send booking to the rental company'}, 'address': {'before': 'Full home address in English', 'after': 'Home address in English (one line)'}}, 'Hebrew': {'intro': {'before': 'בחרו אפשרות ולחצו על כפתור ההזמנה כדי לבדוק את הפרטים ולהשלים את הבקשה אונליין. מעדיפים שאטפל בהזמנה עבורכם? השיבו למייל וציינו את מספר האפשרות שבחרתם. מספיק להשתמש בדרך אחת. ההזמנה סופית רק לאחר אישור חברת ההשכרה וקבלת ואוצ׳ר.', 'after': 'בוחרים רכב בהצעה ולוחצים על כפתור ההזמנה שמתחתיו.'}, 'consent': {'before': 'בדקתי את ההצעה ואת הפרטים. אני מאשר/ת לשלוח את הבקשה לחברת ההשכרה עם העתק לעידן.', 'after': 'בדקתי את ההצעה שבחרתי ואת הפרטים שמילאתי.'}, 'send': {'before': 'שליחת בקשת ההזמנה', 'after': 'שליחת ההזמנה לחברת ההשכרה'}, 'address': {'before': 'כתובת מגורים מלאה באנגלית', 'after': 'כתובת מגורים באנגלית — בשורה אחת'}}}
ADDITIONS = {'English': {'intro_title': 'Ready to book?', 'intro_online_title': 'Book online', 'intro_online_text': 'Fill in the driver details and send the request straight to the rental company. Idan receives a copy.', 'intro_review_title': 'Want Idan to check first?', 'intro_review_text': 'In the same form, choose Send to Idan for review and add your message. You can also simply reply to this email.', 'intro_confirmation': 'Your booking is confirmed after the rental company approves it and issues your voucher.', 'driver_count': 'Number of drivers', 'driver_count_hint': 'You can enter a second or third driver. If this changes the quoted price, Idan must review the request before it can be sent to the rental company.', 'review_message': 'Message for Idan (when sending for review)', 'owner_review_button': 'Send to Idan for review', 'owner_review_sent': 'Your details and message have been sent to Idan for review. Nothing was sent to the rental company. Please wait for Idan to continue; do not send a second booking request.', 'owner_review_pending': 'Your request is saved for Idan to review, but email delivery could not be confirmed. Please reply to your offer email to contact Idan. Nothing was sent to the rental company.', 'use_review': 'To send this message to Idan, choose Send to Idan for review.'}, 'Hebrew': {'intro_title': 'איך מזמינים?', 'intro_online_title': 'מזמינים אונליין', 'intro_online_text': 'ממלאים את פרטי הנהגים ושולחים את הבקשה ישירות לחברת ההשכרה. עידן מקבל העתק.', 'intro_review_title': 'רוצים שעידן יבדוק קודם?', 'intro_review_text': 'באותו טופס בוחרים ״שליחה לעידן לבדיקה״ ומוסיפים הודעה. אפשר גם פשוט להשיב למייל הזה.', 'intro_confirmation': 'ההזמנה מאושרת לאחר אישור חברת ההשכרה וקבלת ואוצ׳ר.', 'driver_count': 'מספר הנהגים', 'driver_count_hint': 'אפשר להזין נהג שני ושלישי. אם הדבר משנה את המחיר שבהצעה, עידן יבדוק את הבקשה לפני שליחתה לחברת ההשכרה.', 'review_message': 'הודעה לעידן — בשליחה לבדיקה', 'owner_review_button': 'שליחה לעידן לבדיקה', 'owner_review_sent': 'הפרטים וההודעה נשלחו לעידן לבדיקה. דבר לא נשלח לחברת ההשכרה. המתינו להמשך הטיפול של עידן ואל תשלחו בקשת הזמנה נוספת.', 'owner_review_pending': 'הבקשה נשמרה לבדיקה של עידן, אך לא ניתן לאשר שהמייל נמסר. השיבו למייל עם ההצעה כדי ליצור קשר עם עידן. דבר לא נשלח לחברת ההשכרה.', 'use_review': 'כדי לשלוח הודעה זו לעידן, בחרו בשליחה לעידן לבדיקה.'}}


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
    dependencies = [('quotes', '0040_customer_booking_form_help')]
    operations = [migrations.RunPython(update_wording, migrations.RunPython.noop)]

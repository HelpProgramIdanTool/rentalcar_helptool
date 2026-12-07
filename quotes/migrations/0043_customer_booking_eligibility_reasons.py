from django.db import migrations


ADDITIONS = {'English': {'blocked_calculation_review': 'The calculation could not confirm the tariff or required services for this offer. Send the request to Idan for review. Your entered details are saved; nothing was sent to the rental company.', 'cross_border_as_quoted': 'Travel abroad: under the conditions of this offer.', 'blocked_expired': 'This offer or booking link has expired, or its collection time has passed. Ask Idan for an updated offer. Nothing was sent to the rental company.', 'blocked_changed': 'The offer was changed after this link was issued. Use the link in the latest offer or send the request to Idan for review. Nothing was sent to the rental company.', 'blocked_local_review': "This local-branch rental needs Idan's review before booking. Use Send to Idan for review below. Nothing was sent to the rental company.", 'blocked_unavailable': 'This offer, rental company or vehicle group is no longer available for online booking. Send the request to Idan for review. Nothing was sent to the rental company.', 'blocked_driver_review': "The driver details need Idan's review under the rental company's conditions. Send the request to Idan for review. Nothing was sent to the rental company.", 'blocked_manual_review': "This offer needs Idan's review before booking. Use Send to Idan for review below and add a message if needed. Nothing was sent to the rental company."}, 'Hebrew': {'blocked_calculation_review': 'החישוב לא אישר את התעריף או השירותים הנדרשים להצעה הזו. שלחו לעידן לבדיקה. הפרטים שמילאתם נשמרו; דבר לא נשלח לחברת ההשכרה.', 'cross_border_as_quoted': 'יציאה לחו״ל: בהתאם לתנאי ההצעה.', 'blocked_expired': 'תוקף ההצעה או הקישור הסתיים, או שמועד קבלת הרכב כבר עבר. בקשו מעידן הצעה מעודכנת. דבר לא נשלח לחברת ההשכרה.', 'blocked_changed': 'ההצעה שונתה לאחר יצירת הקישור הזה. פתחו את הקישור בהצעה האחרונה או שלחו לעידן לבדיקה. דבר לא נשלח לחברת ההשכרה.', 'blocked_local_review': 'השכרה זו מסניף מקומי דורשת בדיקה של עידן לפני ההזמנה. בחרו למטה בשליחה לעידן לבדיקה. דבר לא נשלח לחברת ההשכרה.', 'blocked_unavailable': 'ההצעה, חברת ההשכרה או קבוצת הרכב אינן זמינות כעת להזמנה מקוונת. שלחו לעידן לבדיקה. דבר לא נשלח לחברת ההשכרה.', 'blocked_driver_review': 'פרטי הנהגים דורשים בדיקה של עידן לפי תנאי חברת ההשכרה. שלחו לעידן לבדיקה. דבר לא נשלח לחברת ההשכרה.', 'blocked_manual_review': 'ההצעה דורשת בדיקה של עידן לפני ההזמנה. בחרו למטה בשליחה לעידן לבדיקה והוסיפו הודעה אם צריך. דבר לא נשלח לחברת ההשכרה.'}}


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
    dependencies = [('quotes', '0042_customer_booking_child_seats')]
    operations = [migrations.RunPython(add_wording, migrations.RunPython.noop)]

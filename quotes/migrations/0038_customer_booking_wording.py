from django.db import migrations


PATCHES = {'English': {'button': {'before': 'Book this option', 'after': 'Choose this option and fill in booking details'}, 'manual_instructions': {'before': None, 'after': 'Reply to the email containing your offer and state your chosen option. You can also write to the address below and include the offer number. These details can be copied into Gmail or any email service; no installed email app is required. This page does not send an email for you.'}, 'email_address': {'before': None, 'after': 'Email address'}, 'offer_reference': {'before': None, 'after': 'Offer number'}, 'open_mail_app': {'before': None, 'after': 'Open an email app (optional)'}, 'back': {'before': None, 'after': 'Back to the selected option'}, 'blocked': {'before': 'This request needs help from Idan. Please reply to your offer email; no new request has been sent to the rental company.', 'after': 'This booking cannot be completed automatically. To continue, reply to your offer email and state the option you chose. I will handle the booking for you. The request has not yet been sent to the rental company.'}, 'address_placeholders': {'before': None, 'after': ['Your hotel address', 'Hotel address', 'כתובת המלון שלכם', 'כתובת המלון']}, 'address_error': {'before': None, 'after': 'Enter the actual hotel name and address instead of the example text.'}}, 'Hebrew': {'button': {'before': 'להזמנת אפשרות זו', 'after': 'לבחירת ההצעה ומילוי הפרטים'}, 'manual_instructions': {'before': None, 'after': 'השיבו למייל שקיבלתם עם ההצעה וציינו את האפשרות שבחרתם. אפשר גם לכתוב לכתובת שלמטה ולציין את מספר ההצעה. ניתן להעתיק את הפרטים ל־Gmail או לכל שירות דואר אחר, ללא צורך בתוכנת דואר מותקנת. עמוד זה אינו שולח מייל בשמכם.'}, 'email_address': {'before': None, 'after': 'כתובת המייל'}, 'offer_reference': {'before': None, 'after': 'מספר ההצעה'}, 'open_mail_app': {'before': None, 'after': 'פתיחת תוכנת דואר — לבחירתכם'}, 'back': {'before': None, 'after': 'חזרה לאפשרות שבחרתם'}, 'blocked': {'before': 'הבקשה הזו דורשת עזרה מעידן. השיבו למייל עם ההצעה להמשך טיפול. לא נשלחה בקשה חדשה לחברת ההשכרה.', 'after': 'לא ניתן להשלים את ההזמנה הזו באופן אוטומטי. כדי להמשיך, השיבו למייל עם ההצעה וציינו את האפשרות שבחרתם. אטפל בהמשך ההזמנה עבורכם. הבקשה טרם נשלחה לחברת ההשכרה.'}, 'address_placeholders': {'before': None, 'after': ['Your hotel address', 'Hotel address', 'כתובת המלון שלכם', 'כתובת המלון']}, 'address_error': {'before': None, 'after': 'יש למלא את שם המלון וכתובתו בפועל, במקום טקסט הדוגמה.'}}}


def update_wording(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for config in Settings.objects.all():
        wording = dict(config.wording)
        changed = False
        for language, changes in PATCHES.items():
            if language not in wording:
                continue
            values = dict(wording[language])
            for key, change in changes.items():
                if key not in values or values[key] == change['before']:
                    values[key] = change['after']
                    changed = True
            wording[language] = values
        if changed:
            config.wording = wording
            config.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0037_customer_booking')]
    operations = [migrations.RunPython(update_wording, migrations.RunPython.noop)]

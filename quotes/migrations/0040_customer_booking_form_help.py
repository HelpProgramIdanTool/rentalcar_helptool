from django.db import migrations


WORDING = {'English': {'driver_exception': 'This driver is under 24 or has held a driving licence for less than 12 months.', 'csrf_error': 'The form submission could not be verified. No request was sent to the rental company. Your entered details are shown below; check them and submit again.', 'locations': {'choose': 'Choose a city', 'other': 'Other location / country', 'details': 'City, country and location details', 'unavailable': 'Location choices are temporarily unavailable. Please reload this page.', 'invalid': 'Please go back, reload the form and choose the collection and return locations from the lists. For another location choose Other location and enter the details.', 'AIRPORT': 'Airport', 'ADDRESS': 'Delivery to your hotel / address', 'CITY_BRANCH': 'City branch'}}, 'Hebrew': {'driver_exception': 'הנהג צעיר מגיל 24 או בעל רישיון פחות מ־12 חודשים.', 'csrf_error': 'לא ניתן היה לאמת את שליחת הטופס. הבקשה לא נשלחה לחברת ההשכרה. הפרטים שהקלדתם מופיעים למטה; בדקו אותם ושלחו שוב.', 'locations': {'choose': 'בחרו עיר', 'other': 'מקום אחר / מדינה אחרת', 'details': 'עיר, מדינה ופרטי המקום', 'unavailable': 'רשימת המקומות אינה זמינה כרגע. יש לטעון מחדש את הדף.', 'invalid': 'חזרו לטופס, טענו אותו מחדש ובחרו מקום קבלה והחזרה מהרשימות. למקום אחר בחרו באפשרות מקום אחר ומלאו את הפרטים.', 'AIRPORT': 'שדה תעופה', 'ADDRESS': 'מסירה במלון / בכתובת שלכם', 'CITY_BRANCH': 'סניף בעיר'}}}


def add_wording(apps, schema_editor):
    Settings = apps.get_model("quotes", "CustomerBookingSettings")
    for config in Settings.objects.all():
        wording = dict(config.wording)
        for language, additions in WORDING.items():
            if language in wording:
                words = dict(wording[language])
                for key, value in additions.items():
                    if isinstance(value, dict):
                        current = dict(words.get(key, {}))
                        for item, text in value.items():
                            current.setdefault(item, text)
                        words[key] = current
                    else:
                        words.setdefault(key, value)
                wording[language] = words
        config.wording = wording
        config.save(update_fields=["wording"])


class Migration(migrations.Migration):
    dependencies = [("quotes", "0039_customer_booking_button")]
    operations = [migrations.RunPython(add_wording, migrations.RunPython.noop)]

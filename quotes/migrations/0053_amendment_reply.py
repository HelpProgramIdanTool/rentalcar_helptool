from django.db import migrations


AMENDMENT_REPLY = {
    'Hebrew': {
        'body': (
            'שלום,\n\n'
            'הנה הצעת המחיר לשינוי הזמנה $reference.\n'
            'קטגוריית רכב — $vehicle\n'
            'קבלת הרכב — $pickup\n'
            'החזרת הרכב — $return\n'
            'המחיר בהזמנה הקיימת — $original\n'
            'המחיר הכולל לאחר השינוי — $total\n'
            '$comparison\n'
            'פיקדון — $deposit\n\n'
            'אפשר לבצע את השינוי בכפוף לאישור הזמינות של חברת ההשכרה. '
            'אם המחיר והתאריכים מתאימים לכם, השיבו להודעה ואוכל לבקש את השינוי.'
        ),
        'increase': 'תוספת למחיר ההזמנה — $difference',
        'saving': 'הפחתה במחיר ההזמנה — $difference',
        'unchanged': 'המחיר נשאר זהה.',
        'unavailable': 'אפשר להשוות לפי שני הסכומים המוצגים.',
        'unknown': 'בבדיקה',
    },
    'English': {
        'body': (
            'Hello,\n\n'
            'Here is the estimate for changing reservation $reference.\n'
            'Vehicle class — $vehicle\n'
            'Pick-up — $pickup\n'
            'Return — $return\n'
            'Current rental price — $original\n'
            'New total rental price — $total\n'
            '$comparison\n'
            'Deposit — $deposit\n\n'
            'The change is subject to the rental company confirming availability. '
            'If the price and dates work for you, reply and I can request the change.'
        ),
        'increase': 'Additional cost — $difference',
        'saving': 'Price reduction — $difference',
        'unchanged': 'The rental price stays the same.',
        'unavailable': 'The current and proposed prices are shown above.',
        'unknown': 'to be checked',
    },
    'Russian': {
        'body': (
            'Здравствуйте!\n\n'
            'Подготовил предварительный расчёт изменения заказа $reference.\n'
            'Класс автомобиля — $vehicle\n'
            'Получение — $pickup\n'
            'Возврат — $return\n'
            'Текущая стоимость аренды — $original\n'
            'Новая стоимость аренды — $total\n'
            '$comparison\n'
            'Депозит — $deposit\n\n'
            'Изменение возможно после подтверждения наличия прокатной фирмой. '
            'Если цена и даты вам подходят, ответьте на это сообщение, и я запрошу изменение.'
        ),
        'increase': 'Доплата — $difference',
        'saving': 'Снижение цены — $difference',
        'unchanged': 'Стоимость аренды остаётся прежней.',
        'unavailable': 'Текущая и предложенная суммы указаны выше.',
        'unknown': 'уточняется',
    },
    'Polish': {
        'body': (
            'Dzień dobry,\n\n'
            'Przesyłam wstępną wycenę zmiany rezerwacji $reference.\n'
            'Klasa samochodu — $vehicle\n'
            'Odbiór — $pickup\n'
            'Zwrot — $return\n'
            'Aktualna cena wynajmu — $original\n'
            'Nowa łączna cena wynajmu — $total\n'
            '$comparison\n'
            'Kaucja — $deposit\n\n'
            'Zmiana jest możliwa po potwierdzeniu dostępności przez wypożyczalnię. '
            'Jeśli cena i terminy Państwu odpowiadają, proszę o odpowiedź. Przekażę prośbę o zmianę.'
        ),
        'increase': 'Dopłata — $difference',
        'saving': 'Obniżka ceny — $difference',
        'unchanged': 'Cena wynajmu pozostaje taka sama.',
        'unavailable': 'Aktualną i proponowaną cenę podano powyżej.',
        'unknown': 'do ustalenia',
    },
}


def add_amendment_reply(apps, schema_editor):
    Template = apps.get_model('quotes', 'QuoteTemplate')
    for template in Template.objects.using(schema_editor.connection.alias).filter(language__in=AMENDMENT_REPLY):
        presentation = dict(template.presentation or {})
        presentation['amendment_reply'] = {
            **AMENDMENT_REPLY[template.language], **presentation.get('amendment_reply', {}),
        }
        template.presentation = presentation
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0052_customer_booking_contact_wording')]
    operations = [migrations.RunPython(add_amendment_reply, migrations.RunPython.noop)]

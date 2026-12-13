"""Restore the editable booking checklist with current booking requirements."""
from importlib import import_module

from django.db import migrations


CHECKLISTS = {
    'Hebrew': (
        'מה צריך כדי להזמין',
        'כדי שאוכל להכין עבורכם את ההזמנה, השיבו למייל וציינו את הפרטים הבאים.\n'
        '• מספר האפשרות שבחרתם בהצעה.\n'
        '• שמות כל הנהגים באנגלית, בדיוק כפי שהם מופיעים ברישיון הנהיגה.\n'
        '• מספר טלפון או WhatsApp שבו אפשר להשיג אתכם במהלך ההשכרה.\n'
        '• מספר טיסת ההגעה אם קבלת הרכב בשדה התעופה.\n'
        '• שם המלון או הכתובת באנגלית אם קבלת הרכב או החזרתו בכתובת שלכם.\n'
        '• אם אחד הנהגים מתחת לגיל 24 או מחזיק ברישיון פחות משנה, ציינו גיל בשנים מלאות וותק רישיון בחודשים.\n'
        '• ציינו אם מתוכננת יציאה מגבולות מדינת ההשכרה.\n'
        '• אם ביקשתם כיסא בטיחות או בוסטר, ציינו לכל כיסא לפחות פרט אחד: גיל הילד בשנים, משקל, גובה, או מספר הכיסא במדריך של חברת ההשכרה.\n'
        '• אפשר למסור כתובת מגורי קבע באנגלית בעת קבלת הרכב.',
    ),
    'English': (
        'What you need to book',
        'Reply to this email with the details below so I can prepare your booking.\n'
        '• The number of the option you chose.\n'
        '• Each driver’s full name, exactly as shown in Latin letters on the driving licence.\n'
        '• A phone or WhatsApp number where you can be reached during the rental.\n'
        '• Your arrival flight number if you are collecting the car at an airport.\n'
        '• The hotel name or address in Latin letters if the car is delivered to or returned at your address.\n'
        '• For any driver under 24 or licensed for less than a year, give their age in full years and how many months they have held their licence.\n'
        '• Let me know if you plan to drive outside the country of rental.\n'
        '• For each requested child seat or booster, give at least one of the following: the child’s age in years, weight, height, or the seat number in the rental company’s guide.\n'
        '• You can provide your permanent home address in Latin letters when you collect the car.',
    ),
    'Polish': (
        'Co jest potrzebne do rezerwacji',
        'Aby zamówić samochód, odpowiedz na ten e-mail i podaj poniższe dane.\n'
        '• Numer wybranej opcji z oferty.\n'
        '• Imiona i nazwiska wszystkich kierowców zapisane alfabetem łacińskim, tak jak w prawach jazdy.\n'
        '• Numer telefonu lub WhatsApp dostępny podczas wynajmu.\n'
        '• Numer lotu przylotowego przy odbiorze na lotnisku.\n'
        '• Nazwę hotelu lub adres alfabetem łacińskim przy dostawie lub zwrocie pod wskazanym adresem.\n'
        '• Wiek w pełnych latach i staż prawa jazdy w miesiącach każdego kierowcy poniżej 24 lat lub z prawem jazdy krócej niż rok.\n'
        '• Informację, czy planujesz wyjazd poza kraj wynajmu.\n'
        '• Dla każdego zamówionego fotelika lub podstawki co najmniej jedną informację: wiek dziecka w latach, wagę, wzrost lub numer fotelika z przewodnika wypożyczalni.\n'
        '• Adres stałego zamieszkania alfabetem łacińskim możesz podać przy odbiorze samochodu.',
    ),
    'Russian': (
        'Что нужно для бронирования',
        'Чтобы я оформил заказ, ответьте на это письмо и укажите следующие данные.\n'
        '• Номер выбранного варианта из предложения.\n'
        '• Имена и фамилии всех водителей латиницей, как в водительских удостоверениях.\n'
        '• Телефон или WhatsApp, по которому с вами можно связаться во время аренды.\n'
        '• Номер рейса при получении машины в аэропорту.\n'
        '• Название отеля или адрес латиницей при доставке или возврате по вашему адресу.\n'
        '• Если водителю меньше 24 лет или он получил права меньше года назад, укажите возраст в полных годах и стаж в месяцах.\n'
        '• Укажите, планируете ли вы выезжать из страны аренды.\n'
        '• Для каждого заказанного детского кресла или бустера укажите хотя бы один параметр: возраст ребёнка в годах, вес, рост или номер кресла в таблице прокатной компании.\n'
        '• Постоянный адрес проживания латиницей можно указать при получении машины.',
    ),
}

GUIDE_WORDING = {
    'Hebrew': {
        'intro_online_title': 'מזמינים אונליין',
        'intro_review_title': 'הזמנה במייל',
        'intro_review_text': 'מעדיפים שאטפל בהזמנה עבורכם? פשוט השיבו למייל הזה עם הפרטים שמופיעים בהמשך ההצעה.',
    },
    'English': {
        'intro_online_title': 'Book online',
        'intro_review_title': 'Book by email',
        'intro_review_text': 'Prefer me to arrange your booking? Just reply to this email with the booking details listed below.',
    },
}


def update_order_details(apps, schema_editor):
    Template = apps.get_model('quotes', 'QuoteTemplate')
    previous_sources = {
        'Hebrew': ('quotes.migrations.0007_quote_templates', 'quotes.migrations.0012_approved_email_template'),
        'English': ('quotes.email_content_en',),
        'Polish': ('quotes.email_content_pl',),
        'Russian': ('quotes.migrations.0019_russian_offer_template',),
    }
    for template in Template.objects.filter(language__in=CHECKLISTS, is_active=True):
        previous = [list(row[2:4]) for module in previous_sources[template.language]
                    for row in import_module(module).BLOCKS if row[1] == 'ORDER_DETAILS']
        title, content = CHECKLISTS[template.language]
        block, created = template.blocks.get_or_create(block_key='ORDER_DETAILS', defaults={
            'title': title, 'content': content, 'display_order': 80,
        })
        if not created and [block.title, block.content.replace('\r\n', '\n').strip()] in previous:
            block.title, block.content = title, content
            block.save(update_fields=['title', 'content'])
        # Match only known old defaults when rendering a saved offer. Its data and links stay valid.
        template.presentation = {**template.presentation, 'previous_order_details': previous}
        template.save(update_fields=['presentation'])

    initial = import_module('quotes.migrations.0041_customer_booking_review_choices').ADDITIONS
    last = import_module('quotes.migrations.0045_offer_booking_guidance').WORDING
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for settings in Settings.objects.all():
        wording = dict(settings.wording)
        for language, updates in GUIDE_WORDING.items():
            if language not in wording:
                continue
            labels = dict(wording[language])
            for key, value in updates.items():
                if labels.get(key) in (None, '', initial[language].get(key), last[language].get(key)):
                    labels[key] = value
            wording[language] = labels
        if wording != settings.wording:
            settings.wording = wording
            settings.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0053_amendment_reply')]
    operations = [migrations.RunPython(update_order_details, migrations.RunPython.noop)]

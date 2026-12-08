"""Owner-requested Hebrew offer copy and value-first presentation."""
from importlib import import_module
from django.db import migrations


BLOCKS = {
    'GREETING': ('', 'שלום ותודה שפניתם אלינו,\n\nריכזתי עבורכם מספר אפשרויות להשכרת רכב בהתאם לבקשתכם, כדי שתוכלו לבחור את הפתרון המתאים לכם ביותר. ההצעות מבוססות על הפרטים שמסרתם לנו.'),
    'IMPORTANT': ('מידע חשוב לפני ההזמנה', 'חשוב לעדכן אותנו מראש אם אחד הנהגים מתחת לגיל 24 או בעל רישיון נהיגה פחות משנה, שכן הדרישות והתנאים משתנים בין חברות ההשכרה.\nחברת ההשכרה מתחייבת לקבוצת רכב ולא לדגם מסוים. הדגמים המופיעים הם דוגמאות.\nזמינות הרכב ואישור ההזמנה כפופים לאישור חברת ההשכרה.'),
    'CANCELLATION': ('ביטול ההזמנה', 'ביטול ההזמנה אינו כרוך בתשלום.\n\nאם החלטתם לוותר על ההשכרה, אנא עדכנו אותי מוקדם ככל האפשר כדי שאוכל לעדכן את חברת ההשכרה ולשמור על זמינות השירות ללקוחות אחרים.\n\nבמקרה של אי־הגעה לאיסוף הרכב ללא הודעת ביטול מראש, ייגבו דמי טיפול בסך 200 זלוטי.'),
    'AI_NOTE': ('מילה קטנה מאיתנו', 'ההצעה הזו הוכנה בעזרת בינה מלאכותית וכלים טכנולוגיים. הטיפול בהזמנה והמענה לשאלות נעשים על ידי הצוות שלנו.\n\nאם מצאתם טעות או חוסר דיוק, או שיש לכם שאלה, פשוט השיבו למייל הזה ונשמח לעזור.'),
}
SERVICE_VALUE = {
    'title': 'למה להזמין דרכנו?',
    'items': [
        'ליווי אישי בעברית בבחירה ובהזמנה',
        'חברות השכרה מקומיות מוכרות ואמינות',
        'ביטוח מלא עם ביטול השתתפות עצמית, כמפורט בכל אפשרות',
        'סיוע בשינויים ובשאלות לאורך ההשכרה',
        'המחיר והשירותים מפורטים מראש — בלי עמלות נסתרות',
    ],
}
OLD_AI = ('ההצעה הזו הוכנה בעזרת בינה מלאכותית, אבל ההגה עדיין בידיים שלנו. '
          'אם יש שאלה, תיקון או פרט שצריך לדייק, פשוט השיבו למייל הזה — '
          'אחד מאיתנו יענה לכם אישית.')
OLD_TYRES = (r'ציגים רב עונתיים\\חורף, בהתאם לחוק ותקן אירופאי',
             r'ציגים רב עונתיים\חורף, בהתאם לחוק ותקן אירופאי')
TYRES = 'צמיגים בהתאם לעונה ולדרישות החוק'
TYRE_TRANSLATIONS = {
    'English': 'Tyres suited to the season and legal requirements',
    'Russian': 'Шины по сезону и требованиям закона',
    'Polish': 'Opony odpowiednie do sezonu i wymogów prawa',
}
BOOKING_WORDING = {
    'intro': 'מצאתם אפשרות שמתאימה לכם? בחרו את דרך ההזמנה הנוחה לכם. לשאלות אפשר פשוט להשיב למייל הזה.',
    'intro_online_text': 'לחצו על הכפתור שמתחת לאפשרות שבחרתם, מלאו את הפרטים החסרים ושלחו את בקשת ההזמנה ישירות לחברת ההשכרה. עידן יקבל עותק ויוכל לעקוב אחר הטיפול בהזמנה.',
}


def update_offer(apps, schema_editor):
    Template = apps.get_model('quotes', 'QuoteTemplate')
    previous = import_module('quotes.migrations.0012_approved_email_template')
    old = {key: (title, content) for _, key, title, content in previous.BLOCKS}
    old['AI_NOTE'] = ('מילה קטנה מאיתנו', OLD_AI)
    normalize = lambda value: value.replace('\r\n', '\n').strip()
    for template in Template.objects.filter(language='Hebrew', is_active=True):
        for key, (title, content) in BLOCKS.items():
            block = template.blocks.filter(block_key=key).first()
            if block is None:
                continue
            old_title, old_content = old[key]
            fields = []
            if normalize(block.content) == normalize(old_content):
                block.content = content
                fields.append('content')
            if block.title == old_title:
                block.title = title
                fields.append('title')
            if fields:
                block.save(update_fields=fields)
        presentation = dict(template.presentation or {})
        presentation.setdefault('offer_layout', 'value_first')
        presentation.setdefault('service_value', SERVICE_VALUE)
        translations = dict(presentation.get('translations', {}))
        for source in OLD_TYRES:
            translations.setdefault(source, TYRES)
        presentation['translations'] = translations
        rules = [dict(rule) for rule in presentation.get('seasonal_included_items', [])]
        for rule in rules:
            if rule.get('text') in OLD_TYRES:
                rule['text'] = TYRES
        presentation['seasonal_included_items'] = rules
        template.presentation = presentation
        template.save(update_fields=['presentation'])

    for template in Template.objects.filter(language__in=TYRE_TRANSLATIONS, is_active=True):
        presentation = dict(template.presentation or {})
        translations = dict(presentation.get('translations', {}))
        translations.setdefault(TYRES, TYRE_TRANSLATIONS[template.language])
        template.presentation = {**presentation, 'translations': translations}
        template.save(update_fields=['presentation'])

    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    previous_words = import_module('quotes.migrations.0045_offer_booking_guidance').WORDING['Hebrew']
    for config in Settings.objects.all():
        if 'Hebrew' not in config.wording:
            continue
        wording = dict(config.wording)
        words = dict(wording['Hebrew'])
        for key, value in BOOKING_WORDING.items():
            if key not in words or words[key] == previous_words[key]:
                words[key] = value
        config.wording = {**wording, 'Hebrew': words}
        config.save(update_fields=['wording'])

    Config = apps.get_model('partners', 'PortalConfiguration')
    for config in Config.objects.all():
        content = dict(config.content)
        comparisons = dict(content.get('offer_comparison', {}))
        if 'Hebrew' not in comparisons:
            continue
        values = dict(comparisons['Hebrew'])
        if values.get('title') == 'השוואה קצרה בין החברות בהצעה':
            values['title'] = 'מה ההבדל בין החברות?'
        values['columns'] = ['אפשרות לקבלת הרכב מחוץ לפולין' if col == 'מסירה מחוץ לפולין' else col
                             for col in values.get('columns', [])]
        comparisons['Hebrew'] = values
        config.content = {**content, 'offer_comparison': comparisons}
        config.save(update_fields=['content'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0045_offer_booking_guidance'), ('partners', '0013_kaizen_vehicle_age')]
    operations = [migrations.RunPython(update_offer, migrations.RunPython.noop)]

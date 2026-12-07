"""Explain the two booking routes without replacing customized wording."""
from importlib import import_module
from django.db import migrations


WORDING = {
    'Hebrew': {
        'intro_title': 'איך מזמינים?',
        'intro': 'קראו את ההצעה בנחת. יש שאלות? השיבו למייל הזה ונשמח לעזור. מצאתם אפשרות שמתאימה לכם? בחרו את דרך ההזמנה הנוחה לכם:',
        'intro_online_title': '1. מזמינים אונליין — פשוט ומהיר',
        'intro_online_text': 'לחצו על הכפתור שמתחת לאפשרות שבחרתם, השלימו את הפרטים החסרים בטופס ושלחו את בקשת ההזמנה. עידן מקבל העתק.',
        'intro_review_title': '2. מזמינים דרך עידן במייל',
        'intro_review_text': 'מעדיפים להזמין במייל? השיבו למייל הזה, ציינו את מספר האפשרות שבחרתם והוסיפו את הפרטים החסרים. עידן יכין עבורכם את ההזמנה. אין צורך למלא גם את הטופס.',
        'intro_support': 'בכל שלב, גם בהזמנה אונליין, הצוות שלנו כאן כדי לעזור בכל שאלה או קושי. בחרו דרך אחת — מה שנוח לכם.',
    },
    'English': {
        'intro_title': 'How to book',
        'intro': 'Take a moment to read your offer. Have a question? Reply to this email and we will help. Found an option that suits you? Choose whichever booking method is easier for you:',
        'intro_online_title': '1. Book online — quick and simple',
        'intro_online_text': 'Click the button below your chosen option, complete the missing details in the form and send your booking request. Idan receives a copy.',
        'intro_review_title': '2. Book with Idan by email',
        'intro_review_text': 'Prefer email? Reply to this email with your chosen option number and the missing details. Idan will prepare your booking for you. You do not need to complete the online form as well.',
        'intro_support': 'Our team is here to help with questions or difficulties at every stage, including online bookings. Please use one booking method — whichever suits you.',
    },
}


def update_wording(apps, schema_editor):
    previous = import_module('quotes.migrations.0041_customer_booking_review_choices')
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    for config in Settings.objects.all():
        wording = dict(config.wording)
        for language, replacements in WORDING.items():
            if language not in wording:
                continue
            words = dict(wording[language])
            old = dict(previous.ADDITIONS[language])
            old['intro'] = previous.PATCHES[language]['intro']['after']
            for key, value in replacements.items():
                if key not in words or words[key] == old.get(key):
                    words[key] = value
            wording[language] = words
        config.wording = wording
        config.save(update_fields=['wording'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0044_customer_booking_summary_fields')]
    operations = [migrations.RunPython(update_wording, migrations.RunPython.noop)]

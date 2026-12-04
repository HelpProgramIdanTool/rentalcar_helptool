from django.db import migrations


TEXT = {
    'Russian': 'Предложение действительно {days} дней с момента отправки. В течение этого срока мы сохраняем для вас указанную цену.',
    'English': 'This offer is valid for {days} days from sending. We guarantee the quoted price for you during this period.',
    'Hebrew': 'ההצעה בתוקף למשך {days} ימים ממועד שליחתה. במהלך תקופה זו אנו מתחייבים לשמור עבורכם על המחיר המצוין בהצעה.',
    'Polish': 'Oferta jest ważna przez {days} dni od wysłania. W tym okresie gwarantujemy Państwu podaną cenę.',
}


def seed(apps, schema_editor):
    Template = apps.get_model('quotes', 'QuoteTemplate')
    for language, wording in TEXT.items():
        templates = Template.objects.filter(language=language)
        if not templates.exists():
            Template.objects.create(name=language, language=language, presentation={'price_guarantee': wording})
        else:
            for template in templates:
                presentation = dict(template.presentation or {})
                presentation.setdefault('price_guarantee', wording)
                template.presentation = presentation
                template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0035_offer_validity')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]

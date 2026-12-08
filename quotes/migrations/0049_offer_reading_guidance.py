"""Seed language-specific reader links and documents guidance for Polish rentals."""
from django.db import migrations


GUIDANCE = {
    'Hebrew': {
        'CROSS_BORDER': {'links': [
            {'label': 'יציאה מפולין עם רכב שכור ותשלום וינייטות',
             'url': 'https://poland-rent-car.com/go-abroad/'},
        ]},
        'TOLLS': {'links': [
            {'label': 'כבישי אגרה בפולין: איפה ואיך משלמים',
             'url': 'https://poland-rent-car.com/roads-toll-in-pl/'},
            {'label': 'כבישי אגרה ווינייטות במדינות אירופה',
             'url': 'https://poland-rent-car.com/go-abroad/'},
        ]},
        'DRIVING_DOCUMENTS': {'links': [
            {'label': 'רישיון נהיגה ישראלי ובינלאומי בהשכרת רכב בפולין',
             'url': 'https://poland-rent-car.com/international-driving-permit-poland/'},
        ]},
    },
    'English': {
        'CROSS_BORDER': {'links': [
            {'label': 'Driving outside Poland with a rental car and paying for vignettes',
             'url': 'https://poland-rent-car.com/english/driving-rental-car-abroad/'},
        ]},
        'TOLLS': {'links': [
            {'label': 'Toll roads in Poland and how to pay',
             'url': 'https://poland-rent-car.com/english/polish-toll-roads/'},
            {'label': 'Road tolls and vignettes in other European countries',
             'url': 'https://poland-rent-car.com/english/driving-rental-car-abroad/'},
        ]},
        'DRIVING_DOCUMENTS': {
            'notice': (
                'Each driver with a licence issued in the United States or Canada must bring the original valid '
                'licence and an International Driving Permit (IDP). Get the permit before you travel. '
                'The rental company will not hand over the car without the IDP.'
            ),
            'previous_default': (
                'When collecting the vehicle, every driver must present a valid original driving licence in plastic '
                'card form. An international driving permit is also recommended, especially for travel to other EU '
                'countries. Depending on the issuing country, destinations and rental company conditions, it may be '
                'mandatory. It does not replace the original licence; both must be carried together.'
            ),
            'default_content': (
                'Every driver must bring their original, valid physical driving licence when collecting the car. '
                'If your licence was issued in another country, check with us before travelling whether an IDP is '
                'required for your licence and itinerary. An IDP must be presented together with the original licence.'
            ),
            'links': [
                {'label': 'International Driving Permit for a U.S. licence (AAA)',
                 'url': 'https://www.aaa.com/vacation/idpf.html'},
                {'label': 'International Driving Permit for a Canadian licence (Travel.gc.ca)',
                 'url': 'https://travel.gc.ca/travelling/documents/international-driving-permit'},
            ],
        },
    },
}


def add_guidance(apps, schema_editor):
    Template = apps.get_model('quotes', 'QuoteTemplate')
    for template in Template.objects.filter(language__in=GUIDANCE, is_active=True):
        presentation = dict(template.presentation or {})
        sections = dict(presentation.get('offer_reading_guidance', {}))
        for key, defaults in GUIDANCE[template.language].items():
            sections[key] = {**defaults, **sections.get(key, {})}
        presentation['offer_reading_guidance'] = sections
        template.presentation = presentation
        template.save(update_fields=['presentation'])


class Migration(migrations.Migration):
    dependencies = [('quotes', '0048_customer_booking_seat_choices')]
    operations = [migrations.RunPython(add_guidance, migrations.RunPython.noop)]

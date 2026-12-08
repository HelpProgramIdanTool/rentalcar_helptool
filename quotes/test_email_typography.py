from html.parser import HTMLParser
from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import SimpleTestCase


class OfferTypographyTests(SimpleTestCase):
    def test_sent_email_keeps_adaptive_styles_in_head_and_an_inline_copy_fallback(self):
        for language in ('Hebrew', 'English'):
            with self.subTest(language=language):
                context = {
                    'is_email': True, 'is_english': language == 'English', 'is_ltr': language == 'English',
                    'quote': SimpleNamespace(quote_number='OF-TEST', customer='TEST CUSTOMER'),
                    'introduction_blocks': [SimpleNamespace(block_key='GREETING', title='', content='TEST INTRO')],
                    'value_first': True,
                    'blocks': [SimpleNamespace(block_key='TEST', title='TEST HEADING', content='TEST TERMS')],
                }
                html = render_to_string('quotes/quote_preview.html', context)
                head, body = html.split('</head>', 1)
                self.assertIn('@media screen and (min-width:701px)', head)
                self.assertIn('@media screen and (max-width:700px)', head)
                self.assertIn('font-size:18px!important', head)
                self.assertIn('font-size:16px!important', head)
                self.assertIn('class="email-offer"', body)

                class Elements(HTMLParser):
                    def __init__(self):
                        super().__init__()
                        self.elements = {}
                    def handle_starttag(self, tag, attrs):
                        attrs = dict(attrs)
                        for key in ('page', 'offer-greeting', 'block-content'):
                            if key in attrs.get('class', '').split():
                                self.elements[key] = attrs.get('style', '')

                parsed = Elements()
                parsed.feed(body)
                for key in ('page', 'offer-greeting', 'block-content'):
                    self.assertIn('font-size:17px', parsed.elements[key], key)
                self.assertIn('TEST INTRO', body)
                self.assertIn('TEST TERMS', body)

    def test_typography_is_not_added_to_the_operator_interface(self):
        result = render_to_string('quotes/email_typography.html', {'is_email': False})
        self.assertNotIn('@media', result)

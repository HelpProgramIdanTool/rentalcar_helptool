from html.parser import HTMLParser
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.core import mail
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from bookings import test_quote_conversion
from .customer_booking import baseline
from .email_tools import load_email_template
from .localization import apply_offer_reading_guidance
from .models import QuoteTemplate
from .services import ensure_quote_option_presentation
from .views import _quote_preview_context


class LinksByHeading(HTMLParser):
    def __init__(self):
        super().__init__()
        self.heading = ''
        self.in_heading = False
        self.links = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'h2':
            self.heading = ''
            self.in_heading = True
        if tag == 'a':
            self.links.setdefault(dict(attrs).get('href'), []).append(self.heading.strip())

    def handle_endtag(self, tag):
        if tag == 'h2':
            self.in_heading = False

    def handle_data(self, data):
        if self.in_heading:
            self.heading += data


class GuideLinkValidationTests(SimpleTestCase):
    def test_only_readable_https_links_are_shown_once(self):
        block = SimpleNamespace(block_key='TOLLS', content='TEST TERMS')
        wanted = {'label': 'TEST GUIDE', 'url': 'https://example.test/tolls/'}
        apply_offer_reading_guidance(block, {'offer_reading_guidance': {'TOLLS': {'links': [
            wanted, wanted, {'label': 'TEST OLD URL', 'url': 'http://example.test/'},
            {'label': 'TEST BROKEN', 'url': 'not a URL'}, None,
        ]}}})
        self.assertEqual(block.article_links, [wanted])
        self.assertEqual(block.content, 'TEST TERMS')


@override_settings(MAILERS={'default': {'BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}})
class OfferReadingGuidanceTests(TestCase):
    setUp = test_quote_conversion.QuoteConversionTests.setUp

    def setup_offer(self, language):
        self.quote.language = language
        self.quote.save(update_fields=['language'])
        load_email_template(self.quote, replace=True)
        ensure_quote_option_presentation(self.quote)
        return QuoteTemplate.objects.get(language=language, is_active=True)

    def copy_offer(self):
        response = self.client.get(reverse('quotes:copy_quote', args=[self.quote.quote_number]))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_copy_and_send_use_the_offers_language_and_put_links_under_the_right_heading(self):
        for language in ('Hebrew', 'English'):
            with self.subTest(language=language):
                template = self.setup_offer(language)
                sections = template.presentation['offer_reading_guidance']
                expected = {}
                for key, guidance in sections.items():
                    block = self.quote.document_blocks.get(block_key=key)
                    expected[block.title] = []
                    for index, link in enumerate(guidance['links']):
                        link.update(label=f'TEST {language} {key} {index}',
                                    url=f'https://example.test/{language.lower()}/{key.lower()}/{index}/')
                        expected[block.title].append(link)
                template.save(update_fields=['presentation'])
                saved_baseline = baseline(self.quote)
                copied = self.copy_offer()
                self.assertEqual(baseline(self.quote), saved_baseline)
                notice = sections['DRIVING_DOCUMENTS'].get('notice', '')
                if notice:
                    self.assertIn(notice, copied['html'])
                    self.assertIn(notice, copied['text'])
                    self.assertIn(sections['DRIVING_DOCUMENTS']['default_content'], copied['text'])
                    self.assertNotIn(sections['DRIVING_DOCUMENTS']['previous_default'], copied['text'])
                else:
                    self.assertNotIn('offer-document-notice', copied['html'])
                reader = LinksByHeading()
                reader.feed(copied['html'])
                for title, links in expected.items():
                    for link in links:
                        self.assertEqual(reader.links[link['url']], [title])
                        self.assertIn(link['label'], copied['html'])
                        self.assertIn(f"{link['label']}\n{link['url']}", copied['text'])
                if language == 'English':
                    self.assertNotIn('https://example.test/hebrew/', copied['html'])
                response = self.client.post(reverse('quotes:send_quote', args=[self.quote.quote_number]))
                self.assertEqual(response.status_code, 302)
                sent = mail.outbox[-1]
                self.assertEqual(sent.alternatives[0].content, copied['html'])
                self.assertEqual(sent.body, copied['text'])

    def test_guidance_preserves_custom_document_text_and_is_scoped_to_polish_rentals(self):
        template = self.setup_offer('English')
        notice = template.presentation['offer_reading_guidance']['DRIVING_DOCUMENTS']['notice']
        block = self.quote.document_blocks.get(block_key='DRIVING_DOCUMENTS')
        block.content = 'TEST PERSONALISED COLLECTION REQUIREMENTS'
        block.save(update_fields=['content'])
        copied = self.copy_offer()
        self.assertIn(block.content, copied['text'])
        self.assertIn(notice, copied['text'])
        block.refresh_from_db()
        self.assertEqual(block.content, 'TEST PERSONALISED COLLECTION REQUIREMENTS')
        self.quote.rental_country = 'CZ'
        context = _quote_preview_context(self.quote, is_email=True)
        html = render_to_string('quotes/quote_preview.html', context)
        self.assertIn(block.content, html)
        self.assertNotIn(notice, html)
        self.assertNotIn('offer-article-links', html)

    def test_guidance_migration_keeps_edited_links_and_other_template_settings(self):
        migration = import_module('quotes.migrations.0049_offer_reading_guidance')
        template = QuoteTemplate.objects.get(language='English', is_active=True)
        custom = [{'label': 'TEST OWNER GUIDE', 'url': 'https://example.test/owner-guide/'}]
        template.presentation['offer_reading_guidance'] = {'TOLLS': {'links': custom}}
        template.presentation['price_guarantee'] = 'TEST EXISTING PRICE WORDING'
        template.save(update_fields=['presentation'])
        migration.add_guidance(apps, None)
        template.refresh_from_db()
        self.assertEqual(template.presentation['offer_reading_guidance']['TOLLS']['links'], custom)
        self.assertIn('CROSS_BORDER', template.presentation['offer_reading_guidance'])
        self.assertEqual(template.presentation['price_guarantee'], 'TEST EXISTING PRICE WORDING')

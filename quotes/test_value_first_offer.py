from copy import deepcopy
from importlib import import_module
from types import SimpleNamespace
from django.apps import apps
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from .models import QuoteTemplate, QuoteTemplateBlock, QuoteDocumentBlock, CustomerBookingSettings, QuoteOption
from . import test_price_preview as preview_data
from .views import _quote_preview_context


class OfferStoryTests(SimpleTestCase):
    def context(self):
        block = lambda key, text: SimpleNamespace(block_key=key,title=text+' TITLE',content=text)
        return dict(is_email=True,is_ltr=False,value_first=True,
            quote=SimpleNamespace(quote_number='TEST-4321',customer='TEST CUSTOMER',rental_days=3),
            service_value={'title':'TEST VALUE','items':['TEST BENEFIT']},
            introduction_blocks=[block('GREETING','TEST GREETING')],
            options=[SimpleNamespace(supplier_name_snapshot='TEST VEHICLE',display_vehicle_class='TEST GROUP',
                customer_booking_url='https://example.invalid/TEST-BOOKING',total_price_gross=300,currency='PLN')],
            company_comparison={'title':'TEST COMPARISON','url':'https://example.invalid/TEST-COMPARE'},
            customer_booking={'intro_title':'TEST BOOKING GUIDE','intro':'TEST GUIDE INTRO',
                'intro_online_title':'TEST ONLINE','intro_online_text':'TEST ONLINE DETAILS',
                'intro_review_title':'TEST EMAIL','intro_review_text':'TEST EMAIL DETAILS',
                'intro_confirmation':'TEST CONFIRMATION','button':'TEST BOOK'},
            blocks=[block('IMPORTANT','TEST IMPORTANT'),block('CROSS_BORDER','TEST BORDER'),
                    block('DRIVING_DOCUMENTS','TEST DOCUMENTS')])

    def test_html_and_plain_email_put_value_then_cars_then_booking_and_conditions(self):
        for template in ('quotes/quote_preview.html','quotes/quote_email.txt'):
            result=render_to_string(template,self.context())
            markers=['TEST GREETING','TEST VALUE','TEST BENEFIT','TEST VEHICLE',
                     'TEST COMPARISON','TEST BOOKING GUIDE','TEST IMPORTANT','TEST BORDER','TEST DOCUMENTS']
            positions=[result.index(marker) for marker in markers]
            self.assertEqual(positions,sorted(positions))
            self.assertEqual(result.count('TEST BOOKING GUIDE'),1)
            self.assertEqual(result.count('TEST COMPARISON'),1)
            self.assertIn('TEST ONLINE DETAILS',result)
            self.assertIn('TEST EMAIL DETAILS',result)

    def test_legacy_layout_and_disabled_online_booking_keep_conditions(self):
        context=self.context()
        context['value_first']=False
        for template in ('quotes/quote_preview.html','quotes/quote_email.txt'):
            result=render_to_string(template,context)
            self.assertLess(result.index('TEST BOOKING GUIDE'),result.index('TEST VEHICLE'))
            self.assertLess(result.index('TEST COMPARISON'),result.index('TEST VEHICLE'))
            self.assertNotIn('TEST BENEFIT',result)
        context['value_first']=True
        context['customer_booking']=None
        result=render_to_string('quotes/quote_preview.html',context)
        self.assertNotIn('TEST BOOKING GUIDE',result)
        for marker in ('TEST IMPORTANT','TEST BORDER','TEST DOCUMENTS'):
            self.assertIn(marker,result)


class OfferCopyMigrationTests(TestCase):
    def test_updates_known_defaults_and_preserves_custom_text_and_saved_offer(self):
        migration=import_module('quotes.migrations.0046_hebrew_value_first_offer')
        previous=import_module('quotes.migrations.0012_approved_email_template')
        template=QuoteTemplate.objects.create(name='TEST COPY',language='Hebrew',is_active=True,
            presentation={'service_value':{'title':'TEST CUSTOM VALUE','items':['TEST CUSTOM BENEFIT']},
                          'seasonal_included_items':[{'code':'winter_tyres','text':migration.OLD_TYRES[0]}]})
        for order,key,title,content in previous.BLOCKS:
            if key in migration.BLOCKS:
                QuoteTemplateBlock.objects.create(template=template,block_key=key,title=title,content=content,display_order=order)
        QuoteTemplateBlock.objects.create(template=template,block_key='AI_NOTE',
            title='מילה קטנה מאיתנו',content=migration.OLD_AI,display_order=95)
        greeting=template.blocks.get(block_key='GREETING')
        greeting.content='TEST CUSTOM GREETING'
        greeting.save()
        config=CustomerBookingSettings.objects.first() or CustomerBookingSettings(wording={'Hebrew':{}})
        config.wording['Hebrew']['intro']='TEST CUSTOM INTRO'
        config.save()
        from datetime import timedelta
        from django.utils import timezone
        from customers.models import Customer
        from .models import Quote
        quote=Quote.objects.create(customer=Customer.objects.create(first_name='TEST CUSTOMER'),
            pickup_datetime=timezone.now(),return_datetime=timezone.now()+timedelta(days=3))
        QuoteDocumentBlock.objects.create(quote=quote,source_block=greeting,block_key='GREETING',
            title='TEST SAVED TITLE',content='TEST SAVED CONTENT')
        before_docs=list(QuoteDocumentBlock.objects.values())
        migration.update_offer(apps,None)
        migration.update_offer(apps,None)
        template.refresh_from_db();greeting.refresh_from_db();config.refresh_from_db()
        self.assertEqual(greeting.content,'TEST CUSTOM GREETING')
        self.assertEqual(template.blocks.get(block_key='IMPORTANT').content,migration.BLOCKS['IMPORTANT'][1])
        self.assertEqual(template.blocks.get(block_key='CANCELLATION').content,migration.BLOCKS['CANCELLATION'][1])
        self.assertEqual(template.blocks.get(block_key='AI_NOTE').content,migration.BLOCKS['AI_NOTE'][1])
        self.assertEqual(template.presentation['service_value']['title'],'TEST CUSTOM VALUE')
        self.assertEqual(template.presentation['seasonal_included_items'][0]['text'],migration.TYRES)
        self.assertEqual(config.wording['Hebrew']['intro'],'TEST CUSTOM INTRO')
        self.assertEqual(before_docs,list(QuoteDocumentBlock.objects.values()))


class OfferStoryFlowTests(TestCase):
    setUp=preview_data.PricePreviewTests.setUp

    def test_context_reads_editable_benefits_and_keeps_all_required_conditions(self):
        import json
        from pathlib import Path
        config=CustomerBookingSettings.objects.first() or CustomerBookingSettings()
        config.wording=json.loads(Path('quotes/customer_booking_copy.json').read_text(encoding='utf-8'))
        config.enabled=True
        config.owner_email='owner@example.invalid'
        config.public_base_url='https://example.invalid'
        config.save()
        self.quote.language='Hebrew';self.quote.save()
        template=QuoteTemplate.objects.filter(language='Hebrew',is_active=True).first()
        template.presentation={**template.presentation,'offer_layout':'value_first',
            'service_value':{'title':'TEST DATABASE TITLE','items':['TEST DATABASE BENEFIT']}}
        template.save()
        option=QuoteOption.objects.create(quote=self.quote,supplier=self.supplier,vehicle_group=self.group,
            comparison_class=self.comparison,total_price_gross=400,supplier_name_snapshot='TEST RENTAL')
        context=_quote_preview_context(self.quote,is_email=True)
        self.assertTrue(context['value_first'])
        self.assertTrue(context['customer_booking'])
        self.assertEqual([block.block_key for block in context['introduction_blocks']],['GREETING'])
        self.assertTrue({'IMPORTANT','CROSS_BORDER','DRIVING_DOCUMENTS'}.issubset({block.block_key for block in context['blocks']}))
        self.assertEqual(context['blocks'][0].block_key, 'ORDER_DETAILS')
        self.assertNotIn('BOOKING_PROCESS', {block.block_key for block in context['blocks']})
        for name in ('quotes/quote_preview.html','quotes/quote_email.txt'):
            result=render_to_string(name,context)
            self.assertIn('TEST DATABASE TITLE',result)
            self.assertIn('TEST DATABASE BENEFIT',result)
        option.refresh_from_db()
        self.assertEqual(option.total_price_gross,400)
        import os
        if os.environ.get('VALUE_FIRST_PREVIEW_DIR'):
            migration=import_module('quotes.migrations.0046_hebrew_value_first_offer')
            context['service_value']=deepcopy(migration.SERVICE_VALUE)
            context['options'][0].customer_booking_url='https://example.invalid/TEST-BOOKING'
            folder=Path(os.environ['VALUE_FIRST_PREVIEW_DIR']);folder.mkdir(parents=True,exist_ok=True)
            (folder/'Hebrew-offer.html').write_text(render_to_string('quotes/quote_preview.html',context),encoding='utf-8')

    def test_corrected_translations_do_not_duplicate_benefits_or_change_price(self):
        self.quote.language='Hebrew';self.quote.save()
        template=QuoteTemplate.objects.filter(language='Hebrew',is_active=True).first()
        template.presentation={**template.presentation,'translations':{'TEST OLD ITEM':'TEST UPDATED ITEM'}}
        template.save()
        self.group.is_active=False;self.group.save()
        option=QuoteOption.objects.create(quote=self.quote,supplier=self.supplier,vehicle_group=self.group,
            comparison_class=self.comparison,total_price_gross=400,
            calculation_snapshot={'included_items':['TEST OLD ITEM','TEST UPDATED ITEM']})
        context=_quote_preview_context(self.quote,is_email=True)
        self.assertEqual(context['options'][0].display_included_items.count('TEST UPDATED ITEM'),1)
        option.refresh_from_db()
        self.assertEqual(option.total_price_gross,400)

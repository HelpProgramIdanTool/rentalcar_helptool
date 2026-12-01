import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .form_monitor import check_target, next_state, signature, valid_signature, record, run_cycle, send_alert
from .models import FormMonitorState


class MonitorLogicTests(SimpleTestCase):
    def test_alert_is_only_for_configured_owner_and_does_not_expose_mail_credentials(self):
        credentials = {'sender':'monitor@example.test','password':'TEST-PRIVATE-CREDENTIAL'}
        with patch('quotes.form_monitor.MAIL_CONFIG', SimpleNamespace(read_text=lambda **kwargs:json.dumps(credentials))), \
             patch('smtplib.SMTP') as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            send_alert({'recipient':'owner@example.test'}, 'example.test', 'test', 'TEST')
            message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message['To'], 'owner@example.test')
        self.assertNotIn(credentials['password'], message.as_string())
        self.assertIn('example.test', message.get_content())

    def test_hourly_healthy_and_five_minute_retry_without_repeated_alerts(self):
        state, notification = next_state({}, ok=True, code='', now=1000)
        self.assertEqual(state['next_check'], 4600)
        self.assertIsNone(notification)
        state, notification = next_state(state, ok=False, code='security', now=1100)
        self.assertEqual(state['next_check'], 1400)
        self.assertEqual(notification, 'failure')
        state['alerted'] = True
        state, notification = next_state(state, ok=False, code='security', now=1400)
        self.assertIsNone(notification)
        state, notification = next_state(state, ok=True, code='', now=1700)
        self.assertEqual(notification, 'recovery')
        self.assertEqual(state['next_check'], 5300)

    def test_authentication_rejects_modified_and_expired_messages(self):
        body = b'{"site":"example.test"}'
        signed = signature('TEST-KEY', '1000', body)
        self.assertTrue(valid_signature('TEST-KEY', '1000', body, signed, 1050))
        self.assertFalse(valid_signature('TEST-KEY', '1000', body + b' ', signed, 1050))
        self.assertFalse(valid_signature('TEST-KEY', '1000', body, signed, 1300))
        self.assertFalse(valid_signature('TEST-KEY', 'bad', body, signed, 1050))

    def test_real_page_nonce_is_sent_to_probe_without_cache_busting_or_customer_submit(self):
        fields = ['email','full_name','pickup_city','dropoff_city','pickup_date','dropoff_date',
                  'pickup_time','dropoff_time','passengers','luggage']
        html = '<form action="https://example.test/wp-admin/admin-post.php">' + ''.join(
            f'<input name="{field}">' for field in fields) + '<input name="action" value="poland_car_request_submit">' + \
            '<input name="poland_car_request_nonce" value="TEST-CACHED-NONCE"></form><script src="/form.js"></script>'
        target = {'site':'example.test','pages':['https://example.test/request/'],
                  'endpoint':'https://example.test/probe','key':'TEST'}
        calls = []
        def fetch(url, **kwargs):
            calls.append((url, kwargs))
            if url == target['pages'][0]:
                return html.encode()
            if url.endswith('/form.js'):
                return b'// TEST SCRIPT'
            self.assertEqual(json.loads(kwargs['data'])['nonce'], 'TEST-CACHED-NONCE')
            return b'{"ok":true,"mail_sent":false}'
        self.assertEqual(check_target(target, fetch)[:2], (True, ''))
        self.assertEqual([url for url, _ in calls], [target['pages'][0],'https://example.test/form.js',target['endpoint']])
        self.assertEqual(check_target(target, lambda *args, **kwargs: b'<h1>Home</h1>')[1], 'form_missing')

    def test_trip_form_uses_its_inline_configuration_and_frontend_field_names(self):
        names = ['email','name','pickupCity','returnCity','pickupDate','returnDate','pickupTime','returnTime','passengers','bags']
        html = '<form id="rental">' + ''.join(f'<input name="{name}">' for name in names) + '</form>' + \
            '<script>const TRIP_CONFIG={"nonce":"TRIP-NONCE","action":"https://example.test/wp-admin/admin-post.php"};</script>' + \
            '<script src="/wp-content/plugins/trip-rental-page/page.js"></script>'
        target = {'site':'example.test','pages':['https://example.test/request/'],'endpoint':'https://example.test/probe','key':'TEST'}
        def fetch(url, **kwargs):
            if url.endswith('/page.js'):
                return b'// TEST SCRIPT'
            if not kwargs:
                return html.encode()
            self.assertEqual(json.loads(kwargs['data'])['nonce'], 'TRIP-NONCE')
            return b'{"ok":true,"mail_sent":false}'
        self.assertTrue(check_target(target, fetch)[0])


class MonitorStateTests(TestCase):
    def test_incident_replay_and_email_failure_do_not_lose_notification(self):
        calls = []
        sender = lambda *args: calls.append(args)
        for _ in range(2):
            record({}, 'example.test', ok=False, code='security', event_id='TEST-EVENT', now=1000, sender=sender)
        self.assertEqual(len(calls), 1)
        record({}, 'example.test', ok=True, now=1400, sender=sender)
        record({}, 'example.test', ok=True, now=1500, sender=sender)
        self.assertEqual([call[2] for call in calls], ['failure','recovery'])
        with patch('builtins.print'):
            record({}, 'example.test', ok=False, code='security', now=1600,
                   sender=lambda *args: (_ for _ in ()).throw(OSError('TEST')))
        record({}, 'example.test', ok=True, now=1900, sender=sender)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1][2], 'failure')

    def test_webhook_rejects_unsigned_and_unknown_sites_and_accepts_signed_event(self):
        config = {'recipient':'test@example.test','targets':[{'site':'example.test','key':'TEST'}]}
        body = b'{"site":"example.test","code":"security","id":"TEST-EVENT"}'
        url = reverse('form_monitor_event')
        with patch('config.form_monitor.load_config', return_value=config), patch('config.form_monitor.record') as save:
            self.assertEqual(self.client.post(url, body, content_type='application/json').status_code, 403)
            with patch('config.form_monitor.time.time', return_value=1000):
                response = self.client.post(url, body, content_type='application/json',
                    HTTP_X_RENTAL_TIME='1000', HTTP_X_RENTAL_SIGNATURE=signature('TEST','1000',body))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(save.call_count, 1)
        self.assertEqual(FormMonitorState.objects.count(), 0)

    def test_hourly_scheduler_skips_healthy_site_until_due(self):
        FormMonitorState.objects.create(site='example.test', state={'next_check':2000})
        with patch('quotes.form_monitor.time.time', return_value=1000), patch('quotes.form_monitor.check_target') as check:
            run_cycle({'targets':[{'site':'example.test'}]})
            check.assert_not_called()

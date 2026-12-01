"""Hourly external probes. State and notifications contain no customer data."""
import hashlib
import hmac
from html.parser import HTMLParser
import json
from pathlib import Path
import time
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen
from urllib.error import HTTPError

CONFIG = Path('/etc/secrets/form-monitor.json')
MAIL_CONFIG = Path('/etc/secrets/backup-alerts.json')
FAILURE_CODES = {'security','recipient','save_failed','smtp_failed'}


def load_config():
    if not CONFIG.exists():
        return {}
    return json.loads(CONFIG.read_text(encoding='utf-8-sig'))


def signature(key, stamp, body):
    return hmac.new(key.encode(), str(stamp).encode() + b'\n' + body, hashlib.sha256).hexdigest()


def valid_signature(key, stamp, body, supplied, now):
    return str(stamp).isdigit() and abs(now - int(stamp)) <= 120 and hmac.compare_digest(signature(key, stamp, body), supplied)


class FormPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.current = {'id':attrs.get('id', ''), 'action': attrs.get('action', ''), 'fields': {}}
            self.forms.append(self.current)
        if tag in ('input', 'select', 'textarea') and self.current is not None and attrs.get('name'):
            self.current['fields'][attrs['name']] = attrs.get('value', '')
        if tag == 'script' and attrs.get('src'):
            self.scripts.append(attrs['src'])

    def handle_endtag(self, tag):
        if tag == 'form':
            self.current = None


def request_bytes(url, *, data=None, headers=None):
    request = Request(url, data=data, headers={'User-Agent':'RentalFormMonitor/1.0', **(headers or {})})
    try:
        with urlopen(request, timeout=20) as response:
            if response.status != 200:
                raise ValueError('http_error')
            return response.read(2_000_001)
    except HTTPError as error:
        if error.code == 503 and data and (headers or {}).get('X-Rental-Signature'):
            return error.read(2048)
        raise


def check_target(target, fetch=request_bytes):
    """Use the normal cached page: a cache-buster would hide stale security tokens."""
    incident = None
    for page in target['pages']:
        parser = FormPage()
        raw = fetch(page)
        if len(raw) > 2_000_000:
            return False, 'page_too_large', None
        html = raw.decode('utf-8')
        parser.feed(html)
        trip = next((form for form in parser.forms if form['id'] == 'rental'), None)
        trip_config = None
        if trip is not None and 'const TRIP_CONFIG=' in html:
            trip_config, _ = json.JSONDecoder().raw_decode(html.split('const TRIP_CONFIG=', 1)[1])
            fields = trip['fields']
            aliases = {'full_name':'name', 'pickup_city':'pickupCity', 'dropoff_city':'returnCity',
                       'pickup_date':'pickupDate', 'dropoff_date':'returnDate', 'pickup_time':'pickupTime',
                       'dropoff_time':'returnTime', 'luggage':'bags'}
            trip['fields'] = {**fields, **{key:fields[value] for key, value in aliases.items() if value in fields},
                              'action':'trip_car_request_submit', 'trip_car_request_nonce':trip_config['nonce']}
            trip['action'] = trip_config['action']
        forms = [form for form in parser.forms if form['fields'].get('action') in
                 ('poland_car_request_submit', 'trip_car_request_submit')]
        if len(forms) != 1:
            return False, 'form_missing', None
        form = forms[0]
        if urlparse(form['action']).hostname != target['site'] or not form['action'].endswith('/admin-post.php'):
            return False, 'form_action_changed', None
        required = {'email','full_name','pickup_city','dropoff_city','pickup_date','dropoff_date',
                    'pickup_time','dropoff_time','passengers','luggage'}
        if not required.issubset(form['fields']):
            return False, 'form_fields_missing', None
        nonce = form['fields'].get('poland_car_request_nonce') or form['fields'].get('trip_car_request_nonce')
        if not nonce:
            return False, 'nonce_missing', None
        scripts = [urljoin(page, url) for url in parser.scripts
                   if 'form.js' in url or '/trip-rental-page/page.js' in url]
        if not scripts:
            return False, 'form_script_missing', None
        for script in scripts:
            if urlparse(script).hostname != target['site']:
                return False, 'form_script_host_changed', None
            content = fetch(script)
            if not content or content.lstrip().lower().startswith((b'<!doctype', b'<html')):
                return False, 'form_script_unavailable', None
        payload = json.dumps({'nonce':nonce}, separators=(',', ':')).encode()
        stamp = str(int(time.time()))
        response = json.loads(fetch(target['endpoint'], data=payload, headers={
            'Content-Type':'application/json', 'X-Rental-Time':stamp,
            'X-Rental-Signature':signature(target['key'], stamp, payload)}))
        if response.get('ok') is not True or response.get('mail_sent') is not False:
            return False, response.get('error', 'probe_failed'), None
        incident = response.get('incident') or incident
    return True, '', incident


def next_state(previous, *, ok, code, now, event_id=None):
    state = dict(previous)
    if event_id and state.get('event_id') == event_id:
        return state, None
    if event_id:
        state['event_id'] = event_id
    if not ok:
        state.update(outage=True, code=code, next_check=now + 300)
        return state, None if state.get('alerted') else 'failure'
    state.update(outage=False, code='', next_check=now + 3600, last_success=now)
    return state, 'recovery' if state.get('alerted') else None


def send_alert(config, site, kind, code):
    from datetime import datetime
    from email.message import EmailMessage
    import smtplib
    import ssl
    from zoneinfo import ZoneInfo
    credentials = json.loads(MAIL_CONFIG.read_text(encoding='utf-8-sig'))
    message = EmailMessage()
    label = {'failure':'Форма не работает', 'recovery':'Работа формы восстановлена',
             'test':'Проверка уведомлений о формах'}[kind]
    message['Subject'] = f'RentalCar: {label} — {site}'
    message['From'] = credentials['sender']
    message['To'] = config['recipient']
    message.set_content(f'{label}\nСайт: {site}\n'
        f'Время в Польше: {datetime.now(ZoneInfo("Europe/Warsaw")):%d.%m.%Y %H:%M}\n'
        f'Код проверки: {code or "OK"}\n'
        'При сбое повторная проверка — через 5 минут. Обычная проверка — раз в час.\n'
        'Контроль включает страницу, токен формы, обработчик, валидацию, сохранение и чтение данных.\n'
        'Тестовых писем клиентам и заявок прокатным фирмам не отправлялось.\n'
        'Письмо не содержит данных клиентов. Успешная проверка не гарантирует доставку писем в папку «Входящие».')
    with smtplib.SMTP('smtp.gmail.com', 587, timeout=15) as connection:
        connection.starttls(context=ssl.create_default_context())
        connection.login(credentials['sender'], credentials['password'].replace(' ', ''))
        if connection.send_message(message):
            raise OSError('Alert recipient refused')


def record(config, site, *, ok, code='', event_id=None, now=None, sender=send_alert):
    from django.db import transaction
    from .models import FormMonitorState
    now = time.time() if now is None else now
    with transaction.atomic():
        FormMonitorState.objects.get_or_create(site=site)
        row = FormMonitorState.objects.select_for_update().get(site=site)
        state, notification = next_state(row.state, ok=ok, code=code, now=now, event_id=event_id)
        if row.state.get('pending_notification') == 'failure':
            notification = 'failure'
            code = row.state.get('pending_code', code)
            state.update(outage=True, next_check=now + 300)
        if notification:
            try:
                sender(config, site, notification, code)
            except Exception:
                # Retry delivery; never log SMTP details or credentials.
                state['next_check'] = now + 300
                state['pending_notification'] = notification
                state['pending_code'] = code
                if notification == 'recovery':
                    state['outage'] = True
                print('FORM MONITOR: alert delivery failed for ' + site, flush=True)
            else:
                state['alerted'] = notification == 'failure'
                state.pop('pending_notification', None)
                state.pop('pending_code', None)
        row.state = state
        row.save(update_fields=['state'])
    return state


def run_cycle(config, *, force=False):
    from .models import FormMonitorState
    for target in config.get('targets', []):
        row = FormMonitorState.objects.filter(site=target['site']).first()
        if not force and row and row.state.get('next_check', 0) > time.time():
            continue
        try:
            ok, code, incident = check_target(target)
        except Exception:
            ok, code, incident = False, 'http_or_probe_error', None
        if incident and incident.get('code') in FAILURE_CODES:
            record(config, target['site'], ok=False, code=incident['code'], event_id=incident.get('id'))
        record(config, target['site'], ok=ok, code=code)
        print('FORM MONITOR: ' + target['site'] + (' OK' if ok else ' FAILED: ' + code), flush=True)

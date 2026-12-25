"""Guest sessions and bounded email verification for the standalone form."""
import secrets
from datetime import datetime, timezone as utc
from smtplib import SMTPException
from types import SimpleNamespace

from django.core.mail import send_mail
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import WebsiteRequestLimit


def visitor(request):
    if 'rental_visitor' not in request.session:
        request.session['rental_visitor'] = secrets.token_urlsafe(24)
    return SimpleNamespace(pk='guest-' + request.session['rental_visitor'])


def allow(scope, identity, maximum, seconds):
    now = timezone.now()
    period = int(now.timestamp()) // seconds
    key = salted_hmac('website.limit', f'{scope}:{period}:{identity}', algorithm='sha256').hexdigest()
    expiry = datetime.fromtimestamp((period + 1) * seconds, tz=utc.utc)
    WebsiteRequestLimit.objects.get_or_create(bucket=key, defaults={'expires': expiry})
    if secrets.randbelow(50) == 0:
        WebsiteRequestLimit.objects.filter(expires__lte=now).delete()
    return bool(WebsiteRequestLimit.objects.filter(bucket=key, used__lt=maximum).update(used=F('used') + 1))


def allow_request(request, identity):
    # Proxies can share REMOTE_ADDR. Keep that ceiling higher than the session cap.
    return (not request.POST.get('contact_fax')
            and allow('session', identity.pk, 30, 60)
            and allow('network', request.META.get('REMOTE_ADDR', ''), 240, 60))


def allow_unverified_request(request, email):
    return (allow('inquiry-address', email.strip().lower(), 4, 3600)
            and allow('inquiry-visitor', visitor(request).pk, 5, 3600)
            and allow('inquiry-mail', 'all', 60, 3600))


def verify(request, email, copy, *, order):
    """Return None only after proving control of the destination in this session."""
    now = int(timezone.now().timestamp())
    address = email.strip().lower()
    entry = request.session.get('quote_check', {})
    matches = (entry.get('address') == address and entry.get('expires', 0) > now
               and entry.get('order') == order)
    resend = request.POST.get('action', '').startswith('resend_')

    def prompt(key, active=True):
        return {'email': email, 'message': copy[key], 'active': active, 'error': key != 'code_sent'}

    def authorized():
        if not allow('verified-sends', address, 12, 3600):
            return prompt('code_limit', False)
        return None

    def digest(nonce, code):
        return salted_hmac('website.code', nonce + code, algorithm='sha256').hexdigest()

    if matches and not resend:
        if entry.get('verified'):
            return authorized()
        code = request.POST.get('verification_code', '').strip()
        if not code:
            return prompt('code_sent')
        if not allow('attempts', entry['nonce'], 5, 600):
            return prompt('code_limit')
        if not secrets.compare_digest(entry['digest'], digest(entry['nonce'], code)):
            return prompt('code_bad')
        request.session['quote_check'] = {'address': address, 'verified': True, 'order': order, 'expires': now + 1800}
        return authorized()

    if not (allow('resend', address, 1, 60) and allow('recipient', address, 4, 3600)
            and allow('visitor', visitor(request).pk, 5, 3600) and allow('mail', 'all', 60, 3600)):
        return prompt('code_limit', matches)
    code = f'{secrets.randbelow(1000000):06d}'
    try:
        sent = send_mail(copy['code_subject'], copy['code_body'].format(code=code), None, [email])
    except (OSError, SMTPException, ValueError):
        sent = 0
    if sent != 1:
        return prompt('code_failed', False)
    nonce = secrets.token_hex(16)
    request.session['quote_check'] = {'address': address, 'order': order, 'expires': now + 600,
                                      'digest': digest(nonce, code), 'nonce': nonce}
    return prompt('code_sent')

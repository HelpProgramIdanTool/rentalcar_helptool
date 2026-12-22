"""Read a single WordPress inquiry for an authenticated operator."""
import hashlib
import hmac
import http.client
import json
import os
import time

from django.http import Http404

HOSTS = {"prc": "poland-rent-car.com", "trip": "trip2poland.co.il"}
LIMIT = 128 * 1024


def sign(key, message):
    return hmac.new(key.encode(), message.encode(), hashlib.sha256).hexdigest()


def check_link(user, site, post_id, signature):
    from bookings.attention import _manages_all_bookings
    from employees.models import Employee

    if site not in HOSTS or not 0 < post_id < 2**63:
        raise Http404
    employee = Employee.objects.filter(login_user=user).first()
    key = os.getenv(site.upper() + "_HANDOFF_KEY", "")
    if (not _manages_all_bookings(user, employee) or len(key) < 32
            or not signature.isascii() or not hmac.compare_digest(sign(key, f"open:{site}:{post_id}"), signature)):
        raise Http404
    return key


def read_request(site, post_id, key):
    timestamp = str(int(time.time()))
    connection = http.client.HTTPSConnection(HOSTS[site], timeout=7)
    try:
        connection.request("POST", "/wp-json/rental-inquiry/v1/read",
                           body=json.dumps({"site": site, "id": post_id}), headers={
                               "Content-Type": "application/json",
                               "X-Rental-Time": timestamp,
                               "X-Rental-Signature": sign(key, f"read:{site}:{post_id}:{timestamp}"),
                           })
        response = connection.getresponse()
        if response.status != 200:
            return None
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("id") != post_id:
            return None
        text = data.get("text")
        if isinstance(text, str) and f"מספר פנייה: {site.upper()}-" in text[:90]:
            return text
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        pass
    finally:
        connection.close()
    return None

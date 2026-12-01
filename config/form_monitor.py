import json
import time

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from quotes.form_monitor import FAILURE_CODES, load_config, record, valid_signature


@csrf_exempt
@require_POST
def event(request):
    if len(request.body) > 2048:
        return JsonResponse({'ok':False}, status=400)
    config = load_config()
    try:
        payload = json.loads(request.body)
        target = next(item for item in config.get('targets', []) if item['site'] == payload['site'])
        if not valid_signature(target['key'], request.headers.get('X-Rental-Time', ''), request.body,
                               request.headers.get('X-Rental-Signature', ''), time.time()):
            return JsonResponse({'ok':False}, status=403)
        if payload['code'] not in FAILURE_CODES or not isinstance(payload.get('id'), str) or len(payload['id']) > 64:
            raise ValueError
    except (ValueError, KeyError, TypeError, StopIteration):
        return JsonResponse({'ok':False}, status=403)
    record(config, target['site'], ok=False, code=payload['code'], event_id=payload['id'])
    return JsonResponse({'ok':True})

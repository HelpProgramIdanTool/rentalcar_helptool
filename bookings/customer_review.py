"""An operator can review and send a customer's saved request from one page."""
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from config.email_addresses import parse_email_addresses
from quotes import customer_booking as customer_flow
from quotes.models import CustomerBookingLink, Quote
from .attention import attention_customer_requests, visible_customer_requests, review_option_id
from .message_content import booking_price_error
from .models import Booking
from .quote_conversion import create_draft, fingerprint, preview_draft, review_snapshot
from .supplier_delivery import reserve_supplier_delivery
from .supplier_format import render_supplier_booking


SEND_SALT = 'operator-customer-review'


def _letter(booking, *, extras=None, drivers=None):
    recipients = parse_email_addresses(booking.supplier.booking_email)
    if not recipients:
        raise forms.ValidationError(_('Укажите email для новых заказов в настройках поставщика.'))
    body = render_supplier_booking(booking, extras=extras, drivers=drivers)
    error = booking_price_error(booking, extras=extras, drivers=drivers, body=body)
    if error:
        raise forms.ValidationError(error)
    reference = booking.source_quote_snapshot['quote_number']
    return {
        'recipient': '; '.join(recipients),
        'subject': f'Car rental booking request {reference} - {booking.customer_name_snapshot}',
        'body': body,
    }


def _prepare(link, option, form):
    if option is None:
        raise forms.ValidationError(_('Выбранный вариант больше недоступен. Откройте оферту и проверьте условия.'))
    reason = customer_flow.blocking_reason(link, option, operator_review=True)
    if reason in ('changed', 'expired', 'unavailable'):
        reasons = {
            'changed': _('Условия оферты изменились. Сверьте заявку с актуальной офертой.'),
            'expired': _('Срок оферты истёк или время получения машины прошло. Проверьте даты и цену.'),
            'unavailable': _('Эту версию оферты или выбранный вариант нужно проверить вручную.'),
        }
        raise forms.ValidationError(reasons[reason])
    if reason:
        raise forms.ValidationError(_('Для условий этой аренды требуется обычное оформление заказа.'))
    data, result = customer_flow.validated_calculation(option, form.cleaned_data, require_offer_price=False)
    if not customer_flow.matches_offer_price(option, result):
        raise forms.ValidationError(
            _('Цена или депозит изменились. Итог в оферте %(quoted)s %(quoted_currency)s, сейчас %(current)s %(currency)s. '
              'Депозит в оферте %(deposit)s %(deposit_currency)s, сейчас %(new_deposit)s %(new_deposit_currency)s.'),
            params={
                'quoted': option.total_price_gross, 'quoted_currency': option.currency,
                'current': result['total'], 'currency': result['currency'],
                'deposit': option.deposit_amount, 'deposit_currency': option.deposit_currency,
                'new_deposit': result['deposit_amount'], 'new_deposit_currency': result.get('deposit_currency', ''),
            },
        )
    snapshot = review_snapshot(option, data, result)
    booking, extras, drivers = preview_draft(option, data, result, snapshot)
    letter = _letter(booking, extras=extras, drivers=drivers)
    return data, result, snapshot, letter


def _review_page(request, link, cfg):
    quote = link.quote
    option = quote.options.filter(pk=review_option_id(link), is_included=True).select_related(
        'supplier', 'vehicle_group__supplier').first()
    labels = (cfg.wording.get('English') or cfg.wording.get(quote.language)) if cfg else None
    dismissed = link.state == CustomerBookingLink.DISMISSED
    context = {'link': link, 'quote': quote, 'option': option, 'labels': labels, 'active_menu': 'attention',
               'dismissed': dismissed}
    if labels:
        location_labels = labels.get('locations', {})
        context.update(pickup_service=location_labels.get(quote.pickup_service, quote.pickup_service),
                       return_service=location_labels.get(quote.return_service, quote.return_service))
    if dismissed:
        return context, None
    if not labels:
        context['error'] = _('Проверьте настройки клиентских заявок.')
        return context, None
    if Booking.all_objects.filter(source_quote=quote).exists():
        context['error'] = _('По этой оферте уже есть заказ. Проверьте карточку в списке заказов.')
        return context, None
    if option is None:
        # A revised offer may no longer contain the customer's original selection.
        context['error'] = _('Выбранный вариант больше недоступен. Откройте оферту и проверьте условия.')
        context['form'] = customer_flow.DetailsForm(link.draft_data, quote=quote, labels=labels, operator_review=True)
        return context, None
    form = customer_flow.DetailsForm(request.POST if request.method == 'POST' else link.draft_data,
                                   quote=quote, labels=labels, operator_review=True,
                                   **customer_flow.website_booking_form_options(option, quote))
    context['form'] = form
    if not form.is_valid():
        return context, None
    try:
        prepared = _prepare(link, option, form)
    except forms.ValidationError as error:
        errors = {
            'driver_review': _('Проверьте возраст и стаж водителей по условиям поставщика.'),
            'seat_review': _('Проверьте заполнение данных для каждого детского кресла.'),
            'calculation_review': _('Не удалось подтвердить тариф или услуги. Проверьте расчёт в обычном оформлении.'),
        }
        form.add_error(None, errors.get(getattr(error, 'code', None), error))
        return context, None
    _data, _result, snapshot, letter = prepared
    stamp = {
        'request': str(link.pk), 'user': request.user.pk,
        'fingerprint': fingerprint({'snapshot': snapshot, 'letter': letter, 'baseline': link.baseline}),
        'queue_revision': link.draft_data.get('_queue_revision'),
    }
    mail_ready = getattr(settings, 'WORK_MAIL_MODE', 'live') == 'live' and not any(
        word in settings.MAILERS['default']['BACKEND'] for word in ('console', 'dummy')
    )
    context.update(letter=letter, price_rows=customer_flow.saved_price_rows(option, labels),
                   send_token=signing.dumps(stamp, salt=SEND_SALT) if mail_ready else '')
    if not mail_ready:
        context['error'] = _('Рабочая отправка писем отключена. Проверьте настройки почты.')
        return context, None
    return context, prepared


def _signed_preview_matches(request, context):
    try:
        previous = signing.loads(request.POST.get('send_token', ''), salt=SEND_SALT, max_age=3600)
        current = signing.loads(context['send_token'], salt=SEND_SALT)
    except signing.BadSignature:
        return False
    return previous == current


def _save_reviewed_booking(link, option, prepared, user):
    data, result, snapshot, letter = prepared
    snapshot = {**snapshot, 'conversion_nonce': str(link.pk), 'owner_review': True}
    note = link.draft_data.get('review_message', '')
    if note:
        snapshot['owner_review_note'] = note
    with transaction.atomic():
        booking = create_draft(option, data, result, snapshot, user)
        if _letter(booking) != letter:
            raise forms.ValidationError(_('Письмо изменилось при сохранении. Проверьте расчёт и предпросмотр.'))
        delivery, blocked = reserve_supplier_delivery(booking, user, str(link.pk), letter)
        if blocked:
            raise forms.ValidationError(_('Отправка этой заявки уже зарегистрирована. Проверьте историю.'))
        link.booking, link.state, link.draft_data = booking, 'SENDING', {}
        link.save(update_fields=['booking', 'state', 'draft_data'])
        quote = link.quote
        quote.status = Quote.Status.ACCEPTED
        quote.save(update_fields=['status', 'updated_at'])
    return booking, delivery


def _show_review(request, context):
    from .customer_flags import customer_flags
    context['customer_flags'] = customer_flags(request.user, context['quote'].customer)
    return render(request, 'bookings/customer_review.html', context)


@transaction.atomic
def _update_review_queue(request, link, action):
    Quote.objects.select_for_update().get(pk=link.quote_id)
    link = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
    if link.booking_id:
        return redirect('quotes:booking_detail', pk=link.booking_id)
    if link.state not in CustomerBookingLink.REVIEW_STATES:
        raise Http404
    if action == 'restore':
        state = CustomerBookingLink.OWNER_REVIEW
        feedback = _('Заявка возвращена в очередь.')
        if link.state != state and not attention_customer_requests(request.user, dismissed=True).filter(pk=link.pk).exists():
            messages.error(request, _('По этой оферте уже есть более новая заявка или оформленный заказ.'))
            return redirect('quotes:attention_queue')
    else:
        state = CustomerBookingLink.DISMISSED
        feedback = _('Заявка убрана из очереди.')
    if link.state != state:
        link.state = state
        link.draft_data['_queue_revision'] = timezone.now().isoformat()
        link.save(update_fields=['state', 'draft_data'])
        messages.success(request, feedback)
    return redirect('quotes:attention_queue')


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def customer_review(request, pk):
    link = get_object_or_404(visible_customer_requests(request.user).select_related('quote__customer'), pk=pk)
    if link.booking_id:
        return redirect('quotes:booking_detail', pk=link.booking_id)
    if link.state not in CustomerBookingLink.REVIEW_STATES:
        raise Http404
    action = request.POST.get('action') if request.method == 'POST' else None
    if action in ('dismiss', 'restore'):
        return _update_review_queue(request, link, action)
    cfg = customer_flow.config()
    if action != 'send':
        context, _prepared = _review_page(request, link, cfg)
        return _show_review(request, context)
    with transaction.atomic():
        # Match the lock order shared by the public form and manual conversion.
        quote = Quote.objects.select_for_update().get(pk=link.quote_id)
        link = CustomerBookingLink.objects.select_for_update().get(pk=link.pk)
        link.quote = quote
        if link.booking_id:
            return redirect('quotes:booking_detail', pk=link.booking_id)
        if link.state == CustomerBookingLink.DISMISSED:
            return redirect('quotes:customer_review', pk=link.pk)
        if link.state != CustomerBookingLink.OWNER_REVIEW:
            raise Http404
        list(quote.options.select_for_update().values_list('pk', flat=True))
        list(quote.document_blocks.select_for_update().values_list('pk', flat=True))
        context, prepared = _review_page(request, link, cfg)
        if not prepared:
            return _show_review(request, context)
        if not _signed_preview_matches(request, context):
            context['error'] = _('Данные или письмо изменились. Проверьте новый предпросмотр перед отправкой.')
            return _show_review(request, context)
        try:
            booking, delivery = _save_reviewed_booking(link, context['option'], prepared, request.user)
        except forms.ValidationError as error:
            context['form'].add_error(None, error)
            return _show_review(request, context)
    # The order and delivery reservation are durable before the email is attempted.
    customer_flow.send_reserved(booking, delivery, cfg, operator_review=True)
    if delivery.status == 'SENT':
        messages.success(request, _('Заявка отправлена поставщику. Ожидается подтверждение.'))
    else:
        messages.error(request, _('Отправка не подтверждена. Проверьте историю письма в карточке заказа.'))
    return redirect('quotes:booking_detail', pk=booking.pk)

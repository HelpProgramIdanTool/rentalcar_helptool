"""Operator review of booking amendments and independently tracked supplier mail."""
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import escape
from django.utils.text import normalize_newlines
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from config.email_addresses import parse_email_addresses
from quotes.forms import offered_vehicle_groups
from quotes.models import Quote
from suppliers.models import VehicleGroup
from .attention import visible_bookings
from .manual import ManualBookingForm, clone_initial
from .message_content import booking_price_error
from .supplier_format import render_supplier_booking, new_booking_html
from .models import Booking, BookingAmendment, BookingHistoryEvent, SupplierEmailDelivery
from .quote_conversion import calculate, create_draft, fingerprint, review_snapshot
from .tariff_protection import protected_booking_tariff


SUPPLIER_NOTE_LIMIT = 4000
EDITABLE_MESSAGE_STATES = ('DRAFT', 'FAILED')


def amendment_vehicle_groups(booking, price_list_id):
    offered = offered_vehicle_groups(price_list_id=price_list_id)
    return VehicleGroup.objects.filter(
        Q(pk__in=offered.values('pk')) | Q(pk=booking.vehicle_group_id),
        supplier_id=booking.supplier_id,
    ).select_related('supplier').order_by('display_order', 'group_name', 'pk')


class AmendmentForm(ManualBookingForm):
    def __init__(self, *args, **kwargs):
        booking = kwargs.pop('booking', None)
        super().__init__(*args, **kwargs)
        self.fields.pop('entry_token')
        self.fields.pop('existing_customer')
        if booking:
            # Keep the order's existing choices visible even after a catalogue
            # entry is retired. Other inactive entries remain unavailable.
            for name, current_id in (('supplier', booking.supplier_id),
                                     ('vehicle_group', booking.vehicle_group_id)):
                field = self.fields[name]
                field.queryset = field.queryset.model.objects.filter(
                    Q(pk__in=field.queryset.values('pk')) | Q(pk=current_id))
            try:
                price_list_id = protected_booking_tariff(booking, booking.supplier)
            except forms.ValidationError:
                price_list_id = None  # The price check reports this for the selected supplier.
            if price_list_id:
                field = self.fields['vehicle_group']
                protected_groups = amendment_vehicle_groups(booking, price_list_id)
                field.queryset = VehicleGroup.objects.filter(
                    Q(pk__in=field.queryset.values('pk')) | Q(pk__in=protected_groups.values('pk'))
                )


def current_snapshot(booking):
    """Keep the full original booking and related evidence before replacing inputs."""
    from django.core.serializers.json import DjangoJSONEncoder
    import json
    return json.loads(json.dumps({
        'fields': {f.attname: getattr(booking, f.attname) for f in booking._meta.concrete_fields},
        'drivers': list(booking.drivers.values()),
        'extras': list(booking.extras.values()),
    }, cls=DjangoJSONEncoder))


def initial_data(booking):
    initial = clone_initial(booking)
    initial['customer_name'] = booking.customer_name_snapshot
    for index, driver in enumerate(booking.drivers.all(), 1):
        initial[f'driver_{index}_name'] = f'{driver.first_name} {driver.last_name}'.strip()
        initial[f'driver_{index}_young'] = driver.young_driver_status or (
            driver.age_at_pickup is not None and driver.license_months_at_pickup is not None
            and (driver.age_at_pickup < 24 or driver.license_months_at_pickup < 12))
    if not booking.drivers.exists():
        initial['driver_1_name'] = booking.customer_name_snapshot
    return initial


def pending_amendment(booking):
    return next((amendment for amendment in booking.amendments.order_by('-pk')
                 if any(item['status'] not in ('SENT', 'MANUAL') for item in amendment.messages)), None)


def calculate_amendment(booking, data):
    quote = Quote(quote_number=booking.booking_number, sub_agent=booking.sub_agent)
    try:
        quote.protected_price_list_id = protected_booking_tariff(booking, data['vehicle_group'].supplier)
    except forms.ValidationError:
        if data.get('agreed_total_gross') is None:
            raise
    option = SimpleNamespace(
        pk=None, quote=quote, total_price_gross=booking.total_price_gross,
        supplier_id=booking.supplier_id, currency=booking.currency,
    )
    result = calculate(option, data)
    if result['deposit_amount'] is None:
        raise forms.ValidationError('Не указан депозит выбранной группы. Заполните его в справочнике перед изменением заказа.')
    return option, result


def order_body(booking, *, kind='UPDATE'):
    return render_supplier_booking(booking,kind=kind)


def message(kind, recipient, subject, body, previous=''):
    import difflib
    old_lines = previous.splitlines()
    new_lines = body.splitlines()
    same = set()
    for block in difflib.SequenceMatcher(None, old_lines, new_lines).get_matching_blocks():
        same.update(range(block.b, block.b + block.size))
    html = '<div style="font-family:Arial;white-space:pre-wrap">'
    for index, line in enumerate(new_lines):
        text = escape(line)
        if kind == 'UPDATE' and index not in same:
            text = f'<strong style="color:#155eef"><u>{text}</u></strong>'
        html += str(text) + '<br>'
    html += '</div>'
    return dict(kind=kind, recipient=recipient, subject=subject[:250], body=body,
                html=html, status='DRAFT', token=str(uuid4()))


def amendment_email_content(item):
    note = item.get('supplier_note') if item['kind'] == 'UPDATE' else ''
    if not note:
        return item['body'], item['html']
    note_html = render_to_string('bookings/amendment_supplier_note.html', {'note': note})
    return f'{note}\n\n{item["body"]}', note_html + item['html']


@transaction.atomic
def prepare_amendment(booking, data, result, snapshot, user, pending=None):
    if pending:
        pending = BookingAmendment.objects.select_for_update().get(pk=pending.pk)
        if any(item['status'] != 'DRAFT' for item in pending.messages):
            raise forms.ValidationError('Письмо уже обрабатывается. Проверьте его состояние перед новым расчётом.')
        if any(item.get('edited') for item in pending.messages):
            raise forms.ValidationError('Письмо отредактировано вручную. Сначала явно сбросьте правки на экране письма, затем пересчитайте заказ.')
    from suppliers.models import Supplier
    before = pending.before if pending else current_snapshot(booking)
    old_supplier = Supplier.objects.get(pk=before['fields']['supplier_id'])
    old_number = before['fields']['supplier_booking_number']
    old_body = before.get('supplier_body') or order_body(booking)
    before = {**before, 'supplier_body': old_body}
    switched = old_supplier.pk != result['supplier'].pk
    if switched and not old_number:
        raise forms.ValidationError('Перед сменой фирмы укажите номер старого заказа поставщика для письма отмены.')
    if not switched and not old_number:
        raise forms.ValidationError('Для UPDATE укажите номер заказа поставщика в карточке заказа.')
    snapshot = {**booking.source_quote_snapshot, **snapshot}
    option = SimpleNamespace(quote=SimpleNamespace(customer=booking.customer, pk=None, quote_number=booking.booking_number))
    create_draft(option, data, result, snapshot, user, existing=booking)
    updates = {name: data.get(name, '') for name in ('hotel_name', 'return_hotel_name')}
    if switched:
        updates.update(supplier_booking_number='', status=Booking.Status.DRAFT)
    else:
        updates.update(supplier_booking_number=old_number, status=before['fields']['status'])
    Booking.objects.filter(pk=booking.pk).update(**updates)
    booking.refresh_from_db()
    if booking.total_price_gross != result['total'] or booking.currency != result['currency']:
        raise forms.ValidationError('Сохранённая сумма не совпадает с подтверждённым расчётом. Изменение не сохранено.')
    price_error = booking_price_error(booking)
    if price_error:
        raise forms.ValidationError(price_error)
    new_body = order_body(booking,kind='NEW' if switched else 'UPDATE')
    if switched:
        mails = [message('CANCEL', old_supplier.changes_email or old_supplier.booking_email,
                    f'CANCEL ORDER {old_number}',
                    f'Please cancel reservation {old_number} and confirm cancellation.\n\n{old_body}'),
                 message('NEW', booking.supplier.booking_email,
                    f'NEW ORDER - {booking.customer_name_snapshot}', new_body)]
        structured = new_booking_html(booking,'NEW',new_body)
        if structured:
            mails[-1]['html'] = structured
    else:
        body = f'Please update reservation {old_number} and send an updated voucher.\n\n{new_body}'
        mails = [message('UPDATE', booking.supplier.changes_email or booking.supplier.booking_email,
                         f'UPDATE ORDER {old_number}', body, old_body)]
        if pending:
            note = next((item.get('supplier_note') for item in pending.messages if item['kind'] == 'UPDATE'), None)
            if note:
                mails[0]['supplier_note'] = note
    if pending:
        pending.after = current_snapshot(booking)
        pending.messages = mails
        pending.save(update_fields=['after', 'messages'])
        amendment = pending
    else:
        amendment = BookingAmendment.objects.create(booking=booking, before=before,
            after=current_snapshot(booking), messages=mails, created_by=user)
    booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,
        'Booking amendment prepared; supplier messages not sent',
        changes={'amendment_id': amendment.pk, 'supplier_changed': switched, 'operator_user_id': user.pk})
    return amendment


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_booking(request, pk):
    booking = get_object_or_404(visible_bookings(request.user).select_for_update(), pk=pk)
    pending = pending_amendment(booking)
    if pending and any(m['status'] != 'DRAFT' for m in pending.messages):
        return redirect('quotes:booking_amendment', pk=pk, amendment_id=pending.pk)
    initial = initial_data(booking)
    if booking.source_quote_snapshot.get('request', {}).get('agreed_total_gross') is not None:
        initial['agreed_total_gross'] = booking.total_price_gross
    form = AmendmentForm(request.POST or None, initial=initial, booking=booking)
    # Ownership is not reassigned while amending a customer's rental.
    for name in ('order_source', 'responsible', 'sub_agent'):
        form.fields[name].disabled = True
    baseline = fingerprint(current_snapshot(booking))
    result = token = None
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        try:
            option, result = calculate_amendment(booking, data)
            snapshot = review_snapshot(option, data, result)
            stamp = {'user': request.user.pk, 'booking': pk, 'baseline': baseline, 'result': fingerprint(snapshot)}
            if request.POST.get('action') == 'create':
                try:
                    previous = signing.loads(request.POST.get('review_token', ''), salt='booking-amendment', max_age=3600)
                except signing.BadSignature:
                    previous = None
                if previous != stamp or request.POST.get('confirm_price') != 'yes':
                    raise forms.ValidationError('Данные, заказ или тариф изменились. Пересчитайте и подтвердите актуальный расчёт.')
                amendment = prepare_amendment(booking, data, result, snapshot, request.user, pending=pending)
                return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment.pk)
            token = signing.dumps(stamp, salt='booking-amendment')
        except forms.ValidationError as error:
            form.add_error(None, error)
    return render(request, 'bookings/from_offer.html', dict(
        form=form, booking=booking, edit_mode=True, manual_entry=True, clone_source=booking,
        result=result, review_token=token, active_menu='orders',
        group_suppliers={str(g.pk): str(g.supplier_id) for g in form.fields['vehicle_group'].queryset},
        delta=result['total']-booking.total_price_gross if result and result['currency']==booking.currency else None))


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def cancel_booking(request, pk):
    booking = get_object_or_404(visible_bookings(request.user), pk=pk)
    if request.method == 'POST':
        with transaction.atomic():
            booking = visible_bookings(request.user).select_for_update().get(pk=pk)
            if booking.status == Booking.Status.CANCELLED:
                messages.info(request, 'Заказ уже отменён.')
                return redirect('quotes:booking_detail', pk=pk)
            pending = next((a for a in booking.amendments.order_by('-pk')
                            if any(m['kind']=='CANCEL_BOOKING' and m['status'] in ('DRAFT','FAILED','SENDING') for m in a.messages)), None)
            if pending:
                return redirect('quotes:booking_amendment', pk=pk, amendment_id=pending.pk)
            number = booking.supplier_booking_number or booking.booking_number
            item = message('CANCEL_BOOKING', booking.supplier.changes_email or booking.supplier.booking_email,
                           f'CANCEL ORDER {number}',
                           f'Please cancel reservation {number}. The customer has requested cancellation.\n\n{order_body(booking)}')
            amendment = BookingAmendment.objects.create(booking=booking, before=current_snapshot(booking),
                after=current_snapshot(booking), messages=[item], created_by=request.user)
        return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment.pk)
    return render(request, 'bookings/cancel.html', {'booking':booking, 'active_menu':'orders'})


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def amendment_messages(request, pk, amendment_id):
    booking = get_object_or_404(visible_bookings(request.user), pk=pk)
    amendment = get_object_or_404(BookingAmendment, pk=amendment_id, booking=booking)
    if request.method == 'POST':
        try:
            index = int(request.POST.get('message_index', '-1'))
        except ValueError:
            raise Http404
        action = request.POST.get('action') or 'send'
        if action not in ('send', 'manual', 'save_text', 'reset_text', 'save_supplier_note'):
            raise Http404
        with transaction.atomic():
            booking = get_object_or_404(visible_bookings(request.user).select_for_update(of=('self',)), pk=pk)
            amendment = BookingAmendment.objects.select_for_update().get(pk=amendment.pk)
            if not 0 <= index < len(amendment.messages):
                raise Http404
            item = deepcopy(amendment.messages[index])
            token = request.POST.get('message_token')
            if token and token != item['token']:
                messages.error(request, _('Письмо изменилось. Проверьте текущий черновик.'))
                return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)

            editable = item['status'] in EDITABLE_MESSAGE_STATES
            if action in ('save_text', 'reset_text', 'save_supplier_note') and not editable:
                messages.error(request, 'Отправленное письмо нельзя редактировать.')
                return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)
            if action == 'save_supplier_note' and item['kind'] != 'UPDATE':
                raise Http404
            if editable and item['kind'] == 'UPDATE' and 'supplier_note' in request.POST:
                field = forms.CharField(required=False, max_length=SUPPLIER_NOTE_LIMIT)
                try:
                    note = field.clean(normalize_newlines(request.POST['supplier_note']))
                except forms.ValidationError as error:
                    messages.error(request, ' '.join(error.messages))
                    return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)
                if note != item.get('supplier_note', ''):
                    item['supplier_note'] = note
                    amendment.messages[index] = item
                    amendment.save(update_fields=['messages'])
            if action == 'save_supplier_note':
                messages.success(request, _('Просьба сохранена в черновике.'))
                return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)

            if action in ('save_text','reset_text'):
                if action == 'reset_text':
                    if request.POST.get('confirm_reset') != 'yes':
                        messages.error(request,'Подтвердите сброс ручных правок.')
                        return redirect('quotes:booking_amendment',pk=pk,amendment_id=amendment_id)
                    body=item.get('generated_body',item['body'])
                    item['edited']=False
                else:
                    body=request.POST.get('body','').strip()
                    if not body or len(body)>50000:
                        messages.error(request,'Введите текст письма, не более 50 000 символов.')
                        return redirect('quotes:booking_amendment',pk=pk,amendment_id=amendment_id)
                    item.setdefault('generated_body',item['body'])
                    item['edited']=True
                item['body']=body
                item['html']=message(item['kind'],item['recipient'],item['subject'],body,
                    amendment.before.get('supplier_body',''))['html']
                structured = new_booking_html(booking,item['kind'],body)
                if structured:
                    item['html'] = structured
                item['edited_by']=request.user.pk
                amendment.messages[index]=item
                amendment.save(update_fields=['messages'])
                messages.success(request,'Текст сохранён. Проверьте его перед отправкой.')
                return redirect('quotes:booking_amendment',pk=pk,amendment_id=amendment_id)
            if item['kind'] in ('NEW','UPDATE'):
                price_error = booking_price_error(booking, body=item.get('body',''))
                if price_error:
                    messages.error(request, price_error)
                    return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)
            retry = item['status'] == 'FAILED' and request.POST.get('confirm_retry') == 'yes'
            if item['status'] != 'DRAFT' and not retry:
                messages.error(request, 'Это письмо уже обработано. Проверьте его состояние; повторная отправка заблокирована.')
                return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)
            manual = action == 'manual'
            try:
                recipients = parse_email_addresses(request.POST.get('recipient', item['recipient']))
                if not recipients and not manual:
                    raise ValueError('Укажите адрес получателя.')
            except (ValueError, forms.ValidationError):
                messages.error(request, 'Укажите корректный адрес получателя.')
                return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)
            confirmed = manual and request.POST.get('supplier_confirmed') == 'yes' and item['kind'] in ('NEW', 'UPDATE')
            contact_method = request.POST.get('contact_method', 'MANUAL') if manual else 'EMAIL'
            if contact_method not in ('MANUAL', 'PHONE', 'EMAIL'):
                raise Http404
            item.update(recipient='; '.join(recipients), status='SENDING')
            if retry:
                item['token'] = str(uuid4())
            amendment.messages[index] = item
            amendment.save(update_fields=['messages'])
            body, html = amendment_email_content(item)
            delivery = SupplierEmailDelivery.objects.create(token=item['token'], booking=booking,
                recipient=item['recipient'], subject=item['subject'], body=body, created_by=request.user)
        error = ''
        try:
            if not manual:
                email = EmailMultiAlternatives(subject=item['subject'], body=body, to=recipients)
                email.attach_alternative(html, 'text/html')
                if email.send() != 1:
                    raise OSError('Mail was not accepted')
        except (OSError, ValueError):
            error = 'Отправка не подтверждена. Проверьте почту перед повторной отправкой.'
        with transaction.atomic():
            booking = Booking.all_objects.select_for_update().get(pk=pk)
            amendment = BookingAmendment.objects.select_for_update().get(pk=amendment.pk)
            amendment.messages[index]['status'] = 'FAILED' if error else ('MANUAL' if manual else 'SENT')
            if not error:
                amendment.messages[index].update(contact_method=contact_method, operator_user_id=request.user.pk,
                    recorded_at=timezone.now().isoformat(), supplier_confirmed=confirmed)
            amendment.save(update_fields=['messages'])
            delivery.status = 'FAILED' if error else ('MANUAL' if manual else 'SENT')
            delivery.sent_at = None if error else timezone.now()
            delivery.save(update_fields=['status', 'sent_at'])
            if not error and item['kind'] == 'CANCEL_BOOKING':
                old_status = booking.status
                Booking.objects.filter(pk=pk).update(status=Booking.Status.CANCELLED, updated_at=timezone.now())
                booking.log_history(BookingHistoryEvent.EventType.CANCELLED,
                    'Cancellation message sent manually' if manual else 'Cancellation message accepted by mail server',
                    old_status=old_status, new_status=Booking.Status.CANCELLED,
                    changes={'amendment_id':amendment.pk,'delivery_id':delivery.pk,'operator_user_id':request.user.pk})
            if not error and item['kind'] in ('NEW', 'UPDATE'):
                new_status = Booking.Status.WAITING_CONFIRMATION if item['kind']=='NEW' else Booking.Status.UPDATE_PENDING
                if confirmed:
                    new_status = Booking.Status.CONFIRMED
                old_status = booking.status
                Booking.objects.filter(pk=pk).update(status=new_status, updated_at=timezone.now())
                booking.log_history(BookingHistoryEvent.EventType.STATUS_CHANGED,
                    'Supplier amendment message sent; waiting for confirmation', old_status=old_status,
                    new_status=new_status, changes={'amendment_id': amendment.pk, 'delivery_id': delivery.pk,
                        'operator_user_id':request.user.pk,'contact_method':contact_method,'supplier_confirmed':confirmed})
            booking.log_history(BookingHistoryEvent.EventType.NOTE, 'Amendment supplier mail result',
                changes={'amendment_id': amendment.pk, 'kind': item['kind'], 'status': delivery.status})
        (messages.error if error else messages.success)(request, error or ('Передача вручную отмечена; письмо не отправлялось.' if manual else 'Письмо передано почтовому серверу.'))
        return redirect('quotes:booking_amendment', pk=pk, amendment_id=amendment_id)
    return render(request, 'bookings/amendment_messages.html', {
        'booking': booking, 'amendment': amendment, 'active_menu': 'orders',
        'supplier_note_limit': SUPPLIER_NOTE_LIMIT,
        'can_revise': all(m['status']=='DRAFT' and m['kind']!='CANCEL_BOOKING' for m in amendment.messages)})

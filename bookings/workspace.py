from django import forms
from uuid import uuid4
from smtplib import SMTPException
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.http import FileResponse
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache

from employees.models import Employee
from config.email_addresses import parse_email_addresses
from .models import Booking, BookingAmendment, BookingHistoryEvent, BookingVoucher, SupplierEmailDelivery
from .message_content import booking_price_error
from .mail_status import mail_panel
from .supplier_format import render_supplier_booking, new_booking_html, has_new_booking_format, supplier_extra_name
from .vehicle_history import booking_vehicle_label


BOOKING_CHANGE = Q(messages__0__kind__in=['UPDATE', 'CANCEL'])  # A supplier switch starts with CANCEL.

RESERVATION_STATUSES = {
    Booking.Status.DRAFT: _("Черновик"),
    Booking.Status.WAITING_CONFIRMATION: _("Ожидает подтверждения"),
    Booking.Status.CONFIRMED: _("Подтверждён"),
    Booking.Status.UPDATE_PENDING: _("Ожидает изменения"),
    Booking.Status.ACTIVE: _("Аренда идёт"),
    Booking.Status.COMPLETED: _("Завершён"),
    Booking.Status.CANCELLED: _("Отменён"),
    Booking.Status.NO_SHOW: _("Неявка"),
    Booking.Status.SETTLED: _("Расчёты закрыты"),
}


class ReservationForm(forms.Form):
    supplier_booking_number = forms.CharField(label=_("Номер резервации поставщика"), max_length=100, required=False)
    status = forms.ChoiceField(label=_("Статус заказа"), choices=RESERVATION_STATUSES)
    flight_number = forms.CharField(label=_("Номер рейса"), max_length=50, required=False)

    pending_statuses = {Booking.Status.DRAFT, Booking.Status.WAITING_CONFIRMATION, Booking.Status.UPDATE_PENDING}

    def __init__(self, *args, booking, **kwargs):
        self.booking = booking
        self.duplicate_booking_ids = []
        super().__init__(*args, **kwargs)
        if booking.status in self.pending_statuses:
            self.fields["supplier_booking_number"].help_text = _(
                "Новый номер автоматически подтверждает заказ, если выбран черновик или ожидающий статус."
            )

    def clean(self):
        data = super().clean()
        number = data.get("supplier_booking_number", "")
        pending = self.pending_statuses
        if (number and number != self.booking.supplier_booking_number.strip()
                and self.booking.status in pending and data.get("status") in pending):
            data["status"] = Booking.Status.CONFIRMED
        if data.get("status") == Booking.Status.CONFIRMED and not number:
            self.add_error("supplier_booking_number", "Для подтверждённого заказа укажите номер резервации.")
        if number:
            self.duplicate_booking_ids = list(Booking.objects.filter(supplier=self.booking.supplier,
                supplier_booking_number__iexact=number).exclude(pk=self.booking.pk).values_list("pk", flat=True))
        if self.duplicate_booking_ids:
            self.add_error("supplier_booking_number", "В нашей базе этот номер поставщика уже записан в другой карточке этой фирмы. Проверьте дубликат.")
        return data


class PrivateDocumentField(forms.FileField):
    def clean(self, data, initial=None):
        uploaded = super().clean(data, initial)
        if not uploaded:
            return uploaded
        if uploaded.size > 10 * 1024 * 1024:
            raise forms.ValidationError("Файл слишком большой. Максимум 10 МБ.")
        extension = uploaded.name.rsplit(".", 1)[-1].lower() if "." in uploaded.name else ""
        signatures = {"pdf": b"%PDF-", "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff", "png": b"\x89PNG\r\n\x1a\n"}
        signature = signatures.get(extension)
        beginning = uploaded.read(8)
        uploaded.seek(0)
        if not signature or not beginning.startswith(signature):
            raise forms.ValidationError("Загрузите PDF, JPG или PNG файл.")
        return uploaded


class VoucherUploadForm(forms.Form):
    file = PrivateDocumentField(label="Ваучер поставщика")


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
@never_cache
def attention_queue(request):
    from .attention import attention_bookings, attention_customer_requests, visible_bookings, open_tasks, review_option_id
    from quotes.models import QuoteOption
    error = ""
    number = ""
    edited_booking_id = None
    edited_booking_number = ""
    conflicts = []
    hidden_conflicts = False
    if request.method == "POST":
        if not request.POST.get("booking_id", "").isdigit():
            from django.http import Http404
            raise Http404
        booking = get_object_or_404(
            attention_bookings(request.user).exclude(status=Booking.Status.DRAFT).select_for_update(of=("self",)),
            pk=request.POST.get("booking_id"),
        )
        old_status = booking.status
        edited_booking_id = booking.pk
        edited_booking_number = booking.booking_number
        number = request.POST.get("supplier_booking_number", "").strip()
        form = ReservationForm({
            "supplier_booking_number": number,
            "flight_number": booking.flight_number,
            "status": Booking.Status.CONFIRMED,
        }, booking=booking)
        upload_form = VoucherUploadForm(request.POST, request.FILES)
        has_upload = bool(request.FILES.get("file"))
        if not form.is_valid():
            error = " ".join(str(e) for errors in form.errors.values() for e in errors)
            conflicts = list(visible_bookings(request.user).filter(pk__in=form.duplicate_booking_ids)
                .select_related("supplier").prefetch_related("drivers").order_by("pk"))
            hidden_conflicts = len(conflicts) < len(form.duplicate_booking_ids)
        elif has_upload and not upload_form.is_valid():
            error = " ".join(str(e) for errors in upload_form.errors.values() for e in errors)
        elif old_status == Booking.Status.UPDATE_PENDING:
            if request.POST.get("verified") != "yes":
                error = "Отметьте, что поставщик подтвердил изменения."
        if not error:
            voucher = None
            if has_upload:
                uploaded = upload_form.cleaned_data["file"]
                voucher = BookingVoucher.objects.create(
                    booking=booking, file=uploaded, original_filename=uploaded.name[:255],
                    uploaded_by_user=request.user,
                )
            Booking.objects.filter(pk=booking.pk).update(
                supplier_booking_number=number, status=Booking.Status.CONFIRMED,
                confirmed_by_user=request.user, updated_at=timezone.now(),
            )
            actor = Employee.objects.filter(login_user=request.user).first()
            booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,
                "Подтверждение в очереди внимания",
                changes={"supplier_booking_number": {"old": booking.supplier_booking_number, "new": number},
                         "operator_user_id": request.user.pk,
                         "voucher_id": voucher.pk if voucher else None,
                         "supplier_changes_confirmed": old_status == Booking.Status.UPDATE_PENDING}, created_by=actor)
            booking.log_history(BookingHistoryEvent.EventType.STATUS_CHANGED,
                "Подтверждено оператором в очереди внимания", old_status=old_status,
                new_status=Booking.Status.CONFIRMED,
                changes={"operator_user_id": request.user.pk}, created_by=actor)
            messages.success(request, "Подтверждение сохранено. Стоимость заказа не изменена.")
            return redirect("quotes:attention_queue")
    bookings = attention_bookings(request.user).select_related('vehicle_group')
    page = Paginator(bookings, 30).get_page(request.GET.get("page"))
    show_dismissed = request.GET.get('requests') == 'removed'
    reviews = attention_customer_requests(request.user, dismissed=show_dismissed).select_related('quote__customer')
    review_page = Paginator(reviews, 20).get_page(
        request.GET.get('requests_page'))
    option_ids = [review_option_id(review) for review in review_page]
    options = QuoteOption.objects.filter(pk__in=[pk for pk in option_ids if isinstance(pk, int)], is_included=True).in_bulk()
    for review in review_page:
        option = options.get(review_option_id(review))
        review.option = option if option and option.quote_id == review.quote_id else None
    for row in page:
        row.vehicle_name, row.vehicle_code = booking_vehicle_label(row)
        row.queue_number = number if row.pk == edited_booking_id else row.supplier_booking_number
    today = timezone.localdate()
    tasks = open_tasks(request.user).select_related('booking')
    return render(request, "bookings/attention.html", {
        "due_tasks": tasks.filter(due__lte=today), "future_tasks": tasks.filter(due__gt=today), "today": today,
        "page_obj": page, 'review_page': review_page, "edited_booking_id": edited_booking_id,
        'show_dismissed': show_dismissed,
        'has_dismissed': show_dismissed or attention_customer_requests(request.user, dismissed=True).exists(),
        "edited_booking_number": edited_booking_number,
        "conflicts": conflicts, "hidden_conflicts": hidden_conflicts,
        "error": error, "active_menu": "attention",
    })


@login_required
@require_http_methods(["POST"])
def upload_voucher(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    form = VoucherUploadForm(request.POST, request.FILES)
    if form.is_valid():
        uploaded = form.cleaned_data["file"]
        voucher = BookingVoucher.objects.create(
            booking=booking, file=uploaded, original_filename=uploaded.name[:255],
            uploaded_by_user=request.user,
        )
        booking.log_history(BookingHistoryEvent.EventType.NOTE, "Supplier voucher uploaded",
            changes={"voucher_id": voucher.pk, "operator_user_id": request.user.pk},
            created_by=Employee.objects.filter(login_user=request.user).first())
        messages.success(request, "Ваучер сохранён.")
    else:
        messages.error(request, " ".join(str(error) for errors in form.errors.values() for error in errors))
    return redirect("quotes:booking_detail", pk=pk)


@login_required
@require_http_methods(["GET"])
@never_cache
def download_voucher(request, pk, voucher_id):
    voucher = get_object_or_404(BookingVoucher, pk=voucher_id, booking_id=pk)
    response = FileResponse(voucher.file.open("rb"), as_attachment=True, filename=voucher.original_filename)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
def booking_list(request):
    archived = request.GET.get("archived") == "1"
    bookings = Booking.all_objects.filter(is_archived=archived).select_related(
        "supplier", "vehicle_group", "salesperson_employee", "sub_agent",
        "created_by_user", "confirmed_by_user",
    )
    query = request.GET.get("q", "").strip()
    if query:
        marked_number = Q()
        if len(query) > 2 and query[:2].isalpha():
            marked_number = Q(
                sub_agent__code_prefix__iexact=query[:2],
                supplier_booking_number__icontains=query[2:],
            )
        bookings = bookings.filter(marked_number | Q(booking_number__icontains=query) |
            Q(supplier_booking_number__icontains=query) | Q(customer_name_snapshot__icontains=query) |
            Q(customer_email_snapshot__icontains=query) | Q(customer_phone_1_snapshot__icontains=query) |
            Q(sub_agent__name__icontains=query) | Q(sub_agent__code_prefix__icontains=query) |
            Q(salesperson_employee__first_name__icontains=query) |
            Q(salesperson_employee__last_name__icontains=query))
    status = request.GET.get("status", "")
    if status:
        bookings = bookings.filter(status=status)
    supplier = request.GET.get("supplier", "")
    if supplier.isdigit():
        bookings = bookings.filter(supplier_id=supplier)
    from suppliers.models import Supplier
    from .customer_flags import mark_customer_history
    page = Paginator(bookings.order_by("-created_at", "-pk"), 30).get_page(request.GET.get("page"))
    mark_customer_history(request.user, page)
    changes = dict(BookingAmendment.objects.filter(BOOKING_CHANGE, booking_id__in=[b.pk for b in page])
                   .values_list('booking_id').annotate(total=Count('pk')))
    for booking in page:
        booking.change_count = changes.get(booking.pk, 0)
    return render(request, "bookings/list.html", {
        "page_obj": page,
        "q": query, "status": status, "supplier_id": supplier, "suppliers": Supplier.objects.all(),
        "statuses": Booking.Status.choices, "active_menu": "orders",
        "archived": archived,
    })


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def booking_detail(request, pk):
    if Booking.all_objects.filter(pk=pk, is_archived=True).exists():
        return redirect("quotes:archive_booking", pk=pk)
    # PostgreSQL cannot lock the nullable side of the vehicle/quote outer joins.
    booking = get_object_or_404(Booking.objects.select_for_update(of=("self",)).select_related("supplier", "vehicle_group", "source_quote"), pk=pk)
    from .followups import task_panel
    from .customer_flags import customer_flags
    panel = task_panel(request, booking)
    if not isinstance(panel, dict):
        return panel
    editing_task = 'task_action' in request.POST
    form = ReservationForm(None if editing_task else request.POST or None, booking=booking, initial={
        "supplier_booking_number": booking.supplier_booking_number, "status": booking.status,
        "flight_number": booking.flight_number,
    })
    if request.method == "POST" and not editing_task and form.is_valid():
        changes = {field: {"old": getattr(booking, field), "new": value}
                   for field, value in form.cleaned_data.items() if getattr(booking, field) != value}
        if changes:
            # Recording confirmation must never trigger a fresh price calculation.
            updates = {**form.cleaned_data, "updated_at": timezone.now()}
            if booking.status != Booking.Status.CONFIRMED and form.cleaned_data["status"] == Booking.Status.CONFIRMED:
                updates["confirmed_by_user"] = request.user
            Booking.objects.filter(pk=booking.pk).update(**updates)
            booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,
                "Reservation number/status updated", changes={**changes, "operator_user_id": request.user.pk},
                created_by=Employee.objects.filter(login_user=request.user).first())
            if "status" in changes:
                booking.log_history(
                    BookingHistoryEvent.EventType.STATUS_CHANGED,
                    "Status changed on booking page",
                    old_status=changes["status"]["old"], new_status=changes["status"]["new"],
                    changes={"operator_user_id": request.user.pk},
                    created_by=Employee.objects.filter(login_user=request.user).first(),
                )
        return redirect("quotes:booking_detail", pk=booking.pk)
    status_events = list(booking.history_events.filter(
        event_type=BookingHistoryEvent.EventType.STATUS_CHANGED,
    ).select_related("created_by"))
    user_ids = {event.changes.get("operator_user_id") for event in status_events if event.changes.get("operator_user_id")}
    users = get_user_model().objects.in_bulk(user_ids)
    status_history = []
    for event in status_events:
        user = users.get(event.changes.get("operator_user_id"))
        status_history.append({
            "at": event.created_at,
            "old": RESERVATION_STATUSES.get(event.old_status, event.old_status),
            "new": RESERVATION_STATUSES.get(event.new_status, event.new_status),
            "actor": (
                str(event.created_by) if event.created_by else
                (user.get_full_name() or user.username) if user else "—"
            ),
        })
    vehicle_name, vehicle_code = booking_vehicle_label(booking)
    deposit_amount = booking.source_quote_snapshot.get("deposit")
    return render(request, "bookings/detail.html", {
        "mail_panel": mail_panel(request.user, booking),
        **panel,
        "customer_flags": customer_flags(request.user, booking.customer, exclude=booking.pk),
        "change_count": booking.amendments.filter(BOOKING_CHANGE).count(),
        "booking": booking, "reservation_form": form,
        "reservation_status": RESERVATION_STATUSES.get(booking.status, booking.get_status_display()),
        "vehicle_name": vehicle_name, "vehicle_code": vehicle_code,
        "deposit_amount": None if deposit_amount in (None, "", "None") else deposit_amount,
        "voucher_change_count": booking.history_events.filter(
            event_type=BookingHistoryEvent.EventType.STATUS_CHANGED,
            old_status=Booking.Status.UPDATE_PENDING,
            new_status=Booking.Status.CONFIRMED,
        ).count(),
        "status_history": status_history, "active_menu": "orders",
    })


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def archive_booking(request, pk):
    booking = get_object_or_404(Booking.all_objects.select_for_update(), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        if request.POST.get("confirm") != "yes" or action not in {"hide", "restore"}:
            return render(request, "bookings/archive.html", {"booking": booking,
                "error": "Подтвердите выбранное действие.", "active_menu": "orders"}, status=400)
        archived = action == "hide"
        if booking.is_archived != archived:
            Booking.all_objects.filter(pk=pk).update(is_archived=archived, updated_at=timezone.now())
            booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,
                "Ошибочный заказ скрыт" if archived else "Заказ восстановлен",
                changes={"is_archived": {"old": booking.is_archived, "new": archived},
                         "operator_user_id": request.user.pk})
        messages.success(request, "Заказ скрыт. Его можно восстановить в разделе «Скрытые заказы»."
                         if archived else "Заказ восстановлен.")
        return redirect("quotes:booking_list" if archived else "quotes:booking_detail",
                        **({} if archived else {"pk": pk}))
    return render(request, "bookings/archive.html", {"booking": booking, "active_menu": "orders"})


class SupplierMessageForm(forms.Form):
    recipient = forms.CharField(required=False, max_length=1000)
    subject = forms.CharField(max_length=250)
    body = forms.CharField()

    def clean_recipient(self):
        return "; ".join(parse_email_addresses(self.cleaned_data["recipient"]))


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def supplier_message(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("supplier", "vehicle_group"), pk=pk)
    change_mode = (request.GET.get("change") == "1" or request.POST.get("change_mode") == "1")
    draft_description = "Supplier change draft saved" if change_mode else "Supplier message draft saved"
    extras = list(booking.extras.all())
    from quotes.localization import presentation_for, translate_text
    english = presentation_for("English")
    extra_translations = {}
    for item in extras:
        original = item.supplier_visible_name
        item.supplier_visible_name = supplier_extra_name(item, english)
        if original != item.supplier_visible_name:
            extra_translations[original] = item.supplier_visible_name
    names = " // ".join(f"{driver.first_name} {driver.last_name}".strip() for driver in booking.drivers.all())
    driver_label = names or booking.customer_name_snapshot or "[driver names]"
    subject = (f"Change request {booking.supplier_booking_number} - {driver_label}" if change_mode
               else f"Car rental booking request - {driver_label}")
    draft = booking.history_events.filter(description=draft_description).order_by("-pk").first()
    generated_body = ''
    format_error = ''
    if not draft:
        try:
            generated_body = render_supplier_booking(booking,kind='UPDATE' if change_mode else 'NEW',
                extras=extras,driver_fallback='[driver names]')
        except forms.ValidationError as error:
            format_error = ' '.join(error.messages)
    initial = draft.changes["message"] if draft else {
        "recipient": (booking.supplier.changes_email or booking.supplier.booking_email) if change_mode else booking.supplier.booking_email,
        "subject": subject,
        "body": ((f"Please update existing reservation {booking.supplier_booking_number}.\nPlease confirm the changes and send an updated voucher.\n\n" if change_mode else "") + generated_body),
    }
    if draft:
        initial = dict(initial)
        old_subject = (f"Change request {booking.supplier_booking_number} / {booking.booking_number}" if change_mode
                       else f"Car rental booking request {booking.booking_number}")
        if initial.get("subject") == old_subject:
            initial["subject"] = subject
        # Refresh known service labels without replacing an operator's custom draft.
        body = initial.get("body", "")
        for original, translated in extra_translations.items():
            body = body.replace(original + " x ", translated + " x ")
        initial["body"] = body
    structured_new = has_new_booking_format(booking,'UPDATE' if change_mode else 'NEW')
    if request.method == 'POST' and request.POST.get('action') == 'load_supplier_format':
        if not structured_new or request.POST.get('confirm_format_reset') != 'yes':
            messages.error(request,'Подтвердите замену черновика форматом поставщика.')
        else:
            try:
                refreshed = {**initial,'body':render_supplier_booking(booking,kind='NEW',extras=extras)}
                booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,draft_description,
                    changes={'message':refreshed,'operator_user_id':request.user.pk,'loaded_supplier_format':True},
                    created_by=Employee.objects.filter(login_user=request.user).first())
                messages.success(request,'Черновик собран по формату поставщика. Проверьте его; письмо не отправлено.')
            except forms.ValidationError as error:
                messages.error(request,' '.join(error.messages))
        return redirect('quotes:supplier_message',pk=booking.pk)
    form = SupplierMessageForm(request.POST or None, initial=initial)
    if format_error and request.method == 'POST':
        form.add_error(None,format_error)
    send_token = signing.dumps({"booking": booking.pk, "user": request.user.pk, "token": str(uuid4())}, salt="supplier-send")
    if request.method == "POST" and request.POST.get("action") in ("send", "mark_manual"):
        form.fields["recipient"].required = True
        from quotes.models import CustomerBookingLink
        customer_request = CustomerBookingLink.objects.filter(booking=booking).first()
        if not change_mode and customer_request:
            if customer_request.state == 'SENDING':
                form.add_error(None, 'Клиентская отправка уже выполняется или её результат ещё не подтверждён. Проверьте почту перед дальнейшими действиями.')
            elif customer_request.state in ('SENT', 'REVIEW') and request.POST.get('confirm_resend') != 'yes':
                form.add_error(None, 'Заказ уже отправлялся из клиентской оферты. Для намеренной повторной отправки проверьте почту и отметьте подтверждение повтора.')
        price_error = booking_price_error(booking, extras=extras, body=form['body'].value() or '')
        if price_error:
            form.add_error(None, price_error)
        if change_mode and (not booking.supplier_booking_number or booking.status not in (Booking.Status.CONFIRMED, Booking.Status.UPDATE_PENDING)):
            form.add_error(None, "Изменение можно отправить после подтверждения заказа и внесения номера поставщика.")
        if form.is_valid():
            try:
                send_data = signing.loads(request.POST.get("send_token", ""), salt="supplier-send", max_age=3600)
                if send_data["booking"] != booking.pk or send_data["user"] != request.user.pk:
                    raise signing.BadSignature()
            except (signing.BadSignature, KeyError):
                form.add_error(None, "Страница устарела. Откройте письмо заново перед отправкой.")
            else:
                from .supplier_delivery import reserve_supplier_delivery
                delivery, blocked = reserve_supplier_delivery(
                    booking, request.user, send_data['token'], form.cleaned_data,
                    allow_resend=request.POST.get('confirm_resend') == 'yes')
                if blocked:
                    form.add_error(None, "Это письмо уже передавалось поставщику или отправляется сейчас. Проверьте историю ниже. Для намеренной повторной отправки отметьте подтверждение; повторное письмо сейчас не отправлено.")
                else:
                    booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,
                        draft_description, changes={"message": form.cleaned_data, "operator_user_id": request.user.pk},
                        created_by=Employee.objects.filter(login_user=request.user).first())
                    try:
                        email = EmailMultiAlternatives(subject=delivery.subject,body=delivery.body,to=parse_email_addresses(delivery.recipient))
                        structured = new_booking_html(booking,'UPDATE' if change_mode else 'NEW',delivery.body)
                        if structured:
                            email.attach_alternative(structured,'text/html')
                        count = 1 if request.POST.get('action') == 'mark_manual' else email.send()
                        if count != 1:
                            raise SMTPException("Message not accepted")
                    except (SMTPException, OSError, ValueError) as error:
                        delivery.status = "FAILED"
                        delivery.save(update_fields=["status"])
                        from config.work_mail import WorkMailBlocked
                        form.add_error(None, str(error) if isinstance(error, WorkMailBlocked) else "Отправка не подтверждена. Текст сохранён в истории. Проверьте почту перед повторной отправкой.")
                    else:
                        with transaction.atomic():
                            delivery.status = "MANUAL" if request.POST.get("action") == "mark_manual" else "SENT"
                            delivery.sent_at = timezone.now()
                            delivery.save(update_fields=["status", "sent_at"])
                            old_status = Booking.Status.CONFIRMED if change_mode else Booking.Status.DRAFT
                            new_status = Booking.Status.UPDATE_PENDING if change_mode else Booking.Status.WAITING_CONFIRMATION
                            status_changed = Booking.objects.filter(pk=booking.pk, status=old_status).update(
                                status=new_status, updated_at=timezone.now())
                            if status_changed:
                                booking.log_history(
                                    BookingHistoryEvent.EventType.STATUS_CHANGED,
                                    "Supplier request sent; waiting for confirmation",
                                    old_status=old_status,
                                    new_status=new_status,
                                    changes={"operator_user_id": request.user.pk},
                                    created_by=Employee.objects.filter(login_user=request.user).first(),
                                )
                            booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED, "Supplier message recorded",
                                changes={"delivery_id": delivery.pk, "recipient": delivery.recipient, "operator_user_id": request.user.pk, "method": delivery.status},
                                created_by=Employee.objects.filter(login_user=request.user).first())
                            if not change_mode and (status_changed or booking.status == Booking.Status.WAITING_CONFIRMATION):
                                if customer_request:
                                    CustomerBookingLink.objects.filter(pk=customer_request.pk).update(state='SENT')
                                # A later resend of an existing request must not act as the initial transmission.
                                if not booking.supplier_deliveries.filter(status__in=('SENT', 'MANUAL')).exclude(pk=delivery.pk).exists():
                                    from quotes.customer_booking import config
                                    from .customer_submission_email import send_submission_receipt
                                    cfg = config()
                                    transaction.on_commit(lambda: send_submission_receipt(booking, delivery, cfg), robust=True)
                        messages.success(request, "Письмо передано почтовому серверу для отправки поставщику.")
                        return redirect(("quotes:booking_detail" if change_mode else "quotes:supplier_message"), pk=booking.pk)
    if request.method == "POST" and request.POST.get("action") in (None, "save") and form.is_valid():
        booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,
            draft_description, changes={"message": form.cleaned_data, "operator_user_id": request.user.pk},
            created_by=Employee.objects.filter(login_user=request.user).first())
        return redirect(reverse("quotes:supplier_message", args=[booking.pk]) + ("?change=1" if change_mode else ""))
    return render(request, "bookings/supplier_message.html", {
        "mail_panel": mail_panel(request.user, booking),
        "booking": booking, "active_menu": "orders",
        "form": form,
        "recipient": form["recipient"].value(), "subject": form["subject"].value(), "body": form["body"].value(),
        "draft_saved": bool(draft),
        "format_error": format_error,
        "structured_new": structured_new,
        "change_mode": change_mode,
        "send_token": send_token, "deliveries": booking.supplier_deliveries.order_by("-created_at")[:10],
    })

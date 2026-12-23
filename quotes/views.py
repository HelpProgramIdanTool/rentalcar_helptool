from uuid import uuid4
from decimal import Decimal, InvalidOperation
import base64
import hashlib
from smtplib import SMTPException

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.http import JsonResponse, HttpResponse, FileResponse
from django.db.models import Q, Max, Count
from django.urls import reverse
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.utils import timezone

from customers.models import Customer
from bookings.customer_flags import customer_flags, mark_customer_history
from .country_rules import location_country_name

from .forms import FirstInquiryForm, QuoteListFilterForm, QUOTE_STATUS_LABELS
from .models import Quote, QuoteEdit, QuoteOption, QuoteEmailDelivery
from .email_tools import load_email_template, seat_guides, child_seat_text
from .email_forms import EmailSubjectForm, BlockFormSet, OptionFormSet
from .email_content import REQUIRED_BLOCKS
from .localization import (
    apply_offer_reading_guidance, apply_order_details, offer_subject, prepare_calculation_display,
    presentation_for, readable_terms, signature_display, translate_text,
)
from .airport_pickup import airport_service_messages
from .services import find_or_create_customer
from .price_validation import quote_price_issues
from .offer_options import save_calculated_option
from .services import (
    calculate_quote_options,
    ensure_quote_document_blocks,
    ensure_quote_option_presentation,
)


@login_required
def quote_list(request):
    filters = QuoteListFilterForm(request.GET)
    quotes = Quote.objects.select_related("customer", "created_by_user", "sent_by_user")
    if filters.is_valid():
        data = filters.cleaned_data
        for term in data["q"].split():
            quotes = quotes.filter(
                Q(quote_number__icontains=term) | Q(customer__first_name__icontains=term)
                | Q(customer__last_name__icontains=term) | Q(customer__email__icontains=term)
                | Q(customer__phone_1__icontains=term) | Q(customer__phone_2__icontains=term)
                | Q(customer__phone_3__icontains=term)
            )
        if data["status"]:
            quotes = quotes.filter(status=data["status"])
        if data["pickup_from"]:
            quotes = quotes.filter(pickup_datetime__date__gte=data["pickup_from"])
        if data["pickup_to"]:
            quotes = quotes.filter(pickup_datetime__date__lte=data["pickup_to"])
    else:
        quotes = quotes.none()
    issued = Q(sent_at__isnull=False) | Q(status__in=[Quote.Status.SENT, Quote.Status.ACCEPTED]) | Q(bookings__is_archived=False)
    stats = quotes.aggregate(
        total=Count("pk", distinct=True),
        issued=Count("pk", filter=issued, distinct=True),
        converted=Count("pk", filter=Q(bookings__is_archived=False), distinct=True),
    )
    stats["conversion_percent"] = (
        round(Decimal(stats["converted"]) * 100 / stats["issued"], 1) if stats["issued"] else Decimal("0.0")
    )
    sort = request.GET.get("sort", "-created_at")
    allowed_sorts = {"created_at", "-created_at", "pickup_datetime", "-pickup_datetime"}
    if sort not in allowed_sorts:
        sort = "-created_at"
    page = Paginator(quotes.annotate(edit_count=Count('edits', distinct=True)).order_by(sort, "-pk"), 25).get_page(request.GET.get("page"))
    mark_customer_history(request.user, page)
    for quote in page:
        quote.status_label = QUOTE_STATUS_LABELS.get(quote.status, quote.status)
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "quotes/quote_list.html", {
        "page_obj": page, "filters": filters, "sort": sort,
        "filter_query": query.urlencode(), "active_menu": "quotes",
        "stats": stats,
    })


def _quote_form_initial(quote):
    customer = quote.customer
    pickup = timezone.localtime(quote.pickup_datetime)
    returned = timezone.localtime(quote.return_datetime)
    vehicle_group_ids = list(
        quote.requested_vehicle_groups.values_list("id", flat=True)
    )
    if not vehicle_group_ids:
        groups = quote.requested_vehicle_classes.values_list(
            "vehicle_groups__id", flat=True
        )
        vehicle_group_ids = list(
            group_id for group_id in groups if group_id is not None
        )
    return {
        "full_name": " ".join(part for part in (customer.first_name, customer.last_name) if part),
        "first_name": customer.first_name, "last_name": customer.last_name,
        "email": customer.email, "phone_1": customer.phone_1,
        "phone_2": customer.phone_2, "phone_3": customer.phone_3,
        "country": customer.country, "preferred_language": quote.language,
        "sub_agent": quote.sub_agent_id,
        "address": customer.address, "wants_invoice": customer.wants_invoice,
        "invoice_name": customer.invoice_name, "invoice_tax_id": customer.invoice_tax_id,
        "invoice_address": customer.invoice_address, "invoice_email": customer.invoice_email,
        "pickup_date": pickup.strftime("%d.%m.%Y"), "pickup_time": pickup.strftime("%H:%M"),
        "return_date": returned.strftime("%d.%m.%Y"), "return_time": returned.strftime("%H:%M"),
        "pickup_city": quote.pickup_city, "pickup_service": quote.pickup_service,
        "pickup_address": quote.pickup_address, "return_city": quote.return_city,
        "return_service": quote.return_service, "return_address": quote.return_address,
        "vehicle_classes": list(quote.requested_vehicle_classes.values_list("id", flat=True)),
        "vehicle_groups": vehicle_group_ids,
        "suppliers": list(quote.requested_suppliers.values_list("id", flat=True)),
        "driver_count": quote.driver_count,
        "driver_requirements": quote.driver_requirements or (
            {'exception': True, 'drivers': []} if any(quote.extra_requests.get(code)
                for code in ('YOUNG_DRIVER', 'YOUNG_DRIVER_21_24')) else {}),
        "cross_border_requested": quote.cross_border_requested,
        "rental_country": quote.rental_country,
        "local_rental_branch": quote.local_rental_branch_id,
        "referral_contact": quote.referral_contact_id,
        "extra_choices": list(quote.extra_requests),
        "child_seat_quantity": quote.extra_requests.get("CHILD_SEAT", 1),
        "young_driver_quantity": quote.extra_requests.get("YOUNG_DRIVER", 1),
        "customer_notes": quote.customer_notes, "internal_notes": quote.internal_notes,
    }


def _update_quote_from_form(quote, data):
    customer = quote.customer
    for field in (
        "first_name", "last_name", "email", "phone_1", "phone_2", "phone_3",
        "country", "address", "invoice_name", "invoice_tax_id", "invoice_address", "invoice_email",
    ):
        setattr(customer, field, data.get(field, ""))
    customer.wants_invoice = data.get("wants_invoice", False)
    customer.preferred_language = data["preferred_language"]
    customer.save()
    service_labels = dict(FirstInquiryForm.SERVICE_CHOICES)
    for prefix in ("pickup", "return"):
        location = f"{data[f'{prefix}_city']} — {service_labels[data[f'{prefix}_service']]}"
        if data[f"{prefix}_address"]:
            location += f": {data[f'{prefix}_address']}"
        setattr(quote, f"{prefix}_location_text", location)
        setattr(quote, f"{prefix}_city", data[f"{prefix}_city"])
        setattr(quote, f"{prefix}_service", data[f"{prefix}_service"])
        setattr(quote, f"{prefix}_address", data[f"{prefix}_address"])
    quote.language = data["preferred_language"]
    quote.sub_agent = data.get("sub_agent")
    quote.pickup_datetime = data["pickup_datetime"]
    quote.return_datetime = data["return_datetime"]
    quote.driver_count = data["driver_count"]
    quote.driver_requirements = data.get('driver_requirements') or {}
    quote.cross_border_requested = data["cross_border_requested"]
    quote.rental_country = data.get('rental_country','PL')
    quote.local_rental_branch = data.get('local_rental_branch')
    quote.pickup_country = location_country_name(data['pickup_city'])
    quote.return_country = location_country_name(data['return_city'])
    quote.referral_contact = data.get('referral_contact')
    quote.extra_requests = {
        code: (data["child_seat_quantity"] if code == "CHILD_SEAT" else
               data["young_driver_quantity"] if code == "YOUNG_DRIVER" else 1)
        for code in data["extra_choices"]
    }
    quote.customer_notes = data["customer_notes"]
    quote.internal_notes = data["internal_notes"]
    quote.save()
    quote.requested_vehicle_classes.set(data["vehicle_classes"])
    quote.requested_vehicle_groups.set(data["vehicle_groups"])
    comparison_ids = data["vehicle_groups"].values_list(
        "comparison_classes__id", flat=True
    ).exclude(comparison_classes__id__isnull=True).distinct()
    quote.requested_vehicle_classes.set(comparison_ids)
    quote.requested_suppliers.set(data["suppliers"])
    quote.options.all().delete()
    # Email wording is a separate draft and survives changes to rental dates.


@never_cache
@login_required
def new_inquiry(request, customer_id=None, site=None, post_id=None, signature=None):
    from . import handoff
    from .models import WebsiteInquiryLink

    selected_customer = get_object_or_404(Customer, pk=customer_id) if customer_id is not None else None
    initial = {}
    if site:
        key = handoff.check_link(request.user, site, post_id, signature)
        source = f"{site}:{post_id}"
        existing = WebsiteInquiryLink.objects.select_related("quote").filter(pk=source).first()
        if existing and existing.quote_id:
            return redirect("quotes:inquiry_saved", quote_number=existing.quote.quote_number)
        if request.method == "GET":
            text = handoff.read_request(site, post_id, key)
            if not text:
                return render(request, "quotes/handoff_error.html", status=503)
            initial["customer_notes"] = text
    if selected_customer:
        initial = {field: getattr(selected_customer, field) for field in (
            "first_name", "last_name", "email", "phone_1", "phone_2", "phone_3",
            "country", "preferred_language", "address", "wants_invoice", "invoice_name",
            "invoice_tax_id", "invoice_address", "invoice_email",
        )}
        initial["full_name"] = " ".join(
            part for part in (selected_customer.first_name, selected_customer.last_name) if part
        )
    form = FirstInquiryForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if site:
                link, _ = WebsiteInquiryLink.objects.select_for_update().get_or_create(pk=source)
                if link.quote_id:
                    return redirect("quotes:inquiry_saved", quote_number=link.quote.quote_number)
            customer, customer_created = find_or_create_customer(
                form.cleaned_data, selected_customer=selected_customer,
            )
            service_labels = dict(FirstInquiryForm.SERVICE_CHOICES)
            pickup_location = (
                f"{form.cleaned_data['pickup_city']} — "
                f"{service_labels[form.cleaned_data['pickup_service']]}"
            )
            return_location = (
                f"{form.cleaned_data['return_city']} — "
                f"{service_labels[form.cleaned_data['return_service']]}"
            )
            if form.cleaned_data["pickup_address"]:
                pickup_location += f": {form.cleaned_data['pickup_address']}"
            if form.cleaned_data["return_address"]:
                return_location += f": {form.cleaned_data['return_address']}"
            quote = Quote.objects.create(
                local_rental_branch=form.cleaned_data.get('local_rental_branch'),
                rental_country=form.cleaned_data.get('rental_country','PL'),
                pickup_country=location_country_name(form.cleaned_data['pickup_city']),
                return_country=location_country_name(form.cleaned_data['return_city']),
                referral_contact=form.cleaned_data.get('referral_contact'),
                customer=customer,
                created_by_user=request.user,
                language=form.cleaned_data["preferred_language"],
                sub_agent=form.cleaned_data.get("sub_agent"),
                pickup_datetime=form.cleaned_data["pickup_datetime"],
                return_datetime=form.cleaned_data["return_datetime"],
                pickup_location_text=pickup_location,
                return_location_text=return_location,
                pickup_city=form.cleaned_data["pickup_city"],
                pickup_service=form.cleaned_data["pickup_service"],
                pickup_address=form.cleaned_data["pickup_address"],
                return_city=form.cleaned_data["return_city"],
                return_service=form.cleaned_data["return_service"],
                return_address=form.cleaned_data["return_address"],
                vehicle_request="",
                driver_count=form.cleaned_data["driver_count"],
                driver_requirements=form.cleaned_data.get('driver_requirements') or {},
                cross_border_requested=form.cleaned_data["cross_border_requested"],
                extra_requests={
                    code: (
                        form.cleaned_data["child_seat_quantity"]
                        if code == "CHILD_SEAT"
                        else form.cleaned_data["young_driver_quantity"] if code == "YOUNG_DRIVER"
                        else 1
                    )
                    for code in form.cleaned_data["extra_choices"]
                },
                customer_notes=form.cleaned_data["customer_notes"],
                internal_notes=form.cleaned_data["internal_notes"],
            )
            if site:
                link.quote = quote
                link.save(update_fields=["quote"])
            quote.requested_vehicle_groups.set(form.cleaned_data["vehicle_groups"])
            comparison_ids = form.cleaned_data["vehicle_groups"].values_list(
                "comparison_classes__id", flat=True
            ).exclude(comparison_classes__id__isnull=True).distinct()
            quote.requested_vehicle_classes.set(comparison_ids)
            quote.requested_suppliers.set(form.cleaned_data["suppliers"])
        if form.cleaned_data.get("skipped_suppliers"):
            messages.warning(request, "Фирмы без машин выбранных классов не добавлены в расчёт: " + ", ".join(form.cleaned_data["skipped_suppliers"]) + ".")
        return redirect("quotes:calculate_quote" if request.POST.get("imported_inquiry") else "quotes:inquiry_saved", quote_number=quote.quote_number)
    return render(request, "quotes/new_inquiry.html", {
        "form": form, "selected_customer": selected_customer,
        "handoff": bool(site), "auto_import": bool(site and request.method == "GET"),
    })


@login_required
def inquiry_saved(request, quote_number):
    quote = Quote.objects.select_related("customer").get(quote_number=quote_number)
    from .sections import arrange_sections
    included_options = arrange_sections(
        list(quote.options.filter(is_included=True).select_related("vehicle_group")),
        presentation_for(quote.language),
    )
    return render(request, "quotes/inquiry_saved.html", {
        "quote": quote, "included_options": included_options, "customer_flags": customer_flags(request.user, quote.customer),
    })


@login_required
def edit_quote(request, quote_number):
    quote = Quote.objects.select_related("customer").get(quote_number=quote_number)
    form = FirstInquiryForm(
        request.POST or None,
        initial=None if request.method == "POST" else _quote_form_initial(quote),
    )
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            before = _quote_form_initial(quote)
            _update_quote_from_form(quote, form.cleaned_data)
            if before != _quote_form_initial(quote):
                QuoteEdit.objects.create(quote=quote, actor=request.user, section='rental')
        if form.cleaned_data.get("skipped_suppliers"):
            messages.warning(request, "Фирмы без машин выбранных классов не добавлены в расчёт: " + ", ".join(form.cleaned_data["skipped_suppliers"]) + ".")
        return redirect("quotes:calculate_quote", quote_number=quote.quote_number)
    return render(request, "quotes/new_inquiry.html", {
        "form": form, "quote": quote, "is_editing": True,
    })


@login_required
@require_POST
def duplicate_quote(request, quote_number):
    source = Quote.objects.select_related("customer").get(quote_number=quote_number)
    duplicate = Quote.objects.create(
        customer=source.customer, created_by_user=request.user, status=Quote.Status.DRAFT,
        language=source.language, pickup_datetime=source.pickup_datetime,
        sub_agent=source.sub_agent,
        rental_country=source.rental_country, local_rental_branch=source.local_rental_branch, referral_contact=source.referral_contact,
        pickup_country=source.pickup_country, return_country=source.return_country,
        return_datetime=source.return_datetime, pickup_location_text=source.pickup_location_text,
        return_location_text=source.return_location_text, pickup_city=source.pickup_city,
        pickup_service=source.pickup_service, pickup_address=source.pickup_address,
        return_city=source.return_city, return_service=source.return_service,
        return_address=source.return_address, cross_border_requested=source.cross_border_requested,
        extra_requests=source.extra_requests, driver_count=source.driver_count,
        driver_requirements=source.driver_requirements,
        vehicle_request=source.vehicle_request, customer_notes=source.customer_notes,
        internal_notes=source.internal_notes,
    )
    duplicate.requested_vehicle_classes.set(source.requested_vehicle_classes.all())
    duplicate.requested_vehicle_groups.set(source.requested_vehicle_groups.all())
    duplicate.requested_suppliers.set(source.requested_suppliers.all())
    return redirect("quotes:edit_quote", quote_number=duplicate.quote_number)


@login_required
def calculate_quote(request, quote_number):
    quote = Quote.objects.select_related("customer").get(quote_number=quote_number)
    quote.customer_flags = customer_flags(request.user, quote.customer)
    options = calculate_quote_options(quote)
    saved_options = {item.vehicle_group_id: item for item in quote.options.filter(is_included=True)}
    has_previous_selection = quote.options.exists()
    for option in options:
        saved = saved_options.get(option["group"].pk)
        option["was_selected"] = saved is not None or not has_previous_selection
        if request.method == "POST":
            option["was_selected"] = str(option["group"].pk) in request.POST.getlist("selected_options")
        if saved:
            option["manual_label"] = saved.manual_adjustment_label
            option["manual_amount"] = saved.manual_adjustment_amount
    prepare_calculation_display(options, quote.language)
    display_options = [option for option in options if option["available"]]
    missing_options = [option for option in options if not option["available"]]
    if request.method == "POST":
        selected_ids = {int(value) for value in request.POST.getlist("selected_options") if value.isdigit()}
        available = {option["group"].id: option for option in options if option["available"]}
        selected = [option for group_id, option in available.items() if group_id in selected_ids]
        adjustment_error = ""
        for option in selected:
            group_id = option["group"].id
            label = request.POST.get(f"manual_label_{group_id}", "").strip()
            raw_amount = request.POST.get(f"manual_amount_{group_id}", "").strip()
            try:
                amount = Decimal(raw_amount) if raw_amount else Decimal("0")
            except InvalidOperation:
                amount = Decimal("-1")
            option["manual_label"], option["manual_amount"] = label, raw_amount
            if amount < 0 or bool(label) != bool(amount):
                adjustment_error = "Для ручной доплаты заполните описание и положительную сумму."
            else:
                option["adjustment_amount"] = amount
        if not selected:
            return render(request, "quotes/calculate_quote.html", {
                "quote": quote, "options": display_options, "missing_options": missing_options,
                "selection_error": "Отметь хотя бы один рассчитанный вариант.",
            })
        if adjustment_error:
            return render(request, "quotes/calculate_quote.html", {
                "quote": quote, "options": display_options, "missing_options": missing_options,
                "selection_error": adjustment_error,
            })
        with transaction.atomic():
            selection = quote.options.filter(is_included=True).order_by('vehicle_group_id').values_list(
                'vehicle_group_id', 'manual_adjustment_label', 'manual_adjustment_amount',
                'total_price_gross', 'currency', 'deposit_amount', 'deposit_currency')
            before = list(selection)
            quote.options.update(is_included=False)
            for order, option in enumerate(selected, start=1):
                save_calculated_option(quote, option, order)
            if before and before != list(selection.all()):
                QuoteEdit.objects.create(quote=quote, actor=request.user, section='options')
        return redirect("quotes:email_editor", quote_number=quote.quote_number)
    return render(
        request,
        "quotes/calculate_quote.html",
        {"quote": quote, "options": display_options, "missing_options": missing_options},
    )


@login_required
@never_cache
def quote_preview(request, quote_number):
    quote = get_object_or_404(
        Quote.objects.select_related("customer"), quote_number=quote_number
    )
    issues = quote_price_issues(quote)
    if issues:
        return render(request, "quotes/price_review_required.html", {"quote": quote, "price_issues": issues}, status=409)
    from .validity import can_change_validity
    context = _quote_preview_context(quote)
    context['can_change_validity'] = can_change_validity(request.user)
    context['customer_flags'] = customer_flags(request.user, quote.customer)
    return render(request, "quotes/quote_preview.html", context)


@login_required
@never_cache
def copy_quote(request, quote_number):
    quote = get_object_or_404(Quote, quote_number=quote_number)
    if not quote.options.filter(is_included=True).exists():
        return JsonResponse({"error": "Сначала сохраните варианты оферты."}, status=400)
    issues = quote_price_issues(quote)
    if issues:
        return JsonResponse({"error": "Оферту нужно пересчитать. " + " ".join(issues),
                             "recalculate_url": reverse("quotes:calculate_quote", args=[quote.quote_number])}, status=409)
    context = _quote_preview_context(quote, is_email=True)
    return JsonResponse({
        "html": render_to_string("quotes/quote_preview.html", context),
        "text": render_to_string("quotes/quote_email.txt", context),
        "subject": offer_subject(quote),
    })


@login_required
@never_cache
def email_editor(request, quote_number):
    quote = get_object_or_404(Quote.objects.select_related("customer"), quote_number=quote_number)
    issues = quote_price_issues(quote)
    if issues:
        return render(request, "quotes/price_review_required.html", {"quote": quote, "price_issues": issues}, status=409)
    ensure_quote_document_blocks(quote)
    if request.method == "POST" and request.POST.get("action") == "reset":
        with transaction.atomic():
            contents = quote.document_blocks.order_by('block_key').values_list('block_key', 'title', 'content', 'is_enabled', 'display_order')
            before = list(contents)
            load_email_template(quote, replace=True)
            if before != list(contents.all()):
                QuoteEdit.objects.create(quote=quote, actor=request.user, section='template')
        messages.success(request, "Загружен действующий шаблон. Отправленные письма сохранены в истории.")
        return redirect("quotes:email_editor", quote_number=quote.quote_number)
    data = request.POST if request.method == "POST" else None
    old_subject = quote.email_subject or offer_subject(quote)
    subject_form = EmailSubjectForm(data, instance=quote)
    blocks = BlockFormSet(data, queryset=quote.document_blocks.all(), prefix="blocks")
    options = OptionFormSet(data, queryset=quote.options.filter(is_included=True), prefix="options")
    presentation = presentation_for(quote.language)
    for form in options.forms:
        form.instance.display_vehicle_class = translate_text(
            form.instance.customer_vehicle_name,
            presentation,
        )
    direction = "rtl" if quote.language == "Hebrew" else "ltr"
    for form in [*blocks.forms, *options.forms]:
        for field in form.fields.values():
            field.widget.attrs["dir"] = direction
    if request.method == "POST":
        valid = [subject_form.is_valid(), blocks.is_valid(), options.is_valid()]
        if all(valid):
            with transaction.atomic():
                if (old_subject != (quote.email_subject or offer_subject(quote)) or blocks.has_changed()
                        or options.has_changed() or request.POST.get("action") == "add_block"):
                    QuoteEdit.objects.create(quote=quote, actor=request.user, section='letter')
                subject_form.save()
                blocks.save()
                options.save()
                if request.POST.get("action") == "add_block":
                    last_order = quote.document_blocks.aggregate(value=Max("display_order"))["value"] or 0
                    new_block = quote.document_blocks.create(
                        block_key=f"CUSTOM_{uuid4().hex}", title="Новый блок",
                        content="", display_order=last_order + 10, is_enabled=True,
                    )
                    messages.success(request, "Правки сохранены. Добавлен блок — заполните его заголовок и текст.")
                    return redirect(reverse("quotes:email_editor", args=[quote.quote_number]) + f"?block={new_block.pk}#block-{new_block.pk}")
            if request.POST.get("action") == "preview":
                return redirect("quotes:quote_preview", quote_number=quote.quote_number)
            messages.success(request, "Черновик письма сохранён.")
            return redirect("quotes:email_editor", quote_number=quote.quote_number)
    configured_guides = seat_guides(quote, include_pending=True)
    guides = [guide for guide in configured_guides if not guide['pending']]
    return render(request, "quotes/email_editor.html", {
        "customer_flags": customer_flags(request.user, quote.customer),
        "quote": quote, "subject_form": subject_form, "blocks": blocks, "options": options,
        "guides": guides, "child_seat_text": child_seat_text(quote, guides),
        "guide_uploads": [guide for guide in configured_guides if guide['private']],
        "deliveries": quote.email_deliveries.defer("html", "attachments"), "active_menu": "quotes",
    })


@login_required
def quote_guide(request, quote_number, code):
    quote = get_object_or_404(Quote, quote_number=quote_number)
    for guide in seat_guides(quote, include_pending=request.method == 'POST'):
        if guide['code'] == code and request.method == 'POST':
            from bookings.statistics import can_view_statistics
            from django.core.exceptions import PermissionDenied
            from django.http import HttpResponseBadRequest
            from io import BytesIO
            from pypdf import PdfReader
            if not can_view_statistics(request.user) or not guide['private']:
                raise PermissionDenied
            upload = request.FILES.get('guide')
            if not upload or upload.size > 5 * 1024 * 1024:
                return HttpResponseBadRequest('Upload a PDF up to 5 MB.')
            content = upload.read()
            try:
                if not content.startswith(b'%PDF-') or not PdfReader(BytesIO(content)).pages:
                    raise ValueError
            except Exception:
                return HttpResponseBadRequest('Invalid PDF.')
            guide['path'].parent.mkdir(parents=True, exist_ok=True)
            temporary = guide['path'].with_name(str(uuid4())+'.tmp')
            temporary.write_bytes(content)
            temporary.replace(guide['path'])
            messages.success(request, 'PDF сохранён в закрытом хранилище и будет прикладываться автоматически.')
            return redirect('quotes:email_editor', quote_number=quote.quote_number)
        if guide["code"] == code and guide["path"].is_file():
            return FileResponse(guide["path"].open("rb"), as_attachment=True, filename=guide["filename"])
    from django.http import Http404
    raise Http404


@login_required
def email_delivery(request, quote_number, delivery_id):
    delivery = get_object_or_404(QuoteEmailDelivery, pk=delivery_id, quote__quote_number=quote_number)
    response = HttpResponse(delivery.html)
    response["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return response


def _quote_preview_context(quote, *, is_email=False):
    from .country_rules import localize_country_text
    from suppliers.models import RentalCountry
    country = RentalCountry.objects.filter(code=quote.rental_country).first()
    ensure_quote_document_blocks(quote)
    ensure_quote_option_presentation(quote)
    options = list(quote.options.filter(is_included=True).select_related("comparison_class", "vehicle_group", "supplier"))
    is_english = quote.language == "English"
    is_russian = quote.language == "Russian"
    is_polish = quote.language == "Polish"
    presentation = presentation_for(quote.language)
    from .sections import arrange_sections
    options = arrange_sections(options, presentation)
    service_messages = airport_service_messages(
        quote, {option.supplier_id for option in options}, quote.language
    )
    configured_extra_names = {}
    if is_english:
        from suppliers.models import SupplierExtra
        for supplier_id, hebrew, english in SupplierExtra.objects.filter(
            supplier_id__in={option.supplier_id for option in options}
        ).exclude(customer_name_he='').values_list('supplier_id','customer_name_he','name'):
            configured_extra_names.setdefault(supplier_id, []).append((hebrew,english))
    english_items = {
        "מחיר השכרת הרכב": "Vehicle rental price",
        "מע״מ (VAT)": "VAT",
        "ביטוח מלא עם ביטול השתתפות עצמית": "Full insurance with zero excess",
        "קילומטראז׳ ללא הגבלה": "Unlimited mileage",
        "נהג שני ללא תשלום": "Second driver free of charge",
        "נהג נוסף": "Additional driver",
        "תוספת שירות בשדה התעופה": "Airport service fee",
        "כיסא תינוק / בוסטר": "Child seat / booster",
        "מסירה או החזרה בכתובת בעיר": "Delivery or return at a city address",
        "מסירה והחזרה בעיר או בשדה התעופה": "Delivery and return in the city or at the airport",
        "אישור והרחבת כיסוי ליציאה מפולין": "Approval and extended coverage for travel outside Poland",
        "GPS / מערכת ניווט": "GPS / navigation",
        "שרשראות שלג": "Snow chains",
        "נתב Wi-Fi": "Wi-Fi router",
    }
    def translate_item(value, supplier_id=None):
        for source, translated in configured_extra_names.get(supplier_id, []):
            if value == source or value.startswith(source + ' × '):
                return translated + value[len(source):]
        if value in english_items:
            return english_items[value]
        for source, translated in english_items.items():
            if value.startswith(source + " — "):
                details = value[len(source) + 3:]
                details = (details.replace(" ליום", " per day")
                                  .replace(" להשכרה", " per rental")
                                  .replace(" ליחידה", " per unit")
                                  .replace("מקסימום", "maximum"))
                return f"{translated} — {details}"
        return value
    for option in options:
        option.airport_service_message = service_messages.get(option.supplier_id, "")
        option.prepayment_notice = option.calculation_snapshot.get('prepayment_notice', {}).get(quote.language, '')
        option.supplier_conditions = option.supplier.customer_conditions.get(quote.language, "")
        option.supplier_conditions = localize_country_text(option.supplier_conditions, quote, country=country)
        option.supplier_badges = option.supplier.offer_badges.get(quote.language, [])
        if is_polish and not option.supplier_badges:
            translations = presentation.get("translations", {})
            option.supplier_badges = [translations[badge] for badge in option.supplier.offer_badges.get("Hebrew", []) if badge in translations]
        option.display_vehicle_class = option.customer_vehicle_name
        option.display_included_items = [
            translate_item(item, option.supplier_id) if is_english else item
            for item in option.calculation_snapshot.get("included_items", [])
        ]
        option.display_excluded_items = [
            translate_item(item, option.supplier_id) if is_english else item
            for item in option.calculation_snapshot.get("excluded_items", [])
        ]
        option.display_included_items = [translate_text(item, presentation) for item in option.display_included_items]
        option.display_excluded_items = [translate_text(item, presentation) for item in option.display_excluded_items]
        option.display_included_items = [localize_country_text(item, quote, country=country) for item in option.display_included_items]
        option.display_included_items = list(dict.fromkeys(option.display_included_items))
        option.display_excluded_items = [localize_country_text(item, quote, country=country) for item in option.display_excluded_items]
        if is_russian or is_english or is_polish:
            option.display_vehicle_class = translate_text(option.display_vehicle_class, presentation)
            option.calculation_snapshot = dict(option.calculation_snapshot)
            for key in ("body_type_label", "transmission_label", "fuel_type_label", "luggage_info"):
                option.calculation_snapshot[key] = translate_text(option.calculation_snapshot.get(key, ""), presentation)
    blocks = quote.document_blocks.filter(Q(is_enabled=True) | Q(block_key__in=REQUIRED_BLOCKS)).exclude(content="")
    for block in blocks:
        if block.block_key == 'ORDER_DETAILS':
            apply_order_details(block, presentation, quote.language)
        if quote.rental_country == 'PL':
            apply_offer_reading_guidance(block, presentation)
        block.title = localize_country_text(block.title, quote, country=country)
        block.content = localize_country_text(block.content, quote, country=country)
    value_first = presentation.get('offer_layout') == 'value_first'
    introduction_keys = {"GREETING"} if value_first else {"GREETING", "IMPORTANT", "CROSS_BORDER"}
    introduction_blocks = [block for block in blocks if block.block_key in introduction_keys]
    blocks = [block for block in blocks if block.block_key not in introduction_keys]
    blocks.sort(key=lambda block: block.block_key != "ORDER_DETAILS")
    term_styles = {
        "PAYMENT_DEPOSIT": ("#fff8e8", "#a46708", "&#128274;"),
        "PAYMENT": ("#eef8f2", "#23734b", "&#128179;"),
        "BOOKING_PROCESS": ("#eef4ff", "#245fc7", "&#10003;"),
    }
    for block in blocks:
        if block.block_key == "SIGNATURE":
            block.signature_rows = signature_display(block.content)
        if block.block_key == "ORDER_DETAILS":
            block.action_lines = [line.strip().removeprefix("•").strip()
                                  for line in block.content.splitlines() if line.strip()]
        if block.block_key in term_styles:
            block.display_background, block.display_accent, block.display_icon = term_styles[block.block_key]
            block.display_points = readable_terms(block.content)
    guides = seat_guides(quote)
    service_labels = ({
        "AIRPORT": "Airport", "ADDRESS": "Delivery to a city address", "CITY_BRANCH": "City branch",
    } if is_english else {
        "AIRPORT": "שדה התעופה",
        "ADDRESS": "מסירה לכתובת בעיר",
        "CITY_BRANCH": "סניף בעיר",
    })
    service_labels = presentation.get("services", service_labels)
    pickup_location = f"{quote.pickup_city} — {service_labels.get(quote.pickup_service, quote.pickup_service)}"
    return_location = f"{quote.return_city} — {service_labels.get(quote.return_service, quote.return_service)}"
    if quote.pickup_address:
        pickup_location += f": {translate_text(quote.pickup_address, presentation)}"
    if quote.return_address:
        return_location += f": {translate_text(quote.return_address, presentation)}"
    from .company_comparison import offer_company_comparison
    from .customer_booking import prepare_offer
    customer_booking = prepare_offer(quote, options, presentation=presentation)
    if customer_booking:
        blocks = [block for block in blocks if block.block_key != 'BOOKING_PROCESS']
    return {
        'value_first': value_first,
        'service_value': presentation.get('service_value') if value_first else None,
        'customer_booking': customer_booking,
        'early_email_reply': bool(customer_booking and customer_booking.get('intro_review_text')
                                  and any(block.block_key == 'ORDER_DETAILS' for block in blocks)),
        "company_comparison": None if quote.local_rental_branch_id else offer_company_comparison(options, quote.language),
        "quote": quote, "options": options, "blocks": blocks,
        "rental_country_name": country.localized_names.get(quote.language, country.name) if country and quote.rental_country != 'PL' else '',
        "rental_country_caption": country.localized_names.get(quote.language+'_label', '') if country else '',
        "pickup_location": pickup_location, "return_location": return_location,
        "is_email": is_email,
        "website_offer_photos": not is_email and any(
            option.calculation_snapshot.get('website_presentation', {}).get('photo') for option in options
        ),
        "price_guarantee": presentation.get("price_guarantee", "").replace("{days}", str(quote.validity_days)),
        "is_english": is_english,
        "is_russian": is_russian, "is_polish": is_polish, "is_localized": is_russian or is_polish, "is_ltr": is_english or is_russian or is_polish,
        "offer_labels": presentation.get("labels", {}),
        "introduction_blocks": introduction_blocks,
        "guides": guides, "child_seat_text": child_seat_text(quote, guides),
    }


@login_required
@require_POST
def send_quote(request, quote_number):
    quote = get_object_or_404(
        Quote.objects.select_related("customer"), quote_number=quote_number
    )
    issues = quote_price_issues(quote)
    if issues:
        return render(request, "quotes/price_review_required.html", {"quote": quote, "price_issues": issues}, status=409)
    email = quote.customer.email.strip()
    try:
        validate_email(email)
    except ValidationError:
        messages.error(
            request, "Нельзя отправить оферту: у клиента нет правильного email."
        )
        return redirect("quotes:quote_preview", quote_number=quote.quote_number)

    if not quote.options.filter(is_included=True).exists():
        messages.error(
            request, "Нельзя отправить оферту: сначала выберите хотя бы один вариант."
        )
        return redirect("quotes:quote_preview", quote_number=quote.quote_number)

    try:
        message, html, attachments = build_quote_email(quote, email, _quote_preview_context(quote, is_email=True))
    except OSError:
        messages.error(request, "Письмо не отправлено: не найден файл с пояснениями о креслах.")
        return redirect("quotes:email_editor", quote_number=quote.quote_number)
    try:
        if message.send(fail_silently=False) != 1:
            raise SMTPException("No message accepted")
    except (SMTPException, OSError) as error:
        from config.work_mail import WorkMailBlocked
        messages.error(request, str(error) if isinstance(error, WorkMailBlocked) else "Не удалось отправить письмо. Черновик сохранён. Проверьте подключение к почте.")
        return redirect("quotes:email_editor", quote_number=quote.quote_number)
    record_quote_email(quote, request.user, email, message.subject, html, attachments)
    messages.success(request, f"Оферта отправлена клиенту на {email}.")
    return redirect("quotes:quote_preview", quote_number=quote.quote_number)


def build_quote_email(quote, email, context):
    # A unique subject keeps Gmail from hiding repeated offer sections.
    subject = f"{offer_subject(quote)} | Version {uuid4().hex[:12]}"
    html = render_to_string("quotes/quote_preview.html", context)
    message = EmailMultiAlternatives(
        subject=subject,
        body=render_to_string("quotes/quote_email.txt", context),
        to=[email],
        alternatives=[(html, "text/html")],
    )
    attachments = []
    for guide in seat_guides(quote):
        content = guide["path"].read_bytes()
        message.attach(guide["filename"], content, "application/pdf")
        attachments.append({"filename": guide["filename"], "sha256": hashlib.sha256(content).hexdigest(),
                            "data": base64.b64encode(content).decode("ascii")})
    return message, html, attachments


def record_quote_email(quote, user, email, subject, html, attachments):
    QuoteEmailDelivery.objects.create(
        quote=quote, sent_by_user=user, recipient=email, subject=subject, html=html, attachments=attachments,
    )
    quote.status = Quote.Status.SENT
    quote.sent_by_user = user
    quote.sent_at = timezone.now()
    if quote.valid_until is None:
        from datetime import timedelta
        quote.valid_until = quote.sent_at + timedelta(days=quote.validity_days)
    quote.sent_to_email = email
    quote.sent_subject = subject
    quote.sent_html_snapshot = html
    quote.save(update_fields=(
        "status", "sent_by_user", "sent_at", "sent_to_email", "sent_subject",
        "sent_html_snapshot", "updated_at", "valid_until",
    ))


@login_required
@never_cache
def customer_lookup(request):
    email = request.GET.get("email", "").strip()
    phone = request.GET.get("phone", "").strip()
    customer_id = request.GET.get("customer_id", "")
    if not email and not phone and not customer_id.isdigit():
        return JsonResponse({"found": False})
    def flags_for(customer=None):
        flags = customer_flags(request.user, customer, email=email, phones=[phone, request.GET.get('phone_2'), request.GET.get('phone_3')])
        if not flags:
            return {}
        return {'no_show': bool(flags['no_shows']), 'flags_html': render_to_string(
            'bookings/customer_flags.html', {'customer_flags': flags})}
    query = Q()
    if email:
        query |= Q(email__iexact=email)
    if phone:
        query |= Q(phone_1=phone) | Q(phone_2=phone) | Q(phone_3=phone)
    if customer_id.isdigit():
        customer = get_object_or_404(Customer, pk=customer_id)
    else:
        candidates = Customer.objects.filter(query)
        if candidates.count() > 1 and phone:
            candidates = candidates.filter(Q(phone_1=phone) | Q(phone_2=phone) | Q(phone_3=phone))
        if candidates.count() > 1:
            for term in request.GET.get('full_name', '').split():
                candidates = candidates.filter(Q(first_name__icontains=term) | Q(last_name__icontains=term))
        if candidates.count() > 1:
            return JsonResponse({'found': False, 'ambiguous': True, **flags_for()})
        customer = candidates.first()
    if not customer:
        return JsonResponse({"found": False, **flags_for()})
    events = [
        {
            "date": event.event_date.strftime("%d.%m.%Y"),
            "title": event.title,
            "type": event.get_event_type_display(),
            "severity": event.get_severity_display(),
        }
        for event in customer.events.all()[:5]
    ]
    from bookings.models import Booking
    bookings = customer.bookings.exclude(status__in=[
        Booking.Status.DRAFT, Booking.Status.CANCELLED, Booking.Status.NO_SHOW,
    ])
    from bookings.vehicle_history import customer_vehicle_preferences
    booking_history = list(bookings.select_related('supplier', 'vehicle_group').order_by('-pickup_datetime', '-pk'))
    preferences = customer_vehicle_preferences(booking_history)
    history_html = render_to_string('quotes/customer_booking_history.html', {
        'preferences': preferences,
        'recent_bookings': booking_history[:10],
    }, request=request)
    return JsonResponse({
        "found": True,
        **flags_for(customer),
        "id": customer.id,
        "name": str(customer),
        "email": customer.email,
        "phones": [phone for phone in (customer.phone_1, customer.phone_2, customer.phone_3) if phone],
        "quote_count": customer.quotes.count(),
        "booking_count": customer.bookings.count(),
        "booking_history_html": history_html,
        "warning_level": customer.get_warning_level_display(),
        "warning_code": customer.warning_level,
        "warning_text": customer.warning_text,
        "events": events,
        "admin_url": f"/admin/customers/customer/{customer.id}/change/",
    })

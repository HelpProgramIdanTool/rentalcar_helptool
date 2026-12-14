import re
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from customers.models import Customer
from employees.models import Employee, SubAgent
from suppliers.models import AnalyticsCity, Supplier, SupplierLocation
from quotes.airport_location import AIRPORT_WORDS, is_airport_location
from quotes.location_catalog import city_choices
from quotes.models import Quote
from .geography import Places, fold
from .models import Booking
from .quote_conversion import OperatorBookingFromOfferForm, calculate, create_draft, fingerprint, review_snapshot
from .missing_data import MissingDepositForm, new_deposit_form, apply_deposit


class ManualBookingForm(OperatorBookingFromOfferForm):
    entry_token = forms.CharField(widget=forms.HiddenInput)
    existing_customer = forms.ModelChoiceField(label=_("Карточка существующего клиента (или новый клиент)"), queryset=Customer.objects.all(), required=False)
    supplier = forms.ModelChoiceField(label=_("Фирма, где заказываем"), queryset=Supplier.objects.filter(status="ACTIVE"))
    order_source = forms.ChoiceField(label=_("Чей заказ"), choices=Booking._meta.get_field("order_source").choices)
    responsible = forms.ModelChoiceField(label=_("Ответственный сотрудник"), queryset=Employee.objects.filter(status="ACTIVE"), required=False)
    sub_agent = forms.ModelChoiceField(label=_("Субагент"), queryset=SubAgent.objects.filter(is_active=True), required=False)
    customer_name = forms.CharField(label=_("Имя и фамилия"), max_length=201)
    hotel_name = forms.CharField(label=_("Отель при получении"), max_length=200, required=False)
    return_hotel_name = forms.CharField(label=_("Отель при возврате"), max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("first_name", None)
        self.fields.pop("last_name", None)
        self.fields.pop("full_name", None)
        employees = list(self.fields['responsible'].queryset.exclude(role=Employee.Role.OWNER_ADMIN)[:2])
        if len(employees) == 1:
            self.fields['responsible'].widget.attrs['data-only-employee'] = employees[0].pk
        self.order_fields(["entry_token", "existing_customer", "customer_name", "email", "phone_1", "phone_2", "phone_3"])

    def clean(self):
        data = super().clean()
        parts = data.get("customer_name", "").strip().split(maxsplit=1)
        data["first_name"] = parts[0] if parts else ""
        data["last_name"] = parts[1] if len(parts) > 1 else ""
        group, supplier = data.get("vehicle_group"), data.get("supplier")
        if group and supplier and group.supplier_id != supplier.pk:
            self.add_error("vehicle_group", "Выберите группу указанной фирмы.")
        if data.get("order_source") == "EMPLOYEE" and not data.get("responsible"):
            employees = list(self.fields['responsible'].queryset.exclude(role=Employee.Role.OWNER_ADMIN)[:2])
            if len(employees) == 1:
                data['responsible'] = employees[0]
            else:
                self.add_error("responsible", "Укажите сотрудника, чей это заказ.")
        if data.get("order_source") == "SUBAGENT" and not data.get("sub_agent"):
            self.add_error("sub_agent", "Выберите субагента.")
        if data.get("order_source") != "SUBAGENT" and data.get("sub_agent"):
            self.add_error("sub_agent", "Субагент указывается для заказа субагента.")
        for index in range(1, (data.get("driver_count") or 0) + 1):
            if not data.get(f"driver_{index}_name", "").strip():
                self.add_error(f"driver_{index}_name", "Укажите имя и фамилию водителя.")
        return data


_TRIP_PREFIX = re.compile(
    r"^\s*['\x60]?(?:\d{4}-\d{2}-\d{2}|\d{1,2}\s*[/.-]\s*\d{1,2}\s*[/.-]+\s*\d{2,4})"
    r"\s*[,;T]?\s*\d{1,2}:\d{2}\s*[,;]\s*"
)
_ARRIVAL_FLIGHT = re.compile(
    r'[\s,(]+([A-Z][A-Z0-9]|[0-9][A-Z])[\s-]*(\d{1,5}[A-Z]?)\)?$',
    re.IGNORECASE,
)


def _legacy_handover(text, places, side):
    """Split a legacy trip line only when its city is identifiable."""
    address = _TRIP_PREFIX.sub('', text).strip()
    city = places.find(address)
    if not city:
        return None
    fields = {'city': city.name, 'country': city.country, 'address': address, 'service': 'ADDRESS'}
    if is_airport_location(address):
        fields['service'] = 'AIRPORT'
        flight = _ARRIVAL_FLIGHT.search(address) if side == 'pickup' else None
        terminal = address[:flight.start()] if flight else address
        airport_city = places.find(AIRPORT_WORDS.sub(' ', terminal), exact=True)
        name = fold(terminal)
        if airport_city == city or any(
            name == fold(airport.location_name) and places.find(airport.city, exact=True) == city
            for airport in places.airports
        ):
            # A bare airport name is already represented by the city and service.
            fields['address'] = ''
            if flight:
                fields['flight_number'] = ' '.join(flight.groups()).upper()
    return fields


def clone_initial(booking):
    """Copy trip inputs, never identity, payment state or submission tokens."""
    saved = booking.source_quote_snapshot.get("request", {})
    excluded = {"entry_token", "existing_customer", "customer_name", "first_name", "last_name", "agreed_total_gross"}
    initial = {key: value for key, value in saved.items()
               if key in ManualBookingForm.base_fields and key not in excluded}
    initial.update(customer_name="", existing_customer=None,
                   rental_country=booking.rental_country,
                     referral_contact=booking.referral_contact_id,
                   supplier=booking.supplier_id, vehicle_group=booking.vehicle_group_id,
                   order_source=booking.order_source, responsible=booking.salesperson_employee_id,
                   sub_agent=booking.sub_agent_id, driver_count=max(booking.drivers.count(), 1))
    for name in ("email", "phone_1", "phone_2", "phone_3", "country", "address"):
        initial[name] = getattr(booking, f"customer_{name}_snapshot")
    for name in ("wants_invoice", "invoice_name", "invoice_tax_id", "invoice_address", "invoice_email"):
        initial[name] = getattr(booking, f"{name}_snapshot")
    for name in ("flight_number", "hotel_name", "return_hotel_name",
                 "manual_adjustment_label", "manual_adjustment_amount"):
        initial[name] = getattr(booking, name)
    raw = booking.source_quote_snapshot.get("historical_import", {}).get("raw", {})
    places = None
    for side, column in (("pickup", "B"), ("return", "C")):
        address_key = f"{side}_address"
        city_key = f"{side}_city"
        service_key = f"{side}_service"
        initial[address_key] = getattr(booking, address_key) or saved.get(address_key, '')
        location_text = getattr(booking, f"{side}_location_text").strip()
        value = getattr(booking, f"{side}_datetime")
        if value:
            local = timezone.localtime(value)
            initial[f"{side}_date"] = local.date()
            initial[f"{side}_time"] = local.strftime("%H:%M")
        location = getattr(booking, f"{side}_location")
        if location:
            text_city = location_text.split(" — ", 1)[0].strip() if " — " in location_text else ""
            initial[city_key] = (saved.get(city_key) or text_city or location.city).strip()
            initial[service_key] = {"AIRPORT": "AIRPORT", "BRANCH": "CITY_BRANCH"}.get(
                location.location_type, "ADDRESS")
            if not initial[address_key] and address_key not in saved:
                initial[address_key] = (location_text if location_text and ' — ' not in location_text
                                        else location.address)
        elif " — " in location_text and not _TRIP_PREFIX.match(location_text):
            city, label = location_text.split(" — ", 1)
            initial[city_key] = city.strip() or initial.get(city_key, '')
            services = {label: code for code, label in ManualBookingForm.SERVICE_CHOICES}
            service_label, separator, address = label.partition(': ')
            initial[service_key] = services.get(service_label, initial.get(service_key, "ADDRESS"))
            if not initial[address_key]:
                initial[address_key] = address if separator and service_label in services else (
                    location_text if service_label not in services else '')
        else:
            text = initial[address_key] or location_text or str(raw.get(column) or '').strip()
            if text and not initial.get(city_key):
                if places is None:
                    places = Places(AnalyticsCity.objects.all(),
                        SupplierLocation.objects.filter(location_type='AIRPORT'))
                    selectable = dict(city_choices(ManualBookingForm.CITY_CHOICES))
                restored = _legacy_handover(text, places, side)
                if restored:
                    city = restored['city']
                    initial[city_key] = city if city in selectable else f"{city}, {restored['country']}"
                    initial[service_key] = initial.get(service_key) or restored['service']
                    initial[address_key] = restored['address']
                    if not initial['flight_number'] and restored.get('flight_number'):
                        initial['flight_number'] = restored['flight_number']
                    continue
            if not initial[address_key] and address_key not in saved:
                initial[address_key] = text
    for index, driver in enumerate(booking.drivers.all(), 1):
        initial[f'driver_{index}_age'] = driver.age_at_pickup
        initial[f'driver_{index}_license_months'] = driver.license_months_at_pickup
        initial[f'driver_{index}_young'] = driver.young_driver_status or (
            driver.age_at_pickup is not None and driver.license_months_at_pickup is not None
            and (driver.age_at_pickup < 24 or driver.license_months_at_pickup < 12))
    extras = {line.extra.extra_code: int(line.quantity) for line in booking.extras.select_related("extra")}
    initial["extra_choices"] = [code for code, _ in ManualBookingForm.EXTRA_CHOICES
                                if code in extras and code != "YOUNG_DRIVER"]
    initial["child_seat_quantity"] = extras.get("CHILD_SEAT", 0)
    initial["cross_border_requested"] = bool(extras.get("CROSS_BORDER") or saved.get("cross_border_requested"))
    initial["young_driver_quantity"] = 0
    # Older orders can keep these inputs only in the reviewed request snapshot.
    # Current structured details take precedence; never guess from email text.
    seat_details = booking.child_seat_details or saved.get("child_seat_details", [])
    for index in range(1, initial["child_seat_quantity"] + 1):
        seat = seat_details[index - 1] if index <= len(seat_details) else {}
        for key in ("age", "height", "type_number"):
            name = f"child_seat_{index}_{key}"
            initial[name] = seat.get(key, "") or saved.get(name, "")
    return initial


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def new_booking(request):
    initial = {"entry_token": signing.dumps({"key": str(uuid4()), "user": request.user.pk}, salt="manual-entry"),
               "order_source": "SELF", "driver_count": 1}
    clone_source = None
    if request.GET.get("clone"):
        if not request.GET["clone"].isdigit():
            raise Http404
        clone_source = get_object_or_404(Booking, pk=request.GET["clone"])
        initial.update(clone_initial(clone_source))
    customer_id = request.GET.get("customer", "")
    selected = Customer.objects.filter(pk=customer_id).first() if customer_id.isdigit() else None
    if selected and not clone_source:
        for name in ("email", "phone_1", "phone_2", "phone_3", "country", "address", "preferred_language",
                     "wants_invoice", "invoice_name", "invoice_tax_id", "invoice_address", "invoice_email"):
            initial[name] = getattr(selected, name)
        initial["customer_name"] = " ".join(filter(None, [selected.first_name, selected.last_name]))
        initial["existing_customer"] = selected.pk
        initial["driver_1_name"] = selected.full_name_latin
    form = ManualBookingForm(request.POST or None, initial=initial)
    if clone_source:
        form.fields.pop("existing_customer")
    result = token = deposit_form = None
    deposit_pending = deposit_once = False
    if request.method == "POST":
        try:
            entry = signing.loads(request.POST.get("entry_token", ""), salt="manual-entry", max_age=86400)
            if entry["user"] != request.user.pk:
                raise signing.BadSignature()
            existing = Booking.all_objects.filter(manual_entry_key=entry["key"], created_by_user=request.user).first()
            if existing:
                return redirect("quotes:booking_detail", pk=existing.pk)
        except (signing.BadSignature, KeyError):
            form.is_valid()
            form.add_error(None, "Форма устарела. Откройте «Новый заказ» заново.")
            entry = None
        if entry and form.is_valid():
            data = form.cleaned_data
            option = SimpleNamespace(pk=None, quote=Quote(quote_number="Ручной заказ"), total_price_gross=Decimal("0"), currency="PLN")
            option.quote.sub_agent = data.get("sub_agent")
            option.quote.sub_agent_id = data["sub_agent"].pk if data.get("sub_agent") else None
            try:
                result = calculate(option, data)
                if result["deposit_amount"] is None:
                    if request.POST.get("deposit-context") and request.POST.get("action") != "reset_deposit":
                        deposit_form = MissingDepositForm(request.POST, user=request.user, prefix="deposit")
                        resolved = apply_deposit(deposit_form, result, option, request.user,
                            save_permanently=request.POST.get("action") == "resolve_deposit")
                        deposit_pending = not resolved
                        deposit_once = resolved and deposit_form.cleaned_data["usage"] == "once"
                        if resolved and not deposit_once:
                            deposit_form = None
                    else:
                        deposit_form = new_deposit_form(result["group"], option, request.user)
                        deposit_pending = True
                if deposit_pending:
                    raise forms.ValidationError("Укажите депозит в открывшемся окне.")
                snapshot = review_snapshot(option, data, result)
                snapshot.update(origin="manual", sub_agent_name=str(data["sub_agent"]) if data["sub_agent"] else "",
                    sub_agent_phone=data["sub_agent"].phone if data["sub_agent"] else "")
                if clone_source:
                    snapshot['cloned_from_booking_id'] = clone_source.pk
                    snapshot['source_quote_id'] = clone_source.source_quote_id
                if deposit_once:
                    snapshot["deposit_usage"] = "once"
                stamp = {"fingerprint": fingerprint(snapshot), "user": request.user.pk, "key": entry["key"]}
                if request.POST.get("action") == "create":
                    try:
                        previous = signing.loads(request.POST.get("review_token", ""), salt="manual-review", max_age=3600)
                    except signing.BadSignature:
                        previous = None
                    if previous == stamp and request.POST.get("confirm_price") == "yes":
                        customer = data.get("existing_customer")
                        if customer is None:
                            fields = ("first_name", "last_name", "email", "phone_1", "phone_2", "phone_3", "country", "address", "preferred_language",
                                      "wants_invoice", "invoice_name", "invoice_tax_id", "invoice_address", "invoice_email")
                            customer = Customer.objects.create(**{name: data[name] for name in fields})
                        option.quote.customer = customer
                        booking = create_draft(option, data, result, snapshot, request.user)
                        actor = Employee.objects.filter(login_user=request.user).first()
                        Booking.objects.filter(pk=booking.pk).update(manual_entry_key=entry["key"], order_source=data["order_source"],
                            source_quote_id=clone_source.source_quote_id if clone_source else None,
                            salesperson_employee=actor if data["order_source"] == "SELF" else data["responsible"],
                            sub_agent=data["sub_agent"], flight_number=data["flight_number"], hotel_name=data["hotel_name"],
                            return_hotel_name=data["return_hotel_name"],
                            supplier_booking_number="")
                        return redirect("quotes:booking_detail", pk=booking.pk)
                    form.add_error(None, "Проверьте расчёт заново и подтвердите сумму: данные или тариф изменились.")
                token = signing.dumps(stamp, salt="manual-review")
            except forms.ValidationError as error:
                form.add_error(None, error)
    return render(request, "bookings/from_offer.html", {
        "manual_entry": True, "form": form, "result": result, "review_token": token,
        "clone_source": clone_source,
        "deposit_form": deposit_form, "deposit_pending": deposit_pending, "deposit_once": deposit_once,
        "active_menu": "orders", "customers": Customer.objects.all(), "delta": None,
        "group_suppliers": {str(group.pk): str(group.supplier_id) for group in form.fields["vehicle_group"].queryset},
    })

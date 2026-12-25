from django.utils.translation import gettext_lazy as _
"""Operator review of current prices before converting an offer into a draft."""
import copy
import hashlib
import json
from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from config.rental_duration import calculate_rental_days
from config.driver_fees import YOUNG_DRIVER_CODES
from employees.models import Employee
from suppliers.models import PriceList, Supplier, SupplierLocation, VehicleGroup
from quotes.forms import FirstInquiryForm
from quotes.airport_pickup import airport_code_for_city
from quotes.child_seat_details import child_seat_age
from quotes.models import Quote, QuoteOption
from quotes.services import calculate_quote_options, _active_extra_rate, _quoted_extra_price
from decimal import Decimal
from quotes.views import _quote_form_initial
from .models import Booking, BookingDriver, BookingExtra, BookingHistoryEvent
from .missing_data import MissingDepositForm, new_deposit_form, apply_deposit


class BookingFromOfferForm(FirstInquiryForm):
    driver_detail_mode = forms.CharField(required=False, initial='conditional', widget=forms.HiddenInput)
    vehicle_note = forms.CharField(label=_("Примечание к автомобилю (например, SEDAN)"), max_length=200, required=False)
    flight_number = forms.CharField(label=_("Номер рейса"), max_length=50, required=False)
    manual_adjustment_label = forms.CharField(label=_("Описание ручной доплаты"), max_length=200, required=False)
    manual_adjustment_amount = forms.DecimalField(label=_("Ручная доплата"), min_value=0, max_digits=10, decimal_places=2, required=False)
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        young_count = (self.initial.get("young_driver_quantity", 0)
                       if "YOUNG_DRIVER" in self.initial.get("extra_choices", []) else 0)
        declared_rows = (self.initial.get('driver_requirements') or {}).get('drivers', [])
        young_count = max(young_count, len(declared_rows))
        for index, row in enumerate(declared_rows, 1):
            self.initial.setdefault(f'driver_{index}_age', row['age'])
            self.initial.setdefault(f'driver_{index}_license_months', row['license_months'])
        # Booking records identify each driver individually, instead of asking
        # for the aggregate count used while preparing an offer.
        self.fields["extra_choices"].choices = [
            choice for choice in self.fields["extra_choices"].choices
            if choice[0] != "YOUNG_DRIVER"
        ]
        self.initial["extra_choices"] = [
            code for code in self.initial.get("extra_choices", []) if code != "YOUNG_DRIVER"
        ]
        field_order = list(self.fields)
        field_order.remove("flight_number")
        field_order.insert(field_order.index("pickup_address") + 1, "flight_number")
        self.order_fields(field_order)
        self.fields["driver_count"].max_value = 20
        count_value = self.data.get("driver_count") if self.is_bound else self.initial.get("driver_count", 2)
        try:
            minimum = 1 if "entry_token" in self.fields else 2
            driver_count = min(max(int(count_value), minimum), 20)
        except (TypeError, ValueError):
            driver_count = 1
        for index in range(1, driver_count + 1):
            self.fields[f'driver_{index}_age'] = forms.IntegerField(label=_('Возраст на дату получения, полных лет'), min_value=18, max_value=100, required=False)
            self.fields[f'driver_{index}_license_months'] = forms.IntegerField(label=_('Стаж на дату получения, полных месяцев'), min_value=0, max_value=1019, required=False)
            self.fields[f"driver_{index}_name"] = forms.CharField(
                label=f"Водитель {index} — имя и фамилия латиницей",
                max_length=201,
                required=False,
            )
            self.fields[f"driver_{index}_young"] = forms.BooleanField(
                label=_("Младше 24 лет или стаж менее 12 месяцев"),
                required=False,
                initial=index <= young_count,
                widget=forms.CheckboxInput(attrs={'data-booking-exception': ''}),
            )
            if not self.is_bound or self.data.get('driver_detail_mode') == 'conditional':
                marked = (self.fields[f'driver_{index}_young'].to_python(self.data.get(f'driver_{index}_young'))
                          if self.is_bound else index <= young_count)
                for suffix in ('age', 'license_months'):
                    self.fields[f'driver_{index}_{suffix}'].required = marked
                    self.fields[f'driver_{index}_{suffix}'].disabled = not marked
        self.driver_name_fields = [self[f"driver_{index}_name"] for index in range(1, driver_count + 1)]
        declaration = self.initial.get('driver_requirements') or {}
        if declaration.get('exception') and not declaration.get('drivers'):
            # Legacy generic flags need the individual booking fields below.
            self.initial['driver_requirements'] = {}
        self.driver_fields = [
            (self[f"driver_{index}_name"], self[f'driver_{index}_young'], self[f'driver_{index}_age'], self[f'driver_{index}_license_months'])
            for index in range(1, driver_count + 1)
        ]
        selected_extras = (
            self.data.getlist("extra_choices")
            if self.is_bound else self.initial.get("extra_choices", [])
        )
        seat_count_value = (
            self.data.get("child_seat_quantity")
            if self.is_bound else self.initial.get("child_seat_quantity", 0)
        )
        try:
            seat_count = min(max(int(seat_count_value), 0), 10)
        except (TypeError, ValueError):
            seat_count = 0
        if "CHILD_SEAT" not in selected_extras:
            seat_count = 0
        self.child_seat_fields = []
        for index in range(1, seat_count + 1):
            fields = []
            for suffix, label, max_length in (
                ("age", "Возраст ребёнка", 30),
                ("height", "Рост ребёнка (см)", 30),
                ("weight", "Вес ребёнка (кг)", 30),
                ("type_number", "Тип или номер кресла", 100),
            ):
                name = f"child_seat_{index}_{suffix}"
                self.fields[name] = forms.CharField(
                    label=label, max_length=max_length, required=False,
                )
                fields.append(self[name])
            self.child_seat_fields.append(fields)
        groups = self.fields.pop("vehicle_groups").queryset
        if "entry_token" not in self.fields:
            selected_group = self.data.get("vehicle_group") if self.is_bound else self.initial.get("vehicle_group")
            if selected_group:
                groups = VehicleGroup.objects.filter(Q(pk__in=groups.values("pk")) | Q(pk=selected_group)).distinct()
        self.fields.pop("vehicle_classes")
        self.fields.pop("suppliers")
        # A booking selects a specific supplier group, not a quote search filter.
        self.fields.pop("transmission_filter")
        self.fields["vehicle_group"] = forms.ModelChoiceField(
            label=_("Автомобиль и фирма"), queryset=groups,
        )
        for name in ("pickup_date", "return_date"):
            self.fields[name].input_formats = ["%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y"]
            self.fields[name].widget = forms.DateInput(format="%d.%m.%Y", attrs={"placeholder": "ДД.ММ.ГГГГ", "autocomplete": "off"})

    def clean(self):
        if self.data.get('driver_detail_mode') == 'conditional':
            # Named driver checkboxes replace the offer's aggregate declaration.
            self.cleaned_data['driver_requirements'] = {}
        data = super().clean()
        if data.get('driver_detail_mode') == 'conditional':
            from config.driver_eligibility import conditional_driver_details
            try:
                data['driver_requirements'] = conditional_driver_details(data, data.get('driver_count') or 1)
            except ValueError:
                self.add_error(None, _('Заполните возраст и стаж только у отмеченных молодых или новых водителей.'))
            for index in range(1, (data.get('driver_count') or 1) + 1):
                if not data.get(f'driver_{index}_young'):
                    data[f'driver_{index}_age'] = data[f'driver_{index}_license_months'] = None
        label, amount = data.get("manual_adjustment_label", "").strip(), data.get("manual_adjustment_amount")
        if bool(label) != (amount is not None and amount != 0):
            self.add_error("manual_adjustment_label" if not label else "manual_adjustment_amount", "Заполните описание и сумму ручной доплаты.")
        data["child_seat_details"] = [
            {
                "age": data.get(f"child_seat_{index}_age", "").strip(),
                "height": data.get(f"child_seat_{index}_height", "").strip(),
                "type_number": data.get(f"child_seat_{index}_type_number", "").strip(),
                **({'weight': data[f'child_seat_{index}_weight'].strip()} if data.get(f'child_seat_{index}_weight', '').strip() else {}),
            }
            for index in range(1, len(self.child_seat_fields) + 1)
        ]
        return data

class OperatorBookingFromOfferForm(BookingFromOfferForm):
    agreed_total_gross = forms.DecimalField(
        label=_("Согласованная итоговая цена"),
        help_text=_("За весь заказ, с НДС и выбранными услугами. Депозит отдельно. Оставьте поле пустым для расчёта по тарифу."),
        required=False, min_value=0, max_digits=12, decimal_places=2, localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["vehicle_group"]
        field.queryset = VehicleGroup.objects.filter(
            Q(pk__in=field.queryset.values("pk")) | Q(
                is_active=True, show_in_offers=True, supplier__status=Supplier.Status.ACTIVE,
                comparison_classes__isnull=False,
            ),
        ).distinct().select_related("supplier")


def extra_calculation_errors(result):
    """Explain every unresolved service without changing the calculation."""
    labels = dict(FirstInquiryForm.EXTRA_CHOICES)
    errors = []
    for code in result.get("unavailable_requests", []):
        label = labels.get(code, code)
        errors.append(
            f"{label}: у поставщика «{result['supplier'].supplier_name}» нет доступной услуги в базе. "
            "Уточните её доступность и добавьте услугу в базу либо снимите её выбор."
        )
    for line in result.get("extra_lines", []):
        if line.get("warning"):
            name = line["extra"].name if line.get("extra") else line["name"]
            errors.append(
                f"{name}: {line['warning']}. "
                "Проверьте тариф этой услуги на выбранные даты и срок аренды."
            )
    return list(dict.fromkeys(errors))


def rental_price_from_agreed_total(total, extras_total, surcharge):
    rental_price = total - extras_total - surcharge
    if rental_price < 0:
        raise forms.ValidationError(_("Согласованная цена меньше суммы услуг и доплат. Проверьте сумму или состав заказа."))
    return rental_price


def calculate(option, data):
    inquiry = copy.copy(option.quote)
    agreed_total = data.get("agreed_total_gross")
    from .tariff_protection import protected_quote_tariff
    if (getattr(option, 'vehicle_group_id', None)
            and data['vehicle_group'].supplier_id == option.vehicle_group.supplier_id
            and not getattr(inquiry, 'protected_price_list_id', None)):
        try:
            inquiry.protected_price_list_id = protected_quote_tariff(option)
        except forms.ValidationError:
            if agreed_total is None:
                raise
    inquiry.sub_agent = data.get("sub_agent")
    inquiry.sub_agent_id = inquiry.sub_agent.pk if inquiry.sub_agent else None
    for field in ("pickup_datetime", "return_datetime", "pickup_city", "return_city",
                  "pickup_service", "return_service", "pickup_address", "return_address",
                  "driver_count", "cross_border_requested", "rental_country", "driver_requirements"):
        setattr(inquiry, field, data.get(field, getattr(inquiry, field, 'PL')))
    inquiry.rental_days = calculate_rental_days(inquiry.pickup_datetime, inquiry.return_datetime)
    inquiry.driver_requirements = data.get('driver_requirements') or option.quote.driver_requirements
    if any(data.get(f'driver_{index}_age') is not None for index in range(1, data['driver_count'] + 1)):
        inquiry.driver_requirements = inquiry.driver_requirements or {'exception': False, 'drivers': []}
    inquiry.extra_requests = {
        code: data["child_seat_quantity"] if code == "CHILD_SEAT" else 1
        for code in data["extra_choices"]
    }
    if data.get('driver_detail_mode') != 'conditional':
        rows = []
        for index in range(1, data['driver_count'] + 1):
            age, months = data.get(f'driver_{index}_age'), data.get(f'driver_{index}_license_months')
            if age is not None and months is not None:
                from config.driver_eligibility import validate_driver_profile
                try:
                    validate_driver_profile(age, months)
                except ValueError as error:
                    raise forms.ValidationError(str(error))
            if inquiry.driver_requirements.get('exception') and (age is None or months is None):
                raise forms.ValidationError(_('Укажите возраст и стаж каждого водителя на дату получения автомобиля.'))
            if age is not None and months is not None and (age < 24 or months < 12):
                rows.append({'age': age, 'license_months': months})
        if inquiry.driver_requirements:
            from config.driver_eligibility import validate_driver_details
            try:
                inquiry.driver_requirements = validate_driver_details({'exception': bool(rows), 'drivers': rows}, data['driver_count'])
            except ValueError as error:
                raise forms.ValidationError(str(error))
            data['driver_requirements'] = inquiry.driver_requirements
    young_count = 0 if inquiry.driver_requirements else sum(bool(data.get(f"driver_{index}_young")) for index in range(1, data["driver_count"] + 1))
    if young_count:
        young_extra = data["vehicle_group"].supplier.extras.filter(
            is_active=True, extra_code__in=YOUNG_DRIVER_CODES
        ).order_by("pk").first()
        if young_extra:
            inquiry.extra_requests[young_extra.extra_code] = young_count
        else:
            raise forms.ValidationError(_('Нет подтверждённого тарифа для молодых/новых водителей. Настройте услугу у выбранной фирмы; ручная доплата её не заменяет.'))
    results = calculate_quote_options(inquiry, vehicle_group=data["vehicle_group"], price_vehicle=agreed_total is None)
    if results and results[0].get('driver_ineligible'):
        raise forms.ValidationError(results[0]['reason'])
    if not results or not results[0]["available"]:
        if results and "agreed_total_gross" in data:
            if results[0].get("missing_vehicle_rate"):
                raise forms.ValidationError(_("Нет действующего тарифа. Укажите согласованную итоговую цену для этого заказа."))
            if results[0].get("reason"):
                raise forms.ValidationError(results[0]["reason"])
        raise forms.ValidationError("Нет действующего тарифа для выбранной машины и дат. Заказ не создан.")
    result = results[0]
    if agreed_total is not None and getattr(option, "supplier_id", None) == result["supplier"].pk:
        result["currency"] = option.currency
    data['cross_border_requested'] = result.get('cross_border_requested', data['cross_border_requested'])
    manual_amount = data.get("manual_adjustment_amount") or Decimal("0.00")
    if manual_amount:
        result["manual_adjustment_label"] = data["manual_adjustment_label"]
        result["manual_adjustment_amount"] = manual_amount
        result["total"] += manual_amount
    # Apply the booking register's existing after-hours rules in the review too.
    probe = Booking(supplier=result["supplier"], pickup_datetime=inquiry.pickup_datetime,
                    return_datetime=inquiry.return_datetime)
    locations = {}
    for side in ("pickup", "return"):
        locations[side] = None
        if data[f"{side}_service"] == "AIRPORT":
            airport_code = airport_code_for_city(data[f"{side}_city"])
            locations[side] = SupplierLocation.objects.filter(
                supplier=result["supplier"], is_active=True,
                location_type="AIRPORT", **{f"supports_{side}": True},
            ).filter(Q(airport_code=airport_code) if airport_code else Q(city__iexact=data[f"{side}_city"])).first()
    result["locations"] = locations
    night_count = sum(probe._needs_after_hours_charge(data[f"{side}_datetime"], locations[side])
                      for side in ("pickup", "return"))
    if night_count:
        for extra in result["supplier"].extras.filter(is_active=True, extra_code__in=("NIGHT_SERVICE", "OUT_OF_HOURS")):
            if any(line.get("extra") == extra for line in result["extra_lines"]):
                continue
            rate = _active_extra_rate(extra, timezone.localtime(inquiry.pickup_datetime).date(), inquiry.rental_days)
            if rate is None:
                raise forms.ValidationError("Нет тарифа на обслуживание вне рабочих часов.")
            price = _quoted_extra_price(extra, rate, Decimal(inquiry.rental_days), Decimal(night_count))
            result["extra_lines"].append(dict(extra=extra, rate=rate, quantity=Decimal(night_count), price=price, name=extra.name))
            result["extras_total"] += price
            result["total"] += price
    errors = extra_calculation_errors(result)
    if errors:
        raise forms.ValidationError(errors)
    codes = {line["extra"].extra_code for line in result["extra_lines"]}
    if inquiry.cross_border_requested and "CROSS_BORDER" not in codes:
        raise forms.ValidationError("Нет тарифа на выезд за границу. Уточните условия перед созданием заказа.")
    if inquiry.driver_count > 2 and "ADDITIONAL_DRIVER" not in codes:
        raise forms.ValidationError("Нет тарифа для дополнительных водителей.")
    if any(line["rate"].currency != result["currency"] for line in result["extra_lines"]):
        raise forms.ValidationError("Валюта добавок отличается от валюты аренды. Проверьте тарифы.")
    for line in result["extra_lines"]:
        if any(key in (line["rate"].formula_config or {}) for key in ("per_km_gross", "per_missing_liter_gross", "plus")):
            raise forms.ValidationError("Добавка требует дополнительных данных для расчёта. Уточните её тариф.")
    if agreed_total is not None:
        result["base"] = rental_price_from_agreed_total(agreed_total, result["extras_total"], manual_amount)
        result["agreed_total_gross"] = result["total"] = agreed_total
        # A manually agreed total already includes any partner surcharge.
        result["subagent_adjustment"] = Decimal("0.00")
        protected_id = getattr(inquiry, "protected_price_list_id", None)
        if protected_id:
            result["protected_price_list_version"] = (
                PriceList.objects.filter(pk=protected_id).values_list("version", flat=True).first() or ""
            )
    return result


def review_snapshot(option, data, result):
    values = {key: (value.pk if hasattr(value, "_meta") else value) for key, value in data.items() if key != "vehicle_group"}
    if values.get("agreed_total_gross") is None:
        values.pop("agreed_total_gross", None)
    values["vehicle_group"] = data["vehicle_group"].pk
    rate = result["vehicle_rate"]
    payload = {
        "option_id": option.pk, "quote_number": option.quote.quote_number,
        "original_total": str(option.total_price_gross), "original_currency": option.currency,
        "request": values, "total": str(result["total"]), "currency": result["currency"],
        "prepayment_notice": result.get('prepayment_notice', {}),
        "rental_country": result.get('rental_country', 'PL'),
        "rate_id": rate.pk if rate else None, "base": str(result["base"]),
        "deposit": str(result["deposit_amount"]), "deposit_currency": result["deposit_currency"],
        "locations": {side: location.pk if location else None for side, location in result["locations"].items()},
        "extras": [{"extra_id": line["extra"].pk, "rate_id": line["rate"].pk,
                    "quantity": str(line["quantity"]), "price": str(line["price"]),
                    "name": line["name"]} for line in result["extra_lines"]],
    }
    return json.loads(json.dumps(payload, cls=DjangoJSONEncoder))


def fingerprint(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def _draft_values(option, data, result, snapshot):
    from quotes.country_rules import location_country_name
    agreed_price = "agreed_total_gross" in result
    values = dict(customer=option.quote.customer,
                      pickup_country=location_country_name(data['pickup_city']),
                      return_country=location_country_name(data['return_city']),
                      source_quote_snapshot=snapshot, supplier=result["supplier"],
                      vehicle_group=result["group"], currency=result["currency"],
                      pickup_datetime=data["pickup_datetime"], return_datetime=data["return_datetime"],
                      rental_country=data.get('rental_country','PL'),
                      referral_contact=data.get('referral_contact', getattr(option.quote, 'referral_contact', None)),
                      sub_agent=data.get("sub_agent"),
                      manual_vehicle_price_gross=result["base"] if agreed_price else None,
                      manual_price_override_reason="Agreed total entered by the operator" if agreed_price else "",
                      order_source="SUBAGENT" if data.get("sub_agent") else "SELF")
    labels = dict(FirstInquiryForm.SERVICE_CHOICES)
    for side in ("pickup", "return"):
        values[f'{side}_location'] = result['locations'][side]
        values[f'{side}_location_text'] = f"{data[side + '_city']} — {labels[data[side + '_service']]}"
        values[f'{side}_address'] = data[f'{side}_address']
    return values


def _draft_extras(booking, result):
    entries = []
    for line in result["extra_lines"]:
        rate, extra = line["rate"], line["extra"]
        entries.append(BookingExtra(
            booking=booking, extra=extra, rate=rate, quantity=line["quantity"],
            customer_visible_name=extra.name, supplier_visible_name=extra.name,
            calculation_type_snapshot=rate.calculation_type,
            unit_price_gross_snapshot=rate.amount_gross,
            minimum_amount_gross_snapshot=rate.minimum_amount_gross,
            maximum_amount_gross_snapshot=rate.maximum_amount_gross,
            calculated_price_gross=line["price"], currency_snapshot=rate.currency,
            formula_snapshot=rate.formula_config, is_mandatory_snapshot=extra.is_mandatory,
        ))
    return entries


def _reviewed_values(data, result):
    rate = result["vehicle_rate"]
    status = Booking.PriceCalculationStatus
    updates = {
        "vehicle_rate": rate, "vehicle_daily_rate_gross_snapshot": result["daily_rate"],
        "calculated_vehicle_price_gross": result["base"] if rate else Decimal("0.00"),
        "vehicle_price_gross": result["base"],
        "price_list_version_snapshot": rate.season.price_list.version if rate else result.get("protected_price_list_version", ""),
        "price_season_snapshot": result["season"], "price_day_range_snapshot": result["day_range"],
        "price_calculation_status": status.CALCULATED if rate else status.OVERRIDDEN,
        "customer_name_snapshot": " ".join(filter(None, [data["first_name"], data["last_name"]])),
        "wants_invoice_snapshot": data["wants_invoice"],
        "flight_number": data.get("flight_number", ""),
        "child_seat_details": data.get("child_seat_details", []),
        "subagent_price_adjustment_amount": result.get("subagent_adjustment", Decimal("0.00")),
        "manual_adjustment_label": data.get("manual_adjustment_label", ""),
        "manual_adjustment_amount": data.get("manual_adjustment_amount") or Decimal("0.00"),
    }
    for field in ("email", "phone_1", "phone_2", "phone_3", "country", "address"):
        updates[f"customer_{field}_snapshot"] = data[field]
    for field in ("invoice_name", "invoice_tax_id", "invoice_address", "invoice_email"):
        updates[f"{field}_snapshot"] = data[field]
    return updates


def _draft_drivers(booking, data, previous_drivers=()):
    drivers = []
    for index in range(1, data['driver_count'] + 1):
        full_name = data.get(f'driver_{index}_name', '').strip()
        if not full_name:
            continue
        parts = full_name.split(maxsplit=1)
        previous_driver = next((driver for driver in previous_drivers
            if f'{driver.first_name} {driver.last_name}'.strip().casefold() == full_name.casefold()), None)
        age, months = data.get(f'driver_{index}_age'), data.get(f'driver_{index}_license_months')
        marked = bool(data.get(f'driver_{index}_young'))
        if data.get('driver_requirements'):
            from config.driver_eligibility import assess_supplier_drivers
            marked = bool(age is not None and months is not None and (age < 24 or months < 12) and assess_supplier_drivers(booking.supplier,
                {'exception': True, 'drivers': [{'age': age, 'license_months': months}]}).charged_drivers)
        drivers.append(BookingDriver(
            booking=booking, first_name=parts[0], last_name=parts[1] if len(parts) > 1 else '',
            role='MAIN' if index == 1 else 'ADDITIONAL', display_order=index,
            young_driver_status=marked, age_at_pickup=age, license_months_at_pickup=months,
            phone_snapshot=previous_driver.phone_snapshot if previous_driver else '',
            customer=previous_driver.customer if previous_driver else None,
        ))
    return drivers


def preview_draft(option, data, result, snapshot):
    """Render the same supplier letter from the reviewed data without saving an order."""
    booking = Booking(**_draft_values(option, data, result, snapshot))
    booking._copy_customer_snapshot()
    for name, value in _reviewed_values(data, result).items():
        setattr(booking, name, value)
    booking.rental_days = calculate_rental_days(booking.pickup_datetime, booking.return_datetime)
    booking.total_price_gross = result['total']
    entries = _draft_extras(booking, result)
    for entry in entries:
        entry.quantity = Decimal(str(entry.quantity)).quantize(Decimal('0.01'))
    return booking, entries, _draft_drivers(booking, data)


def create_draft(option, data, result, snapshot, user, *, existing=None):
    """Called only inside the locked review transaction, after signed confirmation."""
    values = _draft_values(option, data, result, snapshot)
    actor = Employee.objects.filter(login_user=user).first() if user else None
    if existing is None:
        booking = Booking(source_quote=option.quote if option.quote.pk else None,
                          created_by_employee=actor, created_by_user=user, **values)
    else:
        booking = existing
        values.pop('order_source')
        for name, value in values.items():
            setattr(booking, name, value)
    booking._history_actor = actor
    booking.save()
    # Replace the automatically added extras with the reviewed rates and quantities.
    booking.extras.all().delete()
    BookingExtra.objects.bulk_create(_draft_extras(booking, result))
    Booking.objects.filter(pk=booking.pk).update(**_reviewed_values(data, result))
    booking.refresh_from_db()
    booking.recalculate_totals(confirmed_review=True)
    if "driver_1_name" in data:
        previous_drivers = list(booking.drivers.all()) if existing else []
        if existing:
            booking.drivers.all().delete()
        BookingDriver.objects.bulk_create(_draft_drivers(booking, data, previous_drivers))
    booking.log_history(BookingHistoryEvent.EventType.DETAILS_CHANGED,
                        ("Updated existing booking; current price confirmed" if existing else
                         f"Created from {option.quote.quote_number}; current price confirmed"),
                        changes={**snapshot, "operator_user_id": user.pk if user else None}, created_by=actor)
    return booking


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def from_offer(request, quote_number, option_id):
    # Serialize conversion and protect each confirmed form from a double submit.
    quote = get_object_or_404(Quote.objects.select_for_update(), quote_number=quote_number)
    from quotes.models import CustomerBookingLink
    customer_link = CustomerBookingLink.objects.select_for_update().filter(quote=quote).order_by('-created_at').first()
    additional_booking = request.POST.get('additional_booking') == 'yes' or request.GET.get('additional_booking') == 'yes'
    pending_review = customer_link and customer_link.state == CustomerBookingLink.OWNER_REVIEW
    if customer_link and customer_link.state in CustomerBookingLink.REVIEW_STATES:
        from .attention import visible_customer_requests
        if not visible_customer_requests(request.user).filter(pk=customer_link.pk).exists():
            raise PermissionDenied
        if customer_link.state == CustomerBookingLink.DISMISSED and not additional_booking:
            return redirect('quotes:customer_review', pk=customer_link.pk)
    if customer_link and customer_link.booking_id and not additional_booking:
        return redirect('quotes:booking_detail', pk=customer_link.booking_id)
    option = get_object_or_404(QuoteOption.objects.select_related("quote__customer"),
                             pk=option_id, quote=quote, is_included=True)
    initial = _quote_form_initial(quote)
    if customer_link and customer_link.draft_data and not additional_booking:
        draft = customer_link.draft_data
        initial.update({key: value for key, value in draft.items() if key.startswith('driver_')
                        or key.startswith('child_seat_') or key in ('pickup_address', 'return_address')})
        for index in range(1, min(int(quote.extra_requests.get('CHILD_SEAT', 0) or 0), 10) + 1):
            age = child_seat_age(draft, f'child_seat_{index}_')
            if age:
                initial[f'child_seat_{index}_age'] = age
        initial.update(phone_1=draft.get('phone', initial.get('phone_1', '')),
                       address=', '.join(filter(None, [draft.get('address'), draft.get('postcode')])),
                       flight_number=draft.get('flight', ''))
        if draft.get('driver_1_name'):
            initial['full_name'] = draft['driver_1_name']
        for index in range(1, min(int(draft.get('driver_count') or quote.driver_count), 20) + 1):
            # Older blocked submissions stored missing numbers as the string "None".
            # Django validates initial values even on disabled fields.
            for suffix in ('age', 'license_months'):
                key = f'driver_{index}_{suffix}'
                if initial.get(key) == 'None':
                    initial.pop(key)
            if f'driver_{index}_young' in draft:
                initial[f'driver_{index}_young'] = forms.BooleanField(required=False).to_python(draft[f'driver_{index}_young'])
                continue
            try:
                initial[f'driver_{index}_young'] = (int(draft[f'driver_{index}_age']) < 24
                    or int(draft[f'driver_{index}_license_months']) < 12)
            except (ValueError, KeyError, TypeError):
                initial[f'driver_{index}_young'] = True
    initial.update(vehicle_group=option.vehicle_group_id,
                   pickup_date=timezone.localtime(quote.pickup_datetime).date(),
                   return_date=timezone.localtime(quote.return_datetime).date(),
                   manual_adjustment_label=option.manual_adjustment_label,
                   manual_adjustment_amount=option.manual_adjustment_amount or None)
    form = OperatorBookingFromOfferForm(request.POST or None, initial=initial)
    result = snapshot = token = None
    deposit_form = None
    deposit_pending = False
    deposit_once = False
    if request.method == "POST" and form.is_valid():
        try:
            result = calculate(option, form.cleaned_data)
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
            elif request.POST.get("action") == "resolve_deposit":
                form.add_error(None, "Депозит уже заполнен в базе. Проверьте актуальное значение в расчёте.")
            if deposit_pending:
                raise forms.ValidationError("Укажите отсутствующий депозит перед созданием заказа.")
            snapshot = review_snapshot(option, form.cleaned_data, result)
            if deposit_once:
                snapshot["deposit_usage"] = "once"
            stamp = {"fingerprint": fingerprint(snapshot), "user": request.user.pk}
            if request.POST.get("action") == "create":
                try:
                    previous = signing.loads(request.POST.get("review_token", ""), salt="booking-review", max_age=3600)
                except signing.BadSignature:
                    previous = None
                valid_review = bool(
                    previous
                    and previous.get("fingerprint") == stamp["fingerprint"]
                    and previous.get("user") == stamp["user"]
                    and previous.get("nonce")
                )
                if valid_review and request.POST.get("confirm_price") == "yes":
                    existing = Booking.all_objects.filter(
                        source_quote=quote,
                        source_quote_snapshot__conversion_nonce=previous["nonce"],
                    ).first()
                    if existing:
                        return redirect("quotes:booking_detail", pk=existing.pk)
                    snapshot["conversion_nonce"] = previous["nonce"]
                    booking = create_draft(option, form.cleaned_data, result, snapshot, request.user)
                    if customer_link and not customer_link.booking_id:
                        customer_link.booking = booking
                        customer_link.state = 'MANUAL'
                        customer_link.save(update_fields=['booking', 'state'])
                    quote.status = Quote.Status.ACCEPTED
                    quote.save(update_fields=["status", "updated_at"])
                    return redirect("quotes:booking_detail", pk=booking.pk)
                form.add_error(None, "Проверьте актуальный расчёт и подтвердите его. Данные или тариф могли измениться.")
            stamp["nonce"] = uuid4().hex
            token = signing.dumps(stamp, salt="booking-review")
        except forms.ValidationError as error:
            form.add_error(None, error)
    changed = result and (result["total"] != option.total_price_gross or result["currency"] != option.currency)
    delta = result["total"] - option.total_price_gross if result and result["currency"] == option.currency else None
    return render(request, "bookings/from_offer.html", {
        "form": form, "option": option, "quote": quote, "result": result,
        'additional_booking': additional_booking,
        'customer_draft': bool(customer_link and customer_link.draft_data),
        'pending_review': customer_link if pending_review and not additional_booking else None,
        'customer_review_message': customer_link.draft_data.get('review_message', '') if customer_link else '',
        "review_token": token, "changed": changed, "delta": delta, "active_menu": "orders",
        "deposit_form": deposit_form, "deposit_pending": deposit_pending, "deposit_once": deposit_once,
    })

from django.utils.translation import gettext_lazy as _
from django import forms
from quotes.date_widgets import DottedDateInput
from django.db.models import Q, Value
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone
from suppliers.models import Supplier, VehicleComparisonClass, VehicleGroup, OfferCity, RentalCountry
from employees.models import SubAgent
from customers.models import ReferralContact
from .local_rental_modes import LocalRentalModeField, mode_choices, configure_modes, validate_mode


QUOTE_STATUS_LABELS = {
    "DRAFT": _("Черновик"), "SENT": _("Отправлена"), "ACCEPTED": _("Принята"),
    "REJECTED": _("Отклонена"), "CANCELLED": _("Отменена"), "CLOSED": _("Закрыта"),
}


def with_offer_transmission(groups):
    """Use the same catalogue corrections as the website inquiry importer."""
    return groups.annotate(offer_transmission=Coalesce(
        NullIf("websitevehiclegroup__transmission", Value("")), "transmission",
    ))


def filter_transmission(groups, mode):
    if mode in (VehicleGroup.Transmission.AUTOMATIC, VehicleGroup.Transmission.MANUAL):
        return with_offer_transmission(groups).filter(offer_transmission=mode)
    return groups


def offered_vehicle_groups(*, price_list_id=None):
    """Active groups with a usable rate, including groups sharing another rate."""
    rate = {
        'is_active': True,
        'season__is_active': True,
        'day_range__is_active': True,
    }
    if price_list_id is None:
        rate['season__price_list__status'] = 'ACTIVE'
    else:
        rate['season__price_list_id'] = price_list_id
    own = Q(**{f'rates__{key}': value for key, value in rate.items()})
    shared = Q(**{f'rate_source_group__rates__{key}': value for key, value in rate.items()})
    return VehicleGroup.objects.filter(
        own | shared, is_active=True, show_in_offers=True, supplier__status=Supplier.Status.ACTIVE,
    ).distinct()


class QuoteListFilterForm(forms.Form):
    q = forms.CharField(label=_("Поиск"), required=False, max_length=200,
                        widget=forms.TextInput(attrs={"placeholder": "Номер, клиент, email или телефон"}))
    status = forms.ChoiceField(label=_("Статус"), required=False,
                              choices=[("", "Все статусы"), *QUOTE_STATUS_LABELS.items()])
    pickup_from = forms.DateField(label=_("Получение с"), required=False,
                                 widget=DottedDateInput())
    pickup_to = forms.DateField(label=_("Получение до"), required=False,
                               widget=DottedDateInput())

    def clean(self):
        data = super().clean()
        start, end = data.get("pickup_from"), data.get("pickup_to")
        if start and end and start > end:
            self.add_error("pickup_to", "Конец периода должен быть не раньше начала.")
        return data


VEHICLE_GROUP_SECTIONS = (
    ("SMALL", "Малые автомобили"),
    ("MEDIUM", "Средние автомобили"),
    ("SUV", "SUV"),
    ("LARGE_SUV", "Большие SUV"),
    ("SEVEN_SEAT", "7 мест (5+2)"),
    ("NINE_SEAT", "Минибус 9 мест"),
    ("PREMIUM_SEDAN", "Премиум-седаны"),
    ("PREMIUM_SUV", "Премиум-SUV"),
    ("OTHER", "Другие / грузовые"),
)


def vehicle_group_section(group):
    if group.seats == 9:
        return "NINE_SEAT"
    if group.category in dict(VEHICLE_GROUP_SECTIONS):
        return group.category
    class_codes = {item.code for item in group.comparison_classes.all()}
    text = f"{group.group_code} {group.group_name}".upper()
    if "PREMIUM_SUV_AUTO" in class_codes or "SUV PREMIUM" in text or "SUV LUX" in text or group.group_code in {"RGAR", "PFBD", "LFBD", "PFAH", "LFAR"}:
        return "PREMIUM_SUV"
    if "PREMIUM_SEDAN_AUTO" in class_codes or "PREMIUM" in text or group.group_code in {"RLAR", "PLAH", "FCAH", "PLAR"}:
        return "PREMIUM_SEDAN"
    if "SUV_7_AUTO" in class_codes or "7 SEAT" in text or "7-OS" in text or group.group_code in {"SVAR", "SVAD"}:
        return "SEVEN_SEAT"
    if "PASSENGER_VAN_AUTO" in class_codes or "9 SEAT" in text or "9 OS" in text or "8 OS" in text or group.group_code in {"FVMR", "FVAR", "PVMD", "PVAD"}:
        return "NINE_SEAT"
    if "SUV_BIG_AUTO" in class_codes or "SUV BIG" in text or "SUV LARGE" in text:
        return "LARGE_SUV"
    if any("SUV" in code for code in class_codes) or "SUV" in text or "CROSSOVER" in text:
        return "SUV"
    if class_codes & {"B_MANUAL", "B_AUTO"} or group.group_code == "MCMR":
        return "SMALL"
    if any(code.startswith(("C_", "D_")) for code in class_codes) or group.group_code in {
        "CDMR", "CDAR", "CLMR", "CLAR", "CLAH", "CWMR", "CWAR", "DLAR", "SWAR", "SLAR",
    }:
        return "MEDIUM"
    return "OTHER"

class VehicleGroupCheckboxes(forms.CheckboxSelectMultiple):
    template_name = "quotes/widgets/vehicle_groups.html"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        sections = []
        for section_name, options, _index in context["widget"]["optgroups"]:
            columns = {supplier: [] for supplier in dict.fromkeys(self.suppliers_by_group.values())}
            for option in options:
                supplier = self.suppliers_by_group[str(option["value"])]
                option["attrs"]["data-supplier-id"] = self.supplier_ids_by_group[str(option["value"])]
                option["attrs"]["data-transmission"] = self.transmissions[str(option["value"])]
                columns.setdefault(supplier, []).append(option)
            sections.append({"name": section_name, "columns": columns.items()})
        context["widget"]["sections"] = sections
        return context


class FirstInquiryForm(forms.Form):
    LANGUAGE_CHOICES = [
        ("Hebrew", "עברית — иврит"),
        ("Russian", "Русский"),
        ("English", "English"),
        ("Polish", "Polski"),
    ]
    CITY_CHOICES = [
        ("", "Выберите город"),
        ("OTHER", "Другой город / страна"),
    ] + [
        (city, city) for city in (
            "Warszawa", "Kraków", "Katowice", "Gdańsk", "Lublin", "Łódź",
            "Modlin", "Olsztyn", "Poznań", "Rzeszów", "Szczecin", "Wrocław",
            "Radom", "Bydgoszcz", "Prague", "Pardubice",
        )
    ]
    SERVICE_CHOICES = [
        ("AIRPORT", "Аэропорт"),
        ("ADDRESS", "Доставка по адресу клиента"),
        ("CITY_BRANCH", "Отдел в городе"),
    ]
    EXTRA_CHOICES = [
        ("YOUNG_DRIVER", "Новый или молодой водитель — права менее 6 месяцев или возраст младше 24 лет"),
        ("CHILD_SEAT", "Детское кресло / бустер"),
        ("SNOW_CHAINS", "Цепи для снега"),
        ("NAVIGATION", "GPS / навигация"),
        ("WIFI_ROUTER", "Wi-Fi роутер"),
    ]
    TIME_CHOICES = [
        (f"{hour:02d}:{minute:02d}", f"{hour:02d}:{minute:02d}")
        for hour in range(24) for minute in (0, 30)
    ]
    full_name = forms.CharField(label=_("Имя и фамилия"), max_length=200, required=False)
    # Keep the old fields accepted for saved drafts and older integrations. They are
    # no longer shown on the form; clean() fills them from the single full-name field.
    first_name = forms.CharField(required=False, widget=forms.HiddenInput)
    last_name = forms.CharField(required=False, widget=forms.HiddenInput)
    email = forms.EmailField(label=_("E-mail"), required=False)
    phone_1 = forms.CharField(label=_("Телефон"), max_length=30, required=False)
    phone_2 = forms.CharField(label=_("Телефон 2"), max_length=30, required=False)
    phone_3 = forms.CharField(label=_("Телефон 3"), max_length=30, required=False)
    country = forms.CharField(label=_("Страна"), max_length=100, required=False)
    preferred_language = forms.ChoiceField(
        label=_("Язык клиента"), choices=LANGUAGE_CHOICES, initial="Hebrew", required=False
    )
    sub_agent = forms.ModelChoiceField(
        label=_("Субагент"), queryset=SubAgent.objects.none(), required=False,
        help_text=_("Оставьте пустым для прямого клиента."),
    )
    address = forms.CharField(label=_("Адрес проживания"), max_length=255, required=False)
    wants_invoice = forms.BooleanField(label=_("Клиент хочет инвойс"), required=False)
    invoice_name = forms.CharField(label=_("Название / имя для инвойса"), max_length=200, required=False)
    invoice_tax_id = forms.CharField(label=_("NIP / налоговый номер"), max_length=50, required=False)
    invoice_address = forms.CharField(label=_("Адрес для инвойса"), max_length=255, required=False)
    invoice_email = forms.EmailField(label=_("E-mail для инвойса"), required=False)

    pickup_date = forms.DateField(
        label=_("Дата получения"),
        input_formats=["%d.%m.%Y", "%d-%m-%Y"],
        widget=forms.TextInput(attrs={"placeholder": "ДД.ММ.ГГГГ", "autocomplete": "off"}),
    )
    pickup_time = forms.ChoiceField(label=_("Время получения"), choices=TIME_CHOICES, initial="10:00")
    return_date = forms.DateField(
        label=_("Дата возврата"),
        input_formats=["%d.%m.%Y", "%d-%m-%Y"],
        widget=forms.TextInput(attrs={"placeholder": "ДД.ММ.ГГГГ", "autocomplete": "off"}),
    )
    return_time = forms.ChoiceField(label=_("Время возврата"), choices=TIME_CHOICES, initial="10:00")
    pickup_city = forms.ChoiceField(label=_("Город получения"), choices=CITY_CHOICES)
    pickup_service = forms.ChoiceField(label=_("Способ получения"), choices=SERVICE_CHOICES)
    pickup_address = forms.CharField(label=_("Адрес получения"), max_length=300, required=False)
    return_city = forms.ChoiceField(label=_("Город возврата"), choices=CITY_CHOICES)
    return_service = forms.ChoiceField(label=_("Способ возврата"), choices=SERVICE_CHOICES)
    return_address = forms.CharField(label=_("Адрес возврата"), max_length=300, required=False)
    pickup_other_country = forms.CharField(label=_("Страна получения"), max_length=100, required=False)
    pickup_other_city = forms.CharField(label=_("Город / место получения"), max_length=150, required=False)
    return_other_country = forms.CharField(label=_("Страна возврата"), max_length=100, required=False)
    return_other_city = forms.CharField(label=_("Город / место возврата"), max_length=150, required=False)
    vehicle_classes = forms.ModelMultipleChoiceField(
        label=_("Классы автомобилей"),
        queryset=VehicleComparisonClass.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )
    transmission_filter = forms.ChoiceField(
        label=_("Коробка передач"), initial=VehicleGroup.Transmission.AUTOMATIC,
        choices=[(VehicleGroup.Transmission.AUTOMATIC, "Только автомат"),
                 (VehicleGroup.Transmission.MANUAL, "Только ручная коробка"),
                 ("ANY", "Автомат и ручная")],
        widget=forms.RadioSelect, required=False,
    )
    vehicle_groups = forms.ModelMultipleChoiceField(
        label=_("Категории автомобилей поставщиков"),
        queryset=VehicleGroup.objects.none(),
        widget=VehicleGroupCheckboxes,
    )
    suppliers = forms.ModelMultipleChoiceField(
        label=_("Рассчитать предложения фирм"),
        queryset=Supplier.objects.none(),
        widget=forms.CheckboxSelectMultiple,
    )
    driver_count = forms.IntegerField(label=_("Количество водителей"), min_value=1, initial=1)
    cross_border_requested = forms.BooleanField(label=_("Выезд за границу"), required=False)
    referral_contact = forms.ModelChoiceField(queryset=ReferralContact.objects.all(), required=False,
        label=_('Кто обратился'), empty_label=_('Сам клиент'), help_text=_('Контакт для учёта обращений. Комиссия не включается.'))
    rental_country = forms.ChoiceField(label=_('Страна аренды'),choices=[('PL','Польша'),('CZ','Чехия')],initial='PL',required=False,
        help_text=_('Меняется вручную. Страны получения и возврата определяются по городам отдельно.'))
    local_rental_branch = LocalRentalModeField(queryset=mode_choices(), required=False,
        label=_('Режим оферты'), empty_label=_('Обычная аренда — Польша по умолчанию'))
    extra_choices = forms.MultipleChoiceField(
        label=_("Дополнительные услуги"),
        choices=EXTRA_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    child_seat_quantity = forms.IntegerField(
        label=_("Количество детских кресел"),
        min_value=1,
        max_value=9,
        initial=1,
        required=False,
    )
    driver_requirements = forms.JSONField(required=False, widget=forms.HiddenInput)
    young_driver_quantity = forms.IntegerField(
        label=_("Количество новых или молодых водителей"), min_value=1,
        initial=1, required=False,
        help_text=_("Заполните, если отмечен новый или молодой водитель. Каждый человек считается один раз."),
    )
    customer_notes = forms.CharField(
        label=_("Что написал клиент"), required=False, widget=forms.Textarea(attrs={"rows": 4})
    )
    internal_notes = forms.CharField(
        label=_("Моя заметка"), required=False, widget=forms.Textarea(attrs={"rows": 3})
    )

    def __init__(self, *args, **kwargs):
        self.pricing_only = kwargs.pop("pricing_only", False)
        super().__init__(*args, **kwargs)
        configure_modes(self)
        if 'rental_country' in self.fields:
            self.fields['rental_country'].choices=[(code, _(name)) for code, name in RentalCountry.objects.filter(is_active=True).values_list('code','name')]
        all_cities = list(OfferCity.objects.all())
        cities = [city for city in all_cities if city.is_active]
        from .country_rules import country_code
        countries = list(RentalCountry.objects.all())
        country_names = {country.code: country.name for country in countries}
        self.city_countries = {city.name: str(_(country_names.get(country_code(city.country, countries=countries), city.country))) for city in cities}
        from .location_catalog import city_choices as handover_city_choices
        city_choices = handover_city_choices(self.CITY_CHOICES, all_cities)
        for name in ("pickup_city", "return_city"):
            self.fields[name].choices = city_choices
        self.foreign_city_names = [city.name for city in cities
            if country_code(city.country, countries=countries) != 'PL' and city.cross_border_required]
        # Keep exact times from existing offers and imported enquiries, without
        # offering hundreds of minute choices for normal manual entry.
        for name in ("pickup_time", "return_time"):
            value = self.data.get(name) if self.is_bound else self.initial.get(name)
            if value and value not in dict(self.TIME_CHOICES):
                try:
                    from datetime import time
                    parsed = time.fromisoformat(value)
                except (ValueError, TypeError):
                    continue
                if parsed.strftime("%H:%M") == value:
                    self.fields[name].choices = sorted([*self.TIME_CHOICES, (value, value)])
        if self.is_bound:
            self.data = self.data.copy()
            selected = (self.data.getlist("extra_choices") if hasattr(self.data, "getlist")
                        else self.data.get("extra_choices", []))
            for code, field in (("CHILD_SEAT", "child_seat_quantity"),
                                ("YOUNG_DRIVER", "young_driver_quantity")):
                if code not in selected:
                    self.data.pop(field, None)
        self.fields["sub_agent"].queryset = SubAgent.objects.filter(is_active=True).order_by("name")
        self.fields["vehicle_classes"].queryset = VehicleComparisonClass.objects.filter(
            is_active=True
        ).order_by("display_order", "name")
        if not self.pricing_only:
            self._prepare_vehicle_picker()
        supplier_queryset = Supplier.objects.filter(status=Supplier.Status.ACTIVE).order_by(
            "supplier_name"
        )
        self.fields["suppliers"].queryset = supplier_queryset
        self.subagent_unavailable_supplier_ids = list(supplier_queryset.filter(
            subagent_pricing_method=Supplier.SubagentPricingMethod.UNAVAILABLE,
        ).values_list("pk", flat=True))
        if not self.is_bound and "suppliers" not in self.initial:
            self.initial["suppliers"] = list(supplier_queryset.values_list("pk", flat=True))
        for field_name in ("email", "phone_1", "phone_2", "phone_3"):
            self.fields[field_name].widget.attrs["autocomplete"] = (
                "email" if field_name == "email" else "tel"
            )
        known_cities = {value for value, _label in city_choices}
        for side in ("pickup", "return"):
            city = self.initial.get(f"{side}_city", "")
            if city and city not in known_cities:
                parts = [part.strip() for part in city.rsplit(",", 1)]
                self.initial[f"{side}_city"] = "OTHER"
                self.initial[f"{side}_other_city"] = parts[0]
                if len(parts) == 2:
                    self.initial[f"{side}_other_country"] = parts[1]
        if self.pricing_only:
            keep = {"suppliers", "transmission_filter", "sub_agent", "driver_count", "extra_choices",
                    "child_seat_quantity", "young_driver_quantity", "driver_requirements", "cross_border_requested", "rental_country", "local_rental_branch"}
            self.fields = {name: field for name, field in self.fields.items()
                           if name.startswith(("pickup_", "return_")) or name in keep}
        for field in self.fields.values():
            if isinstance(field, forms.ChoiceField) and not isinstance(field, forms.ModelChoiceField):
                field.choices = [(value, _(label)) for value, label in field.choices]

    def _prepare_vehicle_picker(self):
        field = self.fields["vehicle_groups"]
        field.queryset = with_offer_transmission(offered_vehicle_groups()).select_related(
            "supplier"
        ).prefetch_related("comparison_classes").order_by(
            "supplier__supplier_name", "display_order", "group_name"
        )
        grouped = {code: [] for code, _ in VEHICLE_GROUP_SECTIONS}
        widget = field.widget
        widget.suppliers_by_group = {}
        widget.supplier_ids_by_group = {}
        widget.transmissions = {}
        for group in field.queryset:
            grouped[vehicle_group_section(group)].append(
                (group.pk, f"{group.supplier_display_name} ({group.group_code})")
            )
            widget.suppliers_by_group[str(group.pk)] = group.supplier.supplier_name
            widget.supplier_ids_by_group[str(group.pk)] = str(group.supplier_id)
            widget.transmissions[str(group.pk)] = group.offer_transmission
        widget.choices = [(label, grouped[code]) for code, label in VEHICLE_GROUP_SECTIONS if grouped[code]]
        if not self.is_bound and self.initial.get("vehicle_groups"):
            modes = {widget.transmissions.get(str(pk)) for pk in self.initial["vehicle_groups"]}
            mode = next(iter(modes)) if len(modes) == 1 else None
            self.initial.setdefault("transmission_filter", mode if mode in ("AUTOMATIC", "MANUAL") else "ANY")

    def clean(self):
        cleaned = super().clean()
        from config.driver_eligibility import validate_driver_details
        try:
            cleaned['driver_requirements'] = validate_driver_details(cleaned.get('driver_requirements'), cleaned.get('driver_count') or 1)
        except ValueError as error:
            self.add_error('driver_requirements', str(error))
        cleaned['rental_country']=cleaned.get('rental_country') or 'PL'
        from .airport_location import airport_service_conflicts
        for side in airport_service_conflicts(cleaned):
            self.add_error(side+'_service', _('В адресе указан аэропорт. Выберите способ «Аэропорт», чтобы учесть аэропортовые сборы.'))
        if cleaned.get('local_rental_branch'):
            cleaned['rental_country'] = cleaned['local_rental_branch'].country.code
        full_name = (cleaned.get("full_name") or "").strip()
        if full_name:
            name_parts = full_name.split(maxsplit=1)
            cleaned["first_name"] = name_parts[0]
            cleaned["last_name"] = name_parts[1] if len(name_parts) > 1 else ""
        else:
            cleaned["first_name"] = (cleaned.get("first_name") or "").strip()
            cleaned["last_name"] = (cleaned.get("last_name") or "").strip()
        for side, label in (("pickup", "получения"), ("return", "возврата")):
            if cleaned.get(f"{side}_city") == "OTHER":
                country = cleaned.get(f"{side}_other_country", "").strip()
                city = cleaned.get(f"{side}_other_city", "").strip()
                if not country:
                    self.add_error(f"{side}_other_country", f"Укажите страну {label}.")
                if not city:
                    self.add_error(f"{side}_other_city", f"Укажите город или место {label}.")
                if country and city:
                    cleaned[f"{side}_city"] = f"{city}, {country}"
        groups = cleaned.get("vehicle_groups")
        suppliers = cleaned.get("suppliers")
        if cleaned.get("sub_agent"):
            if groups is not None and groups.filter(
                supplier__subagent_pricing_method=Supplier.SubagentPricingMethod.UNAVAILABLE,
            ).exists():
                self.add_error("vehicle_groups", "Выбранный поставщик не работает с сабагентами. Выберите другую группу.")
            if suppliers is not None:
                suppliers = suppliers.exclude(subagent_pricing_method=Supplier.SubagentPricingMethod.UNAVAILABLE)
                cleaned["suppliers"] = suppliers
        if groups is not None and suppliers is not None:
            groups = filter_transmission(groups.filter(supplier__in=suppliers), cleaned.get("transmission_filter"))
            cleaned['vehicle_groups']=groups
            if not self.pricing_only and not groups.exists():
                self.add_error('vehicle_groups', _('Выберите автомобиль у включённой фирмы.'))
            selected_supplier_ids = set(groups.values_list("supplier_id", flat=True))
            missing_ids = {supplier.pk for supplier in suppliers} - selected_supplier_ids
            comparison_ids = set(groups.values_list("comparison_classes__id", flat=True)) - {None}
            unmatched = [
                supplier for supplier in suppliers
                if supplier.pk in missing_ids and not VehicleGroup.objects.filter(
                    is_active=True, show_in_offers=True, supplier=supplier,
                    comparison_classes__id__in=comparison_ids,
                ).exists()
            ]
            if unmatched:
                cleaned["skipped_suppliers"] = [supplier.supplier_name for supplier in unmatched]
                cleaned["suppliers"] = suppliers.exclude(
                    pk__in=[supplier.pk for supplier in unmatched]
                )
        if not self.pricing_only and not any(cleaned.get(field) for field in ("email", "phone_1", "phone_2", "phone_3")):
            raise forms.ValidationError("Укажите хотя бы e-mail или номер телефона.")
        cleaned["preferred_language"] = cleaned.get("preferred_language") or "Hebrew"
        if cleaned['rental_country']=='PL' and any(cleaned.get(f"{side}_city") in self.foreign_city_names for side in ("pickup", "return")):
            cleaned["cross_border_requested"] = True
        elif cleaned['rental_country']!='PL':
            from .country_rules import location_country
            if any(location_country(cleaned.get(side+'_city','')) not in ('',cleaned['rental_country']) for side in ('pickup','return')):
                cleaned['cross_border_requested']=True
        validate_mode(cleaned, self.add_error)
        pickup_date = cleaned.get("pickup_date")
        if pickup_date and groups is not None:
            unavailable_groups = groups.filter(available_from__gt=pickup_date)
            if unavailable_groups.exists():
                self.add_error("vehicle_groups", "Для выбранной даты получения группа ещё недоступна: " +
                    "; ".join(f"{group.group_name} — с {group.available_from:%d.%m.%Y}" for group in unavailable_groups))
        pickup_time = cleaned.get("pickup_time")
        return_date = cleaned.get("return_date")
        return_time = cleaned.get("return_time")
        if pickup_date and pickup_time:
            pickup_time = __import__("datetime").time.fromisoformat(pickup_time)
            cleaned["pickup_datetime"] = timezone.make_aware(
                __import__("datetime").datetime.combine(pickup_date, pickup_time)
            )
        if return_date and return_time:
            return_time = __import__("datetime").time.fromisoformat(return_time)
            cleaned["return_datetime"] = timezone.make_aware(
                __import__("datetime").datetime.combine(return_date, return_time)
            )
        if cleaned.get("pickup_datetime") and cleaned.get("return_datetime"):
            if cleaned["return_datetime"] <= cleaned["pickup_datetime"]:
                self.add_error("return_date", "Возврат должен быть позже получения.")
        if "CHILD_SEAT" in cleaned.get("extra_choices", []):
            if not cleaned.get("child_seat_quantity"):
                self.add_error("child_seat_quantity", "Укажите количество детских кресел.")
        if "YOUNG_DRIVER" in cleaned.get("extra_choices", []):
            quantity = cleaned.get("young_driver_quantity")
            if not quantity:
                self.add_error("young_driver_quantity", "Укажите количество новых или молодых водителей.")
            elif quantity > cleaned.get("driver_count", 0):
                self.add_error("young_driver_quantity", "Количество не может превышать общее число водителей.")
        return cleaned

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from datetime import time

from django.db import models
from config.email_addresses import validate_email_addresses


class Supplier(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        INACTIVE = "INACTIVE", "Inactive"

    class SubagentPricingMethod(models.TextChoices):
        UNAVAILABLE = "UNAVAILABLE", "Не работает с сабагентами"
        STANDARD = "STANDARD", "Обычный ценник"
        DEDICATED = "DEDICATED", "Отдельный ценник субагента"
        PERCENT_TOTAL = "PERCENT_TOTAL", "Процент к общей сумме"

    supplier_code = models.CharField(max_length=30, unique=True)
    working_file_code = models.CharField('Код фирмы в общей таблице', max_length=12,
        unique=True, null=True, blank=True)
    supplier_name = models.CharField(max_length=120)
    show_in_introduction = models.BooleanField("Показывать в представлении агентства", default=False)
    legal_name = models.CharField(max_length=200, blank=True)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    default_currency = models.CharField(max_length=3, default="PLN")
    included_driver_count = models.PositiveSmallIntegerField(default=2)
    included_benefits = models.JSONField(default=None, null=True, blank=True,
        help_text="Included customer benefits. Null uses the existing standard package; [] adds none.")
    calculation_note = models.TextField(blank=True)
    minimum_driver_age = models.PositiveSmallIntegerField(null=True, blank=True)
    minimum_license_months = models.PositiveSmallIntegerField(null=True, blank=True)
    customer_conditions = models.JSONField(default=dict, blank=True)
    offer_badges = models.JSONField(default=dict, blank=True,
        help_text="Короткие отметки в оферте по языкам: Hebrew, Russian, English.")
    booking_email = models.CharField(max_length=1000, blank=True, validators=[validate_email_addresses],
        help_text="Один или несколько email через ; — письмо получат все адресаты.")
    new_booking_email_template = models.TextField('Формат письма нового заказа',blank=True,
        help_text='Пусто — прежний формат. Переменные: $driver_names, $customer, $address, $phone, $email, $pickup_date, $pickup_location, $flight_number, $return_date, $return_location, $vehicle_class, $days, $services, $deposit, $price_calculation. UPDATE не меняется.')
    new_booking_email_options = models.JSONField('Настройки формата нового заказа',default=dict,blank=True,
        help_text='included_services, service_names, skip_service_codes, airport_service_label, city_names.')
    changes_email = models.CharField(max_length=1000, blank=True, validators=[validate_email_addresses],
        help_text="Email для изменений через ;. Если пусто, используются адреса для заказов.")
    settlement_email = models.CharField(max_length=1000, blank=True, validators=[validate_email_addresses],
        help_text="Один или несколько email для расчётов через точку с запятой (;).")
    phone = models.CharField(max_length=40, blank=True)
    website = models.URLField(blank=True)
    internal_note = models.TextField(blank=True)
    regular_service_from = models.TimeField(default=time(8, 0))
    regular_service_to = models.TimeField(default=time(20, 0))
    charge_after_hours_at_airports = models.BooleanField(
        "Брать доплату вне рабочих часов в аэропортах", default=True
    )
    subagent_pricing_method = models.CharField(
        "Расчёт для субагента", max_length=20,
        choices=SubagentPricingMethod.choices, default=SubagentPricingMethod.STANDARD,
    )
    subagent_markup_percent = models.DecimalField(
        "Процент к общей сумме", max_digits=5, decimal_places=2, default=0,
        validators=[MinValueValidator(0)],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["supplier_name"]

    def __str__(self):
        return self.supplier_name

    def clean(self):
        super().clean()
        from .booking_email_format import validate_booking_email_format
        if self.new_booking_email_options is None:
            self.new_booking_email_options = {}
        try:
            validate_booking_email_format(self.new_booking_email_template,self.new_booking_email_options)
        except ValueError as error:
            raise ValidationError({'new_booking_email_template':str(error)})


class SupplierLocation(models.Model):
    localized_service_instructions = models.JSONField(default=dict, blank=True)
    class LocationType(models.TextChoices):
        BRANCH = "BRANCH", "Branch"
        AIRPORT = "AIRPORT", "Airport"
        HOTEL_DELIVERY = "HOTEL_DELIVERY", "Hotel delivery"
        ADDRESS_DELIVERY = "ADDRESS_DELIVERY", "Address delivery"
        SEASONAL_POINT = "SEASONAL_POINT", "Seasonal point"
        CUSTOM_POINT = "CUSTOM_POINT", "Custom point"
        OTHER = "OTHER", "Other"

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="locations",
    )
    location_code = models.CharField(max_length=30)
    location_name = models.CharField(max_length=150)
    city = models.CharField(max_length=100)
    country = models.CharField(max_length=100, default="Poland")
    address = models.CharField(max_length=250, blank=True)
    location_type = models.CharField(
        max_length=20,
        choices=LocationType.choices,
        default=LocationType.BRANCH,
    )
    airport_code = models.CharField(max_length=3, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    supports_pickup = models.BooleanField(default=True)
    supports_return = models.BooleanField(default=True)
    has_rental_desk = models.BooleanField(default=False)
    supports_terminal_delivery = models.BooleanField(default=False)
    supports_address_delivery = models.BooleanField(default=False)
    supports_after_hours = models.BooleanField(default=False)
    supports_self_return_via_key_box = models.BooleanField(default=False)
    requires_prepayment = models.BooleanField(default=False)
    default_pickup_instructions = models.TextField(blank=True)
    default_return_instructions = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    internal_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["supplier__supplier_name", "location_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["supplier", "location_code"],
                name="unique_location_code_per_supplier",
            ),
        ]

    def __str__(self):
        return f"{self.supplier.supplier_name} — {self.location_name}"


class OfferCity(models.Model):
    name = models.CharField(max_length=100, unique=True)
    label = models.CharField(max_length=100)
    country = models.CharField(max_length=100)
    cross_border_required = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["display_order", "name"]

    def __str__(self):
        return self.label


class RentalCountry(models.Model):
    code = models.CharField(max_length=2,unique=True)
    name = models.CharField(max_length=100)
    localized_names = models.JSONField(default=dict, blank=True)
    aliases = models.JSONField(default=list,blank=True)
    wording = models.JSONField(default=dict,blank=True)
    prepayment_text = models.JSONField(default=dict,blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class SupplierLocalBranch(models.Model):
    supplier = models.ForeignKey(Supplier,on_delete=models.PROTECT,related_name='local_branches')
    city = models.ForeignKey(OfferCity,on_delete=models.PROTECT)
    country = models.ForeignKey(RentalCountry,on_delete=models.PROTECT)
    waive_foreign_delivery = models.BooleanField(default=True)
    waive_prepayment = models.BooleanField(default=True)
    offer_mode_enabled = models.BooleanField(default=False)
    offer_mode_label = models.CharField(max_length=160, blank=True)
    offer_mode_help = models.TextField(blank=True)
    offer_mode_pricing_confirmed = models.BooleanField(default=False,
        help_text='Разрешено использовать действующие тарифы и условия поставщика для этой местной аренды.')

    class Meta:
        constraints=[models.UniqueConstraint(fields=['supplier','city'],name='unique_supplier_local_branch_city')]


class AnalyticsCity(models.Model):
    name = models.CharField('Город', max_length=120, unique=True)
    label = models.CharField('Название в статистике', max_length=120)
    country = models.CharField('Страна', max_length=100)
    aliases = models.JSONField('Другие написания', default=list, blank=True)

    class Meta:
        ordering = ['label']
        verbose_name = 'Город для статистики'
        verbose_name_plural = 'Города для статистики'

    def __str__(self):
        return self.label


class CityServiceRule(models.Model):
    supports_pickup = models.BooleanField(default=True)
    supports_return = models.BooleanField(default=True)
    city = models.ForeignKey(OfferCity, on_delete=models.PROTECT, related_name="service_rules")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="city_service_rules")
    extra = models.ForeignKey("SupplierExtra", on_delete=models.PROTECT, null=True, blank=True,
                              help_text="Пусто: обслуживание по обычным тарифам поставщика без отдельной городской доплаты.")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["city", "supplier"], name="unique_city_service_supplier")]

    def clean(self):
        super().clean()
        if self.extra_id and self.extra.supplier_id != self.supplier_id:
            raise ValidationError({"extra": "Доплата должна принадлежать выбранному поставщику."})

    def __str__(self):
        return f"{self.supplier} — {self.city}"


class CountryServiceRule(models.Model):
    country = models.ForeignKey(RentalCountry, on_delete=models.PROTECT)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name='country_service_rules')
    extra = models.ForeignKey('SupplierExtra', on_delete=models.PROTECT)
    supports_pickup = models.BooleanField(default=True)
    supports_return = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['country', 'supplier'], name='unique_country_service_supplier')]

    def clean(self):
        super().clean()
        if self.extra_id and self.extra.supplier_id != self.supplier_id:
            raise ValidationError({'extra': 'Доплата должна принадлежать выбранному поставщику.'})

    def __str__(self):
        return f'{self.supplier} — {self.country}'


class AirportPickupWording(models.Model):
    method_code = models.CharField(max_length=20, unique=True)
    text_he = models.CharField(max_length=250)
    text_en = models.CharField(max_length=250, blank=True)

    def __str__(self):
        return self.method_code


class VehicleGroup(models.Model):
    offer_section = models.CharField(max_length=20, default="cars", choices=[
        ("cars", "Легковые: седаны, универсалы, хетчбэки"),
        ("crossovers", "Кроссоверы"), ("premium", "Премиум"),
        ("vans", "Минивэны и микроавтобусы")])
    show_in_offers = models.BooleanField(default=True, verbose_name="Предлагать в новых офертах")
    class Transmission(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        AUTOMATIC = "AUTOMATIC", "Automatic"
        UNKNOWN = "UNKNOWN", "Unknown"

    class BodyType(models.TextChoices):
        SEDAN = "SEDAN", "Sedan"
        HATCHBACK = "HATCHBACK", "Hatchback"
        SUV = "SUV", "SUV"
        ESTATE = "ESTATE", "Estate / Wagon"
        MINIVAN = "MINIVAN", "Minivan"
        VAN = "VAN", "Van"
        PICKUP = "PICKUP", "Pickup"
        COUPE = "COUPE", "Coupe"
        CABRIO = "CABRIO", "Cabrio"
        OTHER = "OTHER", "Other"

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="vehicle_groups",
    )
    rate_source_group = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="groups_using_this_rate",
        help_text="Tariff group to use when a price list has a broader group name.",
    )
    group_code = models.CharField(max_length=40)
    group_name = models.CharField(max_length=120)
    customer_name_he = models.CharField(max_length=150, blank=True)
    customer_name_en = models.CharField(max_length=150, blank=True)
    category = models.CharField(max_length=80, blank=True)
    body_type = models.CharField(max_length=20, choices=BodyType.choices, blank=True)
    transmission = models.CharField(
        max_length=10,
        choices=Transmission.choices,
        default=Transmission.UNKNOWN,
    )
    seats = models.PositiveSmallIntegerField(null=True, blank=True)
    doors = models.PositiveSmallIntegerField(null=True, blank=True)
    luggage_volume_liters = models.PositiveIntegerField(null=True, blank=True)
    luggage_large = models.PositiveSmallIntegerField(null=True, blank=True)
    luggage_small = models.PositiveSmallIntegerField(null=True, blank=True)
    luggage_priority = models.PositiveSmallIntegerField(default=0)
    cargo_note = models.CharField(max_length=250, blank=True)
    fuel_type_note = models.CharField(max_length=120, blank=True)
    deposit_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
        help_text="Card authorization amount for this vehicle group.",
    )
    deposit_currency = models.CharField(max_length=3, default="PLN")
    excess_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)])
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)
    internal_note = models.TextField(blank=True)
    available_from = models.DateField(null=True, blank=True)
    available_to = models.DateField(null=True, blank=True)
    booking_open_from = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["supplier__supplier_name", "display_order", "group_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["supplier", "group_code"],
                name="unique_vehicle_group_code_per_supplier",
            ),
        ]

    @property
    def effective_rate_group(self):
        return self.rate_source_group or self

    @property
    def effective_deposit_amount(self):
        return self.effective_rate_group.deposit_amount

    @property
    def supplier_display_name(self):
        return self.customer_name_en or self.group_name

    def __str__(self):
        return f"{self.supplier.supplier_name} — {self.supplier_display_name} ({self.group_code})"


class FormVehicleCategory(models.Model):
    name = models.CharField(max_length=200, unique=True)
    is_active = models.BooleanField(default=True)
    vehicle_groups = models.ManyToManyField(VehicleGroup, blank=True, related_name='form_categories')

    def __str__(self):
        return self.name


class WebsiteVehicleCategory(models.Model):
    code = models.SlugField(max_length=40, unique=True)
    name_he = models.CharField(max_length=120)
    name_en = models.CharField(max_length=120)

    def __str__(self):
        return self.name_he


class WebsiteVehicleGroup(models.Model):
    category = models.ForeignKey(WebsiteVehicleCategory, on_delete=models.CASCADE)
    vehicle_group = models.OneToOneField(VehicleGroup, on_delete=models.CASCADE)
    hidden = models.BooleanField(default=False)
    seats = models.PositiveSmallIntegerField(null=True, blank=True)
    transmission = models.CharField(max_length=12, choices=VehicleGroup.Transmission.choices, blank=True)
    is_hybrid = models.BooleanField(null=True, blank=True)
    featured_model = models.CharField(max_length=100, blank=True)
    website_variant = models.SlugField(max_length=40, blank=True)

    def __str__(self):
        return str(self.vehicle_group)


class VehicleModel(models.Model):
    vehicle_group = models.ForeignKey(
        VehicleGroup,
        on_delete=models.CASCADE,
        related_name="models",
    )
    brand = models.CharField(max_length=80, blank=True)
    model = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "brand", "model"]
        constraints = [
            models.UniqueConstraint(
                fields=["vehicle_group", "brand", "model"],
                name="unique_model_per_vehicle_group",
            ),
        ]

    def __str__(self):
        return " ".join(part for part in (self.brand, self.model) if part)


class VehicleComparisonClass(models.Model):
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=120)
    display_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    vehicle_groups = models.ManyToManyField(
        VehicleGroup,
        related_name="comparison_classes",
        blank=True,
    )

    class Meta:
        ordering = ["display_order", "name"]

    def __str__(self):
        return self.name


class SupplierExtra(models.Model):
    class AutomaticRule(models.TextChoices):
        MANUAL = '', 'Без автоматического правила'
        DOMESTIC_ONE_WAY = 'DOMESTIC_ONE_WAY', 'Разные города Польши'

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="extras",
    )
    extra_code = models.CharField(max_length=40)
    automatic_rule = models.CharField(max_length=40, blank=True, default='', choices=AutomaticRule.choices)
    customer_name_he = models.CharField(max_length=150, blank=True)
    name = models.CharField(max_length=150)
    category = models.CharField(max_length=80, blank=True)
    description = models.TextField(blank=True)
    is_mandatory = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["supplier__supplier_name", "category", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["supplier", "extra_code"],
                name="unique_extra_code_per_supplier",
            )
        ]

    def __str__(self):
        return f"{self.supplier.supplier_name} — {self.name}"


class SupplierExtraRate(models.Model):
    class CalculationType(models.TextChoices):
        FIXED = "FIXED", "Fixed"
        PER_DAY = "PER_DAY", "Per day"
        PER_RENTAL = "PER_RENTAL", "Per rental"
        PER_UNIT = "PER_UNIT", "Per unit"
        PER_DRIVER_DAY = "PER_DRIVER_DAY", "Per driver per day"
        FORMULA = "FORMULA", "Formula"

    extra = models.ForeignKey(
        SupplierExtra,
        on_delete=models.CASCADE,
        related_name="rates",
    )
    rate_code = models.CharField(max_length=50, default="DEFAULT")
    location = models.ForeignKey(
        SupplierLocation,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="extra_rates",
    )
    calculation_type = models.CharField(
        max_length=20,
        choices=CalculationType.choices,
    )
    amount_gross = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)],
        help_text="Final customer price including VAT.",
    )
    currency = models.CharField(max_length=3, default="PLN")
    days_from = models.PositiveSmallIntegerField(null=True, blank=True)
    days_to = models.PositiveSmallIntegerField(null=True, blank=True)
    minimum_amount_gross = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    maximum_amount_gross = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField(default=0)
    formula_config = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["extra", "-priority", "-valid_from"]
        constraints = [
            models.UniqueConstraint(
                fields=["extra", "rate_code"],
                name="unique_rate_code_per_extra",
            )
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.location_id and self.extra_id:
            if self.location.supplier_id != self.extra.supplier_id:
                errors["location"] = "The location must belong to the same supplier."
        if self.days_from and self.days_to and self.days_to < self.days_from:
            errors["days_to"] = "The last rental day cannot be before the first."
        if self.valid_to and self.valid_to < self.valid_from:
            errors["valid_to"] = "The end date cannot be before the start date."
        if (
            self.minimum_amount_gross is not None
            and self.maximum_amount_gross is not None
            and self.maximum_amount_gross < self.minimum_amount_gross
        ):
            errors["maximum_amount_gross"] = (
                "The maximum amount cannot be below the minimum amount."
            )
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return (
            f"{self.extra} — {self.amount_gross} {self.currency} "
            f"({self.get_calculation_type_display()})"
        )


class PriceList(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        ACTIVE = "ACTIVE", "Active"
        ARCHIVED = "ARCHIVED", "Archived"

    class SourceType(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        EXCEL = "EXCEL", "Excel"

    class Audience(models.TextChoices):
        STANDARD = "STANDARD", "Обычный клиент"
        SUBAGENT = "SUBAGENT", "Клиент субагента"

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="price_lists",
    )
    name = models.CharField(max_length=150)
    version = models.CharField(max_length=50)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    repeat_annually = models.BooleanField(
        default=True,
        verbose_name="Повторять сезоны ежегодно до нового прайса",
    )
    currency = models.CharField(max_length=3, default="PLN")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    source_type = models.CharField(
        max_length=20,
        choices=SourceType.choices,
        default=SourceType.MANUAL,
    )
    source_file = models.CharField(max_length=255, blank=True)
    audience = models.CharField(
        "Для кого ценник", max_length=20,
        choices=Audience.choices, default=Audience.STANDARD,
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["supplier__supplier_name", "-effective_from"]
        constraints = [
            models.UniqueConstraint(
                fields=["supplier", "version"],
                name="unique_price_list_version_per_supplier",
            )
        ]

    def clean(self):
        super().clean()
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValidationError(
                {"effective_to": "The end date cannot be before the start date."}
            )

    def __str__(self):
        return f"{self.supplier.supplier_name} - {self.name} ({self.version})"


class PriceSeason(models.Model):
    recurring_months = models.JSONField(
        default=list, blank=True,
        help_text="Months 1–12, repeated every year. Empty: use the date interval.",
    )

    def applies_on(self, day):
        if self.recurring_months:
            return day.month in self.recurring_months
        if (self.price_list_id or "price_list" in self._state.fields_cache) and self.price_list.repeat_annually:
            if day < self.rental_date_from:
                return False
            if self.rental_date_to is None:
                return True
            start = (self.rental_date_from.month, self.rental_date_from.day)
            end = (self.rental_date_to.month, self.rental_date_to.day)
            current = (day.month, day.day)
            return start <= current <= end if start <= end else current >= start or current <= end
        return self.rental_date_from <= day and (
            self.rental_date_to is None or day <= self.rental_date_to
        )

    price_list = models.ForeignKey(
        PriceList,
        on_delete=models.CASCADE,
        related_name="seasons",
    )
    season_code = models.CharField(max_length=50)
    season_name = models.CharField(max_length=120)
    rental_date_from = models.DateField()
    rental_date_to = models.DateField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["rental_date_from", "-priority"]
        constraints = [
            models.UniqueConstraint(
                fields=["price_list", "season_code"],
                name="unique_season_code_per_price_list",
            )
        ]

    def clean(self):
        super().clean()
        if self.rental_date_to and self.rental_date_to < self.rental_date_from:
            raise ValidationError(
                {"rental_date_to": "The end date cannot be before the start date."}
            )
        if not isinstance(self.recurring_months, list) or any(
            type(month) is not int or not 1 <= month <= 12 for month in self.recurring_months
        ):
            raise ValidationError({"recurring_months": "Use a list of month numbers from 1 to 12."})

    def __str__(self):
        return f"{self.price_list} - {self.season_name}"


class PriceDayRange(models.Model):
    price_list = models.ForeignKey(
        PriceList,
        on_delete=models.CASCADE,
        related_name="day_ranges",
    )
    range_code = models.CharField(max_length=30)
    label = models.CharField(max_length=80)
    days_from = models.PositiveSmallIntegerField()
    days_to = models.PositiveSmallIntegerField(null=True, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["sort_order", "days_from"]
        constraints = [
            models.UniqueConstraint(
                fields=["price_list", "range_code"],
                name="unique_day_range_code_per_price_list",
            )
        ]

    def clean(self):
        super().clean()
        if self.days_to is not None and self.days_to < self.days_from:
            raise ValidationError(
                {"days_to": "The last day cannot be before the first day."}
            )

    def __str__(self):
        return f"{self.price_list} - {self.label}"


class VehicleRate(models.Model):
    season = models.ForeignKey(
        PriceSeason,
        on_delete=models.CASCADE,
        related_name="vehicle_rates",
    )
    vehicle_group = models.ForeignKey(
        VehicleGroup,
        on_delete=models.PROTECT,
        related_name="rates",
    )
    day_range = models.ForeignKey(
        PriceDayRange,
        on_delete=models.PROTECT,
        related_name="vehicle_rates",
    )
    daily_rate_gross = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)],
        help_text="Daily customer price including VAT.",
    )
    currency = models.CharField(max_length=3, default="PLN")
    is_active = models.BooleanField(default=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["season", "vehicle_group", "day_range"]
        constraints = [
            models.UniqueConstraint(
                fields=["season", "vehicle_group", "day_range"],
                name="unique_vehicle_rate",
            )
        ]

    def clean(self):
        super().clean()
        errors = {}
        price_list = self.season.price_list
        if self.day_range.price_list_id != price_list.id:
            errors["day_range"] = "Day range and season must use the same price list."
        if self.vehicle_group.supplier_id != price_list.supplier_id:
            errors["vehicle_group"] = "Vehicle group must belong to the supplier."
        if self.currency != price_list.currency:
            errors["currency"] = "Rate and price-list currencies must match."
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return (
            f"{self.vehicle_group} - {self.season.season_name} - "
            f"{self.day_range.label}: {self.daily_rate_gross} {self.currency}/day"
        )

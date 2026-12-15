from django.contrib import admin

from .models import Booking, BookingDriver, BookingExtra, BookingHistoryEvent


class BookingDriverInline(admin.TabularInline):
    model = BookingDriver
    extra = 1


class BookingExtraInline(admin.TabularInline):
    model = BookingExtra
    extra = 0
    readonly_fields = (
        "customer_visible_name",
        "calculation_type_snapshot",
        "unit_price_gross_snapshot",
        "minimum_amount_gross_snapshot",
        "maximum_amount_gross_snapshot",
        "calculated_price_gross",
        "calculation_complete",
        "calculation_warning",
        "currency_snapshot",
        "is_mandatory_snapshot",
    )


class BookingHistoryEventInline(admin.TabularInline):
    model = BookingHistoryEvent
    extra = 0
    can_delete = False
    fields = (
        "created_at",
        "event_type",
        "description",
        "old_status",
        "new_status",
        "created_by",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = (
        "booking_number",
        "supplier_booking_number",
        "customer",
        "supplier",
        "status",
        "confirmed_by_user",
        "pickup_location",
        "return_location",
        "vehicle_group",
        "pickup_datetime",
        "return_datetime",
        "rental_days",
        "vehicle_price_gross",
        "extras_total_gross",
        "total_price_gross",
        "price_calculation_status",
        "submission_email_status",
        "currency",
        "created_at",
    )
    list_filter = ("status", "supplier")
    search_fields = (
        "booking_number",
        "supplier_booking_number",
        "customer__first_name",
        "customer__last_name",
        "customer__phone_1",
        "customer__email",
    )
    readonly_fields = (
        "booking_number",
        "rental_days",
        "calculated_vehicle_price_gross",
        "vehicle_price_gross",
        "vehicle_daily_rate_gross_snapshot",
        "vehicle_rate",
        "price_list_version_snapshot",
        "price_season_snapshot",
        "price_day_range_snapshot",
        "price_calculation_status",
        "extras_total_gross",
        "total_price_gross",
        "created_at",
        "updated_at",
    )
    fieldsets = (
        (
            "Booking",
            {
                "fields": (
                    "booking_number",
                    "supplier_booking_number",
                    "status",
                    "submission_email_status",
                    "customer",
                    "created_by_employee",
                    "salesperson_employee",
                    "order_source",
                    "sub_agent",
                    "supplier",
                    "vehicle_group",
                    "pickup_datetime",
                    "return_datetime",
                    "rental_days",
                    "pickup_location",
                    "return_location",
                    "pickup_location_text",
                    "return_location_text",
                    "pickup_address",
                    "return_address",
                    "hotel_name",
                    "return_hotel_name",
                    "flight_number",
                )
            },
        ),
        (
            "Price",
            {
                "fields": (
                    "calculated_vehicle_price_gross",
                    "manual_vehicle_price_gross",
                    "manual_price_override_reason",
                    "vehicle_price_gross",
                    "extras_total_gross",
                    "total_price_gross",
                    "currency",
                    "price_calculation_status",
                    "vehicle_daily_rate_gross_snapshot",
                    "vehicle_rate",
                    "price_list_version_snapshot",
                    "price_season_snapshot",
                    "price_day_range_snapshot",
                )
            },
        ),
        (
            "Customer snapshot",
            {
                "fields": (
                    "customer_name_snapshot",
                    "customer_email_snapshot",
                    "customer_phone_1_snapshot",
                    "customer_phone_2_snapshot",
                    "customer_phone_3_snapshot",
                    "customer_country_snapshot",
                    "customer_city_snapshot",
                    "customer_address_snapshot",
                    "customer_postal_code_snapshot",
                )
            },
        ),
        (
            "Invoice snapshot",
            {
                "fields": (
                    "wants_invoice_snapshot",
                    "invoice_name_snapshot",
                    "invoice_tax_id_snapshot",
                    "invoice_country_snapshot",
                    "invoice_city_snapshot",
                    "invoice_address_snapshot",
                    "invoice_postal_code_snapshot",
                    "invoice_email_snapshot",
                )
            },
        ),
        ("System", {"fields": ("created_at", "updated_at")}),
    )
    inlines = (BookingDriverInline, BookingExtraInline, BookingHistoryEventInline)

    def save_model(self, request, obj, form, change):
        employee = getattr(request.user, "employee_profile", None)
        previous_status = Booking.objects.filter(pk=obj.pk).values_list("status", flat=True).first() if change else None
        if obj.status == Booking.Status.CONFIRMED and previous_status != Booking.Status.CONFIRMED:
            obj.confirmed_by_user = request.user
        if not obj.created_by_employee and employee:
            obj.created_by_employee = employee
        obj._history_actor = employee
        super().save_model(request, obj, form, change)


@admin.register(BookingDriver)
class BookingDriverAdmin(admin.ModelAdmin):
    list_display = ("booking", "first_name", "last_name", "role")
    list_filter = ("role", "young_driver_status")
    search_fields = (
        "booking__booking_number",
        "first_name",
        "last_name",
        "phone_snapshot",
    )


@admin.register(BookingExtra)
class BookingExtraAdmin(admin.ModelAdmin):
    list_display = (
        "booking",
        "customer_visible_name",
        "quantity",
        "distance_km",
        "formula_units",
        "actual_cost_gross",
        "calculated_price_gross",
        "currency_snapshot",
        "is_mandatory_snapshot",
        "included_in_total",
    )
    list_filter = (
        "calculation_complete",
        "is_mandatory_snapshot",
        "included_in_total",
        "extra__supplier",
    )
    search_fields = (
        "booking__booking_number",
        "customer_visible_name",
        "extra__extra_code",
    )
    readonly_fields = (
        "customer_visible_name",
        "supplier_visible_name",
        "calculation_type_snapshot",
        "unit_price_gross_snapshot",
        "minimum_amount_gross_snapshot",
        "maximum_amount_gross_snapshot",
        "calculated_price_gross",
        "calculation_complete",
        "calculation_warning",
        "currency_snapshot",
        "formula_snapshot",
        "is_mandatory_snapshot",
    )


@admin.register(BookingHistoryEvent)
class BookingHistoryEventAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "booking",
        "event_type",
        "description",
        "created_by",
    )
    list_filter = ("event_type", "created_by")
    search_fields = ("booking__booking_number", "description")
    readonly_fields = (
        "booking",
        "event_type",
        "description",
        "changes",
        "old_status",
        "new_status",
        "created_by",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

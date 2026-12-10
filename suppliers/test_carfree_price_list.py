from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from bookings.tariff_protection import protected_booking_tariff, protected_quote_tariff
from customers.models import Customer
from quotes.models import Quote
from quotes.services import calculate_quote_options

from .carfree_price_list import apply_carfree_prices, read_carfree_workbook, validate_carfree_prices
from .management.commands.import_vehicle_rates import CAR_FREE_RATE_GROUPS, import_car_free
from .models import PriceList, Supplier, VehicleComparisonClass, VehicleGroup, VehicleRate


START = date(2026, 12, 1)


def prices(*daily):
    return {code: {"daily": list(daily), "note": "TEST BOOKING TERMS"} for code in CAR_FREE_RATE_GROUPS.values()}


def example_payload():
    return {
        "source_file": "invented.xlsx",
        "seasons": [
            {"start": "2026-12-01", "end": "2026-12-13", "rates": prices("100", "100", "100", "100", "100")},
            {"start": "2026-12-14", "end": "2027-01-07", "rates": prices(None, None, None, "200", "150")},
        ],
    }


class CarFreeWorkbookTests(SimpleTestCase):
    def test_reads_unavailable_duration_cells_as_no_rate(self):
        labels = {code: label for label, code in CAR_FREE_RATE_GROUPS.items()}
        header = ("Segment", "Transmission", "1 day", "2 days", "3-6 days", "7-14 days", "15-29 days", "Type")
        rows = [(*label, "Not available", "Not available", "Not available", 200, 150, "TEST") for label in labels.values()]
        sheet = SimpleNamespace(
            title="14.12.26 - 7.01.27",
            values=iter([header]),
            iter_rows=lambda **options: iter(rows),
        )
        workbook = SimpleNamespace(worksheets=[sheet], close=lambda: None)
        with patch("suppliers.carfree_price_list.load_workbook", return_value=workbook):
            payload = read_carfree_workbook("invented.xlsx")
        start, end, rates = validate_carfree_prices(payload, date(2026, 12, 14))[0]
        self.assertEqual((start, end), (date(2026, 12, 14), date(2027, 1, 7)))
        self.assertEqual(rates["B-MANUAL"], ([None, None, None, 200, 150], "TEST"))

    def test_rejects_a_gap_or_an_invalid_price(self):
        example = example_payload()
        with_gap = deepcopy(example)
        with_gap["seasons"][1]["start"] = "2026-12-15"
        with self.assertRaisesMessage(CommandError, "must be consecutive"):
            validate_carfree_prices(with_gap, START)
        example["seasons"][1]["rates"]["B-MANUAL"]["daily"][-1] = "unknown"
        with self.assertRaises(CommandError):
            validate_carfree_prices(example, START)


class CarFreePriceFlowTests(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(supplier_code="TEST-CF", supplier_name="Car Free")
        groups = [VehicleGroup.objects.create(supplier=self.supplier, group_code=code)
                  for code in sorted(set(CAR_FREE_RATE_GROUPS.values()))]
        self.group = next(group for group in groups if group.group_code == "B-MANUAL")
        comparison = VehicleComparisonClass.objects.create(code="TEST-COMPARISON", name="TEST")
        comparison.vehicle_groups.add(self.group)
        self.old = PriceList.objects.create(
            supplier=self.supplier, name="TEST OLD", version="TEST-OLD", status="ACTIVE",
            effective_from=date(2026, 1, 1),
        )
        day_range = self.old.day_ranges.create(range_code="ALL", label="TEST", days_from=1)
        season = self.old.seasons.create(season_code="ALL", season_name="TEST", rental_date_from=date(2026, 1, 1))
        self.old_rate = VehicleRate.objects.create(
            season=season, day_range=day_range, vehicle_group=self.group, daily_rate_gross=50,
        )
        seasons = validate_carfree_prices(example_payload(), START)
        self.new, count = apply_carfree_prices(
            seasons, version="TEST-NEW", effective_from=START, source_file="invented.xlsx",
        )
        self.assertEqual(count, 63)
        self.group.refresh_from_db()
        self.supplier.refresh_from_db()
        self.quote = Quote.objects.create(
            customer=Customer.objects.create(first_name="TEST"),
            pickup_datetime=datetime(2026, 12, 13, 10, tzinfo=timezone.utc),
            return_datetime=datetime(2026, 12, 16, 10, tzinfo=timezone.utc),
        )

    def test_new_quotes_use_the_pickup_season_and_allow_only_priced_durations(self):
        for day, duration, rate in ((13, 6, 100), (14, 6, None), (14, 7, 200), (14, 29, 150), (14, 30, None)):
            with self.subTest(day=day, duration=duration):
                self.quote.pickup_datetime = self.quote.pickup_datetime.replace(day=day)
                self.quote.return_datetime = self.quote.pickup_datetime + timedelta(days=duration)
                self.quote.rental_days = duration
                result, = calculate_quote_options(self.quote, vehicle_group=self.group)
                self.assertEqual(result["available"], rate is not None)
                if rate is not None:
                    self.assertEqual(result["daily_rate"], rate)
                    self.assertEqual(result["vehicle_rate"].season.price_list_id, self.new.pk)
        self.old.refresh_from_db()
        self.assertEqual(self.old.status, PriceList.Status.ARCHIVED)

    def test_an_existing_offer_uses_the_old_rate_until_its_own_expiry(self):
        issued = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
        self.quote.sent_at = issued
        self.quote.pickup_datetime = self.quote.pickup_datetime.replace(day=14)
        self.quote.return_datetime = self.quote.pickup_datetime + timedelta(days=3)
        self.quote.rental_days = 3
        option = SimpleNamespace(
            vehicle_group=self.group, quote=self.quote, created_at=issued,
            calculation_snapshot={"vehicle_rate_id": self.old_rate.pk},
        )
        for days in (7, 14):
            self.quote.validity_days = days
            self.quote.valid_until = issued + timedelta(days=days)
            self.quote.protected_price_list_id = protected_quote_tariff(option, self.quote.valid_until)
            self.assertEqual(self.quote.protected_price_list_id, self.old.pk)
            result, = calculate_quote_options(self.quote, vehicle_group=self.group)
            self.assertEqual(result["vehicle_rate"].pk, self.old_rate.pk)
            self.assertIsNone(protected_quote_tariff(option, self.quote.valid_until + timedelta(seconds=1)))

    def test_confirmed_order_can_reuse_its_original_pricelist(self):
        booking = SimpleNamespace(supplier_id=self.supplier.pk, vehicle_rate_id=self.old_rate.pk, vehicle_rate=self.old_rate)
        self.assertEqual(protected_booking_tariff(booking, self.supplier), self.old.pk)

    def test_legacy_import_keeps_the_new_version_active(self):
        price_list, count = import_car_free("invented-legacy.xlsx")
        self.assertEqual(price_list, self.new)
        self.assertEqual(count, 63)
        self.assertEqual(list(self.supplier.price_lists.filter(status="ACTIVE")), [self.new])

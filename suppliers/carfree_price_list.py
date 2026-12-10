import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import CommandError
from django.db import transaction
from openpyxl import load_workbook

from .management.commands.import_vehicle_rates import (
    CAR_FREE_RATE_GROUPS,
    upsert_ranges,
    upsert_season,
)
from .models import PriceList, Supplier, VehicleRate


DAY_RANGES = (
    ("D1", "1 day", 1, 1),
    ("D2", "2 days", 2, 2),
    ("D3_6", "3–6 days", 3, 6),
    ("D7_14", "7–14 days", 7, 14),
    ("D15_29", "15–29 days", 15, 29),
)
PERIOD = re.compile(r"(\d{1,2}\.\d{1,2}\.\d{2,4})\s*-\s*(\d{1,2}\.\d{1,2}\.\d{2,4})")
RATE_COLUMNS = ("1 day", "2 days", "3-6 days", "7-14 days", "15-29 days")


def _sheet_date(value):
    day, month, year = map(int, value.split("."))
    return date(year + 2000 if year < 100 else year, month, day)


def read_carfree_workbook(path):
    workbook = load_workbook(path, data_only=True)
    seasons = []
    try:
        for sheet in workbook.worksheets:
            period = PERIOD.fullmatch(sheet.title.strip())
            if not period:
                continue
            start, end = map(_sheet_date, period.groups())
            header = next(sheet.values)
            if header[:2] != ("Segment", "Transmission") or any(
                title not in str(value)
                for title, value in zip(RATE_COLUMNS, header[2:7])
            ) or len(header) < 8:
                raise CommandError(f"Unexpected columns in Car Free sheet {sheet.title!r}")

            rates = {}
            for segment, transmission, *values in sheet.iter_rows(
                min_row=2, max_col=8, values_only=True
            ):
                if transmission is None and not any(value is not None for value in values):
                    continue
                label = (str(segment).strip(), str(transmission).strip())
                code = CAR_FREE_RATE_GROUPS.get(label)
                if not code or code in rates:
                    raise CommandError(f"Unknown or duplicate vehicle group {label} in {sheet.title!r}")
                rates[code] = {
                    "daily": [
                        None if str(value).strip().lower() == "not available" else str(value)
                        for value in values[:5]
                    ],
                    "note": str(values[5] or ""),
                }
            seasons.append({"start": start.isoformat(), "end": end.isoformat(), "rates": rates})
    finally:
        workbook.close()
    return {"source_file": Path(path).name, "seasons": seasons}


def validate_carfree_prices(payload, effective_from):
    expected_groups = set(CAR_FREE_RATE_GROUPS.values())
    seasons = []
    try:
        for season in payload["seasons"]:
            start, end = date.fromisoformat(season["start"]), date.fromisoformat(season["end"])
            groups = season["rates"]
            if end < start or set(groups) != expected_groups:
                raise ValueError(f"{start}–{end}: invalid dates or missing vehicle groups")
            prices = {}
            for code, row in groups.items():
                daily = [None if value is None else Decimal(value) for value in row["daily"]]
                if len(daily) != len(DAY_RANGES) or any(
                    price is not None and (
                        not price.is_finite() or not 0 < price < 10**8
                        or price != price.quantize(Decimal("0.01"))
                    ) for price in daily
                ):
                    raise ValueError(f"{start}: invalid daily prices for {code}")
                prices[code] = (daily, str(row["note"]))
            if not any(price is not None for daily, _ in prices.values() for price in daily):
                raise ValueError(f"{start}: no prices in this season")
            seasons.append((start, end, prices))
        seasons.sort(key=lambda season: season[0])
        if not seasons or not seasons[0][0] <= effective_from <= seasons[-1][1]:
            raise ValueError("the effective date is outside the workbook's periods")
        if any(before[1] + timedelta(days=1) != after[0] for before, after in zip(seasons, seasons[1:])):
            raise ValueError("the rental periods must be consecutive and may not overlap")
    except (ValueError, KeyError, TypeError, InvalidOperation) as error:
        raise CommandError(f"Car Free price list: {error}") from error
    return seasons


@transaction.atomic
def apply_carfree_prices(seasons, *, version, effective_from, source_file):
    supplier = Supplier.objects.select_for_update().get(supplier_name__iexact="Car Free")
    groups = {group.group_code: group for group in supplier.vehicle_groups.all()}
    if missing := set(CAR_FREE_RATE_GROUPS.values()) - groups.keys():
        raise CommandError(f"Missing Car Free vehicle groups: {', '.join(sorted(missing))}")
    standard_lists = supplier.price_lists.filter(audience=PriceList.Audience.STANDARD)
    if supplier.price_lists.filter(version=version).exists():
        raise CommandError(f"Car Free price list {version} already exists. Verify it in the price list register.")
    if standard_lists.filter(status=PriceList.Status.ACTIVE, effective_from__gt=effective_from).exists():
        raise CommandError("A newer Car Free tariff is already active.")

    price_list = PriceList.objects.create(
        supplier=supplier,
        name="Car Free customer rates",
        version=version,
        effective_from=effective_from,
        effective_to=seasons[-1][1],
        repeat_annually=False,
        currency="PLN",
        status=PriceList.Status.ACTIVE,
        source_type=PriceList.SourceType.EXCEL,
        source_file=Path(source_file).name,
        audience=PriceList.Audience.STANDARD,
        note="Use the season at collection. Request a price for rentals outside the published durations.",
    )
    ranges = upsert_ranges(price_list, DAY_RANGES)
    rates = []
    for start, end, prices in seasons:
        season = upsert_season(price_list, start.isoformat(), f"{start:%d.%m.%Y} – {end:%d.%m.%Y}", start, end)
        for code, (daily, note) in prices.items():
            rates.extend(
                VehicleRate(
                    season=season, day_range=day_range, vehicle_group=groups[code],
                    daily_rate_gross=amount, currency=price_list.currency, note=note,
                )
                for day_range, amount in zip(ranges, daily)
                if amount is not None
            )
    VehicleRate.objects.bulk_create(rates)
    standard_lists.filter(status=PriceList.Status.ACTIVE).exclude(pk=price_list.pk).update(
        status=PriceList.Status.ARCHIVED,
    )
    supplier.customer_conditions = (supplier.customer_conditions or {}) | {
        "preserve_booking_tariff": True,
        "preserve_tariff_until_offer_expires": True,
    }
    supplier.save(update_fields=["customer_conditions"])
    return price_list, len(rates)

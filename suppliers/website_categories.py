"""Read choices sent by the updated WordPress rental forms."""

import json
import re
from functools import lru_cache
from pathlib import Path

from django.db.models import Q

from .models import WebsiteVehicleCategory, WebsiteVehicleGroup
from .form_categories import PREVIOUS_NINE_SEAT_NAMES


CATALOGUE_MARKER = 'website-v1'
HYBRID_CHOICE = 'hybrid-only'
HYBRID_PREFIX = 'hybrid-'
PREMIUM_SUV_SIZES = ('premium-small-suv', 'premium-midsize-suv', 'premium-large-suv')
DEFAULT_PREMIUM_SUV_SIZE = 'premium-midsize-suv'
PREVIOUS_TITLES = {
    'nine-seat-minibus': [*PREVIOUS_NINE_SEAT_NAMES, '9-seat vehicle', '9-seat minibus including driver',
                          '9-seat minibus including the driver'],
    'seven-seat-minivan': ['מיניוואן עם 7 מקומות', '7-seat minivan'],
    'seven-seat-suv': ['SUV עם 7 מקומות', 'SUV עם 7 מקומות כולל נהג', '7-seat SUV', '7-seat SUV including driver'],
}
CHOICE_SUFFIX = re.compile(r'\s*\[car-category:([a-z0-9-]{1,40})\]$', re.IGNORECASE)
HYBRID_GROUPS = Q(is_hybrid=True) | (
    Q(is_hybrid__isnull=True)
    & (Q(vehicle_group__fuel_type_note__iexact='היברידי') | Q(vehicle_group__fuel_type_note__iexact='hybrid'))
)


@lru_cache(maxsize=1)
def _form_label_codes():
    root = Path(__file__).resolve().parent.parent
    labels = json.loads((root / 'suppliers/data/website_form_labels.json').read_text(encoding='utf-8'))
    # Accept emails sent before the public titles changed, without offering the old names.
    labels.update(PREVIOUS_TITLES)
    pilot = json.loads((root / 'quotes/website_quote_pilot_copy.json').read_text(encoding='utf-8'))
    labels.update({code: [pilot[lang]['premium_types'][code] for lang in ('he', 'en')]
                   for code in PREMIUM_SUV_SIZES})
    return {name.casefold(): code for code, names in labels.items() for name in names}


def current_website_title(title, language):
    """Display an old category using today's wording without editing its saved quote."""
    label, separator, details = title.partition(' · ')
    code = next((key for key, names in PREVIOUS_TITLES.items() if label in names), None)
    if not code:
        return title
    category = WebsiteVehicleCategory.objects.filter(code=code).first()
    if not category:
        return title
    return (category.name_he if language == 'Hebrew' else category.name_en) + separator + details


def compact_category_codes(names):
    """Resolve the visible labels printed by both website forms."""
    labels = {name.casefold(): code
              for code, he, en in WebsiteVehicleCategory.objects.values_list('code', 'name_he', 'name_en')
              for name in (he, en)}
    labels.update(_form_label_codes())
    codes = [labels[name.casefold()] for name in names if name.casefold() in labels]
    unknown = [name for name in names if name.casefold() not in labels]
    return list(dict.fromkeys(codes)), unknown


def split_choices(items):
    names = []
    codes = []
    legacy_names = []
    for item in items:
        item = item.strip()
        match = CHOICE_SUFFIX.search(item)
        if match:
            codes.append(match[1].lower())
            item = item[:match.start()].strip()
        elif item:
            legacy_names.append(item)
        if item:
            names.append(item)
    return names, codes, legacy_names


def website_group_choices(requirements, legacy_map):
    """Return the new memberships, or None for an existing request format."""
    codes = set(requirements.get('category_codes', ()))
    hybrid_only = HYBRID_CHOICE in codes
    if not codes:
        names = {name.casefold() for name in requirements['categories']}
        if not names or names & {name.casefold() for name in legacy_map or {}}:
            return None
        matches = WebsiteVehicleCategory.objects.values_list('code', 'name_he', 'name_en')
        codes = {code for code, he, en in matches if he.casefold() in names or en.casefold() in names}
        if not codes:
            return None

    requested = codes - {CATALOGUE_MARKER, HYBRID_CHOICE}
    groups = WebsiteVehicleGroup.objects.filter(hidden=False)
    previous_choices = requirements.get('previous_categories', ())
    if requested or previous_choices:
        legacy_ids = {pk for name in previous_choices for pk in (legacy_map or {}).get(name, ())}
        hybrid_categories = {code.removeprefix(HYBRID_PREFIX) for code in requested if code.startswith(HYBRID_PREFIX)}
        regular_categories = {code for code in requested if not code.startswith(HYBRID_PREFIX)}
        premium_sizes = regular_categories.intersection(PREMIUM_SUV_SIZES)
        regular_categories.difference_update(PREMIUM_SUV_SIZES)
        premium_variants = Q(website_variant__in=premium_sizes)
        if DEFAULT_PREMIUM_SUV_SIZE in premium_sizes:
            premium_variants |= ~Q(website_variant__in=PREMIUM_SUV_SIZES)
        groups = groups.filter(
            Q(category__code__in=regular_categories)
            | Q(vehicle_group_id__in=legacy_ids)
            | (Q(category__code__in=hybrid_categories) & HYBRID_GROUPS)
            | (Q(category__code='premium-suv') & premium_variants & ~HYBRID_GROUPS)
        )
    if hybrid_only:
        groups = groups.filter(HYBRID_GROUPS)
    return {membership.vehicle_group_id: membership for membership in groups}

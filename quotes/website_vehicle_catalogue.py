import re
import unicodedata

from django.db.models import BooleanField, Case, Prefetch, Value, When

from suppliers.models import Supplier, VehicleModel, WebsiteVehicleCategory, WebsiteVehicleGroup
from suppliers.website_categories import DEFAULT_PREMIUM_SUV_SIZE, HYBRID_GROUPS, PREMIUM_SUV_SIZES


# The catalog image contains these individual models in this order.
FLEET_PHOTOS = (
    ('yaris', 'Toyota Yaris'),
    ('corolla', 'Toyota Corolla'),
    ('octavia-estate', 'Škoda Octavia Combi'),
    ('qashqai', 'Nissan Qashqai'),
    ('yaris-cross', 'Toyota Yaris Cross'),
    ('chr', 'Toyota C-HR'),
    ('kodiaq', 'Škoda Kodiaq'),
    ('xc60', 'Volvo XC60'),
    ('a6', 'Audi A6'),
    ('caddy', 'Volkswagen Caddy Maxi'),
    ('proace', 'Toyota Proace Verso'),
    ('superb-estate', 'Škoda Superb Combi'),
    ('camry', 'Toyota Camry'),
    ('xtrail', 'Nissan X-Trail'),
    ('proace-city', 'Toyota Proace City Verso'),
    ('tucson', 'Hyundai Tucson'),
    ('d-max', 'Isuzu D-Max'),
    ('proace-city-van', 'Toyota Proace City Van'),
    ('transit', 'Ford Transit'),
    ('juke', 'Nissan Juke'),
    ('corolla-estate', 'Toyota Corolla Touring Sports Hybrid'),
    ('lexus-nx', 'Lexus NX'),
    ('xc40', 'Volvo XC40'),
    ('q7', 'Audi Q7'),
)
PHOTO_NAMES = dict(FLEET_PHOTOS)
PHOTO_NAMES.update({'superb': 'Škoda Superb', 'peugeot5008': 'Peugeot 5008'})
CATEGORY_PORTRAITS = {'large-suv': 'kodiaq', 'seven-seat-suv': 'peugeot5008', 'executive-saloon': 'superb'}
CATEGORY_EXAMPLES = {
    'small-car': 'yaris', 'family-car': 'corolla',
    'family-estate': 'octavia-estate', 'large-estate': 'superb-estate',
    **CATEGORY_PORTRAITS, 'premium-saloon': 'a6',
    'small-suv': 'juke', 'midsize-suv': 'qashqai',
    'premium-suv': 'xc60', 'premium-small-suv': 'xc40',
    'premium-midsize-suv': 'xc60', 'premium-large-suv': 'q7',
    'seven-seat-minivan': 'caddy',
    'nine-seat-minibus': 'proace', 'special-vehicles': 'proace-city',
    'special-pickup': 'd-max', 'special-m-passenger': 'proace-city',
    'special-m-cargo': 'proace-city-van', 'special-n-cargo': 'transit',
}
HYBRID_EXAMPLES = {
    'small-car': 'yaris', 'small-suv': 'yaris-cross', 'midsize-suv': 'chr',
    'family-car': 'corolla', 'family-estate': 'corolla-estate', 'premium-suv': 'lexus-nx',
}
PUBLIC_MODEL_NAMES = {
    'hyundai i30': 'Hyundai i30',
    'hyundai i 30': 'Hyundai i30',
    'lexus nx350h': 'Lexus NX 350h',
    'lexus nx 350h': 'Lexus NX 350h',
    'toyota proace long': 'Toyota Proace Verso Long',
}
MODEL_WORD_ALIASES = {'hyuindai': 'hyundai', 'tuscon': 'tucson', 'traill': 'trail', 'vw': 'volkswagen'}


def _words(value):
    plain = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode()
    name = ' '.join(MODEL_WORD_ALIASES.get(word, word) for word in re.findall(r'[a-z0-9]+', plain.lower()))
    return re.sub(r'^(?:toyota )?c ?hr\b', 'toyota c hr', name)


def model_photo(name, body_type=''):
    normalized = _words(name)
    for key, model in sorted(FLEET_PHOTOS, key=lambda row: -len(row[1])):
        match = _words(model)
        if key in ('octavia-estate', 'superb-estate') and body_type == 'ESTATE':
            match = match.removesuffix(' combi')
        if key == 'corolla-estate' and body_type == 'ESTATE':
            match = match.removesuffix(' hybrid')
        if not (normalized == match or normalized.startswith(match + ' ')
                or key == 'lexus-nx' and re.fullmatch(r'lexus nx ?\d{3}\w*', normalized)):
            continue
        if key == 'corolla' and (body_type in ('ESTATE', 'HATCHBACK') or re.search(
            r'\b(?:wagon|estate|touring|ts|combi|kombi|hatchback|hb|cross)\b', normalized,
        )):
            continue
        if key == 'proace' and 'city' in normalized:
            continue
        if key == 'transit' and body_type in ('MINIVAN', 'SUV'):
            continue
        return {'key': key, 'name': model}
    return None


def display_model(name, body_type=''):
    normalized = _words(name)
    if normalized in PUBLIC_MODEL_NAMES:
        return PUBLIC_MODEL_NAMES[normalized]
    photo = model_photo(name, body_type)
    return photo['name'] if photo else name.strip()


def unique_models(names):
    models = {}
    for name in names:
        key = _words(name)
        if key:
            models.setdefault(key, name)
    return list(models.values())


def card_model_examples(supplier_models, priority):
    by_company = [unique_models(names) for names in supplier_models.values() if names]
    by_company = [models for models in by_company if models]
    names = [*priority, *(models[0] for models in by_company),
             *(name for models in by_company for name in models[1:])]
    return unique_models(names)[:3]


def catalogue(hebrew, wording):
    categories = list(WebsiteVehicleCategory.objects.order_by('pk'))
    labels = {row.pk: row.name_he if hebrew else row.name_en for row in categories}
    regular = {row.code: {'code': row.code, 'label': labels[row.pk]} for row in categories
               if row.code not in ('special-vehicles', 'premium-suv')}
    hybrids = {}
    if any(row.code == 'premium-suv' for row in categories):
        regular.update({code: {'code': code, 'label': wording['premium_types'][code]}
                        for code in PREMIUM_SUV_SIZES})
        hybrids['hybrid-premium-suv'] = {
            'code': 'hybrid-premium-suv', 'label': wording['premium_types']['hybrid-premium-suv'], 'hybrid': True,
        }
    special = {key: {'code': key, **copy} for key, copy in wording['special_cards'].items()}
    memberships = list(WebsiteVehicleGroup.objects.filter(
        hidden=False, vehicle_group__is_active=True, vehicle_group__show_in_offers=True,
        vehicle_group__supplier__status=Supplier.Status.ACTIVE,
    ).select_related('category', 'vehicle_group__supplier').prefetch_related(Prefetch(
        'vehicle_group__models', queryset=VehicleModel.objects.filter(is_active=True), to_attr='website_models',
    )).annotate(hybrid=Case(When(HYBRID_GROUPS, then=Value(True)), default=Value(False),
                           output_field=BooleanField())).order_by('category_id', 'vehicle_group__display_order', 'pk'))
    for row in memberships:
        category = row.category
        if category.code == 'special-vehicles':
            row.web_kind = row.website_variant or category.code
            row.web_label = special.get(row.web_kind, {}).get('label', labels[category.pk])
            group_cards = special
        elif category.code == 'premium-suv':
            row.web_kind = 'hybrid-premium-suv' if row.hybrid else (
                row.website_variant if row.website_variant in PREMIUM_SUV_SIZES else DEFAULT_PREMIUM_SUV_SIZE)
            row.web_label = wording['premium_types'][row.web_kind]
            group_cards = hybrids if row.hybrid else regular
        else:
            row.web_kind = 'hybrid-' + category.code if row.hybrid else category.code
            row.web_label = labels[category.pk]
            group_cards = hybrids if row.hybrid else regular
        group = row.vehicle_group
        raw_names = list(filter(None, [row.featured_model, *(str(model) for model in group.website_models)]))
        row.photo = next((photo for name in raw_names
                          if name and (photo := model_photo(name, group.body_type))), None)
        if row.web_kind == 'nine-seat-minibus' and (not row.photo or row.photo['key'] != 'proace'):
            row.photo = category_example(row.web_kind, named=False)
        row.display_models = unique_models(display_model(name, group.body_type) for name in raw_names)
        card = group_cards.setdefault(row.web_kind, {'code': row.web_kind, 'label': row.web_label})
        card['hybrid'] = row.hybrid
        row.request_only = card.get('request_only', False)
        card.setdefault('supplier_models', {}).setdefault(group.supplier_id, []).extend(row.display_models)
        if row.photo and (not card.get('photo') or row.featured_model and not card.get('confirmed')):
            card.update(photo=row.photo, confirmed=bool(row.featured_model))
        if not row.photo:
            row.photo = category_example(row.web_kind, named=False)
    for card in [*regular.values(), *hybrids.values(), *special.values()]:
        if card['code'] in CATEGORY_PORTRAITS or not card.get('photo'):
            card['photo'] = category_example(card['code'], named=True)
        card['examples'] = card_model_examples(card.get('supplier_models', {}),
            wording['category_examples'].get(card['code'], []))
        if card['code'] == 'small-suv' and len(card['examples']) < 3:
            representative = category_example(card['code'], named=True)
            card['examples'] = unique_models([*card['examples'], representative['name']])
        if not card['examples'] and card['photo'] and card['photo']['name']:
            card['examples'] = [card['photo']['name']]
    return list(regular.values()), list(hybrids.values()), list(special.values()), memberships


def category_example(code, *, named):
    base = code.removeprefix('hybrid-')
    key = HYBRID_EXAMPLES.get(base) if base != code else None
    key = key or CATEGORY_EXAMPLES.get(base)
    if key:
        return {'key': key, 'name': PHOTO_NAMES[key] if named and (base == code or base in HYBRID_EXAMPLES) else ''}
    return None

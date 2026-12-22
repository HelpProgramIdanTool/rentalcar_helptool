"""Package the shared forms plugin with the public labels from the approved catalogue."""

import argparse
import json
import subprocess
from io import BytesIO
from pathlib import Path
from shutil import copy2

from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'wordpress' / 'rental-form-categories'
CATALOGUE = ROOT / 'suppliers' / 'data' / 'website_vehicle_categories_20261218.json'
PILOT_LABELS = ROOT / 'quotes' / 'website_quote_pilot_copy.json'
FORM_LABELS = ROOT / 'suppliers' / 'data' / 'website_form_labels.json'
FLEET_VERSION = '8184e29'
FLEET = {
    'small-car': 0, 'family-car': 1, 'family-estate': 2, 'large-estate': 11,
    'executive-saloon': 12, 'premium-saloon': 8,
    'midsize-suv': 3, 'large-suv': 6, 'premium-midsize-suv': 7,
    'seven-seat-minivan': 9, 'seven-seat-suv': 13, 'special-vehicles': 14,
    'hybrid-family-car': 1, 'hybrid-small-suv': 4, 'hybrid-midsize-suv': 5,
}
PREMIUM_PHOTOS = {'premium-small-suv': 0, 'premium-large-suv': 1}


def image_from_catalogue(filename):
    source = f'quotes/static/quotes/{filename}'
    data = subprocess.check_output(['git', 'show', f'{FLEET_VERSION}:{source}'], cwd=ROOT)
    return Image.open(BytesIO(data)).convert('RGB')


def tile(image, index, columns, rows):
    column, row = index % columns, index // columns
    width, height = image.size
    return image.crop((
        round(column * width / columns), round(row * height / rows),
        round((column + 1) * width / columns), round((row + 1) * height / rows),
    ))


def build(output_directory):
    output_directory.mkdir(parents=True, exist_ok=True)
    for filename in ('rental-form-categories.php', 'trip-categories.js', 'request-email.php', 'quantity-controls.js', 'cards.css'):
        copy2(PLUGIN / filename, output_directory / filename)
    categories = json.loads(CATALOGUE.read_text(encoding='utf-8'))
    pilot = json.loads(PILOT_LABELS.read_text(encoding='utf-8'))
    form_labels = json.loads(FORM_LABELS.read_text(encoding='utf-8'))
    public = []
    for entry in categories:
        code = entry['code']
        if code == 'premium-suv':
            for size, name in pilot['he']['premium_types'].items():
                if size.startswith('premium-'):
                    public.append(dict(code=size, name_he=name, name_en=pilot['en']['premium_types'][size]))
        elif code in form_labels:
            he, en = form_labels[code]
            public.append(dict(code=code, name_he=he, name_en=en))
        else:
            public.append({key: entry[key] for key in ('code', 'name_he', 'name_en')})
    public.extend(
        {'code': code, 'name_he': he, 'name_en': en}
        for code, (he, en) in form_labels.items() if code.startswith('hybrid-')
    )
    cars = output_directory / 'cars'
    cars.mkdir(exist_ok=True)
    fleet = image_from_catalogue('rental-fleet.jpg')
    images = {code: tile(fleet, index, 4, 4) for code, index in FLEET.items()}
    for code, model in {'large-suv': 'kodiaq', 'seven-seat-suv': 'peugeot5008', 'executive-saloon': 'superb'}.items():
        images[code] = Image.open(ROOT / 'quotes/static/quotes' / f'rental-{model}.webp').convert('RGB')
    images['nine-seat-minibus'] = image_from_catalogue('rental-minibus.webp')
    special_fleet = image_from_catalogue('rental-fleet-special.jpg')
    images['small-suv'] = tile(special_fleet, 3, 3, 2)
    images['hybrid-premium-suv'] = tile(special_fleet, 5, 3, 2)
    premium_fleet = image_from_catalogue('rental-premium-suvs.webp')
    images.update({code: tile(premium_fleet, index, 2, 1) for code, index in PREMIUM_PHOTOS.items()})
    for entry in public:
        code = entry['code']
        entry['photo'] = code
        image = ImageOps.fit(images[code], (480, 300), method=Image.Resampling.LANCZOS)
        image.save(cars / f'{code}.webp', quality=82)
    # Cached forms may still reference the former single premium SUV card.
    copy2(cars / 'premium-midsize-suv.webp', cars / 'premium-suv.webp')
    (output_directory / 'categories.json').write_text(
        json.dumps(public, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output_directory', type=Path)
    build(parser.parse_args().output_directory)

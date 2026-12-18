"""Package the shared forms plugin with the public labels from the approved catalogue."""

import argparse
import json
from pathlib import Path
from shutil import copy2


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'wordpress' / 'rental-form-categories'
CATALOGUE = ROOT / 'suppliers' / 'data' / 'website_vehicle_categories_20261218.json'


def build(output_directory):
    output_directory.mkdir(parents=True, exist_ok=True)
    for filename in ('rental-form-categories.php', 'trip-categories.js'):
        copy2(PLUGIN / filename, output_directory / filename)
    categories = json.loads(CATALOGUE.read_text(encoding='utf-8'))
    public = [{key: entry[key] for key in ('code', 'name_he', 'name_en')} for entry in categories]
    (output_directory / 'categories.json').write_text(
        json.dumps(public, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output_directory', type=Path)
    build(parser.parse_args().output_directory)

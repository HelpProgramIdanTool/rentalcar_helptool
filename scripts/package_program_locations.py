"""Build only the new WordPress plugin; never overwrite another plugin's files."""
from pathlib import Path
import hashlib
import json


def build(destination):
    root = Path(__file__).resolve().parent.parent
    target = Path(destination).resolve() / 'prc-program-locations'
    target.mkdir(parents=True, exist_ok=True)
    sources = {
        'prc-program-locations.php': root / 'wordpress/prc-program-locations/prc-program-locations.php',
        'locations.js': root / 'wordpress/prc-program-locations/locations.js',
        'city-labels-he.json': root / 'wordpress/prc-program-locations/city-labels-he.json',
        'trip-controller.js': root / 'wordpress/trip-rental-page/page.js',
    }
    hashes = {}
    for name, source in sources.items():
        data = source.read_bytes()
        (target / name).write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    (target.parent / 'manifest.json').write_text(json.dumps(hashes, indent=2), encoding='utf-8')
    print(target)
    return target


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('destination')
    build(parser.parse_args().destination)

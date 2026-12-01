"""External website form monitor supervised by Render, separate from Hostinger."""
import argparse
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from quotes.form_monitor import load_config, run_cycle, send_alert


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--loop', action='store_true')
    parser.add_argument('--test-alert', action='store_true')
    arguments = parser.parse_args()
    if arguments.loop and not load_config():
        print('FORM MONITOR: disabled until form-monitor.json is added to Render Secret Files.', flush=True)
    if arguments.test_alert:
        config = load_config()
        if not config:
            raise SystemExit('FORM MONITOR: missing /etc/secrets/form-monitor.json')
        send_alert(config, 'poland-rent-car.com / trip2poland.co.il', 'test', 'TEST')
        print('FORM MONITOR: test alert accepted by mail server. Confirm receipt in your inbox.', flush=True)
    while True:
        try:
            config = load_config()
            if config:
                run_cycle(config, force=not arguments.loop)
        except Exception:
            if not arguments.loop:
                raise
            print('FORM MONITOR: check could not complete; retry in 30 seconds.', flush=True)
        if not arguments.loop:
            if not config:
                raise SystemExit('FORM MONITOR: missing /etc/secrets/form-monitor.json')
            break
        time.sleep(30)

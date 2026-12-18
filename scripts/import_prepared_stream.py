"""Import each prepared archive day as it appears in a manifest."""
import argparse
import json
import time
from pathlib import Path

from scripts import import_all_intraday_archives as archive
from scripts.prepare_intraday_parallel import import_one


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--stage-dir', type=Path, required=True)
    args = p.parse_args()
    manifest = args.stage_dir / 'manifest.jsonl'
    output = args.stage_dir / 'import.jsonl'
    seen = set()
    retry_after = {}
    if output.exists():
        for line in output.read_text(encoding='utf-8').splitlines():
            try:
                item = json.loads(line)
                if item.get('state') == 'imported':
                    seen.add((item['ins'], item['day'], item['sha256']))
            except (ValueError, KeyError):
                continue
    with archive.db_connect() as conn, output.open('a', encoding='utf-8') as log:
        while True:
            with manifest.open(encoding='utf-8') as source:
                for line in source:
                    try:
                        item = json.loads(line)
                        key = (item['ins'], item['day'], item['sha256'])
                    except (ValueError, KeyError):
                        continue
                    if item.get('state') == 'prepared' and key not in seen and time.monotonic() >= retry_after.get(key, 0):
                        result = import_one(conn, item, log)
                        if result['state'] == 'imported':
                            seen.add(key)
                        elif result.get('error') in ('LockNotAvailable', 'QueryCanceled', 'DeadlockDetected', 'OperationalError'):
                            retry_after[key] = time.monotonic() + 60
                        else:
                            seen.add(key)
            time.sleep(5)


if __name__ == '__main__':
    main()

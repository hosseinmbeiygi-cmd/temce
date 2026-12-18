#!/usr/bin/env python3
"""Launch the project's existing importers, individually or from a job file."""
import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = [
    'import_all_intraday_archives.py', 'import_brsapi_transaction_artifacts.py',
    'import_webmellat_archived_trades.py', 'import_cached_trades.py',
    'import_transactions.py', 'import_transactions_data.py', 'import_transaction_top43.py',
    'backfill_tsetmc_intraday_gaps.py', 'import_local_tseclient_daily.py',
    'import_verified_tseclient_history.py', 'import_history_data.py', 'import_history_to_db.py',
    'import_initial_symbols.py', 'import_quotes.py', 'import_real_legal.py',
    'import_shareholders.py', 'import_corporate_actions.py', 'import_gold_currency_history.py',
    'import_data.py', 'ingest_manual.py', 'ingest_with_library.py',
]


def execute(jobs, log_dir):
    log_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for job in jobs:
        name, args = job['script'], job.get('args', [])
        if name not in SCRIPTS or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ValueError(f'Invalid job: {name}')
        print(f'\nRunning {name} {args}', flush=True)
        started = time.monotonic()
        try:
            code = subprocess.run([sys.executable, str(ROOT / 'scripts' / name), *args], cwd=ROOT, check=False).returncode
        except OSError as exc:
            print(f'Could not start {name}: {exc}', flush=True)
            code = 1
        results.append({'script': name, 'args': args, 'exit_code': code, 'seconds': round(time.monotonic() - started, 2)})
        print(f'Finished {name}: exit={code}, seconds={results[-1]["seconds"]}', flush=True)
    report = log_dir / ('ingestion_manager_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.json')
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'Report: {report}')
    return int(any(r['exit_code'] != 0 for r in results))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--list', action='store_true', help='List supported scripts')
    p.add_argument('--jobs', type=Path, help='JSON file containing a list of jobs')
    p.add_argument('--script', choices=SCRIPTS, help='Run a single script; pass its arguments after --')
    p.add_argument('script_args', nargs=argparse.REMAINDER)
    a = p.parse_args()
    if a.list:
        print('\n'.join(SCRIPTS))
        return 0
    if bool(a.jobs) == bool(a.script):
        p.error('Specify exactly one of --jobs or --script')
    if a.jobs:
        jobs = json.loads(a.jobs.read_text(encoding='utf-8-sig'))
        if not isinstance(jobs, list) or not jobs:
            p.error('Jobs file must contain a nonempty JSON list')
        # Validate the complete plan before launching any job.
        for job in jobs:
            if not isinstance(job, dict) or job.get('script') not in SCRIPTS or not isinstance(job.get('args', []), list) or not all(isinstance(x, str) for x in job.get('args', [])):
                p.error('Invalid job in jobs file')
    else:
        args = a.script_args[1:] if a.script_args[:1] == ['--'] else a.script_args
        jobs = [{'script': a.script, 'args': args}]
    return execute(jobs, ROOT / 'artifacts' / 'ingestion_manager')


if __name__ == '__main__':
    raise SystemExit(main())

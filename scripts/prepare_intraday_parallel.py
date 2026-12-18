"""Prepare archive days in parallel, then import prepared days serially."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pickle
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

from psycopg2.extras import execute_values

from scripts import import_all_intraday_archives as archive

ROOT = Path(__file__).resolve().parents[1]


def import_one(conn, item, log):
    result = dict(item)
    try:
        data = Path(item['prepared']).read_bytes()
        if hashlib.sha256(data).hexdigest() != item['sha256']:
            raise ValueError('prepared file checksum mismatch')
        args = pickle.loads(data)
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='90s'")
            inserted = 0
            for start in range(0, len(args), 2000):
                page = args[start:start + 2000]
                got = execute_values(cur, f'INSERT INTO {archive.TABLE} '
                    '(symbol,gregorian_date,trade_date,shamsi_date,ins_id,instrument_id,"row",time,volume,price,canceled,source_key) '
                    'VALUES %s ON CONFLICT (source_key,gregorian_date) DO NOTHING RETURNING source_key',
                    page, page_size=len(page), fetch=True)
                inserted += len(got)
        conn.commit()
        result.update(state='imported', inserted=inserted, conflicts=len(args)-inserted)
    except Exception as exc:
        conn.rollback()
        result.update(state='failed', error=type(exc).__name__, reason=str(exc)[:500])
    result['utc'] = datetime.now(timezone.utc).isoformat()
    log.write(json.dumps(result, ensure_ascii=True) + '\n'); log.flush()
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return result


def prepare(job):
    ins, day, filename, expected, refkind, destination = job
    path = Path(filename)
    try:
        raw = archive.load_raw(path)
        provider = archive.source_kind(path)
        if expected is None and ins == '67141987086032267':
            expected = archive.derive_archive_reference(raw, provider)
            refkind = 'derived_from_archive'
        if expected is None:
            return {'state': 'no_reference', 'ins': ins, 'day': day, 'path': filename}
        rows = (archive.prepare_ticks(raw, ins, date.fromisoformat(day), *expected)
                if provider == 'tsetmc' else archive.parse_brsapi_ticks(raw, expected))
        args = archive.make_args(ins, date.fromisoformat(day), provider, rows)
        target = Path(destination) / ins / (day + '.pickle')
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix('.tmp')
        with temp.open('wb') as f:
            pickle.dump(args, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(temp, target)
        return {'state': 'prepared', 'ins': ins, 'day': day, 'path': filename,
                'prepared': str(target), 'rows': len(args), 'reference': refkind,
                'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}
    except Exception as exc:
        return {'state': 'failed', 'ins': ins, 'day': day, 'path': filename,
                'error': type(exc).__name__, 'reason': str(exc)[:500]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--workers', type=int, default=2)
    p.add_argument('--stage-dir', type=Path, required=True)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--resume', action='store_true')
    p.add_argument('--stream', action='store_true', help='Import prepared days while other days are prepared')
    p.add_argument('--symbol-id', choices=sorted(archive.SYMBOLS))
    p.add_argument('--days-file', type=Path)
    a = p.parse_args()
    if not 1 <= a.workers <= 4:
        p.error('workers must be between 1 and 4 to limit system load')
    if a.days_file and not a.symbol_id:
        p.error('--days-file requires --symbol-id')
    if a.stream and not a.apply:
        p.error('--stream requires --apply')
    a.stage_dir.mkdir(parents=True, exist_ok=True)
    manifest = a.stage_dir / 'manifest.jsonl'
    if manifest.exists() and not a.resume:
        p.error('stage directory already has a manifest; choose a new directory')
    days_filter = set(a.days_file.read_text(encoding='utf-8').splitlines()) if a.days_file else None
    found = archive.discover_archives()
    with archive.db_connect() as conn:
        refs = archive.load_daily_references(conn)
    jobs = []
    for ins, days in found.items():
        if a.symbol_id and ins != a.symbol_id:
            continue
        for day, paths in sorted(days.items()):
            if days_filter is not None and day not in days_filter:
                continue
            expected = refs[ins].get(day)
            jobs.append((ins, day, str(archive.choose_candidate(paths)), expected,
                         'historical_daily_db' if ins == '67141987086032267' else 'official_daily', str(a.stage_dir)))
    prepared = []
    if a.resume and manifest.exists():
        allowed = {(j[0], j[1], j[2]) for j in jobs}
        with manifest.open(encoding='utf-8') as f:
            for line in f:
                try:
                    item = json.loads(line)
                    path = Path(item['prepared'])
                    if (item['state'] == 'prepared' and (item['ins'], item['day'], item['path']) in allowed
                            and hashlib.sha256(path.read_bytes()).hexdigest() == item['sha256']):
                        prepared.append(item)
                except (ValueError, KeyError, OSError):
                    continue
        done = {(x['ins'], x['day']) for x in prepared}
        jobs = [j for j in jobs if (j[0], j[1]) not in done]
    print(f'Preparing {len(jobs)} days with {a.workers} workers; reusing {len(prepared)}', flush=True)
    if a.stream:
        import_log = a.stage_dir / 'import.jsonl'
        done = set()
        if a.resume and import_log.exists():
            with import_log.open(encoding='utf-8') as f:
                for line in f:
                    try:
                        item = json.loads(line)
                        if item.get('state') == 'imported':
                            done.add((item['ins'], item['day'], item['sha256']))
                    except (ValueError, KeyError):
                        continue
        with manifest.open('a' if a.resume else 'x', encoding='utf-8') as log, import_log.open('a' if a.resume else 'x', encoding='utf-8') as output, archive.db_connect() as conn, ProcessPoolExecutor(max_workers=a.workers) as pool:
            results = pool.map(prepare, jobs, chunksize=1)
            for item in prepared:
                if (item['ins'], item['day'], item['sha256']) not in done:
                    import_one(conn, item, output)
            for result in results:
                log.write(json.dumps(result, ensure_ascii=True) + '\n'); log.flush()
                print(json.dumps(result, ensure_ascii=True), flush=True)
                if result['state'] == 'prepared':
                    import_one(conn, result, output)
        return
    with manifest.open('a' if a.resume else 'x', encoding='utf-8') as log, ProcessPoolExecutor(max_workers=a.workers) as pool:
        for result in pool.map(prepare, jobs, chunksize=1):
            log.write(json.dumps(result, ensure_ascii=True) + '\n'); log.flush()
            print(json.dumps(result, ensure_ascii=True), flush=True)
            if result['state'] == 'prepared':
                prepared.append(result)
    if not a.apply:
        print('Preparation completed; no rows written.', flush=True)
        return
    print(f'Preparation finished. Importing {len(prepared)} days.', flush=True)
    import_log = a.stage_dir / 'import.jsonl'
    if a.resume and import_log.exists():
        done = set()
        with import_log.open(encoding='utf-8') as f:
            for line in f:
                try:
                    item = json.loads(line)
                    if item.get('state') == 'imported':
                        done.add((item['ins'], item['day'], item['sha256']))
                except (ValueError, KeyError):
                    continue
        prepared = [x for x in prepared if (x['ins'], x['day'], x['sha256']) not in done]
    with import_log.open('a' if a.resume else 'x', encoding='utf-8') as log, archive.db_connect() as conn:
        for item in prepared:
            result = dict(item)
            try:
                data = Path(item['prepared']).read_bytes()
                if hashlib.sha256(data).hexdigest() != item['sha256']:
                    raise ValueError('prepared file checksum mismatch')
                args = pickle.loads(data)
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout='90s'")
                    inserted = 0
                    for start in range(0, len(args), 2000):
                        page = args[start:start + 2000]
                        got = execute_values(cur, f'INSERT INTO {archive.TABLE} '
                            '(symbol,gregorian_date,trade_date,shamsi_date,ins_id,instrument_id,"row",time,volume,price,canceled,source_key) '
                            'VALUES %s ON CONFLICT (source_key,gregorian_date) DO NOTHING RETURNING source_key',
                            page, page_size=len(page), fetch=True)
                        inserted += len(got)
                conn.commit()
                result.update(state='imported', inserted=inserted, conflicts=len(args)-inserted)
            except Exception as exc:
                conn.rollback()
                result.update(state='failed', error=type(exc).__name__, reason=str(exc)[:500])
            result['utc'] = datetime.now(timezone.utc).isoformat()
            log.write(json.dumps(result, ensure_ascii=True) + '\n'); log.flush()
            print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == '__main__':
    main()

"""Audit raw TseClient 2.0 daily CSVs against an archived official TSETMC bundle.

Only exact matches to a uniquely identified instrument are eligible. LOW is
not imported from the export. Adjusted exports and unverified rows are excluded.
The dry run produces auditable copies; --apply only appends to local TEMCE.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

import jdatetime

try:
    from . import materialize_tsetmc_daily_pilot as official
except ImportError:
    import materialize_tsetmc_daily_pilot as official

HEADER = (
    'ticker','dtyyyymmdd','open','high','low','close','vol','openint','openint',
    'openint','col11','col12','col13','col14','col15',
)
# CSV positions: true low is absent and comes from the official reference only.
CHECKS = {2:5, 3:6, 4:10, 5:8, 6:12, 7:13, 8:11, 9:10, 14:9}
MAX_CSV_BYTES = 16 * 1024 * 1024
ASCII_DAY = re.compile(r'[0-9]{8}\Z', re.ASCII)

def norm(value):
    value = unicodedata.normalize('NFC', official._symbol(value))
    return ' '.join(value.replace('_', ' ').replace('\u200c', ' ').split()).casefold()

def source_token(value):
    return norm(value).replace(' ', '')

def finite(value):
    if len(value) > 48:
        raise ValueError('numeric value too long')
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError('non-finite')
    return result

def validate_row(row, identity, indexed):
    if len(row) != 15:
        return None, 'wrong_column_count'
    if (norm(row[0]), row[10].strip().upper(), norm(row[11])) != identity:
        return None, 'row_identity_disagrees'
    try:
        if not ASCII_DAY.fullmatch(row[1]):
            raise ValueError
        day = datetime.strptime(row[1], '%Y%m%d').date()
        jalali = jdatetime.date.fromgregorian(date=day)
        shamsi = f'{jalali.year:04d}{jalali.month:02d}{jalali.day:02d}'
        if row[12] != shamsi or row[13] != shamsi:
            return day, 'dual_date_disagrees'
        count, volume = finite(row[8]), finite(row[6])
        if count == volume == 0:
            return day, 'no_trade_row'
        if count <= 0 or volume <= 0:
            return day, 'invalid_trade_totals'
        ref = indexed.get(day)
        if ref is None:
            return day, 'no_verified_official_reference'
        if not all(finite(row[ci]) == ref[ri] for ci, ri in CHECKS.items()):
            return day, 'values_disagree_with_official'
    except (ValueError, InvalidOperation, OverflowError):
        return None, 'invalid_number_or_date'
    return day, 'matched'

def audit(folder, archive):
    folder, archive = folder.resolve(strict=True), archive.resolve(strict=True)
    if not folder.is_dir() or folder.name.casefold() == 'adjusted':
        raise ValueError('expected a directory of unadjusted CSV exports')
    ref_rows, ref_report = official.load_pilot(archive)
    digest = ref_report['catalog_sha256']
    raw_catalog = official._read(archive, 'catalog.raw.txt.gz', compressed=True, sha256=digest)
    identities = defaultdict(set)
    for rec in raw_catalog.decode('utf-8-sig').split(';'):
        parts = rec.split(',')
        if len(parts) != 18:
            continue
        key = norm(parts[5]), parts[4].strip().upper(), norm(parts[3])
        if all(key):
            identities[key].add(parts[0].strip())
    by_instrument = defaultdict(dict)
    for r in ref_rows:
        by_instrument[r[0]][r[1]] = r
    funded_names = {source_token(r[3]) for r in ref_rows}
    counts = Counter()
    outcomes = []
    proposed = defaultdict(list)
    for path in sorted(folder.glob('*.csv')):
        counts['raw_csv_files'] += 1
        # File names only shortlist files; no name alone can authorize an import.
        if source_token(path.stem) not in funded_names:
            counts['not_shortlisted_by_reference'] += 1
            continue
        if path.resolve().parent != folder or not path.is_file() or path.stat().st_size > MAX_CSV_BYTES:
            counts['invalid_file_path_or_size'] += 1
            continue
        with path.open('rb') as fh:
            payload = fh.read(MAX_CSV_BYTES + 1)
        if len(payload) > MAX_CSV_BYTES:
            counts['invalid_file_path_or_size'] += 1
            continue
        file_hash = hashlib.sha256(payload).hexdigest()
        try:
            rd = csv.reader(io.StringIO(payload.decode('utf-8-sig')), strict=True)
            header = tuple(x.strip().strip('<>').casefold() for x in next(rd, ()))
            if header != HEADER:
                raise ValueError('unrecognized header')
            rows = list(rd)
        except (UnicodeDecodeError, csv.Error, ValueError):
            counts['invalid_csv'] += 1
            outcomes.append({'file':path.name,'sha256':file_hash,'reason':'invalid_csv'})
            continue
        keys = {(norm(r[0]),r[10].strip().upper(),norm(r[11])) for r in rows if len(r)==15}
        key = next(iter(keys)) if len(keys)==1 else None
        codes = identities.get(key,())
        code = next(iter(codes)) if len(codes)==1 else None
        if code not in by_instrument:
            counts['unverified_or_ambiguous_file'] += 1
            outcomes.append({'file':path.name,'sha256':file_hash,'reason':'no_unique_official_match'})
            continue
        daily = by_instrument[code]
        local = Counter()
        matched = {}
        seen = set()
        for row in rows:
            day, reason = validate_row(row, key, daily)
            date_key = row[1] if len(row)>=2 and ASCII_DAY.fullmatch(row[1]) else None
            if date_key and date_key in seen:
                local['duplicate_date_file_withheld'] += 1
            if date_key:
                seen.add(date_key)
            local[reason] += 1
            if reason == 'matched':
                matched[day] = daily[day]
        reason = 'duplicate_date' if local['duplicate_date_file_withheld'] else None
        if reason is None:
            proposed[code].append((matched, file_hash))
        counts.update(local)
        outcomes.append({'file':path.name,'sha256':file_hash,'ins_code':code,
                         'reason':reason,'rows':len(rows),'counts':dict(local)})
    output = []
    for code, items in proposed.items():
        if len(items)!=1:
            counts['duplicate_instrument_files_withheld'] += len(items)
            continue
        series, digest = items[0]
        output.extend((r,digest) for r in series.values())
    output.sort(key=lambda row:row[0][:2])
    return output, {'counts':dict(counts),'files':outcomes,
                    'verified_rows':len(output),'verified_instruments':len({r[0] for r,_ in output}),
                    'catalog_sha256':ref_report['catalog_sha256']}

def append_to_app(verified):
    import psycopg2
    from psycopg2.extras import execute_values
    dsn = next((line.partition('=')[2].strip().strip('"').strip("'") for line in
                (official._ROOT / '.env').read_text(encoding='utf-8-sig').splitlines()
                if line.startswith('DATABASE_URL=')), '').replace('postgresql+asyncpg://','postgresql://',1)
    target = urlsplit(dsn)
    if target.scheme not in ('postgresql','postgres') or target.hostname not in (
        'localhost','127.0.0.1','::1') or target.path != '/my_first_db':
        raise ValueError('not the audited local TEMCE database')
    counts = Counter()
    conn=psycopg2.connect(dsn, connect_timeout=10, application_name='temce_tseclient_verified_import')
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout='2s'")
            cur.execute("SET LOCAL statement_timeout='30s'")
            cur.execute("SELECT to_regclass('public.temce_tsetmc_daily_archive')")
            if cur.fetchone()[0] is None:
                raise ValueError('existing audited daily archive table not found; no schema change made')
            rows = [r for r, _ in verified]
            if not rows:
                return {}
            counts['archive_inserted'] = len(execute_values(cur,official.INSERT_SQL,rows,page_size=300,fetch=True))
            # The active schema does not have daily_history.instrument_id.
            # The UI's existing unadjusted series supports both official ID and label.
            cur.execute("SELECT id,l18,isin FROM public.instrument_master WHERE id=ANY(%s)",
                        (list({r[0] for r in rows}),))
            master = {code:(norm(label),isin) for code,label,isin in cur.fetchall()}
            ids_by_name = defaultdict(set)
            for r in rows:
                ids_by_name[norm(r[3])].add(r[0])
            # Stabilize the anti-join against concurrent writers with alternative
            # date spellings/times. Existing transactions are never modified.
            cur.execute("LOCK TABLE public.brsapi_candlesticks IN SHARE ROW EXCLUSIVE MODE")
            labels = list({r[3] for r in rows})
            codes = list({r[0] for r in rows})
            cur.execute("""SELECT symbol,ins_id,gregorian_date,date FROM public.brsapi_candlesticks
                WHERE candle_type='2' AND symbol=ANY(%s)""", (labels,))
            existing_ids = defaultdict(set)
            existing_dates = defaultdict(set)
            existing_raw = defaultdict(set)
            for label,code,day,raw in cur.fetchall():
                key = norm(label)
                if code:
                    existing_ids[key].add(code.strip())
                if day:
                    existing_dates[key].add(day)
                if raw:
                    existing_raw[key].add(raw.strip().replace('/','-'))
            cur.execute("""SELECT ins_id,gregorian_date FROM public.brsapi_candlesticks
                WHERE candle_type='2' AND ins_id=ANY(%s) AND gregorian_date IS NOT NULL""", (codes,))
            id_dates = set(cur.fetchall())
            add = []
            for r in rows:
                label = norm(r[3])
                if (master.get(r[0]) != (label,r[2]) or len(ids_by_name[label]) != 1
                        or existing_ids[label] - {r[0], ''}):
                    counts['app_ambiguous_or_unmapped'] += 1
                    continue
                if r[11] > 2**31-1:
                    counts['app_count_outside_range'] += 1
                    continue
                jd = jdatetime.date.fromgregorian(date=r[1])
                shamsi = f'{jd.year:04d}-{jd.month:02d}-{jd.day:02d}'
                if (r[1] in existing_dates[label] or (r[0],r[1]) in id_dates
                        or {shamsi,shamsi.replace('-',''),r[1].isoformat(),
                            r[1].strftime('%Y%m%d')} & existing_raw[label]):
                    counts['app_existing_untouched'] += 1
                    continue
                add.append((r[0],r[0],r[3],r[1],shamsi,shamsi,'',r[5],r[6],r[7],r[8],r[12],r[11],'2'))
            if add:
                sql="""INSERT INTO public.brsapi_candlesticks
                    (ins_id,instrument_id,symbol,gregorian_date,shamsi_date,date,time,
                     "open",high,low,"close",volume,count,candle_type)
                    VALUES %s ON CONFLICT (symbol,date,time,candle_type) DO NOTHING
                    RETURNING ins_id,gregorian_date"""
                counts['app_inserted']=len(execute_values(cur,sql,add,page_size=300,fetch=True))
                counts['app_existing_untouched'] += len(add)-counts['app_inserted']
            counts.setdefault('app_inserted', 0)
    finally:
        conn.close()
    return dict(counts)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--folder',required=True,type=Path)
    parser.add_argument('--archive',type=Path,default=official._ARCHIVE)
    parser.add_argument('--out',required=True,type=Path,help='new directory inside project artifacts')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    out=args.out.resolve()
    if out.parent!=(official._ROOT/'artifacts').resolve():
        parser.error('output must be a new immediate subdirectory of project artifacts')
    verified, report=audit(args.folder,args.archive)
    out.mkdir(exist_ok=False)
    with (out/'verified.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow((*official._COLUMNS,'local_csv_sha256'))
        writer.writerows((*r,digest) for r,digest in verified)
    report['mode']='apply' if args.apply else 'dry_run'
    status=0
    if args.apply:
        try:
            report['database']=append_to_app(verified)
        except Exception as e:
            report['database_error']=type(e).__name__
            report['sqlstate']=getattr(e,'pgcode',None)
            if isinstance(e,ValueError):
                report['database_detail']=str(e)
            status=2
    (out/'report.json').write_text(json.dumps(report,ensure_ascii=True,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='files'}))
    return status

if __name__=='__main__':
    raise SystemExit(main())


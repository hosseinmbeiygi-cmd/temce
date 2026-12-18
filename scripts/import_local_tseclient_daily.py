"""Append validated TseClient daily exports to the TEMCE history/chart readers."""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import shutil
import re
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import jdatetime
import psycopg2
from psycopg2.extras import execute_values

from import_verified_tseclient_history import HEADER, finite, norm
import materialize_tsetmc_daily_pilot as official

ROOT = official._ROOT
RAW = Path.home() / 'Desktop' / 'TseClient 2.0'
ADJ = Path.home() / 'Documents' / 'TseClient 2.0' / 'Adjusted'
ISIN = r'([A-Z]{2}[A-Z0-9]{10})'
EXPECTED_HASH = 'a10b7068ec0a0f16aa7560dc0315f3bf21f0f5651c155a70981639ab3fc4c8ce'
DAY = re.compile(r'[0-9]{8}\Z')
NOW = datetime.now(ZoneInfo('Asia/Tehran')).date()
COMPACT = re.compile(r'([0-9]{4})[-/]?([0-9]{2})[-/]?([0-9]{2})\Z')


@dataclass(frozen=True, slots=True)
class Bar:
    day: date
    jalali: str
    prices: tuple
    volume: int
    value: Decimal
    count: int

    def totals(self):
        return self.volume, self.value, self.count


def catalog():
    with gzip.open(official._ARCHIVE / 'catalog.raw.txt.gz', 'rb') as f:
        payload = f.read(16 * 1024 * 1024)
    if hashlib.sha256(payload).hexdigest() != EXPECTED_HASH:
        raise ValueError('offline official catalogue hash mismatch')
    lookup, names = defaultdict(set), defaultdict(set)
    for item in payload.decode('utf-8-sig').split(';'):
        p = item.split(',')
        if len(p) != 18 or not official._ID.fullmatch(p[0]) or not p[5].strip():
            continue
        identity = (p[0],p[1],p[5],p[4].strip().upper(),p[3],p[6])
        names[norm(p[5])].add(p[0])
        for key in {p[1], p[7]}:
            if official._ISIN.fullmatch(key):
                lookup[key].add(identity)
    return lookup, names


def source_text(payload):
    return payload.decode('utf-16' if payload.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig')


def identity_matches(r, identity, adjusted):
    suffix = '-\u062a' if adjusted else ''
    english = '-a' if adjusted else ''
    for idx, canonical, marker in [(0,identity[2],suffix),(11,identity[4],english),(12,identity[5],suffix)]:
        field = r[idx].strip()
        if marker and not field.endswith(marker):
            return False
        if marker:
            field = field[:-len(marker)]
        if idx == 12:  # The exact ticker and English label already identify the listing.
            continue  # Issuer name in older exports may differ from current issuer name.
        if norm(field) != norm(canonical):
            return False
    return r[10].strip().upper() == identity[3] and bool(identity[3]) and bool(norm(identity[4]))


def read_bars(path, identity, adjusted):
    with path.open('rb') as f:
        payload = f.read(16 * 1024 * 1024 + 1)
    if len(payload) > 16 * 1024 * 1024:
        raise ValueError('file_too_large')
    digest = hashlib.sha256(payload).hexdigest()
    reader = csv.reader(io.StringIO(source_text(payload)),strict=True)
    header = tuple(x.strip().strip('<>').casefold() for x in next(reader, ()))
    if header != HEADER:
        raise ValueError('wrong_header')
    rows, seen, tally = {}, set(), Counter()
    for r in reader:
        if len(r) != 15 or not identity_matches(r,identity,adjusted):
            raise ValueError('row_identity_or_schema_disagrees')
        s = r[1]
        if s in seen:
            raise ValueError('duplicate_date')
        seen.add(s)
        try:
            if not DAY.fullmatch(s):
                raise ValueError
            d = date(int(s[:4]),int(s[4:6]),int(s[6:8]))
            j = jdatetime.date.fromgregorian(date=d)
            js = f'{j.year:04d}-{j.month:02d}-{j.day:02d}'
            if r[13] != js.replace('-','') or not date(1990,1,1) <= d <= NOW:
                raise ValueError
            op, hi, lo, cl, last, prev = (finite(r[i]) for i in (2,3,4,5,14,9))
            n, v, val = (finite(r[i]) for i in (8,6,7))
            if n == v == val == 0:
                tally['no_trade'] += 1
                continue
            if not (0 < n < 2**31 and 0 < v < 2**63 and 0 < val < 10**22
                    and n == int(n) and v == int(v)
                    and 0 <= prev < 10**11 and all(0 < p < 10**11 for p in (op,hi,lo,cl,last))):
                raise ValueError
            e = Decimal('0.51') if adjusted else Decimal(0)
            if not (lo <= hi and lo-e <= min(op,last) <= max(op,last) <= hi+e):
                raise ValueError
            # Settlement may legitimately lie outside trades due to base volume.
        except (ValueError, ArithmeticError, OverflowError):
            tally['invalid_values_or_date'] += 1
            continue
        rows[d] = Bar(d,js,(op,hi,lo,cl,last,prev),int(v),val,int(n))
    return rows,tally,digest


def paired(raw, adj):
    if raw.totals() != adj.totals():
        return False
    ratio = adj.prices[3]/raw.prices[3]
    if not Decimal(0) < ratio <= Decimal('1.0001'):
        return False
    for i in (0,1,2,4):
        # OHLC exported at either two decimals or whole rials. Include only
        # propagated rounding of the closing price that was used as the anchor.
        tolerance = (Decimal('0.51') if i in (1,2) else Decimal('0.011'))
        tolerance += Decimal('0.006')*raw.prices[i]/raw.prices[3]
        if abs(adj.prices[i]-ratio*raw.prices[i]) > tolerance:
            return False
    return True


def sql_connection():
    dsn=next(x.split('=',1)[1].strip().strip("'\"") for x in
             (ROOT/'.env').read_text(encoding='utf-8-sig').splitlines()
             if x.startswith('DATABASE_URL=')).replace('postgresql+asyncpg://','postgresql://',1)
    target=urlsplit(dsn)
    if target.hostname not in ('localhost','127.0.0.1','::1') or target.path != '/my_first_db':
        raise ValueError('refusing non-local or unexpected database')
    return psycopg2.connect(dsn,connect_timeout=7,application_name='temce_tseclient_local_history')


def date_from_fields(d, raw):
    match = COMPACT.fullmatch(raw.strip()) if raw else None
    if not match:
        return d if not raw or not raw.strip() else None
    try:
        y,m,dd=(int(x) for x in match.groups())
        return jdatetime.date(y,m,dd).togregorian() if y < 1600 else date(y,m,dd)
    except ValueError:
        return None


def close_to(x,y,tol=0):
    try:
        return math.isfinite(float(x)) and abs(Decimal(str(x))-Decimal(str(y))) <= tol
    except (ValueError,ArithmeticError,TypeError):
        return False


def plan(cur, ident, label, raw, adjusted, tally):
    code = ident[0]
    cur.execute("""select ins_id,instrument_id,gregorian_date,date,price_first,price_max,
                          price_min,price_close,price_last,price_yesterday,trade_volume,trade_count,trade_value
                   from public.brsapi_historical_daily
                   where symbol=ANY(%s) or ins_id=%s or instrument_id=%s""",
                (list({ident[2],label}),code,code))
    h = defaultdict(list)
    for ins,fk,d,ds,*vals in cur.fetchall():
        if any(x and x != code for x in (ins,fk)):
            raise ValueError('history_symbol_linked_to_different_ID')
        decoded = date_from_fields(d,ds)
        if decoded and d and d!=decoded:
            tally['existing_history_gregorian_date_disagrees']+=1
        d=decoded
        if d is None:
            if not ds or not ds.strip():
                tally['existing_undated_history_untouched'] += 1
                continue
            raise ValueError('history_unparseable_existing_date')
        h[d].append(vals)
    cur.execute("""select ins_id,instrument_id,gregorian_date,date,candle_type,open,high,low,close,volume
                   from public.brsapi_candlesticks
                   where (symbol=ANY(%s) or ins_id=%s or instrument_id=%s) and candle_type in ('2','3')""",
                (list({ident[2],label}),code,code))
    candles = {'2':defaultdict(list),'3':defaultdict(list)}
    for ins,fk,d,ds,kind,*vals in cur.fetchall():
        if any(x and x != code for x in (ins,fk)):
            raise ValueError('candle_symbol_linked_to_different_ID')
        decoded = date_from_fields(d,ds)
        if decoded and d and d!=decoded:
            tally['existing_candle_gregorian_date_disagrees']+=1
        d=decoded
        if d is None:
            if not ds or not ds.strip():
                tally['existing_undated_candle_untouched'] += 1
                continue
            raise ValueError('candle_unparseable_existing_date')
        candles[kind][d].append(vals)
    cur.execute("""select trade_date,price_open,price_high,price_low,price_close,
                          price_last,price_yesterday,trade_volume,trade_count,trade_value
                   from public.temce_tsetmc_daily_archive where ins_code=%s""",(code,))
    ref = {d:vals for d,*vals in cur.fetchall()}
    history_add, charts_add, eligible = [], [], {}
    for d,b in raw.items():
        actual = b.prices+b.totals()[0:1]+(b.count,b.value)
        independent = ([ref[d]] if d in ref else []) + h.get(d,[])
        # Every available core price or positive trade counter must match.
        if any(any(v is not None and (i < 6 or v != 0) and not close_to(v,actual[i])
                   for i,v in enumerate(old)) for old in independent):
            tally['raw_disagrees_with_existing_daily_reference'] += 1
            continue
        op,hi,lo,cl,last,prev=b.prices
        if any(not all(close_to(v,w) for v,w in zip(old,(op,hi,lo,last,b.volume)))
               for old in candles['2'].get(d,[])):
            tally['raw_disagrees_with_existing_candle'] += 1
            continue
        eligible[d] = b
        if d not in h:
            last_change,close_change = last-prev,cl-prev
            lp = 100*last_change/prev if prev else None
            cp = 100*close_change/prev if prev else None
            history_add.append((code,code,label,d,b.jalali,b.jalali,'',b.count,b.volume,b.value,
                                lo,hi,prev,op,last,last_change,lp,cl,close_change,cp))
        else:
            tally['daily_already_present'] += 1
        if d not in candles['2']:
            charts_add.append((code,code,label,d,b.jalali,b.jalali,'',op,hi,lo,last,b.volume,b.count,'2'))
        else:
            tally['unadjusted_already_present'] += 1
    if adjusted:
        valid = {d:b for d,b in adjusted.items() if d in eligible and paired(eligible[d],b)}
        tally['adjusted_pair_missing_or_disagrees'] += len(adjusted)-len(valid)
        matches = set(candles['3']) & valid.keys()
        # Never splice different adjustment bases into a pre-existing chart.
        disagrees = any(not all(close_to(v,w,1 if j<4 else 0) for j,(v,w) in enumerate(
                          zip(old,(*valid[d].prices[:3],valid[d].prices[4],valid[d].volume))))
                        for d in matches for old in candles['3'][d])
        anchor = max(valid,default=None)
        anchored = anchor is not None and anchor == max(eligible) and close_to(
            valid[anchor].prices[3],eligible[anchor].prices[3],Decimal('0.011'))
        gaps = set(valid)-candles['3'].keys()
        if len(valid) < 3 or (candles['3'] and (disagrees or len(matches) < min(5,len(candles['3'])))) or (
            not candles['3'] and not anchored):
            tally['adjusted_gap_withheld_scale_unverified'] += len(gaps)
            tally['adjusted_symbols_scale_withheld'] += bool(gaps)
        else:
            for d in sorted(gaps):
                b=valid[d]; op,hi,lo,cl,last,prev=b.prices
                # Do not import a candle whose precision reverses a price bound.
                if not lo <= min(op,last) <= max(op,last) <= hi:
                    tally['adjusted_rounding_invalid_for_chart'] += 1
                    continue
                charts_add.append((code,code,label,d,b.jalali,b.jalali,'',op,hi,lo,last,b.volume,b.count,'3'))
        tally['adjusted_already_present'] += len(matches)
    return history_add, charts_add


HSQL='''insert into public.brsapi_historical_daily
(ins_id,instrument_id,symbol,gregorian_date,shamsi_date,date,time,trade_count,trade_volume,trade_value,
 price_min,price_max,price_yesterday,price_first,price_last,price_last_change,price_last_change_pct,
 price_close,price_close_change,price_close_change_pct)
values %s on conflict do nothing returning ins_id,gregorian_date'''
CSQL='''insert into public.brsapi_candlesticks
(ins_id,instrument_id,symbol,gregorian_date,shamsi_date,date,time,"open",high,low,"close",volume,count,candle_type)
values %s on conflict do nothing returning ins_id,gregorian_date,candle_type'''


def verify_check(cur,table,code,dates,label,kind=None):
    if not dates:
        return
    extra = ' AND candle_type=%s' if kind else ''
    args = (code,label,dates,kind) if kind else (code,label,dates)
    cur.execute(f'''select gregorian_date from public.{table} where ins_id=%s and instrument_id=ins_id
                    and symbol=%s and gregorian_date=any(%s){extra}''',args)
    data=[r[0] for r in cur.fetchall()]
    if len(data)!=len(dates) or set(data)!=set(dates):
        raise ValueError('post_write_identity_or_date_verify_failed')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply',action='store_true')
    p.add_argument('--only',nargs='+')
    p.add_argument('--mode',choices=('both','raw','adjusted'),default='both')
    p.add_argument('--report',required=True,type=Path)
    a=p.parse_args()
    report=a.report.resolve()
    if report.parent != (ROOT/'artifacts').resolve():
        p.error('report must be in project artifacts')
    lookup,names=catalog(); tally=Counter()
    files = {}
    for path in RAW.glob('*.csv'):
        m = re.fullmatch(ISIN,path.stem)
        if not m:
            tally['raw_backup_or_unrecognized_filename'] += 1
            continue
        files[m[1]]=path
    if not files:
        raise ValueError('no canonical raw export names in Desktop source')
    with closing(sql_connection()) as conn, report.open('x',encoding='utf-8') as out:
        def log(obj): out.write(json.dumps(obj,ensure_ascii=True)+'\n');out.flush()
        with conn.cursor() as cur:
            if a.apply:
                cur.execute("select pg_try_advisory_lock(5822268194301)")
                if not cur.fetchone()[0]:
                    raise ValueError('another TseClient daily import is active')
            cur.execute('select id,l18,isin from public.instrument_master')
            master={r[0]:(r[1],r[2]) for r in cur.fetchall()}
            master_names=defaultdict(set)
            for code,(name,_isin) in master.items():
                master_names[norm(name)].add(code)
        conn.commit()
        selected = sorted(set(a.only) & files.keys() if a.only else files)
        listed_adj = {m[1] for f in ADJ.glob('*.csv') if (m:=re.fullmatch(ISIN+'-a',f.stem))}
        log({'event':'start','apply':a.apply,'mode':a.mode,'canonical_raw_files':len(files),
             'conventional_adjusted_files':len(listed_adj),'adjusted_no_raw_pair':len(listed_adj-files.keys()),
             'excluded_raw_backup_or_unrecognized_filename':tally['raw_backup_or_unrecognized_filename'],
             'catalog_sha256':EXPECTED_HASH,'selected_files':len(selected)})
        for idx,f in enumerate(selected):
            if a.apply and idx % 8 == 0 and shutil.disk_usage(ROOT).free < 18*1024**3:
                log({'event':'stopped','reason':'disk_floor','counts':dict(tally)})
                return 2
            counted=Counter()
            ident=None
            try:
                if len(lookup[f]) != 1:
                    raise ValueError('file_ISIN_not_unique_in_official_catalogue')
                ident=next(iter(lookup[f]))
                code=ident[0]
                if code not in master or master[code][1] != ident[1]:
                    raise ValueError('canonical_master_ID_or_ISIN_unverified')
                label=master[code][0]
                if (norm(label)!=norm(ident[2]) or names[norm(label)]!={code}
                        or master_names[norm(label)]!={code}):
                    raise ValueError('canonical_ticker_ambiguous_or_disagrees')
                digestraw=digestadj=None
                raw,stats,digestraw=read_bars(files[f],ident,False)
                counted.update({'raw_'+k:v for k,v in stats.items()})
                adj={}
                if a.mode!='raw' and f in listed_adj:
                    try:
                        adj,stats,digestadj=read_bars(ADJ/(f+'-a.csv'),ident,True)
                        counted.update({'adjusted_'+k:v for k,v in stats.items()})
                    except (ValueError,csv.Error,UnicodeError) as ex:
                        counted['adjusted_entire_file_invalid']+=1
                        log({'event':'adjusted_rejected','file':f,'reason':str(ex)})
                with conn,conn.cursor() as cur:
                    cur.execute("set local statement_timeout='20s'")
                    cur.execute("set local lock_timeout='1800ms'")
                    if a.apply:
                        cur.execute('lock table public.brsapi_historical_daily, public.brsapi_candlesticks '
                                    'in share row exclusive mode')
                    history,charts=plan(cur,ident,label,raw,adj,counted)
                    if a.mode=='adjusted':
                        history=[]; charts=[row for row in charts if row[-1]=='3']
                    counted['daily_eligible_to_add']=len(history)
                    counted['unadjusted_eligible_to_add']=sum(r[-1]=='2' for r in charts)
                    counted['adjusted_eligible_to_add']=sum(r[-1]=='3' for r in charts)
                    if a.apply:
                        h=execute_values(cur,HSQL,history,page_size=500,fetch=True) if history else []
                        c=execute_values(cur,CSQL,charts,page_size=500,fetch=True) if charts else []
                        if len(h)!=len(history) or len(c)!=len(charts):
                            raise ValueError(f'unexpected_conflict_rolled_back_symbol_daily_{len(h)}_of_{len(history)}_chart_{len(c)}_of_{len(charts)}')
                        verify_check(cur,'brsapi_historical_daily',code,[r[1] for r in h],label)
                        for kind in ('2','3'):
                            verify_check(cur,'brsapi_candlesticks',code,[r[1] for r in c if r[2]==kind],label,kind)
                        counted['daily_inserted']=len(h)
                        counted['unadjusted_inserted']=sum(r[2]=='2' for r in c)
                        counted['adjusted_inserted']=sum(r[2]=='3' for r in c)
                counted['files_processed']+=1
                log({'event':'symbol','file':f,'symbol':label,'ins_code':code,
                     'raw_sha256':digestraw,'adjusted_sha256':digestadj,'counts':dict(counted)})
            except (ValueError,csv.Error,UnicodeError,psycopg2.Error) as ex:
                conn.rollback()
                counted['files_withheld']+=1
                log({'event':'withheld','file':f,'ins_code':ident[0] if ident else None,
                     'reason':str(ex) if isinstance(ex,ValueError) else type(ex).__name__,
                     'state':getattr(ex,'pgcode',None)})
                if isinstance(ex,psycopg2.Error) and getattr(ex,'pgcode',None) not in ('55P03','57014'):
                    raise
            tally.update(counted)
        log({'event':'end','counts':dict(tally)})
        print(json.dumps(dict(tally),ensure_ascii=True))


if __name__=='__main__':
    raise SystemExit(main())


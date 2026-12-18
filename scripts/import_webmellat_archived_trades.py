"""Import verified archived Webmellat sessions only; never change existing rows."""
import gzip
import hashlib
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import jdatetime
from psycopg2.extras import execute_values
from backfill_tsetmc_intraday_gaps import ROOT, OUT, FLOOR, TABLE, db_connect, prepare_ticks

sys.path.insert(0, str(ROOT))
from brsapi.models.tsetmc import build_intraday_source_key

INS = '778253364357513'
ISIN = 'IRO1BMLT0001'
SYMBOL = '\u0648\u0628\u0645\u0644\u062a'
ART = ROOT / 'artifacts'
GAP = ART / 'ayar_1000_gapfill'
SET = ART / 'five_symbols_consolidated_20261209'
BRS = ART / 'brsapi_codal_five_budget_20261209'
WHERE = 'gregorian_date=%s AND (ins_id=%s OR instrument_id=%s OR symbol=%s)'

def emit(state, **kwargs):
    print(json.dumps(dict(state=state, **kwargs), default=str, ensure_ascii=True), flush=True)

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def dated_totals():
    daily = defaultdict(dict)
    p = BRS / 'tsetmc_brsapi_refresh_20261209' / 'vebmellat_history-price.json'
    for x in json.loads(p.read_bytes()):
        parts = [int(s) for s in re.split('[-/]', x['date'])]
        d = jdatetime.date(*parts).togregorian()
        v = (int(x['tno']), int(x['tvol']))
        if d in daily['brsapi'] and daily['brsapi'][d] != v:
            raise ValueError('conflicting BRS history totals')
        daily['brsapi'][d] = v
    for p in (SET / 'tsetmc' / 'daily').glob(INS + '.*.json.gz'):
        for x in json.loads(gzip.decompress(p.read_bytes()))['closingPriceDaily']:
            d = datetime.strptime(str(x['dEven']), '%Y%m%d').date()
            v = (int(x['zTotTran']), int(x['qTotTran5J']))
            if d in daily['tsetmc'] and daily['tsetmc'][d] != v:
                raise ValueError('conflicting TSETMC history totals')
            daily['tsetmc'][d] = v
    return daily

def brs_ticks(raw, expected):
    ticks = json.loads(raw, parse_float=Decimal)
    if type(ticks) is not list or not ticks:
        raise ValueError('invalid trade payload')
    seen = {}
    for x in ticks:
        if set(x) != {'row','time','volume','price','canceled'}:
            raise ValueError('trade fields')
        row, ts, vol, price, canceled = [x[k] for k in ('row','time','volume','price','canceled')]
        if type(row) is not int or type(vol) is not int or type(canceled) is not int or canceled not in (0,1):
            raise ValueError('invalid row, volume or canceled')
        p = Decimal(str(price))
        if not (0 < row < 2**31 and 0 < vol < 2**31 and p.is_finite() and 0 < p < 2**53):
            raise ValueError('unsafe numeric bounds')
        if not isinstance(ts,str) or not re.fullmatch(r'\d{2}:\d{2}:\d{2}',ts):
            raise ValueError('invalid time')
        datetime.strptime(ts, '%H:%M:%S')
        if canceled:
            continue
        tick = (row,ts,vol,p)
        if seen.setdefault(row,tick) != tick:
            raise ValueError('conflicting trade row')
    if (len(seen),sum(v[2] for v in seen.values())) != expected:
        raise ValueError('BRS trade count or volume does not match daily history')
    return list(seen.values())

def archived():
    paths = defaultdict(list)
    receipts = defaultdict(set)
    priority = []
    for f in sorted(GAP.glob('*.jsonl')):
        for line in f.read_text(encoding='utf-8-sig').splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get('state') != 'raw_saved' or e.get('symbol') != 'vebmellat' or not e.get('sha256'):
                continue
            d = date.fromisoformat(e['day'])
            if f.name == 'webmellat_goal_1000_20261210.jsonl':
                priority.append(d)
            if '.official.' not in f.name:
                receipts[d].add(e['sha256'])
    for p in (GAP/'other_symbols_raw'/'vebmellat').glob('*.raw.json'):
        d = date.fromisoformat(p.name[:10])
        paths[d].append(('tsetmc' if '.tsetmc.' in p.name else 'brsapi',p))
    for root in (OUT/'raw',SET/'tsetmc'/'trades'):
        for p in root.glob('*/'+INS+'.*.json.gz'):
            paths[date.fromisoformat(p.parent.name)].append(('tsetmc',p))
    return paths,receipts,list(dict.fromkeys(priority))

def binding(d):
    return d,INS,INS,SYMBOL

def counts(cur,d):
    cur.execute('SELECT count(*),coalesce(sum(volume),0) FROM '+TABLE+' WHERE '+WHERE,binding(d))
    return tuple(cur.fetchone())

def make_args(d, provider, ticks):
    j = jdatetime.date.fromgregorian(date=d).strftime('%Y-%m-%d')
    out = []
    for n,t,v,p in ticks:
        if provider=='tsetmc':
            key=sha(f'tsetmc:official:v1|{INS}|{d}|{n}|{t}|{v}|{p.normalize():f}'.encode())
            t=f'{t[:2]}:{t[2:4]}:{t[4:]}'
        else:
            key=build_intraday_source_key(symbol=SYMBOL,trade_date=j,row=n)
        out.append((SYMBOL,d,j,j,INS,INS,n,t,v,p,False,key))
    if len({x[-1] for x in out}) != len(out):
        raise ValueError('source key conflict')
    return out

def run(write):
    totals=dated_totals()
    paths,receipts,priority=archived()
    days=priority+sorted(set(paths)-set(priority),reverse=True)
    finished=Counter()
    emit('inventory',days=len(days),priority_days=len(priority))
    with closing(db_connect()) as c, closing(db_connect()) as audit:
        audit.set_session(readonly=True,autocommit=True)
        with audit.cursor() as q:
            q.execute("SET statement_timeout='14s'")
            q.execute('SELECT l18,isin FROM public.instrument_master WHERE id=%s',(INS,))
            if q.fetchone() != (SYMBOL,ISIN):
                raise RuntimeError('main database canonical identity mismatch')
            for d in days:
                try:
                    q.execute('SELECT 1 FROM '+TABLE+' WHERE '+WHERE+' LIMIT 1',binding(d))
                    occupied=bool(q.fetchone())
                except Exception as e:
                    finished['db_check_failed']+=1
                    emit('db_check_failed',day=d,code=getattr(e,'pgcode',None));continue
                if occupied:
                    finished['already_present']+=1
                    continue
                verified=None
                for provider,p in sorted(paths[d],key=lambda x:x[0]!='tsetmc'):
                    try:
                        b=p.read_bytes()
                        raw=gzip.decompress(b) if p.suffix=='.gz' else b
                        digest=sha(raw)
                        if provider=='brsapi' and digest not in receipts[d]:
                            raise ValueError('missing or mismatched download receipt')
                        if p.suffix=='.gz' and not digest.startswith(p.name.split('.')[1]):
                            raise ValueError('official archive digest mismatch')
                        expected=totals[provider][d]
                        if min(expected)<=0:
                            raise ValueError('nonactive day')
                        rows=brs_ticks(raw,expected) if provider=='brsapi' else prepare_ticks(raw,INS,d,*expected)
                        verified=(provider,expected,make_args(d,provider,rows),digest)
                        break
                    except (ValueError,KeyError,TypeError,ArithmeticError,OSError) as e:
                        emit('archive_rejected',day=d,provider=provider,reason=str(e)[:160])
                if verified is None:
                    finished['not_verified']+=1
                    continue
                provider,expected,args,digest=verified
                if not write:
                    emit('preview_valid',day=d,provider=provider,rows=len(args),sha256=digest)
                    return
                if shutil.disk_usage(ROOT).free < FLOOR:
                    raise RuntimeError('disk reserve')
                try:
                    with c,c.cursor() as tx:
                        tx.execute("SET LOCAL statement_timeout='45s'")
                        tx.execute('LOCK TABLE ONLY '+TABLE+' IN SHARE ROW EXCLUSIVE MODE NOWAIT')
                        tx.execute('SELECT 1 FROM '+TABLE+' WHERE '+WHERE+' LIMIT 1',binding(d))
                        if tx.fetchone():
                            finished['already_present']+=1
                            continue
                        emit('transaction_started',day=d,provider=provider,rows=len(args))
                        execute_values(tx,'INSERT INTO '+TABLE+
                            ' (symbol,gregorian_date,trade_date,shamsi_date,ins_id,instrument_id,"row",time,volume,price,canceled,source_key) VALUES %s',
                            args,page_size=2000)
                        if counts(tx,d)!=expected:
                            raise ValueError('transaction reconciliation mismatch')
                except Exception as e:
                    finished['rolled_back']+=1
                    emit('rolled_back',day=d,code=getattr(e,'pgcode',None),error=type(e).__name__)
                    continue
                finished['committed_days']+=1
                finished['committed_rows']+=len(args)
                try:
                    if counts(q,d)!=expected:
                        raise ValueError('independent committed count/volume mismatch')
                    finished['confirmed_days']+=1
                    emit('committed_verified',day=d,provider=provider,rows=len(args),sha256=digest,volume=expected[1])
                except Exception as e:
                    emit('committed_readback_unverified',day=d,rows=len(args),error=type(e).__name__)
    emit('finished',**finished)

if __name__=='__main__':
    if sys.argv[1:] not in (['--apply'],['--preview']):
        raise SystemExit('use --preview or --apply')
    run(sys.argv[1]=='--apply')

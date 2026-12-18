"""Fill a tiny, independently verified no-adjustment band in existing type-3 tables."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from contextlib import closing

import import_local_tseclient_daily as t
from psycopg2.extras import execute_values

CANDIDATES = {"IRO1CIDC0001", "IRO1FOLD0009", "IRO1PNES0000", "IRO1TAMN0006",
              "IRT3RETF0004", "IRTKCIGL0005", "IRTKMOFD0006"}


def as_candle(bar):
    op, hi, lo, _settle, last, _yesterday = bar.prices
    return op, hi, lo, last, bar.volume


def identical(values, evidence):
    return all(t.close_to(a,b) for a,b in zip(values,evidence,strict=True))


def pick(dates, old, witnesses, raw, adj):
    """Every admitted candle was exported as adjusted and verified at factor 1."""
    validated = []
    last = max(old, default=None)
    if last is None:
        return []
    tail = [d for d in dates if d > last]
    for i, d in enumerate(dates):
        if d in old or d not in witnesses:
            continue
        if d < last:
            left, right = dates[max(0,i-3):i],dates[i+1:i+4]
            if len(left) != 3 or len(right) != 3:
                continue
            band = [*left,d,*right]
            anchors = [*left,*right]
        else:
            if not 1 <= len(tail) <= 3 or d not in tail or last not in dates:
                continue
            end = dates.index(last)
            anchors=dates[max(0,end-5):end+1]
            if len(anchors)!=6:
                continue
            band=[*anchors,*tail]
        if not all(k in witnesses and identical(as_candle(raw[k]),as_candle(adj[k]))
                   and t.close_to(raw[k].prices[3],adj[k].prices[3]) for k in band):
            continue
        if not all(len(old.get(k,())) == 1 and identical(old[k][0],as_candle(adj[k])) for k in anchors):
            continue
        if not all(t.close_to(raw[older].prices[3],raw[newer].prices[5])
                   for older,newer in zip(band[:-1],band[1:],strict=True)):
            continue
        validated.append((d,band[0],band[-1]))
    return validated


def run(apply: bool):
    official,_=t.catalog()
    with closing(t.sql_connection()) as conn:
        for f in sorted(CANDIDATES):
            identities=official.get(f,set())
            if len(identities)!=1:
                continue
            ident=next(iter(identities))
            code,isin,ticker,*_=ident
            raw,_,raw_sha=t.read_bars(t.RAW/(f+".csv"),ident,False)
            adj,_,adj_sha=t.read_bars(t.ADJ/(f+"-a.csv"),ident,True)
            with conn,conn.cursor() as x:
                x.execute("SET TRANSACTION " + ("READ WRITE" if apply else "READ ONLY"))
                x.execute("SET LOCAL statement_timeout='8s'")
                x.execute("SET LOCAL lock_timeout='1.5s'")
                x.execute("SELECT current_database(),inet_server_port()")
                if x.fetchone()!=('my_first_db',5432):
                    raise RuntimeError("wrong database")
                x.execute("SELECT id,isin,l18 FROM public.instrument_master WHERE id=%s OR l18=%s OR isin=%s",
                          (code,ticker,isin))
                m=x.fetchall()
                if len(m)!=1 or m[0][0]!=code or m[0][1]!=isin or t.norm(m[0][2])!=t.norm(ticker):
                    continue
                label=m[0][2]
                if apply:
                    x.execute("select pg_try_advisory_xact_lock(5822268194301)")
                    if not x.fetchone()[0]:
                        raise RuntimeError("another importer is active")
                    x.execute("LOCK TABLE public.brsapi_candlesticks IN SHARE ROW EXCLUSIVE MODE")
                x.execute("""SELECT ins_id,instrument_id,gregorian_date,date,open,high,low,close,volume
                    FROM public.brsapi_candlesticks
                    WHERE (ins_id=%s OR instrument_id=%s OR symbol=ANY(%s)) AND candle_type='3'""",
                    (code,code,list({ticker,label})))
                old=defaultdict(list)
                ambiguous=False
                for i,fk,greg,ds,*values in x.fetchall():
                    if any(a and a!=code for a in (i,fk)):
                        ambiguous=True
                        break
                    if d:=t.date_from_fields(greg,ds):
                        old[d].append(values)
                if ambiguous:
                    continue
                x.execute("""SELECT trade_date,isin,symbol,price_open,price_high,price_low,price_close,
                         price_last,price_yesterday,trade_volume,trade_count,trade_value
                         FROM public.temce_tsetmc_daily_archive WHERE ins_code=%s""",(code,))
                fixed={}
                for d,i,s,*v in x.fetchall():
                    if i==isin and t.norm(s)==t.norm(ticker):
                        fixed[d]=v
                dates=sorted(fixed)
                witnesses={d for d in raw.keys()&adj.keys()&fixed.keys()
                           if t.paired(raw[d],adj[d]) and identical(fixed[d],
                           (*raw[d].prices,raw[d].volume,raw[d].count,raw[d].value))}
                accepted=pick(dates,old,witnesses,raw,adj)
                batch=[]
                for d,_,_ in accepted:
                    b=adj[d]
                    op,hi,lo,last,vol=as_candle(b)
                    batch.append((code,code,label,d,b.jalali,b.jalali,'',op,hi,lo,last,vol,b.count,'3'))
                saved=[]
                if apply and batch:
                    saved=execute_values(x,t.CSQL,batch,page_size=40,fetch=True)
                    if len(saved)!=len(batch):
                        raise ValueError("unexpected existing candle; rollback")
                    t.verify_check(x,"brsapi_candlesticks",code,[v[1] for v in saved],label,"3")
            print(json.dumps({"symbol":label,"ins_code":code,"mode":"apply" if apply else "preview",
                              "raw_sha256":raw_sha,"adjusted_sha256":adj_sha,
                              "accepted":[[v.isoformat() for v in entry] for entry in accepted],
                              "inserted":len(saved)},ensure_ascii=True),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    run(parser.parse_args().apply)


"""Append verified, already-downloaded official Codal notices; never requests a source."""
import argparse
import collections
from contextlib import closing
from datetime import date, datetime
import gzip
import hashlib
import csv
import json
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata
from urllib.parse import unquote, urljoin, urlsplit

import jdatetime
from psycopg2.extras import execute_values
from backfill_codal_public_archive import OUT, StopArchive, cached_page
from import_local_tseclient_daily import sql_connection
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from brsapi.parsers.codal import CodalParser
from services.codal_import_receipt import bind_inserted_rows

START, END = date(2023,12,6), date(2026,12,6)
DIGITS = str.maketrans("\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669","0123456789"*2)
TOKEN = re.compile(r"[A-Za-z0-9+=/_-]{6,160}\Z")
CORE_HOSTS = {"codal.ir","www.codal.ir"}
FIELDS = ('tracing_no','symbol','company_name','title','code','date_send','time_send','date_publish','time_publish',
          'link','link_pdf','link_excel','link_attachment','audit_status','fetched_at','raw_json','ins_id','instrument_id',
          'content_hash','gregorian_date','shamsi_date')


def norm(s):
    s=unicodedata.normalize("NFKC",(s or "").strip()).translate(DIGITS).translate(
        str.maketrans("\u064a\u0643\u0649", "\u06cc\u06a9\u06cc"))
    return ''.join(c for c in s if c.isalnum())


def issuer(s):
    value=norm(s)
    for prefix in ("\u0634\u0631\u06a9\u062a",):
        if value.startswith(prefix) and len(value)>len(prefix)+4:
            value=value[len(prefix):]
    return value


def url_token(raw):
    if not raw or any(ord(ch)<33 or ch in '\\' for ch in raw) or len(raw)>500:
        return None,None
    absolute=urljoin('https://codal.ir/',raw)
    try:
        u=urlsplit(absolute)
        if u.scheme!='https' or u.netloc.lower() not in CORE_HOSTS|{'excel.codal.ir'} or u.fragment:
            return None,None
    except ValueError:
        return None,None
    path=u.path.lower()
    allowed={'/reports/decision.aspx':'letterserial','/reports/attachment.aspx':'letterserial',
             '/downloadfile.aspx':'hs'}
    if u.netloc.lower()=='excel.codal.ir':
        segments=u.path.strip('/').split('/')
        if len(segments)!=5 or list(map(str.lower,segments[:3]))!=['service','excel','getall'] or not segments[-1].isdecimal():
            return None,None
        serial=unquote(segments[3])
    elif key:=allowed.get(path):
        values=[unquote(part.partition('=')[2]) for part in u.query.split('&') if part.partition('=')[0].lower()==key]
        serial=values[0] if len(values)==1 else ''
    else:
        return None,None
    return (absolute,serial) if TOKEN.fullmatch(serial) else (None,None)


def stamp(raw):
    dt=datetime.strptime(raw.translate(DIGITS).strip(),'%Y/%m/%d %H:%M:%S')
    day=jdatetime.date(dt.year,dt.month,dt.day).togregorian()
    return day,dt.strftime('%Y-%m-%d'),dt.strftime('%H:%M:%S')


def page_notice(item, evidence):
    tracking,symbol,name,title,expected,report,attach,pdf,excel,packed=item
    if not symbol.strip() or not name.strip() or not title.strip():
        raise ValueError('missing_issuer_or_title')
    raw=json.loads(packed)
    day,when,clock=stamp(raw['PublishDateTime'])
    if day.isoformat()!=expected or not START<=day<=END:
        raise ValueError('publication_date_outside_scope')
    link,serial=url_token(report)
    if not serial:
        raise ValueError('official_report_link_invalid')
    extras=[]
    for optional in (pdf,excel,attach):
        value,related=url_token(optional)
        if optional and related!=serial:
            raise ValueError('optional_link_has_different_serial_or_host')
        extras.append(value)
    sent_when=sent_clock=None
    if raw.get('SentDateTime'):
        sent_day,sent_when,sent_clock=stamp(raw['SentDateTime'])
        if (sent_day,sent_clock)>(day,clock):
            raise ValueError('published_before_sent')
    code=raw.get('LetterCode') or ''
    if max(len(symbol),len(name))>200 or len(title)>500 or len(code)>50:
        raise ValueError('record_exceeds_live_schema')
    data={'tracing_no':str(tracking),'symbol':symbol,'company_name':name,'title':title,'code':code,
          'date_send':sent_when,'time_send':sent_clock,'date_publish':when,'time_publish':clock,
          'link':link,'link_pdf':extras[0],'link_excel':extras[1],'link_attachment':extras[2],
          'gregorian_date':day,'shamsi_date':when,'serial':serial,
          'raw_json':json.dumps({'official_codal':raw,'temce_source':{'kind':'official_saved_page',
                        'page_evidence':evidence,'window_complete':False}},ensure_ascii=False,separators=(',',':'))}
    return data


def load_official(folder):
    stats=collections.Counter()
    all_items={}
    conflict=set()
    sql='select d1,d2,page,count(*),min(sha256) from raw_pages group by 1,2,3 order by 1,2,3'
    with closing(sqlite3.connect((folder/'archive.sqlite').resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        for s,e,p,variants,checksum in db.execute(sql):
            stats['cached_pages']+=1
            if variants!=1:
                stats['ambiguous_page']+=1
                continue
            page=cached_page(db,date.fromisoformat(s),date.fromisoformat(e),p)
            if page is None:
                stats['invalid_page']+=1
                continue
            stats['validated_pages']+=1
            for item in page[2]:
                try:
                    row=page_notice(item,dict(start=s,end=e,page=p,sha256=checksum))
                except (ValueError,KeyError,TypeError) as exc:
                    stats['raw_rejected_by_validation']+=1
                    continue
                t=row['tracing_no']
                key=tuple(row[k] for k in ('symbol','company_name','title','date_publish','time_publish','serial'))
                if t in all_items and key!=all_items[t][0]:
                    conflict.add(t)
                else:
                    all_items.setdefault(t,(key,row))
        stats['completed_windows_in_download_archive']=db.execute('select count(*) from windows').fetchone()[0]
    serials=collections.Counter(v['serial'] for t,(_,v) in all_items.items() if t not in conflict)
    stats['raw_conflicting_tracking_ids']=len(conflict)
    stats['raw_conflicting_serials']=sum(c>1 for c in serials.values())
    rows=[v for t,(_,v) in all_items.items() if t not in conflict and serials[v['serial']]==1]
    stats['unique_raw_candidates']=len(rows)
    return rows,stats


def legacy_index(folder,existing_serials,existing_old):
    stats=collections.Counter()
    for name in ('codal-links-index-2026-12-07.csv','codal-older-links-2023-12-06_to_2025-06-10.csv'):
        with (folder/name).open(encoding='utf-8-sig',newline='') as f:
            for r in csv.DictReader(f):
                source=r['source']
                stats['index_'+source]+=1
                if source=='official_saved_page':
                    continue
                urls=(r.get('report_url'),r.get('pdf_url'),r.get('attachment_url'))
                serials={token for _,token in map(url_token,urls) if token}
                if serials & existing_serials or serials & existing_old:
                    stats['legacy_already_in_db']+=1
                else:
                    stats['legacy_not_safe_to_insert_from_index_alone']+=1
    return stats


def verified_catalog_aliases(known):
    catalog=OUT.parent/'tsetmc_daily_history_pilot_20261206'/'catalog.raw.txt.gz'
    expected='a10b7068ec0a0f16aa7560dc0315f3bf21f0f5651c155a70981639ab3fc4c8ce'
    if not catalog.is_file():
        return {}
    with gzip.open(catalog,'rb') as stream:
        payload=stream.read(10_000_001)
    if len(payload)>10_000_000 or hashlib.sha256(payload).hexdigest()!=expected:
        raise ValueError('archived official instrument catalogue integrity check failed')
    result=collections.defaultdict(set)
    for line in payload.decode('utf-8-sig').split(';'):
        parts=line.split(',')
        if len(parts)!=18 or parts[0] not in known:
            continue
        symbol,isin=known[parts[0]]
        if parts[1]!=isin or norm(parts[5])!=norm(symbol):
            continue
        for name in (parts[6],parts[10]):
            if issuer(name):
                result[norm(parts[5]),issuer(name)].add((parts[0],symbol))
    return result


def previous_codal_aliases(cursor, wanted, known, tickers):
    wanted_labels={key[0] for key in wanted}
    labels={s for s,_ in known.values() if norm(s) in wanted_labels}
    if not labels:
        return {}
    cursor.execute('''select ins_id,instrument_id,symbol,company_name,link
        from brsapi_codal_announcements where symbol=any(%s)
        and fetched_at is not null and (ins_id is not null or instrument_id is not null)''',(list(labels),))
    groups=collections.defaultdict(lambda:collections.defaultdict(set))
    for ins_id,instrument_id,symbol,name,link in cursor:
        key=(norm(symbol),issuer(name))
        if key not in wanted:
            continue
        _,serial=url_token(link)
        if serial:
            for code in {ins_id,instrument_id}-{None,''}:
                groups[key][code].add(serial)
    final={}
    for key,by_code in groups.items():
        if len(by_code)!=1:
            continue
        code,serials=next(iter(by_code.items()))
        if code in known and len(serials)>=3 and tickers[key[0]]=={code}:
            final[key]=((code,known[code][0]),len(serials))
    return final


def reconcile(conn, raw_rows,stats, apply=False):
    with conn,conn.cursor() as c:
        c.execute('set transaction read only' if not apply else "set local lock_timeout='3s'")
        c.execute("set local statement_timeout='90s'")
        if apply:
            c.execute("lock public.brsapi_codal_announcements in share row exclusive mode")
        c.execute('select id,l18,l30,isin from public.instrument_master')
        master=collections.defaultdict(set)
        known={}
        tickers=collections.defaultdict(set)
        for code,symbol,name,isin in c:
            if isinstance(code,str) and re.fullmatch('[1-9][0-9]{0,18}',code) and isin and re.fullmatch('[A-Z]{2}[A-Z0-9]{10}',isin) and symbol and name:
                master[norm(symbol),issuer(name)].add((code,symbol))
                known[code]=(symbol,isin)
                tickers[norm(symbol)].add(code)
        existing=collections.defaultdict(set)
        present=set()
        c.execute('select tracing_no,link,link_pdf,link_attachment from public.brsapi_codal_announcements')
        for trace,*urls in c:
            if trace:
                present.add(trace)
            for _,serial in map(url_token,urls):
                if serial:
                    existing[serial].add(trace)
        c.execute('select attachment_url from public.codal_reports where attachment_url is not null')
        old={s for _,s in map(url_token,(row[0] for row in c)) if s}
        stats.update(legacy_index(OUT,set(existing),old))
        wanted={(norm(w['symbol']),issuer(w['company_name'])) for w in raw_rows if w['tracing_no'] not in present and w['serial'] not in existing}
        catalog=verified_catalog_aliases(known)
        historical=previous_codal_aliases(c,wanted,known,tickers)
        candidates=[]
        row_ids=set()
        hashes=set()
        rejected=collections.defaultdict(list)
        for w in raw_rows:
            trace,serial=w['tracing_no'],w['serial']
            if trace in present or serial in existing:
                if serial in existing and existing[serial]-{None,'',trace}:
                    stats['existing_db_conflicting_tracking_id']+=1
                    rejected['existing_db_conflicting_tracking_id'].append(trace)
                else:
                    stats['official_already_in_announcements']+=1
                continue
            if serial in old:
                stats['official_present_in_legacy_reports']+=1
                continue
            key=(norm(w['symbol']),issuer(w['company_name']))
            identities=set(master[key])
            evidence='exact_master_symbol_and_issuer'
            aliases=catalog.get(key,set())
            prior=historical.get(key)
            if identities and aliases and identities!=aliases:
                identities=set()
            elif not identities and len(aliases)==1 and (not prior or prior[0] in aliases):
                identities=aliases
                evidence='exact_hash_verified_official_catalogue_and_master_ID_ISIN'
            elif not identities and not aliases and prior:
                identities={prior[0]}
                evidence='exact_codal_issuer_and_ticker_repeated_in_stored_official_link_records'
            if len(identities)!=1:
                stats['official_issuer_unresolved_or_ambiguous']+=1
                rejected['official_issuer_unresolved_or_ambiguous'].append(trace)
                continue
            code,symbol=next(iter(identities))
            proof=json.loads(w['raw_json'])
            proof['temce_source']['issuer_identity_basis']=evidence
            if evidence.startswith('exact_codal_'):
                proof['temce_source']['distinct_prior_official_report_serials']=prior[1]
            w['raw_json']=json.dumps(proof,ensure_ascii=False,separators=(',',':'))
            stats['eligible_by_'+evidence]+=1
            v=CodalParser._parse_item(dict(l18=symbol,l30=w['company_name'],title=w['title'],code=w['code'],
                  date_publish=w['date_publish'],time_publish=w['time_publish'],link=w['link']))
            w.update(symbol=symbol,ins_id=code,instrument_id=code,content_hash=v['content_hash'],
                     audit_status=v['audit_status'],fetched_at=None)
            if trace in row_ids or w['content_hash'] in hashes:
                raise ValueError('duplicate among resolved inserts')
            row_ids.add(trace);hashes.add(w['content_hash'])
            candidates.append(w)
        stats['official_eligible_to_append']=len(candidates)
        if apply and candidates:
            template='insert into public.brsapi_codal_announcements ('+','.join(FIELDS)+') values %s on conflict do nothing returning id,tracing_no,instrument_id,gregorian_date,content_hash'
            out=execute_values(c,template,[tuple(w.get(k) for k in FIELDS) for w in candidates],page_size=300,fetch=True)
            inserted_proofs=bind_inserted_rows(candidates, out)
            stats['official_inserted']=len(inserted_proofs)
        return list(sorted(row_ids)),dict(rejected)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply',action='store_true')
    p.add_argument('--report',type=Path)
    a=p.parse_args()
    if a.report and (a.report.exists() or a.report.resolve().parent!=OUT.resolve().parent):
        p.error('provide a new report directly under artifacts')
    rows,stats=load_official(OUT)
    with closing(sql_connection()) as conn:
        traces,rejected=reconcile(conn,rows,stats,a.apply)
    report=dict(source='downloaded Codal archive, offline only',mode='apply' if a.apply else 'dry_run',
                window_complete_claimed=False, counts=dict(stats),verified_ids=traces,withheld_ids=rejected)
    if a.report:
        with a.report.open('x',encoding='utf-8') as f:
            json.dump(report,f,ensure_ascii=False,indent=2)
    print(json.dumps(report['counts'],ensure_ascii=True))


if __name__=='__main__':
    main()




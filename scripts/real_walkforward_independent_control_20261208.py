"""Dependency-free independent comparator; not the TEMCE application path."""
import csv, hashlib, json, math, statistics as st
from pathlib import Path

R=Path('artifacts')
A=Path(r'C:\Users\Iran\Documents\TseClient 2.0\Adjusted')
sources=[R/name/'verified.csv' for name in ['tseclient_verified_history_20261207_final','tseclient_verified_sidco_20261207']]
alias={'IRO1CIDC0001':('IRO1CIDC0001','37281199178613855','e24328fa83e112ea343668be87ec6285ec1cf70342e9ff4bd9b8b980b7c4b253'),
       'IRO1FOLD0001':('IRO1FOLD0009','46348559193224090','ce5b2dd6e19af3842d364153035125d421f4e3a67f8757d86819e8ff3cdba442'),
       'IRO1PNES0001':('IRO1PNES0000','7745894403636165','3c558e2ecf044b248a30e7f160c206a23332b6607160123e03fcc533bab6f86c'),
       'IRO1TAMN0001':('IRO1TAMN0006','2400322364771558','71ba85a58e4ab5bf197829ef868e0a6a60f1f6dcb269bcdcdd54a89dc9188724')}
bounds=['2024-01-01','2024-07-01','2025-01-01','2025-07-01','2026-01-01','2026-07-01','2026-12-08']
scenarios={'gross':(0,0,0,1),'fee15bp':(.003712,.0088,.0015,1),'fee40bp_delay2':(.003712,.0088,.004,2)}

def expit(q):
    return 1/(1+math.exp(-max(-30,min(30,q))))

def train(x,y):
    m=[st.mean(a) for a in zip(*x)]
    s=[max(st.pstdev(a),1e-8) for a in zip(*x)]
    def v(a): return (1,*((e-o)/d for e,o,d in zip(a,m,s)))
    x=[v(a) for a in x]
    w=[0]*len(x[0])
    for _ in range(100):
        g=[0]*len(w)
        for a,b in zip(x,y):
            err=expit(sum(c*d for c,d in zip(w,a)))-b
            for j,z in enumerate(a): g[j]+=z*err
        w=[z-.15*(p/len(x)+(.015*z if j else 0)) for j,(z,p) in enumerate(zip(w,g))]
    return lambda a: expit(sum(c*d for c,d in zip(w,v(a))))

def market(rows,positions,cost):
    buy,sell,slip,delay=cost
    cash,shares,orders=1.0,0.,0
    nav=[1.]
    for j,(_,o,h,l,c,v) in enumerate(rows):
        if j+1==len(rows): want=False
        elif j>=delay: want=positions[j-delay]
        else: want=False
        if h>l and v:
            if want and not shares:
                notional=.7*cash
                shares=notional/(o*(1+slip)*(1+buy))
                cash-=notional
                orders+=1
            elif not want and shares:
                cash+=shares*o*(1-slip)*(1-sell)
                shares=0.
                orders+=1
        nav.append(cash+shares*c)
    peak=1.
    dd=0.
    for n in nav:
        peak=max(peak,n)
        dd=max(dd,1-n/peak)
    return {'return_pct':100*(nav[-1]-1),'drawdown_pct':100*dd,'fills':orders,'ending_exposure_pct':100*shares*rows[-1][4]/nav[-1]}

def main():
    raw={}
    for source in sources:
        with source.open(encoding='utf-8-sig') as f:
            for r in csv.DictReader(f):
                if r['trade_date']>='2022-11-01' and r['isin'] in alias:
                    raw.setdefault(r['isin'],[]).append(r)
    results=[]
    coverage={}
    for isin,group in sorted(raw.items()):
        vendor,key,sha=alias[isin]
        p=A/(vendor+'-a.csv')
        assert hashlib.sha256(p.read_bytes()).hexdigest()==sha
        with p.open(encoding='utf-16') as f:
            adj={r[1]:tuple(map(float,r[2:7])) for r in list(csv.reader(f))[1:] if len(r)>=7 and float(r[6])>0 and float(r[2])>0 and float(r[5])>0}
        n=[]
        for o in sorted(group,key=lambda x:x['trade_date']):
            assert o['ins_code']==key
            d=o['trade_date']
            k=adj[d.replace('-','')]
            factor=k[3]/float(o['price_close'])
            assert k[4]==float(o['trade_volume']) and all(abs(k[i]/float(o['price_'+what])/factor-1)<=.005 for i,what in enumerate(('open','high','low')))
            n.append((d,*k))
        coverage[isin]={'symbol':group[0]['symbol'],'ins_code':key,'rows':len(n),'first':n[0][0],'last':n[-1][0],'adjusted_sha256':sha}
        assert len({r[0] for r in n})==len(n)
        xx,yy={},{}
        for i in range(20,len(n)-6):
            d,o,h,l,c,v=n[i]
            xx[i]=[c/n[i-1][4]-1,c/n[i-5][4]-1,c/n[i-20][4]-1,(h-l)/c,
                   v/(sum(r[5] for r in n[i-19:i+1])/20)-1]
            yy[i]=n[i+6][1]>n[i+1][1]
        for start,end in zip(bounds,bounds[1:]):
            t=[i for i in xx if n[i][0]<start and n[i+6][0]<start]
            z=[i for i in xx if start<=n[i][0]<end and n[i+6][0]<end]
            if len(t)<120 or len(z)<30 or len({yy[i] for i in z})<2:continue
            predictor=train([xx[i] for i in t],[yy[i] for i in t])
            p=[predictor(xx[i]) for i in z]
            a=[yy[i] for i in z]
            pred=[q>=.5 for q in p]
            pairs=[(x,y) for x,xa in zip(p,a) if xa for y,ya in zip(p,a) if not ya]
            tpr=st.mean(float(x) for x,y in zip(pred,a) if y)
            tnr=st.mean(float(not x) for x,y in zip(pred,a) if not y)
            r=[n[i] for i in z]
            baseline=st.mean(yy[i] for i in t)>=.5
            results.append({'isin':isin,'start':n[z[0]][0],'end':n[z[-1]][0],'train_n':len(t),'test_n':len(z),
              'last_train_label_date':n[t[-1]+6][0],
              'auc':st.mean(float(x>y)+.5*(x==y) for x,y in pairs),'balanced_accuracy':(tpr+tnr)/2,
              'accuracy':st.mean(x==y for x,y in zip(pred,a)),'majority_accuracy':st.mean(baseline==y for y in a),
              'metrics':{k:{'ml':market(r,pred,sc),'buy_hold':market(r,[True]*len(r),sc),'momentum':market(r,[xx[i][2]>0 for i in z],sc)} for k,sc in scenarios.items()}})
    assert results
    print(json.dumps({'method':'stdlib independent comparator only, not native engine/API','coverage':coverage,'fold_count':len(results),
      'test_n':sum(r['test_n'] for r in results),
      'diagnostics':{k:st.mean(r[k] for r in results) for k in ('auc','accuracy','balanced_accuracy','majority_accuracy')},
      'summary_pct':{k:{m:st.mean(r['metrics'][k][m]['return_pct'] for r in results) for m in ('ml','buy_hold','momentum')} for k in scenarios},
      'folds':results},ensure_ascii=True,indent=2))

if __name__=='__main__': main()


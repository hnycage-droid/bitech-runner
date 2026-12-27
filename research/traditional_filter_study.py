import json, math, statistics
from pathlib import Path
from datetime import datetime, timezone

data=json.loads(Path("bitech-src/src/signal_trades.json").read_text())
history=data.get("history",[])
if isinstance(history,dict): history=list(history.values())
rows=[]
for x in history:
    if not x.get("closed") or not x.get("closed_at") or not x.get("entry_time"): continue
    p=x.get("realized_profit_pct")
    if not isinstance(p,(int,float)) or not math.isfinite(p): continue
    try: t=datetime.fromisoformat(x["entry_time"]).timestamp()
    except (ValueError,TypeError): continue
    rows.append((t,x,p))
rows.sort(key=lambda r:r[0])
def stats(rs):
    p=[r[2] for r in rs]; w=sum(v for v in p if v>0); l=-sum(v for v in p if v<0)
    return dict(n=len(p),wins=sum(v>0 for v in p),losses=sum(v<0 for v in p),flat=sum(v==0 for v in p),win_rate=round(100*sum(v>0 for v in p)/len(p),2) if p else None,net_sum=round(sum(p),4),mean=round(statistics.mean(p),4) if p else None,profit_factor=round(w/l,3) if l else None)
def feature(x,k):
    if k=="score": return x.get("score")
    return (x.get("score_components") or {}).get(k)
def filt(rs,conditions):
    return [r for r in rs if all(isinstance(feature(r[1],k),(int,float)) and feature(r[1],k)>=v for k,v in conditions)]
n=len(rows); split=int(n*.7)
train=rows[:split]; test=rows[split:]
tests=[("baseline",[])]
for k,vs in {"score":[75,77,80],"adxDirection":[.30,.35,.40],"emaVwapLocation":[.55,.60,.65],"rvolQuality":[.8,1]}.items():
    for v in vs: tests.append((k+">="+str(v),[(k,v)]))
tests += [
    ("score>=77 & emaVwapLocation>=0.6",[("score",77),("emaVwapLocation",.60)]),
    ("score>=77 & emaVwapLocation>=0.65",[("score",77),("emaVwapLocation",.65)])
]
out={"scope":"Recorded closed traditional signal outcomes; not full strategy replay. Component scores are normalized, not raw indicator values. No added costs; sum is not account return.","total":n,"baseline":stats(rows),"chronological_split":{"earlier":len(train),"later":len(test)},"filters":{},"by_side":{},"by_regime":{}}
for name,cond in tests:
    out["filters"][name]={"all":stats(filt(rows,cond)),"earlier":stats(filt(train,cond)),"later":stats(filt(test,cond))}
for key,field in [("by_side","side"),("by_regime","market_regime")]:
    for v in sorted(set(str(r[1].get(field)) for r in rows)):
        out[key][v]=stats([r for r in rows if str(r[1].get(field))==v])
out["filter_by_regime"]={}
for name,cond in tests:
    out["filter_by_regime"][name]={}
    for regime in sorted(set(str(r[1].get("market_regime")) for r in rows)):
        out["filter_by_regime"][name][regime]={label:stats(filt([r for r in group if str(r[1].get("market_regime"))==regime],cond)) for label,group in [("all",rows),("earlier",train),("later",test)]}
out["loss_vs_win_features"]={}
for k in ["score","adxDirection","emaVwapLocation","rvolQuality","volumeQuality","breakoutRoom"]:
    out["loss_vs_win_features"][k]={}
    for label,group in [("wins",[r for r in rows if r[2]>0]),("losses",[r for r in rows if r[2]<0])]:
        vals=[feature(r[1],k) for r in group]; vals=[v for v in vals if isinstance(v,(int,float))]
        out["loss_vs_win_features"][k][label]={"n":len(vals),"mean":round(statistics.mean(vals),3) if vals else None}
out["limitations"]=["Only recorded closed signals; cannot estimate missed trades or altered entry timing.","No full historical funding, orderbook or dynamic universe replay.","Filters are exploratory, not approved for live use; time split is not a purged walk-forward.","No additional fees, funding or slippage applied.","No raw EMA/VWAP or RVOL threshold test: normalized component scores are proxies."]
Path("traditional-filter-study.json").write_text(json.dumps(out,ensure_ascii=False,indent=2))
print(json.dumps(out,ensure_ascii=False,indent=2))

# Prospective observation: fixed cutoff; no live bot or order changes.
cutoff=datetime.fromisoformat("2026-12-27T00:00:00+03:00").timestamp()
forward=[r for r in rows if r[0]>=cutoff]
variants={
    "baseline":[],
    "A_ema_vwap_060":[("emaVwapLocation",.60)],
    "B_score77_ema_vwap_060":[("score",77),("emaVwapLocation",.60)]
}
out["prospective_observation"]={
    "cutoff":"2026-12-27T00:00:00+03:00",
    "scope":"Closed recorded signals since cutoff; retrospective filtering of live signals, not independent execution or a full replay.",
    "closed_signals":len(forward),
    "variants":{}
}
for name,cond in variants.items():
    selected=filt(forward,cond)
    out["prospective_observation"]["variants"][name]={
        "overall":stats(selected),
        "by_regime":{reg:stats([r for r in selected if str(r[1].get("market_regime"))==reg]) for reg in sorted(set(str(r[1].get("market_regime")) for r in forward))}
    }
Path("traditional-filter-study.json").write_text(json.dumps(out,ensure_ascii=False,indent=2))
print("PROSPECTIVE OBSERVATION",json.dumps(out["prospective_observation"],ensure_ascii=False,indent=2))

# Rolling historical study: latest 100 closed traditional signals, independent of forward cutoff.
last100=rows[-100:]
out["last_100_closed"]={
    "requested":100,"available":len(last100),
    "first_entry":datetime.fromtimestamp(last100[0][0],timezone.utc).isoformat() if last100 else None,
    "last_entry":datetime.fromtimestamp(last100[-1][0],timezone.utc).isoformat() if last100 else None,
    "variants":{}
}
for name,cond in variants.items():
    selected=filt(last100,cond)
    excluded=[r for r in last100 if r not in selected]
    out["last_100_closed"]["variants"][name]={
        "accepted":stats(selected),"excluded":stats(excluded),
        "by_regime":{reg:stats([r for r in selected if str(r[1].get("market_regime"))==reg]) for reg in sorted(set(str(r[1].get("market_regime")) for r in last100))}
    }
Path("traditional-filter-study.json").write_text(json.dumps(out,ensure_ascii=False,indent=2))
print("LAST 100 CLOSED",json.dumps(out["last_100_closed"],ensure_ascii=False,indent=2))

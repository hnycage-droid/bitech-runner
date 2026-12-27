import json, math, statistics
from pathlib import Path
from datetime import datetime
d=json.loads(Path("bitech-src/src/smc_shadow_state.json").read_text())
closed=[x for x in d.get("setups",[]) if x.get("strategy")=="SMC" and x.get("status") in ("SL","SL_BE","SL_TRAIL","TP1","TP2","TP3") and (x.get("closed_at") or x.get("exit_time"))]
closed.sort(key=lambda x:x.get("entry_time") or x.get("created_at",0)*1000)
rows=closed[-200:]
def num(v):
    return isinstance(v,(int,float)) and math.isfinite(v)
def profit(x):
    p=x.get("realized_profit_pct")
    return p if num(p) else None
def risk(x):
    e=x.get("entry"); r=x.get("risk")
    return 100*r/e if num(e) and e>0 and num(r) and r>0 else None
def rr(x):
    e=x.get("entry"); r=x.get("risk"); t=x.get("tp1")
    return abs(t-e)/r if all(num(v) for v in (e,r,t)) and r>0 else None
def stats(a):
    p=[profit(x) for x in a if profit(x) is not None]
    w=sum(v for v in p if v>0); l=-sum(v for v in p if v<0)
    return dict(n=len(a),with_recorded_return=len(p),missing_return=len(a)-len(p),wins=sum(v>0 for v in p),losses=sum(v<0 for v in p),flat=sum(v==0 for v in p),win_rate_pct=round(100*sum(v>0 for v in p)/len(p),2) if p else None,profit_factor=round(w/l,3) if l else None,sum_recorded_pct=round(sum(p),4),mean_recorded_pct=round(statistics.mean(p),4) if p else None)
def between(fn,lo=None,hi=None):
    return lambda x: (v:=fn(x)) is not None and (lo is None or v>=lo) and (hi is None or v<=hi)
def atr(x): return x.get("stop_distance_atr_1h") if num(x.get("stop_distance_atr_1h")) else None
def overlap(x): return x.get("ob_fvg_overlap") is True
def fvg(x): return bool(x.get("fvg"))
tests={"baseline":lambda x:True,"overlap":overlap,"fvg_present":fvg,"buy":lambda x:x.get("side")=="BUY","sell":lambda x:x.get("side")=="SELL"}
for lo,hi in [(1.5,2),(1.5,3),(2,4),(2,5),(None,3),(3,5)]:
    tests[f"initial_sl_pct_{lo}_{hi}"]=between(risk,lo,hi)
for lo,hi in [(0.75,1.5),(1,2),(1.5,3),(2,4),(None,2),(None,3)]:
    tests[f"stop_atr1h_{lo}_{hi}"]=between(atr,lo,hi)
for v in [1.5,1.75,2]:
    tests[f"tp1_R_ge_{v}"]=between(rr,v)
tests["overlap_and_sl_1.5_3"]=lambda x:overlap(x) and between(risk,1.5,3)(x)
tests["sl_1.5_3_atr_1_3"]=lambda x:between(risk,1.5,3)(x) and between(atr,1,3)(x)
# Five pre-specified hypotheses; exploratory, not production rules.
atr_band=between(atr,1.5,3)
pct_band=between(risk,2,4)
tests["A_atr_1.5_3"]=atr_band
tests["B_atr_1.5_3_buy"]=lambda x:atr_band(x) and x.get("side")=="BUY"
tests["C_atr_1.5_3_buy_sell_separate"]=atr_band
tests["D_sl_pct_2_4"]=pct_band
tests["E_atr_1.5_3_and_sl_pct_2_4"]=lambda x:atr_band(x) and pct_band(x)
split=int(len(rows)*.7)
out={"scope":"SMC recorded closed setups, not exchange fills; latest 200 by entry time; exploratory only","available_closed":len(closed),"sample":len(rows),"split_earlier":split,"split_later":len(rows)-split,"baseline":stats(rows),"variants":{}}
for name,fn in tests.items():
    out["variants"][name]={}
    for label,group in [("all",rows),("earlier",rows[:split]),("later",rows[split:])]:
        yes=[x for x in group if fn(x)]; no=[x for x in group if not fn(x)]
        out["variants"][name][label]={"accepted":stats(yes),"excluded":stats(no)}
out["hypothesis_C_by_side"]={}
for side in ("BUY","SELL"):
    out["hypothesis_C_by_side"][side]={}
    for label,group in [("all",rows),("earlier",rows[:split]),("later",rows[split:])]:
        side_rows=[x for x in group if x.get("side")==side]
        out["hypothesis_C_by_side"][side][label]={"baseline":stats(side_rows),"accepted":stats([x for x in side_rows if atr_band(x)])}
out["hypothesis_notes"]={"C":"Evaluate BUY and SELL separately with the same ATR band as a starting point; no independent SELL rule selected yet. Compare side-specific outcomes before proposing additional rules.","validation":"Thresholds were selected using these historical data; later split is not an untouched holdout. No production changes."}
out["limitations"]=["No future prices or actual fills, fees, funding or slippage added.","Historical setups may use different SMC rules; missing features excluded by relevant filter.","Recorded return may be absent or use different accounting across versions; do not treat sums as account returns.","Threshold exploration is not independent validation; chronological split is not a purged walk-forward.","No changes to production strategy or execution."]
Path("smc-filter-study.json").write_text(json.dumps(out,indent=2))
print(json.dumps(out,indent=2))

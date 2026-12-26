#!/usr/bin/env python3
"""Offline snapshot study. Descriptive forward returns, NOT a strategy backtest."""
import argparse, json, math
from collections import defaultdict, Counter
from pathlib import Path
from statistics import mean

def load(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]

def study(rows, label):
    # Only use candles already present in the archive. Later snapshots can supply
    # future outcomes, but never enter the features at the original cutoff.
    candles = defaultdict(dict)
    for row in rows:
        symbol = row["symbol"]
        for c in row.get("candles_15m", []):
            candles[symbol][int(c["open_time"])] = c
    groups = defaultdict(list)
    counts = Counter()
    seen = set()
    for row in rows:
        symbol, cutoff = row["symbol"], int(row["cutoff_ms"])
        key = (symbol, cutoff)
        if key in seen: continue
        seen.add(key)
        history = row.get("candles_15m", [])
        if not history: continue
        entry = float(history[-1]["close"])
        if not math.isfinite(entry) or entry <= 0: continue
        counts["unique_snapshots"] += 1
        for hours in (1, 4):
            step = 900000
            future = [candles[symbol].get(cutoff + i*step) for i in range(hours*4)]
            if any(c is None for c in future):
                counts[f"pending_{hours}h"] += 1
                continue
            if any(int(c["close_time"]) != cutoff+(i+1)*step for i,c in enumerate(future)):
                counts[f"invalid_{hours}h"] += 1
                continue
            ret = float(future[-1]["close"])/entry-1
            if not math.isfinite(ret): continue
            counts[f"labeled_{hours}h"] += 1
            asset = row.get("asset_class","UNKNOWN")
            groups[(asset, hours)].append((cutoff, symbol, ret))
    results = []
    for (asset,hours), values in sorted(groups.items()):
        results.append({"asset_class":asset,"horizon_hours":hours,
            "samples":len(values),"unique_symbols":len({v[1] for v in values}),
            "mean_return_pct":100*mean(v[2] for v in values),
            "positive_fraction":mean(v[2]>0 for v in values),
            "distinct_cutoffs":len({v[0] for v in values})})
    return {"dataset":label,"input_rows":len(rows),"counts":dict(counts),
        "forward_price_returns":results,
        "limitations":["Descriptive price returns only, not strategy signals or realized P&L.",
          "No fees, slippage, funding, SL/TP or execution modeled.",
          "Missing future candles are pending, not losses or wins.",
          "Overlapping samples are not independent; no parameter optimization or live changes."]}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--traditional",type=Path,required=True)
    p.add_argument("--smc",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    report={"traditional":study(load(a.traditional),"traditional snapshots"),
            "smc":study(load(a.smc),"SMC enriched snapshots")}
    a.output.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    print(json.dumps(report,indent=2,allow_nan=False))
if __name__=="__main__": main()

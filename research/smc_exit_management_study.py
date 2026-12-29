#!/usr/bin/env python3
"""Replay the proposed SMC 80/20 exit plan on the latest 200 closed setups.

Uses 1-minute public BingX candles from entry through the recorded close time.
The replay is conservative when stop and target are both inside one candle:
the adverse stop is assumed to occur first. No live bot files are modified.
"""
import concurrent.futures, datetime as dt, json, math, statistics, time
from pathlib import Path
from urllib.parse import urlencode
import requests

BASE = "https://open-api.bingx.com"
STEP = 60_000
LIMIT = 1000

def finite(v):
    return isinstance(v, (int, float)) and math.isfinite(v)

def to_ms(value):
    if finite(value):
        return int(value if value > 10**12 else value * 1000)
    if isinstance(value, str):
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return int(parsed.timestamp() * 1000)
    raise ValueError("missing/invalid close timestamp")

def api_symbol(symbol):
    s = str(symbol).upper().replace("-", "")
    return s[:-4] + "-USDT" if s.endswith("USDT") else s

def parse_rows(payload):
    data = payload.get("data", []) if isinstance(payload, dict) else []
    out = []
    for item in data:
        try:
            if isinstance(item, dict):
                op = int(item.get("openTime", item.get("time", item.get("t"))))
                vals = [float(item[k]) for k in ("open", "high", "low", "close")]
            else:
                op = int(item[0]); vals = [float(v) for v in item[1:5]]
            if op > 0 and all(math.isfinite(v) and v > 0 for v in vals):
                o,h,l,c = vals
                if h >= max(o,c) and l <= min(o,c):
                    out.append({"t":op,"o":o,"h":h,"l":l,"c":c})
        except (TypeError, ValueError, KeyError, IndexError):
            pass
    return sorted({x["t"]:x for x in out}.values(), key=lambda x:x["t"])

def fetch_candles(symbol, start_ms, end_ms):
    rows, cursor = [], start_ms - (start_ms % STEP)
    session = requests.Session()
    session.headers.update({"User-Agent":"Bitech-SMC-Exit-Replay/1.0"})
    try:
        while cursor <= end_ms:
            params = {"symbol":api_symbol(symbol),"interval":"1m","limit":LIMIT,
                      "startTime":cursor,"endTime":end_ms}
            url = BASE + "/openApi/swap/v3/quote/klines?" + urlencode(params)
            error = None
            for attempt in range(3):
                try:
                    response = session.get(url, timeout=(8,25))
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload,dict) or str(payload.get("code",0)) != "0":
                        raise RuntimeError(str(payload)[:300])
                    page = parse_rows(payload)
                    error = None
                    break
                except Exception as exc:
                    error = str(exc)
                    if attempt < 2: time.sleep(0.5*(attempt+1))
            if error: raise RuntimeError(error)
            if not page: break
            rows.extend(page)
            last = page[-1]["t"]
            if last < cursor: raise RuntimeError("BingX pagination did not advance")
            cursor = last + STEP
            if len(page) < LIMIT: break
        by_time = {x["t"]:x for x in rows if start_ms-STEP <= x["t"] <= end_ms}
        return [by_time[k] for k in sorted(by_time)]
    finally:
        session.close()

def hit(c, side, level, kind):
    # Return whether a candle touches a price level.
    return c["h"] >= level if (side=="BUY" and kind=="up") else (
        c["l"] <= level if side=="BUY" else (
            c["l"] <= level if kind=="down" else c["h"] >= level))

def replay(trade, candles):
    side = trade.get("side")
    if side not in ("BUY","SELL"): raise ValueError("unknown side")
    entry, risk = float(trade["entry"]), float(trade["risk"])
    if not finite(entry) or not finite(risk) or entry <= 0 or risk <= 0:
        raise ValueError("invalid entry/risk")
    sign = 1 if side=="BUY" else -1
    stop0 = entry - sign*risk
    tp1, tp2, tp3 = entry+sign*risk, entry+2*sign*risk, entry+3*sign*risk
    phase, pnl = 0, 0.0  # phase 0: full size; phase 1: remaining 20%
    for c in candles:
        # At a gap, use the candle open as the executable conservative price.
        if phase == 0:
            stop_hit = c["l"] <= stop0 if side=="BUY" else c["h"] >= stop0
            target_hit = c["h"] >= tp1 if side=="BUY" else c["l"] <= tp1
            if (c["o"] <= stop0 if side=="BUY" else c["o"] >= stop0):
                return {"pnl_pct":-100*risk/entry,"exit":"initial_stop_gap","phase":phase}
            if (c["o"] >= tp1 if side=="BUY" else c["o"] <= tp1):
                pnl += 0.8*(sign*(tp1-entry)/entry*100); phase=1
            elif stop_hit and target_hit:
                return {"pnl_pct":-100*risk/entry,"exit":"ambiguous_initial_stop_first","phase":phase}
            elif stop_hit:
                return {"pnl_pct":-100*risk/entry,"exit":"initial_stop","phase":phase}
            elif target_hit:
                pnl += 0.8*(sign*(tp1-entry)/entry*100); phase=1
        if phase == 1:
            # Remaining 20% stop is entry until 2R, then TP1.
            stop_level = entry
            stop_hit = c["l"] <= stop_level if side=="BUY" else c["h"] >= stop_level
            tp2_hit = c["h"] >= tp2 if side=="BUY" else c["l"] <= tp2
            if (c["o"] <= stop_level if side=="BUY" else c["o"] >= stop_level):
                return {"pnl_pct":pnl,"exit":"breakeven_gap","phase":phase}
            if stop_hit and tp2_hit:
                return {"pnl_pct":pnl,"exit":"ambiguous_be_stop_first","phase":phase}
            if stop_hit:
                return {"pnl_pct":pnl,"exit":"breakeven_stop","phase":phase}
            if tp2_hit:
                phase=2
                stop_level=tp1
                stop_hit = c["l"] <= stop_level if side=="BUY" else c["h"] >= stop_level
                tp3_hit = c["h"] >= tp3 if side=="BUY" else c["l"] <= tp3
                if stop_hit and tp3_hit:
                    return {"pnl_pct":pnl+0.2*(sign*(tp1-entry)/entry*100),"exit":"ambiguous_tp1_stop_first","phase":phase}
                if stop_hit:
                    return {"pnl_pct":pnl+0.2*(sign*(tp1-entry)/entry*100),"exit":"tp1_trailing_stop","phase":phase}
                if tp3_hit:
                    return {"pnl_pct":pnl+0.2*(sign*(tp3-entry)/entry*100),"exit":"tp3","phase":phase}
        elif phase == 2:
            stop_level=tp1
            stop_hit = c["l"] <= stop_level if side=="BUY" else c["h"] >= stop_level
            tp3_hit = c["h"] >= tp3 if side=="BUY" else c["l"] <= tp3
            if stop_hit and tp3_hit:
                return {"pnl_pct":pnl+0.2*(sign*(tp1-entry)/entry*100),"exit":"ambiguous_tp1_stop_first","phase":phase}
            if stop_hit:
                return {"pnl_pct":pnl+0.2*(sign*(tp1-entry)/entry*100),"exit":"tp1_trailing_stop","phase":phase}
            if tp3_hit:
                return {"pnl_pct":pnl+0.2*(sign*(tp3-entry)/entry*100),"exit":"tp3","phase":phase}
    # The old strategy's recorded close time is the common comparison horizon.
    # If the hypothetical position is still open then, value the remaining size
    # at that minute's close instead of dropping the trade from the sample.
    if not candles:
        raise ValueError("no candles available for mark-to-market")
    mark = candles[-1]["c"]
    remaining = 1.0 if phase == 0 else 0.2
    unrealized = remaining * sign * (mark-entry)/entry*100
    return {"pnl_pct":pnl+unrealized,"exit":"open_mark_to_market","phase":phase,
            "mark_price":mark}

def stats(values):
    wins=[x for x in values if x>0]; losses=[x for x in values if x<0]
    gross_win=sum(wins); gross_loss=-sum(losses)
    return {"n":len(values),"wins":len(wins),"losses":len(losses),
            "breakeven":sum(x==0 for x in values),
            "win_rate_pct":round(100*len(wins)/len(values),2) if values else None,
            "sum_return_pct":round(sum(values),4),
            "mean_return_pct":round(statistics.mean(values),4) if values else None,
            "profit_factor":round(gross_win/gross_loss,4) if gross_loss else None}

def main():
    state=json.loads(Path("bitech-src/src/smc_shadow_state.json").read_text(encoding="utf-8"))
    closed=[x for x in state.get("setups",[]) if x.get("strategy")=="SMC"
            and x.get("status") in ("SL","SL_BE","SL_TRAIL","TP1","TP2","TP3")
            and x.get("closed_at") and finite(x.get("entry")) and finite(x.get("risk"))]
    closed.sort(key=lambda x: int(x.get("entry_time") or 0))
    sample=closed[-200:]
    def one(x):
        start=int(x["entry_time"]); end=to_ms(x["closed_at"])
        if end <= start: raise ValueError("invalid trade time range")
        candles=fetch_candles(x["symbol"],start,end)
        if not candles: raise ValueError("no 1m candles returned")
        result=replay(x,candles)
        baseline=x.get("realized_profit_pct")
        if not finite(baseline): raise ValueError("missing recorded baseline return")
        return {"id":x.get("id"),"symbol":x.get("symbol"),"side":x.get("side"),
                "entry_time":start,"closed_at":x.get("closed_at"),
                "baseline_return_pct":float(baseline),"new_return_pct":result["pnl_pct"],
                "new_exit":result["exit"],"candles":len(candles)}
    results, errors=[],[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures={pool.submit(one,x):x for x in sample}
        for f,x in futures.items():
            try: results.append(f.result())
            except Exception as exc: errors.append({"symbol":x.get("symbol"),"id":x.get("id"),"error":str(exc)})
    results.sort(key=lambda x:x["entry_time"])
    old=[x["baseline_return_pct"] for x in results]
    new=[x["new_return_pct"] for x in results]
    diffs=[b-a for a,b in zip(old,new)]
    report={"title":"SMC historical exit management replay",
            "scope":"Latest 200 closed SMC setups with recorded entry/close and baseline return; replay uses BingX public 1m candles.",
            "requested_management":{"initial_stop":"original structural stop","tp1":"close 80% at 1R; move stop on remaining 20% to entry","tp2":"at 2R move remaining stop to 1R; no partial close","tp3":"close remaining 20% at 3R"},
            "attempted":len(sample),"replayed":len(results),"failed":len(errors),
            "baseline":stats(old),"new_management":stats(new),
            "difference_new_minus_baseline":{"sum_return_pct":round(sum(diffs),4),
                "mean_per_trade_pct":round(statistics.mean(diffs),4) if diffs else None,
                "improved_trades":sum(v>0 for v in diffs),"worsened_trades":sum(v<0 for v in diffs),
                "unchanged_trades":sum(v==0 for v in diffs)},
            "exit_counts":{k:sum(x["new_exit"]==k for x in results) for k in sorted({x["new_exit"] for x in results})},
            "trades":results,"errors":errors,
            "limitations":["Historical candle replay, not actual exchange fills; fees, funding, slippage and partial-fill effects are excluded.",
                "If stop and target are both inside the same 1-minute candle, the adverse stop is assumed first; this is conservative but intrabar order is unknowable.",
                "Baseline is the bot's recorded realized_profit_pct; comparisons are only valid for records with that field.",
                "Missing/unsupported BingX history is reported as an error and excluded, never silently counted as a loss.",\n                "If the new-management position remains open at the old trade close time, remaining exposure is marked to market at that same timestamp so all available trades remain comparable.",
                "This study does not change live strategy or execution."]}
    Path("smc-exit-management-study.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k not in ("trades","errors")},indent=2,allow_nan=False))
    if errors: print("ERRORS "+json.dumps(errors,ensure_ascii=False))
    if len(results)<150: raise SystemExit("Insufficient replay coverage: fewer than 150 of 200 trades replayed")

if __name__=="__main__": main()

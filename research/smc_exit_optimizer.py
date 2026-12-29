#!/usr/bin/env python3
"""Research-only SMC stop/target/exit optimizer on the latest 200 closed trades.

Downloads each trade's 1m candles once, then replays a predeclared parameter grid.
The first 70% is used for selection; the latest 30% is a chronological validation
set and is never used to rank candidates. No production files are modified.
"""
import concurrent.futures, datetime as dt, json, math, statistics, time
from pathlib import Path
from urllib.parse import urlencode
import requests

BASE = "https://open-api.bingx.com"
STEP = 60_000
LIMIT = 1000
MAX_WORKERS = 4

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
                o, h, l, c = vals
                if h >= max(o, c) and l <= min(o, c):
                    out.append({"t": op, "o": o, "h": h, "l": l, "c": c})
        except (TypeError, ValueError, KeyError, IndexError):
            pass
    return sorted({x["t"]: x for x in out}.values(), key=lambda x: x["t"])

def fetch_candles(symbol, start_ms, end_ms):
    rows, cursor = [], start_ms - (start_ms % STEP)
    session = requests.Session()
    session.headers.update({"User-Agent": "Bitech-SMC-Exit-Optimizer/1.0"})
    try:
        while cursor <= end_ms:
            params = {"symbol": api_symbol(symbol), "interval": "1m", "limit": LIMIT,
                      "startTime": cursor, "endTime": end_ms}
            url = BASE + "/openApi/swap/v3/quote/klines?" + urlencode(params)
            page, error = [], None
            for attempt in range(3):
                try:
                    response = session.get(url, timeout=(8, 25))
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload, dict) or str(payload.get("code", 0)) != "0":
                        raise RuntimeError(str(payload)[:300])
                    page = parse_rows(payload)
                    error = None
                    break
                except Exception as exc:
                    error = str(exc)
                    if attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
            if error:
                raise RuntimeError(error)
            if not page:
                break
            rows.extend(page)
            last = page[-1]["t"]
            if last < cursor:
                raise RuntimeError("BingX pagination did not advance")
            cursor = last + STEP
            if len(page) < LIMIT:
                break
        by_time = {x["t"]: x for x in rows if start_ms - STEP <= x["t"] <= end_ms}
        return [by_time[k] for k in sorted(by_time)]
    finally:
        session.close()

def replay(trade, candles, stop_mult, targets, allocations, be_trigger_r, trail_after_2r):
    side = trade["side"]
    sign = 1 if side == "BUY" else -1
    entry = float(trade["entry"])
    base_risk = float(trade["risk"])
    risk = base_risk * stop_mult
    stop = entry - sign * risk
    target_prices = [entry + sign * risk * r for r in targets]
    remaining = 1.0
    realized = 0.0
    target_index = 0
    be_level = entry + sign * risk * be_trigger_r
    trail_trigger = entry + sign * risk * 2.0
    trail_stop = entry + sign * risk
    exit_reason = "open_mark_to_market"

    for c in candles:
        # A gap through a stop is filled at the open; otherwise at the stop.
        stop_hit = c["l"] <= stop if side == "BUY" else c["h"] >= stop
        next_target = target_prices[target_index] if target_index < 3 else None
        target_hit = (c["h"] >= next_target if side == "BUY" else c["l"] <= next_target) if next_target else False
        open_through_stop = c["o"] <= stop if side == "BUY" else c["o"] >= stop
        open_through_target = (c["o"] >= next_target if side == "BUY" else c["o"] <= next_target) if next_target else False

        # Conservative intrabar rule: stop first if both levels are touched,
        # except when the candle opens already beyond the target.
        if stop_hit and (not target_hit or not open_through_target):
            fill = c["o"] if open_through_stop else stop
            realized += remaining * sign * (fill - entry) / entry * 100
            return realized, "stop_exit"

        # A single candle advances at most one target; intrabar ordering is unknown.
        if target_hit:
            fill = c["o"] if open_through_target else next_target
            qty = min(remaining, allocations[target_index])
            realized += qty * sign * (fill - entry) / entry * 100
            remaining -= qty
            target_index += 1
            if remaining <= 1e-9:
                return realized, "tp3_full_exit"
            if target_index == 1 and be_trigger_r <= targets[0]:
                stop = max(stop, entry) if side == "BUY" else min(stop, entry)
            if target_index >= 2 and trail_after_2r:
                stop = max(stop, trail_stop) if side == "BUY" else min(stop, trail_stop)
            continue

        # Move the stop only after evaluating this candle, avoiding optimistic
        # assumptions when the trigger and stop are both inside one 1m candle.
        be_hit = c["h"] >= be_level if side == "BUY" else c["l"] <= be_level
        if be_hit:
            stop = max(stop, entry) if side == "BUY" else min(stop, entry)
        trail_hit = c["h"] >= trail_trigger if side == "BUY" else c["l"] <= trail_trigger
        if trail_hit and trail_after_2r:
            stop = max(stop, trail_stop) if side == "BUY" else min(stop, trail_stop)

    if not candles:
        raise ValueError("no candles available")
    mark = candles[-1]["c"]
    realized += remaining * sign * (mark - entry) / entry * 100
    return realized, exit_reason

def stats(values):
    vals = [float(v) for v in values]
    wins = [v for v in vals if v > 0]
    losses = [v for v in vals if v < 0]
    gross_loss = -sum(losses)
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for v in vals:
        equity += v
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "n": len(vals), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(vals), 2) if vals else None,
        "sum_return_pct": round(sum(vals), 4),
        "mean_return_pct": round(statistics.mean(vals), 4) if vals else None,
        "profit_factor": round(sum(wins) / gross_loss, 4) if gross_loss else None,
        "max_drawdown_pct_points": round(max_dd, 4)
    }

def main():
    state = json.loads(Path("bitech-src/src/smc_shadow_state.json").read_text(encoding="utf-8"))
    closed = [x for x in state.get("setups", [])
              if x.get("strategy") == "SMC"
              and x.get("status") in ("SL", "SL_BE", "SL_TRAIL", "TP1", "TP2", "TP3")
              and x.get("closed_at") and finite(x.get("entry_time"))
              and finite(x.get("entry")) and x.get("entry", 0) > 0
              and finite(x.get("risk")) and x.get("risk", 0) > 0
              and x.get("side") in ("BUY", "SELL")]
    closed.sort(key=lambda x: int(x["entry_time"]))
    sample = closed[-200:]
    if len(sample) < 100:
        raise SystemExit("Insufficient SMC history: fewer than 100 eligible trades")

    def load_one(x):
        end = to_ms(x["closed_at"])
        start = int(x["entry_time"])
        if end <= start:
            raise ValueError("invalid trade time range")
        candles = fetch_candles(x["symbol"], start, end)
        if not candles:
            raise ValueError("no 1m candles returned")
        return {"trade": x, "candles": candles}

    loaded, errors = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(load_one, x): x for x in sample}
        for future, trade in futures.items():
            try:
                loaded.append(future.result())
            except Exception as exc:
                errors.append({"id": trade.get("id"), "symbol": trade.get("symbol"), "error": str(exc)})
    loaded.sort(key=lambda z: int(z["trade"]["entry_time"]))
    split = int(len(loaded) * 0.70)
    train, validation = loaded[:split], loaded[split:]

    target_sets = [(1.0, 2.0, 3.0), (1.0, 1.5, 2.5), (1.5, 2.5, 3.5), (1.0, 2.0, 4.0)]
    allocations = [(0.80, 0.0, 0.20), (0.60, 0.20, 0.20),
                   (0.50, 0.30, 0.20), (0.70, 0.20, 0.10)]
    stop_multipliers = (0.75, 1.0, 1.25, 1.5)
    be_triggers = (0.5, 1.0, 1.5)
    candidates = []

    def evaluate(group, cfg):
        returns, exits = [], {}
        for item in group:
            value, reason = replay(item["trade"], item["candles"], **cfg)
            returns.append(value)
            exits[reason] = exits.get(reason, 0) + 1
        return stats(returns), exits, returns

    for sm in stop_multipliers:
        for targets in target_sets:
            for alloc in allocations:
                for be in be_triggers:
                    for trail in (False, True):
                        cfg = {"stop_mult": sm, "targets": targets, "allocations": alloc,
                               "be_trigger_r": be, "trail_after_2r": trail}
                        train_stats, _, _ = evaluate(train, cfg)
                        # Predeclared training score balances average return and drawdown.
                        score = (train_stats["mean_return_pct"] or 0) - 0.25 * train_stats["max_drawdown_pct_points"] / max(1, train_stats["n"])
                        candidates.append({"config": cfg, "train": train_stats, "train_score": round(score, 6)})

    candidates.sort(key=lambda x: x["train_score"], reverse=True)
    finalists = candidates[:10]
    for item in finalists:
        val_stats, val_exits, _ = evaluate(validation, item["config"])
        item["validation"] = val_stats
        item["validation_exits"] = val_exits

    current_cfg = {"stop_mult": 1.0, "targets": (1.0, 2.0, 3.0),
                   "allocations": (0.80, 0.0, 0.20), "be_trigger_r": 1.0,
                   "trail_after_2r": True}
    current_train, _, _ = evaluate(train, current_cfg)
    current_val, current_val_exits, _ = evaluate(validation, current_cfg)

    baseline = [float(x["trade"]["realized_profit_pct"]) for x in loaded
                if finite(x["trade"].get("realized_profit_pct"))]
    baseline_train = [float(x["trade"]["realized_profit_pct"]) for x in train
                      if finite(x["trade"].get("realized_profit_pct"))]
    baseline_val = [float(x["trade"]["realized_profit_pct"]) for x in validation
                    if finite(x["trade"].get("realized_profit_pct"))]

    # Flag stored stop/TP direction anomalies; optimizer uses the recorded positive risk
    # distance as its neutral R unit rather than trusting potentially inconsistent levels.
    bad_levels = 0
    for item in loaded:
        t = item["trade"]
        if finite(t.get("stop")) and finite(t.get("tp1")):
            wrong_stop = t["stop"] >= t["entry"] if t["side"] == "BUY" else t["stop"] <= t["entry"]
            wrong_tp = t["tp1"] <= t["entry"] if t["side"] == "BUY" else t["tp1"] >= t["entry"]
            if wrong_stop or wrong_tp:
                bad_levels += 1

    best = finalists[0] if finalists else None
    validated = bool(best and best["validation"]["mean_return_pct"] is not None
                     and best["validation"]["mean_return_pct"] > 0
                     and (best["validation"]["profit_factor"] or 0) > 1.0)
    report = {
        "title": "Bitech AI SMC stop-loss, targets and exit optimizer",
        "scope": "Latest 200 eligible closed SMC trades; 1m BingX candle replay; research only.",
        "sample": {"eligible_history": len(closed), "attempted": len(sample),
                   "replayed": len(loaded), "failed": len(errors),
                   "training_first_70_pct": len(train), "chronological_validation_last_30_pct": len(validation)},
        "baseline_recorded_returns": {"all": stats(baseline), "training": stats(baseline_train),
                                      "validation": stats(baseline_val)},
        "current_80_20_plan_replay": {"training": current_train, "validation": current_val,
                                      "validation_exits": current_val_exits},
        "search_space": {"stop_multipliers_of_recorded_structural_R": list(stop_multipliers),
                         "target_R_sets": [list(x) for x in target_sets],
                         "close_allocations_at_TP1_TP2_TP3": [list(x) for x in allocations],
                         "move_to_breakeven_trigger_R": list(be_triggers),
                         "move_stop_to_1R_after_2R": [False, True],
                         "candidate_count": len(candidates)},
        "top_10_selected_on_training_only": finalists,
        "recommendation": {
            "status": "VALIDATION_POSITIVE_CANDIDATE" if validated else "NO_PRODUCTION_CHANGE",
            "best_training_candidate": best,
            "rule": "Promote only to a separate paper/demo forward test if the chronological validation set is positive and profit factor exceeds 1.0. This report never changes live SMC execution."
        },
        "data_quality": {
            "records_with_stop_or_tp1_direction_inconsistent": bad_levels,
            "handling": "The replay uses the positive recorded risk field as the R unit and constructs stop/target levels from entry, side and candidate R values; it does not trust stored stop/TP1 prices when their direction is inconsistent."
        },
        "errors": errors,
        "limitations": [
            "Historical 1-minute OHLC replay is not actual BingX fills; fees, funding, slippage and partial-fill effects are excluded.",
            "If stop and target are both touched in one 1-minute candle, the adverse stop is assumed first unless the candle opens beyond the target.",
            "A candle advances at most one target because intraminute target order is unknowable.",
            "Returns are percentage points on initial notional, not compounded account growth and not leveraged account ROI.",
            "The 70/30 chronological split reduces selection bias but is not a fully purged walk-forward test; 200 trades are a limited sample.",
            "The recorded positive risk field is used as the R unit; stored stop/TP1 direction anomalies are counted and explicitly reported.",
            "This study does not modify live SMC, traditional strategy, BingX orders or Telegram recommendations."
        ]
    }
    Path("smc-exit-optimizer.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in ("errors",)}, indent=2, allow_nan=False))
    if len(loaded) < 150:
        raise SystemExit("Insufficient replay coverage: fewer than 150 of 200 trades replayed")

if __name__ == "__main__":
    main()

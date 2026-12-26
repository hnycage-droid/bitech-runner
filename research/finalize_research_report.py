#!/usr/bin/env python3
"""Gate and summarize Bitech's offline walk-forward research without changing production."""
from __future__ import annotations
import argparse, json
from pathlib import Path
from statistics import mean

def safe_metric(fold, cohort, cost="8_bps", metric="expectancy"):
    try:
        value = fold[cohort]["cost_sensitivity"][cost][metric]
        return float(value) if value is not None else None
    except (KeyError, TypeError, ValueError):
        return None

def weighted_expectancy(folds, cohort, cost="8_bps"):
    pairs = [(safe_metric(f, cohort, cost), int(f.get(cohort, {}).get("cost_sensitivity", {}).get(cost, {}).get("trades", 0) or 0)) for f in folds]
    pairs = [(v, n) for v, n in pairs if v is not None and n > 0]
    total = sum(n for _, n in pairs)
    return (sum(v*n for v,n in pairs)/total if total else None, total)

def summarize(source):
    results = source.get("results", [])
    smc = [r for r in results if r.get("strategy") == "SMC"]
    traditional = [r for r in results if r.get("strategy") == "Traditional"]
    folds = [f for r in smc for f in r.get("folds", [])]
    base_exp, base_trades = weighted_expectancy(folds, "baseline")
    ai_exp, ai_trades = weighted_expectancy(folds, "ai_filtered")
    fold_deltas = []
    positive_cost_folds = 0
    for fold in folds:
        b = safe_metric(fold, "baseline")
        a = safe_metric(fold, "ai_filtered")
        if a is not None:
            positive_cost_folds += int(a > 0)
        if a is not None and b is not None:
            fold_deltas.append(a-b)
    stable_improvements = sum(delta > 0 for delta in fold_deltas)
    fold_count = len(folds)
    positive_ratio = positive_cost_folds/fold_count if fold_count else 0.0
    improvement_ratio = stable_improvements/len(fold_deltas) if fold_deltas else 0.0
    ai_pf_values = []
    for f in folds:
        try:
            v = f["ai_filtered"]["cost_sensitivity"]["8_bps"]["profit_factor"]
            n = f["ai_filtered"]["cost_sensitivity"]["8_bps"]["trades"]
            if v is not None and n:
                ai_pf_values.append((float(v), int(n)))
        except (KeyError, TypeError, ValueError):
            pass
    weighted_pf = (sum(v*n for v,n in ai_pf_values)/sum(n for _,n in ai_pf_values)) if ai_pf_values else None

    # Conservative acceptance gate: adequate sample, chronological depth, and
    # positive cost-adjusted results that outperform the unfiltered SMC baseline.
    gates = {
        "at_least_100_ai_filtered_trades": ai_trades >= 100,
        "at_least_6_walk_forward_folds": fold_count >= 6,
        "positive_8bps_expectancy_in_at_least_70pct_folds": positive_ratio >= 0.70,
        "ai_expectancy_after_8bps_positive": ai_exp is not None and ai_exp > 0,
        "ai_outperforms_baseline_after_8bps": ai_exp is not None and base_exp is not None and ai_exp > base_exp,
        "weighted_profit_factor_at_least_1_15": weighted_pf is not None and weighted_pf >= 1.15,
        "fold_improvement_in_at_least_60pct_comparable_folds": improvement_ratio >= 0.60,
    }
    candidate_pass = all(gates.values())
    feature_totals = {}
    for result in smc:
        for name, value in (result.get("mean_feature_importance") or {}).items():
            feature_totals.setdefault(name, []).append(float(value))
    top_features = [
        {"feature": name, "mean_importance": mean(vals)}
        for name, vals in sorted(feature_totals.items(), key=lambda item: mean(item[1]), reverse=True)[:12]
    ]
    traditional_notes = sorted({note for r in traditional for note in r.get("evaluation_notes", [])})
    selected = source.get("universe", {}).get("selected_count", 0)
    report = {
        "report_version": 1,
        "mode": "offline_research_only",
        "period": source.get("period"),
        "data_source": source.get("data_source"),
        "universe": source.get("universe", {}),
        "traditional": {
            "status": "BLOCKED_NOT_PARITY_VALIDATED",
            "results_produced": False,
            "reason": "The historical archive does not contain timestamp-aligned order-book spread/depth, premiumIndex funding, historical hourly turnover/RVOL baselines, or historical dynamic top-80 membership. These missing inputs are mandatory live-strategy gates and are not replaced with guesses.",
            "engine_notes": traditional_notes,
            "next_data_requirement": "Continue accumulating timestamped forward-only snapshots with genuine per-cycle funding, ticker, order-book, universe and breadth observations. TradFi additionally needs session-aware historical data."
        },
        "smc": {
            "status": "CANDIDATE_PASSES_RESEARCH_GATE" if candidate_pass else "NO_VALIDATED_IMPROVEMENT",
            "symbols_with_walk_forward_folds": sum(bool(r.get("walk_forward_folds")) for r in smc),
            "walk_forward_folds": fold_count,
            "baseline_trades_after_8bps": base_trades,
            "ai_filtered_trades_after_8bps": ai_trades,
            "baseline_weighted_expectancy_after_8bps": base_exp,
            "ai_weighted_expectancy_after_8bps": ai_exp,
            "ai_weighted_profit_factor_after_8bps": weighted_pf,
            "folds_positive_after_8bps": positive_cost_folds,
            "positive_fold_ratio": positive_ratio,
            "folds_where_ai_outperformed_baseline": stable_improvements,
            "comparable_fold_improvement_ratio": improvement_ratio,
            "acceptance_gates": gates,
            "top_model_features": top_features,
            "candidate_action": "PAPER_SHADOW_CANDIDATE_ONLY" if candidate_pass else "DO_NOT_CHANGE_PRODUCTION",
        },
        "overall_decision": "PARTIAL_RESEARCH_ONLY_TRADITIONAL_BLOCKED" if candidate_pass else "NO_VALIDATED_EDGE_OR_INSUFFICIENT_EVIDENCE_TRADITIONAL_BLOCKED",
        "production_changes_applied": False,
        "live_bot_or_telegram_accessed": False,
        "limitations": [
            "The historical downloader uses the isolated configured crypto seed universe, not a reconstruction of historical dynamic top-80 membership.",
            "TradFi contracts are excluded from this 24/7 crypto research run.",
            "The Traditional strategy is deliberately blocked rather than evaluated with missing external inputs.",
            "SMC model evaluation is chronological walk-forward; labels are purged using actual TP/SL close timestamps.",
            "Assumed 8 bps round-trip cost is a sensitivity scenario, not a verified Bitech fee/slippage measurement.",
            "A research candidate is not a guarantee of future profitability and is not automatically deployed.",
        ],
    }
    return report

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--json", type=Path, required=True)
    p.add_argument("--markdown", type=Path, required=True)
    a=p.parse_args()
    source=json.loads(a.input.read_text(encoding="utf-8"))
    report=summarize(source)
    a.json.parent.mkdir(parents=True,exist_ok=True)
    a.json.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    smc=report["smc"]
    lines=[
        "# Bitech AI final research report",
        "",
        f"- Period: {report.get('period')}",
        f"- Crypto universe in run: {report.get('universe',{}).get('selected_count',0)} configured symbols (not historical dynamic top-80 replay)",
        f"- Overall decision: **{report['overall_decision']}**",
        "",
        "## SMC walk-forward result",
        f"- Status: {smc['status']}",
        f"- Folds: {smc['walk_forward_folds']}",
        f"- AI-filtered trades after assumed 8 bps: {smc['ai_filtered_trades_after_8bps']}",
        f"- Baseline weighted expectancy after 8 bps: {smc['baseline_weighted_expectancy_after_8bps']}",
        f"- AI weighted expectancy after 8 bps: {smc['ai_weighted_expectancy_after_8bps']}",
        f"- AI weighted profit factor after 8 bps: {smc['ai_weighted_profit_factor_after_8bps']}",
        f"- Positive-cost folds: {smc['folds_positive_after_8bps']}/{smc['walk_forward_folds']}",
        "",
        "### Acceptance gates",
    ]
    lines += [f"- {'PASS' if ok else 'FAIL'} — {name.replace('_',' ')}" for name,ok in smc["acceptance_gates"].items()]
    lines += [
        "",
        "## Traditional strategy",
        "- Status: BLOCKED_NOT_PARITY_VALIDATED.",
        "- No performance result is fabricated; required historical funding, order-book, turnover/RVOL and dynamic-universe observations are missing.",
        "",
        "## Safety",
        "- No production configuration, live bot, Telegram or BingX order execution was modified or accessed.",
        "- Even if SMC passes, the output is a research candidate only and requires a separate approval before any production change.",
        "",
    ]
    a.markdown.parent.mkdir(parents=True,exist_ok=True)
    a.markdown.write_text("\n".join(lines),encoding="utf-8")
    print(a.markdown.read_text(encoding="utf-8"))

if __name__=="__main__":
    main()

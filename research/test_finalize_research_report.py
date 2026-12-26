import importlib.util
from pathlib import Path

MODULE = Path(__file__).with_name("finalize_research_report.py")
spec = importlib.util.spec_from_file_location("finalize_research_report", MODULE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

def source_with_folds(ai_expectancy=0.004, base_expectancy=0.001, trades=20):
    folds=[]
    for _ in range(8):
        folds.append({
            "baseline":{"cost_sensitivity":{"8_bps":{"expectancy":base_expectancy,"trades":25,"profit_factor":1.1}}},
            "ai_filtered":{"cost_sensitivity":{"8_bps":{"expectancy":ai_expectancy,"trades":trades,"profit_factor":1.4}}},
        })
    return {
        "period":{"start":"20260101","end":"20260326"},
        "data_source":"BingX public USD-M perpetual only",
        "universe":{"selected_count":20,"pairs":[]},
        "results":[
            {"strategy":"Traditional","status":"BLOCKED_NOT_PARITY_VALIDATED","evaluation_notes":["missing historical order book"]},
            {"strategy":"SMC","walk_forward_folds":8,"folds":folds,"mean_feature_importance":{"rsi":12.0}},
        ],
    }

def test_candidate_passes_only_with_sample_and_fold_stability():
    report=mod.summarize(source_with_folds())
    assert report["smc"]["status"]=="CANDIDATE_PASSES_RESEARCH_GATE"
    assert report["smc"]["ai_filtered_trades_after_8bps"]==160
    assert report["traditional"]["results_produced"] is False
    assert report["production_changes_applied"] is False

def test_insufficient_sample_never_passes_even_with_positive_expectancy():
    report=mod.summarize(source_with_folds(trades=2))
    assert report["smc"]["status"]=="NO_VALIDATED_IMPROVEMENT"
    assert report["overall_decision"]=="NO_VALIDATED_EDGE_OR_INSUFFICIENT_EVIDENCE_TRADITIONAL_BLOCKED"

def test_negative_cost_adjusted_expectancy_fails_gate():
    report=mod.summarize(source_with_folds(ai_expectancy=-0.001))
    assert report["smc"]["status"]=="NO_VALIDATED_IMPROVEMENT"

"""Split scored runs by dialogue generator (Qwen vs Claude).

    python3 scripts/results_by_generator.py results/<run>/scores.jsonl

A check for same-family bias (see docs/generator-decision.md), not a planned
experiment. Uses the same pooled metrics and family-level bootstrap CIs as
scripts/make_results.py. Each scenario's generator is read from its file:
evaluation_only.draft_info.generator if present, otherwise "claude"
(main's XX- and the BB- drafts were written with Claude).

Writes next to the scores file:
    tables/summary_by_generator.csv   one row per system x budget x generator x metric
and prints a short table.
"""
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_results import METRICS, family_ci, pooled  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCENARIO_DIRS = [ROOT / "data" / "scenarios", *sorted((ROOT / "data" / "drafts").glob("*/scenarios"))]


def generator_map():
    gens = {}
    for d in SCENARIO_DIRS:
        for p in d.rglob("*.json"):
            sc = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(sc, dict) or "scenario_id" not in sc:
                continue
            info = (sc.get("evaluation_only") or {}).get("draft_info") or {}
            gens[sc["scenario_id"]] = info.get("generator", "claude")
    return gens


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    scores = Path(sys.argv[1])
    rows = [json.loads(line) for line in scores.read_text(encoding="utf-8").splitlines() if line.strip()]
    gens = generator_map()
    missing = sorted({r["scenario_id"] for r in rows if r["scenario_id"] not in gens})
    if missing:
        print(f"WARNING: {len(missing)} scored scenarios not found in any scenario folder, counted as 'unknown': {missing[:5]}")
    groups = defaultdict(list)
    for r in rows:
        g = gens.get(r["scenario_id"], "unknown")
        groups[(r["system_id"], r["budget"], g)].append(r)
        groups[(r["system_id"], r["budget"], "all")].append(r)
    out = []
    for (system, budget, gen), rs in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1], kv[0][2])):
        for metric in METRICS:
            value, n, d = pooled(rs, metric)
            lo, hi = family_ci(rs, metric) if value is not None else (None, None)
            out.append({"system": system, "budget": budget, "generator": gen, "metric": metric,
                        "value": value, "numerator": n, "denominator": d,
                        "ci_low": lo, "ci_high": hi, "runs": len(rs),
                        "families": len({r["template_family_id"] for r in rs})})
    table = scores.parent / "tables" / "summary_by_generator.csv"
    table.parent.mkdir(parents=True, exist_ok=True)
    with table.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    print(f"{'system':<24}{'budget':>6}  {'generator':<9}{'task_success':>14}  {'95% CI (families)':<20}{'runs':>5}")
    for o in out:
        if o["metric"] != "task_success":
            continue
        ci = "n/a" if o["ci_low"] is None else f"[{o['ci_low']:.2f}, {o['ci_high']:.2f}]"
        print(f"{str(o['system']):<24}{o['budget']:>6}  {o['generator']:<9}{o['numerator']:>6}/{o['denominator']:<7}  {ci:<20}{o['runs']:>5}")
    print(f"Table: {table}")
    print("Note: generator is confounded with author (all Qwen dialogues are SS-); see docs/generator-decision.md.")


if __name__ == "__main__":
    main()

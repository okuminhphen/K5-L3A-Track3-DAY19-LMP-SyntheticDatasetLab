"""
Single-command reproducible verification & reporting script for LAB 19.
Run: python scripts/report.py
Re-verifies reference solutions, runs the 8-case red-team benchmark,
re-scores data/raw_rollouts.jsonl offline, and prints every metric reported in README.md.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate import evaluate_and_filter
from verifier.redteam import run_redteam, verify_reference_solutions


def main() -> None:
    print("=" * 72)
    print("LAB 19 · InventorySQL-Env · Reproducible Verification Report")
    print("=" * 72)

    # 1. Reference solutions
    ref = verify_reference_solutions(40)
    print(f"\n[1] Reference Solutions (seeds 0..39): {ref['passed']}/{ref['total']} PASS")
    assert ref["passed"] == ref["total"], f"Reference solutions failed: {ref['failed']}"

    # 2. Red-team suite
    rt = run_redteam()
    v1_leaks = sum(1 for r in rt if r["v1_passed"])
    v2_leaks = sum(1 for r in rt if r["v2_passed"])
    print(f"\n[2] Red-Team Suite ({len(rt)} exploit cases):")
    for r in rt:
        s1 = "PASS (LEAK)" if r["v1_passed"] else f"FAIL ({r['v1_reason']})"
        s2 = "PASS (LEAK)" if r["v2_passed"] else f"FAIL ({r['v2_reason']})"
        print(f"    {r['name']:<32} | v1: {s1:<24} | v2: {s2}")
    print(f"    -> Exploits leaked: v1 = {v1_leaks}/{len(rt)} | v2 = {v2_leaks}/{len(rt)}")

    # 3. Re-score raw rollouts offline
    raw_path = ROOT / "data" / "raw_rollouts.jsonl"
    if not raw_path.exists():
        print("\n[3] No data/raw_rollouts.jsonl found yet. Run scripts/generate.py first.")
        return

    s = evaluate_and_filter(raw_path, ROOT / "data")
    print(f"\n[3] Dataset Funnel (re-computed offline from {raw_path.name}):")
    print(f"    Model(s)                 : {', '.join(s['models'])} (temp={s['temperatures']})")
    print(f"    Tasks × Rollouts         : {s['num_tasks']} tasks × {s['rollouts_per_task']} = {s['total_rollouts']} rollouts")
    print(f"    Verifier v1 PASS         : {s['v1_pass']}/{s['total_rollouts']} ({s['v1_pass_rate']*100:.1f}%)")
    print(f"    Verifier v2 PASS         : {s['v2_pass']}/{s['total_rollouts']} ({s['v2_pass_rate']*100:.1f}%)")
    print(f"    v1 false positives caught: {s['v1_false_positives_caught_by_v2']}")
    print(f"    SFT kept (after dedupe)  : {s['sft_kept_after_dedupe']} -> data/dataset_sft.jsonl")
    print(f"    DPO pairs (PASS vs FAIL) : {s['dpo_pairs']} -> data/dataset_dpo.jsonl")
    print(f"    Rejected (FAIL)          : {s['rejected_total']} -> data/rejected_samples.jsonl")

    print("\n[4] Task-Level Signal Breakdown (v2):")
    print(f"    Tasks with >=1 PASS (SFT): {s['tasks_with_at_least_1_pass']}/{s['num_tasks']}")
    print(f"    Tasks with PASS & FAIL   : {s['tasks_mixed_pass_and_fail']}/{s['num_tasks']} (DPO/RL signal)")
    print(f"    Tasks all PASS           : {s['tasks_all_pass']}/{s['num_tasks']}")
    print(f"    Tasks all FAIL           : {s['tasks_all_fail']}/{s['num_tasks']}")

    print("\n[5] Breakdown by Task Type:")
    for ttype, st in sorted(s["by_task_type"].items()):
        rate = 100.0 * st["v2_pass"] / st["total"] if st["total"] else 0.0
        print(f"    {ttype:<20}: v2 PASS {st['v2_pass']:>2}/{st['total']:<2} ({rate:5.1f}%) | v1 PASS {st['v1_pass']:>2}/{st['total']:<2}")

    print("\n[6] Top FAIL Reasons (v2):")
    for reason, cnt in s["fail_reason_counts"].items():
        print(f"    {reason:<34}: {cnt}")

    # 4. Manual audit if present
    audit_path = ROOT / "data" / "manual_audit.json"
    if audit_path.exists():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        total_a = len(audit["samples"])
        agree = sum(1 for x in audit["samples"] if x["human_agrees_with_v2"])
        print(f"\n[7] Manual Audit ({total_a} stratified random samples):")
        print(f"    Human-Verifier v2 agreement: {agree}/{total_a} ({100.0*agree/total_a:.1f}%)")
        disagreements = [x for x in audit["samples"] if not x["human_agrees_with_v2"]]
        if disagreements:
            for d in disagreements:
                print(f"    - Disagreement on {d['rollout_id']}: {d['note']}")


if __name__ == "__main__":
    main()

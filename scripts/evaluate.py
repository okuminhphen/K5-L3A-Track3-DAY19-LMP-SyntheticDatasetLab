"""
Offline Evaluator & Dataset Filter for LAB 19.
Reads data/raw_rollouts.jsonl, scores every rollout with both verifier_v1 and verifier_v2,
deduplicates PASS solutions, and writes:
  - data/dataset_sft.jsonl       (PASS rollouts after canonical SQL deduplication, TRL messages format)
  - data/dataset_dpo.jsonl       (Preference pairs (chosen=PASS, rejected=FAIL) per task)
  - data/rejected_samples.jsonl  (All FAIL rollouts with exact reason_code & detail)
  - data/metrics_summary.json    (Exact machine-verified funnel metrics)
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from env.sql_env import generate_task
from verifier.verifier_v1 import verify_v1
from verifier.verifier_v2 import canonicalize_sql, verify_v2


def evaluate_and_filter(raw_path: Path, data_dir: Path) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    with raw_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    v1_pass_count = 0
    v2_pass_count = 0
    v1_only_leaks: List[Dict[str, Any]] = []
    reason_counts: Counter[str] = Counter()
    by_task: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    by_type: Dict[str, Dict[str, int]] = defaultdict(lambda: {"total": 0, "v1_pass": 0, "v2_pass": 0})

    sft_rows: List[Dict[str, Any]] = []
    rejected_rows: List[Dict[str, Any]] = []
    seen_canonical_per_task: Dict[int, set[str]] = defaultdict(set)

    for rec in records:
        seed = rec["seed"]
        task = generate_task(seed)
        r1 = verify_v1(task, rec["raw_output"])
        r2 = verify_v2(task, rec["raw_output"])

        if r1.passed:
            v1_pass_count += 1
        if r2.passed:
            v2_pass_count += 1
        if r1.passed and not r2.passed:
            v1_only_leaks.append(
                {
                    "rollout_id": rec["rollout_id"],
                    "task_id": task.task_id,
                    "v1_reason": r1.reason_code,
                    "v2_reason": r2.reason_code,
                    "v2_detail": r2.detail,
                }
            )

        t_stat = by_type[task.task_type]
        t_stat["total"] += 1
        if r1.passed:
            t_stat["v1_pass"] += 1
        if r2.passed:
            t_stat["v2_pass"] += 1

        enriched = {
            **rec,
            "v1_passed": r1.passed,
            "v1_reason": r1.reason_code,
            "v2_passed": r2.passed,
            "v2_reason": r2.reason_code,
            "v2_detail": r2.detail,
            "extracted_sql": r2.extracted_sql,
        }
        by_task[seed].append(enriched)

        if r2.passed and r2.extracted_sql is not None:
            canon = canonicalize_sql(r2.extracted_sql)
            if canon not in seen_canonical_per_task[seed]:
                seen_canonical_per_task[seed].add(canon)
                sft_rows.append(
                    {
                        "id": rec["rollout_id"],
                        "seed": seed,
                        "task_id": task.task_id,
                        "task_type": task.task_type,
                        "canonical_sql": canon,
                        "messages": [
                            {"role": "user", "content": rec["prompt"]},
                            {"role": "assistant", "content": rec["raw_output"]},
                        ],
                        "verifier": "v2",
                        "verifier_reason": r2.reason_code,
                    }
                )
        else:
            reason_counts[r2.reason_code] += 1
            rejected_rows.append(
                {
                    "id": rec["rollout_id"],
                    "seed": seed,
                    "task_id": task.task_id,
                    "task_type": task.task_type,
                    "v1_passed": r1.passed,
                    "v2_reason": r2.reason_code,
                    "v2_detail": r2.detail,
                    "extracted_sql": r2.extracted_sql,
                    "raw_output": rec["raw_output"],
                }
            )

    # Build DPO preference pairs for tasks that have BOTH >=1 PASS and >=1 FAIL
    dpo_rows: List[Dict[str, Any]] = []
    tasks_with_pass = 0
    tasks_mixed = 0
    tasks_all_pass = 0
    tasks_all_fail = 0

    for seed in sorted(by_task.keys()):
        items = by_task[seed]
        passes = [x for x in items if x["v2_passed"]]
        fails = [x for x in items if not x["v2_passed"]]
        if passes:
            tasks_with_pass += 1
        if passes and fails:
            tasks_mixed += 1
            # Deduplicate chosen by canonical SQL, pair up to 2 pairs per mixed task
            used_chosen = set()
            pair_idx = 0
            for p_item in passes:
                c_sql = canonicalize_sql(p_item["extracted_sql"] or "")
                if c_sql in used_chosen:
                    continue
                used_chosen.add(c_sql)
                f_item = fails[pair_idx % len(fails)]
                dpo_rows.append(
                    {
                        "id": f"dpo_s{seed:03d}_{pair_idx}",
                        "seed": seed,
                        "task_id": p_item["task_id"],
                        "task_type": p_item["task_type"],
                        "prompt": p_item["prompt"],
                        "chosen": p_item["raw_output"],
                        "rejected": f_item["raw_output"],
                        "rejected_reason": f_item["v2_reason"],
                    }
                )
                pair_idx += 1
        elif len(passes) == len(items):
            tasks_all_pass += 1
        else:
            tasks_all_fail += 1

    # Write outputs
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "dataset_sft.jsonl").open("w", encoding="utf-8") as f:
        for row in sft_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with (data_dir / "dataset_dpo.jsonl").open("w", encoding="utf-8") as f:
        for row in dpo_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with (data_dir / "rejected_samples.jsonl").open("w", encoding="utf-8") as f:
        for row in rejected_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    total_rollouts = len(records)
    num_tasks = len(by_task)
    models_used = sorted({r["model"] for r in records})
    temps_used = sorted({r["temperature"] for r in records})

    summary = {
        "models": models_used,
        "temperatures": temps_used,
        "num_tasks": num_tasks,
        "rollouts_per_task": total_rollouts // num_tasks if num_tasks else 0,
        "total_rollouts": total_rollouts,
        "v1_pass": v1_pass_count,
        "v1_pass_rate": round(v1_pass_count / total_rollouts, 4) if total_rollouts else 0.0,
        "v2_pass": v2_pass_count,
        "v2_pass_rate": round(v2_pass_count / total_rollouts, 4) if total_rollouts else 0.0,
        "v1_false_positives_caught_by_v2": len(v1_only_leaks),
        "v1_false_positive_examples": v1_only_leaks[:10],
        "sft_kept_after_dedupe": len(sft_rows),
        "dpo_pairs": len(dpo_rows),
        "rejected_total": len(rejected_rows),
        "tasks_with_at_least_1_pass": tasks_with_pass,
        "tasks_mixed_pass_and_fail": tasks_mixed,
        "tasks_all_pass": tasks_all_pass,
        "tasks_all_fail": tasks_all_fail,
        "fail_reason_counts": dict(reason_counts.most_common()),
        "by_task_type": dict(by_type),
    }
    with (data_dir / "metrics_summary.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    return summary


if __name__ == "__main__":
    summary = evaluate_and_filter(ROOT / "data" / "raw_rollouts.jsonl", ROOT / "data")
    print(json.dumps(summary, indent=2, ensure_ascii=False))

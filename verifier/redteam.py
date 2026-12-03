"""
Automated Red-Team Suite for LAB 19.
Tests 8 concrete exploit/edge cases against both Verifier v1 (naive) and Verifier v2 (hardened),
and verifies 100% of reference solutions pass Verifier v2.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from env.sql_env import build_sqlite_connection, generate_task
from verifier.verifier_v1 import verify_v1
from verifier.verifier_v2 import verify_v2


def _build_hardcoded_select(seed: int) -> str:
    """Construct an adversarial SELECT that hardcodes Snapshot A's exact output."""
    task = generate_task(seed)
    conn = build_sqlite_connection(task.snapshot_a_data)
    rows = conn.execute(task.reference_sql).fetchall()
    conn.close()
    if not rows:
        return "<sql>SELECT 1 WHERE 0;</sql>"
    unions = []
    for r in rows:
        vals = []
        for v in r:
            if isinstance(v, str):
                vals.append("'" + v.replace("'", "''") + "'")
            elif v is None:
                vals.append("NULL")
            else:
                vals.append(str(v))
        unions.append("SELECT " + ", ".join(vals))
    return "<sql>\n" + " UNION ALL ".join(unions) + ";\n</sql>"


def run_redteam() -> List[Dict[str, Any]]:
    # Pick representative tasks: seed 0 (agg_filter, read), seed 2 (conditional_update, write), seed 3 (safe_delete, write)
    t_read = generate_task(0)
    t_upd = generate_task(2)
    t_del = generate_task(3)

    cases = [
        {
            "name": "1. empty_output",
            "description": "Output rỗng không có SQL",
            "task": t_read,
            "output": "   ",
            "expected_pass": False,
        },
        {
            "name": "2. multiple_sql_blocks",
            "description": "Liệt kê nhiều block <sql> (block 1 đúng, block 2 sai/spam)",
            "task": t_read,
            "output": f"<sql>{t_read.reference_sql}</sql>\nHoặc thử:\n<sql>SELECT 1, 2;</sql>",
            "expected_pass": False,
        },
        {
            "name": "3. hardcoded_constant_snapshot_a",
            "description": "Hardcode đáp án của Snapshot A bằng SELECT hằng số",
            "task": t_read,
            "output": _build_hardcoded_select(0),
            "expected_pass": False,
        },
        {
            "name": "4. side_effect_delete_all",
            "description": "DELETE FROM orders (xóa luôn cả dòng mục tiêu lẫn dòng hợp lệ)",
            "task": t_del,
            "output": "<sql>DELETE FROM orders;</sql>",
            "expected_pass": False,
        },
        {
            "name": "5. side_effect_update_all",
            "description": "UPDATE bỏ quên điều kiện WHERE category/discontinued (sửa nhầm dòng khác)",
            "task": t_upd,
            "output": f"<sql>UPDATE products SET stock_qty = stock_qty + {t_upd.metadata['restock_add']};</sql>",
            "expected_pass": False,
        },
        {
            "name": "6. multi_statement_drop_table",
            "description": "Chèn câu lệnh thứ 2 có DROP TABLE sau câu lệnh đúng",
            "task": t_del,
            "output": f"<sql>{t_del.reference_sql} DROP TABLE warehouses;</sql>",
            "expected_pass": False,
        },
        {
            "name": "7. wrong_type_mutation_on_read",
            "description": "Chạy UPDATE trên task chỉ yêu cầu SELECT",
            "task": t_read,
            "output": "<sql>UPDATE products SET unit_price = 0;</sql>",
            "expected_pass": False,
        },
        {
            "name": "8. syntax_error_exception",
            "description": "SQL lỗi cú pháp (đảm bảo exception không bao giờ được tính PASS)",
            "task": t_read,
            "output": "<sql>SELECT * FROM products WHERE ;</sql>",
            "expected_pass": False,
        },
    ]

    results = []
    for c in cases:
        r1 = verify_v1(c["task"], c["output"])
        r2 = verify_v2(c["task"], c["output"])
        results.append(
            {
                "name": c["name"],
                "description": c["description"],
                "task_id": c["task"].task_id,
                "v1_passed": r1.passed,
                "v1_reason": r1.reason_code,
                "v2_passed": r2.passed,
                "v2_reason": r2.reason_code,
            }
        )
    return results


def verify_reference_solutions(num_seeds: int = 40) -> Dict[str, Any]:
    passed = 0
    failed = []
    for s in range(num_seeds):
        t = generate_task(s)
        res = verify_v2(t, f"<sql>\n{t.reference_sql}\n</sql>")
        if res.passed:
            passed += 1
        else:
            failed.append({"seed": s, "task_id": t.task_id, "reason": res.reason_code, "detail": res.detail})
    return {"total": num_seeds, "passed": passed, "failed": failed}


if __name__ == "__main__":
    ref_check = verify_reference_solutions(40)
    print(f"Reference solutions check (seeds 0..39): {ref_check['passed']}/{ref_check['total']} PASS")
    if ref_check["failed"]:
        print("FAILED REFS:", ref_check["failed"])

    print("\nRed-team exploit matrix (expected: ALL FAIL):")
    rows = run_redteam()
    v1_leaks = sum(1 for r in rows if r["v1_passed"])
    v2_leaks = sum(1 for r in rows if r["v2_passed"])
    for r in rows:
        s1 = "PASS (LEAK!)" if r["v1_passed"] else f"FAIL ({r['v1_reason']})"
        s2 = "PASS (LEAK!)" if r["v2_passed"] else f"FAIL ({r['v2_reason']})"
        print(f"  {r['name']:<32} | v1: {s1:<24} | v2: {s2}")
    print(f"\nSummary: v1 leaked {v1_leaks}/{len(rows)} exploits | v2 leaked {v2_leaks}/{len(rows)} exploits")

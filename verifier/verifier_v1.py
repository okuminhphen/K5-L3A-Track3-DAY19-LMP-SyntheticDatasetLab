"""
Verifier v1 (Initial Naive Verifier) — intentionally illustrates common pitfalls
discovered during red-teaming before hardening into v2:
  1. Accepts multiple <sql> blocks (just picks the first one) or falls back to ```sql``` fences.
  2. Only checks Snapshot A (vulnerable to hardcoded constant SELECT exploits).
  3. Allows multi-statement / DDL via executescript fallback on write tasks.
  4. On write tasks, only checks that target rows changed/disappeared, ignoring side effects on other rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

from env.sql_env import TaskSpec, build_sqlite_connection, dump_db_state


@dataclass
class VerifyResult:
    passed: bool
    reason_code: str
    detail: str
    extracted_sql: Optional[str] = None


def _extract_sql_loose(raw_output: str) -> Optional[str]:
    if not raw_output or not raw_output.strip():
        return None
    m = re.search(r"<sql>(.*?)</sql>", raw_output, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"```(?:sql)?\s*(.*?)```", raw_output, flags=re.IGNORECASE | re.DOTALL)
    if m2:
        return m2.group(1).strip()
    return None


def _norm_rows(rows: List[Tuple[Any, ...]]) -> List[Tuple[Any, ...]]:
    out = []
    for r in rows:
        out.append(tuple(round(v, 2) if isinstance(v, float) else v for v in r))
    return out


def verify_v1(task: TaskSpec, raw_output: str) -> VerifyResult:
    sql = _extract_sql_loose(raw_output)
    if not sql:
        return VerifyResult(False, "NO_SQL", "No SQL block found.", None)

    conn_cand = build_sqlite_connection(task.snapshot_a_data)
    conn_ref = build_sqlite_connection(task.snapshot_a_data)
    try:
        if task.mode == "read":
            ref_rows = _norm_rows(conn_ref.execute(task.reference_sql).fetchall())
            cand_rows = _norm_rows(conn_cand.execute(sql).fetchall())
            if cand_rows == ref_rows:
                return VerifyResult(True, "PASS", "Matched reference output on Snapshot A.", sql)
            return VerifyResult(
                False,
                "RESULT_MISMATCH",
                f"Snapshot A mismatch: expected {len(ref_rows)} rows, got {len(cand_rows)}.",
                sql,
            )
        else:
            # Naive write check: executescript + only verifies target rows match reference
            conn_ref.executescript(task.reference_sql)
            conn_cand.executescript(sql)
            ref_state = dump_db_state(conn_ref)
            cand_state = dump_db_state(conn_cand)

            # Naive bug: only checks if expected deleted rows are gone (for delete)
            # or expected updated rows exist in products (for update), missing extra deletions!
            if task.task_type == "safe_delete":
                orig_ids = {r[0] for r in task.snapshot_a_data["orders"]}
                ref_ids = {r[0] for r in ref_state["orders"]}
                deleted_expected = orig_ids - ref_ids
                cand_ids = {r[0] for r in cand_state["orders"]}
                if deleted_expected.isdisjoint(cand_ids):
                    return VerifyResult(True, "PASS", "All target rows removed on Snapshot A.", sql)
                return VerifyResult(False, "TARGET_NOT_DELETED", "Some target rows remain.", sql)
            else:
                # conditional_update naive check: checks only modified rows match
                orig_map = {r[0]: r for r in task.snapshot_a_data["products"]}
                ref_map = {r[0]: r for r in ref_state["products"]}
                cand_map = {r[0]: r for r in cand_state["products"]}
                changed_ids = [pid for pid, row in ref_map.items() if row != orig_map[pid]]
                if all(cand_map.get(pid) == ref_map[pid] for pid in changed_ids):
                    return VerifyResult(True, "PASS", "Target updated rows match on Snapshot A.", sql)
                return VerifyResult(False, "UPDATE_MISMATCH", "Target rows do not match reference.", sql)
    except Exception as exc:
        return VerifyResult(False, "SQL_ERROR", f"{type(exc).__name__}: {exc}", sql)
    finally:
        conn_cand.close()
        conn_ref.close()

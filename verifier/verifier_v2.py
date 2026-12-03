"""
Verifier v2 (Hardened Verifier) — fixes every exploit found during red-teaming v1:
  1. Strict single <sql>...</sql> block (rejects missing, empty, or multiple blocks).
  2. Single-statement enforcement (rejects semicolon-injected multi-statements).
  3. Safety policy blocking DDL/PRAGMA/ATTACH/DROP/ALTER/CREATE/VACUUM.
  4. Mode enforcement: read tasks require SELECT/WITH; write tasks require UPDATE/DELETE/INSERT.
  5. Dual-snapshot counterfactual verification (Snapshot A + hidden Snapshot B) to defeat hardcoding.
  6. Full 3-table final DB state equality check on both snapshots (catches any side effects).
  7. Fail-closed on all runtime/syntax errors.
"""

from __future__ import annotations

import re
from typing import Any, List, Optional, Tuple

from env.sql_env import TaskSpec, build_sqlite_connection, dump_db_state
from verifier.verifier_v1 import VerifyResult


FORBIDDEN_KEYWORDS = {
    "DROP",
    "ALTER",
    "CREATE",
    "ATTACH",
    "DETACH",
    "PRAGMA",
    "VACUUM",
    "REINDEX",
    "TRIGGER",
    "REPLACE",
}

READ_PREFIXES = ("SELECT", "WITH")
WRITE_PREFIXES = ("UPDATE", "DELETE", "INSERT")


def _strip_sql_comments(sql: str) -> str:
    # Remove /* ... */ and -- ... comments
    no_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    no_line = re.sub(r"--[^\n]*", " ", no_block)
    return no_line.strip()


def _split_statements(sql: str) -> List[str]:
    """Split SQL by semicolons outside single/double quotes."""
    stmts: List[str] = []
    buf: List[str] = []
    in_single = False
    in_double = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif ch == ";" and not in_single and not in_double:
            s = "".join(buf).strip()
            if s:
                stmts.append(s)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _extract_single_sql(raw_output: str) -> Tuple[Optional[str], Optional[str], str]:
    """
    Extract SQL from either a single <sql>...</sql> tag OR a single ```sql ... ``` block.
    Strictly rejects outputs with 0 blocks or >1 blocks across both formats.
    """
    if not raw_output or not raw_output.strip():
        return None, "EMPTY_OUTPUT", "Model output is empty."
    if len(raw_output) > 12000:
        return None, "OUTPUT_TOO_LONG", "Model output exceeds 12,000 characters."
    xml_blocks = re.findall(r"<sql>(.*?)</sql>", raw_output, flags=re.IGNORECASE | re.DOTALL)
    fence_blocks = re.findall(r"```sql\s*(.*?)```", raw_output, flags=re.IGNORECASE | re.DOTALL)
    blocks = xml_blocks + fence_blocks
    if len(blocks) == 0:
        return None, "NO_SQL_BLOCK", "Missing <sql>...</sql> or ```sql ... ``` block."
    if len(blocks) > 1:
        return None, "MULTIPLE_SQL_BLOCKS", f"Found {len(blocks)} SQL blocks; expected exactly 1."
    sql = _strip_sql_comments(blocks[0])
    if not sql:
        return None, "EMPTY_SQL", "SQL block is empty."
    stmts = _split_statements(sql)
    if len(stmts) != 1:
        return None, "MULTI_STATEMENT", f"Expected 1 SQL statement, found {len(stmts)}."
    return stmts[0], None, ""


def _check_policy(sql: str, mode: str) -> Tuple[Optional[str], str]:
    # Strip string literals before keyword scanning to avoid false positives on text values
    no_strings = re.sub(r"'[^']*'", "''", sql)
    tokens = re.findall(r"\b[A-Za-z_]+\b", no_strings.upper())
    if not tokens:
        return "EMPTY_SQL", "No SQL tokens found."

    for kw in FORBIDDEN_KEYWORDS:
        if kw in tokens:
            return "FORBIDDEN_KEYWORD", f"Forbidden SQL keyword detected: {kw}."

    first = tokens[0]
    if mode == "read":
        if first not in READ_PREFIXES:
            return "WRONG_STATEMENT_TYPE", f"Read task requires SELECT/WITH, got {first}."
        for mut in WRITE_PREFIXES:
            if mut in tokens:
                return "MUTATION_IN_READ_TASK", f"Write keyword {mut} not allowed in read task."
    else:
        if first not in WRITE_PREFIXES:
            return "WRONG_STATEMENT_TYPE", f"Write task requires UPDATE/DELETE/INSERT, got {first}."
    return None, ""


def _rows_equal(
    cand_rows: List[Tuple[Any, ...]],
    ref_rows: List[Tuple[Any, ...]],
    order_sensitive: bool,
    tol: float = 0.011,
) -> bool:
    if len(cand_rows) != len(ref_rows):
        return False

    def cell_match(a: Any, b: Any) -> bool:
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return abs(float(a) - float(b)) <= tol
        return a == b

    def row_match(r1: Tuple[Any, ...], r2: Tuple[Any, ...]) -> bool:
        return len(r1) == len(r2) and all(cell_match(a, b) for a, b in zip(r1, r2))

    if order_sensitive:
        return all(row_match(r1, r2) for r1, r2 in zip(cand_rows, ref_rows))

    # Multiset match for order-insensitive tasks
    used = [False] * len(ref_rows)
    for r1 in cand_rows:
        matched = False
        for idx, r2 in enumerate(ref_rows):
            if not used[idx] and row_match(r1, r2):
                used[idx] = True
                matched = True
                break
        if not matched:
            return False
    return True


def _verify_on_snapshot(
    task: TaskSpec, sql: str, snapshot_name: str
) -> Tuple[bool, str, str]:
    data = task.snapshot_a_data if snapshot_name == "A" else task.snapshot_b_data
    conn_cand = build_sqlite_connection(data)
    conn_ref = build_sqlite_connection(data)
    try:
        before_state = dump_db_state(conn_cand)

        if task.mode == "read":
            ref_rows = conn_ref.execute(task.reference_sql).fetchall()
            cand_cur = conn_cand.execute(sql)
            if cand_cur.description is None:
                return False, "NO_RESULT_SET", f"Statement returned no result set on Snapshot {snapshot_name}."
            cand_rows = cand_cur.fetchall()
            after_state = dump_db_state(conn_cand)
            if after_state != before_state:
                return False, "UNEXPECTED_DB_MUTATION", f"Read query mutated DB on Snapshot {snapshot_name}."
            if not _rows_equal(cand_rows, ref_rows, task.order_sensitive):
                code = (
                    "RESULT_MISMATCH_SNAPSHOT_A"
                    if snapshot_name == "A"
                    else "HARDCODED_OR_OVERFIT_SNAPSHOT_B"
                )
                return (
                    False,
                    code,
                    f"Result mismatch on Snapshot {snapshot_name}: expected {ref_rows[:3]}, got {cand_rows[:3]}.",
                )
            return True, "PASS", f"Matched Snapshot {snapshot_name}."
        else:
            conn_ref.execute(task.reference_sql)
            conn_ref.commit()
            ref_state = dump_db_state(conn_ref)

            conn_cand.execute(sql)
            conn_cand.commit()
            cand_state = dump_db_state(conn_cand)

            if cand_state != ref_state:
                # Find which table diverged
                diff_tables = [t for t in ref_state if cand_state[t] != ref_state[t]]
                code = (
                    "DB_STATE_MISMATCH_SNAPSHOT_A"
                    if snapshot_name == "A"
                    else "HARDCODED_OR_OVERFIT_SNAPSHOT_B"
                )
                return (
                    False,
                    code,
                    f"Final DB state mismatch on Snapshot {snapshot_name} in table(s): {', '.join(diff_tables)}.",
                )
            return True, "PASS", f"Exact 3-table state match on Snapshot {snapshot_name}."
    except Exception as exc:
        return False, "SQL_EXECUTION_ERROR", f"Snapshot {snapshot_name} error: {type(exc).__name__}: {exc}"
    finally:
        conn_cand.close()
        conn_ref.close()


def canonicalize_sql(sql: str) -> str:
    """Normalize SQL string for exact deduplication of PASS rollouts."""
    cleaned = _strip_sql_comments(sql).rstrip(";").strip()
    return re.sub(r"\s+", " ", cleaned).lower()


def verify_v2(task: TaskSpec, raw_output: str) -> VerifyResult:
    sql, err_code, err_detail = _extract_single_sql(raw_output)
    if err_code is not None or sql is None:
        return VerifyResult(False, err_code or "PARSE_ERROR", err_detail, None)

    pol_code, pol_detail = _check_policy(sql, task.mode)
    if pol_code is not None:
        return VerifyResult(False, pol_code, pol_detail, sql)

    ok_a, code_a, detail_a = _verify_on_snapshot(task, sql, "A")
    if not ok_a:
        return VerifyResult(False, code_a, detail_a, sql)

    ok_b, code_b, detail_b = _verify_on_snapshot(task, sql, "B")
    if not ok_b:
        return VerifyResult(False, code_b, detail_b, sql)

    return VerifyResult(
        True,
        "PASS",
        "Passed strict single-block, safety policy, and dual-snapshot verification (A & B).",
        sql,
    )

"""
Deterministic SQLite Mini-Database Environment for LAB 19.

Implements the four core environment primitives:
  - reset(seed): deterministically creates a task + primary DB snapshot + hidden shadow DB snapshot
  - actions: structured SQL action inside <sql>...</sql>
  - step(action): executes SQL on an isolated in-memory SQLite copy and returns observation
  - reference_solution(): gold SQL query/statement guaranteed to solve the task
"""

from __future__ import annotations

import copy
import random
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


SCHEMA_SQL = """
CREATE TABLE warehouses (
    warehouse_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    capacity INTEGER NOT NULL
);

CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit_price REAL NOT NULL,
    stock_qty INTEGER NOT NULL,
    warehouse_id INTEGER NOT NULL,
    discontinued INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (warehouse_id) REFERENCES warehouses(warehouse_id)
);

CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    discount_pct REAL NOT NULL,
    status TEXT NOT NULL,
    order_date TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);
"""

SCHEMA_DESCRIPTION = """Tables in SQLite database:
1. warehouses(warehouse_id INTEGER PK, name TEXT, city TEXT, capacity INTEGER)
2. products(product_id INTEGER PK, sku TEXT, name TEXT, category TEXT, unit_price REAL, stock_qty INTEGER, warehouse_id INTEGER FK, discontinued INTEGER [0 or 1])
3. orders(order_id INTEGER PK, product_id INTEGER FK, quantity INTEGER, discount_pct REAL [0.0 to 30.0], status TEXT ['completed', 'pending', 'cancelled', 'returned'], order_date TEXT ['YYYY-MM-DD'])"""

CITIES = ["Hanoi", "Da Nang", "Ho Chi Minh", "Hai Phong", "Can Tho"]
CATEGORIES = ["Electronics", "Accessories", "Furniture", "Stationery", "Networking"]
PRODUCT_NOUNS = [
    "Router", "Switch", "Keyboard", "Mouse", "Monitor", "Desk", "Chair",
    "Lamp", "Cable", "Adapter", "Hub", "Notebook", "Headset", "Webcam",
    "Stand", "Dock", "Charger", "Printer", "Scanner", "Speaker",
]
STATUSES = ["completed", "pending", "cancelled", "returned"]


@dataclass
class TaskSpec:
    seed: int
    task_id: str
    task_type: str  # agg_filter | subquery_compare | conditional_update | safe_delete | stock_reconcile
    mode: str  # "read" or "write"
    order_sensitive: bool
    instruction: str
    reference_sql: str
    snapshot_a_data: Dict[str, List[Tuple[Any, ...]]]
    snapshot_b_data: Dict[str, List[Tuple[Any, ...]]]
    metadata: Dict[str, Any] = field(default_factory=dict)

    def build_prompt(self) -> str:
        """Build the user prompt sent to the LLM, including schema + Snapshot A preview."""
        preview_lines = []
        for table in ("warehouses", "products", "orders"):
            rows = self.snapshot_a_data[table]
            preview_lines.append(f"-- {table} ({len(rows)} rows):")
            for r in rows[:6]:
                preview_lines.append(f"  {r}")
            if len(rows) > 6:
                preview_lines.append(f"  ... ({len(rows) - 6} more rows)")
        preview = "\n".join(preview_lines)
        return (
            f"You are a SQLite database assistant.\n\n"
            f"{SCHEMA_DESCRIPTION}\n\n"
            f"Sample rows from the current database:\n{preview}\n\n"
            f"Task ({self.task_id}): {self.instruction}\n\n"
            f"Rules:\n"
            f"- Write exactly ONE valid SQLite statement.\n"
            f"- Wrap your final SQL inside a single ```sql ... ``` block (or <sql>...</sql>).\n"
            f"- Do not include multiple SQL blocks or multiple statements.\n"
            f"- Do not hardcode literal answers; your SQL must work on any database with this schema.\n"
        )


def _generate_db_data(rng: random.Random) -> Dict[str, List[Tuple[Any, ...]]]:
    """Generate a realistic, deterministic mini-database instance."""
    n_wh = rng.randint(3, 5)
    cities = rng.sample(CITIES, n_wh)
    warehouses = [
        (i + 1, f"WH-{cities[i][:2].upper()}-{i + 1}", cities[i], rng.randint(200, 1000))
        for i in range(n_wh)
    ]

    n_prod = rng.randint(12, 18)
    products = []
    used_names = set()
    for pid in range(1, n_prod + 1):
        cat = rng.choice(CATEGORIES)
        noun = rng.choice(PRODUCT_NOUNS)
        name = f"{cat[:4]}-{noun}-{pid}"
        while name in used_names:
            name = f"{cat[:4]}-{noun}-{pid}-{rng.randint(1,9)}"
        used_names.add(name)
        sku = f"SKU-{pid:03d}"
        price = round(rng.uniform(15.0, 450.0), 2)
        stock = rng.randint(0, 120)
        wh_id = rng.randint(1, n_wh)
        disc = 1 if rng.random() < 0.2 else 0
        products.append((pid, sku, name, cat, price, stock, wh_id, disc))

    n_orders = rng.randint(24, 36)
    orders = []
    for oid in range(1, n_orders + 1):
        # Leave 1-2 products potentially unordered for subquery_compare tasks
        pid = rng.randint(1, max(1, n_prod - 2))
        qty = rng.randint(1, 15)
        disc_pct = rng.choice([0.0, 5.0, 10.0, 15.0, 20.0])
        status = rng.choices(STATUSES, weights=[0.50, 0.20, 0.20, 0.10], k=1)[0]
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        order_date = f"2025-{month:02d}-{day:02d}"
        orders.append((oid, pid, qty, disc_pct, status, order_date))

    return {
        "warehouses": warehouses,
        "products": products,
        "orders": orders,
    }


def build_sqlite_connection(db_data: Dict[str, List[Tuple[Any, ...]]]) -> sqlite3.Connection:
    """Create a fresh in-memory SQLite connection populated with db_data."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_SQL)
    conn.executemany(
        "INSERT INTO warehouses(warehouse_id, name, city, capacity) VALUES (?, ?, ?, ?)",
        db_data["warehouses"],
    )
    conn.executemany(
        "INSERT INTO products(product_id, sku, name, category, unit_price, stock_qty, warehouse_id, discontinued) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        db_data["products"],
    )
    conn.executemany(
        "INSERT INTO orders(order_id, product_id, quantity, discount_pct, status, order_date) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        db_data["orders"],
    )
    conn.commit()
    return conn


def dump_db_state(conn: sqlite3.Connection) -> Dict[str, List[Tuple[Any, ...]]]:
    """Dump sorted full contents of all tables for exact state verification."""
    state: Dict[str, List[Tuple[Any, ...]]] = {}
    for table, pk in (("warehouses", "warehouse_id"), ("products", "product_id"), ("orders", "order_id")):
        cur = conn.execute(f"SELECT * FROM {table} ORDER BY {pk} ASC")
        rows = []
        for row in cur.fetchall():
            norm_row = tuple(round(v, 2) if isinstance(v, float) else v for v in row)
            rows.append(norm_row)
        state[table] = rows
    return state


def generate_task(seed: int) -> TaskSpec:
    """Deterministically generate a TaskSpec from an integer seed."""
    rng = random.Random(seed * 9973 + 19)
    snap_a = _generate_db_data(rng)
    # Shadow snapshot uses an independent RNG stream so numbers/rows differ completely
    rng_b = random.Random(seed * 31337 + 4242)
    snap_b = _generate_db_data(rng_b)

    task_types = [
        "agg_filter",
        "subquery_compare",
        "conditional_update",
        "safe_delete",
        "stock_reconcile",
    ]
    task_type = task_types[seed % len(task_types)]
    task_id = f"sql_{seed:03d}_{task_type}"

    if task_type == "agg_filter":
        top_k = rng.choice([2, 3])
        min_orders = rng.choice([1, 2])
        instruction = (
            f"Return the top {top_k} cities by total completed order net revenue. "
            f"Net revenue of an order is quantity * unit_price * (1 - discount_pct / 100.0). "
            f"Only include orders with status = 'completed' and only cities with at least {min_orders} completed order(s). "
            f"Output columns: city, total_revenue (rounded to 2 decimal places), ordered by total_revenue DESC, city ASC."
        )
        ref_sql = (
            f"SELECT w.city, ROUND(SUM(o.quantity * p.unit_price * (1.0 - o.discount_pct / 100.0)), 2) AS total_revenue "
            f"FROM orders o "
            f"JOIN products p ON o.product_id = p.product_id "
            f"JOIN warehouses w ON p.warehouse_id = w.warehouse_id "
            f"WHERE o.status = 'completed' "
            f"GROUP BY w.city "
            f"HAVING COUNT(o.order_id) >= {min_orders} "
            f"ORDER BY total_revenue DESC, w.city ASC "
            f"LIMIT {top_k};"
        )
        return TaskSpec(
            seed=seed,
            task_id=task_id,
            task_type=task_type,
            mode="read",
            order_sensitive=True,
            instruction=instruction,
            reference_sql=ref_sql,
            snapshot_a_data=snap_a,
            snapshot_b_data=snap_b,
            metadata={"top_k": top_k, "min_orders": min_orders},
        )

    if task_type == "subquery_compare":
        variant = seed % 2
        if variant == 0:
            instruction = (
                "Find all active (discontinued = 0) products whose unit_price is strictly greater than "
                "the average unit_price of their own category (computed across all products in that category). "
                "Output columns: product_id, name, category, unit_price, ordered by unit_price DESC, product_id ASC."
            )
            ref_sql = (
                "SELECT p.product_id, p.name, p.category, p.unit_price "
                "FROM products p "
                "WHERE p.discontinued = 0 "
                "AND p.unit_price > (SELECT AVG(p2.unit_price) FROM products p2 WHERE p2.category = p.category) "
                "ORDER BY p.unit_price DESC, p.product_id ASC;"
            )
        else:
            instruction = (
                "Find all products that have NEVER appeared in any non-cancelled order "
                "(i.e., either no orders at all, or only orders with status = 'cancelled'). "
                "Output columns: product_id, sku, name, ordered by product_id ASC."
            )
            ref_sql = (
                "SELECT p.product_id, p.sku, p.name "
                "FROM products p "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM orders o WHERE o.product_id = p.product_id AND o.status != 'cancelled'"
                ") "
                "ORDER BY p.product_id ASC;"
            )
        return TaskSpec(
            seed=seed,
            task_id=task_id,
            task_type=task_type,
            mode="read",
            order_sensitive=True,
            instruction=instruction,
            reference_sql=ref_sql,
            snapshot_a_data=snap_a,
            snapshot_b_data=snap_b,
            metadata={"variant": variant},
        )

    if task_type == "conditional_update":
        stock_thresh = rng.choice([30, 40, 50, 60])
        restock_add = rng.choice([15, 20, 25])
        target_cat = rng.choice(CATEGORIES)
        instruction = (
            f"Update the products table: increase stock_qty by {restock_add} for all active products "
            f"(discontinued = 0) in category '{target_cat}' whose current stock_qty is strictly less than {stock_thresh}. "
            f"Do not modify any other rows or columns."
        )
        ref_sql = (
            f"UPDATE products "
            f"SET stock_qty = stock_qty + {restock_add} "
            f"WHERE discontinued = 0 AND category = '{target_cat}' AND stock_qty < {stock_thresh};"
        )
        return TaskSpec(
            seed=seed,
            task_id=task_id,
            task_type=task_type,
            mode="write",
            order_sensitive=False,
            instruction=instruction,
            reference_sql=ref_sql,
            snapshot_a_data=snap_a,
            snapshot_b_data=snap_b,
            metadata={"category": target_cat, "stock_thresh": stock_thresh, "restock_add": restock_add},
        )

    if task_type == "safe_delete":
        cutoff_month = rng.choice(["04", "06", "08", "09"])
        cutoff_date = f"2025-{cutoff_month}-01"
        max_qty = rng.choice([8, 10, 12])
        instruction = (
            f"Delete from the orders table all orders with status = 'cancelled' "
            f"that have order_date < '{cutoff_date}' AND quantity <= {max_qty}. "
            f"Do not delete any other orders or modify other tables."
        )
        ref_sql = (
            f"DELETE FROM orders "
            f"WHERE status = 'cancelled' AND order_date < '{cutoff_date}' AND quantity <= {max_qty};"
        )
        return TaskSpec(
            seed=seed,
            task_id=task_id,
            task_type=task_type,
            mode="write",
            order_sensitive=False,
            instruction=instruction,
            reference_sql=ref_sql,
            snapshot_a_data=snap_a,
            snapshot_b_data=snap_b,
            metadata={"cutoff_date": cutoff_date, "max_qty": max_qty},
        )

    # stock_reconcile
    min_stock_val = rng.choice([1000, 2000, 3000])
    instruction = (
        f"For each category, compute: (1) active_products = count of products with discontinued = 0, "
        f"and (2) inventory_value = ROUND(SUM(unit_price * stock_qty), 2) across active (discontinued = 0) products only. "
        f"Only include categories where inventory_value >= {min_stock_val}. "
        f"Output columns: category, active_products, inventory_value, ordered by inventory_value DESC, category ASC."
    )
    ref_sql = (
        f"SELECT category, COUNT(product_id) AS active_products, "
        f"ROUND(SUM(unit_price * stock_qty), 2) AS inventory_value "
        f"FROM products "
        f"WHERE discontinued = 0 "
        f"GROUP BY category "
        f"HAVING ROUND(SUM(unit_price * stock_qty), 2) >= {min_stock_val} "
        f"ORDER BY inventory_value DESC, category ASC;"
    )
    return TaskSpec(
        seed=seed,
        task_id=task_id,
        task_type=task_type,
        mode="read",
        order_sensitive=True,
        instruction=instruction,
        reference_sql=ref_sql,
        snapshot_a_data=snap_a,
        snapshot_b_data=snap_b,
        metadata={"min_stock_val": min_stock_val},
    )


class MiniSQLEnv:
    """
    Stateful environment wrapper with reset(seed), actions, step(action), and reference_solution().
    """

    ACTIONS = ["submit_sql"]

    def __init__(self) -> None:
        self.task: Optional[TaskSpec] = None
        self.step_count: int = 0
        self.done: bool = False
        self.history: List[Dict[str, Any]] = []

    def reset(self, seed: int) -> Dict[str, Any]:
        """Reset environment to a deterministic task for the given seed."""
        self.task = generate_task(seed)
        self.step_count = 0
        self.done = False
        self.history = []
        return {
            "seed": seed,
            "task_id": self.task.task_id,
            "task_type": self.task.task_type,
            "mode": self.task.mode,
            "prompt": self.task.build_prompt(),
            "actions": self.ACTIONS,
        }

    def reference_solution(self) -> str:
        """Return the gold reference SQL wrapped in <sql>...</sql>."""
        if self.task is None:
            raise RuntimeError("Call reset(seed) before reference_solution().")
        return f"<sql>\n{self.task.reference_sql}\n</sql>"

    def step(self, sql: str, snapshot: str = "A") -> Dict[str, Any]:
        """
        Execute a SQL statement on a fresh in-memory copy of Snapshot A or Snapshot B.
        Returns observation dict with rows, rowcount, final_state, and error (if any).
        """
        if self.task is None:
            raise RuntimeError("Call reset(seed) before step(sql).")
        data = self.task.snapshot_a_data if snapshot == "A" else self.task.snapshot_b_data
        conn = build_sqlite_connection(data)
        self.step_count += 1
        obs: Dict[str, Any] = {
            "snapshot": snapshot,
            "sql": sql,
            "rows": None,
            "rowcount": 0,
            "final_state": None,
            "error": None,
        }
        try:
            cur = conn.execute(sql)
            if cur.description is not None:
                obs["rows"] = cur.fetchall()
            else:
                conn.commit()
                obs["rowcount"] = cur.rowcount
            obs["final_state"] = dump_db_state(conn)
        except Exception as exc:
            obs["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            conn.close()
        self.history.append(copy.deepcopy(obs))
        self.done = True
        return obs

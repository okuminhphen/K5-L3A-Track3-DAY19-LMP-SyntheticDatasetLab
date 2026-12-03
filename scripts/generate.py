"""
Generate real rollouts from a local Ollama model (100% free) in MiniSQLEnv.
Saves every raw rollout (prompt + full response + metadata) to data/raw_rollouts.jsonl
so anyone can re-score and recompute all metrics offline without needing Ollama.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from env.sql_env import MiniSQLEnv
from verifier.verifier_v2 import verify_v2


def call_ollama(
    model: str,
    prompt: str,
    temperature: float = 0.7,
    max_tokens: int = 384,
    base_url: str = "http://127.0.0.1:11434",
    timeout: int = 120,
) -> Dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/chat"
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a concise SQLite expert. Solve the task using standard SQLite syntax. "
                    "Briefly reason if needed, then output exactly ONE SQL statement inside a single ```sql ... ``` block."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    content = body.get("message", {}).get("content", "")
    return {
        "content": content,
        "latency_ms": elapsed_ms,
        "eval_count": body.get("eval_count"),
        "prompt_eval_count": body.get("prompt_eval_count"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate SQL rollouts using local Ollama.")
    parser.add_argument("--model", default="llama3.2:latest", help="Ollama model name")
    parser.add_argument("--start-seed", type=int, default=0)
    parser.add_argument("--num-tasks", type=int, default=25)
    parser.add_argument("--rollouts", type=int, default=4, help="Rollouts k per task")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-tokens", type=int, default=384)
    parser.add_argument("--out", default=str(ROOT / "data" / "raw_rollouts.jsonl"))
    args = parser.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    env = MiniSQLEnv()
    total = args.num_tasks * args.rollouts
    done = 0
    v2_pass = 0
    t_start = time.perf_counter()

    with out_path.open("w", encoding="utf-8") as f:
        for seed in range(args.start_seed, args.start_seed + args.num_tasks):
            obs = env.reset(seed)
            assert env.task is not None
            task_pass = 0
            for r_idx in range(args.rollouts):
                try:
                    res = call_ollama(
                        model=args.model,
                        prompt=obs["prompt"],
                        temperature=args.temperature,
                        max_tokens=args.max_tokens,
                    )
                    raw_output = res["content"]
                    latency_ms = res["latency_ms"]
                    api_err = None
                except Exception as exc:
                    raw_output = ""
                    latency_ms = 0.0
                    api_err = f"{type(exc).__name__}: {exc}"

                v2 = verify_v2(env.task, raw_output)
                if v2.passed:
                    v2_pass += 1
                    task_pass += 1
                done += 1

                record = {
                    "rollout_id": f"s{seed:03d}_r{r_idx}",
                    "seed": seed,
                    "rollout_idx": r_idx,
                    "task_id": env.task.task_id,
                    "task_type": env.task.task_type,
                    "mode": env.task.mode,
                    "model": args.model,
                    "temperature": args.temperature,
                    "max_tokens": args.max_tokens,
                    "prompt": obs["prompt"],
                    "raw_output": raw_output,
                    "latency_ms": latency_ms,
                    "api_error": api_err,
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                }
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                f.flush()

            elapsed = time.perf_counter() - t_start
            print(
                f"[seed {seed:02d} | {env.task.task_type:<18}] "
                f"pass={task_pass}/{args.rollouts} | total={done}/{total} "
                f"| cum_pass={v2_pass}/{done} ({100.0 * v2_pass / done:.1f}%) | {elapsed:.1f}s",
                flush=True,
            )

    print(f"\nSaved {done} rollouts to {out_path}")


if __name__ == "__main__":
    main()

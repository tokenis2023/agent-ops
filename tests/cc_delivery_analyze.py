"""汇总 cc_delivery_bench 的 runs.jsonl，输出报告用的 Markdown 表。

按 (stage, task, condition) 取最后 N 条记录：Stage A 取 2 条，B/C 取 3 条，
避免把冒烟运行混进正式中位数。
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNS = HERE / "cc_delivery_out" / "runs.jsonl"


def median(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return statistics.median(values) if values else None


def pct(value):
    return f"{value:.0%}" if value is not None else "-"


def load() -> list[dict]:
    if not RUNS.exists():
        raise SystemExit(f"找不到 {RUNS}")
    out = []
    for line in RUNS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def select(records: list[dict], stage: str, n: int) -> dict[tuple, list[dict]]:
    groups: dict[tuple, list[dict]] = {}
    for r in records:
        if r.get("stage") != stage or r.get("error"):
            continue
        key = (r.get("task"), r.get("condition"), r.get("base"))
        groups.setdefault(key, []).append(r)
    return {k: v[-n:] for k, v in groups.items()}


def metrics(rs: list[dict]) -> dict:
    calls = sum((r.get("tools") or {}).get("calls", len(r.get("transcript", []))) for r in rs)
    fsops = sum((r.get("tools") or {}).get("fsops_calls", 0) for r in rs)
    native = sum((r.get("tools") or {}).get("native_file_calls", 0) for r in rs)
    failed = sum((r.get("tools") or {}).get("failed_calls", 0) for r in rs)
    denied = 0
    bash = 0
    for r in rs:
        for c in r.get("transcript", []):
            if c.get("name") in ("Bash", "PowerShell"):
                bash += 1
            text = (c.get("result_head") or "").lower()
            if c.get("is_error") and ("请改用 fsops" in text or "denied" in text or "permission" in text):
                denied += 1
    first = sum(
        1 for r in rs
        if (r.get("tools") or {}).get("first_file_category") in ("fsops_mcp", "fsops_cli", "fsops_skill")
    )
    adoptions = [
        r["tools"]["adoption"] for r in rs
        if (r.get("tools") or {}).get("adoption") is not None
    ]
    return {
        "n": len(rs),
        "ok": sum(1 for r in rs if r.get("ok")),
        "calls_med": median([(r.get("tools") or {}).get("calls", 0) for r in rs]),
        "fsops_med": median([(r.get("tools") or {}).get("fsops_calls", 0) for r in rs]),
        "fsops_share": (fsops / calls) if calls else None,
        "native": native,
        "failed": failed,
        "denied": denied,
        "bash": bash,
        "first_fsops": first,
        "adoption_med": median(adoptions),
        "uncached_med": median([r.get("uncached_input") for r in rs]),
        "cache_med": median([r.get("cache_read") for r in rs]),
        "output_med": median([r.get("output") for r in rs]),
        "wall_med": median([r.get("wall_ms") for r in rs]),
    }


def stage_a(records: list[dict]) -> str:
    groups = select(records, "A", 2)
    lines = [
        "| 条件 | 运行 | 首轮总输入(中位) | 未缓存(中位) | 缓存命中(中位) | 输出(中位) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for (_, cond, _base), rs in groups.items():
        m = metrics(rs)
        lines.append(
            f"| {cond} | {m['n']} | {(m['uncached_med'] or 0) + (m['cache_med'] or 0):.0f} | "
            f"{m['uncached_med'] or 0:.0f} | {m['cache_med'] or 0:.0f} | {m['output_med'] or 0:.0f} |"
        )
    return "\n".join(lines)


def stage_bc(records: list[dict], stage: str) -> str:
    groups = select(records, stage, 3)
    lines = [
        "| 任务 | 条件 | n | 成功 | 调用(中位) | fsops 调用(中位) | fsops 占比 | 失败 | 其中被 hook 拒 | Bash 调用 | "
        "首次走 fsops | 采用率(中位) | 未缓存 tok(中位) | 缓存 tok(中位) | 输出 tok(中位) | 墙钟 s(中位) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for (task, cond, base), rs in groups.items():
        m = metrics(rs)
        label = f"{cond}@{base}" if stage == "C" else cond
        lines.append(
            f"| {task or '-'} | {label} | {m['n']} | {m['ok']}/{m['n']} | "
            f"{m['calls_med'] or 0:.1f} | {m['fsops_med'] or 0:.1f} | {pct(m['fsops_share'])} | "
            f"{m['failed']} | {m['denied']} | {m['bash']} | {m['first_fsops']}/{m['n']} | "
            f"{pct(m['adoption_med'])} | {m['uncached_med'] or 0:.0f} | {m['cache_med'] or 0:.0f} | "
            f"{m['output_med'] or 0:.0f} | {(m['wall_med'] or 0) / 1000:.1f} |"
        )
    return "\n".join(lines)


def main() -> int:
    records = load()
    print("## Stage A\n")
    print(stage_a(records))
    print("\n## Stage B\n")
    print(stage_bc(records, "B"))
    print("\n## Stage C\n")
    print(stage_bc(records, "C"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Claude Code 触达形态对照：MCP-only vs Skill-only vs Plugin 捆绑。

设计见 docs/plans/2026-12-01-agent触达形态-design.md，任务拆解见
docs/plans/2026-12-01-agent触达形态.md。

要点：
- 每个条件用独立的临时 HOME / CLAUDE_CONFIG_DIR，不读写用户全局配置；
- 条件文件（MCP/skill/plugin/hook）放在 fixture 目录之外，避免污染任务校验；
- fixture、任务书和独立校验复用 tests/agent_bench.py；
- usage 取自 `claude -p --output-format json`，工具链取自会话 JSONL。

用法：
    python tests/cc_delivery_bench.py --stage A --times 2
    python tests/cc_delivery_bench.py --stage B --smoke
    python tests/cc_delivery_bench.py --stage B --times 3
    python tests/cc_delivery_bench.py --stage C --times 3 --base mcp

环境变量：
    CC_DELIVERY_MODEL       默认 auto/deepseek-v4.1-flash
    CC_DELIVERY_API         默认 http://127.0.0.1:3425（本地网关）
    CC_DELIVERY_AUTH_TOKEN  必填；也可用 ANTHROPIC_AUTH_TOKEN，不要把 token 写入仓库
    FSOPS_BIN               默认 target/release/fsops.exe
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import agent_bench as ab  # noqa: E402


# rule-file 会把 CLAUDE.md 写进 fixture 根目录；校验时排除 harness 文件，
# 否则 R01 的“14 个文件”断言会把规则文件也算进去。
_HARNESS_FILES = {"CLAUDE.md"}
_original_snapshot = ab.snapshot

def _snapshot_without_harness(root: Path) -> dict:
    data = _original_snapshot(root)
    return {
        name: digest
        for name, digest in data.items()
        if name not in _HARNESS_FILES and not name.startswith(".claude/")
    }

ab.snapshot = _snapshot_without_harness

CLAUDE = shutil.which("claude") or "claude"
MODEL = os.environ.get("CC_DELIVERY_MODEL", "auto/deepseek-v4.1-flash")
API_BASE = os.environ.get("CC_DELIVERY_API", "http://127.0.0.1:3425")
AUTH_TOKEN = os.environ.get("CC_DELIVERY_AUTH_TOKEN") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
FSOPS_EXE = Path(os.environ.get("FSOPS_BIN", PROJECT_ROOT / "target" / "release" / "fsops.exe"))
OUT_DIR = PROJECT_ROOT / "tests" / "cc_delivery_out"
ASSETS = HERE / "cc_delivery"
PLUGIN_SRC = ASSETS / "plugin-fsops"
SKILL_SRC = ASSETS / "skill-only" / "SKILL.md"
HOOK_SRC = ASSETS / "hooks" / "deny_native.py"
INJECT_SRC = ASSETS / "hooks" / "inject_rule.py"

RUN_TIMEOUT_S = 300
RULE_TEXT = (
    "文件读写、搜索、编辑优先使用 fsops（MCP fs_* 或 `fsops call`）；"
    "仅图片/二进制回退内置工具。"
)

FILE_TOOLS = {"Read", "Grep", "Glob", "Write", "Edit", "NotebookEdit"}
FS_TOOLS = {
    "fs_read", "fs_edit", "fs_write", "fs_glob", "fs_inspect",
    "fs_grep", "fs_stat", "fs_exec", "fs_file",
}


class HarnessError(RuntimeError):
    pass


# ---------------------------------------------------------------- 条件配置


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 显式 UTF-8 无 BOM：Claude Code 的插件 .mcp.json 解析器不认 BOM。
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _fsops_mcp_config(exe: Path) -> dict:
    return {"mcpServers": {"fsops": {"command": str(exe), "args": ["mcp"]}}}


def build_project(
    condition: str,
    run_dir: Path,
    exe: Path,
    *,
    base: str = "mcp",
    plugin_src: Path = PLUGIN_SRC,
    skill_src: Path = SKILL_SRC,
    hook_src: Path = HOOK_SRC,
) -> dict:
    """在 run_dir 下准备条件文件；返回命令需要的信息。

    run_dir 是每次运行的临时根目录，fixture 在 run_dir/work，二者分开，
    这样校验器不会把配置或插件误算成 fixture 文件。
    """

    run_dir.mkdir(parents=True, exist_ok=True)
    config = run_dir / "config"
    config.mkdir(parents=True, exist_ok=True)

    kind = condition if condition not in ("rule", "hook", "rule-file", "rule-session", "rule-session-noskill") else base
    meta: dict = {
        "condition": condition,
        "kind": kind,
        "config_dir": str(config),
        "mcp_config": None,
        "plugin_root": None,
        "append_system_prompt": None,
        "strict_mcp": kind in ("native", "mcp", "mcp-eager", "skill"),
        "tool_search": "false" if kind == "mcp-eager" else "true",
    }

    if kind == "native":
        pass
    elif kind in ("mcp", "mcp-eager"):
        path = run_dir / "fsops-mcp.json"
        _write_json(path, _fsops_mcp_config(exe))
        meta["mcp_config"] = str(path)
    elif kind == "skill":
        dst = config / "skills" / "fsops-files" / "SKILL.md"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(skill_src, dst)
    elif kind == "plugin":
        plugin = run_dir / "plugin"
        if plugin.exists():
            shutil.rmtree(plugin)
        shutil.copytree(plugin_src, plugin)
        _write_json(plugin / ".mcp.json", _fsops_mcp_config(exe))
        meta["plugin_root"] = str(plugin)
    else:
        raise HarnessError(f"未知条件 {condition}（base={base}）")

    if condition == "rule":
        meta["append_system_prompt"] = RULE_TEXT
    elif condition == "rule-file":
        # 写在 fixture 根目录，模拟 `fsops integrate --rules` 的实际位置；
        # 校验快照会排除 CLAUDE.md。
        work = run_dir / "work"
        work.mkdir(parents=True, exist_ok=True)
        (work / "CLAUDE.md").write_text(RULE_TEXT + "\n", encoding="utf-8", newline="\n")
    elif condition in ("rule-session", "rule-session-noskill"):
        if condition == "rule-session-noskill" and meta.get("plugin_root"):
            shutil.rmtree(Path(meta["plugin_root"]) / "skills", ignore_errors=True)
        command = f'python "{INJECT_SRC}"'
        settings = {
            "hooks": {
                "SessionStart": [
                    {"hooks": [{"type": "command", "command": command, "timeout": 10}]}
                ]
            }
        }
        _write_json(config / "settings.json", settings)
    elif condition == "hook":
        command = f'python "{hook_src}"'
        settings = {
            "hooks": {
                "PreToolUse": [
                    {"matcher": tool, "hooks": [{"type": "command", "command": command}]}
                    for tool in ("Read", "Grep", "Glob")
                ]
            }
        }
        _write_json(config / "settings.json", settings)

    return meta


def command_for(condition: str, run_dir: Path, prompt: str, model: str, meta: dict) -> list[str]:
    argv = [
        CLAUDE,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--model",
        model,
        "--setting-sources",
        "user",
        "--permission-mode",
        "bypassPermissions",
    ]
    if meta.get("strict_mcp"):
        argv.append("--strict-mcp-config")
    if meta.get("mcp_config"):
        argv += ["--mcp-config", meta["mcp_config"]]
    if meta.get("plugin_root"):
        argv += ["--plugin-dir", meta["plugin_root"]]
    if meta.get("append_system_prompt"):
        argv += ["--append-system-prompt", meta["append_system_prompt"]]
    return argv


# ---------------------------------------------------------------- 解析


def parse_result(stdout: str) -> dict:
    text = (stdout or "").strip()
    if not text:
        raise HarnessError("claude 没有输出")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        lines = [line for line in text.splitlines() if line.strip()]
        try:
            obj = json.loads(lines[-1])
        except Exception as e:  # noqa: BLE001
            raise HarnessError(f"结果不是 JSON: {e}: {text[:300]}") from e
    usage = obj.get("usage")
    if not isinstance(usage, dict) or "input_tokens" not in usage:
        raise HarnessError(f"结果缺少 usage.input_tokens: {text[:300]}")
    uncached = int(usage.get("input_tokens") or 0)
    creation = int(usage.get("cache_creation_input_tokens") or 0)
    cached = int(usage.get("cache_read_input_tokens") or 0)
    return {
        "uncached_input": uncached,
        "cache_creation": creation,
        "cache_read": cached,
        "total_input": uncached + creation + cached,
        "output": int(usage.get("output_tokens") or 0),
        "num_turns": int(obj.get("num_turns") or 0),
        "answer": str(obj.get("result") or ""),
        "session_id": str(obj.get("session_id") or ""),
        "permission_denials": obj.get("permission_denials") or [],
        "cost_usd": obj.get("total_cost_usd"),
        "duration_ms": obj.get("duration_ms"),
        "stop_reason": obj.get("stop_reason"),
        "is_error": bool(obj.get("is_error")),
    }


def parse_transcript(text: str) -> list[dict]:
    calls: list[dict] = []
    by_id: dict[str, dict] = {}
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        # api-request / api-request-blob 会重放整段对话，不能当真实调用计数。
        if obj.get("type") in ("api-request", "api-request-blob"):
            continue
        message = obj.get("message")
        if not isinstance(message, dict):
            continue
        if message.get("role") not in ("assistant", "user"):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "tool_use":
                rec = {
                    "id": item.get("id"),
                    "name": item.get("name") or "",
                    "input": item.get("input") or {},
                    "is_error": False,
                    "result_head": "",
                }
                calls.append(rec)
                if rec["id"]:
                    by_id[rec["id"]] = rec
            elif item.get("type") == "tool_result":
                rec = by_id.get(item.get("tool_use_id") or "")
                if rec is None:
                    continue
                rec["is_error"] = bool(item.get("is_error"))
                body = item.get("content")
                if isinstance(body, list):
                    body = " ".join(
                        str(x.get("text") or "") for x in body if isinstance(x, dict)
                    )
                rec["result_head"] = str(body or "")[:300]
    return calls


def classify_tool(name: str, tool_input: dict) -> str:
    if name in FILE_TOOLS:
        return "native"
    if name.startswith("mcp__") and "__fs_" in name:
        return "fsops_mcp"
    if name in ("Bash", "PowerShell"):
        command = str((tool_input or {}).get("command") or "")
        # 只认真正的 fsops 子命令调用；临时目录名里也可能含 fsops。
        if re.search(
            r"fsops(?:\.exe)?[\"']?\s+(?:call|read|grep|glob|stat|schema|version|doctor|integrate|harden|mcp|upgrade|install)\b",
            command,
            re.IGNORECASE,
        ):
            return "fsops_cli"
        return "other"
    if name == "Skill":
        target = str((tool_input or {}).get("skill") or (tool_input or {}).get("name") or "")
        return "fsops_skill" if "fsops" in target.lower() else "other"
    if name == "ToolSearch":
        return "tool_search"
    return "other"


def _find_transcript(config_dir: Path, session_id: str) -> str:
    if not session_id:
        return ""
    matches = list((config_dir / "projects").glob(f"*/{session_id}.jsonl"))
    if not matches:
        return ""
    return matches[0].read_text(encoding="utf-8", errors="replace")


def _aggregate(calls: list[dict]) -> dict:
    cats = [classify_tool(c["name"], c["input"]) for c in calls]
    fsops = sum(1 for c in cats if c in ("fsops_mcp", "fsops_cli", "fsops_skill"))
    native = sum(1 for c in cats if c == "native")
    first_file = next((c for c, cat in zip(calls, cats) if cat in ("native", "fsops_mcp", "fsops_cli", "fsops_skill")), None)
    first_cat = classify_tool(first_file["name"], first_file["input"]) if first_file else None
    return {
        "calls": len(calls),
        "failed_calls": sum(1 for c in calls if c["is_error"]),
        "fsops_calls": fsops,
        "native_file_calls": native,
        "adoption": (fsops / (fsops + native)) if (fsops + native) else None,
        "first_file_tool": first_file["name"] if first_file else None,
        "first_file_category": first_cat,
        "tool_search_calls": sum(1 for cat in cats if cat == "tool_search"),
        "skill_calls": sum(1 for cat in cats if cat == "fsops_skill"),
        "tool_histogram": {k: cats.count(k) for k in sorted(set(cats))},
    }


# ---------------------------------------------------------------- 单次运行


def run_one(
    stage: str,
    condition: str,
    task: str | None,
    rep: int,
    *,
    exe: Path,
    model: str,
    base: str,
    keep: bool,
) -> dict:
    run_dir = Path(tempfile.mkdtemp(prefix=f"fsops-cc-{stage}-{condition}-"))
    work = run_dir / "work"
    home = run_dir / "home"
    work.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)

    record: dict = {
        "stage": stage,
        "condition": condition,
        "base": base,
        "task": task,
        "rep": rep,
        "model": model,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "ok": False,
        "problems": [],
        "error": None,
        "root": ab.posix(run_dir),
    }
    t0 = time.time()
    try:
        meta = build_project(condition, run_dir, exe, base=base)
        if stage == "A":
            (work / "README.md").write_text("# probe\n", encoding="utf-8", newline="\n")
            before = ab.snapshot(work)
            prompt = "只回复 OK"
        else:
            if task not in ab.TASKS:
                raise HarnessError(f"未知任务 {task}")
            ab.make_fixture(task, work)
            before = ab.snapshot(work)
            prompt = ab.TASKS[task]["prompt"]

        env = os.environ.copy()
        env.update({
            "USERPROFILE": str(home),
            "HOME": str(home),
            "CLAUDE_CONFIG_DIR": meta["config_dir"],
            "ANTHROPIC_BASE_URL": API_BASE,
            "ANTHROPIC_AUTH_TOKEN": AUTH_TOKEN,
            "ENABLE_TOOL_SEARCH": meta["tool_search"],
            "PATH": str(exe.parent) + os.pathsep + env.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
        })
        argv = command_for(condition, run_dir, prompt, model, meta)
        record["argv"] = argv
        record["env"] = {
            "ENABLE_TOOL_SEARCH": meta["tool_search"],
            "CLAUDE_CONFIG_DIR": meta["config_dir"],
            "mcp_config": meta["mcp_config"],
            "plugin_root": meta["plugin_root"],
            "append_system_prompt": bool(meta["append_system_prompt"]),
        }

        try:
            proc = subprocess.run(
                argv,
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=RUN_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            raise HarnessError(f"运行超时（>{RUN_TIMEOUT_S}s）") from None

        record["exit_code"] = proc.returncode
        record["stderr_head"] = (proc.stderr or "")[:1000]
        if proc.returncode != 0 and not proc.stdout.strip():
            raise HarnessError(f"claude 退出码 {proc.returncode}")

        parsed = parse_result(proc.stdout)
        record.update(parsed)
        record["transcript"] = parse_transcript(
            _find_transcript(Path(meta["config_dir"]), parsed["session_id"])
        )
        record["tools"] = _aggregate(record["transcript"])

        if stage != "A":
            ok, problems = ab.validate(task, work, parsed["answer"], before)
            record["ok"] = ok
            record["problems"] = problems
        else:
            record["ok"] = True
    except Exception as e:  # noqa: BLE001
        record["error"] = f"{type(e).__name__}: {e}"
        record["problems"] = [record["error"]]
        record["trace"] = traceback.format_exc()[-1500:]
    finally:
        record["wall_ms"] = int((time.time() - t0) * 1000)
        if not keep:
            shutil.rmtree(run_dir, ignore_errors=True)
            record["root"] = "(已删除)"

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "runs.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


# ---------------------------------------------------------------- 汇总


def _median(rs: list[dict], key: str):
    values = [r[key] for r in rs if isinstance(r.get(key), (int, float))]
    return statistics.median(values) if values else None


def summarize(records: list[dict], stage: str) -> str:
    lines: list[str] = []
    conditions = list(dict.fromkeys(r["condition"] for r in records))
    if stage == "A":
        lines.append("| 条件 | 运行 | 首轮总输入(中位) | 未缓存(中位) | 缓存命中(中位) | 输出(中位) | 墙钟 s(中位) |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for cond in conditions:
            rs = [r for r in records if r["condition"] == cond and not r.get("error")]
            if not rs:
                lines.append(f"| {cond} | 0 | - | - | - | - | - |")
                continue
            lines.append(
                f"| {cond} | {len(rs)} | {_median(rs, 'total_input') or 0:.0f} | "
                f"{_median(rs, 'uncached_input') or 0:.0f} | {_median(rs, 'cache_read') or 0:.0f} | "
                f"{_median(rs, 'output') or 0:.0f} | {(_median(rs, 'wall_ms') or 0) / 1000:.1f} |"
            )
        return "\n".join(lines)

    lines.append(
        "| 任务 | 条件 | 运行 | 成功 | 调用(中位) | fsops 调用(中位) | 失败 | "
        "首次走 fsops | 采用率(中位) | 未缓存 tok(中位) | 缓存 tok(中位) | 输出 tok(中位) | 墙钟 s(中位) |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for task in sorted({r["task"] for r in records if r["task"]}):
        for cond in conditions:
            rs = [r for r in records if r["task"] == task and r["condition"] == cond]
            if not rs:
                continue
            ok = sum(1 for r in rs if r["ok"])
            first = sum(
                1 for r in rs
                if (r.get("tools") or {}).get("first_file_category") in ("fsops_mcp", "fsops_cli", "fsops_skill")
            )
            adoptions = [
                r["tools"]["adoption"] for r in rs
                if (r.get("tools") or {}).get("adoption") is not None
            ]
            adoption = statistics.median(adoptions) if adoptions else None
            calls = [r["tools"]["calls"] for r in rs if r.get("tools")]
            fsops_calls = [r["tools"]["fsops_calls"] for r in rs if r.get("tools")]
            failed = sum((r.get("tools") or {}).get("failed_calls", 0) for r in rs)
            lines.append(
                f"| {task} | {cond} | {len(rs)} | {ok}/{len(rs)} | "
                f"{statistics.median(calls) if calls else 0:.1f} | "
                f"{statistics.median(fsops_calls) if fsops_calls else 0:.1f} | {failed} | "
                f"{first}/{len(rs)} | "
                f"{(f'{adoption:.0%}' if adoption is not None else '-')} | "
                f"{_median(rs, 'uncached_input') or 0:.0f} | {_median(rs, 'cache_read') or 0:.0f} | "
                f"{_median(rs, 'output') or 0:.0f} | {(_median(rs, 'wall_ms') or 0) / 1000:.1f} |"
            )
    lines.append("")
    for cond in conditions:
        rs = [r for r in records if r["condition"] == cond]
        lines.append(
            f"- {cond}：运行 {len(rs)}，成功 {sum(1 for r in rs if r['ok'])}，"
            f"错误 {sum(1 for r in rs if r.get('error'))}，"
            f"调用 {sum((r.get('tools') or {}).get('calls', 0) for r in rs)}，"
            f"失败调用 {sum((r.get('tools') or {}).get('failed_calls', 0) for r in rs)}，"
            f"未缓存输入 {sum(r.get('uncached_input', 0) for r in rs)} tok，"
            f"输出 {sum(r.get('output', 0) for r in rs)} tok"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------- 入口


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["A", "B", "C"], required=True)
    ap.add_argument("--tasks", default="R01,R03,R06")
    ap.add_argument("--times", type=int, default=3)
    ap.add_argument("--conditions", default="")
    ap.add_argument("--base", default="mcp", choices=["mcp", "plugin", "skill"])
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--exe", default=str(FSOPS_EXE))
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--smoke", action="store_true")
    args = ap.parse_args()

    if not AUTH_TOKEN:
        raise SystemExit("请设置 CC_DELIVERY_AUTH_TOKEN 或 ANTHROPIC_AUTH_TOKEN")

    exe = Path(args.exe).resolve()
    if not exe.exists():
        raise SystemExit(f"找不到 fsops 二进制: {exe}")
    if not Path(PLUGIN_SRC).exists():
        raise SystemExit(f"找不到插件原型: {PLUGIN_SRC}")

    if args.smoke:
        times, tasks = 1, ["R01"]
    else:
        times = args.times
        tasks = [] if args.stage == "A" else [t.strip() for t in args.tasks.split(",") if t.strip()]

    defaults = {
        "A": "native,mcp,mcp-eager,skill,plugin",
        "B": "native,mcp,skill,plugin",
        "C": "rule,hook",
    }[args.stage]
    conditions = [c.strip() for c in (args.conditions or defaults).split(",") if c.strip()]

    records: list[dict] = []
    for rep in range(times):
        order = conditions if rep % 2 == 0 else list(reversed(conditions))
        for task in (tasks or [None]):
            for cond in order:
                rec = run_one(
                    args.stage, cond, task, rep,
                    exe=exe, model=args.model, base=args.base, keep=args.keep,
                )
                records.append(rec)
                flag = "OK " if rec["ok"] else "FAIL"
                extra = f"；问题 {rec['problems']}" if rec["problems"] else ""
                print(
                    f"  [{flag}] {args.stage} {task or '-'} {cond} #{rep + 1}: "
                    f"轮次 {rec.get('num_turns', 0)}、调用 {(rec.get('tools') or {}).get('calls', 0)}、"
                    f"失败 {(rec.get('tools') or {}).get('failed_calls', 0)}、"
                    f"未缓存 {rec.get('uncached_input', 0)} tok、"
                    f"{rec.get('wall_ms', 0) / 1000:.1f}s{extra}"
                )

    report = summarize(records, args.stage)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"summary-{args.stage}.md").write_text(report + "\n", encoding="utf-8")
    print("\n" + report)
    print(f"\n原始记录：{ab.posix(OUT_DIR / 'runs.jsonl')}")
    return 0 if all(r["ok"] for r in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())

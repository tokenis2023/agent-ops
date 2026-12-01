"""Claude Code 插件冒烟：manifest、SessionStart 规则与 hook 命令的一致性。

不依赖 Claude Code 本体；只验证仓库内插件契约和 fsops hook session 输出。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "fsops"
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"  {detail}" if not ok else ""))
    if not ok:
        FAILED.append(name)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=str(ROOT / "target" / "debug" / "fsops.exe"))
    args = ap.parse_args()

    manifest = read_json(PLUGIN / ".claude-plugin" / "plugin.json")
    package = read_json(ROOT / "package.json")
    check("插件 manifest 存在且名称正确", manifest.get("name") == "fsops", str(manifest))
    check(
        "插件版本与 package.json 一致",
        manifest.get("version") == package.get("version"),
        f"{manifest.get('version')} vs {package.get('version')}",
    )

    mcp = read_json(PLUGIN / ".mcp.json")
    server = (mcp.get("mcpServers") or {}).get("fsops") or {}
    check(
        "插件 MCP 注册 fsops mcp",
        server.get("command") == "fsops" and server.get("args") == ["mcp"],
        str(server),
    )

    hooks = read_json(PLUGIN / "hooks" / "hooks.json").get("hooks") or {}
    session = (hooks.get("SessionStart") or [{}])[0].get("hooks") or [{}]
    command = session[0].get("command") or ""
    check("SessionStart 调用 fsops hook session", command == "fsops hook session", command)

    marketplace = read_json(ROOT / ".claude-plugin" / "marketplace.json")
    entries = marketplace.get("plugins") or []
    check(
        "marketplace 指向 plugins/fsops",
        any(e.get("name") == "fsops" and e.get("source") == "./plugins/fsops" for e in entries),
        str(entries),
    )

    exe = Path(args.exe)
    if not exe.exists():
        check("fsops 二进制存在", False, str(exe))
        return 1
    proc = subprocess.run(
        [str(exe), "hook", "session"],
        input='{"hook_event_name":"SessionStart"}',
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    rule = (proc.stdout or "").strip()
    check("hook session 退出码 0", proc.returncode == 0, proc.stderr[:300])
    check("hook session 输出一行规则", "优先使用 fsops" in rule and "\n" not in rule, rule)
    check("hook session 规则保持简短", 0 < len(rule) < 200, rule)

    if FAILED:
        print(f"\n{len(FAILED)} 项失败")
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

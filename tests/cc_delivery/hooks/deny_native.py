"""实验用 PreToolUse hook：拦截文本文件的 Read/Grep/Glob，提示改用 fsops。"""

import json
import sys
from pathlib import Path

NON_TEXT_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".pdf", ".zip", ".gz", ".7z", ".rar", ".exe", ".dll", ".bin",
    ".doc", ".xls", ".ppt", ".mp3", ".mp4", ".mov", ".wav",
}


def is_non_text(path: str) -> bool:
    return Path(path).suffix.lower() in NON_TEXT_EXT


def decision(payload: dict) -> str | None:
    tool = payload.get("tool_name")
    if tool == "Read":
        path = (payload.get("tool_input") or {}).get("file_path") or ""
        if path and is_non_text(path):
            return None
        return "文本文件请改用 fsops：优先 mcp__fsops__fs_read，或用 fsops call fs_read；内置 Read 仅用于图片和旧版 .doc/二进制。"
    if tool == "Grep":
        return "文本搜索请改用 fsops：优先 mcp__fsops__fs_grep，或用 fsops call fs_grep。"
    if tool == "Glob":
        return "查找文件请改用 fsops：优先 mcp__fsops__fs_glob，或用 fsops call fs_glob。"
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    reason = decision(payload)
    if reason:
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

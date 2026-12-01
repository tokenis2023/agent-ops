"""实验用 SessionStart hook：把一行 fsops 路由规则作为系统提醒注入。"""

import sys

RULE = "文件读写、搜索、编辑优先使用 fsops（MCP fs_* 或 `fsops call`）；仅图片/二进制回退内置工具。"


def main() -> int:
    try:
        sys.stdin.read()
    except Exception:
        pass
    print(RULE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

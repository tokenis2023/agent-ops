---
name: fsops-files
description: 在 Windows 上读取、搜索、编辑、写入任何文本文件（含 DOCX/PDF 正文）或先确认文件状态时，优先使用 fsops。凡是任务涉及查看文件内容、按内容查找、列目录、批量替换、处理编码或换行，都应先加载本技能。
---

# fsops 文件操作

本会话已注册 fsops 能力。文件操作优先走 fsops，不要退回 Read/Grep/Glob 或 cat/grep/find/Select-String。

## 有 fsops MCP 工具时

优先直接使用 `fs_read`、`fs_grep`、`fs_glob`、`fs_stat`、`fs_edit`、`fs_write`、`fs_exec`、`fs_file`、`fs_inspect`。如果工具列表里看不到它们，先用 ToolSearch 搜索 `fs_read` 或 `fsops`。

## 没有 MCP 时（CLI 降级）

用 Bash 调 `fsops call <tool> '<json>'`：

- 读文件：`fsops call fs_read '{"path":"<路径>","start":1,"end":80}'`
- 搜索内容：`fsops call fs_grep '{"pattern":"handle_","output":"snippets","limit":50}'`
- 找文件：`fsops call fs_glob '{"pattern":"src/**/*.ts","detail":true}'`
- 改一处：`fsops call fs_edit '{"path":"x.ts","edits":[{"old":"console.log","new":"console.error"}]}'`

## 规则

- 局部修改只用 fs_edit，不要整文件读回再 fs_write。
- 返回 E_NO_MATCH / E_AMBIGUOUS / E_STALE / E_LOCKED 时先按提示核对内容，不要原样重试。
- 输出被截断时使用返回的 next_offset 或 ranges 续读。

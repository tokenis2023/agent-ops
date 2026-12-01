---
name: fsops-files
description: 在 Windows 上读取、搜索、编辑、写入任何文本文件（含 DOCX/PDF 正文）或先确认文件状态时，优先使用 fsops 技能。凡是任务涉及查看文件内容、按内容查找、列目录、批量替换、处理编码或换行，都应先加载本技能。
---

# fsops 文件操作

用 Bash 调用已安装的 `fsops` CLI，不要退回 Read/Grep/Glob 或 cat/grep/find/Select-String。

## 常用命令

- 读文件：`fsops call fs_read '{"path":"<路径>","start":1,"end":80}'`
- 多文件异构读取：`fsops call fs_read '{"reads":[{"path":"a.ts","start":1,"end":40},{"path":"b.ts","start":10,"end":50}]}'`
- 搜索内容：`fsops call fs_grep '{"pattern":"handle_","output":"snippets","limit":50}'`
- 找文件：`fsops call fs_glob '{"pattern":"src/**/*.ts","detail":true}'`
- 看元信息：`fsops call fs_stat '{"path":"README.md"}'`
- 改一处：`fsops call fs_edit '{"path":"x.ts","edits":[{"old":"console.log","new":"console.error"}]}'`
- 批量改：`fsops call fs_edit '{"files":[{"path":"a.ts","edits":[{"old":"a","new":"b"}]}]}'`
- 写新文件：`fsops call fs_write '{"path":"out.txt","content":"..."}'`
- 跑命令：`fsops call fs_exec '{"program":"cargo","args":["test"]}'`

## 规则

- 局部修改只用 fs_edit，不要整文件读回再 fs_write。
- 返回 E_NO_MATCH / E_AMBIGUOUS / E_STALE / E_LOCKED 时先按提示核对内容，不要原样重试。
- 输出被截断时使用返回的 next_offset 或 ranges 续读。

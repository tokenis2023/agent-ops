"""cc_delivery_bench 的纯函数自测：先写失败，再实现。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import cc_delivery_bench as cdb


class ParseResultTest(unittest.TestCase):
    def test_usage_totals(self):
        raw = json.dumps({
            "usage": {
                "input_tokens": 100,
                "cache_creation_input_tokens": 10,
                "cache_read_input_tokens": 50,
                "output_tokens": 5,
            },
            "num_turns": 3,
            "result": "OK",
            "session_id": "s-1",
            "permission_denials": [],
        })
        out = cdb.parse_result(raw)
        self.assertEqual(out["uncached_input"], 100)
        self.assertEqual(out["cache_creation"], 10)
        self.assertEqual(out["cache_read"], 50)
        self.assertEqual(out["total_input"], 160)
        self.assertEqual(out["output"], 5)
        self.assertEqual(out["num_turns"], 3)
        self.assertEqual(out["answer"], "OK")
        self.assertEqual(out["session_id"], "s-1")

    def test_missing_usage_raises(self):
        with self.assertRaises(cdb.HarnessError):
            cdb.parse_result("{}")


class ParseTranscriptTest(unittest.TestCase):
    def test_tool_use_and_result(self):
        lines = [
            json.dumps({"message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.ts"}},
            ]}}),
            json.dumps({"message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "boom"},
            ]}}),
            json.dumps({"type": "tools-used", "tools": ["Read"]}),
        ]
        calls = cdb.parse_transcript("\n".join(lines))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "Read")
        self.assertTrue(calls[0]["is_error"])

    def test_request_blob_is_not_counted_twice(self):
        duplicate = {"type": "tool_use", "id": "t2", "name": "Read", "input": {}}
        lines = [
            json.dumps({"parentUuid": "p", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.ts"}},
            ]}}),
            json.dumps({"type": "api-request-blob", "message": {"role": "assistant", "content": [duplicate]}}),
        ]
        calls = cdb.parse_transcript("\n".join(lines))
        self.assertEqual([c["id"] for c in calls], ["t1"])


class ClassifyToolTest(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(cdb.classify_tool("Read", {}), "native")
        self.assertEqual(cdb.classify_tool("mcp__fsops__fs_read", {}), "fsops_mcp")
        self.assertEqual(
            cdb.classify_tool("mcp__plugin_x_fsops__fs_read", {}), "fsops_mcp"
        )
        self.assertEqual(
            cdb.classify_tool("Bash", {"command": "fsops call fs_read '{}'"}), "fsops_cli"
        )
        self.assertEqual(
            cdb.classify_tool("Bash", {"command": "cat a.ts"}), "other"
        )
        self.assertEqual(
            cdb.classify_tool("Bash", {"command": "cd C:/Temp/fsops-cc-B-native-x/work && ls"}),
            "other",
        )
        self.assertEqual(
            cdb.classify_tool("Bash", {"command": '"C:/tools/fsops.exe" call fs_read \'{}\''}),
            "fsops_cli",
        )
        self.assertEqual(
            cdb.classify_tool("Skill", {"skill": "fsops-delivery-probe:fsops-files"}),
            "fsops_skill",
        )


class BuildProjectTest(unittest.TestCase):
    def test_skill(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("skill", run, Path("fsops.exe"))
            skill = Path(meta["config_dir"]) / "skills" / "fsops-files" / "SKILL.md"
            self.assertTrue(skill.exists())
            self.assertIn("fsops call fs_read", skill.read_text(encoding="utf-8"))

    def test_mcp_json_has_no_bom(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("mcp", run, Path("C:/tools/fsops.exe"))
            raw = Path(meta["mcp_config"]).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            cfg = json.loads(raw.decode("utf-8"))
            self.assertEqual(Path(cfg["mcpServers"]["fsops"]["command"]), Path("C:/tools/fsops.exe"))

    def test_plugin_copy_and_path(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("plugin", run, Path("C:/tools/fsops.exe"))
            plugin = Path(meta["plugin_root"])
            self.assertTrue((plugin / ".claude-plugin" / "plugin.json").exists())
            self.assertTrue((plugin / "skills" / "fsops-files" / "SKILL.md").exists())
            raw = (plugin / ".mcp.json").read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            cfg = json.loads(raw.decode("utf-8"))
            self.assertEqual(Path(cfg["mcpServers"]["fsops"]["command"]), Path("C:/tools/fsops.exe"))

    def test_hook_settings(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("hook", run, Path("fsops.exe"))
            cfg = json.loads((Path(meta["config_dir"]) / "settings.json").read_text(encoding="utf-8"))
            pre = cfg["hooks"]["PreToolUse"]
            self.assertEqual({e["matcher"] for e in pre}, {"Read", "Grep", "Glob"})

    def test_rule_appends_system_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("rule", run, Path("fsops.exe"))
            self.assertIn("优先使用 fsops", meta["append_system_prompt"])

    def test_rule_file_writes_project_claude_md(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("rule-file", run, Path("fsops.exe"))
            text = (run / "work" / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertIn("优先使用 fsops", text)
            self.assertIsNone(meta["append_system_prompt"])

    def test_rule_session_writes_session_hook(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("rule-session", run, Path("fsops.exe"))
            cfg = json.loads((Path(meta["config_dir"]) / "settings.json").read_text(encoding="utf-8"))
            command = cfg["hooks"]["SessionStart"][0]["hooks"][0]["command"]
            self.assertIn("inject_rule.py", command)
            self.assertIsNone(meta["append_system_prompt"])

    def test_rule_session_noskill_removes_plugin_skills(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("rule-session-noskill", run, Path("fsops.exe"), base="plugin")
            plugin = Path(meta["plugin_root"])
            self.assertFalse((plugin / "skills").exists())
            cfg = json.loads((Path(meta["config_dir"]) / "settings.json").read_text(encoding="utf-8"))
            self.assertIn("SessionStart", cfg["hooks"])


class CommandTest(unittest.TestCase):
    def test_native_flags(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("native", run, Path("fsops.exe"))
            argv = cdb.command_for("native", run, "hi", "m", meta)
            self.assertIn("--strict-mcp-config", argv)
            self.assertNotIn("--mcp-config", argv)

    def test_mcp_flags(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("mcp", run, Path("fsops.exe"))
            argv = cdb.command_for("mcp", run, "hi", "m", meta)
            self.assertIn("--mcp-config", argv)
            self.assertIn(meta["mcp_config"], argv)

    def test_plugin_flags(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            meta = cdb.build_project("plugin", run, Path("fsops.exe"))
            argv = cdb.command_for("plugin", run, "hi", "m", meta)
            self.assertIn("--plugin-dir", argv)
            self.assertIn(meta["plugin_root"], argv)


if __name__ == "__main__":
    unittest.main()

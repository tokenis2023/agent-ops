import fs from "node:fs";
import path from "node:path";
import process from "node:process";

const REPO = process.cwd();
const PLUGIN = path.join(REPO, "plugins", "fsops");
const FAILED = [];

function check(name, ok, detail = "") {
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : `  ${detail}`}`);
  if (!ok) FAILED.push(name);
}

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

const claude = readJson(path.join(PLUGIN, ".claude-plugin", "plugin.json"));
const codex = readJson(path.join(PLUGIN, "plugin.json"));
const pkg = readJson(path.join(REPO, "package.json"));
const mcpClaude = readJson(path.join(PLUGIN, ".mcp.json"));
const mcpCodex = readJson(path.join(PLUGIN, "mcp.json"));
const hooks = readJson(path.join(PLUGIN, "hooks", "hooks.json"));
const marketplaceClaude = readJson(path.join(REPO, ".claude-plugin", "marketplace.json"));
const marketplaceCodex = readJson(path.join(REPO, ".agents", "plugins", "marketplace.json"));

check("Claude 插件 manifest 名称正确", claude.name === "fsops", JSON.stringify(claude));
check("Codex 插件 manifest 名称正确", codex.name === "fsops", JSON.stringify(codex));
check(
  "三个 manifest 版本一致",
  claude.version === codex.version && codex.version === pkg.version,
  `${claude.version}/${codex.version}/${pkg.version}`,
);
check(
  "Claude 插件 MCP 注册 fsops mcp",
  mcpClaude?.mcpServers?.fsops?.command === "fsops" && mcpClaude.mcpServers.fsops.args?.[0] === "mcp",
  JSON.stringify(mcpClaude),
);
check(
  "Codex 插件 MCP 注册 fsops mcp",
  mcpCodex?.mcpServers?.fsops?.command === "fsops" && mcpCodex.mcpServers.fsops.args?.[0] === "mcp",
  JSON.stringify(mcpCodex),
);
const command = hooks?.hooks?.SessionStart?.[0]?.hooks?.[0]?.command || "";
check("SessionStart 调用 fsops hook session", command === "fsops hook session", command);
check(
  "Codex manifest 指向 hooks.json",
  codex?.extensions?.["com.openai"]?.hooks === "./hooks/hooks.json",
  JSON.stringify(codex?.extensions),
);
check(
  "Claude marketplace 指向插件",
  (marketplaceClaude.plugins || []).some(p => p.name === "fsops"),
  JSON.stringify(marketplaceClaude.plugins),
);
check(
  "Codex marketplace 指向插件",
  (marketplaceCodex.plugins || []).some(p => p.name === "fsops" && p.source?.path === "./plugins/fsops"),
  JSON.stringify(marketplaceCodex.plugins),
);
check("Codex 插件不含 skill", !fs.existsSync(path.join(PLUGIN, "skills")));

if (FAILED.length) {
  console.error(`\n${FAILED.length} 项失败`);
  process.exit(1);
}
console.log("\n全部通过");

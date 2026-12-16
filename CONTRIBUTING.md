# Contributing to `labmem-agent-tools`

感谢为团队 Agent 工具仓贡献脚本、MCP Server 或 Skills。提交新工具或更新前，请遵循以下规范：

## 1. 目录放置约定

- `tools/<tool-name>/`：独立工具、CLI 增强包或针对上游项目的补丁/Overlay（如 `tools/agx-windows-kit/`）。若包含上游补丁，请明确标注上游仓库链接、许可证及基准 commit SHA。
- `mcp/<server-name>/`：本地 MCP Server，需附带 `README.md` 与冒烟测试（如 `test_smoke.py`），并将本机路径参数化为环境变量或 CLI 参数。
- `skills/<skill-name>/`：遵循 Agent Skill 目录结构（`SKILL.md` / `README.md`、`scripts/`、`references/`）。
- `scripts/`：不隶属于单一 MCP/Skill 的轻量跨项目自动化脚本，同步更新 `scripts/README.md` 索引。

## 2. 路径与配置去敏规范

- 禁止硬编码个人盘符路径（如 `D:\...`、`E:\...`、`C:\Users\<username>\...`）或固定内网地址；请改用环境变量（如 `PHOTOSHOP_EXE`、`MERCH_PREP_DIR`、`CSP_ROOT`）、`Path.home()` 或相对路径。
- 禁止在任何文件、注释、日志样例或测试夹具中写入真实 Token、Cookie、邮箱、飞书 ID 或私钥。

## 3. 提交前必检清单

1. **敏感词与路径扫描**：
   ```powershell
   rg -n -i "gmail\.com|feishu|ou_[0-9a-f]{10}|oc_[0-9a-f]{10}|AQ\.[A-Za-z0-9_-]{8}|gho_|ghp_|sk-[A-Za-z0-9]{10}|BEGIN (RSA|OPENSSH|PRIVATE) KEY" .
   ```
2. **语法与测试检查**：
   - Python：`python -X utf8 -B -m py_compile <changed_files.py>` 并运行相关单元测试。
   - Node / JS：`node --check <changed_files.mjs>`。
   - 若修改 `tools/agx-windows-kit/` 补丁或 overlay，需在干净上游基线上验证 `git apply --check` 及相关单测通过。

# LabMem Agent Tools (`labmem-agent-tools`)

未来ガジェット研究所 / ZhuoSKADI 团队的自制 Agent 工具、本地 MCP Server、自动化 Skills 与工作流脚手架汇总仓。

## 目录结构

| 目录 | 用途 | 当前包含 |
| --- | --- | --- |
| `tools/` | 独立 CLI / 网关补丁与平台增强工具包 | [`tools/agx-windows-kit/`](tools/agx-windows-kit/README.md)（基于上游 `xsser/agx` 的 Windows 补丁集）、[`tools/labmem-print-ops/`](tools/labmem-print-ops/README.md)（三机 3D 打印排单与状态同步看板、多材料耗材库、Bambu 遥测采集桥、RBAC 工单、飞书联动与 OpenClaw `/print` 扩展；独立仓见 [`34fdsf232sa/labmem-print-ops`](https://github.com/34fdsf232sa/labmem-print-ops)） |
| `mcp/` | 本地 stdio MCP Server | [`mcp/photoshop-mcp/`](mcp/photoshop-mcp/README.md)（Photoshop 2025 COM 自动化）、[`mcp/merch-tools-mcp/`](mcp/merch-tools-mcp/README.md)（周边刀版、配色导出、印前检飞与素材检索） |
| `skills/` | 可复用 Agent Skills 与配套脚本 | [`skills/labmem-print-ops/SKILL.md`](skills/labmem-print-ops/SKILL.md)（3D 打印排程与飞书联动运维 Skill）、[`skills/colab-auto-build/`](skills/colab-auto-build/SKILL.md)（Colab CDP 远程编译/GPU 构建流）、[`skills/product-render-and-print/`](skills/product-render-and-print/README.md)（STEP → GLB / Blender 渲染 / 切片自动化） |
| `scripts/` | 跨项目通用 Agent 运维与辅助脚本 | [`scripts/README.md`](scripts/README.md) |

## 快速开始

### 1. 应用 AGX Windows 增强补丁集

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File tools/agx-windows-kit/apply-patch.ps1 -Test -Build
```

详细说明、上游归属与补丁清单请见 [`tools/agx-windows-kit/README.md`](tools/agx-windows-kit/README.md)。

### 2. 配置本地 MCP Server

- **Photoshop 2025 MCP**：参见 [`mcp/photoshop-mcp/README.md`](mcp/photoshop-mcp/README.md)，可通过环境变量 `PHOTOSHOP_EXE` 指定 Photoshop 可执行文件路径。
- **周边制作辅助 MCP**：参见 [`mcp/merch-tools-mcp/README.md`](mcp/merch-tools-mcp/README.md)，可通过环境变量 `MERCH_PREP_DIR` 与 `CSP_ROOT` 指定本地素材与 Clip Studio Paint 目录。

### 3. 安装或复用 Agent Skills

将 `skills/<skill-name>` 复制或软链接到对应 Agent 的 skills 目录（如 `~/.agents/skills/`）即可使用。

## 上游归属与开源协议

- 本仓库整体采用 [MIT License](LICENSE)。
- `tools/agx-windows-kit/` 基于并致谢上游项目 [`xsser/agx`](https://github.com/xsser/agx)（MIT License，基准提交 `cf9a046`）。

## 公开仓库安全守则

本仓库为 **Public** 仓库，严禁提交任何敏感凭据或私人环境配置，包括但不限于：

- Cookie、API Key、OAuth / Bearer Token（如 `cookie.txt`、`gateway.env`、`self-secret`、`gho_` 等）
- 个人账号邮箱、飞书 `open_id` / `chat_id`、私有内网 IP
- `team.json` 等团队私有运营映射或 `*.local.*` 实测验证文件
- 已打包的二进制产物（如 `bin/agx`、`bin/agx.sh`）

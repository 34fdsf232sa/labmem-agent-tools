# AGX Windows & Swarm-Speed Kit (`agx-windows-kit`)

基于上游项目 [`xsser/agx`](https://github.com/xsser/agx)（MIT License，基准提交 `cf9a046`）的 Windows 稳定性、长对话工具调度、流式有界内存与后台守护增强套件。

## 核心增强内容

- **本地工具调用额度策略（`overlay/src/tool_policy.py`）**：跨 OpenAI Chat、Responses、Anthropic 与 Vertex/Gemini 统一统计显式客户端工具调用历史（上限 150 次），防止模型误判内部网页工具配额或无限重放。
- **网关并发限流、端口锁定与流式恢复**：全局生成并发与滑窗 RPM 准入控制（`max_concurrency=4`、`rpm=12`）、固定端口锁定、`150s` 无实际进展超时熔断与独立网页错误回复自动纠偏。
- **长历史聚焦与并行批次优化**：
  - `_focus_long_history` 将当前任务与最近工具结果置于超长历史前段；
  - 重复大型工具输出去重时保留**最新一次**完整正文，防止关键文件内容被折叠在后段；
  - 统一 `build_tool_protocol_directive` 的单轮最多 4 路只读工具并行提示与 Anthropic/Vertex 协议对齐。
- **解析加速与有界流内存**：
  - `GraphQLArrayStreamParser` 改为预编译正则分段扫描；
  - `GraphQLSummaryAccumulator` 增量折叠流式响应快照，将 HTTP/WebChannel 流预览缓冲封顶在 8192 字符，避免长对话累积原始帧导致内存膨胀；
  - `estimate_tokens` 改为 $O(1)$ 额外内存区间扫描，请求处理器编译提示词后立即释放原始 JSON 请求体引用。
- **Windows 后台守护与登录辅助（`windows/`）**：
  - `windows_autostart.py` 单实例 WMI 无窗口守护监控（每 10 秒探活 `/healthz` 并指数退避拉起）；
  - `start-agx.cmd` / `stop-agx.cmd` / `login-agx.cmd` / `login-normal-chrome.ps1` 一键登录与启停脚本。

## 目录结构

- `patches/agx-labmem.patch`：相对 `xsser/agx@cf9a046` 的源码补丁（含 `src/`、`scripts/pack.py` 与既有测试适配）。
- `overlay/`：新增模块 `src/tool_policy.py` 及 13 个配套单元测试文件。
- `windows/`：Windows 启动、停止、Chrome 登录与后台自动恢复监控脚本。
- `verify/`：本地工具往返与连续对话验证脚本（需配合本机网关与 Magpie 使用）。
- `apply-patch.ps1`：一键拉取上游、检出基线、打补丁并可选运行测试与打包的脚本。

## 快速使用

```powershell
# 克隆上游基线 cf9a046、应用补丁、运行全套单测并构建 standalone agx
pwsh -NoProfile -ExecutionPolicy Bypass -File tools/agx-windows-kit/apply-patch.ps1 -Test -Build
```

若已有本地上游目录：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File tools/agx-windows-kit/apply-patch.ps1 -TargetDir C:\path\to\agx -Test
```

> 上游版权声明与 MIT 许可证见 [`xsser/agx`](https://github.com/xsser/agx/blob/main/LICENSE)。本补丁包同样以 MIT License 分发。

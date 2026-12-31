---
name: labmem-print-ops
description: Operate the LabMem 3-printer dispatch queue (P1S, H2S, A1), MATRIX // VOID HUD workbench, unlocked multi-material Filament Vault, Bambu Studio / Sentinel spaghetti telemetry, RBAC work orders, and Feishu CardKit 2.0 / mobile doc / /print group commands.
---

# LabMem Print Ops Skill

Manage the workshop 3D printing fleet (`P1S`, `H2S`, `A1`), unlocked dynamic filament assignments, multi-material spools vault, plate-swap confirmations, rework QA tracking, and RBAC work orders.

## Architecture & Least-Privilege Policy

- **Backend & HUD**: `tools/labmem-print-ops/server.py` (HTTP + Gzip/ETag + SSE delta on `http://127.0.0.1:18792` or reverse-proxied HTTPS), `tools/labmem-print-ops/print_ops.py` CLI, and the zero-dependency `MATRIX // VOID` / `PAPER` modular ES2022 HUD under `tools/labmem-print-ops/web/`.
- **Remote CLI Forwarding**: Setting `remote_api_url` and `api_token` in `<CONFIG_PATH>` forwards `print_ops.py` commands over HTTPS to a cloud single-source-of-truth deployment.
- **Private Config**: Keep credentials and fleet mappings in an untracked `<CONFIG_PATH>` outside the repository (based on `tools/labmem-print-ops/config.example.json`, `chmod 600` on Linux).
- **Telemetry & Spaghetti Bridge**: `tools/labmem-print-ops/collectors/bambu_bridge.py` combines the read-only C++ `bambu_fleet_collector` (via Bambu Studio's networking SDK) and optional local Sentinel read-only HTTP `/status` + `detection_records.jsonl`. Keep `bambu_status_path` empty in collector mode to prevent stale snapshot stomping.
- **Feishu Bot-Only Auth**:
  - `tools/labmem-print-ops/feishu_live_card.py`: Pinned CardKit 2.0 live dashboard sync.
  - `tools/labmem-print-ops/feishu_mobile.py`: Mobile-friendly Feishu cloud doc dashboard sync.
  - `tools/labmem-print-ops/print_ops.py feishu sync-menu`: Syncs Feishu group submenu entries (`?tab=01..05`).
  - `tools/labmem-print-ops/openclaw-extension/`: Configurable OpenClaw extension for `/print` slash commands and CardKit 2.0 interactive callbacks (`labmem-print-ops:*`). Configure paths and `groupChatId` via plugin config or `LABMEM_PRINT_OPS_*` environment variables. Do NOT request or authorize broad user OAuth (`lark-cli --as user --domain all`).

## Unlocked Multi-Material Policy

- Filaments are **not** locked to specific printers.
- Captain, Mechanical Lead, and Mechanical members can dynamically switch any printer's loaded material (`POST /api/printers/<id>/filament` or `/print set-filament <printer> <material>`), or sync live from Bambu Studio AMS / `vt_tray` telemetry.
- Queue jobs with a different `material_type` trigger a non-blocking `material_mismatch_warning` (`需换料`), never a hard failure.

## RBAC Matrix

- `admin`: Manage members/roles, dispatch, filaments, outcomes, work orders.
- `captain`, `mech_lead`, `mech`: Dispatch queue CRUD/reorder/start/import, set active printer filament, manage Filament Vault spools, send work orders to anyone, broadcast Feishu cards.
- `keeper` (换盘员 / 打印机守护者): Read-only on dispatch & filament config (`403` on mutations); allowed to confirm plate swap (`CLEAR`), report `succeeded` / `rework_required`, and send work orders **strictly** to active `captain` / `mech_lead` members.
- `viewer`: Strictly read-only.

## Quick Commands

```powershell
python tools/labmem-print-ops/print_ops.py --config <CONFIG_PATH> --json fleet status
python tools/labmem-print-ops/print_ops.py --config <CONFIG_PATH> --json printer set-filament P1S --material PETG-HF --actor-feishu-id <ACTOR_ID>
python tools/labmem-print-ops/print_ops.py --config <CONFIG_PATH> feishu sync-menu
```

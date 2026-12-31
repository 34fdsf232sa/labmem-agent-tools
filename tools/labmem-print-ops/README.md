# 初音重工 · 3D 列印排程與狀態監控 (`labmem-print-ops`)

純 Python 3 標準庫 + 模組化原生 ES2022 `MATRIX // VOID` HUD 工作台 + MSVC C++17 唯讀採集器實現的實驗室三機 3D 列印排程、動態多材料耗材庫、熱床換盤確認、炒麵告警工單、Bambu Studio 遙測同步、Feishu CardKit 2.0 置頂看板／手機版文件與群聊二級菜單聯動系統。

## 特性概覽

- **零第三方後端／前端依賴與零建置步驟**：後端僅使用 Python 3 標準庫；前端 `web/` 為模組化原生 ES Modules（`web/js/`）＋ `MATRIX // VOID` / `PAPER` 雙主題 0px 直角高對比 HUD（桌機 `01`–`07` 七模組 Bento 網格＋行動端 `?tab=01..05` 像素編號 `IndexedDock`）。
- **三機台自由配料（耗材與機台解耦）**：
  - 標準硬體 ID 為 **`P1S`**、**`H2S`**、**`A1`**，並自動相容歸一舊別名 `p1s-abs` / `h2s-petg` / `a1-petg`。
  - 支援 `ABS`、`PETG`、`PETG-HF`、`PLA`、`PLA-CF`、`PETG-CF`、`PA-CF`、`TPU 95A`、`ASA` 及自訂材料；無 RFID 外掛料盤（`vt_tray`）不會誤報 `0%` 餘量，且重複的 `tray_sub_brands` 自動去重。
- **高效能、安全與零輪詢 SSE Delta**：
  - 內建隊內口令登入（`HttpOnly; SameSite=Lax; Secure` HMAC-SHA256 簽名 Cookie）＋ Bearer / `X-LabMem-Token` API 認證＋ IP 登入錯誤限流（10 次 / 300 秒回 `429`）；未登入時 `/api/health` 自動隱藏 `db_path`。
  - 支援 Gzip 壓縮、靜態資源與 `/api/bootstrap` 弱 `ETag` / `304 Not Modified`、`HEAD /` 與 `HEAD /api/health`。
  - SSE `state_update` 事件夾帶單調遞增 `rev` 與精簡 `printers` delta 快照；前端分片訂閱直接合併即時遙測，不觸發全量重抓，也不中斷排程佇列搜尋輸入與捲動位置。
- **單調時間戳遙測防護 (`collectors/`)**：
  - `bambu_fleet_collector.cpp` 為嚴格唯讀的多機遙測採集器（不暴露任何控制指令），支援多機訂閱、AMS/外掛料盤解析與增量 MQTT 輸出。
  - `bambu_bridge.py` 在 `collector` 模式下不再混讀過期 `bambu_status.json`，搭配資料庫單調時間戳防護與 30 秒內相同讀數去重，防止歷史溫度曲線被舊快照污染。
  - 支援將 Sentinel 連續異常自動去重上報為 `critical` 級別的 `printer_fault` 協同工單。
- **SQLite WAL 持久化與冪等扣料**：完工（`succeeded`）自動冪等扣料並寫入消耗紀錄；返工（`rework_required`）校驗 9 種原因枚舉並通知隊長／機械組長；嚴禁同盤混排 `heavy` 與 `sentry`。
- **嚴格 RBAC 權限矩陣**：支援 `admin`、`captain`、`mech_lead`、`mech`、`keeper`、`viewer` 六種角色，保護最後 1 位活躍 `admin`；`keeper` 僅可確認換盤清檯、上報結果並向隊長／機械組長發起工單。
- **飛書生態聯動**：
  - `feishu_live_card.py`：定時更新置頂 CardKit 2.0 即時看板並提供回報／開盤／換盤回調按鈕。
  - `feishu_mobile.py`：同步飛書群聊專屬行動版雲文件看板。
  - `print_ops.py feishu sync-menu`：一鍵同步飛書群聊二級菜單（`?tab=01..05`）。
  - `print_ops.py` 支援透過 `remote_api_url` + `api_token` 將 OpenClaw CLI 指令遠端轉發至公網 HTTPS 控制台。
  - `openclaw-extension/`：OpenClaw 飛書群聊 `/print` 指令與 CardKit 2.0 按鈕回調插件（脫敏可配置版，支援環境變數 `LABMEM_PRINT_OPS_*` 或插件設定注入）。

## 目錄結構

```text
tools/labmem-print-ops/
├── print_ops_lib/
│   ├── __init__.py               # 例外定義與 UTC 時間工具
│   ├── db.py                     # 配置載入、SQLite WAL 儲存、單調時間戳遙測防護與清單匯入
│   ├── rbac.py                   # 6 角色 RBAC 策略與 Keeper 約束
│   ├── telemetry.py              # Bambu AMS/vt_tray 解析、Sentinel 輪詢與 demo-tick
│   └── feishu_cards.py           # CardKit 2.0 與群聊菜單生成／推送
├── collectors/
│   ├── bambu_fleet_collector.cpp # MSVC 唯讀多機 Bambu Studio MQTT 採集器
│   ├── build_collector.cmd       # 建置腳本（預設輸出至倉外目錄）
│   └── bambu_bridge.py           # Collector + Sentinel + 炒麵記錄聯動與 HTTPS 推送橋
├── feishu_live_card.py           # 置頂飛書 CardKit 2.0 即時看板同步程序
├── feishu_mobile.py              # 飛書行動版雲文件看板同步程序
├── print_ops.py                  # 統一 CLI 入口（支援 --json 與 remote_api_url 遠端轉發）
├── server.py                     # ThreadingHTTPServer + Auth + Gzip/ETag + SSE Delta
├── config.example.json           # 脫敏示例配置
├── web/                          # MATRIX // VOID 0px 直角 HUD Bento 模組化前端
│   ├── index.html
│   ├── styles.css
│   └── js/
│       ├── main.js               # 入口、事件委派、快捷鍵與分片訂閱
│       ├── store.js              # 訂閱制 Store 與 SSE delta 局部合併
│       ├── api.js                # ETag 感知 API 與退避重連 SSE 客戶端
│       ├── format.js             # 5×7 點陣字型、狀態塊與純格式化工具
│       └── components/
│           ├── hud_chrome.js     # 頂欄、心跳刻度條、IndexedDock/Rail 與底欄
│           ├── module_printers.js# 01 機台實時狀態
│           ├── module_queue.js   # 02 排程佇列（含穩定搜尋框與車型篩選）
│           ├── module_metrics.js # 03 點陣 KPI / 04 良品矩陣 / 05 熱控條 / 07 耗材庫
│           ├── module_bottom.js  # 06 互動式溫度曲線、工單、RBAC 與消耗紀錄
│           └── modals.js         # 結構化任務詳情與各類操作彈窗
├── openclaw-extension/           # OpenClaw 飛書 /print 指令與 CardKit 2.0 回調插件（脫敏版）
│   ├── openclaw.plugin.json      # 插件宣告與設定 Schema
│   ├── package.json              # ES Module 套件與測試腳本
│   ├── index.js                  # 回調與 /print 指令註冊入口
│   ├── logic.js                  # 指令解析、回覆格式化與 CLI 呼叫（無硬編碼私密值）
│   └── index.test.mjs            # Node 內建單元測試
└── tests/
    ├── test_print_ops.py         # 單元、RBAC、遙測防護、Auth/ETag/SSE 與遠端 CLI 測試
    └── test_feishu_progress.py   # 多機增量與飛書雙看板進度同步測試
```

## 快速啟動與測試

```powershell
# 1. 執行全套後端、Bridge、飛書同步與 HTTP/SSE 測試
python -m unittest discover -s tools/labmem-print-ops/tests -v
node --test tools/labmem-print-ops/openclaw-extension/index.test.mjs

# 2. 啟動控制台服務（預設 127.0.0.1:18792）
python tools/labmem-print-ops/print_ops.py --config config.local.json serve --host 127.0.0.1 --port 18792

# 3. 預覽或同步飛書群聊二級菜單（?tab=01..05）
python tools/labmem-print-ops/print_ops.py --config config.local.json feishu sync-menu
python tools/labmem-print-ops/print_ops.py --config config.local.json feishu sync-menu --apply

# 4. （可選）編譯唯讀 Bambu 遙測採集器並推送至雲端 HTTPS 控制台
cmd /c tools\labmem-print-ops\collectors\build_collector.cmd "%LOCALAPPDATA%\labmem-print-ops\bambu_fleet_collector.exe"
python tools/labmem-print-ops/collectors/bambu_bridge.py --config config.local.json --collector-exe "%LOCALAPPDATA%\labmem-print-ops\bambu_fleet_collector.exe" --server-url "https://print.example.com/print"
```

## 雲端單一資料來源部署建議

1. **雲端 Linux 伺服器**：在 `config.json` 設定 `auth.enabled: true`、`passcode`、`api_token`、`session_secret`（檔案權限 `chmod 600`），透過 `systemd` 執行 `server.py`、`feishu_live_card.py --watch` 與 `feishu_mobile.py --watch`，並以 Nginx 反向代理掛載至 HTTPS 子路徑（如 `https://print.example.com/print/`，並對 `/print/api/stream` 關閉 `proxy_buffering`）。
2. **本機 Windows 工作站**：在 `config.local.json` 設定 `remote_api_url`、`dashboard_url` 與相同的 `api_token`，並將 `bambu_status_path` 留空，只運行 `bambu_bridge.py` 單向推送即時遙測。

## 公開倉庫安全約定

請勿在任何已追蹤檔案（程式碼、測試、示例配置、README）中寫入真實飛書 `open_id` / `chat_id`、訪問口令、API Token、個人信箱、私有內網或公網伺服器 IP、本機絕對路徑、印表機序號或任何編譯二進位（`*.exe` / `*.db`）。

"""Refresh the Feishu group-only mobile view from the local print dashboard."""

import argparse
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from print_ops_lib import PrintOpsError
from print_ops_lib.db import load_config
from print_ops_lib.feishu_cards import _feishu_request, _fetch_tenant_token


API = "https://open.feishu.cn/open-apis"
REFRESH_SECONDS = 60
SECTIONS = ("機台狀態", "列印排程", "耗材庫存", "工單與警示", "稽核紀錄")
STATUS = {
    "IDLE": "待命", "OFFLINE": "離線", "PRINTING": "列印中", "PAUSED": "暫停",
    "FAILED": "故障", "MAINTENANCE": "維護", "WAIT_PLATE_SWAP": "待換盤",
    "QUEUED": "排隊中", "OPEN": "待處理", "ACKNOWLEDGED": "已確認",
    "IN_PROGRESS": "處理中", "BLOCKED": "受阻", "READY": "就緒",
    "RUNNING": "列印中", "PREPARE": "準備中", "PAUSE": "暫停",
    "FINISH": "已完成", "FINISHED": "已完成",
}


def status(value):
    code = str(value or "").upper()
    return STATUS.get(code, code or "未知")


def elements(content, **style):
    run = {"content": content}
    if style:
        run["text_element_style"] = style
    return [{"text_run": run}]


def timestamp(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def minutes_text(minutes):
    hours, remainder = divmod(max(0, int(minutes)), 60)
    return f"{hours} 小時 {remainder:02d} 分" if hours else f"{remainder} 分"


def live_print(printer, core, now):
    """Use each printer's sample time, never the fleet file's write time."""
    if (printer["printer_id"] == "P1S" and core.get("connected")
            and not core.get("stale") and core.get("print")):
        return core["print"]
    telemetry = printer.get("telemetry") or {}
    updated = timestamp(telemetry.get("updated_at"))
    if (telemetry.get("available") and updated
            and -30 <= (now - updated).total_seconds() <= 180):
        return telemetry
    return {}


def plate_key(name):
    """Studio may omit the sliced file suffix when reporting its subtask."""
    name = str(name or "").strip().replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return name.removesuffix(".3mf").removesuffix(".gcode").removesuffix("_sliced")


def progress_percent(telemetry):
    value = telemetry.get("progress_pct", telemetry.get("mc_percent"))
    return max(0, min(100, int(value))) if isinstance(value, (int, float)) else None


def job_status(job, printers, core, now):
    """Show telemetry for a matching active job without changing its QA state."""
    label = status(job["status"])
    if job["status"] != "printing":
        return label
    printer = next((p for p in printers if p["printer_id"] == job["printer_id"]
                    and p.get("active_job_id") == job["job_id"]), None)
    if not printer:
        return label
    telemetry = live_print(printer, core, now)
    plate = plate_key(telemetry.get("subtask_name") or telemetry.get("gcode_file"))
    if not plate or plate != plate_key(job.get("plate_name")):
        return label
    state = str(telemetry.get("gcode_state") or "").upper()
    if state in {"FINISH", "FINISHED"}:
        label = "待驗收"
    elif state in {"PRINTING", "RUNNING", "PAUSE", "PAUSED", "PREPARE", "FAILED"}:
        label = status(state)
    else:
        return label
    percent = progress_percent(telemetry)
    return f"{percent}% · {label}" if percent is not None else label


def printer_cells(printers, core, now):
    cells = [elements(label, bold=True, background_color=5)
             for label in ("機台／狀態", "列印盤", "進度／時間")]
    for printer in sorted(printers, key=lambda item: ("P1S", "H2S", "A1").index(item["printer_id"])
                          if item["printer_id"] in {"P1S", "H2S", "A1"} else 3):
        name = printer["printer_id"]
        telemetry = live_print(printer, core, now)
        fresh = bool(telemetry)
        job = printer.get("active_job") or {}
        state = str((telemetry.get("gcode_state") or printer["state"]) if fresh else "").upper()
        activity = state in {"RUNNING", "PRINTING", "PREPARE", "PAUSE", "PAUSED", "FINISH", "FINISHED"}
        color = 4 if state in {"RUNNING", "PRINTING"} else 2 if state in {"PAUSE", "PAUSED", "FAILED"} else 7
        cells.append(elements(name, bold=True) + elements("\n" + (status(state) if fresh else "無即時資料"),
                                                           text_color=color))
        plate = (telemetry.get("subtask_name") or telemetry.get("gcode_file")) if activity else None
        plate = plate or (job.get("plate_name") if activity or not fresh else None)
        material = printer.get("active_material") or "耗材未設定"
        cells.append(elements((plate or ("未回報盤名" if activity else "—"))[:240], bold=bool(plate))
                     + elements("\n" + material))
        if not activity:
            cells.append(elements("—"))
            continue
        percentage = progress_percent(telemetry)
        remaining = telemetry.get("remaining_min", telemetry.get("mc_remaining_time"))
        display = []
        if percentage is not None:
            segments, fraction = divmod(round(percentage * 0.8), 8)
            filled = "█" * segments + ("▏▎▍▌▋▊▉"[fraction - 1] if fraction else "")
            display = elements(filled, text_color=4) if filled else []
            if len(filled) < 10:
                display += elements("░" * (10 - len(filled)), text_color=7)
            display += elements(f" {percentage}%", bold=True)
        else:
            display = elements("未回報進度")
        layer, total = telemetry.get("layer_num"), telemetry.get("total_layer_num")
        if isinstance(layer, int) and isinstance(total, int) and total > 0 and 0 <= layer <= total:
            display += elements(f"\n{layer}/{total} 層")
        elapsed = telemetry.get("elapsed_min")
        if isinstance(elapsed, (int, float)):
            display += elements("\n已列印 " + minutes_text(elapsed))
        elif state not in {"FINISH", "FINISHED"} and plate and plate_key(plate) == plate_key(job.get("plate_name")):
            start = timestamp(job.get("started_at"))
            if start and start <= now:
                display += elements("\n開工至今 " + minutes_text((now - start).total_seconds() / 60))
        if isinstance(remaining, (int, float)) and state not in {"FINISH", "FINISHED"}:
            display += elements("\n剩餘 " + minutes_text(remaining))
            if state in {"RUNNING", "PRINTING", "PREPARE"}:
                finish = now + timedelta(minutes=max(0, remaining))
                display += elements(f"\n預計完成 {finish:%m/%d %H:%M}")
        cells.append(display)
    return cells


def create_table(cells):
    table = {"block_id": "fleet_table", "block_type": 31,
             "table": {"property": {"row_size": len(cells) // 3, "column_size": 3,
                                    "column_width": [84, 150, 150], "header_row": True}},
             "children": []}
    descendants = [table]
    for index, rich_text in enumerate(cells):
        cell = f"fleet_cell_{index}"
        paragraph = f"fleet_text_{index}"
        table["children"].append(cell)
        descendants.extend([
            {"block_id": cell, "block_type": 32, "table_cell": {}, "children": [paragraph]},
            {"block_id": paragraph, "block_type": 2, "text": {"elements": rich_text}},
        ])
    return {"index": 2, "children_id": [table["block_id"]], "descendants": descendants}


def lists(data, core=None, now=None):
    now = now or datetime.now().astimezone()
    jobs = [f"{job['job_id']}｜{job['printer_id']}｜{job_status(job, data['printers'], core or {}, now)}｜{job['title']}"
            for job in data["jobs"] if job["status"] not in {"succeeded", "cancelled"}]
    spools = [f"{item['spool_id']}｜{item['material_type']}｜剩餘 {item['remaining_grams']:.0f} g"
              for item in data["spools"]]
    tickets = [f"{item['ticket_id']}｜{status(item['status'])}｜{item['title']}"
               for item in data["work_orders"] if item["status"] != "resolved"]
    ledger = [f"{item.get('created_at', '')}｜{item['spool_id']}｜{item['delta_grams']:+.0f} g"
              for item in data["recent_ledger"]]
    return (
        ([], "換盤確認用 /print swap P1S。無即時資料表示機台尚未回報或資料已過期。"),
        (jobs or ["目前沒有待處理的列印工作。"],
         "查詢用 /print queue。完工用 /print pass <工作編號> [克重]，返工用 /print rework <工作編號>。"),
        (spools or ["目前沒有料盤紀錄。"],
         "查詢用 /print filament。切換機台耗材用 /print set-filament <機台> <耗材>。"),
        (tickets or ["目前沒有未結工單。"], "建立工單用 /print ticket <標題>。"),
        (ledger or ["目前沒有耗材異動。"], "此處顯示近期耗材異動摘要，完整稽核紀錄可在桌面控制台查閱。"),
    )


def sync(config, doc, configure_menu):
    base = str(config.get("internal_api_url") or config["dashboard_url"]).rstrip("/")
    api_token = str(config.get("api_token") or (config.get("auth") or {}).get("api_token") or "").strip()
    api_headers = {"Authorization": f"Bearer {api_token}"} if api_token else None
    data = _feishu_request("GET", base + "/api/bootstrap", headers=api_headers)["data"]
    core = {}
    if config.get("sentinel_core_url"):
        try:
            core = _feishu_request("GET", config["sentinel_core_url"].rstrip("/") + "/status", timeout=3)
        except PrintOpsError:
            pass
    now = datetime.now().astimezone()
    intro = (f"更新時間 {now:%Y-%m-%d %H:%M %z}。看板每分鐘同步。\n"
             "請在研究所群組向 Amadeus 輸入下方 /print 指令。修改操作依你的飛書身分及角色授權。")
    bodies = ["\n".join([*(str(row)[:220] for row in rows[:20]), hint])
              for rows, hint in lists(data, core, now)]
    fleet = printer_cells(data["printers"], core, now)
    headers = {"Authorization": "Bearer " + _fetch_tenant_token(config)}
    doc_base = f"{API}/docx/v1/documents/{doc}/blocks"
    children_url = f"{doc_base}/{doc}/children"
    root_blocks = _feishu_request("GET", children_url, headers=headers)["data"]["items"]
    tables = [block for block in root_blocks if block["block_type"] == 31]
    children = [block for block in root_blocks if block["block_type"] != 31]
    if not children:
        blocks = [{"block_type": 2, "text": {"elements": elements(intro)}}]
        for title, body in zip(SECTIONS, bodies):
            blocks.extend([
                {"block_type": 3, "heading1": {"elements": elements(title)}},
                {"block_type": 2, "text": {"elements": elements(body)}},
            ])
        children = _feishu_request("POST", children_url, {"children": blocks}, headers)["data"]["children"]
    expected_types = [2] + [3, 2] * len(SECTIONS)
    if [child["block_type"] for child in children] != expected_types or len(tables) > 1:
        raise RuntimeError("Mobile document layout changed")
    requests = [{"block_id": child["block_id"], "update_text_elements": {"elements": elements(body)}}
                for child, body in zip(children[::2], [intro, *bodies])]
    if tables:
        blocks = _feishu_request("GET", doc_base + "?page_size=100", headers=headers)["data"]
        by_id = {block["block_id"]: block for block in blocks["items"]}
        cell_ids = tables[0]["table"]["cells"]
        if len(cell_ids) != len(fleet):
            raise RuntimeError("Mobile printer table size changed")
        for cell_id, rich_text in zip(cell_ids, fleet):
            paragraph = by_id[cell_id]["children"][0]
            requests.append({"block_id": paragraph, "update_text_elements": {"elements": rich_text}})
    else:
        _feishu_request("POST", f"{doc_base}/{doc}/descendant", create_table(fleet), headers)
    _feishu_request("PATCH", f"{doc_base}/batch_update", {"requests": requests}, headers)
    if configure_menu:
        update_menu(config, doc, children[1::2], headers)
    return len(children) + 1


def update_menu(config, doc, headings, headers):
    meta = _feishu_request("POST", API + "/drive/v1/metas/batch_query",
                           {"request_docs": [{"doc_token": doc, "doc_type": "docx"}], "with_url": True},
                           headers)["data"]["metas"][0]["url"]
    if urlsplit(meta).scheme != "https" or not urlsplit(meta).hostname.endswith(".feishu.cn"):
        raise RuntimeError("Feishu did not return a document URL")
    group = quote(config["group_chat_id"], safe="")
    root = f"{API}/im/v1/chats/{group}"
    existing = _feishu_request("GET", root + "/menu_tree", headers=headers)["data"]["menu_tree"]
    menu = next(item for item in existing["chat_menu_top_levels"]
                if item["chat_menu_item"]["name"] in {"3D打印管理", "3D 列印管理"})
    if len(menu["children"]) != len(SECTIONS):
        raise RuntimeError("Print menu layout changed")
    for index, (child, name, heading) in enumerate(zip(menu["children"], SECTIONS, headings), 1):
        mobile = f"{meta}#{heading['block_id']}"
        desktop = f"{config['dashboard_url'].rstrip('/')}/?tab={index:02d}"
        label = f"{index:02d} {name}"
        item = {"name": label, "i18n_names": {"zh_cn": label, "en_us": label},
                "redirect_link": {"common_url": mobile, "android_url": mobile, "ios_url": mobile,
                                  "pc_url": desktop, "web_url": mobile}}
        _feishu_request("PATCH", f"{root}/menu_items/{child['chat_menu_second_level_id']}",
                        {"update_fields": ["NAME", "I18N_NAME", "REDIRECT_LINK"], "chat_menu_item": item},
                        headers)
    label = "3D 列印管理"
    item = {"name": label, "i18n_names": {"zh_cn": label, "en_us": label}}
    _feishu_request("PATCH", f"{root}/menu_items/{menu['chat_menu_top_level_id']}",
                    {"update_fields": ["NAME", "I18N_NAME"], "chat_menu_item": item}, headers)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--document-id", required=True)
    parser.add_argument("--configure-menu", action="store_true")
    parser.add_argument("--watch", action="store_true", help="Refresh every minute")
    args = parser.parse_args()
    if args.watch and args.configure_menu:
        parser.error("--configure-menu is a one-time operation")
    log_file = None
    if args.watch:
        log_dir = Path(args.config).resolve().parent / "logs"
        log_dir.mkdir(exist_ok=True)
        log_file = log_dir / "feishu-mobile.log"
    logging.basicConfig(filename=log_file, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
    while True:
        try:
            count = sync(load_config(args.config), args.document_id, args.configure_menu)
            logging.info("Feishu mobile dashboard updated: %d blocks", count)
        except (PrintOpsError, OSError, RuntimeError):
            if not args.watch:
                raise
            logging.exception("Could not refresh the Feishu mobile dashboard")
        if not args.watch:
            break
        time.sleep(REFRESH_SECONDS)

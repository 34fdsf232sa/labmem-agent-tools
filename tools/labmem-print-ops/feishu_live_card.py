"""Publish and refresh the print fleet's Feishu CardKit 2.0 message."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import time
from urllib.parse import quote
from uuid import uuid4

from feishu_mobile import API, job_status, printer_cells
from print_ops_lib import PrintOpsError
from print_ops_lib.db import load_config
from print_ops_lib.feishu_cards import _action_button, _feishu_request, _fetch_tenant_token


INTERVAL = 30


def plain(text):
    return {"tag": "plain_text", "content": text}


def description(cell):
    runs = [element["text_run"] for element in cell]
    if not any(run.get("text_element_style", {}).get("text_color") for run in runs):
        return {"tag": "div", "text": plain("".join(run["content"] for run in runs))}
    colors = {2: "orange", 4: "green", 7: "grey"}
    fragments = []
    for run in runs:
        text = run["content"]
        color = colors.get(run.get("text_element_style", {}).get("text_color"))
        fragments.append(f"<font color='{color}'>{text}</font>" if color else text)
    return {"tag": "markdown", "content": "".join(fragments)}


def columns(*groups):
    return {"tag": "column_set", "flex_mode": "none", "columns": [
        {"tag": "column", "width": "weighted", "weight": weight, "elements": elements}
        for weight, elements in groups
    ]}


def button(label, action, entity_id, version, style="default", frame=None):
    item = _action_button(label, card_type="live", action=action, entity_id=entity_id,
                          entity_version=version, style=style)
    value = item.pop("value")
    suffix = frame if frame is not None else value["idempotency_key"]
    value["action"] += "/" + str(suffix)
    item["behaviors"] = [{"type": "callback", "value": value}]
    return item


def build_card(data, core, now, *, dashboard_url=""):
    fleet = printer_cells(data["printers"], core, now)
    body = []
    for offset in range(3, len(fleet), 3):
        meter = fleet[offset + 2]
        body.extend([
            columns((2, [description(fleet[offset])]), (5, [description(meter)])),
            description(fleet[offset + 1]),
            {"tag": "hr"},
        ])
    jobs = [job for job in data["jobs"] if job["status"] in {"queued", "printing"}]
    body.append({"tag": "markdown", "content": f"**排程佇列 · {len(jobs)} 筆**"})
    if not jobs:
        body.append({"tag": "div", "text": plain("目前沒有待印或進行中的排單。")})
    for job in jobs[:8]:
        jid, version = job["job_id"], job["version"]
        name = job.get("plate_name") or job["title"]
        label = job_status(job, data["printers"], core, now)
        text = f"{job['printer_id']}｜{name[:160]}｜{label}\n{jid}"
        body.append({"tag": "div", "text": plain(text)})
        if job["status"] == "printing":
            body.append(columns(
                (1, [button("回報完工", "mark_success", jid, version, "primary")]),
                (1, [button("回報返工", "mark_rework", jid, version, "danger")]),
            ))
        else:
            body.append(button("登記開始列印", "start_job", jid, version))
    if len(jobs) > 8:
        body.append({"tag": "div", "text": plain("其餘排單可在群內使用 /print queue 查閱。")})
    for printer in data["printers"]:
        if printer["plate_status"] == "NEEDS_SWAP" and printer["state"] == "WAIT_PLATE_SWAP":
            pid = printer["printer_id"]
            if pid == "P1S":
                live = core.get("print") or {}
                if (not core.get("connected") or core.get("stale") or
                        live.get("gcode_state") not in {"IDLE", "FINISH", "FINISHED"}):
                    continue
            revision = int(datetime.fromisoformat(printer["plate_updated_at"]).timestamp()) if printer.get("plate_updated_at") else 2
            body.append(button(f"確認換盤 · {pid}", "plate_swapped", pid, revision))
    body.append(button("測試連線", "check_connection", "fleet", 1, frame=int(now.timestamp()) // INTERVAL))
    dash = str(dashboard_url or "").strip().rstrip("/")
    if dash.startswith("https://"):
        body.append({"tag": "markdown", "content": f"[開啟線上控制台（手機／電腦）]({dash}/)"})
    body.append({"tag": "div", "text": plain(f"更新 {now:%m/%d %H:%M:%S} · 每 {INTERVAL} 秒同步")})
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {"template": "blue", "title": plain("初音重工｜3D 列印即時看板")},
        "body": {"elements": body},
    }


def refresh(config, state_path, *, publish=False):
    group = config["group_chat_id"]
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    if state and state["chat_id"] != group:
        raise RuntimeError("The stored card belongs to a different Feishu group")
    now = datetime.now().astimezone()
    api_base = str(config.get("internal_api_url") or config["dashboard_url"]).rstrip("/")
    api_token = str(config.get("api_token") or (config.get("auth") or {}).get("api_token") or "").strip()
    api_headers = {"Authorization": f"Bearer {api_token}"} if api_token else None
    data = _feishu_request("GET", api_base + "/api/bootstrap", headers=api_headers)["data"]
    core = {}
    if config.get("sentinel_core_url"):
        try:
            core = _feishu_request("GET", config["sentinel_core_url"].rstrip("/") + "/status", timeout=3)
        except PrintOpsError:
            logging.warning("Sentinel telemetry unavailable")
    card = build_card(data, core, now, dashboard_url=config.get("dashboard_url") or "")
    content = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
    headers = {"Authorization": "Bearer " + _fetch_tenant_token(config)}
    messages = API + "/im/v1/messages"
    if state.get("message_id") and datetime.fromisoformat(state["created_at"]) > now - timedelta(days=13):
        _feishu_request("PATCH", f"{messages}/{quote(state['message_id'], safe='')}",
                        {"content": content}, headers)
        return state["message_id"]
    if not state and not publish:
        raise RuntimeError("Run with --publish to create the group card")
    previous = state.get("message_id")
    if not state.get("publish_uuid"):
        state.update(chat_id=group, publish_uuid=str(uuid4()))
        save_state(state_path, state)
    message = _feishu_request("POST", messages + "?receive_id_type=chat_id",
                              {"receive_id": group, "msg_type": "interactive", "content": content,
                               "uuid": state["publish_uuid"]}, headers)["data"]
    msg_id = message["message_id"]
    save_state(state_path, {"chat_id": group, "message_id": msg_id,
                            "created_at": now.astimezone(timezone.utc).isoformat()})
    try:
        _feishu_request("POST", API + "/im/v1/pins", {"message_id": msg_id}, headers)
    except PrintOpsError as error:
        logging.warning("Card sent; could not pin it: %s", error)
    else:
        if previous:
            try:
                _feishu_request("DELETE", f"{API}/im/v1/pins/{quote(previous, safe='')}", headers=headers)
            except PrintOpsError as error:
                logging.warning("Could not unpin the rotated card: %s", error)
    return msg_id


def save_state(path, state):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--watch", action="store_true")
    options = parser.parse_args()
    if options.watch and options.publish:
        parser.error("Publish the card before starting the worker")
    cfg = load_config(options.config)
    root = Path(options.config).resolve().parent
    log_dir = root / "logs"
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(filename=log_dir / "feishu-live-card.log" if options.watch else None,
                        encoding="utf-8", level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        try:
            mid = refresh(cfg, root / "feishu-live-card.json", publish=options.publish)
            logging.info("Feishu native card synchronized: %s", mid)
        except (PrintOpsError, OSError, RuntimeError):
            if not options.watch:
                raise
            logging.exception("Could not synchronize the Feishu native card")
        if not options.watch:
            break
        time.sleep(INTERVAL)

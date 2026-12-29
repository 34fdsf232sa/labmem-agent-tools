"""Feishu CardKit 2.0 builders and delivery helpers for `labmem-print-ops`."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from . import PrintOpsError, ValidationError, utc_iso
from .db import PrintOpsDB


def _idempotency_key(card_type: str, action: str, entity_id: str, version: int) -> str:
    seed = f"{card_type}:{action}:{entity_id}:{version}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _action_button(
    text: str,
    *,
    card_type: str,
    action: str,
    entity_id: str,
    entity_version: int,
    style: str = "default",
) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": text},
        "type": style,
        "value": {
            "schema_version": 1,
            "card_type": card_type,
            "action": f"labmem-print-ops:{action}",
            "entity_id": entity_id,
            "entity_version": entity_version,
            "idempotency_key": _idempotency_key(card_type, action, entity_id, entity_version),
        },
    }


def _url_button(text: str, url: str) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": text},
        "type": "default",
        "url": url,
    }


def _card_shell(
    *,
    template: str,
    title: str,
    subtitle: str,
    summary: str,
    markdown: str,
    actions: list[dict[str, Any]],
) -> dict[str, Any]:
    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": markdown}]
    if actions:
        elements.extend([{"tag": "hr"}, {"tag": "action", "actions": actions}])
    return {
        "schema": "2.0",
        "config": {
            "wide_screen_mode": True,
            "update_multi": True,
            "summary": {"content": summary},
        },
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": title},
            "subtitle": {"tag": "plain_text", "content": subtitle},
        },
        "body": {"elements": elements},
    }


def build_fleet_card(
    db: PrintOpsDB,
    printer_id: str | None = None,
    *,
    dashboard_url: str | None = None,
) -> dict[str, Any]:
    """Build a Feishu CardKit 2.0 fleet or single-printer status card."""
    dash = (dashboard_url or db.config.get("dashboard_url") or "http://127.0.0.1:18792").rstrip("/")
    printers = [db.get_printer(printer_id)] if printer_id else db.list_printers()
    spools_info = db.list_spools()
    open_tickets = [w for w in db.list_work_orders() if w["status"] != "resolved"]

    has_failed = any(p["state"] == "FAILED" for p in printers) or any(
        t["severity"] == "critical" for t in open_tickets
    )
    has_pending_swap = any(
        p["state"] in ("WAIT_PLATE_SWAP", "PAUSED") or p["plate_status"] == "NEEDS_SWAP"
        for p in printers
    ) or any(s["is_low"] for s in spools_info["spools"])
    has_printing = any(p["state"] == "PRINTING" for p in printers)

    if has_failed:
        template = "red"
    elif has_pending_swap:
        template = "orange"
    elif has_printing:
        template = "blue"
    else:
        template = "green"

    lines: list[str] = [f"**3D 打印实时状态总览 · {utc_iso()}**"]
    actions: list[dict[str, Any]] = []

    for printer in printers:
        tel = printer.get("telemetry") or {}
        pct = tel.get("mc_percent")
        pct_text = f" · {pct}%" if pct is not None and printer["state"] == "PRINTING" else ""
        nozzle = tel.get("nozzle_temper")
        bed = tel.get("bed_temper")
        temp_text = f" · 喷嘴 {nozzle}°C / 热床 {bed}°C" if nozzle is not None else ""
        job_text = (
            f" · 任务 `{printer['active_job']['job_id']}` {printer['active_job']['title']}"
            if printer.get("active_job")
            else ""
        )
        spool = printer.get("mounted_spool")
        spool_text = (
            f" · 余料 {spool['remaining_grams']:.0f}g ({spool['material_type']})"
            if spool
            else ""
        )
        cur_mat = printer.get("active_material") or printer["default_material"] or "未设定"
        mat_src = "Bambu同步" if printer.get("active_filament_source") == "bambu_studio" else "人工设定"
        lines.append(
            f"- **{printer['printer_id']}** (当前耗材 {cur_mat} · {mat_src})："
            f"`{printer['state']}` / 热床 `{printer['plate_status']}`{pct_text}{temp_text}{spool_text}{job_text}"
        )
        if printer["state"] == "WAIT_PLATE_SWAP" or printer["plate_status"] == "NEEDS_SWAP":
            actions.append(
                _action_button(
                    f"确认换盘 · {printer['printer_id']}",
                    card_type="fleet",
                    action="plate_swapped",
                    entity_id=printer["printer_id"],
                    entity_version=1,
                    style="primary",
                )
            )

    low_spools = [s for s in spools_info["spools"] if s["is_low"]]
    if low_spools:
        lines.append("")
        lines.append("**耗材低余量预警**")
        for s in low_spools[:4]:
            lines.append(f"- `{s['spool_id']}` ({s['material_type']}): 剩余 {s['remaining_grams']:.0f}g")

    if open_tickets:
        lines.append("")
        lines.append(f"**未关闭工单（{len(open_tickets)}）**")
        for ticket in open_tickets[:4]:
            lines.append(f"- `{ticket['ticket_id']}` [{ticket['severity']}] {ticket['title']}")

    if dash:
        actions.append(_url_button("打开控制台", dash))

    markdown = "\n".join(lines)
    focus = printer_id or "全部机台"
    card = _card_shell(
        template=template,
        title=f"3D 打印状态看板 · {focus}",
        subtitle="初音重工 · 3D打印管理",
        summary=f"3D 打印实时状态 · {focus}",
        markdown=markdown,
        actions=actions,
    )
    return {"kind": "fleet", "id": printer_id or "fleet", "card": card, "markdown": markdown}


def build_job_card(
    db: PrintOpsDB,
    job_id: str,
    *,
    dashboard_url: str | None = None,
) -> dict[str, Any]:
    """Build a Feishu CardKit 2.0 print job card."""
    dash = (dashboard_url or db.config.get("dashboard_url") or "http://127.0.0.1:18792").rstrip("/")
    job = db.get_job(job_id)
    status = job["status"]
    template = {
        "succeeded": "green",
        "rework_required": "red",
        "printing": "blue",
    }.get(status, "orange")

    vehicle_label = job["vehicle"] or "未指定"
    lines = [
        f"**{job['title']}**",
        f"- 任务编号：`{job['job_id']}` · 状态：`{status}` · 优先级：`{job['priority']}`",
        f"- 机台：`{job['printer_id']}` · 耗材：{job['filament_subtype'] or job['material_type']} · 预估：{job['estimated_grams']:.1f}g / {job['estimated_min']}min",
        f"- 整车/子系统：{vehicle_label} / {job['subsystem'] or '未分组'} · 盘次：{job['plate_index']}/{job['plate_total']}",
    ]
    if job.get("material_mismatch_warning"):
        lines.append(
            f"- 注意：机台当前装载 `{job.get('printer_active_material') or '未知'}`，本任务需要 `{job['material_type']}`（需换料）"
        )
    if job.get("assigned_to_name"):
        lines.append(f"- 负责人：{job['assigned_to_name']}")
    if job.get("rework_reason"):
        lines.append(f"- 返工原因：`{job['rework_reason']}`（返工次数：{job['rework_count']}）")
    if job.get("qa_note"):
        lines.append(f"- QA 备注：{job['qa_note']}")

    actions: list[dict[str, Any]] = []
    ver = int(job["version"])
    if status == "queued":
        actions.append(
            _action_button(
                "开始打印",
                card_type="job",
                action="start_job",
                entity_id=job["job_id"],
                entity_version=ver,
                style="primary",
            )
        )
    elif status == "printing":
        actions.append(
            _action_button(
                "标记成功",
                card_type="job",
                action="mark_success",
                entity_id=job["job_id"],
                entity_version=ver,
                style="primary",
            )
        )
        actions.append(
            _action_button(
                "报返工",
                card_type="job",
                action="mark_rework",
                entity_id=job["job_id"],
                entity_version=ver,
                style="danger",
            )
        )
    if dash:
        actions.append(_url_button("打开控制台", dash))

    markdown = "\n".join(lines)
    card = _card_shell(
        template=template,
        title=f"打印任务 · {job['job_id']}",
        subtitle=f"{job['printer_id']} · {job['part_code'] or job['plate_name'] or '排产任务'}",
        summary=f"{job['job_id']} {job['title']}",
        markdown=markdown,
        actions=actions,
    )
    return {"kind": "job", "id": job["job_id"], "card": card, "markdown": markdown}


def build_work_order_card(
    db: PrintOpsDB,
    ticket_id: str,
    *,
    dashboard_url: str | None = None,
) -> dict[str, Any]:
    """Build a Feishu CardKit 2.0 work-order ticket card."""
    dash = (dashboard_url or db.config.get("dashboard_url") or "http://127.0.0.1:18792").rstrip("/")
    tickets = [t for t in db.list_work_orders() if t["ticket_id"] == ticket_id]
    if not tickets:
        from . import NotFoundError
        raise NotFoundError(f"工单不存在：{ticket_id}")
    ticket = tickets[0]

    status = ticket["status"]
    severity = ticket["severity"]
    if status == "resolved":
        template = "green"
    elif severity == "critical":
        template = "red"
    elif severity == "warn" or status == "open":
        template = "orange"
    else:
        template = "blue"

    recipients = ", ".join(m["display_name"] for m in (ticket.get("to_members") or [])) or "未指定"
    lines = [
        f"**{ticket['title']}**",
        f"- 工单号：`{ticket['ticket_id']}` · 类型：`{ticket['kind']}` · 级别：`{severity}` · 状态：`{status}`",
        f"- 发起人：{ticket.get('from_name') or '系统'} · 接收人：{recipients}",
    ]
    if ticket.get("printer_id"):
        lines.append(f"- 关联机台：`{ticket['printer_id']}`")
    if ticket.get("job_id"):
        lines.append(f"- 关联任务：`{ticket['job_id']}`")
    if ticket.get("description"):
        lines.append(f"- 说明：{ticket['description']}")
    if ticket.get("resolution_note"):
        lines.append(f"- 处理备注：{ticket['resolution_note']}")

    actions: list[dict[str, Any]] = []
    ver = int(ticket["version"])
    if status == "open":
        actions.append(
            _action_button(
                "确认收到",
                card_type="work_order",
                action="ack_ticket",
                entity_id=ticket["ticket_id"],
                entity_version=ver,
                style="default",
            )
        )
    if status in ("open", "acknowledged", "in_progress"):
        actions.append(
            _action_button(
                "标记已解决",
                card_type="work_order",
                action="resolve_ticket",
                entity_id=ticket["ticket_id"],
                entity_version=ver,
                style="primary",
            )
        )
    if dash:
        actions.append(_url_button("打开控制台", dash))

    markdown = "\n".join(lines)
    card = _card_shell(
        template=template,
        title=f"车间工单 · {ticket['ticket_id']}",
        subtitle=f"{ticket['kind']} · {severity}",
        summary=f"{ticket['ticket_id']} {ticket['title']}",
        markdown=markdown,
        actions=actions,
    )
    return {"kind": "work_order", "id": ticket["ticket_id"], "card": card, "markdown": markdown}


def build_card(
    db: PrintOpsDB,
    kind: str,
    entity_id: str | None = None,
    *,
    dashboard_url: str | None = None,
) -> dict[str, Any]:
    """Dispatch CardKit 2.0 generation for ``fleet``, ``job``, or ``work_order``."""
    kind_norm = str(kind or "").strip().lower()
    if kind_norm == "fleet":
        return build_fleet_card(db, entity_id, dashboard_url=dashboard_url)
    if kind_norm == "job":
        if not entity_id:
            raise ValidationError("构建 job 卡片必须提供 id")
        return build_job_card(db, entity_id, dashboard_url=dashboard_url)
    if kind_norm == "work_order":
        if not entity_id:
            raise ValidationError("构建 work_order 卡片必须提供 id")
        return build_work_order_card(db, entity_id, dashboard_url=dashboard_url)
    raise ValidationError(f"不支持的卡片类型：{kind}（可选：fleet, job, work_order）")


def _feishu_request(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Execute a Feishu OpenAPI JSON HTTP request and surface structured errors."""
    raw_data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = dict(headers or {})
    if raw_data is not None:
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=raw_data, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            data = json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_body) if err_body else {}
        except json.JSONDecodeError:
            err_json = {}
        if isinstance(err_json, dict) and err_json.get("code", 0) not in (0, None):
            raise PrintOpsError(
                f"飞书 API 返回错误 {err_json.get('code')} (HTTP {exc.code})：{err_json.get('msg', err_body)}",
                status_code=502,
            ) from exc
        raise PrintOpsError(f"飞书 HTTP {exc.code} 请求失败：{err_body or exc}", status_code=502) from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise PrintOpsError(f"飞书 HTTP 请求失败：{exc}", status_code=502) from exc
    if isinstance(data, dict) and data.get("code", 0) not in (0, None):
        raise PrintOpsError(
            f"飞书 API 返回错误 {data.get('code')}：{data.get('msg', 'unknown')}",
            status_code=502,
        )
    return data if isinstance(data, dict) else {"raw": data}


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: float = 10.0) -> dict[str, Any]:
    return _feishu_request("POST", url, payload=payload, headers=headers, timeout=timeout)


def _openclaw_credentials(config: dict[str, Any]) -> tuple[str, str]:
    oc_path = str(config.get("openclaw_config_path") or "").strip()
    if not oc_path:
        raise ValidationError("未配置 openclaw_config_path")
    path = Path(oc_path)
    if not path.is_file():
        raise ValidationError(f"OpenClaw 配置文件不存在：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    feishu = data.get("channels", {}).get("feishu", {})
    app_id = str(feishu.get("appId") or "").strip()
    secret = str(feishu.get("appSecret") or "").strip()
    if not app_id or not secret:
        raise ValidationError("OpenClaw 飞书 appId/appSecret 未配置")
    return app_id, secret


def _fetch_tenant_token(config: dict[str, Any]) -> str:
    """Exchange OpenClaw Feishu app credentials for a tenant_access_token."""
    app_id, app_secret = _openclaw_credentials(config)
    token_resp = _feishu_request(
        "POST",
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        {"app_id": app_id, "app_secret": app_secret},
    )
    token = str(token_resp.get("tenant_access_token") or "")
    if not token:
        raise PrintOpsError("飞书未返回 tenant_access_token", status_code=502)
    return token


GROUP_MENU_TITLE = "3D打印管理"
GROUP_MENU_TABS = (
    ("01", "01 机台状态", "01 Printers"),
    ("02", "02 排单队列", "02 Queue"),
    ("03", "03 耗材库存", "03 Filament"),
    ("04", "04 工单告警", "04 Tickets"),
    ("05", "05 审计日志", "05 Audit"),
)


def build_group_menu_payload(base_url: str) -> dict[str, Any]:
    """Build Feishu group chat 2nd-level menu_tree payload pointing to web tabs 01..05."""
    base = str(base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise ValidationError("dashboard_url / base_url 必须以 http:// 或 https:// 开头")
    children = [
        {
            "chat_menu_item": {
                "action_type": "REDIRECT_LINK",
                "name": zh_name,
                "i18n_names": {"zh_cn": zh_name, "en_us": en_name},
                "redirect_link": {
                    "common_url": f"{base}/?tab={tab_id}",
                    "pc_url": f"{base}/?tab={tab_id}",
                    "android_url": f"{base}/?tab={tab_id}",
                    "ios_url": f"{base}/?tab={tab_id}",
                    "web_url": f"{base}/?tab={tab_id}",
                },
            }
        }
        for tab_id, zh_name, en_name in GROUP_MENU_TABS
    ]
    return {
        "menu_tree": {
            "chat_menu_top_levels": [
                {
                    "chat_menu_item": {
                        "action_type": "NONE",
                        "name": GROUP_MENU_TITLE,
                        "i18n_names": {"zh_cn": GROUP_MENU_TITLE, "en_us": "3D Print Ops"},
                    },
                    "children": children,
                }
            ]
        }
    }


def sync_feishu_group_menu(
    config: dict[str, Any],
    *,
    base_url: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Inspect or register the 5-tab Feishu group chat submenu via im/v1/chats/:chat_id/menu_tree."""
    group_chat_id = str(config.get("group_chat_id") or "").strip()
    if not group_chat_id:
        raise ValidationError("未配置 group_chat_id，无法同步飞书群聊菜单")
    target_base = str(base_url or config.get("dashboard_url") or "").strip()
    payload = build_group_menu_payload(target_base)
    endpoint = f"https://open.feishu.cn/open-apis/im/v1/chats/{urllib.parse.quote(group_chat_id, safe='')}/menu_tree"
    if dry_run:
        return {
            "dry_run": True,
            "synced": False,
            "group_chat_id": group_chat_id,
            "base_url": target_base.rstrip("/"),
            "endpoint": endpoint,
            "deleted_top_level_ids": [],
            "payload": payload,
        }

    token = _fetch_tenant_token(config)
    auth_headers = {"Authorization": f"Bearer {token}"}
    existing = _feishu_request("GET", endpoint, headers=auth_headers)
    data_obj = existing.get("data") if isinstance(existing.get("data"), dict) else {}
    menu_tree_obj = data_obj.get("menu_tree") if isinstance(data_obj.get("menu_tree"), dict) else data_obj
    top_levels = menu_tree_obj.get("chat_menu_top_levels") or []
    delete_ids = [
        str(item.get("chat_menu_top_level_id") or "").strip()
        for item in top_levels
        if isinstance(item, dict)
        and str((item.get("chat_menu_item") or {}).get("name") or "").strip() in {GROUP_MENU_TITLE, "3D 列印管理"}
        and str(item.get("chat_menu_top_level_id") or "").strip()
    ]
    if delete_ids:
        _feishu_request("DELETE", endpoint, {"chat_menu_top_level_ids": delete_ids}, headers=auth_headers)
    create_resp = _feishu_request("POST", endpoint, payload, headers=auth_headers)
    return {
        "dry_run": False,
        "synced": True,
        "group_chat_id": group_chat_id,
        "base_url": target_base.rstrip("/"),
        "endpoint": endpoint,
        "deleted_top_level_ids": delete_ids,
        "payload": payload,
        "response": create_resp,
    }


def broadcast_card(
    db: PrintOpsDB,
    config: dict[str, Any] | None = None,
    *,
    kind: str,
    entity_id: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Build a CardKit 2.0 card and optionally push it via Webhook or OpenClaw credentials."""
    cfg = config or db.config
    built = build_card(db, kind, entity_id, dashboard_url=cfg.get("dashboard_url"))
    if dry_run:
        return {
            **built,
            "dry_run": True,
            "sent": False,
            "delivered": False,
            "channel": "dry_run",
            "fallback_used": False,
            "delivery": {
                "channel": "dry_run",
                "delivered": False,
                "fallback_used": False,
                "card_error": None,
            },
        }

    webhook_url = str(cfg.get("feishu_webhook_url") or "").strip()
    if webhook_url:
        fallback_used = False
        card_error = None
        try:
            resp = _post_json(webhook_url, {"msg_type": "interactive", "card": built["card"]})
        except PrintOpsError as exc:
            fallback_used = True
            card_error = str(exc)
            resp = _post_json(
                webhook_url,
                {"msg_type": "text", "content": {"text": built["markdown"]}},
            )
        return {
            **built,
            "dry_run": False,
            "sent": True,
            "delivered": True,
            "channel": "webhook",
            "fallback_used": fallback_used,
            "card_error": card_error,
            "response": resp,
            "delivery": {
                "channel": "webhook",
                "delivered": True,
                "fallback_used": fallback_used,
                "card_error": card_error,
            },
        }

    group_chat_id = str(cfg.get("group_chat_id") or "").strip()
    if cfg.get("openclaw_config_path") and group_chat_id:
        token = _fetch_tenant_token(cfg)
        msg_url = (
            "https://open.feishu.cn/open-apis/im/v1/messages?"
            + urllib.parse.urlencode({"receive_id_type": "chat_id"})
        )
        auth_headers = {"Authorization": f"Bearer {token}"}
        fallback_used = False
        card_error = None
        try:
            resp = _post_json(
                msg_url,
                {
                    "receive_id": group_chat_id,
                    "msg_type": "interactive",
                    "content": json.dumps(built["card"], ensure_ascii=False),
                },
                headers=auth_headers,
            )
        except PrintOpsError as exc:
            fallback_used = True
            card_error = str(exc)
            resp = _post_json(
                msg_url,
                {
                    "receive_id": group_chat_id,
                    "msg_type": "text",
                    "content": json.dumps({"text": built["markdown"]}, ensure_ascii=False),
                },
                headers=auth_headers,
            )
        return {
            **built,
            "dry_run": False,
            "sent": True,
            "delivered": True,
            "channel": "openclaw_feishu_api",
            "fallback_used": fallback_used,
            "card_error": card_error,
            "response": resp,
            "delivery": {
                "channel": "openclaw_feishu_api",
                "delivered": True,
                "fallback_used": fallback_used,
                "card_error": card_error,
            },
        }

    raise ValidationError(
        "未配置 feishu_webhook_url 或 OpenClaw 飞书凭据，无法执行真实推送（请使用 dry_run 预览）"
    )

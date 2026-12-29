#!/usr/bin/env python3
"""Deterministic CLI for `labmem-print-ops` (pure Python 3 stdlib)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

_TOOL_ROOT = Path(__file__).resolve().parent
if str(_TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TOOL_ROOT))

from print_ops_lib import PrintOpsError, ValidationError  # noqa: E402
from print_ops_lib.db import (  # noqa: E402
    PrintOpsDB,
    VALID_JOB_PRIORITIES,
    VALID_JOB_STATUSES,
    VALID_PLATE_STATUSES,
    VALID_SPOOL_STATUSES,
    VALID_TICKET_KINDS,
    VALID_TICKET_SEVERITIES,
    VALID_TICKET_STATUSES,
    load_config,
)
from print_ops_lib.feishu_cards import build_card, sync_feishu_group_menu  # noqa: E402
from print_ops_lib.telemetry import demo_tick, ingest_telemetry, poll_bambu  # noqa: E402
from server import serve_forever  # noqa: E402


def _default_config_path() -> Path | None:
    env_cfg = os.environ.get("LABMEM_PRINT_OPS_CONFIG")
    if env_cfg:
        return Path(env_cfg)
    for name in ("config.local.json", "config.json", "config.example.json"):
        candidate = _TOOL_ROOT / name
        if candidate.is_file():
            return candidate
    return None


def _split_csv_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _require_id(opt_val: str | None, pos_val: str | None, label: str) -> str:
    value = str(opt_val or pos_val or "").strip()
    if not value:
        raise ValidationError(f"缺少 {label}")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Build the `print_ops.py` CLI argument parser."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        description="LabMem 3D Print Ops CLI",
    )
    parser.add_argument("--config", type=Path, default=_default_config_path())
    parser.add_argument("--json", action="store_true", dest="as_json")

    group_sub = parser.add_subparsers(dest="group", required=True)

    # fleet
    fleet = group_sub.add_parser("fleet", parents=[common])
    fleet_sub = fleet.add_subparsers(dest="subcommand", required=True)
    fleet_sub.add_parser("status", parents=[common])

    # printer
    printer = group_sub.add_parser("printer", parents=[common])
    printer_sub = printer.add_subparsers(dest="subcommand", required=True)
    p_plate = printer_sub.add_parser("plate", parents=[common])
    p_plate.add_argument("--printer-id", required=True)
    p_plate.add_argument("--plate-status", required=True, choices=VALID_PLATE_STATUSES)
    p_plate.add_argument("--actor-feishu-id", required=True)
    p_plate.add_argument("--note", default="")
    p_plate.add_argument("--notify-leads", action="store_true")

    p_fil = printer_sub.add_parser("set-filament", parents=[common])
    p_fil.add_argument("printer_id_pos", nargs="?")
    p_fil.add_argument("--printer-id", dest="printer_id_opt")
    p_fil.add_argument("--material", "--material-type", dest="material_type", default="")
    p_fil.add_argument("--subtype", "--filament-subtype", dest="filament_subtype", default="")
    p_fil.add_argument("--color", default="")
    p_fil.add_argument("--color-hex", default="")
    p_fil.add_argument("--spool-id")
    p_fil.add_argument("--actor-feishu-id", required=True)

    # job
    job = group_sub.add_parser("job", parents=[common])
    job_sub = job.add_subparsers(dest="subcommand", required=True)

    j_create = job_sub.add_parser("create", parents=[common])
    j_create.add_argument("--title", required=True)
    j_create.add_argument("--printer-id", required=True)
    j_create.add_argument("--actor-feishu-id", required=True)
    j_create.add_argument("--part-code", default="")
    j_create.add_argument("--priority", default="normal", choices=VALID_JOB_PRIORITIES)
    j_create.add_argument("--material-type", default="")
    j_create.add_argument("--filament-subtype", default="")
    j_create.add_argument("--spool-id")
    j_create.add_argument("--estimated-grams", type=float, default=0.0)
    j_create.add_argument("--estimated-min", type=int, default=0)
    j_create.add_argument("--plate-name", default="")
    j_create.add_argument("--plate-index", type=int, default=1)
    j_create.add_argument("--plate-total", type=int, default=1)
    j_create.add_argument("--batch-id", default="")
    j_create.add_argument("--threemf-path", default="")
    j_create.add_argument("--preview-image-path", default="")
    j_create.add_argument("--vehicle", default="")
    j_create.add_argument("--subsystem", default="")
    j_create.add_argument("--revision", default="")
    j_create.add_argument("--assigned-to", default="")
    j_create.add_argument("--notes", default="")

    j_list = job_sub.add_parser("list", parents=[common])
    j_list.add_argument("--printer-id")
    j_list.add_argument("--status", choices=VALID_JOB_STATUSES)

    j_move = job_sub.add_parser("move", parents=[common])
    j_move.add_argument("job_id_pos", nargs="?")
    j_move.add_argument("--job-id", dest="job_id_opt")
    j_move.add_argument("--actor-feishu-id", required=True)
    j_move.add_argument("--direction", choices=("up", "down"))
    j_move.add_argument("--queue-order", type=int)

    j_update = job_sub.add_parser("update", parents=[common])
    j_update.add_argument("job_id_pos", nargs="?")
    j_update.add_argument("--job-id", dest="job_id_opt")
    j_update.add_argument("--actor-feishu-id", required=True)
    j_update.add_argument("--title")
    j_update.add_argument("--part-code")
    j_update.add_argument("--printer-id")
    j_update.add_argument("--priority", choices=VALID_JOB_PRIORITIES)
    j_update.add_argument("--material-type")
    j_update.add_argument("--filament-subtype")
    j_update.add_argument("--spool-id")
    j_update.add_argument("--estimated-grams", type=float)
    j_update.add_argument("--actual-grams", type=float)
    j_update.add_argument("--estimated-min", type=int)
    j_update.add_argument("--plate-name")
    j_update.add_argument("--threemf-path")
    j_update.add_argument("--preview-image-path")
    j_update.add_argument("--vehicle")
    j_update.add_argument("--subsystem")
    j_update.add_argument("--revision")
    j_update.add_argument("--assigned-to")
    j_update.add_argument("--qa-note")
    j_update.add_argument("--notes")

    j_status = job_sub.add_parser("status", parents=[common])
    j_status.add_argument("job_id_pos", nargs="?")
    j_status.add_argument("--job-id", dest="job_id_opt")
    j_status.add_argument("--status", required=True, choices=VALID_JOB_STATUSES)
    j_status.add_argument("--actor-feishu-id", required=True)
    j_status.add_argument("--actual-grams", type=float)
    j_status.add_argument("--rework-reason")
    j_status.add_argument("--qa-note")
    j_status.add_argument("--verified-by")
    j_status.add_argument("--create-rework-job", action="store_true")
    j_status.add_argument("--no-notify-leads", action="store_true")

    j_import = job_sub.add_parser("import-manifest", parents=[common])
    j_import.add_argument("--path", type=Path, required=True)
    j_import.add_argument("--actor-feishu-id", required=True)
    j_import.add_argument("--batch-id", default="")

    # spool
    spool = group_sub.add_parser("spool", parents=[common])
    spool_sub = spool.add_subparsers(dest="subcommand", required=True)
    spool_sub.add_parser("list", parents=[common])

    s_add = spool_sub.add_parser("add", parents=[common])
    s_add.add_argument("--material-type", required=True)
    s_add.add_argument("--actor-feishu-id", required=True)
    s_add.add_argument("--spool-id")
    s_add.add_argument("--filament-subtype", default="")
    s_add.add_argument("--brand", default="")
    s_add.add_argument("--color", default="")
    s_add.add_argument("--color-hex", default="#94a3b8")
    s_add.add_argument("--initial-grams", type=float, default=1000.0)
    s_add.add_argument("--remaining-grams", type=float)
    s_add.add_argument("--low-threshold-grams", type=float, default=200.0)
    s_add.add_argument("--status", choices=VALID_SPOOL_STATUSES)
    s_add.add_argument("--mounted-printer-id")
    s_add.add_argument("--location", default="")

    s_adj = spool_sub.add_parser("adjust", parents=[common])
    s_adj.add_argument("spool_id_pos", nargs="?")
    s_adj.add_argument("--spool-id", dest="spool_id_opt")
    s_adj.add_argument("--actor-feishu-id", required=True)
    s_adj.add_argument("--delta-grams", type=float)
    s_adj.add_argument("--remaining-grams", type=float)
    s_adj.add_argument("--reason", default="manual_adjust")

    s_mount = spool_sub.add_parser("mount", parents=[common])
    s_mount.add_argument("spool_id_pos", nargs="?")
    s_mount.add_argument("--spool-id", dest="spool_id_opt")
    s_mount.add_argument("--printer-id")
    s_mount.add_argument("--unmount", action="store_true")
    s_mount.add_argument("--actor-feishu-id", required=True)

    # ticket
    ticket = group_sub.add_parser("ticket", parents=[common])
    ticket_sub = ticket.add_subparsers(dest="subcommand", required=True)

    t_create = ticket_sub.add_parser("create", parents=[common])
    t_create.add_argument("--title", required=True)
    t_create.add_argument("--actor-feishu-id", required=True)
    t_create.add_argument("--kind", default="general", choices=VALID_TICKET_KINDS)
    t_create.add_argument("--severity", default="info", choices=VALID_TICKET_SEVERITIES)
    t_create.add_argument("--printer-id")
    t_create.add_argument("--job-id")
    t_create.add_argument("--description", default="")
    t_create.add_argument("--to-member-id", action="append", default=[])
    t_create.add_argument("--to-member-ids", default="")

    t_list = ticket_sub.add_parser("list", parents=[common])
    t_list.add_argument("--status", choices=VALID_TICKET_STATUSES)
    t_list.add_argument("--printer-id")

    t_update = ticket_sub.add_parser("update", parents=[common])
    t_update.add_argument("ticket_id_pos", nargs="?")
    t_update.add_argument("--ticket-id", dest="ticket_id_opt")
    t_update.add_argument("--actor-feishu-id", required=True)
    t_update.add_argument("--status", choices=VALID_TICKET_STATUSES)
    t_update.add_argument("--severity", choices=VALID_TICKET_SEVERITIES)
    t_update.add_argument("--resolution-note")
    t_update.add_argument("--description")
    t_update.add_argument("--title")

    # member
    member = group_sub.add_parser("member", parents=[common])
    member_sub = member.add_subparsers(dest="subcommand", required=True)
    member_sub.add_parser("list", parents=[common])

    m_upsert = member_sub.add_parser("upsert", parents=[common])
    m_upsert.add_argument("--feishu-id", required=True)
    m_upsert.add_argument("--display-name", required=True)
    m_upsert.add_argument("--actor-feishu-id", required=True)
    m_upsert.add_argument("--roles", default="")
    m_upsert.add_argument("--role", action="append", default=[])
    m_upsert.add_argument("--tags", default="")
    m_upsert.add_argument("--inactive", action="store_true")

    m_role = member_sub.add_parser("set-role", parents=[common])
    m_role.add_argument("feishu_id_pos", nargs="?")
    m_role.add_argument("--feishu-id", dest="feishu_id_opt")
    m_role.add_argument("--actor-feishu-id", required=True)
    m_role.add_argument("--roles", default="")
    m_role.add_argument("--role", action="append", default=[])

    # telemetry
    telemetry = group_sub.add_parser("telemetry", parents=[common])
    tel_sub = telemetry.add_subparsers(dest="subcommand", required=True)
    tel_ingest = tel_sub.add_parser("ingest", parents=[common])
    tel_ingest.add_argument("--file", type=Path)
    tel_ingest.add_argument("--json-data")
    tel_ingest.add_argument("--printer-id")
    tel_sub.add_parser("poll", parents=[common])
    tel_sub.add_parser("demo-tick", parents=[common])

    # card
    card = group_sub.add_parser("card", parents=[common])
    card_sub = card.add_subparsers(dest="subcommand", required=True)
    c_build = card_sub.add_parser("build", parents=[common])
    c_build.add_argument("--kind", required=True, choices=("fleet", "job", "work_order"))
    c_build.add_argument("--id")

    # callback
    callback = group_sub.add_parser("callback", parents=[common])
    cb_sub = callback.add_subparsers(dest="subcommand", required=True)
    cb_handle = cb_sub.add_parser("handle", parents=[common])
    cb_handle.add_argument(
        "--action",
        required=True,
        choices=(
            "plate_swapped",
            "mark_success",
            "mark_rework",
            "start_job",
            "ack_ticket",
            "resolve_ticket",
            "labmem-print-ops:plate_swapped",
            "labmem-print-ops:mark_success",
            "labmem-print-ops:mark_rework",
            "labmem-print-ops:start_job",
            "labmem-print-ops:ack_ticket",
            "labmem-print-ops:resolve_ticket",
        ),
    )
    cb_handle.add_argument("--entity-id", required=True)
    cb_handle.add_argument("--version", type=int, required=True)
    cb_handle.add_argument("--idempotency-key", required=True)
    cb_handle.add_argument("--actor-feishu-id", required=True)
    cb_handle.add_argument("--conversation-id")

    # feishu
    feishu = group_sub.add_parser("feishu", parents=[common])
    feishu_sub = feishu.add_subparsers(dest="subcommand", required=True)
    f_menu = feishu_sub.add_parser("sync-menu", parents=[common])
    f_menu.add_argument("--base-url", help="覆盖 dashboard_url 作为群聊二级菜单跳转根地址")
    f_menu.add_argument("--apply", action="store_true", help="真实调用飞书 API 同步群菜单（默认仅 dry-run 预览）")

    # serve
    serve = group_sub.add_parser("serve", parents=[common])
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=18792)
    serve.add_argument("--poll-interval", type=float, default=3.0)

    return parser


def _dispatch(db: PrintOpsDB, args: argparse.Namespace) -> Any:
    grp = args.group
    sub = getattr(args, "subcommand", None)

    if grp == "fleet" and sub == "status":
        return db.fleet_status()

    if grp == "printer" and sub == "plate":
        return db.mark_plate_swap(
            args.printer_id,
            plate_status=args.plate_status,
            note=args.note,
            notify_captain_mech_lead=bool(args.notify_leads),
            actor=args.actor_feishu_id,
        )

    if grp == "printer" and sub == "set-filament":
        pid = _require_id(args.printer_id_opt, args.printer_id_pos, "printer_id")
        return db.set_printer_filament(
            pid,
            material_type=args.material_type,
            filament_subtype=args.filament_subtype,
            color=args.color,
            color_hex=args.color_hex,
            spool_id=args.spool_id,
            source="manual",
            actor=args.actor_feishu_id,
        )

    if grp == "job":
        if sub == "create":
            return db.create_job(
                title=args.title,
                printer_id=args.printer_id,
                part_code=args.part_code,
                priority=args.priority,
                material_type=args.material_type,
                filament_subtype=args.filament_subtype,
                spool_id=args.spool_id,
                estimated_grams=args.estimated_grams,
                estimated_min=args.estimated_min,
                plate_name=args.plate_name,
                plate_index=args.plate_index,
                plate_total=args.plate_total,
                batch_id=args.batch_id,
                threemf_path=args.threemf_path,
                preview_image_path=args.preview_image_path,
                vehicle=args.vehicle,
                subsystem=args.subsystem,
                revision=args.revision,
                assigned_to=args.assigned_to,
                notes=args.notes,
                actor=args.actor_feishu_id,
            )
        if sub == "list":
            return db.list_jobs(printer_id=args.printer_id, status=args.status)
        if sub == "move":
            jid = _require_id(args.job_id_opt, args.job_id_pos, "job_id")
            return db.move_job(
                jid,
                direction=args.direction,
                queue_order=args.queue_order,
                actor=args.actor_feishu_id,
            )
        if sub == "update":
            jid = _require_id(args.job_id_opt, args.job_id_pos, "job_id")
            fields = {
                key: getattr(args, key)
                for key in (
                    "title",
                    "part_code",
                    "printer_id",
                    "priority",
                    "material_type",
                    "filament_subtype",
                    "spool_id",
                    "estimated_grams",
                    "actual_grams",
                    "estimated_min",
                    "plate_name",
                    "threemf_path",
                    "preview_image_path",
                    "vehicle",
                    "subsystem",
                    "revision",
                    "assigned_to",
                    "qa_note",
                    "notes",
                )
                if getattr(args, key) is not None
            }
            return db.update_job(jid, actor=args.actor_feishu_id, **fields)
        if sub == "status":
            jid = _require_id(args.job_id_opt, args.job_id_pos, "job_id")
            notify_leads = False if args.no_notify_leads else None
            return db.transition_job_status(
                jid,
                args.status,
                actual_grams=args.actual_grams,
                rework_reason=args.rework_reason,
                qa_note=args.qa_note,
                verified_by=args.verified_by,
                create_rework_job=bool(args.create_rework_job),
                notify_captain_mech_lead=notify_leads,
                actor=args.actor_feishu_id,
            )
        if sub == "import-manifest":
            return db.import_manifest(
                manifest_path=args.path,
                batch_id=args.batch_id,
                actor=args.actor_feishu_id,
            )

    if grp == "spool":
        if sub == "list":
            return db.list_spools()
        if sub == "add":
            return db.add_spool(
                material_type=args.material_type,
                spool_id=args.spool_id,
                filament_subtype=args.filament_subtype,
                brand=args.brand,
                color=args.color,
                color_hex=args.color_hex,
                initial_grams=args.initial_grams,
                remaining_grams=args.remaining_grams,
                low_threshold_grams=args.low_threshold_grams,
                status=args.status,
                mounted_printer_id=args.mounted_printer_id,
                location=args.location,
                actor=args.actor_feishu_id,
            )
        if sub == "adjust":
            sid = _require_id(args.spool_id_opt, args.spool_id_pos, "spool_id")
            return db.adjust_spool(
                sid,
                delta_grams=args.delta_grams,
                remaining_grams=args.remaining_grams,
                reason=args.reason,
                actor=args.actor_feishu_id,
            )
        if sub == "mount":
            sid = _require_id(args.spool_id_opt, args.spool_id_pos, "spool_id")
            if args.unmount:
                return db.update_spool(sid, mounted_printer_id=None, actor=args.actor_feishu_id)
            if not args.printer_id:
                raise ValidationError("挂载料盘必须提供 --printer-id（或使用 --unmount 卸载）")
            return db.update_spool(
                sid, mounted_printer_id=args.printer_id, actor=args.actor_feishu_id
            )

    if grp == "ticket":
        if sub == "create":
            recipients = list(args.to_member_id) + _split_csv_list(args.to_member_ids)
            return db.create_work_order(
                title=args.title,
                kind=args.kind,
                severity=args.severity,
                printer_id=args.printer_id,
                job_id=args.job_id,
                description=args.description,
                to_member_ids=recipients,
                actor=args.actor_feishu_id,
            )
        if sub == "list":
            return db.list_work_orders(status=args.status, printer_id=args.printer_id)
        if sub == "update":
            tid = _require_id(args.ticket_id_opt, args.ticket_id_pos, "ticket_id")
            fields = {
                key: getattr(args, key)
                for key in ("status", "severity", "resolution_note", "description", "title")
                if getattr(args, key) is not None
            }
            return db.update_work_order(tid, actor=args.actor_feishu_id, **fields)

    if grp == "member":
        if sub == "list":
            return db.list_members()
        if sub == "upsert":
            roles = list(args.role) + _split_csv_list(args.roles)
            if not roles:
                roles = ["viewer"]
            tags = _split_csv_list(args.tags)
            return db.upsert_member(
                feishu_id=args.feishu_id,
                display_name=args.display_name,
                roles=roles,
                tags=tags,
                active=not bool(args.inactive),
                actor=args.actor_feishu_id,
            )
        if sub == "set-role":
            fid = _require_id(args.feishu_id_opt, args.feishu_id_pos, "feishu_id")
            roles = list(args.role) + _split_csv_list(args.roles)
            if not roles:
                raise ValidationError("必须通过 --roles 或 --role 指定至少一个角色")
            return db.set_member_roles(fid, roles, actor=args.actor_feishu_id)

    if grp == "telemetry":
        if sub == "ingest":
            if args.file:
                payload = json.loads(args.file.read_text(encoding="utf-8"))
            elif args.json_data:
                payload = json.loads(args.json_data)
            else:
                raw_stdin = sys.stdin.read()
                if not raw_stdin.strip():
                    raise ValidationError("必须提供 --file、--json-data 或标准输入 JSON")
                payload = json.loads(raw_stdin)
            return ingest_telemetry(db, payload, printer_id=args.printer_id)
        if sub == "poll":
            return poll_bambu(db, db.config)
        if sub == "demo-tick":
            return demo_tick(db)

    if grp == "card" and sub == "build":
        return build_card(db, args.kind, args.id)

    if grp == "feishu" and sub == "sync-menu":
        return sync_feishu_group_menu(
            db.config,
            base_url=args.base_url,
            dry_run=not bool(args.apply),
        )

    if grp == "callback" and sub == "handle":
        return db.handle_callback(
            action=args.action,
            entity_id=args.entity_id,
            version=args.version,
            idempotency_key=args.idempotency_key,
            actor_feishu_id=args.actor_feishu_id,
            conversation_id=args.conversation_id,
        )

    raise ValidationError("不支持的子命令")


def _remote_request(
    config: dict[str, Any],
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    query: dict[str, str] | None = None,
    actor: str = "",
    timeout: float = 15.0,
) -> Any:
    base = str(config.get("remote_api_url") or "").strip().rstrip("/")
    url = f"{base}{path}"
    if query:
        filtered = {k: v for k, v in query.items() if v is not None and v != ""}
        if filtered:
            url += "?" + urllib.parse.urlencode(filtered)
    headers: dict[str, str] = {}
    token = str(config.get("api_token") or (config.get("auth") or {}).get("api_token") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if actor:
        headers["X-LabMem-Actor"] = actor
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_body) if err_body else {}
        except json.JSONDecodeError:
            err_json = {}
        msg = err_json.get("error") if isinstance(err_json, dict) else None
        raise PrintOpsError(msg or f"远端 API HTTP {exc.code}：{err_body}", status_code=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise PrintOpsError(f"连接远端控制台失败：{exc}", status_code=502) from exc
    if isinstance(parsed, dict):
        if parsed.get("ok") is False:
            raise PrintOpsError(str(parsed.get("error") or "远端操作失败"))
        return parsed["data"] if "data" in parsed else parsed
    return parsed


def _remote_dispatch(config: dict[str, Any], args: argparse.Namespace) -> Any:
    grp = args.group
    sub = getattr(args, "subcommand", None)
    q = urllib.parse.quote

    if grp == "fleet" and sub == "status":
        return _remote_request(config, "GET", "/api/fleet")

    if grp == "printer" and sub == "plate":
        return _remote_request(
            config,
            "POST",
            f"/api/printers/{q(args.printer_id, safe='')}/plate",
            body={
                "plate_status": args.plate_status,
                "note": args.note,
                "notify_captain_mech_lead": bool(args.notify_leads),
            },
            actor=args.actor_feishu_id,
        )

    if grp == "printer" and sub == "set-filament":
        pid = _require_id(args.printer_id_opt, args.printer_id_pos, "printer_id")
        return _remote_request(
            config,
            "POST",
            f"/api/printers/{q(pid, safe='')}/filament",
            body={
                "material_type": args.material_type,
                "filament_subtype": args.filament_subtype,
                "color": args.color,
                "color_hex": args.color_hex,
                "spool_id": args.spool_id,
                "source": "manual",
            },
            actor=args.actor_feishu_id,
        )

    if grp == "job":
        if sub == "create":
            return _remote_request(
                config,
                "POST",
                "/api/jobs",
                body={
                    "title": args.title,
                    "printer_id": args.printer_id,
                    "part_code": args.part_code,
                    "priority": args.priority,
                    "material_type": args.material_type,
                    "filament_subtype": args.filament_subtype,
                    "spool_id": args.spool_id,
                    "estimated_grams": args.estimated_grams,
                    "estimated_min": args.estimated_min,
                    "plate_name": args.plate_name,
                    "plate_index": args.plate_index,
                    "plate_total": args.plate_total,
                    "batch_id": args.batch_id,
                    "threemf_path": args.threemf_path,
                    "preview_image_path": args.preview_image_path,
                    "vehicle": args.vehicle,
                    "subsystem": args.subsystem,
                    "revision": args.revision,
                    "assigned_to": args.assigned_to,
                    "notes": args.notes,
                },
                actor=args.actor_feishu_id,
            )
        if sub == "list":
            return _remote_request(
                config,
                "GET",
                "/api/jobs",
                query={"printer_id": args.printer_id or "", "status": args.status or ""},
            )
        if sub == "move":
            jid = _require_id(args.job_id_opt, args.job_id_pos, "job_id")
            return _remote_request(
                config,
                "POST",
                f"/api/jobs/{q(jid, safe='')}/move",
                body={"direction": args.direction, "queue_order": args.queue_order},
                actor=args.actor_feishu_id,
            )
        if sub == "update":
            jid = _require_id(args.job_id_opt, args.job_id_pos, "job_id")
            fields = {
                key: getattr(args, key)
                for key in (
                    "title", "part_code", "printer_id", "priority", "material_type",
                    "filament_subtype", "spool_id", "estimated_grams", "actual_grams",
                    "estimated_min", "plate_name", "threemf_path", "preview_image_path",
                    "vehicle", "subsystem", "revision", "assigned_to", "qa_note", "notes",
                )
                if getattr(args, key) is not None
            }
            return _remote_request(
                config,
                "PATCH",
                f"/api/jobs/{q(jid, safe='')}",
                body=fields,
                actor=args.actor_feishu_id,
            )
        if sub == "status":
            jid = _require_id(args.job_id_opt, args.job_id_pos, "job_id")
            body: dict[str, Any] = {
                "status": args.status,
                "actual_grams": args.actual_grams,
                "rework_reason": args.rework_reason,
                "qa_note": args.qa_note,
                "verified_by": args.verified_by,
                "create_rework_job": bool(args.create_rework_job),
            }
            if args.no_notify_leads:
                body["notify_captain_mech_lead"] = False
            return _remote_request(
                config,
                "POST",
                f"/api/jobs/{q(jid, safe='')}/status",
                body=body,
                actor=args.actor_feishu_id,
            )
        if sub == "import-manifest":
            raw_text = args.path.read_text(encoding="utf-8")
            body = {"batch_id": args.batch_id}
            if args.path.suffix.lower() == ".csv":
                body["csv_text"] = raw_text
            else:
                body["manifest"] = json.loads(raw_text)
            return _remote_request(
                config,
                "POST",
                "/api/jobs/import-manifest",
                body=body,
                actor=args.actor_feishu_id,
            )

    if grp == "spool":
        if sub == "list":
            return _remote_request(config, "GET", "/api/spools")
        if sub == "add":
            return _remote_request(
                config,
                "POST",
                "/api/spools",
                body={
                    "material_type": args.material_type,
                    "spool_id": args.spool_id,
                    "filament_subtype": args.filament_subtype,
                    "brand": args.brand,
                    "color": args.color,
                    "color_hex": args.color_hex,
                    "initial_grams": args.initial_grams,
                    "remaining_grams": args.remaining_grams,
                    "low_threshold_grams": args.low_threshold_grams,
                    "status": args.status,
                    "mounted_printer_id": args.mounted_printer_id,
                    "location": args.location,
                },
                actor=args.actor_feishu_id,
            )
        if sub == "adjust":
            sid = _require_id(args.spool_id_opt, args.spool_id_pos, "spool_id")
            return _remote_request(
                config,
                "POST",
                f"/api/spools/{q(sid, safe='')}/adjust",
                body={
                    "delta_grams": args.delta_grams,
                    "remaining_grams": args.remaining_grams,
                    "reason": args.reason,
                },
                actor=args.actor_feishu_id,
            )
        if sub == "mount":
            sid = _require_id(args.spool_id_opt, args.spool_id_pos, "spool_id")
            if args.unmount:
                return _remote_request(
                    config,
                    "PATCH",
                    f"/api/spools/{q(sid, safe='')}",
                    body={"mounted_printer_id": None},
                    actor=args.actor_feishu_id,
                )
            if not args.printer_id:
                raise ValidationError("挂载料盘必须提供 --printer-id（或使用 --unmount 卸载）")
            return _remote_request(
                config,
                "PATCH",
                f"/api/spools/{q(sid, safe='')}",
                body={"mounted_printer_id": args.printer_id},
                actor=args.actor_feishu_id,
            )

    if grp == "ticket":
        if sub == "create":
            recipients = list(args.to_member_id) + _split_csv_list(args.to_member_ids)
            return _remote_request(
                config,
                "POST",
                "/api/work-orders",
                body={
                    "title": args.title,
                    "kind": args.kind,
                    "severity": args.severity,
                    "printer_id": args.printer_id,
                    "job_id": args.job_id,
                    "description": args.description,
                    "to_member_ids": recipients,
                },
                actor=args.actor_feishu_id,
            )
        if sub == "list":
            return _remote_request(
                config,
                "GET",
                "/api/work-orders",
                query={"status": args.status or "", "printer_id": args.printer_id or ""},
            )
        if sub == "update":
            tid = _require_id(args.ticket_id_opt, args.ticket_id_pos, "ticket_id")
            fields = {
                key: getattr(args, key)
                for key in ("status", "severity", "resolution_note", "description", "title")
                if getattr(args, key) is not None
            }
            return _remote_request(
                config,
                "PATCH",
                f"/api/work-orders/{q(tid, safe='')}",
                body=fields,
                actor=args.actor_feishu_id,
            )

    if grp == "member":
        if sub == "list":
            return _remote_request(config, "GET", "/api/members")
        if sub == "upsert":
            roles = list(args.role) + _split_csv_list(args.roles) or ["viewer"]
            tags = _split_csv_list(args.tags)
            return _remote_request(
                config,
                "POST",
                "/api/members",
                body={
                    "feishu_id": args.feishu_id,
                    "display_name": args.display_name,
                    "roles": roles,
                    "tags": tags,
                    "active": not bool(args.inactive),
                },
                actor=args.actor_feishu_id,
            )
        if sub == "set-role":
            fid = _require_id(args.feishu_id_opt, args.feishu_id_pos, "feishu_id")
            roles = list(args.role) + _split_csv_list(args.roles)
            if not roles:
                raise ValidationError("必须通过 --roles 或 --role 指定至少一个角色")
            return _remote_request(
                config,
                "PATCH",
                f"/api/members/{q(fid, safe='')}/roles",
                body={"roles": roles},
                actor=args.actor_feishu_id,
            )

    if grp == "telemetry":
        if sub == "ingest":
            if args.file:
                payload = json.loads(args.file.read_text(encoding="utf-8"))
            elif args.json_data:
                payload = json.loads(args.json_data)
            else:
                raw_stdin = sys.stdin.read()
                if not raw_stdin.strip():
                    raise ValidationError("必须提供 --file、--json-data 或标准输入 JSON")
                payload = json.loads(raw_stdin)
            return _remote_request(
                config,
                "POST",
                "/api/telemetry/ingest",
                body=payload,
                query={"printer_id": args.printer_id or ""},
            )
        if sub == "poll":
            return _remote_request(config, "POST", "/api/telemetry/poll-bambu", body={})
        if sub == "demo-tick":
            return _remote_request(config, "POST", "/api/telemetry/demo-tick", body={})

    if grp == "card" and sub == "build":
        return _remote_request(
            config,
            "GET",
            "/api/feishu/card",
            query={"kind": args.kind, "id": args.id or ""},
        )

    if grp == "callback" and sub == "handle":
        return _remote_request(
            config,
            "POST",
            "/api/callback",
            body={
                "action": args.action,
                "entity_id": args.entity_id,
                "version": args.version,
                "idempotency_key": args.idempotency_key,
                "actor_feishu_id": args.actor_feishu_id,
                "conversation_id": args.conversation_id,
            },
            actor=args.actor_feishu_id,
        )

    raise ValidationError("不支持的远端转发子命令")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.group == "serve":
        serve_forever(
            config_path=args.config,
            host=args.host,
            port=args.port,
            poll_interval=args.poll_interval,
        )
        return 0

    db: PrintOpsDB | None = None
    try:
        cfg = load_config(args.config)
        if cfg.get("remote_api_url") and args.group not in ("serve", "feishu"):
            result = _remote_dispatch(cfg, args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        db = PrintOpsDB(cfg)
        result = _dispatch(db, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (PrintOpsError, json.JSONDecodeError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())

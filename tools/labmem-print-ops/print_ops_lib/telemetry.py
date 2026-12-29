"""Bambu telemetry ingestion, AMS filament sync, file/Sentinel polling, and demo simulation."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request

from . import NotFoundError, ValidationError, utc_iso
from .db import PrintOpsDB, normalize_printer_id

GCODE_STATE_TO_PRINTER_STATE: dict[str, str] = {
    "RUNNING": "PRINTING",
    "PRINTING": "PRINTING",
    "FINISH": "WAIT_PLATE_SWAP",
    "FINISHED": "WAIT_PLATE_SWAP",
    "PAUSE": "PAUSED",
    "PAUSED": "PAUSED",
    "FAILED": "FAILED",
    "IDLE": "IDLE",
    "READY": "IDLE",
    "PREPARE": "PRINTING",
    "SLICING": "PRINTING",
}


def _extract_print_section(payload: dict[str, Any]) -> dict[str, Any]:
    nested = payload.get("print")
    raw = payload.get("raw")
    merged: dict[str, Any] = {}
    if isinstance(raw, dict):
        merged.update(raw)
    if isinstance(nested, dict):
        for k, v in nested.items():
            if v is not None:
                merged[k] = v
    if merged:
        return merged
    return payload


def _first_present(mapping: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _normalize_hex_color(raw: Any, fallback: str = "#94a3b8") -> str:
    txt = str(raw or "").strip().lstrip("#")
    if len(txt) >= 6 and all(ch in "0123456789abcdefABCDEF" for ch in txt[:6]):
        return f"#{txt[:6].upper()}"
    return fallback


def _safe_int(val: Any, default: int | None = None) -> int | None:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _extract_ams_and_active_filament(
    payload: dict[str, Any],
    print_block: dict[str, Any],
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    """Parse Bambu MQTT `ams` / `vt_tray` / `tray_now` or explicit REST active filament fields."""
    explicit_trays = payload.get("ams_trays")
    if isinstance(explicit_trays, list):
        trays_out = [dict(t) for t in explicit_trays if isinstance(t, dict)]
    else:
        trays_out = None

    ams_obj = print_block.get("ams")
    vt_tray = print_block.get("vt_tray")
    tray_now_raw = None
    if isinstance(ams_obj, dict):
        tray_now_raw = ams_obj.get("tray_now")
    if tray_now_raw is None:
        tray_now_raw = print_block.get("tray_now")
    tray_now = str(tray_now_raw).strip() if tray_now_raw is not None else ""

    parsed_trays: list[dict[str, Any]] = []
    if isinstance(ams_obj, dict) and isinstance(ams_obj.get("ams"), list):
        for unit in ams_obj["ams"]:
            if not isinstance(unit, dict):
                continue
            unit_id = _safe_int(unit.get("id"), 0) or 0
            unit_letter = chr(ord("A") + (unit_id % 26))
            for idx, tray in enumerate(unit.get("tray") or []):
                if not isinstance(tray, dict):
                    continue
                local_id = _safe_int(tray.get("id"), idx)
                if local_id is None:
                    local_id = idx
                global_tid = str(unit_id * 4 + local_id)
                tray_type = str(tray.get("tray_type") or "").strip().upper()
                sub_brands = str(tray.get("tray_sub_brands") or "").strip()
                if not tray_type and not sub_brands:
                    continue
                remain_val = _safe_int(tray.get("remain"))
                sub_clean = "" if sub_brands.casefold() == tray_type.casefold() else sub_brands
                parsed_trays.append(
                    {
                        "slot": f"AMS-{unit_letter}{local_id + 1}",
                        "tray_id": global_tid,
                        "source": "ams",
                        "tray_type": tray_type,
                        "tray_sub_brands": sub_clean,
                        "color_hex": _normalize_hex_color(tray.get("tray_color")),
                        "remain_pct": remain_val if remain_val is not None and remain_val >= 0 else None,
                        "is_active": tray_now == global_tid,
                    }
                )

    if isinstance(vt_tray, dict):
        vt_type = str(vt_tray.get("tray_type") or "").strip().upper()
        vt_sub = str(vt_tray.get("tray_sub_brands") or "").strip()
        tag_uid = str(vt_tray.get("tag_uid") or "").strip()
        if vt_type or vt_sub:
            remain_val = _safe_int(vt_tray.get("remain"))
            if remain_val is not None and (
                remain_val < 0
                or (remain_val == 0 and tag_uid in ("", "0", "0000000000000000"))
            ):
                remain_val = None
            vt_sub_clean = "" if vt_sub.casefold() == vt_type.casefold() else vt_sub
            parsed_trays.append(
                {
                    "slot": "EXT",
                    "tray_id": "254",
                    "source": "vt_tray",
                    "tray_type": vt_type,
                    "tray_sub_brands": vt_sub_clean,
                    "color_hex": _normalize_hex_color(vt_tray.get("tray_color")),
                    "remain_pct": remain_val,
                    "is_active": tray_now == "254" or (not parsed_trays and tray_now not in ("255", "")),
                }
            )

    final_trays = trays_out if trays_out is not None else (parsed_trays if parsed_trays else None)

    detected_filament: dict[str, Any] | None = None
    explicit_mat = str(payload.get("active_material") or "").strip().upper()
    if explicit_mat:
        detected_filament = {
            "material_type": explicit_mat,
            "filament_subtype": str(payload.get("active_filament_subtype") or payload.get("filament_subtype") or "").strip(),
            "color": str(payload.get("active_color") or "").strip(),
            "color_hex": _normalize_hex_color(payload.get("active_color_hex"), "#94a3b8"),
            "source": str(payload.get("active_filament_source") or "bambu_studio").strip(),
        }
    elif final_trays:
        active_tray = next((t for t in final_trays if t.get("is_active") and t.get("tray_type")), None)
        if active_tray is None and len(final_trays) == 1 and final_trays[0].get("tray_type"):
            active_tray = final_trays[0]
        if active_tray and str(active_tray.get("tray_type") or "").strip():
            detected_filament = {
                "material_type": str(active_tray["tray_type"]).strip().upper(),
                "filament_subtype": str(active_tray.get("tray_sub_brands") or "").strip(),
                "color_hex": str(active_tray.get("color_hex") or "#94a3b8"),
                "source": "bambu_studio",
            }

    return final_trays, detected_filament


def normalize_telemetry_payload(
    payload: dict[str, Any],
    existing_printer: dict[str, Any],
) -> tuple[dict[str, Any], str, str | None, dict[str, Any] | None, list[dict[str, Any]] | None, dict[str, Any]]:
    """Normalize Bambu/Sentinel/REST telemetry into `(telemetry, next_state, next_plate, active_filament, ams_trays, history_sample)`."""
    if not isinstance(payload, dict):
        raise ValidationError("遥测数据必须为 JSON 对象")

    print_block = _extract_print_section(payload)
    available = payload.get("available")
    if available is None:
        available = True
    available_bool = bool(available)

    raw_gcode = str(
        _first_present(print_block, "gcode_state", "state")
        or _first_present(payload, "gcode_state", "state")
        or ("IDLE" if available_bool else "OFFLINE")
    ).strip().upper()

    # A partial update can identify a new plate before its first percentage arrives.
    # Keep a missing value distinct from a genuine 0% sample.
    raw_percent = _first_present(print_block, "mc_percent", "progress_pct")
    if raw_percent is None:
        raw_percent = _first_present(payload, "mc_percent", "progress_pct")
    mc_percent = _safe_int(raw_percent)
    layer_num = _safe_int(
        _first_present(print_block, "layer_num") or _first_present(payload, "layer_num"),
        0,
    ) or 0
    total_layer_num = _safe_int(
        _first_present(print_block, "total_layer_num") or _first_present(payload, "total_layer_num"),
        0,
    ) or 0
    nozzle_temper = round(
        _safe_float(
            _first_present(print_block, "nozzle_temper", "nozzle_temp")
            or _first_present(payload, "nozzle_temper", "nozzle_temp"),
            0.0,
        ),
        2,
    )
    nozzle_target = round(
        _safe_float(
            _first_present(print_block, "nozzle_target_temper", "nozzle_target")
            or _first_present(payload, "nozzle_target_temper", "nozzle_target"),
            0.0,
        ),
        2,
    )
    bed_temper = round(
        _safe_float(
            _first_present(print_block, "bed_temper", "bed_temp")
            or _first_present(payload, "bed_temper", "bed_temp"),
            0.0,
        ),
        2,
    )
    bed_target = round(
        _safe_float(
            _first_present(print_block, "bed_target_temper", "bed_target")
            or _first_present(payload, "bed_target_temper", "bed_target"),
            0.0,
        ),
        2,
    )
    chamber_temper = round(
        _safe_float(
            _first_present(print_block, "chamber_temper", "chamber_temp")
            or _first_present(payload, "chamber_temper", "chamber_temp"),
            0.0,
        ),
        1,
    )
    raw_rem_min = _first_present(print_block, "remaining_min", "mc_remaining_time")
    if raw_rem_min is None:
        raw_rem_min = _first_present(payload, "remaining_min", "mc_remaining_time")
    remaining_min = max(0, _safe_int(raw_rem_min, 0) or 0) if raw_rem_min is not None else None

    subtask_name = next(
        (name for block in (print_block, payload) for key in ("subtask_name", "gcode_file")
         if (name := str(block.get(key) or "").strip())),
        "",
    )
    channel = str(payload.get("channel") or "").strip()
    dev_id = str(payload.get("dev_id") or payload.get("device_id") or print_block.get("dev_id") or "").strip()
    hms = print_block.get("hms") if isinstance(print_block.get("hms"), list) else []
    print_error = _safe_int(print_block.get("print_error"), 0) or 0
    updated_at = str(payload.get("updated_at") or utc_iso())

    ams_trays, detected_filament = _extract_ams_and_active_filament(payload, print_block)

    normalized_print = {
        "mc_percent": mc_percent,
        "layer_num": layer_num,
        "total_layer_num": total_layer_num,
        "nozzle_temper": nozzle_temper,
        "nozzle_target_temper": nozzle_target,
        "bed_temper": bed_temper,
        "bed_target_temper": bed_target,
        "chamber_temper": chamber_temper,
        "gcode_state": raw_gcode,
        "subtask_name": subtask_name,
    }

    telemetry: dict[str, Any] = {
        "available": available_bool,
        "source": str(payload.get("source") or "bambu_telemetry"),
        "channel": channel,
        "dev_id": dev_id,
        "updated_at": updated_at,
        **normalized_print,
        "progress_pct": mc_percent,
        "nozzle_temp": nozzle_temper,
        "nozzle_target": nozzle_target,
        "bed_temp": bed_temper,
        "bed_target": bed_target,
        "chamber_temp": chamber_temper,
        "remaining_min": remaining_min,
        "hms": hms,
        "print_error": print_error,
        "print": normalized_print,
    }

    current_state = str(existing_printer.get("state") or "IDLE")
    current_plate = str(existing_printer.get("plate_status") or "CLEAR")
    next_plate: str | None = None

    if current_state == "MAINTENANCE":
        mapped_state = "MAINTENANCE"
    elif not available_bool:
        mapped_state = "OFFLINE"
    else:
        mapped_state = GCODE_STATE_TO_PRINTER_STATE.get(raw_gcode, current_state)
        if mapped_state == "WAIT_PLATE_SWAP":
            next_plate = "NEEDS_SWAP"
        elif mapped_state == "IDLE" and (
            current_state == "WAIT_PLATE_SWAP" or current_plate == "NEEDS_SWAP"
        ):
            mapped_state = "WAIT_PLATE_SWAP"
        elif mapped_state == "PRINTING" and current_plate == "CLEAR":
            next_plate = "OCCUPIED"

    history_sample = {
        "ts": updated_at,
        "nozzle_temp": nozzle_temper,
        "bed_temp": bed_temper,
        "progress_pct": mc_percent,
        "state": mapped_state,
    }
    return telemetry, mapped_state, next_plate, detected_filament, ams_trays, history_sample


def _resolve_device_target(db: PrintOpsDB, raw_key: str, entry: dict[str, Any] | None = None) -> str:
    """Resolve printer ID from explicit ID, alias, bambu_device_id, device_id_map, or known SN prefix."""
    candidates: list[str] = [str(raw_key or "").strip()]
    if isinstance(entry, dict):
        for k in ("printer_id", "dev_id", "device_id"):
            val = str(entry.get(k) or "").strip()
            if val and val not in candidates:
                candidates.insert(0, val)

    printers = db.list_printers()
    by_bambu_id = {
        str(p.get("bambu_device_id") or "").strip(): p["printer_id"]
        for p in printers
        if str(p.get("bambu_device_id") or "").strip()
    }
    dev_map = db.config.get("device_id_map") or {}

    for cand in candidates:
        if not cand:
            continue
        if cand in by_bambu_id:
            return by_bambu_id[cand]
        if cand in dev_map:
            return normalize_printer_id(dev_map[cand])
        try:
            return db.get_printer(cand)["printer_id"]
        except NotFoundError:
            pass

    for cand in candidates:
        upper = cand.upper()
        if upper.startswith("01P"):
            return "P1S"
        if upper.startswith(("039", "03W")):
            return "A1"
        if upper.startswith("094"):
            return "H2S"

    return str(raw_key or "")


def ingest_telemetry(
    db: PrintOpsDB,
    payload: dict[str, Any],
    *,
    printer_id: str | None = None,
) -> dict[str, Any]:
    """Ingest single-printer or multi-printer fleet telemetry JSON into `PrintOpsDB`."""
    if not isinstance(payload, dict):
        raise ValidationError("遥测载荷必须为 JSON 对象")

    if "printers" in payload and isinstance(payload["printers"], dict):
        updated: list[dict[str, Any]] = []
        for raw_pid, raw_entry in payload["printers"].items():
            if not isinstance(raw_entry, dict):
                raise ValidationError(f"打印机 {raw_pid} 的遥测条目格式无效")
            target_pid = _resolve_device_target(db, str(raw_pid), raw_entry)
            existing = db.get_printer(target_pid)
            tel, next_state, next_plate, filament, trays, sample = normalize_telemetry_payload(
                raw_entry, existing
            )
            updated.append(
                db.save_printer_telemetry(
                    existing["printer_id"],
                    telemetry=tel,
                    next_state=next_state,
                    next_plate_status=next_plate,
                    active_filament=filament,
                    ams_trays=trays,
                    history_sample=sample,
                )
            )
        return {
            "fleet": True,
            "updated_count": len(updated),
            "printers": updated,
        }

    if printer_id is not None:
        raw_target = printer_id
    elif "printer_id" in payload:
        raw_target = str(payload.get("printer_id") or "")
    elif "dev_id" in payload or "device_id" in payload:
        raw_target = str(payload.get("dev_id") or payload.get("device_id") or "")
    else:
        raw_target = db.bambu_default_printer_id

    if not str(raw_target).strip():
        raise NotFoundError("打印机不存在：未指定 printer_id")

    resolved_pid = _resolve_device_target(db, str(raw_target), payload)
    existing = db.get_printer(resolved_pid)
    tel, next_state, next_plate, filament, trays, sample = normalize_telemetry_payload(
        payload, existing
    )
    return db.save_printer_telemetry(
        existing["printer_id"],
        telemetry=tel,
        next_state=next_state,
        next_plate_status=next_plate,
        active_filament=filament,
        ams_trays=trays,
        history_sample=sample,
    )


def _read_json_file(path_str: str) -> tuple[dict[str, Any] | None, str | None]:
    path = Path(path_str)
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, f"遥测文件根节点不是 JSON 对象：{path}"
        return data, None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"读取遥测文件失败（{path.name}）：{exc}"


def _fetch_sentinel_status(base_url: str, timeout: float = 1.5) -> dict[str, Any] | None:
    if not base_url:
        return None
    req = urllib.request.Request(base_url.rstrip("/") + "/status", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def poll_bambu(
    db: PrintOpsDB,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Poll `bambu_fleet_path`, `sentinel_core_url` (read-only), and/or `bambu_status_path`."""
    cfg = config or db.config
    updated_printers: list[dict[str, Any]] = []
    sources: list[str] = []
    errors: list[str] = []

    fleet_path = str(cfg.get("bambu_fleet_path") or "").strip()
    if fleet_path:
        data, err = _read_json_file(fleet_path)
        if err:
            errors.append(err)
        elif data is not None:
            res = ingest_telemetry(db, data)
            updated_printers.extend(res.get("printers") or [])
            sources.append(fleet_path)

    sentinel_url = str(cfg.get("sentinel_core_url") or "").strip()
    if sentinel_url:
        sdata = _fetch_sentinel_status(sentinel_url)
        if sdata and sdata.get("available"):
            default_pid = str(cfg.get("bambu_default_printer_id") or db.bambu_default_printer_id)
            has_id = any(k in sdata for k in ("printer_id", "dev_id", "device_id"))
            printer = ingest_telemetry(
                db, sdata, printer_id=None if has_id else default_pid
            )
            updated_printers.append(printer)
            sources.append(sentinel_url)

    status_path = str(cfg.get("bambu_status_path") or "").strip()
    if status_path:
        data, err = _read_json_file(status_path)
        if err:
            errors.append(err)
        elif data is not None:
            default_pid = str(cfg.get("bambu_default_printer_id") or db.bambu_default_printer_id)
            has_id = any(k in data for k in ("printer_id", "dev_id", "device_id"))
            printer = ingest_telemetry(
                db, data, printer_id=None if has_id else default_pid
            )
            updated_printers.append(printer)
            sources.append(status_path)

    return {
        "available": bool(sources),
        "updated_count": len(updated_printers),
        "printers": updated_printers,
        "sources": sources,
        "errors": errors,
        "updated_at": utc_iso(),
    }


_DEMO_PROFILES: dict[str, dict[str, Any]] = {
    "P1S": {"nozzle_target": 255.0, "bed_target": 95.0, "chamber_temp": 38.5, "step": 14, "total_layers": 320, "idle_mode": False},
    "H2S": {"nozzle_target": 245.0, "bed_target": 75.0, "chamber_temp": 32.0, "step": 11, "total_layers": 260, "idle_mode": False},
    "A1": {"nozzle_target": 235.0, "bed_target": 65.0, "chamber_temp": 26.5, "step": 9, "total_layers": 200, "idle_mode": True},
}


def demo_tick(db: PrintOpsDB) -> dict[str, Any]:
    """Advance realistic simulated progress and temperatures across all printers without overriding filaments."""
    printers = db.list_printers()
    updated: list[dict[str, Any]] = []
    now = utc_iso()

    for idx, printer in enumerate(printers):
        pid = printer["printer_id"]
        state = printer["state"]
        prev = printer.get("telemetry") or {}
        profile = _DEMO_PROFILES.get(
            pid,
            {"nozzle_target": 240.0, "bed_target": 70.0, "chamber_temp": 28.0, "step": 10, "total_layers": 220, "idle_mode": False},
        )
        total_layers = int(prev.get("total_layer_num") or profile["total_layers"])

        if state in ("WAIT_PLATE_SWAP", "MAINTENANCE", "OFFLINE", "FAILED", "PAUSED"):
            gcode_state = {
                "WAIT_PLATE_SWAP": "FINISH",
                "PAUSED": "PAUSE",
                "FAILED": "FAILED",
            }.get(state, "IDLE")
            prev_pct = int(prev.get("mc_percent") or (100 if state == "WAIT_PLATE_SWAP" else 0))
            nozzle_temp = 44.0 if state == "WAIT_PLATE_SWAP" else float(prev.get("nozzle_temper") or 32.0)
            bed_temp = 35.0 if state == "WAIT_PLATE_SWAP" else float(prev.get("bed_temper") or 28.0)
            payload = {
                "available": state != "OFFLINE",
                "source": "demo_tick",
                "updated_at": now,
                "print": {
                    "mc_percent": prev_pct,
                    "layer_num": total_layers if state == "WAIT_PLATE_SWAP" else int(prev.get("layer_num") or 0),
                    "total_layer_num": total_layers,
                    "nozzle_temper": nozzle_temp,
                    "nozzle_target_temper": 0.0,
                    "bed_temper": bed_temp,
                    "bed_target_temper": 0.0,
                    "chamber_temper": profile["chamber_temp"],
                    "remaining_min": 0 if state == "WAIT_PLATE_SWAP" else prev.get("remaining_min"),
                    "gcode_state": gcode_state,
                },
            }
            updated.append(ingest_telemetry(db, payload, printer_id=pid))
            continue

        if state == "IDLE" and profile.get("idle_mode") and not printer.get("active_job_id"):
            jitter = (idx % 3) * 1.2
            payload = {
                "available": True,
                "source": "demo_tick",
                "updated_at": now,
                "print": {
                    "mc_percent": 0,
                    "layer_num": 0,
                    "total_layer_num": total_layers,
                    "nozzle_temper": round(38.4 + jitter, 1),
                    "nozzle_target_temper": 0.0,
                    "bed_temper": round(30.2 + jitter, 1),
                    "bed_target_temper": 0.0,
                    "chamber_temper": profile["chamber_temp"],
                    "remaining_min": None,
                    "gcode_state": "IDLE",
                },
            }
            updated.append(ingest_telemetry(db, payload, printer_id=pid))
            continue

        prev_pct = int(prev.get("mc_percent") or (18 + idx * 17))
        next_pct = prev_pct + int(profile["step"])
        if next_pct > 96:
            next_pct = 12 + idx * 7
        next_layer = max(1, min(total_layers, round(total_layers * next_pct / 100.0)))
        nozzle_target = float(profile["nozzle_target"])
        bed_target = float(profile["bed_target"])
        offset = ((next_pct % 5) - 2) * 0.25
        active_job = printer.get("active_job") or {}
        total_est_min = int(active_job.get("estimated_min") or 120)
        rem_min = max(1, round(total_est_min * (100 - next_pct) / 100.0))
        payload = {
            "available": True,
            "source": "demo_tick",
            "updated_at": now,
            "print": {
                "mc_percent": next_pct,
                "layer_num": next_layer,
                "total_layer_num": total_layers,
                "nozzle_temper": round(nozzle_target + offset, 2),
                "nozzle_target_temper": nozzle_target,
                "bed_temper": round(bed_target + offset * 0.5, 2),
                "bed_target_temper": bed_target,
                "chamber_temper": profile["chamber_temp"],
                "remaining_min": rem_min,
                "subtask_name": active_job.get("plate_name") or active_job.get("title") or f"{pid}_plate_demo",
                "gcode_state": "RUNNING",
            },
        }
        updated.append(ingest_telemetry(db, payload, printer_id=pid))

    return {
        "updated_count": len(updated),
        "printers": updated,
        "updated_at": now,
    }

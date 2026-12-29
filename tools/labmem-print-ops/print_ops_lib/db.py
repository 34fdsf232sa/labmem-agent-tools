"""SQLite WAL persistence, seeding, and core domain logic for `labmem-print-ops`."""

from __future__ import annotations

import copy
import csv
from datetime import datetime
import io
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any

from . import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    utc_day_tag,
    utc_iso,
)
from .rbac import (
    VIEWER_ACTOR,
    can_manage_dispatch,
    can_manage_system,
    can_manage_consumables,
    can_report_outcome,
    can_report_plate_swap,
    can_send_any_work_order,
    can_send_keeper_work_order,
    can_update_work_order,
    is_lead_member,
    normalize_roles,
    permissions_for_actor,
    require,
    validate_keeper_recipients,
)

VALID_PRINTER_STATES: tuple[str, ...] = (
    "IDLE",
    "PRINTING",
    "PAUSED",
    "FAILED",
    "WAIT_PLATE_SWAP",
    "OFFLINE",
    "MAINTENANCE",
)
VALID_PLATE_STATUSES: tuple[str, ...] = ("CLEAR", "OCCUPIED", "NEEDS_SWAP")
VALID_SPOOL_STATUSES: tuple[str, ...] = ("mounted", "in_stock", "drying", "low", "empty")
VALID_JOB_PRIORITIES: tuple[str, ...] = ("urgent", "high", "normal", "low")
VALID_JOB_STATUSES: tuple[str, ...] = (
    "queued",
    "printing",
    "succeeded",
    "rework_required",
    "cancelled",
)
VALID_REWORK_REASONS: tuple[str, ...] = (
    "warping",
    "bed_adhesion",
    "layer_shift",
    "stringing_clog",
    "dimensional_fit",
    "material_mismatch",
    "support_damage",
    "design_revision",
    "other",
)
VALID_TICKET_KINDS: tuple[str, ...] = (
    "plate_swap",
    "rework_notice",
    "filament_low",
    "printer_fault",
    "dispatch_request",
    "general",
)
VALID_TICKET_SEVERITIES: tuple[str, ...] = ("info", "warn", "critical")
VALID_TICKET_STATUSES: tuple[str, ...] = ("open", "acknowledged", "in_progress", "resolved")

VEHICLE_ALIASES: dict[str, str] = {
    "": "",
    "heavy": "heavy",
    "重装": "heavy",
    "sentry": "sentry",
    "哨兵": "sentry",
}

DEFAULT_MATERIAL_TYPES: tuple[str, ...] = (
    "ABS",
    "PETG",
    "PETG-HF",
    "PLA",
    "PLA-CF",
    "PETG-CF",
    "PA-CF",
    "TPU 95A",
    "ASA",
)

PRINTER_ALIASES: dict[str, str] = {
    "p1s": "P1S",
    "p1s-abs": "P1S",
    "h2s": "H2S",
    "h2s-petg": "H2S",
    "a1": "A1",
    "a1-petg": "A1",
}

DEFAULT_PRINTERS: list[dict[str, Any]] = [
    {
        "printer_id": "P1S",
        "name": "Bambu Lab P1S 0.4 nozzle",
        "model": "P1S",
        "default_material": "ABS",
        "active_material": "ABS",
        "filament_subtype": "Bambu ABS",
        "active_color": "Matte Charcoal",
        "active_color_hex": "#26292e",
        "active_filament_source": "manual",
        "nozzle_mm": 0.4,
        "build_volume_mm": "256x256x250",
        "exclusion_zone": "cutter keepout [0..18, 0..28] / conservative [0..22, 0..32]",
        "bambu_device_id": "",
        "lan_ip": "",
        "ams_slots": [],
    },
    {
        "printer_id": "H2S",
        "name": "Bambu Lab H2S 0.4 nozzle",
        "model": "H2S",
        "default_material": "PETG",
        "active_material": "PETG",
        "filament_subtype": "Bambu PETG Basic",
        "active_color": "Signal Blue",
        "active_color_hex": "#2563eb",
        "active_filament_source": "manual",
        "nozzle_mm": 0.4,
        "build_volume_mm": "340x320x340",
        "exclusion_zone": "wrapping_exclude_area [172.3..232.5, 302..322]",
        "bambu_device_id": "",
        "lan_ip": "",
        "ams_slots": [],
    },
    {
        "printer_id": "A1",
        "name": "Bambu Lab A1 0.4 nozzle",
        "model": "A1",
        "default_material": "PETG-HF",
        "active_material": "PETG-HF",
        "filament_subtype": "Bambu PETG HF",
        "active_color": "Lab White",
        "active_color_hex": "#e2e8f0",
        "active_filament_source": "manual",
        "nozzle_mm": 0.4,
        "build_volume_mm": "256x256x256",
        "exclusion_zone": "head_wrap_detect_zone [226..256, 224..256]",
        "bambu_device_id": "",
        "lan_ip": "",
        "ams_slots": [],
    },
]

DEFAULT_SPOOLS: list[dict[str, Any]] = [
    {
        "spool_id": "SPL-ABS-01",
        "material_type": "ABS",
        "filament_subtype": "Bambu ABS",
        "brand": "Bambu Lab",
        "color": "Matte Charcoal",
        "color_hex": "#26292e",
        "initial_grams": 1000.0,
        "remaining_grams": 1000.0,
        "low_threshold_grams": 200.0,
        "status": "mounted",
        "mounted_printer_id": "P1S",
        "location": "车间烘干柜 A-01 / P1S 外挂",
    },
    {
        "spool_id": "SPL-PETG-01",
        "material_type": "PETG",
        "filament_subtype": "Bambu PETG Basic",
        "brand": "Bambu Lab",
        "color": "Signal Blue",
        "color_hex": "#2563eb",
        "initial_grams": 1000.0,
        "remaining_grams": 1000.0,
        "low_threshold_grams": 200.0,
        "status": "mounted",
        "mounted_printer_id": "H2S",
        "location": "车间烘干柜 A-02 / H2S 供料",
    },
    {
        "spool_id": "SPL-PETGHF-01",
        "material_type": "PETG-HF",
        "filament_subtype": "Bambu PETG HF",
        "brand": "Bambu Lab",
        "color": "Lab White",
        "color_hex": "#e2e8f0",
        "initial_grams": 1000.0,
        "remaining_grams": 1000.0,
        "low_threshold_grams": 200.0,
        "status": "mounted",
        "mounted_printer_id": "A1",
        "location": "A1 AMS Lite-1",
    },
    {
        "spool_id": "SPL-PLACF-01",
        "material_type": "PLA-CF",
        "filament_subtype": "Bambu PLA-CF",
        "brand": "Bambu Lab",
        "color": "Lava Black",
        "color_hex": "#334155",
        "initial_grams": 1000.0,
        "remaining_grams": 820.0,
        "low_threshold_grams": 200.0,
        "status": "in_stock",
        "mounted_printer_id": None,
        "location": "耗材架 B-01",
    },
    {
        "spool_id": "SPL-PACF-01",
        "material_type": "PA-CF",
        "filament_subtype": "Bambu PAHT-CF",
        "brand": "Bambu Lab",
        "color": "Carbon Dark",
        "color_hex": "#1e293b",
        "initial_grams": 1000.0,
        "remaining_grams": 650.0,
        "low_threshold_grams": 200.0,
        "status": "drying",
        "mounted_printer_id": None,
        "location": "高温烘箱 70°C",
    },
    {
        "spool_id": "SPL-TPU95A-01",
        "material_type": "TPU 95A",
        "filament_subtype": "Bambu TPU 95A HF",
        "brand": "Bambu Lab",
        "color": "Safety Amber",
        "color_hex": "#f59e0b",
        "initial_grams": 1000.0,
        "remaining_grams": 900.0,
        "low_threshold_grams": 200.0,
        "status": "in_stock",
        "mounted_printer_id": None,
        "location": "耗材架 B-03",
    },
]

_PRINTER_HARDWARE_DEFAULTS: dict[str, dict[str, Any]] = {
    item["printer_id"]: item for item in DEFAULT_PRINTERS
}


def normalize_printer_id(raw: str | None) -> str:
    """Normalize short printer aliases (P1S/H2S/A1) to canonical IDs."""
    text = str(raw or "").strip()
    if not text:
        return ""
    return PRINTER_ALIASES.get(text.lower(), text)


def normalize_vehicle(raw: str | None) -> str:
    """Normalize vehicle identifier (``heavy`` | ``sentry`` | ``""``)."""
    text = str(raw or "").strip()
    key = text.lower() if text.isascii() else text
    if key not in VEHICLE_ALIASES:
        raise ValidationError(
            f"无效整车标识：{raw}（允许：heavy / sentry / 重装 / 哨兵）"
        )
    return VEHICLE_ALIASES[key]


def _json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return copy.deepcopy(fallback)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return copy.deepcopy(fallback)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _parse_ts_epoch(value: Any) -> float | None:
    """Parse ISO-8601 timestamp (supporting trailing Z and naive local values)."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _resolve_path(value: str | Path | None, base_dir: Path) -> str:
    if not value:
        return ""
    path = Path(value)
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    return str(path)


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load and normalize JSON configuration for `labmem-print-ops`."""
    tool_root = Path(__file__).resolve().parents[1]
    if config_path is not None:
        resolved_cfg = Path(config_path).expanduser().resolve()
        if not resolved_cfg.is_file():
            raise ValidationError(f"配置文件不存在：{resolved_cfg}")
        raw_cfg = json.loads(resolved_cfg.read_text(encoding="utf-8"))
        base_dir = resolved_cfg.parent
    else:
        raw_cfg = {}
        base_dir = tool_root

    state_dir_raw = raw_cfg.get("state_dir") or "./state"
    state_dir = _resolve_path(state_dir_raw, base_dir)

    allowed_roots_raw = raw_cfg.get("allowed_asset_roots") or []
    allowed_roots = [_resolve_path(item, base_dir) for item in allowed_roots_raw if item]

    bambu_status_path = (
        _resolve_path(raw_cfg["bambu_status_path"], base_dir)
        if raw_cfg.get("bambu_status_path")
        else ""
    )
    bambu_fleet_path = (
        _resolve_path(raw_cfg["bambu_fleet_path"], base_dir)
        if raw_cfg.get("bambu_fleet_path")
        else ""
    )
    openclaw_config_path = (
        _resolve_path(raw_cfg["openclaw_config_path"], base_dir)
        if raw_cfg.get("openclaw_config_path")
        else ""
    )
    sentinel_records_path = (
        _resolve_path(raw_cfg["sentinel_records_path"], base_dir)
        if raw_cfg.get("sentinel_records_path")
        else ""
    )

    printers = raw_cfg.get("printers")
    if printers is None:
        printers = copy.deepcopy(DEFAULT_PRINTERS)

    spools = raw_cfg.get("spools")
    if spools is None:
        spools = copy.deepcopy(DEFAULT_SPOOLS)

    members = raw_cfg.get("members")
    if members is None:
        members = []

    default_pid = normalize_printer_id(raw_cfg.get("bambu_default_printer_id") or "P1S")
    raw_dev_map = raw_cfg.get("device_id_map") or {}
    device_id_map = (
        {str(k).strip(): normalize_printer_id(str(v)) for k, v in raw_dev_map.items() if str(k).strip()}
        if isinstance(raw_dev_map, dict)
        else {}
    )

    raw_auth = raw_cfg.get("auth") if isinstance(raw_cfg.get("auth"), dict) else {}
    api_token = str(raw_cfg.get("api_token") or raw_auth.get("api_token") or "").strip()
    try:
        session_ttl = int(raw_auth.get("session_ttl_seconds") or 2592000)
    except (TypeError, ValueError):
        session_ttl = 2592000
    auth_cfg = {
        "enabled": bool(raw_auth.get("enabled", False)),
        "passcode": str(raw_auth.get("passcode") or ""),
        "api_token": str(raw_auth.get("api_token") or api_token).strip(),
        "session_secret": str(raw_auth.get("session_secret") or ""),
        "session_ttl_seconds": max(60, session_ttl),
    }

    return {
        "config_path": str(config_path) if config_path else "",
        "state_dir": state_dir,
        "dashboard_url": str(raw_cfg.get("dashboard_url") or "http://127.0.0.1:18792").rstrip("/"),
        "internal_api_url": str(raw_cfg.get("internal_api_url") or "").strip().rstrip("/"),
        "remote_api_url": str(raw_cfg.get("remote_api_url") or "").strip().rstrip("/"),
        "api_token": api_token,
        "auth": auth_cfg,
        "group_chat_id": str(raw_cfg.get("group_chat_id") or "").strip(),
        "feishu_webhook_url": str(raw_cfg.get("feishu_webhook_url") or "").strip(),
        "openclaw_config_path": openclaw_config_path,
        "bambu_status_path": bambu_status_path,
        "bambu_fleet_path": bambu_fleet_path,
        "sentinel_core_url": str(raw_cfg.get("sentinel_core_url") or "").strip().rstrip("/"),
        "sentinel_records_path": sentinel_records_path,
        "bambu_default_printer_id": default_pid or "P1S",
        "device_id_map": device_id_map,
        "allowed_asset_roots": allowed_roots,
        "printers": printers,
        "spools": spools,
        "members": members,
    }


def _compute_spool_status(
    remaining_grams: float,
    low_threshold_grams: float,
    mounted_printer_id: str | None,
    requested_status: str | None = None,
) -> str:
    rem = max(0.0, float(remaining_grams))
    low = max(0.0, float(low_threshold_grams))
    if rem <= 0:
        return "empty"
    if mounted_printer_id:
        return "low" if rem <= low else "mounted"
    if requested_status == "drying":
        return "drying"
    if rem <= low:
        return "low"
    return "in_stock"


def _infer_printer_from_material(material_type: str, filename: str = "") -> str:
    mat = (material_type or "").strip().upper()
    lowered_name = (filename or "").lower()
    if "a1" in lowered_name:
        return "A1"
    if "p1s" in lowered_name or "ABS" in mat or "ASA" in mat or "PA" in mat:
        return "P1S"
    return "H2S"


def _infer_material_from_filament(filament: str, filament_type: str = "") -> str:
    if filament_type and filament_type.strip():
        return filament_type.strip().upper()
    upper = (filament or "").upper()
    for candidate in ("PETG-HF", "PETG-CF", "PLA-CF", "PA-CF", "TPU 95A", "ABS", "PETG", "PLA", "TPU", "PA", "ASA", "PC"):
        if candidate in upper:
            return candidate
    return filament.strip().upper() if filament.strip() else "PETG"


class PrintOpsDB:
    """Thread-safe SQLite WAL store and domain service for `labmem-print-ops`."""

    def __init__(self, config: dict[str, Any] | str | Path) -> None:
        if isinstance(config, (str, Path)):
            self.config = load_config(config)
        else:
            self.config = copy.deepcopy(config)
            if "state_dir" not in self.config:
                raise ValidationError("配置缺少 state_dir")
        self.state_dir = Path(self.config["state_dir"]).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "print_ops.db"
        self.bambu_default_printer_id = normalize_printer_id(
            self.config.get("bambu_default_printer_id") or "P1S"
        )
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=30.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._migrate()
            self._seed_initial_data()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def _table_columns(self, table: str) -> set[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(row["name"]) for row in rows}

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        if column not in self._table_columns(table):
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _migrate(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS printers (
                printer_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                model TEXT NOT NULL,
                default_material TEXT NOT NULL,
                locked_material TEXT NOT NULL DEFAULT '',
                filament_subtype TEXT NOT NULL DEFAULT '',
                active_material TEXT NOT NULL DEFAULT '',
                active_filament_subtype TEXT NOT NULL DEFAULT '',
                active_color TEXT NOT NULL DEFAULT '',
                active_color_hex TEXT NOT NULL DEFAULT '#94a3b8',
                active_filament_source TEXT NOT NULL DEFAULT 'manual',
                nozzle_mm REAL NOT NULL DEFAULT 0.4,
                build_volume_mm TEXT NOT NULL DEFAULT '',
                exclusion_zone TEXT NOT NULL DEFAULT '',
                bambu_device_id TEXT NOT NULL DEFAULT '',
                lan_ip TEXT NOT NULL DEFAULT '',
                ams_slots_json TEXT NOT NULL DEFAULT '[]',
                ams_trays_json TEXT NOT NULL DEFAULT '[]',
                telemetry_history_json TEXT NOT NULL DEFAULT '[]',
                state TEXT NOT NULL DEFAULT 'IDLE',
                plate_status TEXT NOT NULL DEFAULT 'CLEAR',
                plate_note TEXT NOT NULL DEFAULT '',
                plate_updated_by TEXT NOT NULL DEFAULT '',
                plate_updated_at TEXT,
                mounted_spool_id TEXT,
                active_job_id TEXT,
                telemetry_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS filament_spools (
                spool_id TEXT PRIMARY KEY,
                material_type TEXT NOT NULL,
                filament_subtype TEXT NOT NULL DEFAULT '',
                brand TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '',
                color_hex TEXT NOT NULL DEFAULT '#94a3b8',
                initial_grams REAL NOT NULL,
                remaining_grams REAL NOT NULL,
                low_threshold_grams REAL NOT NULL DEFAULT 200.0,
                status TEXT NOT NULL DEFAULT 'in_stock',
                mounted_printer_id TEXT,
                location TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS filament_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                spool_id TEXT NOT NULL REFERENCES filament_spools(spool_id) ON DELETE CASCADE,
                job_id TEXT,
                delta_grams REAL NOT NULL,
                remaining_after REAL NOT NULL,
                reason TEXT NOT NULL,
                actor_feishu_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS print_jobs (
                job_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                part_code TEXT NOT NULL DEFAULT '',
                printer_id TEXT NOT NULL REFERENCES printers(printer_id),
                priority TEXT NOT NULL DEFAULT 'normal',
                queue_order INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'queued',
                material_type TEXT NOT NULL DEFAULT '',
                filament_subtype TEXT NOT NULL DEFAULT '',
                spool_id TEXT,
                estimated_grams REAL NOT NULL DEFAULT 0.0,
                actual_grams REAL,
                estimated_min INTEGER NOT NULL DEFAULT 0,
                plate_name TEXT NOT NULL DEFAULT '',
                plate_index INTEGER NOT NULL DEFAULT 1,
                plate_total INTEGER NOT NULL DEFAULT 1,
                batch_id TEXT NOT NULL DEFAULT '',
                threemf_path TEXT NOT NULL DEFAULT '',
                preview_image_path TEXT NOT NULL DEFAULT '',
                vehicle TEXT NOT NULL DEFAULT '',
                subsystem TEXT NOT NULL DEFAULT '',
                revision TEXT NOT NULL DEFAULT '',
                parts_json TEXT NOT NULL DEFAULT '[]',
                qa_checklist_json TEXT NOT NULL DEFAULT '[]',
                blockers_json TEXT NOT NULL DEFAULT '[]',
                assigned_to TEXT NOT NULL DEFAULT '',
                created_by TEXT NOT NULL DEFAULT '',
                rework_of_job_id TEXT,
                parent_job_id TEXT,
                rework_count INTEGER NOT NULL DEFAULT 0,
                rework_reason TEXT NOT NULL DEFAULT '',
                verified_by TEXT NOT NULL DEFAULT '',
                qa_note TEXT NOT NULL DEFAULT '',
                filament_deducted INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT '',
                version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS work_orders (
                ticket_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                status TEXT NOT NULL DEFAULT 'open',
                printer_id TEXT,
                job_id TEXT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                from_feishu_id TEXT NOT NULL DEFAULT '',
                to_member_ids_json TEXT NOT NULL DEFAULT '[]',
                resolution_note TEXT NOT NULL DEFAULT '',
                resolved_by TEXT NOT NULL DEFAULT '',
                version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                resolved_at TEXT
            );

            CREATE TABLE IF NOT EXISTS members (
                feishu_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                roles_json TEXT NOT NULL DEFAULT '["viewer"]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                active INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS callback_idempotency (
                idempotency_key TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                actor_feishu_id TEXT NOT NULL,
                result_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            """
        )
        # Safe ALTER TABLE migrations for pre-existing databases
        self._ensure_column("printers", "locked_material", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "filament_subtype", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "active_material", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "active_filament_subtype", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "active_color", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "active_color_hex", "TEXT NOT NULL DEFAULT '#94a3b8'")
        self._ensure_column("printers", "active_filament_source", "TEXT NOT NULL DEFAULT 'manual'")
        self._ensure_column("printers", "build_volume_mm", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "exclusion_zone", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "bambu_device_id", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "lan_ip", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("printers", "ams_slots_json", "TEXT NOT NULL DEFAULT '[]'")
        self._ensure_column("printers", "ams_trays_json", "TEXT NOT NULL DEFAULT '[]'")
        self._ensure_column("printers", "telemetry_history_json", "TEXT NOT NULL DEFAULT '[]'")

        self._ensure_column("filament_spools", "filament_subtype", "TEXT NOT NULL DEFAULT ''")

        self._ensure_column("print_jobs", "filament_subtype", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("print_jobs", "plate_index", "INTEGER NOT NULL DEFAULT 1")
        self._ensure_column("print_jobs", "plate_total", "INTEGER NOT NULL DEFAULT 1")
        self._ensure_column("print_jobs", "batch_id", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("print_jobs", "preview_image_path", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("print_jobs", "vehicle", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("print_jobs", "subsystem", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("print_jobs", "revision", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("print_jobs", "parts_json", "TEXT NOT NULL DEFAULT '[]'")
        self._ensure_column("print_jobs", "qa_checklist_json", "TEXT NOT NULL DEFAULT '[]'")
        self._ensure_column("print_jobs", "blockers_json", "TEXT NOT NULL DEFAULT '[]'")
        self._ensure_column("print_jobs", "parent_job_id", "TEXT")
        self._ensure_column("print_jobs", "rework_count", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("print_jobs", "verified_by", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("print_jobs", "qa_note", "TEXT NOT NULL DEFAULT ''")

        self._ensure_column("callback_idempotency", "result_json", "TEXT NOT NULL DEFAULT '{}'")
        self._conn.commit()

    def _seed_initial_data(self) -> None:
        now = utc_iso()
        with self._conn:
            if self._conn.execute("SELECT COUNT(*) FROM printers").fetchone()[0] == 0:
                for item in self.config.get("printers") or DEFAULT_PRINTERS:
                    pid = normalize_printer_id(item["printer_id"])
                    defaults = _PRINTER_HARDWARE_DEFAULTS.get(pid, {})
                    default_mat = str(
                        item.get("default_material") or defaults.get("default_material") or "PETG"
                    ).strip().upper()
                    active_mat = str(
                        item.get("active_material") or defaults.get("active_material") or default_mat
                    ).strip().upper()
                    active_sub = str(
                        item.get("active_filament_subtype")
                        or item.get("filament_subtype")
                        or defaults.get("filament_subtype")
                        or ""
                    ).strip()
                    active_color = str(
                        item.get("active_color") or defaults.get("active_color") or ""
                    ).strip()
                    active_color_hex = str(
                        item.get("active_color_hex") or defaults.get("active_color_hex") or "#94a3b8"
                    ).strip()
                    active_source = str(
                        item.get("active_filament_source") or defaults.get("active_filament_source") or "manual"
                    ).strip()
                    trays = item.get("ams_trays") or item.get("ams_slots") or []
                    self._conn.execute(
                        """
                        INSERT INTO printers(
                            printer_id, name, model, default_material, locked_material,
                            filament_subtype, active_material, active_filament_subtype,
                            active_color, active_color_hex, active_filament_source,
                            nozzle_mm, build_volume_mm, exclusion_zone,
                            bambu_device_id, lan_ip, ams_slots_json, ams_trays_json,
                            telemetry_history_json, state, plate_status,
                            plate_note, plate_updated_by, plate_updated_at, mounted_spool_id,
                            active_job_id, telemetry_json, updated_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            pid,
                            str(item.get("name") or defaults.get("name") or pid),
                            str(item.get("model") or defaults.get("model") or pid),
                            default_mat,
                            "",
                            active_sub,
                            active_mat,
                            active_sub,
                            active_color,
                            active_color_hex,
                            active_source,
                            float(item.get("nozzle_mm") or defaults.get("nozzle_mm") or 0.4),
                            str(item.get("build_volume_mm") or defaults.get("build_volume_mm") or ""),
                            str(item.get("exclusion_zone") or defaults.get("exclusion_zone") or ""),
                            str(item.get("bambu_device_id") or ""),
                            str(item.get("lan_ip") or ""),
                            _json_dumps(item.get("ams_slots") or []),
                            _json_dumps(trays),
                            "[]",
                            str(item.get("state") or "IDLE"),
                            str(item.get("plate_status") or "CLEAR"),
                            "",
                            "",
                            None,
                            item.get("mounted_spool_id"),
                            None,
                            _json_dumps(item.get("telemetry") or {}),
                            now,
                        ),
                    )

            if self._conn.execute("SELECT COUNT(*) FROM filament_spools").fetchone()[0] == 0:
                for spool in self.config.get("spools") or DEFAULT_SPOOLS:
                    mounted_pid_raw = spool.get("mounted_printer_id")
                    mounted_pid = normalize_printer_id(mounted_pid_raw) if mounted_pid_raw else None
                    if mounted_pid and not self._conn.execute(
                        "SELECT 1 FROM printers WHERE printer_id=?", (mounted_pid,)
                    ).fetchone():
                        mounted_pid = None
                    init_g = float(spool.get("initial_grams", 1000.0))
                    rem_g = float(spool.get("remaining_grams", init_g))
                    low_g = float(spool.get("low_threshold_grams", 200.0))
                    status = _compute_spool_status(
                        rem_g, low_g, mounted_pid, spool.get("status")
                    )
                    self._conn.execute(
                        """
                        INSERT INTO filament_spools(
                            spool_id, material_type, filament_subtype, brand, color, color_hex,
                            initial_grams, remaining_grams, low_threshold_grams, status,
                            mounted_printer_id, location, updated_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            str(spool["spool_id"]),
                            str(spool["material_type"]).upper(),
                            str(spool.get("filament_subtype") or ""),
                            str(spool.get("brand") or ""),
                            str(spool.get("color") or ""),
                            str(spool.get("color_hex") or "#94a3b8"),
                            init_g,
                            max(0.0, rem_g),
                            low_g,
                            status,
                            mounted_pid,
                            str(spool.get("location") or ""),
                            now,
                        ),
                    )
                    if mounted_pid:
                        self._conn.execute(
                            """
                            UPDATE printers
                            SET mounted_spool_id = COALESCE(mounted_spool_id, ?), updated_at = ?
                            WHERE printer_id = ?
                            """,
                            (str(spool["spool_id"]), now, mounted_pid),
                        )

            if self._conn.execute("SELECT COUNT(*) FROM members").fetchone()[0] == 0:
                self._upsert_members_locked(self.config.get("members") or [], now)

    def _upsert_members_locked(self, members: list[dict[str, Any]], now: str) -> int:
        count = 0
        for item in members:
            feishu_id = str(item.get("feishu_id") or "").strip()
            if not feishu_id:
                continue
            display_name = str(item.get("display_name") or feishu_id).strip()
            roles = normalize_roles(item.get("roles") or ["viewer"])
            tags = [str(tag).strip() for tag in (item.get("tags") or []) if str(tag).strip()]
            active = 1 if item.get("active", True) else 0
            self._conn.execute(
                """
                INSERT INTO members(feishu_id, display_name, roles_json, tags_json, active, updated_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(feishu_id) DO UPDATE SET
                    display_name=excluded.display_name,
                    roles_json=excluded.roles_json,
                    tags_json=excluded.tags_json,
                    active=excluded.active,
                    updated_at=excluded.updated_at
                """,
                (feishu_id, display_name, _json_dumps(roles), _json_dumps(tags), active, now),
            )
            count += 1
        return count

    def sync_seed_members(self) -> int:
        """Explicitly sync seed members from config into SQLite (never called on non-empty init)."""
        with self._lock, self._conn:
            return self._upsert_members_locked(self.config.get("members") or [], utc_iso())

    # ------------------------------------------------------------------
    # Serialization & Lookup Helpers
    # ------------------------------------------------------------------

    def _member_name_map_locked(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT feishu_id, display_name FROM members").fetchall()
        return {str(row["feishu_id"]): str(row["display_name"]) for row in rows}

    def _member_dict_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "feishu_id": str(row["feishu_id"]),
            "display_name": str(row["display_name"]),
            "roles": _json_loads(row["roles_json"], ["viewer"]),
            "tags": _json_loads(row["tags_json"], []),
            "active": bool(row["active"]),
            "updated_at": row["updated_at"],
        }

    def _spool_dict_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        init_g = float(row["initial_grams"])
        rem_g = float(row["remaining_grams"])
        low_g = float(row["low_threshold_grams"])
        mounted_pid = row["mounted_printer_id"]
        return {
            "spool_id": str(row["spool_id"]),
            "material_type": str(row["material_type"]),
            "filament_subtype": str(row["filament_subtype"] or ""),
            "brand": str(row["brand"]),
            "color": str(row["color"]),
            "color_hex": str(row["color_hex"]),
            "initial_grams": round(init_g, 2),
            "remaining_grams": round(rem_g, 2),
            "used_grams": round(max(0.0, init_g - rem_g), 2),
            "low_threshold_grams": round(low_g, 2),
            "status": str(row["status"]),
            "mounted_printer_id": mounted_pid,
            "location": str(row["location"]),
            "is_mounted": bool(mounted_pid),
            "is_low": rem_g <= low_g,
            "is_empty": rem_g <= 0.0,
            "updated_at": row["updated_at"],
        }

    def _printer_active_material_map_locked(self) -> dict[str, str]:
        rows = self._conn.execute(
            "SELECT printer_id, active_material, default_material FROM printers"
        ).fetchall()
        return {
            str(r["printer_id"]): str(r["active_material"] or r["default_material"] or "").strip().upper()
            for r in rows
        }

    def _list_material_types_locked(self) -> list[str]:
        seen: dict[str, str] = {}
        for m in DEFAULT_MATERIAL_TYPES:
            key = m.strip().upper()
            if key and key not in seen:
                seen[key] = key
        for query in (
            "SELECT DISTINCT material_type AS mat FROM filament_spools",
            "SELECT DISTINCT material_type AS mat FROM print_jobs",
            "SELECT DISTINCT active_material AS mat FROM printers",
        ):
            for row in self._conn.execute(query).fetchall():
                key = str(row["mat"] or "").strip().upper()
                if key and key not in seen:
                    seen[key] = key
        return list(seen.keys())

    def _job_dict_from_row(
        self,
        row: sqlite3.Row,
        names: dict[str, str] | None = None,
        printer_materials: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        name_map = names if names is not None else self._member_name_map_locked()
        mat_map = (
            printer_materials
            if printer_materials is not None
            else self._printer_active_material_map_locked()
        )
        assigned_to = str(row["assigned_to"] or "")
        created_by = str(row["created_by"] or "")
        rework_of = row["rework_of_job_id"] or row["parent_job_id"]
        pid = str(row["printer_id"])
        job_mat = str(row["material_type"] or "").strip().upper()
        printer_active_mat = str(mat_map.get(pid) or "").strip().upper()
        mismatch = bool(job_mat and printer_active_mat and job_mat != printer_active_mat)
        return {
            "job_id": str(row["job_id"]),
            "title": str(row["title"]),
            "part_code": str(row["part_code"] or ""),
            "printer_id": pid,
            "priority": str(row["priority"]),
            "queue_order": int(row["queue_order"]),
            "status": str(row["status"]),
            "material_type": job_mat,
            "filament_subtype": str(row["filament_subtype"] or ""),
            "printer_active_material": printer_active_mat,
            "material_mismatch_warning": mismatch,
            "spool_id": row["spool_id"],
            "estimated_grams": float(row["estimated_grams"]),
            "actual_grams": float(row["actual_grams"]) if row["actual_grams"] is not None else None,
            "estimated_min": int(row["estimated_min"]),
            "plate_name": str(row["plate_name"] or ""),
            "plate_index": int(row["plate_index"] or 1),
            "plate_total": int(row["plate_total"] or 1),
            "batch_id": str(row["batch_id"] or ""),
            "threemf_path": str(row["threemf_path"] or ""),
            "preview_image_path": str(row["preview_image_path"] or ""),
            "vehicle": str(row["vehicle"] or ""),
            "subsystem": str(row["subsystem"] or ""),
            "revision": str(row["revision"] or ""),
            "parts": _json_loads(row["parts_json"], []),
            "qa_checklist": _json_loads(row["qa_checklist_json"], []),
            "blockers": _json_loads(row["blockers_json"], []),
            "assigned_to": assigned_to,
            "assigned_to_name": name_map.get(assigned_to, assigned_to) if assigned_to else "",
            "created_by": created_by,
            "created_by_name": name_map.get(created_by, created_by) if created_by else "",
            "rework_of_job_id": rework_of,
            "parent_job_id": rework_of,
            "rework_count": int(row["rework_count"] or 0),
            "rework_reason": str(row["rework_reason"] or ""),
            "verified_by": str(row["verified_by"] or ""),
            "qa_note": str(row["qa_note"] or ""),
            "filament_deducted": bool(row["filament_deducted"]),
            "notes": str(row["notes"] or ""),
            "version": int(row["version"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def _printer_dict_from_row(
        self,
        row: sqlite3.Row,
        names: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        name_map = names if names is not None else self._member_name_map_locked()
        mounted_spool = None
        if row["mounted_spool_id"]:
            spool_row = self._conn.execute(
                "SELECT * FROM filament_spools WHERE spool_id=?",
                (row["mounted_spool_id"],),
            ).fetchone()
            if spool_row:
                mounted_spool = self._spool_dict_from_row(spool_row)

        active_job = None
        if row["active_job_id"]:
            job_row = self._conn.execute(
                "SELECT * FROM print_jobs WHERE job_id=?",
                (row["active_job_id"],),
            ).fetchone()
            if job_row:
                active_job = self._job_dict_from_row(job_row, name_map)

        updated_by = str(row["plate_updated_by"] or "")
        ams_trays = _json_loads(row["ams_trays_json"], [])
        if not ams_trays:
            ams_trays = _json_loads(row["ams_slots_json"], [])
        active_mat = str(row["active_material"] or "").strip().upper()
        if not active_mat and mounted_spool:
            active_mat = str(mounted_spool["material_type"] or "").strip().upper()
        active_sub = str(row["active_filament_subtype"] or row["filament_subtype"] or "").strip()
        if not active_sub and mounted_spool:
            active_sub = str(mounted_spool.get("filament_subtype") or "").strip()
        active_color = str(row["active_color"] or (mounted_spool["color"] if mounted_spool else "") or "").strip()
        active_color_hex = str(
            row["active_color_hex"] or (mounted_spool["color_hex"] if mounted_spool else "") or "#94a3b8"
        ).strip()
        return {
            "printer_id": str(row["printer_id"]),
            "name": str(row["name"]),
            "model": str(row["model"]),
            "default_material": str(row["default_material"]),
            "locked_material": "",
            "filament_subtype": active_sub or str(row["filament_subtype"] or ""),
            "active_material": active_mat,
            "active_filament_subtype": active_sub,
            "active_color": active_color,
            "active_color_hex": active_color_hex,
            "active_filament_source": str(row["active_filament_source"] or "manual"),
            "nozzle_mm": float(row["nozzle_mm"]),
            "build_volume_mm": str(row["build_volume_mm"] or ""),
            "exclusion_zone": str(row["exclusion_zone"] or ""),
            "bambu_device_id": str(row["bambu_device_id"] or ""),
            "lan_ip": str(row["lan_ip"] or ""),
            "ams_slots": _json_loads(row["ams_slots_json"], []),
            "ams_trays": ams_trays,
            "telemetry_history": _json_loads(row["telemetry_history_json"], []),
            "state": str(row["state"]),
            "plate_status": str(row["plate_status"]),
            "plate_note": str(row["plate_note"] or ""),
            "plate_updated_by": updated_by,
            "plate_updated_by_name": name_map.get(updated_by, updated_by) if updated_by else "",
            "plate_updated_at": row["plate_updated_at"],
            "mounted_spool_id": row["mounted_spool_id"],
            "mounted_spool": mounted_spool,
            "active_job_id": row["active_job_id"],
            "active_job": active_job,
            "telemetry": _json_loads(row["telemetry_json"], {}),
            "updated_at": row["updated_at"],
        }

    def _work_order_dict_from_row(
        self,
        row: sqlite3.Row,
        members_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if members_by_id is None:
            member_rows = self._conn.execute("SELECT * FROM members").fetchall()
            members_by_id = {
                str(m["feishu_id"]): self._member_dict_from_row(m) for m in member_rows
            }
        to_ids = [str(item) for item in _json_loads(row["to_member_ids_json"], [])]
        to_members = []
        for mid in to_ids:
            member = members_by_id.get(mid)
            if member:
                to_members.append(
                    {
                        "feishu_id": member["feishu_id"],
                        "display_name": member["display_name"],
                        "roles": member["roles"],
                    }
                )
            else:
                to_members.append({"feishu_id": mid, "display_name": mid, "roles": []})
        from_id = str(row["from_feishu_id"] or "")
        resolved_by = str(row["resolved_by"] or "")
        return {
            "ticket_id": str(row["ticket_id"]),
            "kind": str(row["kind"]),
            "severity": str(row["severity"]),
            "status": str(row["status"]),
            "printer_id": row["printer_id"],
            "job_id": row["job_id"],
            "title": str(row["title"]),
            "description": str(row["description"] or ""),
            "from_feishu_id": from_id,
            "from_name": members_by_id[from_id]["display_name"] if from_id in members_by_id else from_id,
            "to_member_ids": to_ids,
            "to_members": to_members,
            "resolution_note": str(row["resolution_note"] or ""),
            "resolved_by": resolved_by,
            "resolved_by_name": (
                members_by_id[resolved_by]["display_name"]
                if resolved_by in members_by_id
                else resolved_by
            ),
            "version": int(row["version"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "resolved_at": row["resolved_at"],
        }

    def _resolve_printer_id_locked(self, raw_printer_id: str | None) -> str:
        raw = str(raw_printer_id or "").strip()
        if not raw:
            raise NotFoundError("未提供 printer_id")
        direct = self._conn.execute(
            "SELECT printer_id FROM printers WHERE printer_id=?", (raw,)
        ).fetchone()
        if direct:
            return str(direct["printer_id"])
        normalized = normalize_printer_id(raw)
        row = self._conn.execute(
            "SELECT printer_id FROM printers WHERE printer_id=?", (normalized,)
        ).fetchone()
        if row:
            return str(row["printer_id"])
        by_dev = self._conn.execute(
            "SELECT printer_id FROM printers WHERE bambu_device_id=?", (raw,)
        ).fetchone()
        if by_dev:
            return str(by_dev["printer_id"])
        dev_map = self.config.get("device_id_map") or {}
        if raw in dev_map:
            mapped = normalize_printer_id(dev_map[raw])
            mrow = self._conn.execute(
                "SELECT printer_id FROM printers WHERE printer_id=?", (mapped,)
            ).fetchone()
            if mrow:
                return str(mrow["printer_id"])
        raise NotFoundError(f"打印机不存在：{raw_printer_id}")

    def _require_printer_row_locked(self, printer_id: str) -> sqlite3.Row:
        canonical = self._resolve_printer_id_locked(printer_id)
        return self._conn.execute(
            "SELECT * FROM printers WHERE printer_id=?", (canonical,)
        ).fetchone()

    def _require_job_row_locked(self, job_id: str) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM print_jobs WHERE job_id=?", (job_id,)
        ).fetchone()
        if not row:
            raise NotFoundError(f"打印任务不存在：{job_id}")
        return row

    def _require_spool_row_locked(self, spool_id: str) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM filament_spools WHERE spool_id=?", (spool_id,)
        ).fetchone()
        if not row:
            raise NotFoundError(f"料盘不存在：{spool_id}")
        return row

    def _require_ticket_row_locked(self, ticket_id: str) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM work_orders WHERE ticket_id=?", (ticket_id,)
        ).fetchone()
        if not row:
            raise NotFoundError(f"工单不存在：{ticket_id}")
        return row

    def _next_id_locked(self, table: str, column: str, prefix: str) -> str:
        day_prefix = f"{prefix}-{utc_day_tag()}-"
        rows = self._conn.execute(
            f"SELECT {column} FROM {table} WHERE {column} LIKE ?",
            (day_prefix + "%",),
        ).fetchall()
        max_seq = 0
        for row in rows:
            try:
                seq = int(str(row[0]).rsplit("-", 1)[-1])
                if seq > max_seq:
                    max_seq = seq
            except ValueError:
                continue
        return f"{day_prefix}{max_seq + 1:03d}"

    # ------------------------------------------------------------------
    # Actor & Member Operations
    # ------------------------------------------------------------------

    def resolve_actor(self, feishu_id: str | None) -> dict[str, Any]:
        """Resolve an actor from `members`; unknown/missing IDs become read-only `viewer`."""
        cleaned = str(feishu_id or "").strip()
        if not cleaned:
            return copy.deepcopy(VIEWER_ACTOR)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM members WHERE feishu_id=?", (cleaned,)
            ).fetchone()
            if not row:
                return copy.deepcopy(VIEWER_ACTOR)
            return self._member_dict_from_row(row)

    def _require_known_actor(self, actor_or_id: dict[str, Any] | str | None) -> dict[str, Any]:
        if isinstance(actor_or_id, dict):
            return actor_or_id
        return self.resolve_actor(actor_or_id)

    def list_members(self) -> list[dict[str, Any]]:
        """List all configured members ordered by display_name."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM members ORDER BY active DESC, display_name ASC, feishu_id ASC"
            ).fetchall()
            return [self._member_dict_from_row(row) for row in rows]

    def _active_admin_ids_locked(self) -> set[str]:
        rows = self._conn.execute("SELECT feishu_id, roles_json, active FROM members").fetchall()
        admins: set[str] = set()
        for row in rows:
            if not row["active"]:
                continue
            roles = _json_loads(row["roles_json"], [])
            if "admin" in roles:
                admins.add(str(row["feishu_id"]))
        return admins

    def upsert_member(
        self,
        *,
        feishu_id: str,
        display_name: str,
        roles: list[str] | None = None,
        tags: list[str] | None = None,
        active: bool = True,
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Create or update a member (admin only; protects the last active admin)."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_system(resolved_actor), "仅 admin 可添加或修改成员档案")
        fid = str(feishu_id or "").strip()
        name = str(display_name or "").strip()
        if not fid or not name:
            raise ValidationError("成员 feishu_id 与 display_name 不能为空")
        norm_roles = normalize_roles(roles if roles is not None else ["viewer"])
        norm_tags = [str(tag).strip() for tag in (tags or []) if str(tag).strip()]

        with self._lock, self._conn:
            active_admins = self._active_admin_ids_locked()
            if fid in active_admins and (not active or "admin" not in norm_roles):
                if len(active_admins) <= 1:
                    raise ConflictError("禁止移除或停用最后一个活跃 admin")
            now = utc_iso()
            self._conn.execute(
                """
                INSERT INTO members(feishu_id, display_name, roles_json, tags_json, active, updated_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(feishu_id) DO UPDATE SET
                    display_name=excluded.display_name,
                    roles_json=excluded.roles_json,
                    tags_json=excluded.tags_json,
                    active=excluded.active,
                    updated_at=excluded.updated_at
                """,
                (fid, name, _json_dumps(norm_roles), _json_dumps(norm_tags), int(bool(active)), now),
            )
            row = self._conn.execute("SELECT * FROM members WHERE feishu_id=?", (fid,)).fetchone()
            return self._member_dict_from_row(row)

    def set_member_roles(
        self,
        feishu_id: str,
        roles: list[str],
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Update a member's roles (admin only; forbids removing the last active admin)."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_system(resolved_actor), "仅 admin 可修改成员角色")
        fid = str(feishu_id or "").strip()
        norm_roles = normalize_roles(roles)
        with self._lock, self._conn:
            row = self._conn.execute("SELECT * FROM members WHERE feishu_id=?", (fid,)).fetchone()
            if not row:
                raise NotFoundError(f"成员不存在：{fid}")
            active_admins = self._active_admin_ids_locked()
            if fid in active_admins and "admin" not in norm_roles and len(active_admins) <= 1:
                raise ConflictError("不能移除最后一个活跃管理员的 admin 角色")
            now = utc_iso()
            self._conn.execute(
                "UPDATE members SET roles_json=?, updated_at=? WHERE feishu_id=?",
                (_json_dumps(norm_roles), now, fid),
            )
            updated = self._conn.execute("SELECT * FROM members WHERE feishu_id=?", (fid,)).fetchone()
            return self._member_dict_from_row(updated)

    def _active_lead_ids_locked(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT feishu_id, roles_json, active FROM members ORDER BY feishu_id ASC"
        ).fetchall()
        leads: list[str] = []
        for row in rows:
            member = {
                "feishu_id": str(row["feishu_id"]),
                "roles": _json_loads(row["roles_json"], []),
                "active": bool(row["active"]),
            }
            if is_lead_member(member):
                leads.append(member["feishu_id"])
        return leads

    # ------------------------------------------------------------------
    # Printer & Plate Operations
    # ------------------------------------------------------------------

    def list_printers(self) -> list[dict[str, Any]]:
        """Return all printers ordered consistently with `P1S`, `H2S`, `A1` first."""
        with self._lock:
            names = self._member_name_map_locked()
            rows = self._conn.execute(
                """
                SELECT * FROM printers
                ORDER BY CASE printer_id
                    WHEN 'P1S' THEN 1
                    WHEN 'H2S' THEN 2
                    WHEN 'A1' THEN 3
                    WHEN 'p1s-abs' THEN 4
                    WHEN 'h2s-petg' THEN 5
                    WHEN 'a1-petg' THEN 6
                    ELSE 7
                END, printer_id ASC
                """
            ).fetchall()
            return [self._printer_dict_from_row(row, names) for row in rows]

    def get_printer(self, printer_id: str) -> dict[str, Any]:
        """Return a single printer by canonical ID or alias."""
        with self._lock:
            row = self._require_printer_row_locked(printer_id)
            return self._printer_dict_from_row(row)

    def update_printer(
        self,
        printer_id: str,
        *,
        actor: dict[str, Any] | str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Update printer hardware configuration, active filament, state, or mounted spool."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_dispatch(resolved_actor), "当前角色无权修改打印机配置或状态")
        with self._lock, self._conn:
            row = self._require_printer_row_locked(printer_id)
            pid = str(row["printer_id"])
            updates: dict[str, Any] = {}
            if "name" in fields and fields["name"] is not None:
                updates["name"] = str(fields["name"]).strip() or row["name"]
            if "model" in fields and fields["model"] is not None:
                updates["model"] = str(fields["model"]).strip() or row["model"]
            if "default_material" in fields and fields["default_material"] is not None:
                updates["default_material"] = str(fields["default_material"]).strip().upper()
            if "active_material" in fields and fields["active_material"] is not None:
                updates["active_material"] = str(fields["active_material"]).strip().upper()
            if "active_filament_subtype" in fields and fields["active_filament_subtype"] is not None:
                updates["active_filament_subtype"] = str(fields["active_filament_subtype"]).strip()
                updates["filament_subtype"] = updates["active_filament_subtype"]
            if "filament_subtype" in fields and fields["filament_subtype"] is not None:
                sub = str(fields["filament_subtype"]).strip()
                updates["filament_subtype"] = sub
                updates.setdefault("active_filament_subtype", sub)
            if "active_color" in fields and fields["active_color"] is not None:
                updates["active_color"] = str(fields["active_color"]).strip()
            if "active_color_hex" in fields and fields["active_color_hex"] is not None:
                updates["active_color_hex"] = str(fields["active_color_hex"]).strip() or "#94a3b8"
            if "active_filament_source" in fields and fields["active_filament_source"] is not None:
                updates["active_filament_source"] = str(fields["active_filament_source"]).strip() or "manual"
            if "nozzle_mm" in fields and fields["nozzle_mm"] is not None:
                nozzle = float(fields["nozzle_mm"])
                if nozzle <= 0:
                    raise ValidationError("喷嘴直径 nozzle_mm 必须大于 0")
                updates["nozzle_mm"] = nozzle
            if "build_volume_mm" in fields and fields["build_volume_mm"] is not None:
                updates["build_volume_mm"] = str(fields["build_volume_mm"]).strip()
            if "exclusion_zone" in fields and fields["exclusion_zone"] is not None:
                updates["exclusion_zone"] = str(fields["exclusion_zone"]).strip()
            if "bambu_device_id" in fields and fields["bambu_device_id"] is not None:
                updates["bambu_device_id"] = str(fields["bambu_device_id"]).strip()
            if "lan_ip" in fields and fields["lan_ip"] is not None:
                updates["lan_ip"] = str(fields["lan_ip"]).strip()
            if "ams_slots" in fields and fields["ams_slots"] is not None:
                if not isinstance(fields["ams_slots"], list):
                    raise ValidationError("ams_slots 必须为数组")
                updates["ams_slots_json"] = _json_dumps(fields["ams_slots"])
            if "ams_trays" in fields and fields["ams_trays"] is not None:
                if not isinstance(fields["ams_trays"], list):
                    raise ValidationError("ams_trays 必须为数组")
                updates["ams_trays_json"] = _json_dumps(fields["ams_trays"])
            if "state" in fields and fields["state"] is not None:
                state = str(fields["state"]).strip().upper()
                if state not in VALID_PRINTER_STATES:
                    raise ValidationError(f"无效打印机状态：{state}")
                updates["state"] = state
            if "plate_status" in fields and fields["plate_status"] is not None:
                plate_status = str(fields["plate_status"]).strip().upper()
                if plate_status not in VALID_PLATE_STATUSES:
                    raise ValidationError(f"无效热床状态：{plate_status}")
                updates["plate_status"] = plate_status
                updates["plate_updated_by"] = resolved_actor["feishu_id"]
                updates["plate_updated_at"] = utc_iso()
            if "plate_note" in fields and fields["plate_note"] is not None:
                updates["plate_note"] = str(fields["plate_note"]).strip()

            now = utc_iso()
            if "mounted_spool_id" in fields:
                spool_id = fields["mounted_spool_id"]
                if spool_id:
                    self._mount_spool_locked(str(spool_id).strip(), pid, now)
                else:
                    self._unmount_printer_spool_locked(pid, now)

            if updates:
                updates["updated_at"] = now
                set_clause = ", ".join(f"{col}=?" for col in updates)
                self._conn.execute(
                    f"UPDATE printers SET {set_clause} WHERE printer_id=?",
                    [*updates.values(), pid],
                )
            updated = self._conn.execute(
                "SELECT * FROM printers WHERE printer_id=?", (pid,)
            ).fetchone()
            return self._printer_dict_from_row(updated)

    def set_printer_filament(
        self,
        printer_id: str,
        *,
        material_type: str = "",
        filament_subtype: str = "",
        color: str = "",
        color_hex: str = "",
        spool_id: str | None = None,
        ams_trays: list[dict[str, Any]] | None = None,
        source: str = "manual",
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Dynamically change a printer's active filament or mounted spool (no lock)."""
        resolved_actor = self._require_known_actor(actor)
        require(
            can_manage_dispatch(resolved_actor) or can_manage_consumables(resolved_actor),
            "当前角色无权切换打印机当前耗材",
        )
        with self._lock, self._conn:
            row = self._require_printer_row_locked(printer_id)
            pid = str(row["printer_id"])
            now = utc_iso()
            mat = str(material_type or "").strip().upper()
            sub = str(filament_subtype or "").strip()
            col = str(color or "").strip()
            col_hex = str(color_hex or "").strip()
            src = str(source or "manual").strip() or "manual"

            if spool_id is not None:
                sid = str(spool_id).strip()
                if sid:
                    spool_row = self._require_spool_row_locked(sid)
                    self._mount_spool_locked(sid, pid, now)
                    mat = mat or str(spool_row["material_type"] or "").strip().upper()
                    sub = sub or str(spool_row["filament_subtype"] or "").strip()
                    col = col or str(spool_row["color"] or "").strip()
                    col_hex = col_hex or str(spool_row["color_hex"] or "#94a3b8").strip()
                    if src == "manual":
                        src = "spool"
                else:
                    self._unmount_printer_spool_locked(pid, now)

            if not mat:
                raise ValidationError("切换当前耗材必须提供 material_type 或有效 spool_id")

            updates: dict[str, Any] = {
                "active_material": mat,
                "active_filament_subtype": sub,
                "filament_subtype": sub,
                "active_color": col,
                "active_color_hex": col_hex or str(row["active_color_hex"] or "#94a3b8"),
                "active_filament_source": src,
                "updated_at": now,
            }
            if ams_trays is not None:
                if not isinstance(ams_trays, list):
                    raise ValidationError("ams_trays 必须为数组")
                updates["ams_trays_json"] = _json_dumps(ams_trays)
            set_clause = ", ".join(f"{k}=?" for k in updates)
            self._conn.execute(
                f"UPDATE printers SET {set_clause} WHERE printer_id=?",
                [*updates.values(), pid],
            )
            updated = self._require_printer_row_locked(pid)
            return self._printer_dict_from_row(updated)

    def mark_plate_swap(
        self,
        printer_id: str,
        *,
        plate_status: str,
        note: str = "",
        notify_captain_mech_lead: bool = False,
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Update printer build-plate status; optionally notify captain/mech_lead."""
        resolved_actor = self._require_known_actor(actor)
        require(can_report_plate_swap(resolved_actor), "当前角色无权上报热床/换盘状态")
        status_norm = str(plate_status or "").strip().upper()
        if status_norm not in VALID_PLATE_STATUSES:
            raise ValidationError(
                f"无效 plate_status：{plate_status}（可选：{', '.join(VALID_PLATE_STATUSES)}）"
            )
        note_clean = str(note or "").strip()

        with self._lock, self._conn:
            row = self._require_printer_row_locked(printer_id)
            pid = str(row["printer_id"])
            now = utc_iso()
            next_state = str(row["state"])
            if status_norm == "CLEAR" and next_state == "WAIT_PLATE_SWAP":
                next_state = "IDLE"
            elif status_norm == "NEEDS_SWAP" and next_state == "IDLE":
                next_state = "WAIT_PLATE_SWAP"

            self._conn.execute(
                """
                UPDATE printers
                SET state=?, plate_status=?, plate_note=?, plate_updated_by=?,
                    plate_updated_at=?, updated_at=?
                WHERE printer_id=?
                """,
                (
                    next_state,
                    status_norm,
                    note_clean,
                    resolved_actor["feishu_id"],
                    now,
                    now,
                    pid,
                ),
            )
            work_order = None
            if notify_captain_mech_lead:
                severity = "warn" if status_norm == "NEEDS_SWAP" else "info"
                lead_ids = self._active_lead_ids_locked()
                title = f"热床换盘状态通知 · {pid} [{status_norm}]"
                desc = note_clean or f"{resolved_actor['display_name']} 已将 {pid} 热床标记为 {status_norm}"
                work_order = self._insert_work_order_locked(
                    kind="plate_swap",
                    severity=severity,
                    printer_id=pid,
                    job_id=row["active_job_id"],
                    title=title,
                    description=desc,
                    from_feishu_id=resolved_actor["feishu_id"],
                    to_member_ids=lead_ids,
                    now=now,
                )
            updated = self._conn.execute(
                "SELECT * FROM printers WHERE printer_id=?", (pid,)
            ).fetchone()
            return {
                "printer": self._printer_dict_from_row(updated),
                "work_order": work_order,
            }

    # ------------------------------------------------------------------
    # Spool & Ledger Operations
    # ------------------------------------------------------------------

    def _material_summary_locked(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT
                material_type,
                COUNT(*) AS spool_count,
                SUM(CASE WHEN mounted_printer_id IS NOT NULL THEN 1 ELSE 0 END) AS mounted_count,
                SUM(CASE WHEN remaining_grams <= low_threshold_grams THEN 1 ELSE 0 END) AS low_count,
                SUM(CASE WHEN remaining_grams <= 0 THEN 1 ELSE 0 END) AS empty_count,
                SUM(initial_grams) AS initial_grams,
                SUM(remaining_grams) AS remaining_grams
            FROM filament_spools
            GROUP BY material_type
            ORDER BY material_type ASC
            """
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            init_g = round(float(row["initial_grams"] or 0.0), 2)
            rem_g = round(float(row["remaining_grams"] or 0.0), 2)
            result.append(
                {
                    "material_type": str(row["material_type"]),
                    "spool_count": int(row["spool_count"]),
                    "mounted_count": int(row["mounted_count"]),
                    "low_count": int(row["low_count"]),
                    "empty_count": int(row["empty_count"]),
                    "initial_grams": init_g,
                    "remaining_grams": rem_g,
                    "used_grams": round(max(0.0, init_g - rem_g), 2),
                    "total_initial_grams": init_g,
                    "total_remaining_grams": rem_g,
                    "total_used_grams": round(max(0.0, init_g - rem_g), 2),
                    "low_spools_count": int(row["low_count"]),
                }
            )
        return result

    def list_spools(self, ledger_limit: int = 30) -> dict[str, Any]:
        """Return spools, material_summary, and recent filament ledger entries."""
        with self._lock:
            names = self._member_name_map_locked()
            spool_rows = self._conn.execute(
                "SELECT * FROM filament_spools ORDER BY mounted_printer_id IS NULL, material_type ASC, spool_id ASC"
            ).fetchall()
            ledger_rows = self._conn.execute(
                "SELECT * FROM filament_ledger ORDER BY id DESC LIMIT ?",
                (max(1, int(ledger_limit)),),
            ).fetchall()
            ledger = [
                {
                    "id": int(row["id"]),
                    "spool_id": str(row["spool_id"]),
                    "job_id": row["job_id"],
                    "delta_grams": float(row["delta_grams"]),
                    "remaining_after": float(row["remaining_after"]),
                    "reason": str(row["reason"]),
                    "actor_feishu_id": str(row["actor_feishu_id"] or ""),
                    "actor_name": (
                        names.get(str(row["actor_feishu_id"]), str(row["actor_feishu_id"]))
                        if row["actor_feishu_id"]
                        else ""
                    ),
                    "created_at": row["created_at"],
                }
                for row in ledger_rows
            ]
            return {
                "spools": [self._spool_dict_from_row(row) for row in spool_rows],
                "material_summary": self._material_summary_locked(),
                "recent_ledger": ledger,
            }

    def _unmount_printer_spool_locked(self, printer_id: str, now: str) -> None:
        mounted_rows = self._conn.execute(
            "SELECT * FROM filament_spools WHERE mounted_printer_id=?", (printer_id,)
        ).fetchall()
        for row in mounted_rows:
            next_status = _compute_spool_status(
                float(row["remaining_grams"]),
                float(row["low_threshold_grams"]),
                None,
                None,
            )
            self._conn.execute(
                "UPDATE filament_spools SET mounted_printer_id=NULL, status=?, updated_at=? WHERE spool_id=?",
                (next_status, now, row["spool_id"]),
            )
        self._conn.execute(
            "UPDATE printers SET mounted_spool_id=NULL, updated_at=? WHERE printer_id=?",
            (now, printer_id),
        )

    def _mount_spool_locked(self, spool_id: str, printer_id: str, now: str) -> None:
        spool_row = self._require_spool_row_locked(spool_id)
        target_pid = self._resolve_printer_id_locked(printer_id)
        old_pid = spool_row["mounted_printer_id"]
        if old_pid and old_pid != target_pid:
            self._conn.execute(
                "UPDATE printers SET mounted_spool_id=NULL, updated_at=? WHERE printer_id=? AND mounted_spool_id=?",
                (now, old_pid, spool_id),
            )
        other_rows = self._conn.execute(
            "SELECT * FROM filament_spools WHERE mounted_printer_id=? AND spool_id<>?",
            (target_pid, spool_id),
        ).fetchall()
        for other in other_rows:
            other_status = _compute_spool_status(
                float(other["remaining_grams"]),
                float(other["low_threshold_grams"]),
                None,
                None,
            )
            self._conn.execute(
                "UPDATE filament_spools SET mounted_printer_id=NULL, status=?, updated_at=? WHERE spool_id=?",
                (other_status, now, other["spool_id"]),
            )
        next_status = _compute_spool_status(
            float(spool_row["remaining_grams"]),
            float(spool_row["low_threshold_grams"]),
            target_pid,
            str(spool_row["status"]),
        )
        self._conn.execute(
            "UPDATE filament_spools SET mounted_printer_id=?, status=?, updated_at=? WHERE spool_id=?",
            (target_pid, next_status, now, spool_id),
        )
        self._conn.execute(
            """
            UPDATE printers
            SET mounted_spool_id=?,
                active_material=?,
                active_filament_subtype=?,
                filament_subtype=?,
                active_color=?,
                active_color_hex=?,
                active_filament_source='spool',
                updated_at=?
            WHERE printer_id=?
            """,
            (
                spool_id,
                str(spool_row["material_type"] or "").strip().upper(),
                str(spool_row["filament_subtype"] or "").strip(),
                str(spool_row["filament_subtype"] or "").strip(),
                str(spool_row["color"] or "").strip(),
                str(spool_row["color_hex"] or "#94a3b8").strip(),
                now,
                target_pid,
            ),
        )

    def _next_spool_id_locked(self, material_type: str) -> str:
        prefix = f"SPL-{material_type.upper()}-"
        rows = self._conn.execute(
            "SELECT spool_id FROM filament_spools WHERE spool_id LIKE ?",
            (prefix + "%",),
        ).fetchall()
        max_seq = 0
        for row in rows:
            try:
                seq = int(str(row[0]).rsplit("-", 1)[-1])
                if seq > max_seq:
                    max_seq = seq
            except ValueError:
                continue
        return f"{prefix}{max_seq + 1:02d}"

    def add_spool(
        self,
        *,
        material_type: str,
        spool_id: str | None = None,
        filament_subtype: str = "",
        brand: str = "",
        color: str = "",
        color_hex: str = "#94a3b8",
        initial_grams: float = 1000.0,
        remaining_grams: float | None = None,
        low_threshold_grams: float = 200.0,
        status: str | None = None,
        mounted_printer_id: str | None = None,
        location: str = "",
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Add a new filament spool and record its initial ledger entry."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_consumables(resolved_actor), "当前角色无权入库或添加耗材")
        mat = str(material_type or "").strip().upper()
        if not mat:
            raise ValidationError("material_type 不能为空")
        init_g = float(initial_grams)
        if init_g <= 0:
            raise ValidationError("initial_grams 必须大于 0")
        rem_g = max(0.0, float(remaining_grams if remaining_grams is not None else init_g))
        low_g = max(0.0, float(low_threshold_grams))
        if status is not None and status not in VALID_SPOOL_STATUSES:
            raise ValidationError(f"无效料盘状态：{status}")

        with self._lock, self._conn:
            sid = str(spool_id or "").strip() or self._next_spool_id_locked(mat)
            if self._conn.execute(
                "SELECT 1 FROM filament_spools WHERE spool_id=?", (sid,)
            ).fetchone():
                raise ConflictError(f"料盘已存在：{sid}")
            mounted_pid = (
                self._resolve_printer_id_locked(mounted_printer_id)
                if mounted_printer_id
                else None
            )
            now = utc_iso()
            computed_status = _compute_spool_status(rem_g, low_g, mounted_pid, status)
            self._conn.execute(
                """
                INSERT INTO filament_spools(
                    spool_id, material_type, filament_subtype, brand, color, color_hex,
                    initial_grams, remaining_grams, low_threshold_grams, status,
                    mounted_printer_id, location, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sid,
                    mat,
                    str(filament_subtype or "").strip(),
                    str(brand or "").strip(),
                    str(color or "").strip(),
                    str(color_hex or "#94a3b8").strip(),
                    init_g,
                    rem_g,
                    low_g,
                    computed_status,
                    None,
                    str(location or "").strip(),
                    now,
                ),
            )
            if mounted_pid:
                self._mount_spool_locked(sid, mounted_pid, now)
            self._conn.execute(
                """
                INSERT INTO filament_ledger(
                    spool_id, job_id, delta_grams, remaining_after, reason, actor_feishu_id, created_at
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (sid, None, round(rem_g, 2), round(rem_g, 2), "spool_added", resolved_actor["feishu_id"], now),
            )
            if rem_g <= low_g:
                self._maybe_create_low_spool_ticket_locked(
                    sid, mat, rem_g, low_g, mounted_pid, resolved_actor["feishu_id"], now
                )
            row = self._require_spool_row_locked(sid)
            return self._spool_dict_from_row(row)

    def update_spool(
        self,
        spool_id: str,
        *,
        actor: dict[str, Any] | str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Edit spool metadata or mount/unmount it on a printer."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_consumables(resolved_actor), "当前角色无权修改或挂载耗材")
        with self._lock, self._conn:
            row = self._require_spool_row_locked(spool_id)
            now = utc_iso()

            if "mounted_printer_id" in fields:
                target = fields["mounted_printer_id"]
                if target:
                    self._mount_spool_locked(spool_id, str(target), now)
                else:
                    old_pid = row["mounted_printer_id"]
                    if old_pid:
                        self._conn.execute(
                            "UPDATE printers SET mounted_spool_id=NULL, updated_at=? WHERE printer_id=? AND mounted_spool_id=?",
                            (now, old_pid, spool_id),
                        )
                    self._conn.execute(
                        "UPDATE filament_spools SET mounted_printer_id=NULL, updated_at=? WHERE spool_id=?",
                        (now, spool_id),
                    )
                row = self._require_spool_row_locked(spool_id)

            mat = str(fields.get("material_type") or row["material_type"]).strip().upper()
            subtype = (
                str(fields["filament_subtype"]).strip()
                if "filament_subtype" in fields and fields["filament_subtype"] is not None
                else str(row["filament_subtype"] or "")
            )
            brand = (
                str(fields["brand"]).strip()
                if "brand" in fields and fields["brand"] is not None
                else str(row["brand"])
            )
            color = (
                str(fields["color"]).strip()
                if "color" in fields and fields["color"] is not None
                else str(row["color"])
            )
            color_hex = (
                str(fields["color_hex"]).strip()
                if "color_hex" in fields and fields["color_hex"] is not None
                else str(row["color_hex"])
            )
            location = (
                str(fields["location"]).strip()
                if "location" in fields and fields["location"] is not None
                else str(row["location"])
            )
            init_g = (
                float(fields["initial_grams"])
                if "initial_grams" in fields and fields["initial_grams"] is not None
                else float(row["initial_grams"])
            )
            low_g = (
                max(0.0, float(fields["low_threshold_grams"]))
                if "low_threshold_grams" in fields and fields["low_threshold_grams"] is not None
                else float(row["low_threshold_grams"])
            )
            rem_g = (
                max(0.0, float(fields["remaining_grams"]))
                if "remaining_grams" in fields and fields["remaining_grams"] is not None
                else float(row["remaining_grams"])
            )
            req_status = fields.get("status")
            if req_status is not None and req_status not in VALID_SPOOL_STATUSES:
                raise ValidationError(f"无效料盘状态：{req_status}")
            status = _compute_spool_status(
                rem_g,
                low_g,
                row["mounted_printer_id"],
                req_status if req_status is not None else str(row["status"]),
            )
            self._conn.execute(
                """
                UPDATE filament_spools
                SET material_type=?, filament_subtype=?, brand=?, color=?, color_hex=?,
                    initial_grams=?, remaining_grams=?, low_threshold_grams=?, status=?,
                    location=?, updated_at=?
                WHERE spool_id=?
                """,
                (
                    mat,
                    subtype,
                    brand,
                    color,
                    color_hex,
                    init_g,
                    rem_g,
                    low_g,
                    status,
                    location,
                    now,
                    spool_id,
                ),
            )
            if rem_g <= low_g and rem_g != float(row["remaining_grams"]):
                self._maybe_create_low_spool_ticket_locked(
                    spool_id,
                    mat,
                    rem_g,
                    low_g,
                    row["mounted_printer_id"],
                    resolved_actor["feishu_id"],
                    now,
                )
            updated = self._require_spool_row_locked(spool_id)
            return self._spool_dict_from_row(updated)

    def adjust_spool(
        self,
        spool_id: str,
        *,
        delta_grams: float | None = None,
        remaining_grams: float | None = None,
        reason: str = "manual_adjust",
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Adjust spool remaining grams (delta or absolute) and write a ledger entry."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_consumables(resolved_actor), "当前角色无权核销或校准耗材余量")
        if delta_grams is None and remaining_grams is None:
            raise ValidationError("必须提供 delta_grams 或 remaining_grams")

        with self._lock, self._conn:
            row = self._require_spool_row_locked(spool_id)
            old_rem = float(row["remaining_grams"])
            if remaining_grams is not None:
                target_rem = max(0.0, float(remaining_grams))
            else:
                target_rem = max(0.0, old_rem + float(delta_grams))
            applied_delta = round(target_rem - old_rem, 2)
            target_rem = round(target_rem, 2)
            now = utc_iso()
            next_status = _compute_spool_status(
                target_rem,
                float(row["low_threshold_grams"]),
                row["mounted_printer_id"],
                str(row["status"]),
            )
            self._conn.execute(
                "UPDATE filament_spools SET remaining_grams=?, status=?, updated_at=? WHERE spool_id=?",
                (target_rem, next_status, now, spool_id),
            )
            self._conn.execute(
                """
                INSERT INTO filament_ledger(
                    spool_id, job_id, delta_grams, remaining_after, reason, actor_feishu_id, created_at
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (
                    spool_id,
                    None,
                    applied_delta,
                    target_rem,
                    str(reason or "manual_adjust").strip() or "manual_adjust",
                    resolved_actor["feishu_id"],
                    now,
                ),
            )
            alert_ticket = None
            if target_rem <= float(row["low_threshold_grams"]):
                alert_ticket = self._maybe_create_low_spool_ticket_locked(
                    spool_id,
                    str(row["material_type"]),
                    target_rem,
                    float(row["low_threshold_grams"]),
                    row["mounted_printer_id"],
                    resolved_actor["feishu_id"],
                    now,
                )
            updated = self._require_spool_row_locked(spool_id)
            return {
                "spool": self._spool_dict_from_row(updated),
                "alert_ticket": alert_ticket,
            }

    def _deduct_spool_for_job_locked(
        self,
        *,
        spool_id: str | None,
        printer_row: sqlite3.Row,
        job_id: str,
        grams: float,
        reason: str,
        actor_feishu_id: str,
        now: str,
        job_material_type: str = "",
    ) -> dict[str, Any] | None:
        if grams <= 0:
            return None
        target_sid = spool_id
        if not target_sid and printer_row["mounted_spool_id"]:
            mounted_row = self._conn.execute(
                "SELECT spool_id, material_type FROM filament_spools WHERE spool_id=?",
                (printer_row["mounted_spool_id"],),
            ).fetchone()
            if mounted_row:
                job_mat = str(job_material_type or "").strip().upper()
                mounted_mat = str(mounted_row["material_type"] or "").strip().upper()
                if not job_mat or not mounted_mat or job_mat == mounted_mat:
                    target_sid = str(mounted_row["spool_id"])
        if not target_sid:
            return None
        spool_row = self._conn.execute(
            "SELECT * FROM filament_spools WHERE spool_id=?", (target_sid,)
        ).fetchone()
        if not spool_row:
            return None
        old_rem = float(spool_row["remaining_grams"])
        new_rem = round(max(0.0, old_rem - float(grams)), 2)
        applied_delta = round(new_rem - old_rem, 2)
        next_status = _compute_spool_status(
            new_rem,
            float(spool_row["low_threshold_grams"]),
            spool_row["mounted_printer_id"],
            str(spool_row["status"]),
        )
        self._conn.execute(
            "UPDATE filament_spools SET remaining_grams=?, status=?, updated_at=? WHERE spool_id=?",
            (new_rem, next_status, now, target_sid),
        )
        self._conn.execute(
            """
            INSERT INTO filament_ledger(
                spool_id, job_id, delta_grams, remaining_after, reason, actor_feishu_id, created_at
            ) VALUES(?,?,?,?,?,?,?)
            """,
            (target_sid, job_id, applied_delta, new_rem, reason, actor_feishu_id, now),
        )
        if new_rem <= float(spool_row["low_threshold_grams"]):
            return self._maybe_create_low_spool_ticket_locked(
                target_sid,
                str(spool_row["material_type"]),
                new_rem,
                float(spool_row["low_threshold_grams"]),
                spool_row["mounted_printer_id"],
                actor_feishu_id,
                now,
                job_id=job_id,
            )
        return None

    def _maybe_create_low_spool_ticket_locked(
        self,
        spool_id: str,
        material_type: str,
        remaining_grams: float,
        threshold_grams: float,
        mounted_printer_id: str | None,
        actor_feishu_id: str,
        now: str,
        *,
        job_id: str | None = None,
    ) -> dict[str, Any] | None:
        existing = self._conn.execute(
            """
            SELECT ticket_id FROM work_orders
            WHERE kind='filament_low' AND status <> 'resolved'
              AND (title LIKE ? OR description LIKE ?)
            LIMIT 1
            """,
            (f"%{spool_id}%", f"%{spool_id}%"),
        ).fetchone()
        if existing:
            return None
        severity = "critical" if remaining_grams <= 0 else "warn"
        lead_ids = self._active_lead_ids_locked()
        title = (
            f"耗材余量告急 [{spool_id}]"
            if remaining_grams > 0
            else f"耗材已耗尽 [{spool_id}]"
        )
        printer_hint = f"，当前挂载于 {mounted_printer_id}" if mounted_printer_id else ""
        desc = (
            f"料盘 {spool_id}（{material_type}）当前剩余 {remaining_grams:.1f}g"
            f"（预警阈值 {threshold_grams:.1f}g）{printer_hint}，请及时补料或更换新盘。"
        )
        return self._insert_work_order_locked(
            kind="filament_low",
            severity=severity,
            printer_id=mounted_printer_id,
            job_id=job_id,
            title=title,
            description=desc,
            from_feishu_id=actor_feishu_id,
            to_member_ids=lead_ids,
            now=now,
        )

    # ------------------------------------------------------------------
    # Print Job Operations & Queue Ordering
    # ------------------------------------------------------------------

    def _validate_and_normalize_parts_vehicle_locked(
        self,
        vehicle: str | None,
        parts: Any,
    ) -> tuple[str, list[dict[str, Any]]]:
        norm_job_vehicle = normalize_vehicle(vehicle)
        if parts is None:
            parts_list: list[dict[str, Any]] = []
        elif isinstance(parts, list):
            parts_list = parts
        else:
            raise ValidationError("parts 必须为零件列表")

        normalized_parts: list[dict[str, Any]] = []
        vehicles_seen: set[str] = set()
        if norm_job_vehicle:
            vehicles_seen.add(norm_job_vehicle)

        for entry in parts_list:
            if not isinstance(entry, dict):
                raise ValidationError("parts 列表元素必须为对象")
            part_copy = dict(entry)
            if "vehicle" in part_copy and part_copy["vehicle"] is not None:
                pv = normalize_vehicle(str(part_copy["vehicle"]))
                if pv:
                    vehicles_seen.add(pv)
                    part_copy["vehicle"] = pv
            if "part_code" not in part_copy and "part_id" in part_copy:
                part_copy["part_code"] = str(part_copy.get("part_id") or "")
            if "part_name" not in part_copy and "display_name" in part_copy:
                part_copy["part_name"] = str(part_copy.get("display_name") or "")
            part_copy["qty"] = max(1, int(part_copy.get("qty") or 1))
            part_copy.setdefault("revision", "")
            part_copy.setdefault("stl_path", "")
            normalized_parts.append(part_copy)

        if len(vehicles_seen) > 1:
            raise ValidationError(
                f"同一打印盘禁止混排不同整车零件（检测到：{', '.join(sorted(vehicles_seen))}）"
            )
        final_vehicle = next(iter(vehicles_seen), "") if vehicles_seen else ""
        return final_vehicle, normalized_parts

    def _renumber_printer_queue_locked(self, printer_id: str, now: str) -> None:
        rows = self._conn.execute(
            """
            SELECT job_id, queue_order FROM print_jobs
            WHERE printer_id=? AND status='queued'
            ORDER BY queue_order ASC, created_at ASC, job_id ASC
            """,
            (printer_id,),
        ).fetchall()
        for idx, row in enumerate(rows, start=1):
            if int(row["queue_order"]) != idx:
                self._conn.execute(
                    "UPDATE print_jobs SET queue_order=?, updated_at=? WHERE job_id=?",
                    (idx, now, row["job_id"]),
                )

    def list_jobs(
        self,
        *,
        printer_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List print jobs filtered optionally by printer_id and/or status."""
        with self._lock:
            clauses: list[str] = []
            values: list[Any] = []
            if printer_id:
                clauses.append("printer_id=?")
                values.append(self._resolve_printer_id_locked(printer_id))
            if status:
                st = str(status).strip()
                if st not in VALID_JOB_STATUSES:
                    raise ValidationError(f"无效任务状态：{st}")
                clauses.append("status=?")
                values.append(st)
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._conn.execute(
                f"""
                SELECT * FROM print_jobs{where}
                ORDER BY
                    CASE status
                        WHEN 'printing' THEN 0
                        WHEN 'queued' THEN 1
                        WHEN 'rework_required' THEN 2
                        WHEN 'succeeded' THEN 3
                        ELSE 4
                    END,
                    printer_id ASC,
                    queue_order ASC,
                    created_at DESC
                """,
                values,
            ).fetchall()
            names = self._member_name_map_locked()
            printer_mats = self._printer_active_material_map_locked()
            return [self._job_dict_from_row(row, names, printer_mats) for row in rows]

    def get_job(self, job_id: str) -> dict[str, Any]:
        """Return a single print job by ID."""
        with self._lock:
            row = self._require_job_row_locked(job_id)
            return self._job_dict_from_row(row)

    def _create_job_locked(
        self,
        *,
        title: str,
        printer_id: str,
        part_code: str = "",
        priority: str = "normal",
        queue_order: int | None = None,
        material_type: str = "",
        filament_subtype: str = "",
        spool_id: str | None = None,
        estimated_grams: float = 0.0,
        estimated_min: int = 0,
        plate_name: str = "",
        plate_index: int = 1,
        plate_total: int = 1,
        batch_id: str = "",
        threemf_path: str = "",
        preview_image_path: str = "",
        vehicle: str = "",
        subsystem: str = "",
        revision: str = "",
        parts: list[dict[str, Any]] | None = None,
        qa_checklist: list[Any] | dict[str, Any] | None = None,
        blockers: list[Any] | None = None,
        assigned_to: str = "",
        rework_of_job_id: str | None = None,
        rework_count: int = 0,
        rework_reason: str = "",
        qa_note: str = "",
        notes: str = "",
        resolved_actor: dict[str, Any],
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValidationError("任务标题不能为空")
        prio = str(priority or "normal").strip().lower()
        if prio not in VALID_JOB_PRIORITIES:
            raise ValidationError(f"无效优先级：{prio}")

        norm_vehicle, norm_parts = self._validate_and_normalize_parts_vehicle_locked(vehicle, parts)
        printer_row = self._require_printer_row_locked(printer_id)
        canonical_pid = str(printer_row["printer_id"])
        if spool_id:
            self._require_spool_row_locked(str(spool_id))
        mat = str(
            material_type or printer_row["active_material"] or printer_row["default_material"]
        ).strip().upper()
        subtype = str(
            filament_subtype
            or (
                printer_row["active_filament_subtype"]
                if not material_type or mat == str(printer_row["active_material"] or "").upper()
                else ""
            )
            or ""
        ).strip()
        now = utc_iso()
        job_id = self._next_id_locked("print_jobs", "job_id", "JOB")

        existing_queued = self._conn.execute(
            "SELECT job_id FROM print_jobs WHERE printer_id=? AND status='queued' ORDER BY queue_order ASC, created_at ASC",
            (canonical_pid,),
        ).fetchall()
        next_order = len(existing_queued) + 1
        desired_order = int(queue_order) if queue_order is not None else next_order
        desired_order = max(1, min(next_order, desired_order))

        if desired_order <= len(existing_queued):
            self._conn.execute(
                """
                UPDATE print_jobs SET queue_order = queue_order + 1, updated_at=?
                WHERE printer_id=? AND status='queued' AND queue_order >= ?
                """,
                (now, canonical_pid, desired_order),
            )

        self._conn.execute(
            """
            INSERT INTO print_jobs(
                job_id, title, part_code, printer_id, priority, queue_order, status,
                material_type, filament_subtype, spool_id, estimated_grams, actual_grams,
                estimated_min, plate_name, plate_index, plate_total, batch_id,
                threemf_path, preview_image_path, vehicle, subsystem, revision,
                parts_json, qa_checklist_json, blockers_json,
                assigned_to, created_by, rework_of_job_id, parent_job_id, rework_count,
                rework_reason, verified_by, qa_note, filament_deducted, notes, version,
                created_at, updated_at, started_at, finished_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                job_id,
                clean_title,
                str(part_code or "").strip(),
                canonical_pid,
                prio,
                desired_order,
                "queued",
                mat,
                subtype,
                str(spool_id).strip() if spool_id else None,
                max(0.0, float(estimated_grams or 0.0)),
                None,
                max(0, int(estimated_min or 0)),
                str(plate_name or "").strip(),
                max(1, int(plate_index or 1)),
                max(1, int(plate_total or 1)),
                str(batch_id or "").strip(),
                str(threemf_path or "").strip(),
                str(preview_image_path or "").strip(),
                norm_vehicle,
                str(subsystem or "").strip(),
                str(revision or "").strip(),
                _json_dumps(norm_parts),
                _json_dumps(qa_checklist if qa_checklist is not None else []),
                _json_dumps(blockers if blockers is not None else []),
                str(assigned_to or "").strip(),
                resolved_actor["feishu_id"],
                rework_of_job_id,
                rework_of_job_id,
                int(rework_count or 0),
                str(rework_reason or "").strip(),
                "",
                str(qa_note or "").strip(),
                0,
                str(notes or "").strip(),
                1,
                now,
                now,
                None,
                None,
            ),
        )
        self._renumber_printer_queue_locked(canonical_pid, now)
        row = self._require_job_row_locked(job_id)
        return self._job_dict_from_row(row)

    def create_job(
        self,
        *,
        title: str,
        printer_id: str,
        part_code: str = "",
        priority: str = "normal",
        queue_order: int | None = None,
        material_type: str = "",
        filament_subtype: str = "",
        spool_id: str | None = None,
        estimated_grams: float = 0.0,
        estimated_min: int = 0,
        plate_name: str = "",
        plate_index: int = 1,
        plate_total: int = 1,
        batch_id: str = "",
        threemf_path: str = "",
        preview_image_path: str = "",
        vehicle: str = "",
        subsystem: str = "",
        revision: str = "",
        parts: list[dict[str, Any]] | None = None,
        qa_checklist: list[Any] | dict[str, Any] | None = None,
        blockers: list[Any] | None = None,
        assigned_to: str = "",
        rework_of_job_id: str | None = None,
        rework_count: int = 0,
        rework_reason: str = "",
        qa_note: str = "",
        notes: str = "",
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Create a queued print job (requires dispatch role)."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_dispatch(resolved_actor), "当前角色无权创建打印排产任务")
        with self._lock, self._conn:
            return self._create_job_locked(
                title=title,
                printer_id=printer_id,
                part_code=part_code,
                priority=priority,
                queue_order=queue_order,
                material_type=material_type,
                filament_subtype=filament_subtype,
                spool_id=spool_id,
                estimated_grams=estimated_grams,
                estimated_min=estimated_min,
                plate_name=plate_name,
                plate_index=plate_index,
                plate_total=plate_total,
                batch_id=batch_id,
                threemf_path=threemf_path,
                preview_image_path=preview_image_path,
                vehicle=vehicle,
                subsystem=subsystem,
                revision=revision,
                parts=parts,
                qa_checklist=qa_checklist,
                blockers=blockers,
                assigned_to=assigned_to,
                rework_of_job_id=rework_of_job_id,
                rework_count=rework_count,
                rework_reason=rework_reason,
                qa_note=qa_note,
                notes=notes,
                resolved_actor=resolved_actor,
            )

    def update_job(
        self,
        job_id: str,
        *,
        actor: dict[str, Any] | str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Update editable job fields (requires dispatch role)."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_dispatch(resolved_actor), "当前角色无权编辑或改派打印任务")
        with self._lock, self._conn:
            row = self._require_job_row_locked(job_id)
            old_pid = str(row["printer_id"])
            updates: dict[str, Any] = {}
            now = utc_iso()

            if "title" in fields and fields["title"] is not None:
                clean = str(fields["title"]).strip()
                if not clean:
                    raise ValidationError("任务标题不能为空")
                updates["title"] = clean
            if "part_code" in fields and fields["part_code"] is not None:
                updates["part_code"] = str(fields["part_code"]).strip()
            if "priority" in fields and fields["priority"] is not None:
                prio = str(fields["priority"]).strip().lower()
                if prio not in VALID_JOB_PRIORITIES:
                    raise ValidationError(f"无效优先级：{prio}")
                updates["priority"] = prio
            if "material_type" in fields and fields["material_type"] is not None:
                updates["material_type"] = str(fields["material_type"]).strip().upper()
            if "filament_subtype" in fields and fields["filament_subtype"] is not None:
                updates["filament_subtype"] = str(fields["filament_subtype"]).strip()
            if "spool_id" in fields:
                sid = fields["spool_id"]
                if sid:
                    self._require_spool_row_locked(str(sid))
                updates["spool_id"] = str(sid).strip() if sid else None
            if "estimated_grams" in fields and fields["estimated_grams"] is not None:
                updates["estimated_grams"] = max(0.0, float(fields["estimated_grams"]))
            if "actual_grams" in fields:
                updates["actual_grams"] = (
                    max(0.0, float(fields["actual_grams"]))
                    if fields["actual_grams"] is not None
                    else None
                )
            if "estimated_min" in fields:
                updates["estimated_min"] = (
                    max(0, int(fields["estimated_min"]))
                    if fields["estimated_min"] is not None
                    else 0
                )
            if "assigned_to" in fields:
                updates["assigned_to"] = (
                    str(fields["assigned_to"]).strip()
                    if fields["assigned_to"] is not None
                    else ""
                )
            for text_col in (
                "plate_name",
                "batch_id",
                "threemf_path",
                "preview_image_path",
                "subsystem",
                "revision",
                "verified_by",
                "qa_note",
                "notes",
            ):
                if text_col in fields and fields[text_col] is not None:
                    updates[text_col] = str(fields[text_col]).strip()
            if "plate_index" in fields and fields["plate_index"] is not None:
                updates["plate_index"] = max(1, int(fields["plate_index"]))
            if "plate_total" in fields and fields["plate_total"] is not None:
                updates["plate_total"] = max(1, int(fields["plate_total"]))
            if "qa_checklist" in fields and fields["qa_checklist"] is not None:
                updates["qa_checklist_json"] = _json_dumps(fields["qa_checklist"])
            if "blockers" in fields and fields["blockers"] is not None:
                if not isinstance(fields["blockers"], list):
                    raise ValidationError("blockers 必须为数组")
                updates["blockers_json"] = _json_dumps(fields["blockers"])

            if "vehicle" in fields or "parts" in fields:
                candidate_vehicle = (
                    fields["vehicle"] if "vehicle" in fields else row["vehicle"]
                )
                candidate_parts = (
                    fields["parts"]
                    if "parts" in fields
                    else _json_loads(row["parts_json"], [])
                )
                norm_vehicle, norm_parts = self._validate_and_normalize_parts_vehicle_locked(
                    candidate_vehicle, candidate_parts
                )
                updates["vehicle"] = norm_vehicle
                updates["parts_json"] = _json_dumps(norm_parts)

            new_pid = old_pid
            if "printer_id" in fields and fields["printer_id"] is not None:
                new_pid = self._resolve_printer_id_locked(str(fields["printer_id"]))
                if new_pid != old_pid and row["status"] == "printing":
                    raise ConflictError("正在打印中的任务不允许直接更换机台")
                updates["printer_id"] = new_pid
                if new_pid != old_pid and row["status"] == "queued":
                    max_row = self._conn.execute(
                        "SELECT COALESCE(MAX(queue_order), 0) FROM print_jobs WHERE printer_id=? AND status='queued'",
                        (new_pid,),
                    ).fetchone()
                    updates["queue_order"] = int(max_row[0]) + 1

            if updates:
                updates["version"] = int(row["version"]) + 1
                updates["updated_at"] = now
                set_clause = ", ".join(f"{col}=?" for col in updates)
                self._conn.execute(
                    f"UPDATE print_jobs SET {set_clause} WHERE job_id=?",
                    [*updates.values(), job_id],
                )
                if row["status"] == "queued":
                    self._renumber_printer_queue_locked(old_pid, now)
                    if new_pid != old_pid:
                        self._renumber_printer_queue_locked(new_pid, now)
            updated = self._require_job_row_locked(job_id)
            return self._job_dict_from_row(updated)

    def move_job(
        self,
        job_id: str,
        *,
        direction: str | None = None,
        queue_order: int | None = None,
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Reorder a queued job within its printer queue (`direction` or target `queue_order`)."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_dispatch(resolved_actor), "当前角色无权调整队列顺序")
        with self._lock, self._conn:
            row = self._require_job_row_locked(job_id)
            if row["status"] != "queued":
                raise ConflictError("只有排队中（queued）的任务可以调整顺序")
            pid = str(row["printer_id"])
            queued_rows = self._conn.execute(
                """
                SELECT job_id, queue_order FROM print_jobs
                WHERE printer_id=? AND status='queued'
                ORDER BY queue_order ASC, created_at ASC, job_id ASC
                """,
                (pid,),
            ).fetchall()
            ordered_ids = [str(item["job_id"]) for item in queued_rows]
            idx = ordered_ids.index(job_id)
            if direction is not None:
                dir_norm = str(direction).strip().lower()
                if dir_norm == "up":
                    target_idx = max(0, idx - 1)
                elif dir_norm == "down":
                    target_idx = min(len(ordered_ids) - 1, idx + 1)
                else:
                    raise ValidationError("direction 仅支持 up 或 down")
            elif queue_order is not None:
                target_idx = max(0, min(len(ordered_ids) - 1, int(queue_order) - 1))
            else:
                raise ValidationError("必须提供 direction 或 queue_order")

            if target_idx != idx:
                moved = ordered_ids.pop(idx)
                ordered_ids.insert(target_idx, moved)
                now = utc_iso()
                for pos, jid in enumerate(ordered_ids, start=1):
                    self._conn.execute(
                        "UPDATE print_jobs SET queue_order=?, version=version+1, updated_at=? WHERE job_id=?",
                        (pos, now, jid),
                    )
            updated = self._require_job_row_locked(job_id)
            return self._job_dict_from_row(updated)

    def transition_job_status(
        self,
        job_id: str,
        new_status: str,
        *,
        actual_grams: float | None = None,
        rework_reason: str | None = None,
        qa_note: str | None = None,
        verified_by: str | None = None,
        create_rework_job: bool = False,
        notify_captain_mech_lead: bool | None = None,
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Transition a print job status with strict RBAC and idempotent filament deduction."""
        resolved_actor = self._require_known_actor(actor)
        target_status = str(new_status or "").strip().lower()

        # Check RBAC BEFORE status validity on Keeper-restricted targets
        if target_status in ("succeeded", "rework_required"):
            require(can_report_outcome(resolved_actor), "当前角色无权上报打印结果")
        elif target_status in ("printing", "cancelled", "queued"):
            require(can_manage_dispatch(resolved_actor), "当前角色无权执行排产/启停/取消操作")
        else:
            require(can_report_outcome(resolved_actor), "当前角色无权操作打印任务状态")
            raise ValidationError(f"无效任务状态：{target_status}")

        if target_status == "rework_required" and rework_reason is not None:
            cleaned_reason = str(rework_reason).strip()
            if cleaned_reason and cleaned_reason not in VALID_REWORK_REASONS:
                raise ValidationError(
                    f"无效返工原因：{cleaned_reason}（可选：{', '.join(VALID_REWORK_REASONS)}）"
                )

        with self._lock, self._conn:
            job_row = self._require_job_row_locked(job_id)
            printer_row = self._require_printer_row_locked(str(job_row["printer_id"]))
            pid = str(printer_row["printer_id"])
            cur_status = str(job_row["status"])
            now = utc_iso()

            rework_job: dict[str, Any] | None = None
            work_order: dict[str, Any] | None = None
            alert_ticket: dict[str, Any] | None = None

            if target_status == "printing":
                if cur_status == "printing":
                    return {
                        "job": self._job_dict_from_row(job_row),
                        "printer": self._printer_dict_from_row(printer_row),
                        "rework_job": None,
                        "work_order": None,
                        "alert_ticket": None,
                    }
                if cur_status in ("succeeded", "cancelled"):
                    raise ConflictError(f"任务当前为 {cur_status}，无法直接启动打印")
                other = self._conn.execute(
                    "SELECT job_id FROM print_jobs WHERE printer_id=? AND status='printing' AND job_id<>? LIMIT 1",
                    (pid, job_id),
                ).fetchone()
                if other:
                    raise ConflictError(
                        f"打印机 {pid} 已有正在进行的任务 {other['job_id']}"
                    )
                self._conn.execute(
                    """
                    UPDATE print_jobs
                    SET status='printing', started_at=COALESCE(started_at, ?),
                        version=version+1, updated_at=?
                    WHERE job_id=?
                    """,
                    (now, now, job_id),
                )
                self._conn.execute(
                    """
                    UPDATE printers
                    SET state='PRINTING', active_job_id=?, plate_status='OCCUPIED', updated_at=?
                    WHERE printer_id=?
                    """,
                    (job_id, now, pid),
                )
                self._renumber_printer_queue_locked(pid, now)

            elif target_status == "succeeded":
                if cur_status in ("cancelled", "rework_required"):
                    raise ConflictError(f"任务当前为 {cur_status}，不能直接标记为成功")
                deduct_grams = (
                    max(0.0, float(actual_grams))
                    if actual_grams is not None
                    else float(job_row["estimated_grams"] or 0.0)
                )
                final_actual = (
                    max(0.0, float(actual_grams))
                    if actual_grams is not None
                    else (
                        float(job_row["actual_grams"])
                        if job_row["actual_grams"] is not None
                        else deduct_grams
                    )
                )
                if not job_row["filament_deducted"]:
                    alert_ticket = self._deduct_spool_for_job_locked(
                        spool_id=job_row["spool_id"],
                        printer_row=printer_row,
                        job_id=job_id,
                        grams=deduct_grams,
                        reason="job_succeeded",
                        actor_feishu_id=resolved_actor["feishu_id"],
                        now=now,
                        job_material_type=str(job_row["material_type"] or ""),
                    )
                verifier = str(verified_by or "").strip() or str(job_row["verified_by"] or "") or resolved_actor["feishu_id"]
                note_val = str(qa_note).strip() if qa_note is not None else str(job_row["qa_note"] or "")
                if cur_status != "succeeded" or not job_row["filament_deducted"]:
                    self._conn.execute(
                        """
                        UPDATE print_jobs
                        SET status='succeeded', actual_grams=?, filament_deducted=1,
                            verified_by=?, qa_note=?, finished_at=COALESCE(finished_at, ?),
                            version=version+1, updated_at=?
                        WHERE job_id=?
                        """,
                        (final_actual, verifier, note_val, now, now, job_id),
                    )
                if printer_row["active_job_id"] == job_id or (
                    cur_status == "printing" and printer_row["state"] == "PRINTING"
                ):
                    self._conn.execute(
                        """
                        UPDATE printers
                        SET state='WAIT_PLATE_SWAP', plate_status='NEEDS_SWAP',
                            active_job_id=NULL, updated_at=?
                        WHERE printer_id=?
                        """,
                        (now, pid),
                    )
                if cur_status == "queued":
                    self._renumber_printer_queue_locked(pid, now)

            elif target_status == "rework_required":
                if cur_status in ("succeeded", "cancelled"):
                    raise ConflictError(f"任务当前为 {cur_status}，不能标记为返工")
                already_rework = cur_status == "rework_required"
                reason_val = (
                    str(rework_reason).strip()
                    if rework_reason is not None and str(rework_reason).strip()
                    else (str(job_row["rework_reason"] or "") or "other")
                )
                note_val = str(qa_note).strip() if qa_note is not None else str(job_row["qa_note"] or "")
                verifier = str(verified_by or "").strip() or str(job_row["verified_by"] or "") or resolved_actor["feishu_id"]
                waste_grams = max(0.0, float(actual_grams)) if actual_grams is not None else None

                new_filament_deducted = int(job_row["filament_deducted"])
                if not job_row["filament_deducted"] and waste_grams is not None and waste_grams > 0:
                    alert_ticket = self._deduct_spool_for_job_locked(
                        spool_id=job_row["spool_id"],
                        printer_row=printer_row,
                        job_id=job_id,
                        grams=waste_grams,
                        reason="job_rework_waste",
                        actor_feishu_id=resolved_actor["feishu_id"],
                        now=now,
                        job_material_type=str(job_row["material_type"] or ""),
                    )
                    new_filament_deducted = 1

                next_rework_count = (
                    int(job_row["rework_count"] or 0)
                    if already_rework
                    else int(job_row["rework_count"] or 0) + 1
                )
                if not already_rework:
                    self._conn.execute(
                        """
                        UPDATE print_jobs
                        SET status='rework_required', rework_reason=?, rework_count=?,
                            actual_grams=COALESCE(?, actual_grams), filament_deducted=?,
                            verified_by=?, qa_note=?, finished_at=COALESCE(finished_at, ?),
                            version=version+1, updated_at=?
                        WHERE job_id=?
                        """,
                        (
                            reason_val,
                            next_rework_count,
                            waste_grams,
                            new_filament_deducted,
                            verifier,
                            note_val,
                            now,
                            now,
                            job_id,
                        ),
                    )
                if printer_row["active_job_id"] == job_id or (
                    cur_status == "printing" and printer_row["state"] == "PRINTING"
                ):
                    self._conn.execute(
                        """
                        UPDATE printers
                        SET state='WAIT_PLATE_SWAP', plate_status='NEEDS_SWAP',
                            active_job_id=NULL, updated_at=?
                        WHERE printer_id=?
                        """,
                        (now, pid),
                    )
                if cur_status == "queued":
                    self._renumber_printer_queue_locked(pid, now)

                should_notify = True if notify_captain_mech_lead is None else bool(notify_captain_mech_lead)
                if should_notify and not already_rework:
                    lead_ids = self._active_lead_ids_locked()
                    detail = f"；备注：{note_val}" if note_val else ""
                    work_order = self._insert_work_order_locked(
                        kind="rework_notice",
                        severity="critical",
                        printer_id=pid,
                        job_id=job_id,
                        title=f"返工通知：{job_row['title']}（{pid}）",
                        description=(
                            f"任务 {job_id}（{job_row['title']}）由 {resolved_actor['display_name']} "
                            f"标记为需返工，原因：{reason_val}{detail}"
                        ),
                        from_feishu_id=resolved_actor["feishu_id"],
                        to_member_ids=lead_ids,
                        now=now,
                    )

                if create_rework_job and can_manage_dispatch(resolved_actor) and not already_rework:
                    base_title = str(job_row["title"])
                    rework_title = base_title if "[返工]" in base_title else f"[返工] {base_title}"
                    rework_prio = "urgent" if job_row["priority"] == "urgent" else "high"
                    rework_job = self._create_job_locked(
                        title=rework_title,
                        printer_id=pid,
                        part_code=str(job_row["part_code"] or ""),
                        priority=rework_prio,
                        material_type=str(job_row["material_type"] or ""),
                        filament_subtype=str(job_row["filament_subtype"] or ""),
                        spool_id=job_row["spool_id"],
                        estimated_grams=float(job_row["estimated_grams"] or 0.0),
                        estimated_min=int(job_row["estimated_min"] or 0),
                        plate_name=str(job_row["plate_name"] or ""),
                        plate_index=int(job_row["plate_index"] or 1),
                        plate_total=int(job_row["plate_total"] or 1),
                        batch_id=str(job_row["batch_id"] or ""),
                        threemf_path=str(job_row["threemf_path"] or ""),
                        preview_image_path=str(job_row["preview_image_path"] or ""),
                        vehicle=str(job_row["vehicle"] or ""),
                        subsystem=str(job_row["subsystem"] or ""),
                        revision=str(job_row["revision"] or ""),
                        parts=_json_loads(job_row["parts_json"], []),
                        qa_checklist=_json_loads(job_row["qa_checklist_json"], []),
                        blockers=_json_loads(job_row["blockers_json"], []),
                        assigned_to=str(job_row["assigned_to"] or ""),
                        rework_of_job_id=job_id,
                        rework_count=next_rework_count,
                        rework_reason=reason_val,
                        qa_note=note_val,
                        notes=str(job_row["notes"] or ""),
                        resolved_actor=resolved_actor,
                    )

            elif target_status == "cancelled":
                if cur_status == "succeeded":
                    raise ConflictError("已成功完成的任务不能取消")
                if cur_status != "cancelled":
                    self._conn.execute(
                        """
                        UPDATE print_jobs
                        SET status='cancelled', finished_at=COALESCE(finished_at, ?),
                            version=version+1, updated_at=?
                        WHERE job_id=?
                        """,
                        (now, now, job_id),
                    )
                if printer_row["active_job_id"] == job_id:
                    next_plate = "NEEDS_SWAP" if printer_row["plate_status"] == "OCCUPIED" else printer_row["plate_status"]
                    self._conn.execute(
                        """
                        UPDATE printers
                        SET state='IDLE', plate_status=?, active_job_id=NULL, updated_at=?
                        WHERE printer_id=?
                        """,
                        (next_plate, now, pid),
                    )
                self._renumber_printer_queue_locked(pid, now)

            elif target_status == "queued":
                if cur_status == "succeeded":
                    raise ConflictError("已成功完成的任务不能退回排队")
                if cur_status != "queued":
                    max_row = self._conn.execute(
                        "SELECT COALESCE(MAX(queue_order), 0) FROM print_jobs WHERE printer_id=? AND status='queued'",
                        (pid,),
                    ).fetchone()
                    next_order = int(max_row[0]) + 1
                    self._conn.execute(
                        """
                        UPDATE print_jobs
                        SET status='queued', queue_order=?, started_at=NULL, finished_at=NULL,
                            version=version+1, updated_at=?
                        WHERE job_id=?
                        """,
                        (next_order, now, job_id),
                    )
                    if printer_row["active_job_id"] == job_id:
                        self._conn.execute(
                            "UPDATE printers SET state='IDLE', active_job_id=NULL, updated_at=? WHERE printer_id=?",
                            (now, pid),
                        )
                    self._renumber_printer_queue_locked(pid, now)

            updated_job = self._require_job_row_locked(job_id)
            updated_printer = self._require_printer_row_locked(pid)
            return {
                "job": self._job_dict_from_row(updated_job),
                "printer": self._printer_dict_from_row(updated_printer),
                "rework_job": rework_job,
                "work_order": work_order,
                "alert_ticket": alert_ticket,
            }

    # ------------------------------------------------------------------
    # Manifest Importer (Flat 3-Printer JSON/CSV + Legacy release_manifest)
    # ------------------------------------------------------------------

    def _aggregate_legacy_parts(
        self,
        raw_parts: list[dict[str, Any]],
        fallback_revision: str = "",
    ) -> list[dict[str, Any]]:
        grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for item in raw_parts:
            if not isinstance(item, dict):
                continue
            code = str(item.get("part_id") or item.get("part_code") or "").strip()
            name = str(item.get("display_name") or item.get("part_name") or code).strip()
            stl = str(item.get("stl_path") or "").strip()
            rev = str(item.get("revision") or fallback_revision or "").strip()
            qty = max(1, int(item.get("qty") or 1))
            part_vehicle = normalize_vehicle(item.get("vehicle")) if item.get("vehicle") else ""
            key = (code or name, stl, rev, part_vehicle)
            if key not in grouped:
                entry: dict[str, Any] = {
                    "part_code": code,
                    "part_name": name,
                    "qty": qty,
                    "revision": rev,
                    "stl_path": stl,
                }
                if part_vehicle:
                    entry["vehicle"] = part_vehicle
                grouped[key] = entry
            else:
                grouped[key]["qty"] += qty
        return list(grouped.values())

    def _parse_manifest_entries(
        self,
        *,
        manifest: Any = None,
        manifest_path: str | Path | None = None,
        csv_text: str | None = None,
        default_batch_id: str = "",
    ) -> list[dict[str, Any]]:
        if manifest_path is not None and str(manifest_path).strip():
            path = Path(manifest_path).expanduser()
            if not path.is_file():
                raise NotFoundError(f"清单文件不存在：{path}")
            raw_text = path.read_text(encoding="utf-8-sig")
            if path.suffix.lower() == ".csv":
                csv_text = raw_text
            else:
                try:
                    manifest = json.loads(raw_text)
                except json.JSONDecodeError as exc:
                    raise ValidationError(f"清单 JSON 解析失败：{exc}") from exc

        if csv_text is not None:
            reader = csv.DictReader(io.StringIO(csv_text))
            entries: list[dict[str, Any]] = []
            for row in reader:
                parts_val: Any = []
                if row.get("parts"):
                    try:
                        parts_val = json.loads(row["parts"])
                    except json.JSONDecodeError as exc:
                        raise ValidationError(f"CSV parts 列不是合法 JSON：{exc}") from exc
                entries.append(
                    {
                        "title": row.get("title") or "",
                        "part_code": row.get("part_code") or "",
                        "printer_id": row.get("printer_id") or "",
                        "priority": row.get("priority") or "normal",
                        "material_type": row.get("material_type") or "",
                        "filament_subtype": row.get("filament_subtype") or "",
                        "spool_id": row.get("spool_id") or None,
                        "estimated_grams": float(row["estimated_grams"]) if row.get("estimated_grams") else 0.0,
                        "estimated_min": int(float(row["estimated_min"])) if row.get("estimated_min") else 0,
                        "plate_name": row.get("plate_name") or "",
                        "plate_index": int(row["plate_index"]) if row.get("plate_index") else 1,
                        "plate_total": int(row["plate_total"]) if row.get("plate_total") else 1,
                        "batch_id": row.get("batch_id") or default_batch_id,
                        "threemf_path": row.get("threemf_path") or "",
                        "preview_image_path": row.get("preview_image_path") or "",
                        "vehicle": row.get("vehicle") or "",
                        "subsystem": row.get("subsystem") or "",
                        "revision": row.get("revision") or "",
                        "parts": parts_val,
                        "assigned_to": row.get("assigned_to") or "",
                        "notes": row.get("notes") or "",
                    }
                )
            return entries

        if manifest is None:
            raise ValidationError("必须提供 manifest、manifest_path 或 csv_text")

        if isinstance(manifest, list):
            raw_list = manifest
            top_batch = default_batch_id
        elif isinstance(manifest, dict):
            top_batch = str(default_batch_id or manifest.get("batch_id") or manifest.get("release_id") or "")
            if "packages" in manifest and isinstance(manifest["packages"], list):
                return self._expand_legacy_release_manifest(manifest, top_batch)
            if "jobs" in manifest and isinstance(manifest["jobs"], list):
                raw_list = manifest["jobs"]
            else:
                raise ValidationError("manifest 对象必须包含 jobs 或 packages 列表")
        else:
            raise ValidationError("manifest 必须为列表或对象")

        normalized: list[dict[str, Any]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                raise ValidationError("manifest job 项必须为对象")
            copy_item = dict(item)
            if not copy_item.get("batch_id"):
                copy_item["batch_id"] = top_batch
            normalized.append(copy_item)
        return normalized

    def _expand_legacy_release_manifest(
        self,
        manifest: dict[str, Any],
        top_batch: str,
    ) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for pkg in manifest.get("packages") or []:
            if not isinstance(pkg, dict):
                continue
            pkg_vehicle = normalize_vehicle(pkg.get("vehicle"))
            group_name = str(pkg.get("group_name") or pkg.get("subsystem") or "").strip()
            filament_subtype = str(pkg.get("filament") or pkg.get("filament_subtype") or "").strip()
            material_type = _infer_material_from_filament(
                filament_subtype, str(pkg.get("filament_type") or pkg.get("material_type") or "")
            )
            path_3mf = str(pkg.get("path_3mf") or pkg.get("threemf_path") or "").strip()
            filename = str(pkg.get("filename") or "").strip()
            plate_total = int(pkg.get("plate_count") or len(pkg.get("plates") or []) or 1)
            pkg_printer = pkg.get("printer_id") or _infer_printer_from_material(material_type, filename or path_3mf)
            pkg_rev = str(pkg.get("revision") or "").strip()

            plates = pkg.get("plates") or []
            if not plates:
                plates = [
                    {
                        "plater_id": 1,
                        "plater_name": filename or group_name or "Plate 1",
                        "preview_png": pkg.get("preview_png") or "",
                        "est_grams": pkg.get("est_grams") or 0.0,
                        "parts": pkg.get("parts") or [],
                    }
                ]
            for idx, plate in enumerate(plates, start=1):
                plate_name = str(plate.get("plater_name") or plate.get("plate_name") or filename or f"Plate {idx}").strip()
                plate_vehicle = (
                    normalize_vehicle(plate.get("vehicle"))
                    if plate.get("vehicle") is not None
                    else pkg_vehicle
                )
                if pkg_vehicle and plate_vehicle and pkg_vehicle != plate_vehicle:
                    raise ValidationError(
                        f"同一打印盘禁止混排不同整车零件（{pkg_vehicle} vs {plate_vehicle}）"
                    )
                effective_vehicle = plate_vehicle or pkg_vehicle
                aggregated_parts = self._aggregate_legacy_parts(
                    plate.get("parts") or [], fallback_revision=pkg_rev
                )
                # Ensure package-level vehicle vs part-level vehicles are checked uniformly
                effective_vehicle, aggregated_parts = self._validate_and_normalize_parts_vehicle_locked(
                    effective_vehicle, aggregated_parts
                )
                first_code = aggregated_parts[0]["part_code"] if aggregated_parts else ""
                title = f"{group_name} · {plate_name}" if group_name and group_name not in plate_name else plate_name
                entries.append(
                    {
                        "title": title,
                        "part_code": str(plate.get("part_code") or first_code),
                        "printer_id": plate.get("printer_id") or pkg_printer,
                        "priority": plate.get("priority") or pkg.get("priority") or "normal",
                        "material_type": material_type,
                        "filament_subtype": filament_subtype,
                        "estimated_grams": float(plate.get("est_grams") or plate.get("estimated_grams") or 0.0),
                        "estimated_min": int(plate.get("est_min") or plate.get("estimated_min") or 0),
                        "plate_name": plate_name,
                        "plate_index": int(plate.get("plater_id") or plate.get("plate_index") or idx),
                        "plate_total": plate_total,
                        "batch_id": str(plate.get("batch_id") or pkg.get("batch_id") or top_batch),
                        "threemf_path": str(plate.get("threemf_path") or path_3mf),
                        "preview_image_path": str(plate.get("preview_png") or plate.get("preview_image_path") or ""),
                        "vehicle": effective_vehicle,
                        "subsystem": group_name,
                        "revision": str(plate.get("revision") or pkg_rev),
                        "parts": aggregated_parts,
                        "notes": str(plate.get("notes") or pkg.get("notes") or ""),
                    }
                )
        return entries

    def import_manifest(
        self,
        *,
        manifest: Any = None,
        manifest_path: str | Path | None = None,
        csv_text: str | None = None,
        batch_id: str = "",
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Idempotently import flat or release_manifest jobs into `print_jobs`."""
        resolved_actor = self._require_known_actor(actor)
        require(can_manage_dispatch(resolved_actor), "当前角色无权批量导入打印任务")
        entries = self._parse_manifest_entries(
            manifest=manifest,
            manifest_path=manifest_path,
            csv_text=csv_text,
            default_batch_id=str(batch_id or "").strip(),
        )
        # Pre-validate ALL entries before mutating DB so invalid manifests fail atomically
        prepared: list[dict[str, Any]] = []
        with self._lock:
            existing_rows = self._conn.execute(
                "SELECT batch_id, plate_name, threemf_path, title, printer_id FROM print_jobs WHERE status <> 'cancelled'"
            ).fetchall()
            seen_keys: set[tuple[str, ...]] = set()
            for r in existing_rows:
                b_val = str(r["batch_id"] or "")
                p_val = str(r["plate_name"] or "")
                t_val = str(r["threemf_path"] or "")
                if p_val or t_val:
                    seen_keys.add((b_val, p_val, t_val))
                else:
                    seen_keys.add((b_val, "__title__", str(r["title"] or ""), str(r["printer_id"] or "")))
            for item in entries:
                pid_raw = item.get("printer_id") or _infer_printer_from_material(
                    str(item.get("material_type") or ""),
                    str(item.get("threemf_path") or item.get("plate_name") or ""),
                )
                canonical_pid = self._resolve_printer_id_locked(pid_raw)
                norm_vehicle, norm_parts = self._validate_and_normalize_parts_vehicle_locked(
                    item.get("vehicle"), item.get("parts")
                )
                b_id = str(item.get("batch_id") or batch_id or "").strip()
                p_name = str(item.get("plate_name") or "").strip()
                t_path = str(item.get("threemf_path") or "").strip()
                title = str(item.get("title") or p_name or item.get("part_code") or "").strip()
                if not title:
                    raise ValidationError("导入条目缺少 title / plate_name")
                dedupe_key: tuple[str, ...] = (
                    (b_id, p_name, t_path)
                    if (p_name or t_path)
                    else (b_id, "__title__", title, canonical_pid)
                )
                if dedupe_key in seen_keys:
                    prepared.append({"_duplicate": True})
                    continue
                seen_keys.add(dedupe_key)
                prepared.append(
                    {
                        "_duplicate": False,
                        "title": title,
                        "part_code": str(item.get("part_code") or "").strip(),
                        "printer_id": canonical_pid,
                        "priority": str(item.get("priority") or "normal").strip().lower(),
                        "material_type": str(item.get("material_type") or "").strip().upper(),
                        "filament_subtype": str(item.get("filament_subtype") or "").strip(),
                        "spool_id": item.get("spool_id"),
                        "estimated_grams": float(item.get("estimated_grams") or 0.0),
                        "estimated_min": int(item.get("estimated_min") or 0),
                        "plate_name": p_name,
                        "plate_index": int(item.get("plate_index") or 1),
                        "plate_total": int(item.get("plate_total") or 1),
                        "batch_id": b_id,
                        "threemf_path": t_path,
                        "preview_image_path": str(item.get("preview_image_path") or "").strip(),
                        "vehicle": norm_vehicle,
                        "subsystem": str(item.get("subsystem") or "").strip(),
                        "revision": str(item.get("revision") or "").strip(),
                        "parts": norm_parts,
                        "qa_checklist": item.get("qa_checklist") or [],
                        "blockers": item.get("blockers") or [],
                        "assigned_to": str(item.get("assigned_to") or "").strip(),
                        "notes": str(item.get("notes") or "").strip(),
                    }
                )

        imported: list[dict[str, Any]] = []
        skipped = 0
        with self._lock, self._conn:
            for item in prepared:
                if item.get("_duplicate"):
                    skipped += 1
                    continue
                payload = {k: v for k, v in item.items() if k != "_duplicate"}
                imported.append(self._create_job_locked(**payload, resolved_actor=resolved_actor))
        return {
            "imported_count": len(imported),
            "skipped_duplicates": skipped,
            "jobs": imported,
        }

    # ------------------------------------------------------------------
    # Work Order Operations
    # ------------------------------------------------------------------

    def _insert_work_order_locked(
        self,
        *,
        kind: str,
        severity: str,
        printer_id: str | None,
        job_id: str | None,
        title: str,
        description: str,
        from_feishu_id: str,
        to_member_ids: list[str],
        now: str,
    ) -> dict[str, Any]:
        ticket_id = self._next_id_locked("work_orders", "ticket_id", "WO")
        self._conn.execute(
            """
            INSERT INTO work_orders(
                ticket_id, kind, severity, status, printer_id, job_id, title, description,
                from_feishu_id, to_member_ids_json, resolution_note, resolved_by,
                version, created_at, updated_at, resolved_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                ticket_id,
                kind,
                severity,
                "open",
                printer_id,
                job_id,
                title,
                description,
                from_feishu_id,
                _json_dumps(to_member_ids),
                "",
                "",
                1,
                now,
                now,
                None,
            ),
        )
        row = self._require_ticket_row_locked(ticket_id)
        return self._work_order_dict_from_row(row)

    def list_work_orders(
        self,
        *,
        status: str | None = None,
        printer_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List work orders filtered optionally by status and/or printer_id."""
        with self._lock:
            clauses: list[str] = []
            values: list[Any] = []
            if status:
                st = str(status).strip().lower()
                if st not in VALID_TICKET_STATUSES:
                    raise ValidationError(f"无效工单状态：{st}")
                clauses.append("status=?")
                values.append(st)
            if printer_id:
                clauses.append("printer_id=?")
                values.append(self._resolve_printer_id_locked(printer_id))
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._conn.execute(
                f"""
                SELECT * FROM work_orders{where}
                ORDER BY
                    CASE status
                        WHEN 'open' THEN 0
                        WHEN 'in_progress' THEN 1
                        WHEN 'acknowledged' THEN 2
                        ELSE 3
                    END,
                    CASE severity
                        WHEN 'critical' THEN 0
                        WHEN 'warn' THEN 1
                        ELSE 2
                    END,
                    created_at DESC
                """,
                values,
            ).fetchall()
            member_rows = self._conn.execute("SELECT * FROM members").fetchall()
            members_by_id = {
                str(m["feishu_id"]): self._member_dict_from_row(m) for m in member_rows
            }
            return [self._work_order_dict_from_row(row, members_by_id) for row in rows]

    def create_work_order(
        self,
        *,
        title: str,
        kind: str = "general",
        severity: str = "info",
        printer_id: str | None = None,
        job_id: str | None = None,
        description: str = "",
        to_member_ids: list[str] | None = None,
        actor: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        """Create a work order; Keepers may only address `captain` or `mech_lead`."""
        resolved_actor = self._require_known_actor(actor)
        require(can_send_keeper_work_order(resolved_actor), "当前角色无权创建工单")

        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValidationError("工单标题不能为空")
        kind_norm = str(kind or "general").strip().lower()
        if kind_norm not in VALID_TICKET_KINDS:
            raise ValidationError(f"无效工单类型：{kind_norm}")
        sev_norm = str(severity or "info").strip().lower()
        if sev_norm not in VALID_TICKET_SEVERITIES:
            raise ValidationError(f"无效工单严重度：{sev_norm}")

        cleaned_ids: list[str] = []
        for raw_id in to_member_ids or []:
            mid = str(raw_id or "").strip()
            if mid and mid not in cleaned_ids:
                cleaned_ids.append(mid)

        with self._lock, self._conn:
            canonical_pid = self._resolve_printer_id_locked(printer_id) if printer_id else None
            if job_id:
                self._require_job_row_locked(str(job_id))

            is_keeper_only = not can_send_any_work_order(resolved_actor)
            if is_keeper_only and not cleaned_ids:
                cleaned_ids = self._active_lead_ids_locked()
                if not cleaned_ids:
                    raise ValidationError("系统中暂无活跃的 captain 或 mech_lead 接收人")

            recipient_members: list[dict[str, Any]] = []
            for mid in cleaned_ids:
                mrow = self._conn.execute(
                    "SELECT * FROM members WHERE feishu_id=?", (mid,)
                ).fetchone()
                if not mrow:
                    if is_keeper_only:
                        raise PermissionDeniedError(
                            f"Keeper 仅可将工单发送给 captain 或 mech_lead（未知成员：{mid}）"
                        )
                    raise ValidationError(f"接收成员不存在：{mid}")
                recipient_members.append(self._member_dict_from_row(mrow))

            validate_keeper_recipients(resolved_actor, recipient_members)
            return self._insert_work_order_locked(
                kind=kind_norm,
                severity=sev_norm,
                printer_id=canonical_pid,
                job_id=str(job_id).strip() if job_id else None,
                title=clean_title,
                description=str(description or "").strip(),
                from_feishu_id=resolved_actor["feishu_id"],
                to_member_ids=cleaned_ids,
                now=utc_iso(),
            )

    def update_work_order(
        self,
        ticket_id: str,
        *,
        actor: dict[str, Any] | str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Update work-order status/details (admin, captain, mech_lead, creator, or recipient)."""
        resolved_actor = self._require_known_actor(actor)
        with self._lock, self._conn:
            row = self._require_ticket_row_locked(ticket_id)
            ticket_dict = self._work_order_dict_from_row(row)
            require(
                can_update_work_order(resolved_actor, ticket_dict),
                "当前角色无权更新此工单（仅 admin/captain/mech_lead、发起人或接收人可操作）",
            )
            updates: dict[str, Any] = {}
            now = utc_iso()
            if "status" in fields and fields["status"] is not None:
                st = str(fields["status"]).strip().lower()
                if st not in VALID_TICKET_STATUSES:
                    raise ValidationError(f"无效工单状态：{st}")
                updates["status"] = st
                if st == "resolved":
                    updates["resolved_by"] = resolved_actor["feishu_id"]
                    updates["resolved_at"] = now
            if "severity" in fields and fields["severity"] is not None:
                sev = str(fields["severity"]).strip().lower()
                if sev not in VALID_TICKET_SEVERITIES:
                    raise ValidationError(f"无效严重度：{sev}")
                updates["severity"] = sev
            if "resolution_note" in fields and fields["resolution_note"] is not None:
                updates["resolution_note"] = str(fields["resolution_note"]).strip()
            if "description" in fields and fields["description"] is not None:
                updates["description"] = str(fields["description"]).strip()
            if "title" in fields and fields["title"] is not None:
                clean = str(fields["title"]).strip()
                if not clean:
                    raise ValidationError("工单标题不能为空")
                updates["title"] = clean

            if updates:
                updates["version"] = int(row["version"]) + 1
                updates["updated_at"] = now
                set_clause = ", ".join(f"{col}=?" for col in updates)
                self._conn.execute(
                    f"UPDATE work_orders SET {set_clause} WHERE ticket_id=?",
                    [*updates.values(), ticket_id],
                )
            updated = self._require_ticket_row_locked(ticket_id)
            return self._work_order_dict_from_row(updated)

    # ------------------------------------------------------------------
    # Telemetry & Spaghetti Alert Hooks (used by telemetry.py / server.py)
    # ------------------------------------------------------------------

    def record_spaghetti_alert(
        self,
        printer_id: str,
        *,
        confidence: float = 0.0,
        consecutive: int = 0,
        label: str = "spaghetti",
        note: str = "",
        evidence_path: str = "",
        auto_pause_state: bool = False,
    ) -> dict[str, Any]:
        """Record or deduplicate a Sentinel spaghetti anomaly as a critical work order."""
        with self._lock, self._conn:
            row = self._require_printer_row_locked(printer_id)
            pid = str(row["printer_id"])
            now = utc_iso()
            existing = self._conn.execute(
                """
                SELECT * FROM work_orders
                WHERE printer_id=? AND kind='printer_fault' AND status <> 'resolved'
                  AND title LIKE '%炒面告警%'
                ORDER BY created_at DESC LIMIT 1
                """,
                (pid,),
            ).fetchone()
            detail_parts = [f"检测到疑似 {label or 'spaghetti'} 异常"]
            if confidence > 0:
                detail_parts.append(f"置信度 {confidence:.2f}")
            if consecutive > 0:
                detail_parts.append(f"连续触发 {consecutive} 次")
            if evidence_path:
                detail_parts.append(f"证据：{evidence_path}")
            if note:
                detail_parts.append(note.strip())
            desc = " · ".join(detail_parts)

            if existing:
                new_ver = int(existing["version"]) + 1
                self._conn.execute(
                    "UPDATE work_orders SET description=?, version=?, updated_at=? WHERE ticket_id=?",
                    (desc, new_ver, now, existing["ticket_id"]),
                )
                ticket = self._work_order_dict_from_row(
                    self._require_ticket_row_locked(str(existing["ticket_id"]))
                )
                deduped = True
            else:
                lead_ids = self._active_lead_ids_locked()
                ticket = self._insert_work_order_locked(
                    kind="printer_fault",
                    severity="critical",
                    printer_id=pid,
                    job_id=row["active_job_id"],
                    title=f"[炒面告警] {pid} 打印异常需人工核查",
                    description=desc,
                    from_feishu_id="",
                    to_member_ids=lead_ids,
                    now=now,
                )
                deduped = False

            if auto_pause_state and row["state"] == "PRINTING":
                self._conn.execute(
                    "UPDATE printers SET state='PAUSED', updated_at=? WHERE printer_id=?",
                    (now, pid),
                )
            updated_printer = self._printer_dict_from_row(self._require_printer_row_locked(pid))
            return {
                "printer": updated_printer,
                "work_order": ticket,
                "deduplicated": deduped,
            }

    def save_printer_telemetry(
        self,
        printer_id: str,
        *,
        telemetry: dict[str, Any],
        next_state: str,
        next_plate_status: str | None = None,
        active_filament: dict[str, Any] | None = None,
        ams_trays: list[dict[str, Any]] | None = None,
        history_sample: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist parsed telemetry payload, AMS trays, history ring, and derived state."""
        with self._lock, self._conn:
            row = self._require_printer_row_locked(printer_id)
            pid = str(row["printer_id"])
            if str(telemetry.get("source") or "") != "demo_tick":
                existing_tel = _json_loads(row["telemetry_json"], {})
                existing_ts = _parse_ts_epoch(existing_tel.get("updated_at")) if isinstance(existing_tel, dict) else None
                new_tel_ts = _parse_ts_epoch(telemetry.get("updated_at"))
                if (
                    existing_ts is not None
                    and new_tel_ts is not None
                    and new_tel_ts < existing_ts - 5.0
                ):
                    return self._printer_dict_from_row(row)
            now = utc_iso()
            plate = next_plate_status or str(row["plate_status"])

            updates: dict[str, Any] = {
                "state": next_state,
                "plate_status": plate,
                "telemetry_json": _json_dumps(telemetry),
                "updated_at": now,
            }
            if ams_trays is not None:
                trays_json = _json_dumps(ams_trays)
                updates["ams_trays_json"] = trays_json
                updates["ams_slots_json"] = trays_json
            if active_filament and str(active_filament.get("material_type") or "").strip():
                mat = str(active_filament["material_type"]).strip().upper()
                sub = str(active_filament.get("filament_subtype") or "").strip()
                col = str(active_filament.get("color") or "").strip()
                col_hex = str(active_filament.get("color_hex") or "").strip()
                src = str(active_filament.get("source") or "bambu_studio").strip() or "bambu_studio"
                updates["active_material"] = mat
                if sub:
                    updates["active_filament_subtype"] = sub
                    updates["filament_subtype"] = sub
                if col:
                    updates["active_color"] = col
                if col_hex:
                    updates["active_color_hex"] = col_hex
                updates["active_filament_source"] = src

            if history_sample:
                history = _json_loads(row["telemetry_history_json"], [])
                if not isinstance(history, list):
                    history = []
                should_write_history = True
                if history and isinstance(history[-1], dict):
                    last = history[-1]
                    last_ts = _parse_ts_epoch(last.get("ts"))
                    new_ts = _parse_ts_epoch(history_sample.get("ts"))
                    if (
                        last_ts is not None
                        and new_ts is not None
                        and new_ts < last_ts - 1.0
                    ):
                        should_write_history = False
                    elif (
                        (last.get("nozzle_temp"), last.get("bed_temp"), last.get("progress_pct"), last.get("state"))
                        == (
                            history_sample.get("nozzle_temp"),
                            history_sample.get("bed_temp"),
                            history_sample.get("progress_pct"),
                            history_sample.get("state"),
                        )
                        and last_ts is not None
                        and new_ts is not None
                        and abs(new_ts - last_ts) < 30.0
                    ):
                        last["ts"] = history_sample.get("ts") or last.get("ts")
                        should_write_history = True
                        history[-1] = last
                    else:
                        history.append(history_sample)
                else:
                    history.append(history_sample)
                if should_write_history:
                    if len(history) > 60:
                        history = history[-60:]
                    updates["telemetry_history_json"] = _json_dumps(history)

            set_clause = ", ".join(f"{col}=?" for col in updates)
            self._conn.execute(
                f"UPDATE printers SET {set_clause} WHERE printer_id=?",
                [*updates.values(), pid],
            )
            updated = self._require_printer_row_locked(pid)
            return self._printer_dict_from_row(updated)

    # ------------------------------------------------------------------
    # Idempotent Callback Execution
    # ------------------------------------------------------------------

    def handle_callback(
        self,
        *,
        action: str,
        entity_id: str,
        version: int,
        idempotency_key: str,
        actor_feishu_id: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute an interactive Feishu CardKit callback with version and idempotency checks."""
        clean_key = str(idempotency_key or "").strip()
        if not clean_key:
            raise ValidationError("缺少 idempotency_key")
        configured_group = str(self.config.get("group_chat_id") or "").strip()
        if conversation_id is not None and configured_group and conversation_id.strip() != configured_group:
            raise PermissionDeniedError("仅允许来自已配置的飞书工作群的卡片回调")

        clean_action = str(action or "").strip()
        if clean_action.startswith("labmem-print-ops:"):
            clean_action = clean_action.split(":", 1)[1]

        with self._lock:
            existing = self._conn.execute(
                "SELECT result_json FROM callback_idempotency WHERE idempotency_key=?",
                (clean_key,),
            ).fetchone()
            if existing:
                payload = _json_loads(existing["result_json"], {})
                return {**payload, "duplicate": True}

            actor = self.resolve_actor(actor_feishu_id)
            if clean_action == "plate_swapped":
                canonical_pid = self._resolve_printer_id_locked(entity_id)
                if version != 1:
                    printer = self._require_printer_row_locked(canonical_pid)
                    updated = printer["plate_updated_at"]
                    plate_version = int(datetime.fromisoformat(updated).timestamp()) if updated else 2
                    if (plate_version != version or printer["state"] != "WAIT_PLATE_SWAP"
                            or printer["plate_status"] != "NEEDS_SWAP"):
                        raise ConflictError("換盤狀態已變更，請使用最新的卡片")
                result = self.mark_plate_swap(
                    canonical_pid,
                    plate_status="CLEAR",
                    note="飞书卡片确认换盘清台",
                    actor=actor,
                )
                target_id = canonical_pid
            elif clean_action == "start_job":
                job = self._require_job_row_locked(entity_id)
                if int(job["version"]) != int(version):
                    raise ConflictError(
                        f"卡片已过期：当前版本 {job['version']}，卡片版本 {version}"
                    )
                result = self.transition_job_status(entity_id, "printing", actor=actor)
                target_id = entity_id
            elif clean_action == "mark_success":
                job = self._require_job_row_locked(entity_id)
                if int(job["version"]) != int(version):
                    raise ConflictError(
                        f"卡片已过期：当前版本 {job['version']}，卡片版本 {version}"
                    )
                result = self.transition_job_status(entity_id, "succeeded", actor=actor)
                target_id = entity_id
            elif clean_action == "mark_rework":
                job = self._require_job_row_locked(entity_id)
                if int(job["version"]) != int(version):
                    raise ConflictError(
                        f"卡片已过期：当前版本 {job['version']}，卡片版本 {version}"
                    )
                result = self.transition_job_status(
                    entity_id,
                    "rework_required",
                    rework_reason="other",
                    qa_note="飞书卡片反馈需返工",
                    notify_captain_mech_lead=True,
                    actor=actor,
                )
                target_id = entity_id
            elif clean_action == "ack_ticket":
                ticket = self._require_ticket_row_locked(entity_id)
                if int(ticket["version"]) != int(version):
                    raise ConflictError(
                        f"卡片已过期：当前版本 {ticket['version']}，卡片版本 {version}"
                    )
                result = self.update_work_order(entity_id, status="acknowledged", actor=actor)
                target_id = entity_id
            elif clean_action == "resolve_ticket":
                ticket = self._require_ticket_row_locked(entity_id)
                if int(ticket["version"]) != int(version):
                    raise ConflictError(
                        f"卡片已过期：当前版本 {ticket['version']}，卡片版本 {version}"
                    )
                result = self.update_work_order(
                    entity_id,
                    status="resolved",
                    resolution_note="飞书卡片标记已解决",
                    actor=actor,
                )
                target_id = entity_id
            else:
                raise ValidationError(f"不支持的卡片动作：{action}")

            response_data = {"duplicate": False, "action": clean_action, "entity_id": target_id, "result": result}
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO callback_idempotency(
                        idempotency_key, action, entity_id, actor_feishu_id, result_json, created_at
                    ) VALUES(?,?,?,?,?,?)
                    """,
                    (
                        clean_key,
                        clean_action,
                        target_id,
                        actor["feishu_id"],
                        _json_dumps(response_data),
                        utc_iso(),
                    ),
                )
            return response_data

    # ------------------------------------------------------------------
    # Aggregate Snapshots & Safe Preview Path Resolution
    # ------------------------------------------------------------------

    def has_openclaw_credentials(self) -> bool:
        """Check read-only whether configured OpenClaw JSON contains Feishu app credentials."""
        oc_path = self.config.get("openclaw_config_path")
        if not oc_path:
            return False
        path = Path(oc_path)
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return False
        feishu = data.get("channels", {}).get("feishu", {})
        return bool(feishu.get("appId") and feishu.get("appSecret"))

    def feishu_config_summary(self) -> dict[str, Any]:
        """Return safe non-secret summary of Feishu delivery configuration."""
        group_ok = bool(self.config.get("group_chat_id"))
        webhook_ok = bool(self.config.get("feishu_webhook_url"))
        openclaw_ok = self.has_openclaw_credentials()
        if webhook_ok or openclaw_ok:
            sync_note = "已配置飞书推送通道，支持交互卡片广播与回调同步"
        elif group_ok:
            sync_note = "已绑定目标群聊上下文，当前处于 Dry-Run / 卡片预览模式"
        else:
            sync_note = "未配置外部飞书推送凭据，当前仅支持本地卡片预览"
        return {
            "group_configured": group_ok,
            "webhook_configured": webhook_ok,
            "openclaw_configured": openclaw_ok,
            "card_actions_supported": True,
            "sync_note": sync_note,
            "dashboard_url": self.config.get("dashboard_url") or "http://127.0.0.1:18792",
        }

    def bootstrap_payload(self, actor_feishu_id: str | None = None) -> dict[str, Any]:
        """Assemble the full dashboard `/api/bootstrap` payload."""
        with self._lock:
            actor = self.resolve_actor(actor_feishu_id)
            spools_data = self.list_spools()
            return {
                "actor": actor,
                "permissions": permissions_for_actor(actor),
                "printers": self.list_printers(),
                "jobs": self.list_jobs(),
                "spools": spools_data["spools"],
                "material_summary": spools_data["material_summary"],
                "recent_ledger": spools_data["recent_ledger"],
                "work_orders": self.list_work_orders(),
                "members": self.list_members(),
                "material_types": self._list_material_types_locked(),
                "feishu_config_summary": self.feishu_config_summary(),
                "updated_at": utc_iso(),
            }

    def health_summary(self, sse_clients: int = 0) -> dict[str, Any]:
        """Return health metrics for `/api/health`."""
        with self._lock:
            printers_count = int(self._conn.execute("SELECT COUNT(*) FROM printers").fetchone()[0])
            open_wo = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM work_orders WHERE status <> 'resolved'"
                ).fetchone()[0]
            )
            return {
                "status": "ok",
                "db_path": str(self.db_path),
                "printers_count": printers_count,
                "open_work_orders": open_wo,
                "sse_clients": int(sse_clients),
            }

    def fleet_status(self) -> dict[str, Any]:
        """Return concise fleet status summary for CLI `fleet status`."""
        with self._lock:
            printers = self.list_printers()
            spools = self.list_spools()
            jobs = self.list_jobs()
            work_orders = self.list_work_orders()
            return {
                "printers": printers,
                "active_jobs_count": sum(1 for j in jobs if j["status"] == "printing"),
                "queued_jobs_count": sum(1 for j in jobs if j["status"] == "queued"),
                "open_work_orders_count": sum(1 for w in work_orders if w["status"] != "resolved"),
                "low_spools_count": sum(1 for s in spools["spools"] if s["is_low"]),
                "updated_at": utc_iso(),
            }

    def resolve_safe_job_preview_path(self, job_id: str) -> Path:
        """Resolve `preview_image_path` ONLY inside configured `allowed_asset_roots`."""
        with self._lock:
            row = self._require_job_row_locked(job_id)
            raw_path = str(row["preview_image_path"] or "").strip()
        if not raw_path:
            raise NotFoundError("该打印任务未关联预览图")
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = (self.state_dir / candidate)
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise NotFoundError("预览图文件不存在") from exc
        if resolved.suffix.lower() not in {".png", ".jpg", ".webp"} or not resolved.is_file():
            raise NotFoundError("预览图格式不受支持或文件不存在")

        roots = [Path(r).resolve(strict=False) for r in (self.config.get("allowed_asset_roots") or []) if r]
        if not any(resolved.is_relative_to(root) for root in roots):
            raise NotFoundError("预览图路径不在允许的资产目录内")
        return resolved

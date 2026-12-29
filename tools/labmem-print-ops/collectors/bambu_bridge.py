#!/usr/bin/env python3
"""Read-only multi-printer Bambu Studio + Sentinel telemetry & spaghetti-alert bridge.

Supports three complementary modes without ever modifying the external Sentinel directory:
1. ``collector`` — spawns ``bambu_fleet_collector.exe`` (adapted from Sentinel's C++
   ``bambu_networking.dll`` client) across all bound printer ``dev_id`` values, merges
   incremental MQTT ``print`` updates (including ``ams`` / ``vt_tray`` filament info), and
   writes ``bambu_fleet_status.json``.
2. ``sentinel`` — reads local Sentinel HTTP ``/status`` (e.g. ``http://127.0.0.1:8765``) and
   tails ``detection_records.jsonl`` to surface confirmed spaghetti alerts as critical
   ``printer_fault`` work orders in ``labmem-print-ops``.
3. ``file`` — falls back cleanly to a standalone ``bambu_status.json`` snapshot.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.request

_COLLECTOR_DIR = Path(__file__).resolve().parent
_TOOL_ROOT = _COLLECTOR_DIR.parent
if str(_TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TOOL_ROOT))

from print_ops_lib import utc_iso  # noqa: E402
from print_ops_lib.db import load_config, normalize_printer_id  # noqa: E402


def _parse_iso_ts(value: Any) -> float | None:
    """Parse ISO-8601 timestamp (treating naive values as local time) to Unix epoch seconds."""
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


def deep_merge_dict(target: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge partial MQTT ``print`` dicts without discarding prior fields."""
    for key, val in patch.items():
        if isinstance(val, dict) and isinstance(target.get(key), dict):
            deep_merge_dict(target[key], val)
        else:
            target[key] = val
    return target


def merge_print_update(current: dict[str, Any], patch: dict[str, Any]) -> None:
    """Keep machine data across jobs, but never carry a previous plate's progress."""
    def changed(key: str) -> bool:
        before = str(current.get(key) or "").strip()
        after = str(patch.get(key) or "").strip()
        return before not in ("", "0") and after not in ("", "0") and before != after

    restarted = (current.get("gcode_state") in {"FINISH", "FINISHED"}
                 and patch.get("gcode_state") in {"PREPARE", "SLICING", "RUNNING", "PRINTING"})
    if restarted or any(changed(key) for key in ("subtask_id", "task_id", "subtask_name", "gcode_file")):
        for key in ("subtask_id", "task_id", "subtask_name", "gcode_file", "gcode_state",
                    "mc_percent", "progress_pct", "mc_remaining_time", "remaining_min",
                    "elapsed_min", "layer_num", "total_layer_num"):
            current.pop(key, None)
    deep_merge_dict(current, patch)


def map_dev_id_to_printer_id(dev_id: str, config: dict[str, Any]) -> str:
    """Resolve Bambu hardware ``dev_id`` to canonical printer ID (``P1S`` / ``H2S`` / ``A1``)."""
    clean = str(dev_id or "").strip()
    if not clean:
        return normalize_printer_id(str(config.get("bambu_default_printer_id") or "P1S"))

    dev_map = config.get("device_id_map") or {}
    if clean in dev_map:
        return normalize_printer_id(str(dev_map[clean]))

    for printer in config.get("printers") or []:
        if str(printer.get("bambu_device_id") or "").strip() == clean:
            return normalize_printer_id(str(printer["printer_id"]))

    upper = clean.upper()
    if upper.startswith("01P"):
        return "P1S"
    if upper.startswith(("039", "03W")):
        return "A1"
    if upper.startswith("094"):
        return "H2S"
    return clean


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically via sibling ``.tmp`` rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Windows readers can briefly hold the destination without delete sharing.
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if os.name != "nt" or attempt == 4:
                raise
            time.sleep(0.025 * (2 ** attempt))


class FleetTelemetryAccumulator:
    """Accumulates partial MQTT messages and Sentinel snapshots into a unified fleet payload."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self._by_dev: dict[str, dict[str, Any]] = {}
        self._printer_to_dev: dict[str, str] = {}
        for printer in config.get("printers") or []:
            pid = normalize_printer_id(str(printer.get("printer_id") or ""))
            did = str(printer.get("bambu_device_id") or "").strip()
            if pid and did:
                self._printer_to_dev[pid] = did

    def observe_mqtt(self, dev_id: str, raw_msg: dict[str, Any], *, ts: str | None = None, source: str = "bambu_fleet_collector") -> str:
        clean_dev = str(dev_id or "").strip()
        pid = map_dev_id_to_printer_id(clean_dev, self.config)
        print_patch = raw_msg.get("print")
        if not isinstance(print_patch, dict) or not print_patch:
            return pid
        entry = self._by_dev.setdefault(
            pid,
            {
                "available": True,
                "printer_id": pid,
                "dev_id": clean_dev,
                "source": source,
                "updated_at": ts or utc_iso(),
                "print": {},
            },
        )
        if clean_dev:
            entry["dev_id"] = clean_dev
        entry["available"] = True
        entry["source"] = source
        entry["updated_at"] = ts or utc_iso()
        merge_print_update(entry["print"], print_patch)
        return pid

    def observe_sentinel_status(
        self,
        snapshot: dict[str, Any],
        *,
        max_age_seconds: float | None = None,
    ) -> str | None:
        if not isinstance(snapshot, dict) or not snapshot.get("available"):
            return None
        snap_ts = _parse_iso_ts(snapshot.get("updated_at"))
        if (
            max_age_seconds is not None
            and snap_ts is not None
            and (time.time() - snap_ts) > max_age_seconds
        ):
            return None
        raw = snapshot.get("raw") if isinstance(snapshot.get("raw"), dict) else {}
        print_sec = snapshot.get("print") if isinstance(snapshot.get("print"), dict) else {}
        dev_id = str(snapshot.get("dev_id") or raw.get("dev_id") or "").strip()
        if dev_id:
            pid = map_dev_id_to_printer_id(dev_id, self.config)
        else:
            pid = normalize_printer_id(str(snapshot.get("printer_id") or self.config.get("bambu_default_printer_id") or "P1S"))
        existing = self._by_dev.get(pid)
        if existing:
            existing_ts = _parse_iso_ts(existing.get("updated_at"))
            collector_fresh = (
                existing.get("source") == "bambu_fleet_collector"
                and existing_ts is not None
                and (time.time() - existing_ts) <= 120.0
            )
            if collector_fresh:
                return None
            if snap_ts is not None and existing_ts is not None and snap_ts < existing_ts:
                return None
        entry = self._by_dev.setdefault(
            pid,
            {
                "available": True,
                "printer_id": pid,
                "dev_id": dev_id,
                "source": str(snapshot.get("source") or "sentinel_core"),
                "updated_at": str(snapshot.get("updated_at") or utc_iso()),
                "print": {},
            },
        )
        entry["available"] = bool(snapshot.get("available", True))
        entry["source"] = str(snapshot.get("source") or "sentinel_core")
        entry["updated_at"] = str(snapshot.get("updated_at") or utc_iso())
        merged_print: dict[str, Any] = {}
        if raw:
            deep_merge_dict(merged_print, raw)
        if print_sec:
            deep_merge_dict(merged_print, print_sec)
        merge_print_update(entry["print"], merged_print)
        return pid

    def build_fleet_payload(self) -> dict[str, Any]:
        # A cold subscription can start with a temperature-only delta. Accumulate
        # it, but don't let the server interpret a missing state as IDLE.
        ready = {
            pid: dict(data) for pid, data in self._by_dev.items()
            if data["source"] != "bambu_fleet_collector"
            or data["print"].get("gcode_state") or data["print"].get("state")
        }
        return {
            "updated_at": utc_iso(),
            "source": "bambu_bridge",
            "printers": ready,
        }


def parse_sentinel_record_line(line: str) -> dict[str, Any] | None:
    """Parse one Sentinel ``detection_records.jsonl`` line and return alert dict if confirmed."""
    stripped = line.strip()
    if not stripped:
        return None
    try:
        rec = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(rec, dict):
        return None
    if not rec.get("abnormal"):
        return None
    consecutive = int(rec.get("consecutive") or 0)
    threshold = int(rec.get("threshold") or 10)
    if consecutive < max(1, threshold):
        return None
    detections = rec.get("result") or []
    confidences = [
        float(item.get("confidence") or 0.0)
        for item in detections
        if isinstance(item, dict)
    ]
    labels = [
        str(item.get("class") or item.get("label") or "spaghetti").strip()
        for item in detections
        if isinstance(item, dict)
    ]
    return {
        "time": str(rec.get("time") or utc_iso()),
        "consecutive": consecutive,
        "threshold": threshold,
        "confidence": max(confidences) if confidences else 0.0,
        "label": labels[0] if labels else "spaghetti",
        "evidence_path": str(rec.get("evidence") or ""),
    }


def _http_post_json(
    url: str,
    body: dict[str, Any],
    actor: str = "",
    token: str = "",
    timeout: float = 8.0,
) -> tuple[bool, str]:
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if actor:
        headers["X-LabMem-Actor"] = actor
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (200 <= resp.status < 300), f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)


def _http_get_json(url: str, timeout: float = 1.5) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def discover_bound_device_ids(config: dict[str, Any]) -> list[str]:
    """Collect configured Bambu device IDs from config + local BambuStudio.conf (non-secret)."""
    seen: list[str] = []
    for did in (config.get("device_id_map") or {}).keys():
        clean = str(did).strip()
        if clean and clean not in seen:
            seen.append(clean)
    for printer in config.get("printers") or []:
        clean = str(printer.get("bambu_device_id") or "").strip()
        if clean and clean not in seen:
            seen.append(clean)
    return seen


def run_bridge(
    config: dict[str, Any],
    *,
    mode: str = "auto",
    collector_exe: Path | None = None,
    server_url: str = "",
    push_actor: str = "",
    api_token: str = "",
    once: bool = False,
) -> int:
    """Run one-shot or continuous Bambu/Sentinel bridge loop."""
    acc = FleetTelemetryAccumulator(config)
    fleet_out = Path(
        str(config.get("bambu_fleet_path") or (Path(config["state_dir"]) / "bambu_fleet_status.json"))
    )
    sentinel_url = str(config.get("sentinel_core_url") or "").strip().rstrip("/")
    status_path = str(config.get("bambu_status_path") or "").strip()
    records_path_str = str(config.get("sentinel_records_path") or "").strip()
    records_offset = 0
    if records_path_str and Path(records_path_str).is_file():
        records_offset = Path(records_path_str).stat().st_size

    target_url = server_url.rstrip("/") if server_url else str(config.get("dashboard_url") or "").rstrip("/")
    token = (
        str(api_token or "").strip()
        or str(config.get("api_token") or "").strip()
        or str((config.get("auth") or {}).get("api_token") or "").strip()
    )

    # Determine actor for automated alert pushes (first active admin/captain/mech in config)
    actor_id = push_actor
    if not actor_id:
        for member in config.get("members") or []:
            roles = set(member.get("roles") or [])
            if member.get("active", True) and (roles & {"admin", "captain", "mech_lead", "mech"}):
                actor_id = str(member.get("feishu_id") or "")
                break

    logging.info(
        "bambu_bridge starting: mode=%s target=%s token_configured=%s",
        mode,
        target_url or "(none)",
        bool(token),
    )

    push_state: dict[str, Any] = {
        "last_push_monotonic": 0.0,
        "last_key_sig": None,
        "last_err_monotonic": 0.0,
        "push_ok_ever": False,
        "in_error": False,
    }

    def _key_signature(payload: dict[str, Any]) -> tuple[Any, ...]:
        items = []
        for pid in sorted((payload.get("printers") or {}).keys()):
            pr = payload["printers"][pid]
            p = pr.get("print") or {}
            items.append(
                (
                    pid,
                    str(p.get("gcode_state") or ""),
                    str(p.get("subtask_name") or p.get("gcode_file") or ""),
                    p.get("mc_percent"),
                )
            )
        return tuple(items)

    def flush(*, force: bool = False) -> None:
        payload = acc.build_fleet_payload()
        if not payload["printers"]:
            return
        atomic_write_json(fleet_out, payload)
        if not (target_url and actor_id):
            return
        now_m = time.monotonic()
        sig = _key_signature(payload)
        elapsed = now_m - float(push_state["last_push_monotonic"])
        changed = sig != push_state["last_key_sig"]
        if not force and not changed and elapsed < 3.0:
            return
        ok, detail = _http_post_json(
            target_url + "/api/telemetry/ingest",
            payload,
            actor=actor_id,
            token=token,
        )
        push_state["last_push_monotonic"] = now_m
        if ok:
            push_state["last_key_sig"] = sig
            if not push_state["push_ok_ever"]:
                push_state["push_ok_ever"] = True
                logging.info("Initial telemetry push succeeded -> %s (%s)", target_url, detail)
            elif push_state["in_error"]:
                push_state["in_error"] = False
                logging.info("Telemetry push recovered -> %s (%s)", target_url, detail)
        else:
            push_state["in_error"] = True
            if now_m - float(push_state["last_err_monotonic"]) >= 30.0:
                push_state["last_err_monotonic"] = now_m
                logging.warning("Telemetry push failed -> %s (%s)", target_url, detail)

    use_collector = mode in ("auto", "collector") and bool(collector_exe and collector_exe.is_file())

    def poll_sentinel_and_files() -> None:
        nonlocal records_offset
        if sentinel_url:
            snap = _http_get_json(sentinel_url + "/status")
            if snap:
                acc.observe_sentinel_status(snap, max_age_seconds=180.0 if use_collector else None)
        elif not use_collector and status_path and Path(status_path).is_file():
            try:
                snap = json.loads(Path(status_path).read_text(encoding="utf-8"))
                acc.observe_sentinel_status(snap)
            except (OSError, json.JSONDecodeError):
                pass

        if records_path_str and Path(records_path_str).is_file():
            rec_path = Path(records_path_str)
            try:
                size = rec_path.stat().st_size
                if size < records_offset:
                    records_offset = 0
                if size > records_offset:
                    with rec_path.open("r", encoding="utf-8", errors="ignore") as fh:
                        fh.seek(records_offset)
                        chunk = fh.read()
                        records_offset = fh.tell()
                    for line in chunk.splitlines():
                        alert = parse_sentinel_record_line(line)
                        if alert and target_url and actor_id:
                            ok, detail = _http_post_json(
                                target_url + "/api/alerts/spaghetti",
                                {
                                    "printer_id": config.get("bambu_default_printer_id") or "P1S",
                                    "confidence": alert["confidence"],
                                    "consecutive": alert["consecutive"],
                                    "label": alert["label"],
                                    "evidence_path": alert["evidence_path"],
                                    "note": f"Sentinel 连续异常 {alert['consecutive']}/{alert['threshold']} 次 ({alert['time']})",
                                },
                                actor=actor_id,
                                token=token,
                            )
                            if not ok:
                                logging.warning("Spaghetti alert push failed: %s", detail)
            except OSError:
                pass
        flush()

    if use_collector:
        cmd = [str(collector_exe)]
        dev_ids = discover_bound_device_ids(config)
        if dev_ids:
            cmd.extend(["--dev-ids", ",".join(dev_ids)])
        if once:
            cmd.append("--once")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            assert proc.stdout is not None
            last_sentinel_poll = 0.0
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if line.startswith("{"):
                    try:
                        ev = json.loads(line)
                        if ev.get("event") == "mqtt" and isinstance(ev.get("raw"), dict):
                            acc.observe_mqtt(str(ev.get("dev_id") or ""), ev["raw"], ts=ev.get("ts"))
                            flush()
                    except json.JSONDecodeError:
                        pass
                if time.monotonic() - last_sentinel_poll >= 5.0:
                    last_sentinel_poll = time.monotonic()
                    poll_sentinel_and_files()
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        poll_sentinel_and_files()
        return 0

    while True:
        poll_sentinel_and_files()
        if once:
            return 0
        time.sleep(5.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LabMem Bambu Studio + Sentinel Bridge")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--mode", choices=("auto", "collector", "sentinel", "file"), default="auto")
    parser.add_argument("--collector-exe", type=Path)
    parser.add_argument("--server-url", default="")
    parser.add_argument("--actor", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    cfg = load_config(args.config)
    return run_bridge(
        cfg,
        mode=args.mode,
        collector_exe=args.collector_exe,
        server_url=args.server_url,
        push_actor=args.actor,
        api_token=args.token,
        once=args.once,
    )


if __name__ == "__main__":
    raise SystemExit(main())

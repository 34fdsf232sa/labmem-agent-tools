"""Comprehensive unit and HTTP/SSE integration tests for `labmem-print-ops`."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

_TOOL_ROOT = Path(__file__).resolve().parents[1]
if str(_TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TOOL_ROOT))

import print_ops  # noqa: E402
from print_ops_lib import ConflictError, NotFoundError, PermissionDeniedError, ValidationError  # noqa: E402
from print_ops_lib.db import PrintOpsDB, load_config, normalize_printer_id  # noqa: E402
from print_ops_lib.feishu_cards import broadcast_card, build_card, build_group_menu_payload, sync_feishu_group_menu  # noqa: E402
from print_ops_lib.telemetry import demo_tick, ingest_telemetry, poll_bambu  # noqa: E402
from collectors.bambu_bridge import (  # noqa: E402
    FleetTelemetryAccumulator,
    map_dev_id_to_printer_id,
    parse_sentinel_record_line,
)
from server import create_server  # noqa: E402

SAMPLE_MEMBERS = [
    {
        "feishu_id": "ou_example_admin_01",
        "display_name": "实验室管理员",
        "roles": ["admin", "captain"],
        "tags": ["管理"],
        "active": True,
    },
    {
        "feishu_id": "ou_example_captain_01",
        "display_name": "战队队长",
        "roles": ["captain"],
        "tags": ["统筹"],
        "active": True,
    },
    {
        "feishu_id": "ou_example_mech_lead_01",
        "display_name": "机械组长",
        "roles": ["mech_lead", "mech"],
        "tags": ["机械"],
        "active": True,
    },
    {
        "feishu_id": "ou_example_mech_01",
        "display_name": "机械打印员",
        "roles": ["mech"],
        "tags": ["打印"],
        "active": True,
    },
    {
        "feishu_id": "ou_example_keeper_01",
        "display_name": "值班清台员",
        "roles": ["keeper"],
        "tags": ["换盘"],
        "active": True,
    },
    {
        "feishu_id": "ou_example_viewer_01",
        "display_name": "只读观察员",
        "roles": ["viewer"],
        "tags": ["旁观"],
        "active": True,
    },
]


def _make_test_config(tmp_dir: Path, **overrides: object) -> dict:
    assets_dir = tmp_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_dir / "config.test.json"
    cfg_data = {
        "state_dir": str(tmp_dir / "state"),
        "dashboard_url": "http://127.0.0.1:18792",
        "group_chat_id": "oc_example_lab_group_01",
        "feishu_webhook_url": "",
        "openclaw_config_path": "",
        "bambu_status_path": "",
        "bambu_fleet_path": "",
        "bambu_default_printer_id": "P1S",
        "allowed_asset_roots": [str(assets_dir)],
        "members": SAMPLE_MEMBERS,
    }
    cfg_data.update(overrides)
    cfg_path.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2), encoding="utf-8")
    return load_config(cfg_path)


class PrintOpsTestCase(unittest.TestCase):
    """Test suite covering DB, RBAC, workflows, manifest import, telemetry, cards, CLI, and HTTP/SSE."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.config = _make_test_config(self.tmp_dir)
        self.db = PrintOpsDB(self.config)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_seed_defaults_and_runtime_roles_persist_across_restarts(self) -> None:
        printers = self.db.list_printers()
        self.assertEqual([p["printer_id"] for p in printers], ["P1S", "H2S", "A1"])
        self.assertEqual(printers[0]["locked_material"], "")
        self.assertEqual(printers[0]["active_material"], "ABS")
        self.assertEqual(printers[0]["build_volume_mm"], "256x256x250")
        self.assertEqual(printers[1]["active_material"], "PETG")
        self.assertEqual(printers[2]["active_material"], "PETG-HF")
        self.assertEqual(printers[2]["filament_subtype"], "Bambu PETG HF")

        # Both hardware names and legacy material-suffixed IDs normalize cleanly
        self.assertEqual(normalize_printer_id("P1S"), "P1S")
        self.assertEqual(normalize_printer_id("p1s-abs"), "P1S")
        self.assertEqual(normalize_printer_id("h2s-petg"), "H2S")
        self.assertEqual(normalize_printer_id("a1-petg"), "A1")

        spools_info = self.db.list_spools()
        spool_map = {s["spool_id"]: s for s in spools_info["spools"]}
        self.assertGreaterEqual(len(spool_map), 6)
        self.assertEqual(spool_map["SPL-ABS-01"]["mounted_printer_id"], "P1S")
        self.assertEqual(spool_map["SPL-PETG-01"]["mounted_printer_id"], "H2S")
        self.assertEqual(spool_map["SPL-PETGHF-01"]["mounted_printer_id"], "A1")
        self.assertEqual(spool_map["SPL-ABS-01"]["used_grams"], 0.0)

        # Promote keeper to mech at runtime, then reopen DB -> must NOT overwrite!
        self.db.set_member_roles("ou_example_keeper_01", ["keeper", "mech"], actor="ou_example_admin_01")
        self.db.close()
        self.db = PrintOpsDB(self.config)
        promoted = self.db.resolve_actor("ou_example_keeper_01")
        self.assertEqual(promoted["roles"], ["keeper", "mech"])

        # Explicit sync_seed_members restores config roles
        self.db.sync_seed_members()
        restored = self.db.resolve_actor("ou_example_keeper_01")
        self.assertEqual(restored["roles"], ["keeper"])

    def test_rbac_keeper_and_viewer_constraints(self) -> None:
        # Unknown/missing actor defaults to read-only viewer
        anon = self.db.resolve_actor("")
        self.assertEqual(anon["roles"], ["viewer"])
        unknown = self.db.resolve_actor("ou_example_unknown_99")
        self.assertEqual(unknown["roles"], ["viewer"])

        with self.assertRaises(PermissionError):
            self.db.create_job(title="未授权任务", printer_id="P1S", actor="")
        with self.assertRaises(PermissionError):
            self.db.mark_plate_swap("P1S", plate_status="CLEAR", actor="ou_example_viewer_01")

        # Keeper DENIED dispatch/consumables/system/printer hardware config
        with self.assertRaises(PermissionError):
            self.db.create_job(title="Keeper建单", printer_id="P1S", actor="ou_example_keeper_01")
        with self.assertRaises(PermissionError):
            self.db.add_spool(material_type="ABS", actor="ou_example_keeper_01")
        with self.assertRaises(PermissionError):
            self.db.update_printer("P1S", nozzle_mm=0.6, actor="ou_example_keeper_01")
        with self.assertRaises(PermissionError):
            self.db.set_member_roles("ou_example_viewer_01", ["mech"], actor="ou_example_keeper_01")

        # Create & start a job as mech
        job = self.db.create_job(
            title="重装底座打印",
            printer_id="P1S",
            estimated_grams=50.0,
            vehicle="重装",
            actor="ou_example_mech_01",
        )
        self.assertEqual(job["printer_id"], "P1S")
        self.assertEqual(job["vehicle"], "heavy")

        with self.assertRaises(PermissionError):
            self.db.move_job(job["job_id"], direction="up", actor="ou_example_keeper_01")
        with self.assertRaises(PermissionError):
            self.db.transition_job_status(job["job_id"], "printing", actor="ou_example_keeper_01")
        with self.assertRaises(PermissionError):
            self.db.transition_job_status(job["job_id"], "cancelled", actor="ou_example_keeper_01")
        with self.assertRaises(PermissionError):
            self.db.transition_job_status(job["job_id"], "queued", actor="ou_example_keeper_01")

        self.db.transition_job_status(job["job_id"], "printing", actor="ou_example_mech_01")

        # Keeper ALLOWED to report outcome + plate swap + work orders to captain/mech_lead only
        res = self.db.transition_job_status(
            job["job_id"],
            "succeeded",
            actual_grams=42.0,
            actor="ou_example_keeper_01",
        )
        self.assertEqual(res["job"]["status"], "succeeded")
        self.assertEqual(res["printer"]["state"], "WAIT_PLATE_SWAP")
        self.assertEqual(res["printer"]["plate_status"], "NEEDS_SWAP")

        plate_res = self.db.mark_plate_swap(
            "P1S",
            plate_status="CLEAR",
            note="已取件清盘",
            notify_captain_mech_lead=True,
            actor="ou_example_keeper_01",
        )
        self.assertEqual(plate_res["printer"]["state"], "IDLE")
        self.assertIsNotNone(plate_res["work_order"])

        # Keeper work order with empty recipients auto-resolves to active captain + mech_lead
        auto_wo = self.db.create_work_order(
            title="换盘后检查",
            kind="plate_swap",
            severity="info",
            printer_id="p1s-abs",
            to_member_ids=[],
            actor="ou_example_keeper_01",
        )
        self.assertEqual(
            set(auto_wo["to_member_ids"]),
            {"ou_example_admin_01", "ou_example_captain_01", "ou_example_mech_lead_01"},
        )

        # Keeper sending work order to non-lead (mech or viewer) -> 403 PermissionError
        with self.assertRaises(PermissionError):
            self.db.create_work_order(
                title="越权发送给普通mech",
                to_member_ids=["ou_example_mech_01"],
                actor="ou_example_keeper_01",
            )
        with self.assertRaises(PermissionError):
            self.db.create_work_order(
                title="混入viewer",
                to_member_ids=["ou_example_captain_01", "ou_example_viewer_01"],
                actor="ou_example_keeper_01",
            )

    def test_last_admin_protection_and_work_order_update_permissions(self) -> None:
        # Cannot remove admin role from the sole active admin
        with self.assertRaises(ConflictError):
            self.db.set_member_roles("ou_example_admin_01", ["captain"], actor="ou_example_admin_01")
        with self.assertRaises(ConflictError):
            self.db.upsert_member(
                feishu_id="ou_example_admin_01",
                display_name="实验室管理员",
                roles=["captain"],
                active=False,
                actor="ou_example_admin_01",
            )

        # Grant admin to captain, then demoting original admin succeeds
        self.db.set_member_roles("ou_example_captain_01", ["admin", "captain"], actor="ou_example_admin_01")
        demoted = self.db.set_member_roles("ou_example_admin_01", ["captain"], actor="ou_example_captain_01")
        self.assertEqual(demoted["roles"], ["captain"])

        # Ticket update permissions: creator/recipient/captain/mech_lead/admin allowed; unrelated mech denied
        ticket = self.db.create_work_order(
            title="清理喷嘴",
            to_member_ids=["ou_example_keeper_01"],
            actor="ou_example_captain_01",
        )
        with self.assertRaises(PermissionError):
            self.db.update_work_order(ticket["ticket_id"], status="acknowledged", actor="ou_example_mech_01")
        acked = self.db.update_work_order(
            ticket["ticket_id"], status="acknowledged", actor="ou_example_keeper_01"
        )
        self.assertEqual(acked["status"], "acknowledged")
        resolved = self.db.update_work_order(
            ticket["ticket_id"],
            status="resolved",
            resolution_note="已完成清理",
            actor="ou_example_mech_lead_01",
        )
        self.assertEqual(resolved["status"], "resolved")
        self.assertEqual(resolved["resolved_by"], "ou_example_mech_lead_01")

    def test_job_lifecycle_idempotent_deduction_low_alert_and_rework(self) -> None:
        j1 = self.db.create_job(title="零件A", printer_id="h2s-petg", estimated_grams=820.0, actor="ou_example_mech_01")
        j2 = self.db.create_job(title="零件B", printer_id="h2s-petg", estimated_grams=50.0, actor="ou_example_mech_01")
        self.assertEqual((j1["queue_order"], j2["queue_order"]), (1, 2))

        moved = self.db.move_job(j2["job_id"], direction="up", actor="ou_example_mech_01")
        self.assertEqual(moved["queue_order"], 1)
        self.assertEqual(self.db.get_job(j1["job_id"])["queue_order"], 2)

        self.db.transition_job_status(j1["job_id"], "printing", actor="ou_example_mech_01")
        with self.assertRaises(ConflictError):
            self.db.transition_job_status(j2["job_id"], "printing", actor="ou_example_mech_01")

        # Mark succeeded once -> deducts 850g (leaving 150g <= 200g -> triggers filament_low alert)
        res1 = self.db.transition_job_status(
            j1["job_id"], "succeeded", actual_grams=850.0, actor="ou_example_keeper_01"
        )
        self.assertTrue(res1["job"]["filament_deducted"])
        self.assertIsNotNone(res1["alert_ticket"])
        self.assertEqual(res1["alert_ticket"]["kind"], "filament_low")

        spools_state = self.db.list_spools()
        h2s_spool = next(s for s in spools_state["spools"] if s["spool_id"] == "SPL-PETG-01")
        self.assertEqual(h2s_spool["remaining_grams"], 150.0)
        self.assertEqual(h2s_spool["used_grams"], 850.0)
        self.assertEqual(h2s_spool["status"], "low")
        self.assertTrue(h2s_spool["is_mounted"])
        self.assertTrue(h2s_spool["is_low"])

        # Calling succeeded again MUST be idempotent (no double deduction, no duplicate ledger)
        ledger_before = len(self.db.list_spools()["recent_ledger"])
        self.db.transition_job_status(
            j1["job_id"], "succeeded", actual_grams=850.0, actor="ou_example_keeper_01"
        )
        spools_after = self.db.list_spools()
        h2s_after = next(s for s in spools_after["spools"] if s["spool_id"] == "SPL-PETG-01")
        self.assertEqual(h2s_after["remaining_grams"], 150.0)
        self.assertEqual(len(spools_after["recent_ledger"]), ledger_before)

        # Rework enum validation + keeper vs mech spawn rules
        self.db.mark_plate_swap("H2S", plate_status="CLEAR", actor="ou_example_keeper_01")
        self.db.transition_job_status(j2["job_id"], "printing", actor="ou_example_mech_01")
        with self.assertRaises(ValidationError):
            self.db.transition_job_status(
                j2["job_id"], "rework_required", rework_reason="invalid_enum_value", actor="ou_example_keeper_01"
            )

        # Keeper requesting create_rework_job=True MUST NOT create a queued job
        keeper_rework = self.db.transition_job_status(
            j2["job_id"],
            "rework_required",
            rework_reason="warping",
            qa_note="边角翘边",
            actual_grams=15.0,
            create_rework_job=True,
            actor="ou_example_keeper_01",
        )
        self.assertEqual(keeper_rework["job"]["rework_count"], 1)
        self.assertIsNone(keeper_rework["rework_job"])
        self.assertEqual(keeper_rework["work_order"]["kind"], "rework_notice")
        self.assertEqual(keeper_rework["work_order"]["severity"], "critical")

        # Low-spool alert was NOT duplicated when 15g waste was deducted
        low_alerts = [
            w for w in self.db.list_work_orders() if w["kind"] == "filament_low" and "SPL-PETG-01" in w["title"]
        ]
        self.assertEqual(len(low_alerts), 1)

        # Mech reporting rework_required with create_rework_job=True spawns linked rework job
        j3 = self.db.create_job(title="支架C", printer_id="A1", estimated_grams=30.0, actor="ou_example_mech_01")
        self.db.transition_job_status(j3["job_id"], "printing", actor="ou_example_mech_01")
        mech_rework = self.db.transition_job_status(
            j3["job_id"],
            "rework_required",
            rework_reason="layer_shift",
            qa_note="Y轴丢步错层",
            create_rework_job=True,
            actor="ou_example_mech_01",
        )
        self.assertIsNotNone(mech_rework["rework_job"])
        self.assertEqual(mech_rework["rework_job"]["parent_job_id"], j3["job_id"])
        self.assertEqual(mech_rework["rework_job"]["rework_of_job_id"], j3["job_id"])
        self.assertEqual(mech_rework["rework_job"]["rework_count"], 1)

    def test_cross_vehicle_rejection_and_manifest_importer(self) -> None:
        # Cross-vehicle mixing on one plate must fail
        with self.assertRaises(ValidationError):
            self.db.create_job(
                title="混排非法盘",
                printer_id="p1s-abs",
                vehicle="heavy",
                parts=[{"part_code": "SEN-01", "part_name": "哨兵云台", "qty": 1, "vehicle": "sentry"}],
                actor="ou_example_mech_01",
            )

        # Flat JSON manifest import + deduplication
        flat_manifest = {
            "batch_id": "BATCH-2026-01",
            "jobs": [
                {
                    "title": "重装装甲板",
                    "part_code": "HVY-ARM-01",
                    "printer_id": "P1S",
                    "material_type": "ABS",
                    "filament_subtype": "Bambu ABS",
                    "estimated_grams": 110.5,
                    "estimated_min": 95,
                    "plate_name": "plate_armor_01",
                    "threemf_path": "slices/armor_01.3mf",
                    "vehicle": "重装",
                    "subsystem": "装甲系统",
                    "revision": "revB",
                    "parts": [{"part_code": "HVY-ARM-01", "part_name": "前甲", "qty": 2}],
                }
            ],
        }
        first_imp = self.db.import_manifest(manifest=flat_manifest, actor="ou_example_mech_01")
        self.assertEqual(first_imp["imported_count"], 1)
        self.assertEqual(first_imp["skipped_duplicates"], 0)
        self.assertEqual(first_imp["jobs"][0]["vehicle"], "heavy")
        self.assertEqual(first_imp["jobs"][0]["printer_id"], "P1S")

        second_imp = self.db.import_manifest(manifest=flat_manifest, actor="ou_example_mech_01")
        self.assertEqual(second_imp["imported_count"], 0)
        self.assertEqual(second_imp["skipped_duplicates"], 1)

        # CSV import using legacy alias a1-petg normalizes cleanly to A1
        csv_text = (
            "title,part_code,printer_id,material_type,estimated_grams,plate_name,threemf_path,vehicle,batch_id\n"
            "哨兵雷达罩,SEN-RAD-02,a1-petg,TPU 95A,42.5,plate_radome,slices/radome.3mf,哨兵,BATCH-CSV-01\n"
        )
        csv_imp = self.db.import_manifest(csv_text=csv_text, actor="ou_example_mech_01")
        self.assertEqual(csv_imp["imported_count"], 1)
        self.assertEqual(csv_imp["jobs"][0]["printer_id"], "A1")
        self.assertEqual(csv_imp["jobs"][0]["vehicle"], "sentry")
        self.assertTrue(csv_imp["jobs"][0]["material_mismatch_warning"])

        # Legacy release_manifest.json import with repeated part_id aggregation
        legacy_manifest = {
            "release_id": "REL-09",
            "packages": [
                {
                    "filename": "sentry_gimbal.3mf",
                    "path_3mf": "releases/sentry_gimbal.3mf",
                    "vehicle": "哨兵",
                    "group_name": "云台总成",
                    "filament": "Bambu PETG Basic",
                    "filament_type": "PETG",
                    "plate_count": 2,
                    "plates": [
                        {
                            "plater_id": 1,
                            "plater_name": "Gimbal Plate 1",
                            "preview_png": str(self.tmp_dir / "assets" / "gimbal_p1.png"),
                            "est_grams": 68.4,
                            "parts": [
                                {"part_id": "GMB-01", "display_name": "侧板", "stl_path": "stl/gmb01.stl"},
                                {"part_id": "GMB-01", "display_name": "侧板", "stl_path": "stl/gmb01.stl"},
                                {"part_id": "GMB-02", "display_name": "电机座", "stl_path": "stl/gmb02.stl"},
                            ],
                        }
                    ],
                }
            ],
        }
        leg_imp = self.db.import_manifest(manifest=legacy_manifest, actor="ou_example_mech_01")
        self.assertEqual(leg_imp["imported_count"], 1)
        imported_job = leg_imp["jobs"][0]
        self.assertEqual(imported_job["batch_id"], "REL-09")
        self.assertEqual(imported_job["vehicle"], "sentry")
        self.assertEqual(imported_job["plate_total"], 2)
        parts_by_code = {p["part_code"]: p for p in imported_job["parts"]}
        self.assertEqual(parts_by_code["GMB-01"]["qty"], 2)
        self.assertEqual(parts_by_code["GMB-02"]["qty"], 1)

        # Re-import legacy manifest deduplicates
        leg_imp_2 = self.db.import_manifest(manifest=legacy_manifest, actor="ou_example_mech_01")
        self.assertEqual(leg_imp_2["imported_count"], 0)
        self.assertEqual(leg_imp_2["skipped_duplicates"], 1)

    def test_telemetry_single_fleet_poll_and_demo_tick(self) -> None:
        single = {
            "available": True,
            "source": "bambu_networking.dll",
            "updated_at": "2026-08-19T21:28:13",
            "print": {
                "mc_percent": 18,
                "layer_num": 15,
                "total_layer_num": 400,
                "nozzle_temper": 254.96875,
                "nozzle_target_temper": 255,
                "bed_temper": 70,
                "bed_target_temper": 70,
                "gcode_state": "RUNNING",
            },
        }
        p1s = ingest_telemetry(self.db, single)
        self.assertEqual(p1s["printer_id"], "P1S")
        self.assertEqual(p1s["state"], "PRINTING")
        self.assertEqual(p1s["telemetry"]["mc_percent"], 18)
        self.assertEqual(p1s["telemetry"]["progress_pct"], 18)
        self.assertEqual(p1s["telemetry"]["nozzle_temp"], 254.97)
        self.assertEqual(p1s["telemetry"]["bed_temp"], 70.0)
        self.assertEqual(len(p1s["telemetry_history"]), 1)

        # Parse Bambu Studio AMS + external vt_tray without printer-material lock
        bambu_ams = ingest_telemetry(
            self.db,
            {
                "printer_id": "H2S",
                "raw": {
                    "gcode_state": "RUNNING",
                    "mc_percent": 33,
                    "subtask_name": "heavy_turret_pa_cf.3mf",
                    "ams": {
                        "tray_now": "1",
                        "ams": [
                            {
                                "id": "0",
                                "tray": [
                                    {"id": "0", "tray_type": "PETG", "tray_sub_brands": "Bambu PETG Basic", "tray_color": "2563EBFF", "remain": 75},
                                    {"id": "1", "tray_type": "PA-CF", "tray_sub_brands": "Bambu PAHT-CF", "tray_color": "1E293BFF", "remain": 62},
                                ],
                            }
                        ],
                    },
                },
            },
        )
        self.assertEqual(bambu_ams["active_material"], "PA-CF")
        self.assertEqual(bambu_ams["active_filament_subtype"], "Bambu PAHT-CF")
        self.assertEqual(bambu_ams["active_filament_source"], "bambu_studio")
        self.assertEqual(len(bambu_ams["ams_trays"]), 2)
        self.assertTrue(bambu_ams["ams_trays"][1]["is_active"])

        # Also accept REST-style telemetry keys directly
        rest_tel = ingest_telemetry(
            self.db,
            {
                "printer_id": "H2S",
                "progress_pct": 44,
                "nozzle_temp": 244.5,
                "nozzle_target": 245,
                "bed_temp": 75.0,
                "bed_target": 75.0,
                "remaining_min": 55,
                "state": "RUNNING",
            },
        )
        self.assertEqual(rest_tel["state"], "PRINTING")
        self.assertEqual(rest_tel["telemetry"]["mc_percent"], 44)
        self.assertEqual(rest_tel["telemetry"]["progress_pct"], 44)
        self.assertEqual(rest_tel["telemetry"]["remaining_min"], 55)

        # FINISH sets WAIT_PLATE_SWAP + NEEDS_SWAP; subsequent IDLE preserves WAIT_PLATE_SWAP
        finish_res = ingest_telemetry(
            self.db, {"printer_id": "P1S", "print": {"gcode_state": "FINISH", "mc_percent": 100}}
        )
        self.assertEqual(finish_res["state"], "WAIT_PLATE_SWAP")
        self.assertEqual(finish_res["plate_status"], "NEEDS_SWAP")

        idle_res = ingest_telemetry(
            self.db, {"printer_id": "P1S", "print": {"gcode_state": "IDLE", "mc_percent": 0}}
        )
        self.assertEqual(idle_res["state"], "WAIT_PLATE_SWAP")

        # Unknown printer_id raises NotFoundError
        with self.assertRaises(NotFoundError):
            ingest_telemetry(self.db, {"printer_id": "UNKNOWN-X1C", "print": {"gcode_state": "IDLE"}})

        # Fleet ingestion with alias keys
        fleet_res = ingest_telemetry(
            self.db,
            {
                "printers": {
                    "H2S": {"available": True, "print": {"gcode_state": "RUNNING", "mc_percent": 65}},
                    "A1": {"available": True, "print": {"gcode_state": "PAUSE", "mc_percent": 40}},
                }
            },
        )
        self.assertEqual(fleet_res["updated_count"], 2)
        self.assertEqual(self.db.get_printer("H2S")["state"], "PRINTING")
        self.assertEqual(self.db.get_printer("A1")["state"], "PAUSED")

        # Poll bambu file
        bambu_file = self.tmp_dir / "bambu_status.json"
        bambu_file.write_text(json.dumps(single), encoding="utf-8")
        self.db.mark_plate_swap("P1S", plate_status="CLEAR", actor="ou_example_keeper_01")
        cfg_with_poll = {**self.config, "bambu_status_path": str(bambu_file)}
        poll_res = poll_bambu(self.db, cfg_with_poll)
        self.assertTrue(poll_res["available"])
        self.assertEqual(poll_res["updated_count"], 1)

        # Demo tick advances without breaking WAIT_PLATE_SWAP or resetting custom active_material
        self.db.set_printer_filament("H2S", material_type="PLA-CF", filament_subtype="Bambu PLA-CF", actor="ou_example_mech_01")
        self.db.mark_plate_swap("H2S", plate_status="NEEDS_SWAP", actor="ou_example_keeper_01")
        self.db.update_printer("H2S", state="WAIT_PLATE_SWAP", actor="ou_example_mech_01")
        tick = demo_tick(self.db)
        self.assertEqual(tick["updated_count"], 3)
        self.assertEqual(self.db.get_printer("H2S")["state"], "WAIT_PLATE_SWAP")
        self.assertEqual(self.db.get_printer("H2S")["active_material"], "PLA-CF")

    def test_feishu_cardkit_and_callback_idempotency(self) -> None:
        job = self.db.create_job(title="卡片测试任务", printer_id="P1S", estimated_grams=25.0, actor="ou_example_mech_01")
        ticket = self.db.create_work_order(title="卡片测试工单", severity="warn", actor="ou_example_mech_01")

        fleet_card = build_card(self.db, "fleet")
        self.assertEqual(fleet_card["card"]["schema"], "2.0")
        self.assertEqual(fleet_card["card"]["header"]["template"], "green")
        self.assertIn("初音重工", fleet_card["card"]["header"]["subtitle"]["content"])
        self.assertNotIn("机队", fleet_card["markdown"])
        self.assertNotIn("舰队", fleet_card["markdown"])

        job_card = build_card(self.db, "job", job["job_id"])
        self.assertEqual(job_card["card"]["schema"], "2.0")
        action_values = [
            btn["value"]
            for elem in job_card["card"]["body"]["elements"]
            if elem.get("tag") == "action"
            for btn in elem["actions"]
            if "value" in btn
        ]
        self.assertEqual(action_values[0]["action"], "labmem-print-ops:start_job")
        self.assertEqual(action_values[0]["entity_id"], job["job_id"])
        self.assertEqual(action_values[0]["entity_version"], job["version"])

        wo_card = build_card(self.db, "work_order", ticket["ticket_id"])
        self.assertEqual(wo_card["card"]["header"]["template"], "orange")

        # Stale version callback -> 409 ConflictError
        with self.assertRaises(ConflictError):
            self.db.handle_callback(
                action="start_job",
                entity_id=job["job_id"],
                version=999,
                idempotency_key="cb-stale-1",
                actor_feishu_id="ou_example_mech_01",
                conversation_id="oc_example_lab_group_01",
            )

        # Wrong group conversation -> 403 PermissionDeniedError
        with self.assertRaises(PermissionDeniedError):
            self.db.handle_callback(
                action="start_job",
                entity_id=job["job_id"],
                version=job["version"],
                idempotency_key="cb-bad-chat-1",
                actor_feishu_id="ou_example_mech_01",
                conversation_id="oc_example_wrong_chat",
            )

        # Valid callback + replay idempotency
        cb1 = self.db.handle_callback(
            action="labmem-print-ops:start_job",
            entity_id=job["job_id"],
            version=job["version"],
            idempotency_key="cb-start-1",
            actor_feishu_id="ou_example_mech_01",
            conversation_id="oc_example_lab_group_01",
        )
        self.assertFalse(cb1["duplicate"])
        self.assertEqual(self.db.get_job(job["job_id"])["status"], "printing")

        cb_dup = self.db.handle_callback(
            action="start_job",
            entity_id=job["job_id"],
            version=job["version"],
            idempotency_key="cb-start-1",
            actor_feishu_id="ou_example_mech_01",
        )
        self.assertTrue(cb_dup["duplicate"])

        # Dry-run & mocked webhook broadcast with fallback
        dry = broadcast_card(self.db, self.config, kind="fleet", dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["delivered"])
        self.assertFalse(dry["sent"])
        self.assertEqual(dry["delivery"]["channel"], "dry_run")

        class _FakeResp:
            def __init__(self, body: dict) -> None:
                self._body = json.dumps(body).encode("utf-8")

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        cfg_hook = {**self.config, "feishu_webhook_url": "https://example.invalid/hook/demo"}
        with mock.patch("urllib.request.urlopen", return_value=_FakeResp({"code": 0})):
            live = broadcast_card(self.db, cfg_hook, kind="fleet", dry_run=False)
            self.assertTrue(live["delivered"])
            self.assertTrue(live["sent"])
            self.assertEqual(live["channel"], "webhook")
            self.assertTrue(live["delivery"]["delivered"])

        # OpenClaw read-only credentials + card fallback to markdown text
        oc_path = self.tmp_dir / "openclaw.test.json"
        oc_path.write_text(
            json.dumps({"channels": {"feishu": {"appId": "cli_example", "appSecret": "sec_example"}}}),
            encoding="utf-8",
        )
        cfg_oc = {**self.config, "openclaw_config_path": str(oc_path)}
        call_seq = {"n": 0}

        def fake_urlopen(req, timeout=10):
            call_seq["n"] += 1
            if "tenant_access_token" in req.full_url:
                return _FakeResp({"code": 0, "tenant_access_token": "tok_example"})
            if call_seq["n"] == 2:
                return _FakeResp({"code": 9999, "msg": "simulated card failure"})
            return _FakeResp({"code": 0, "data": {"message_id": "om_example_01"}})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            oc_res = broadcast_card(self.db, cfg_oc, kind="fleet", dry_run=False)
            self.assertTrue(oc_res["delivered"])
            self.assertTrue(oc_res["fallback_used"])
            self.assertEqual(oc_res["channel"], "openclaw_feishu_api")

    def test_live_http_server_sse_preview_and_rbac_apis(self) -> None:
        # Prepare valid asset inside allowed_asset_roots and forbidden file outside
        valid_png = self.tmp_dir / "assets" / "plate_preview.png"
        valid_png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        outside_png = self.tmp_dir / "outside.png"
        outside_png.write_bytes(b"\x89PNG\r\n\x1a\n")
        bad_txt = self.tmp_dir / "assets" / "notes.txt"
        bad_txt.write_text("not an image", encoding="utf-8")

        web_dir = self.tmp_dir / "web"
        web_dir.mkdir(parents=True, exist_ok=True)
        (web_dir / "index.html").write_text("<html><body>LabMem Print Ops</body></html>", encoding="utf-8")

        srv = create_server(
            self.config,
            host="127.0.0.1",
            port=0,
            poll_interval=0.0,
            keepalive_interval=5.0,
            web_dir=web_dir,
        )
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()

        def request_json(
            method: str,
            path: str,
            body: dict | None = None,
            actor: str | None = None,
        ) -> tuple[int, dict]:
            headers = {}
            if actor is not None:
                headers["X-LabMem-Actor"] = actor
            data = None
            if body is not None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=data,
                headers=headers,
                method=method,
            )
            try:
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                with err:
                    return err.code, json.loads(err.read().decode("utf-8"))

        try:
            # Static index
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("LabMem Print Ops", resp.read().decode("utf-8"))

            # Health & Bootstrap contract
            st, health = request_json("GET", "/api/health")
            self.assertEqual(st, 200)
            self.assertTrue(health["ok"])
            self.assertEqual(health["printers_count"], 3)
            self.assertEqual(health["data"]["status"], "ok")

            st, boot = request_json("GET", "/api/bootstrap", actor="ou_example_keeper_01")
            self.assertEqual(st, 200)
            for key in (
                "actor",
                "permissions",
                "printers",
                "jobs",
                "spools",
                "material_summary",
                "recent_ledger",
                "work_orders",
                "members",
                "material_types",
                "feishu_config_summary",
                "updated_at",
            ):
                self.assertIn(key, boot["data"])
            self.assertTrue(boot["data"]["permissions"]["can_report_plate_swap"])
            self.assertFalse(boot["data"]["permissions"]["can_manage_dispatch"])

            # Connect SSE client and verify hello + state_update
            sse_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            sse_conn.request("GET", "/api/stream")
            sse_resp = sse_conn.getresponse()
            self.assertEqual(sse_resp.status, 200)

            def read_sse_event() -> tuple[str, dict]:
                ev_name = ""
                ev_data = ""
                while True:
                    raw_line = sse_resp.readline().decode("utf-8")
                    if not raw_line:
                        break
                    line = raw_line.rstrip("\r\n")
                    if not line:
                        if ev_name or ev_data:
                            return ev_name, json.loads(ev_data)
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        ev_name = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"):
                        ev_data = line.split(":", 1)[1].strip()
                raise AssertionError("SSE stream closed unexpectedly")

            hello_name, hello_data = read_sse_event()
            self.assertEqual(hello_name, "hello")
            self.assertTrue(hello_data["ok"])

            # Unauthenticated / viewer mutation -> 403
            st_403, _ = request_json("POST", "/api/jobs", {"title": "Anon", "printer_id": "P1S"})
            self.assertEqual(st_403, 403)
            st_403_tick, _ = request_json("POST", "/api/telemetry/demo-tick", {})
            self.assertEqual(st_403_tick, 403)

            # Create job as mech -> triggers SSE state_update
            st_ok, created = request_json(
                "POST",
                "/api/jobs",
                {
                    "title": "SSE 实时测试任务",
                    "printer_id": "P1S",
                    "estimated_grams": 33.0,
                    "preview_image_path": str(valid_png),
                },
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_ok, 200)
            job_id = created["data"]["job_id"]

            upd_name, upd_data = read_sse_event()
            self.assertEqual(upd_name, "state_update")
            self.assertEqual(upd_data["reason"], "job_created")
            self.assertIn("updated_at", upd_data)
            sse_conn.close()

            # Preview endpoint confinement tests
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/jobs/{job_id}/preview", timeout=5.0
            ) as img_resp:
                self.assertEqual(img_resp.status, 200)
                self.assertEqual(img_resp.headers.get("Content-Type"), "image/png")

            # Outside allowed root -> 404
            request_json(
                "PATCH",
                f"/api/jobs/{job_id}",
                {"preview_image_path": str(outside_png)},
                actor="ou_example_mech_01",
            )
            st_out, _ = request_json("GET", f"/api/jobs/{job_id}/preview")
            self.assertEqual(st_out, 404)

            # Path traversal -> 404
            request_json(
                "PATCH",
                f"/api/jobs/{job_id}",
                {"preview_image_path": "../outside.png"},
                actor="ou_example_mech_01",
            )
            st_trav, _ = request_json("GET", f"/api/jobs/{job_id}/preview")
            self.assertEqual(st_trav, 404)

            # Non-image suffix inside allowed root -> 404
            request_json(
                "PATCH",
                f"/api/jobs/{job_id}",
                {"preview_image_path": str(bad_txt)},
                actor="ou_example_mech_01",
            )
            st_ext, _ = request_json("GET", f"/api/jobs/{job_id}/preview")
            self.assertEqual(st_ext, 404)

            # Spools, work orders, members, cards, broadcast, telemetry
            st_sp, sp_data = request_json("GET", "/api/spools")
            self.assertEqual(st_sp, 200)
            self.assertIn("material_summary", sp_data["data"])
            self.assertIn("total_remaining_grams", sp_data["data"]["material_summary"][0])
            self.assertIn("total_used_grams", sp_data["data"]["material_summary"][0])
            self.assertIn("low_spools_count", sp_data["data"]["material_summary"][0])

            st_clear_assg, clr_res = request_json(
                "PATCH",
                f"/api/jobs/{job_id}",
                {"assigned_to": None, "estimated_min": None},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_clear_assg, 200)
            self.assertEqual(clr_res["data"]["assigned_to"], "")
            self.assertEqual(clr_res["data"]["estimated_min"], 0)

            st_demo, _ = request_json(
                "POST", "/api/telemetry/demo-tick", {}, actor="ou_example_mech_01"
            )
            self.assertEqual(st_demo, 200)

            st_card, card_res = request_json("GET", "/api/feishu/card?kind=fleet")
            self.assertEqual(st_card, 200)
            self.assertEqual(card_res["data"]["card"]["schema"], "2.0")

            st_bcast_keeper, _ = request_json(
                "POST",
                "/api/feishu/broadcast",
                {"kind": "fleet", "dry_run": True},
                actor="ou_example_keeper_01",
            )
            self.assertEqual(st_bcast_keeper, 403)

            st_bcast_mech, bcast_res = request_json(
                "POST",
                "/api/feishu/broadcast",
                {"kind": "fleet", "dry_run": True},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_bcast_mech, 200)
            self.assertTrue(bcast_res["data"]["dry_run"])

            # Last admin 409 via HTTP PATCH /api/members/<id>/roles
            st_last_admin, _ = request_json(
                "PATCH",
                "/api/members/ou_example_admin_01/roles",
                {"roles": ["viewer"]},
                actor="ou_example_admin_01",
            )
            self.assertEqual(st_last_admin, 409)

            # Remaining HTTP endpoint coverage: printers, job move/status/import, spools, work-orders, members, telemetry
            st_pr, pr_res = request_json("GET", "/api/printers")
            self.assertEqual(st_pr, 200)
            self.assertEqual(len(pr_res["data"]), 3)

            st_pr_patch, pr_upd = request_json(
                "PATCH",
                "/api/printers/P1S",
                {
                    "bambu_device_id": "DEV-P1S-01",
                    "lan_ip": "192.0.2.10",
                    "ams_slots": [{"slot": 1, "material": "ABS"}],
                },
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_pr_patch, 200)
            self.assertEqual(pr_upd["data"]["bambu_device_id"], "DEV-P1S-01")
            self.assertEqual(pr_upd["data"]["ams_slots"], [{"slot": 1, "material": "ABS"}])

            st_imp, imp_res = request_json(
                "POST",
                "/api/jobs/import-manifest",
                {
                    "batch_id": "HTTP-BATCH-1",
                    "manifest": [
                        {
                            "title": "HTTP 导入件",
                            "printer_id": "H2S",
                            "plate_name": "http_plate_1",
                            "threemf_path": "slices/http_1.3mf",
                            "estimated_grams": 22.5,
                            "vehicle": "heavy",
                        }
                    ],
                },
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_imp, 200)
            self.assertEqual(imp_res["data"]["imported_count"], 1)
            imp_jid = imp_res["data"]["jobs"][0]["job_id"]

            st_jobs, jobs_res = request_json("GET", "/api/jobs?printer_id=H2S&status=queued")
            self.assertEqual(st_jobs, 200)
            self.assertEqual(len(jobs_res["data"]), 1)

            st_move, _ = request_json(
                "POST", f"/api/jobs/{imp_jid}/move", {"queue_order": 1}, actor="ou_example_mech_01"
            )
            self.assertEqual(st_move, 200)

            # Keeper cannot start job (403)
            st_k_start, _ = request_json(
                "POST",
                f"/api/jobs/{imp_jid}/status",
                {"status": "printing"},
                actor="ou_example_keeper_01",
            )
            self.assertEqual(st_k_start, 403)

            st_start, _ = request_json(
                "POST",
                f"/api/jobs/{imp_jid}/status",
                {"status": "printing"},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_start, 200)

            st_done, _ = request_json(
                "POST",
                f"/api/jobs/{imp_jid}/status",
                {"status": "succeeded", "actual_grams": 20.0},
                actor="ou_example_keeper_01",
            )
            self.assertEqual(st_done, 200)

            st_plate, plate_out = request_json(
                "POST",
                "/api/printers/h2s-petg/plate",
                {"plate_status": "CLEAR", "note": "HTTP 清盘"},
                actor="ou_example_keeper_01",
            )
            self.assertEqual(st_plate, 200)
            self.assertEqual(plate_out["data"]["printer"]["state"], "IDLE")

            # Spools create / adjust / patch over HTTP
            st_sp_add, sp_add_res = request_json(
                "POST",
                "/api/spools",
                {"material_type": "TPU", "initial_grams": 500, "remaining_grams": 500},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_sp_add, 200)
            new_sid = sp_add_res["data"]["spool_id"]

            st_sp_adj, sp_adj_res = request_json(
                "POST",
                f"/api/spools/{new_sid}/adjust",
                {"delta_grams": -350, "reason": "test_consume"},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_sp_adj, 200)
            self.assertEqual(sp_adj_res["data"]["spool"]["status"], "low")

            st_sp_patch, sp_patch_res = request_json(
                "PATCH",
                f"/api/spools/{new_sid}",
                {"mounted_printer_id": "A1"},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_sp_patch, 200)
            self.assertEqual(sp_patch_res["data"]["mounted_printer_id"], "A1")

            # Dynamic active filament switching + Keeper 403 + spaghetti alert deduplication
            st_fil_403, _ = request_json(
                "POST",
                "/api/printers/P1S/filament",
                {"material_type": "PLA-CF"},
                actor="ou_example_keeper_01",
            )
            self.assertEqual(st_fil_403, 403)
            st_fil_ok, fil_res = request_json(
                "POST",
                "/api/printers/P1S/filament",
                {"material_type": "PETG-HF", "filament_subtype": "Bambu PETG HF", "color": "White"},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_fil_ok, 200)
            self.assertEqual(fil_res["data"]["active_material"], "PETG-HF")

            st_spg1, spg1 = request_json(
                "POST",
                "/api/alerts/spaghetti",
                {"printer_id": "P1S", "confidence": 0.88, "consecutive": 10},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_spg1, 200)
            self.assertFalse(spg1["data"]["deduplicated"])
            st_spg2, spg2 = request_json(
                "POST",
                "/api/alerts/spaghetti",
                {"printer_id": "P1S", "confidence": 0.91, "consecutive": 11},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_spg2, 200)
            self.assertTrue(spg2["data"]["deduplicated"])

            # Work orders over HTTP (keeper restricted)
            st_wo_403, _ = request_json(
                "POST",
                "/api/work-orders",
                {"title": "非法接收人", "to_member_ids": ["ou_example_mech_01"]},
                actor="ou_example_keeper_01",
            )
            self.assertEqual(st_wo_403, 403)

            st_wo_ok, wo_res = request_json(
                "POST",
                "/api/work-orders",
                {"title": "HTTP 工单", "to_member_ids": []},
                actor="ou_example_keeper_01",
            )
            self.assertEqual(st_wo_ok, 200)
            tid = wo_res["data"]["ticket_id"]

            st_wo_get, wo_list_res = request_json("GET", "/api/work-orders?status=open")
            self.assertEqual(st_wo_get, 200)
            self.assertTrue(any(w["ticket_id"] == tid for w in wo_list_res["data"]))

            st_wo_patch, wo_upd = request_json(
                "PATCH",
                f"/api/work-orders/{tid}",
                {"status": "resolved", "resolution_note": "HTTP 已解决"},
                actor="ou_example_captain_01",
            )
            self.assertEqual(st_wo_patch, 200)
            self.assertEqual(wo_upd["data"]["status"], "resolved")

            # Members POST + GET + Telemetry ingest/poll
            st_mem_add, _ = request_json(
                "POST",
                "/api/members",
                {"feishu_id": "ou_example_extra_01", "display_name": "新成员", "roles": ["keeper"]},
                actor="ou_example_admin_01",
            )
            self.assertEqual(st_mem_add, 200)
            st_mem_get, mem_res = request_json("GET", "/api/members")
            self.assertEqual(st_mem_get, 200)
            self.assertTrue(any(m["feishu_id"] == "ou_example_extra_01" for m in mem_res["data"]))

            st_ing, ing_res = request_json(
                "POST",
                "/api/telemetry/ingest",
                {"printer_id": "P1S", "print": {"gcode_state": "RUNNING", "mc_percent": 77}},
                actor="ou_example_mech_01",
            )
            self.assertEqual(st_ing, 200)
            self.assertEqual(ing_res["data"]["telemetry"]["mc_percent"], 77)

            st_poll, _ = request_json("POST", "/api/telemetry/poll-bambu", {}, actor="ou_example_mech_01")
            self.assertEqual(st_poll, 200)

            # Static traversal guard
            st_static_trav, _ = request_json("GET", "/../config.test.json")
            self.assertEqual(st_static_trav, 404)
        finally:
            srv.shutdown()
            srv.server_close()
            srv.db.close()

    def test_cli_json_commands(self) -> None:
        cfg_file = self.tmp_dir / "config.test.json"

        def run_cli(*argv: str) -> tuple[int, dict]:
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                rc = print_ops.main(["--config", str(cfg_file), "--json", *argv])
            raw = stdout_buf.getvalue().strip() or stderr_buf.getvalue().strip()
            return rc, json.loads(raw)

        rc, status_out = run_cli("fleet", "status")
        self.assertEqual(rc, 0)
        self.assertEqual(len(status_out["printers"]), 3)

        rc, job_out = run_cli(
            "job",
            "create",
            "--title",
            "CLI 测试任务",
            "--printer-id",
            "P1S",
            "--estimated-grams",
            "40",
            "--actor-feishu-id",
            "ou_example_mech_01",
        )
        self.assertEqual(rc, 0)
        jid = job_out["job_id"]

        rc, cb_out = run_cli(
            "callback",
            "handle",
            "--action",
            "start_job",
            "--entity-id",
            jid,
            "--version",
            "1",
            "--idempotency-key",
            "cli-cb-01",
            "--actor-feishu-id",
            "ou_example_mech_01",
        )
        self.assertEqual(rc, 0)
        self.assertFalse(cb_out["duplicate"])

        rc, cb_dup = run_cli(
            "callback",
            "handle",
            "--action",
            "start_job",
            "--entity-id",
            jid,
            "--version",
            "1",
            "--idempotency-key",
            "cli-cb-01",
            "--actor-feishu-id",
            "ou_example_mech_01",
        )
        self.assertEqual(rc, 0)
        self.assertTrue(cb_dup["duplicate"])

        # Keeper denied job creation via CLI
        rc_fail, err_out = run_cli(
            "job",
            "create",
            "--title",
            "Keeper Forbidden",
            "--printer-id",
            "P1S",
            "--actor-feishu-id",
            "ou_example_keeper_01",
        )
        self.assertNotEqual(rc_fail, 0)
        self.assertFalse(err_out["ok"])

        # Additional CLI subcommand coverage
        rc, _ = run_cli("job", "list", "--printer-id", "P1S")
        self.assertEqual(rc, 0)
        rc, _ = run_cli("job", "update", jid, "--priority", "urgent", "--actor-feishu-id", "ou_example_mech_01")
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "job",
            "status",
            jid,
            "--status",
            "succeeded",
            "--actual-grams",
            "38",
            "--actor-feishu-id",
            "ou_example_keeper_01",
        )
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "printer",
            "plate",
            "--printer-id",
            "P1S",
            "--plate-status",
            "CLEAR",
            "--actor-feishu-id",
            "ou_example_keeper_01",
        )
        self.assertEqual(rc, 0)

        manifest_file = self.tmp_dir / "cli_manifest.json"
        manifest_file.write_text(
            json.dumps(
                [{"title": "CLI Manifest Job", "printer_id": "A1", "plate_name": "p_cli_1", "threemf_path": "a.3mf"}]
            ),
            encoding="utf-8",
        )
        rc, imp_cli = run_cli(
            "job",
            "import-manifest",
            "--path",
            str(manifest_file),
            "--actor-feishu-id",
            "ou_example_mech_01",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(imp_cli["imported_count"], 1)

        rc, _ = run_cli("spool", "list")
        self.assertEqual(rc, 0)
        rc, sp_add = run_cli(
            "spool",
            "add",
            "--material-type",
            "PLA",
            "--actor-feishu-id",
            "ou_example_mech_01",
        )
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "spool",
            "adjust",
            sp_add["spool_id"],
            "--delta-grams",
            "-100",
            "--actor-feishu-id",
            "ou_example_mech_01",
        )
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "spool",
            "mount",
            sp_add["spool_id"],
            "--printer-id",
            "A1",
            "--actor-feishu-id",
            "ou_example_mech_01",
        )
        self.assertEqual(rc, 0)

        rc, tk = run_cli(
            "ticket",
            "create",
            "--title",
            "CLI 工单",
            "--actor-feishu-id",
            "ou_example_keeper_01",
        )
        self.assertEqual(rc, 0)
        rc, _ = run_cli("ticket", "list")
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "ticket",
            "update",
            tk["ticket_id"],
            "--status",
            "resolved",
            "--actor-feishu-id",
            "ou_example_captain_01",
        )
        self.assertEqual(rc, 0)

        rc, _ = run_cli("member", "list")
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "member",
            "upsert",
            "--feishu-id",
            "ou_example_cli_01",
            "--display-name",
            "CLI测试员",
            "--roles",
            "keeper",
            "--actor-feishu-id",
            "ou_example_admin_01",
        )
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "member",
            "set-role",
            "ou_example_cli_01",
            "--roles",
            "mech",
            "--actor-feishu-id",
            "ou_example_admin_01",
        )
        self.assertEqual(rc, 0)

        rc, _ = run_cli("telemetry", "demo-tick")
        self.assertEqual(rc, 0)
        rc, _ = run_cli("telemetry", "poll")
        self.assertEqual(rc, 0)
        rc, _ = run_cli(
            "telemetry",
            "ingest",
            "--printer-id",
            "P1S",
            "--json-data",
            '{"print":{"gcode_state":"IDLE","mc_percent":0}}',
        )
        self.assertEqual(rc, 0)
        rc, card_cli = run_cli("card", "build", "--kind", "fleet")
        self.assertEqual(rc, 0)
        self.assertEqual(card_cli["card"]["schema"], "2.0")

    def test_bambu_bridge_accumulator_and_sentinel_record_parser(self) -> None:
        cfg = {
            **self.config,
            "device_id_map": {"094-CUSTOM-H2S": "H2S"},
        }
        self.assertEqual(map_dev_id_to_printer_id("01P99EXAMPLE01", cfg), "P1S")
        self.assertEqual(map_dev_id_to_printer_id("03999EXAMPLE01", cfg), "A1")
        self.assertEqual(map_dev_id_to_printer_id("094-CUSTOM-H2S", cfg), "H2S")

        acc = FleetTelemetryAccumulator(cfg)
        pid = acc.observe_mqtt(
            "01P99EXAMPLE01",
            {
                "print": {
                    "gcode_state": "RUNNING",
                    "mc_percent": 42,
                    "nozzle_temper": 250.5,
                    "ams": {
                        "tray_now": "254",
                    },
                    "vt_tray": {
                        "id": "254",
                        "tray_type": "ASA",
                        "tray_sub_brands": "Bambu ASA",
                        "tray_color": "FF6B00FF",
                    },
                }
            },
        )
        self.assertEqual(pid, "P1S")
        fleet = acc.build_fleet_payload()
        ingested = ingest_telemetry(self.db, fleet)
        self.assertEqual(ingested["updated_count"], 1)
        p1s = self.db.get_printer("P1S")
        self.assertEqual(p1s["active_material"], "ASA")
        self.assertEqual(p1s["active_filament_source"], "bambu_studio")

        # Sentinel confirmed anomaly parses cleanly; sub-threshold does not
        sub_line = json.dumps({"time": "2026-12-17T09:00:00", "abnormal": True, "consecutive": 4, "threshold": 10})
        self.assertIsNone(parse_sentinel_record_line(sub_line))
        alert_line = json.dumps(
            {
                "time": "2026-12-17T09:01:00",
                "abnormal": True,
                "consecutive": 10,
                "threshold": 10,
                "result": [{"confidence": 0.87, "class": "spaghetti"}],
                "evidence": "sentinel_data/evidence/abn.jpg",
            }
        )
        parsed = parse_sentinel_record_line(alert_line)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["consecutive"], 10)
        self.assertAlmostEqual(parsed["confidence"], 0.87)

    def test_feishu_group_menu_builder_and_sync(self) -> None:
        payload = build_group_menu_payload("http://192.0.2.10:18792/")
        top_levels = payload["menu_tree"]["chat_menu_top_levels"]
        self.assertEqual(len(top_levels), 1)
        self.assertEqual(top_levels[0]["chat_menu_item"]["name"], "3D打印管理")
        self.assertEqual(top_levels[0]["chat_menu_item"]["action_type"], "NONE")
        children = top_levels[0]["children"]
        self.assertEqual(len(children), 5)
        self.assertEqual(
            [c["chat_menu_item"]["redirect_link"]["common_url"] for c in children],
            [f"http://192.0.2.10:18792/?tab=0{i}" for i in range(1, 6)],
        )

        with self.assertRaises(ValidationError):
            build_group_menu_payload("localhost:18792")

        preview = sync_feishu_group_menu(
            self.config,
            base_url="http://192.0.2.10:18792",
            dry_run=True,
        )
        self.assertTrue(preview["dry_run"])
        self.assertFalse(preview["synced"])
        self.assertEqual(preview["base_url"], "http://192.0.2.10:18792")

        oc_path = self.tmp_dir / "openclaw.menu.json"
        oc_path.write_text(
            json.dumps({"channels": {"feishu": {"appId": "cli_example", "appSecret": "sec_example"}}}),
            encoding="utf-8",
        )
        cfg_oc = {
            **self.config,
            "dashboard_url": "http://192.0.2.10:18792",
            "openclaw_config_path": str(oc_path),
        }
        calls: list[tuple[str, str, Any]] = []

        class _FakeResp:
            def __init__(self, obj: dict[str, Any]) -> None:
                self._raw = json.dumps(obj).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=10):
            method = req.get_method()
            body_obj = json.loads(req.data.decode("utf-8")) if req.data else None
            calls.append((method, req.full_url, body_obj))
            if "tenant_access_token" in req.full_url:
                return _FakeResp({"code": 0, "tenant_access_token": "tok_example"})
            if method == "GET" and "/menu_tree" in req.full_url:
                return _FakeResp(
                    {
                        "code": 0,
                        "data": {
                            "menu_tree": {
                                "chat_menu_top_levels": [
                                    {"chat_menu_top_level_id": "top_old_1", "chat_menu_item": {"name": "3D打印管理"}},
                                    {"chat_menu_top_level_id": "top_other", "chat_menu_item": {"name": "其他菜单"}},
                                ]
                            }
                        },
                    }
                )
            return _FakeResp({"code": 0, "data": {"menu_tree": body_obj or {}}})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = sync_feishu_group_menu(cfg_oc, dry_run=False)
            self.assertTrue(res["synced"])
            self.assertEqual(res["deleted_top_level_ids"], ["top_old_1"])

        methods = [c[0] for c in calls]
        self.assertEqual(methods, ["POST", "GET", "DELETE", "POST"])
        self.assertEqual(calls[2][2], {"chat_menu_top_level_ids": ["top_old_1"]})
        self.assertEqual(len(calls[3][2]["menu_tree"]["chat_menu_top_levels"][0]["children"]), 5)

        cfg_file = self.tmp_dir / "config.cli-menu.json"
        cfg_file.write_text(json.dumps(cfg_oc, ensure_ascii=False), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = print_ops.main(["--config", str(cfg_file), "feishu", "sync-menu", "--base-url", "http://192.0.2.10:18792"])
        self.assertEqual(rc, 0)
        cli_out = json.loads(buf.getvalue())
        self.assertTrue(cli_out["dry_run"])
        self.assertEqual(cli_out["base_url"], "http://192.0.2.10:18792")

    def test_auth_gzip_etag_callback_and_remote_cli_forwarding(self) -> None:
        import gzip as _gzip

        auth_cfg = _make_test_config(
            self.tmp_dir,
            auth={
                "enabled": True,
                "passcode": "unit-pass-123",
                "api_token": "unit-tok-xyz",
                "session_secret": "unit-sec-abc",
                "session_ttl_seconds": 3600,
            },
        )
        web_dir = self.tmp_dir / "web_auth"
        web_dir.mkdir(parents=True, exist_ok=True)
        (web_dir / "index.html").write_text("<html><body>" + ("AuthHUD " * 120) + "</body></html>", encoding="utf-8")

        srv = create_server(auth_cfg, host="127.0.0.1", port=0, poll_interval=0.0, keepalive_interval=5.0, web_dir=web_dir)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            # 1. Static gzip + ETag 304
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            conn.request("GET", "/", headers={"Accept-Encoding": "gzip"})
            r1 = conn.getresponse()
            raw_gz = r1.read()
            self.assertEqual(r1.status, 200)
            self.assertEqual(r1.getheader("Content-Encoding"), "gzip")
            self.assertIn("AuthHUD", _gzip.decompress(raw_gz).decode("utf-8"))
            etag = r1.getheader("ETag")
            self.assertTrue(etag)
            conn.request("GET", "/", headers={"If-None-Match": etag})
            r2 = conn.getresponse()
            r2.read()
            self.assertEqual(r2.status, 304)

            # 2. Public health hides db_path when auth enabled and unauthenticated
            conn.request("GET", "/api/health")
            rh = conn.getresponse()
            health_obj = json.loads(rh.read().decode("utf-8"))
            self.assertEqual(rh.status, 200)
            self.assertNotIn("db_path", health_obj)

            # 3. Auth status & 401 on protected endpoints
            conn.request("GET", "/api/auth/status")
            ras = json.loads(conn.getresponse().read().decode("utf-8"))
            self.assertEqual(ras["data"], {"enabled": True, "authenticated": False})

            conn.request("GET", "/api/bootstrap")
            rb = conn.getresponse()
            self.assertEqual(rb.status, 401)
            self.assertTrue(json.loads(rb.read().decode("utf-8"))["auth_required"])

            conn.request("GET", "/api/stream")
            rs = conn.getresponse()
            rs.read()
            self.assertEqual(rs.status, 401)

            # 4. Bad passcode -> 401; valid passcode -> 200 + HttpOnly Secure cookie on HTTPS
            conn.request("POST", "/api/auth/login", body=json.dumps({"passcode": "wrong"}), headers={"Content-Type": "application/json"})
            rl_bad = conn.getresponse()
            rl_bad.read()
            self.assertEqual(rl_bad.status, 401)

            conn.request(
                "POST",
                "/api/auth/login",
                body=json.dumps({"passcode": "unit-pass-123"}),
                headers={"Content-Type": "application/json", "X-Forwarded-Proto": "https"},
            )
            rl_ok = conn.getresponse()
            rl_ok.read()
            self.assertEqual(rl_ok.status, 200)
            set_cookie = rl_ok.getheader("Set-Cookie") or ""
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("Secure", set_cookie)
            cookie_kv = set_cookie.split(";", 1)[0]

            # 5. Cookie accesses bootstrap (gzip) and SSE hello
            conn.request("GET", "/api/bootstrap", headers={"Cookie": cookie_kv, "Accept-Encoding": "gzip"})
            rb_ok = conn.getresponse()
            self.assertEqual(rb_ok.status, 200)
            self.assertEqual(rb_ok.getheader("Content-Encoding"), "gzip")
            boot_data = json.loads(_gzip.decompress(rb_ok.read()).decode("utf-8"))
            self.assertEqual(len(boot_data["data"]["printers"]), 3)

            sse_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            sse_conn.request("GET", "/api/stream", headers={"Cookie": cookie_kv})
            sse_resp = sse_conn.getresponse()
            self.assertEqual(sse_resp.status, 200)
            ev_line = sse_resp.readline().decode("utf-8").strip()
            self.assertEqual(ev_line, "event: hello")
            sse_conn.close()

            # 6. Remote CLI forwarding (GET /api/fleet, POST /api/jobs, POST /api/callback idempotency)
            rem_cfg_path = self.tmp_dir / "config.remote.json"
            rem_cfg_path.write_text(
                json.dumps(
                    {
                        "state_dir": str(self.tmp_dir / "unused_state"),
                        "remote_api_url": f"http://127.0.0.1:{port}",
                        "api_token": "unit-tok-xyz",
                        "group_chat_id": "oc_example_lab_group_01",
                    }
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = print_ops.main(["--config", str(rem_cfg_path), "fleet", "status"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(json.loads(buf.getvalue())["printers"]), 3)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = print_ops.main([
                    "--config", str(rem_cfg_path), "job", "create",
                    "--title", "Remote Job", "--printer-id", "P1S",
                    "--actor-feishu-id", "ou_example_mech_01",
                ])
            self.assertEqual(rc, 0)
            rem_job = json.loads(buf.getvalue())

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = print_ops.main([
                    "--config", str(rem_cfg_path), "callback", "handle",
                    "--action", "start_job", "--entity-id", rem_job["job_id"],
                    "--version", str(rem_job["version"]), "--idempotency-key", "rem-cb-1",
                    "--actor-feishu-id", "ou_example_mech_01",
                    "--conversation-id", "oc_example_lab_group_01",
                ])
            self.assertEqual(rc, 0)
            self.assertFalse(json.loads(buf.getvalue())["duplicate"])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = print_ops.main([
                    "--config", str(rem_cfg_path), "callback", "handle",
                    "--action", "start_job", "--entity-id", rem_job["job_id"],
                    "--version", str(rem_job["version"]), "--idempotency-key", "rem-cb-1",
                    "--actor-feishu-id", "ou_example_mech_01",
                    "--conversation-id", "oc_example_lab_group_01",
                ])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(buf.getvalue())["duplicate"])

            # 7. Logout clears cookie
            conn.request("POST", "/api/auth/logout", body="{}", headers={"Content-Type": "application/json"})
            rlo = conn.getresponse()
            rlo.read()
            self.assertEqual(rlo.status, 200)
            self.assertIn("Max-Age=0", rlo.getheader("Set-Cookie") or "")
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()
            srv.db.close()
            thread.join(timeout=2.0)

    def test_stale_telemetry_guard_vt_tray_and_sse_delta_head_etag(self) -> None:
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc).replace(microsecond=0)
        old_ts = (now - timedelta(days=2)).isoformat()
        now_iso = now.isoformat()
        later_iso = (now + timedelta(seconds=10)).isoformat()

        # 1. Collector MQTT wins over stale sentinel file snapshot
        acc = FleetTelemetryAccumulator(self.config)
        acc.observe_mqtt(
            "01P00A000000001",
            {"print": {"gcode_state": "FINISH", "bed_temper": 90.0, "nozzle_temper": 20.0}},
            ts=now_iso,
        )
        res = acc.observe_sentinel_status(
            {
                "available": True,
                "printer_id": "P1S",
                "source": "sentinel_core",
                "updated_at": old_ts,
                "print": {"gcode_state": "FINISH", "bed_temper": 17.5},
            }
        )
        self.assertIsNone(res)
        fleet_payload = acc.build_fleet_payload()
        self.assertEqual(fleet_payload["printers"]["P1S"]["print"]["bed_temper"], 90.0)

        # 2. DB rejects stale overwrite and deduplicates identical readings within 30s
        ingest_telemetry(
            self.db,
            {
                "available": True,
                "source": "bambu_fleet_collector",
                "updated_at": now_iso,
                "print": {
                    "gcode_state": "FINISH",
                    "nozzle_temper": 20.0,
                    "bed_temper": 90.0,
                    "mc_percent": 100,
                    "vt_tray": {
                        "id": "254",
                        "tag_uid": "0000000000000000",
                        "tray_type": "ABS",
                        "tray_sub_brands": "ABS",
                        "tray_color": "000000FF",
                        "remain": 0,
                    },
                },
            },
            printer_id="P1S",
        )
        p1s = self.db.get_printer("P1S")
        self.assertEqual(p1s["telemetry"]["bed_temp"], 90.0)
        self.assertEqual(len(p1s["ams_trays"]), 1)
        self.assertIsNone(p1s["ams_trays"][0]["remain_pct"])
        self.assertEqual(p1s["ams_trays"][0]["tray_sub_brands"], "")
        hist_len_1 = len(p1s["telemetry_history"])

        # Same reading 10s later -> updates ts in place, does not duplicate
        ingest_telemetry(
            self.db,
            {
                "available": True,
                "source": "bambu_fleet_collector",
                "updated_at": later_iso,
                "print": {
                    "gcode_state": "FINISH",
                    "nozzle_temper": 20.0,
                    "bed_temper": 90.0,
                    "mc_percent": 100,
                },
            },
            printer_id="P1S",
        )
        p1s_after_dup = self.db.get_printer("P1S")
        self.assertEqual(len(p1s_after_dup["telemetry_history"]), hist_len_1)
        self.assertEqual(p1s_after_dup["telemetry_history"][-1]["ts"], later_iso)

        # Stale reading from 2 days ago -> ignored completely
        ingest_telemetry(
            self.db,
            {
                "available": True,
                "source": "sentinel_core",
                "updated_at": old_ts,
                "print": {
                    "gcode_state": "FINISH",
                    "nozzle_temper": 17.2,
                    "bed_temper": 17.5,
                    "mc_percent": 100,
                },
            },
            printer_id="P1S",
        )
        p1s_after_stale = self.db.get_printer("P1S")
        self.assertEqual(p1s_after_stale["telemetry"]["bed_temp"], 90.0)
        self.assertEqual(len(p1s_after_stale["telemetry_history"]), hist_len_1)

        # 3. Real web/ ES modules serving, HEAD /, HEAD /api/health, bootstrap ETag 304, SSE delta payload
        real_web_dir = _TOOL_ROOT / "web"
        srv = create_server(self.config, host="127.0.0.1", port=0, poll_interval=0.0, keepalive_interval=5.0, web_dir=real_web_dir)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            conn.request("HEAD", "/")
            rh_root = conn.getresponse()
            self.assertEqual(rh_root.read(), b"")
            self.assertEqual(rh_root.status, 200)

            conn.request("HEAD", "/api/health")
            rh_api = conn.getresponse()
            self.assertEqual(rh_api.read(), b"")
            self.assertEqual(rh_api.status, 200)

            conn.request("GET", "/js/main.js")
            r_js = conn.getresponse()
            js_body = r_js.read().decode("utf-8")
            self.assertEqual(r_js.status, 200)
            self.assertIn("application/javascript", r_js.getheader("Content-Type") or "")
            self.assertIn("bootstrapApp", js_body)

            conn.request("GET", "/api/bootstrap")
            rb1 = conn.getresponse()
            b1_data = json.loads(rb1.read().decode("utf-8"))
            self.assertEqual(rb1.status, 200)
            boot_etag = rb1.getheader("ETag")
            self.assertTrue(boot_etag)
            self.assertIn("state_rev", b1_data["data"])

            conn.request("GET", "/api/bootstrap", headers={"If-None-Match": boot_etag})
            rb2 = conn.getresponse()
            rb2.read()
            self.assertEqual(rb2.status, 304)

            # SSE delta on telemetry ingest includes rev + printers
            sse_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            sse_conn.request("GET", "/api/stream")
            sse_resp = sse_conn.getresponse()
            self.assertEqual(sse_resp.status, 200)

            def read_ev() -> tuple[str, dict]:
                ev_name, ev_data = "", ""
                while True:
                    line = sse_resp.readline().decode("utf-8")
                    if not line:
                        break
                    s = line.rstrip("\r\n")
                    if not s:
                        if ev_name or ev_data:
                            return ev_name, json.loads(ev_data)
                        continue
                    if s.startswith("event:"):
                        ev_name = s.split(":", 1)[1].strip()
                    elif s.startswith("data:"):
                        ev_data = s.split(":", 1)[1].strip()
                raise AssertionError("SSE closed")

            self.assertEqual(read_ev()[0], "hello")
            conn.request(
                "POST",
                "/api/telemetry/ingest",
                body=json.dumps({
                    "printer_id": "A1",
                    "available": True,
                    "source": "bambu_fleet_collector",
                    "updated_at": (now + timedelta(seconds=20)).isoformat(),
                    "print": {"gcode_state": "RUNNING", "mc_percent": 42, "nozzle_temper": 230.0, "bed_temper": 65.0},
                }),
                headers={"Content-Type": "application/json", "X-LabMem-Actor": "ou_example_mech_01"},
            )
            ri = conn.getresponse()
            ri.read()
            self.assertEqual(ri.status, 200)

            ev_n, ev_d = read_ev()
            self.assertEqual(ev_n, "state_update")
            self.assertIsInstance(ev_d.get("rev"), int)
            self.assertIn("printers", ev_d)
            self.assertEqual(ev_d["printers"][0]["printer_id"], "A1")
            self.assertEqual(ev_d["printers"][0]["telemetry"]["progress_pct"], 42)
            sse_conn.close()
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()
            srv.db.close()
            thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()

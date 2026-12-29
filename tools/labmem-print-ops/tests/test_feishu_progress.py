"""Exercise fleet deltas and both Feishu views without contacting real devices."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collectors.bambu_bridge import FleetTelemetryAccumulator, atomic_write_json, discover_bound_device_ids
from feishu_live_card import build_card
from feishu_mobile import lists, printer_cells
from print_ops_lib.db import PrintOpsDB, load_config
from print_ops_lib.telemetry import ingest_telemetry


def text(cell):
    return "".join(run["text_run"]["content"] for run in cell)


class FeishuProgressTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "test.json"
        path.write_text(json.dumps({
            "state_dir": folder.name,
            "device_id_map": {"desk": "P1S", "bench": "A1"},
            "members": [{"feishu_id": "test", "roles": ["mech"], "active": True}],
        }), encoding="utf-8")
        cfg = load_config(path)
        self.assertCountEqual(discover_bound_device_ids(cfg), ["bench", "desk"])
        self.db = PrintOpsDB(cfg)
        self.addCleanup(self.db.close)
        self.acc = FleetTelemetryAccumulator(cfg)
        job = self.db.create_job(title="Jig", printer_id="A1", actor="test",
                                 plate_name="Jig_SLICED.gcode.3mf")
        self.db.transition_job_status(job["job_id"], "printing", actor="test")
        self.job_id = job["job_id"]
        self.db.create_job(title="Next", printer_id="A1", actor="test", plate_name="Next.3mf")
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def report(self, device="bench", **patch):
        self.acc.observe_mqtt(device, {"print": patch}, ts=self.now.isoformat())

    def views(self):
        ingest_telemetry(self.db, self.acc.build_fleet_payload())
        data = self.db.bootstrap_payload()
        cells = [text(cell) for cell in printer_cells(data["printers"], {}, self.now)]
        jobs = lists(data, {}, self.now)[1][0]
        card = json.dumps(build_card(data, {}, self.now), ensure_ascii=False)
        return cells, jobs, card

    def test_running_partial_updates_and_matching_finished_plate(self):
        self.report("desk", gcode_state="RUNNING", subtask_name="Harness", mc_percent=67)
        self.report(gcode_state="RUNNING", subtask_name="Jig", mc_percent=15,
                    layer_num=12, total_layer_num=106, mc_remaining_time=70)
        self.report(mc_percent=16, layer_num=13)
        cells, jobs, card = self.views()
        self.assertIn("67%", cells[5])
        self.assertIn("16%", cells[-1])
        self.assertIn("13/106 層", cells[-1])
        self.assertIn("剩餘 1 小時 10 分", cells[-1])
        self.assertIn("16% · 列印中", card)
        self.assertIn("16% · 列印中", jobs[0])
        self.report(gcode_state="FINISH", mc_percent=100, layer_num=106, mc_remaining_time=0)
        cells, jobs, card = self.views()
        self.assertIn("已完成", cells[-3])
        self.assertIn("106/106 層", cells[-1])
        self.assertNotIn("剩餘", cells[-1])
        self.assertNotIn("開工至今", cells[-1])
        self.assertIn("100% · 待驗收", jobs[0])
        self.assertIn("100% · 待驗收", card)
        self.assertIn("回報完工", card)
        self.assertIn("回報返工", card)
        self.assertIn("排隊中", jobs[1])
        self.assertNotIn("100%", jobs[1])
        job = self.db.get_job(self.job_id)
        self.assertEqual(job["status"], "printing")
        self.assertFalse(job["filament_deducted"])

    def test_another_printer_does_not_revalidate_stale_a1_progress(self):
        self.report(gcode_state="RUNNING", subtask_name="Jig", mc_percent=58)
        self.now += timedelta(seconds=181)
        self.acc.observe_mqtt("bench", {"system": {"command": "ping"}}, ts=self.now.isoformat())
        self.report("desk", gcode_state="RUNNING", subtask_name="Harness", mc_percent=74)
        cells, jobs, card = self.views()
        self.assertIn("74%", cells[5])
        self.assertIn("無即時資料", cells[-3])
        self.assertNotIn("58%", card)
        self.assertNotIn("58%", jobs[0])

    def test_different_live_plate_does_not_complete_registered_job(self):
        self.report(gcode_state="FINISH", subtask_name="Jig_2", mc_percent=100)
        cells, jobs, card = self.views()
        self.assertIn("Jig_2", cells[-2])
        self.assertIn("100%", cells[-1])
        self.assertNotIn("待驗收", jobs[0])
        self.assertNotIn("待驗收", card)

    def test_new_task_delta_does_not_reuse_old_progress(self):
        self.report(subtask_id="1", gcode_state="FINISH", subtask_name="Jig", mc_percent=100,
                    layer_num=106, total_layer_num=106, mc_remaining_time=0)
        self.report(subtask_id="2", gcode_state="RUNNING", subtask_name="Next")
        cells, jobs, card = self.views()
        self.assertIn("Next", cells[-2])
        self.assertIn("未回報進度", cells[-1])
        self.assertNotIn("100%", cells[-1])
        self.assertNotIn("106/106", card)
        self.assertNotIn("待驗收", jobs[0])
        self.report(mc_percent=2, layer_num=1, total_layer_num=24)
        cells, jobs, card = self.views()
        self.assertIn("2%", cells[-1])
        self.assertIn("1/24 層", cells[-1])
        self.assertNotIn("2%", jobs[0])

    def test_empty_subtask_uses_device_file_and_zero_is_a_real_update(self):
        self.report(gcode_state="RUNNING", subtask_name="", gcode_file="Jig.3mf", mc_percent=0)
        cells, jobs, card = self.views()
        self.assertEqual(cells[-2].splitlines()[0], "Jig.3mf")
        self.assertIn("0% · 列印中", jobs[0])
        self.assertIn("0% · 列印中", card)

    def test_cold_start_does_not_publish_idle_from_temperature_only(self):
        self.report(nozzle_temper=205.5)
        self.report("desk", gcode_state="RUNNING", mc_percent=70)
        self.assertEqual(set(self.acc.build_fleet_payload()["printers"]), {"P1S"})
        cells, jobs, card = self.views()
        self.assertEqual(self.db.get_printer("A1")["state"], "PRINTING")
        self.assertIn("無即時資料", cells[-3])
        self.report(gcode_state="RUNNING", subtask_name="Jig", mc_percent=7)
        cells, jobs, card = self.views()
        self.assertIn("7%", cells[-1])
        self.assertEqual(self.db.get_printer("A1")["telemetry"]["nozzle_temp"], 205.5)

    def test_windows_snapshot_can_retry_a_brief_reader_lock(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "snapshot.json"
            with patch("collectors.bambu_bridge.os.name", "nt"), \
                    patch("collectors.bambu_bridge.os.replace", side_effect=[PermissionError(), None]) as rename, \
                    patch("collectors.bambu_bridge.time.sleep") as delay:
                atomic_write_json(dest, {"printers": {}})
            self.assertEqual(rename.call_count, 2)
            delay.assert_called_once()


if __name__ == "__main__":
    unittest.main()

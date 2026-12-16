from __future__ import annotations

import argparse
import copy
import io
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# agx_cli resolves its home at import time. Prevent its mkdir/chmod/ACL
# initialization from touching the user's configuration directory.
with mock.patch.object(Path, "mkdir", side_effect=PermissionError("isolated test import")):
    import vertex_gateway as vg


LOCKED_PORT = 18080
FALLBACK_PORT = 18081


class GatewayPortLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = {
            "host": "127.0.0.1",
            "port": LOCKED_PORT,
            "locked_port": LOCKED_PORT,
            "project": "port-lock-test",
            "location": "global",
            "api_version": "v1beta1",
            "default_model": "",
            "default_effort": "",
            "transport": "",
            "feature_mode": "",
            "keys": [{"id": "test", "key": "test-key", "enabled": True}],
        }
        self.original_keys = copy.deepcopy(self.config["keys"])
        self.config_file = mock.Mock(spec=Path)
        self.env_file = mock.Mock(spec=Path)
        self.config_file.exists.return_value = True
        self.env_file.exists.return_value = True
        self.writes = {}
        self.patch(vg, "load_gateway_config", side_effect=lambda: copy.deepcopy(self.config))
        self.patch(vg, "_gw_config_file", return_value=self.config_file)
        self.patch(vg, "_gw_env_file", return_value=self.env_file)
        self.user_config = self.patch(vg.ga, "_load_user_cfg", return_value={})
        self.writer = self.patch(vg.ga, "write_secret_file", side_effect=self.capture_write)
        self.patch(vg, "_new_key_record", side_effect=AssertionError("unexpected key rotation"))
        self.patch(vg.ga, "load_state", side_effect=AssertionError("unexpected session read"))
        self.patch(vg.ga, "load_cookie", side_effect=AssertionError("unexpected cookie read"))
        self.patch(vg.ga, "_try_auto_refresh_session", side_effect=AssertionError("unexpected login"))
        self.patch(vg.socket, "socket", side_effect=AssertionError("unexpected real socket"))
        self.patch(vg.subprocess, "Popen", side_effect=AssertionError("unexpected process launch"))
        self.probe = self.patch(vg, "probe_gateway_health", return_value=None)
        self.bindable = self.patch(vg, "_is_tcp_port_bindable", return_value=False)
        self.pick_port = self.patch(vg, "pick_free_gateway_port", return_value=FALLBACK_PORT)
        self.store = self.patch(vg, "_LiveRuntimeStore")
        self.server = mock.Mock(
            stats_lock=threading.Lock(), total_requests=0, active_requests=0,
            error_requests=0, recent_logs=[],
        )
        self.server_factory = self.patch(vg, "VertexThreadingHTTPServer", side_effect=self.make_server)
        self.thread_factory = self.patch(vg.threading, "Thread")
        self.thread_factory.return_value.is_alive.return_value = True

    def patch(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def capture_write(self, path, content) -> None:
        self.writes[path] = content
        if path is self.config_file:
            self.config = json.loads(content)

    def make_server(self, address, *args, **kwargs):
        self.server.server_port = address[1]
        return self.server

    def cli_args(self, *, port=None, daemon=False) -> argparse.Namespace:
        return argparse.Namespace(
            port=port, daemon=daemon, host=None, project=None, location=None,
            model=None, effort=None, mode=None, feature_mode=None,
            key_style="vertex", key=None, timeout=30, allow_unauth=False,
            show_secrets=False,
        )

    def prepare_cli(self) -> None:
        palette = mock.Mock()
        for name in ("error", "warn", "header", "meta", "ok"):
            getattr(palette, name).side_effect = lambda text: text
        self.patch(vg.ga, "get_palette", return_value=palette)
        self.patch(vg, "_format_gateway_card_text", return_value="test gateway")
        self.patch(vg.signal, "signal")
        self.patch(vg.threading, "Event").return_value.wait.side_effect = KeyboardInterrupt
        self.patch(sys, "stdout", new=io.StringIO())
        self.patch(sys, "stderr", new=io.StringIO())

    def assert_bound_to_lock(self) -> None:
        self.server_factory.assert_called_once()
        self.assertEqual(self.server_factory.call_args.args[0], ("127.0.0.1", LOCKED_PORT))
        self.pick_port.assert_not_called()

    def test_ensure_rejects_other_explicit_ports_without_writing(self) -> None:
        for lock in (LOCKED_PORT, str(LOCKED_PORT)):
            self.config["locked_port"] = lock
            for port in (0, -1, 1, FALLBACK_PORT, 65535, 65536, "18081"):
                with self.subTest(lock=lock, port=port):
                    before = copy.deepcopy(self.config)
                    with self.assertRaisesRegex(ValueError, "locked to 18080"):
                        vg.ensure_gateway_config(port=port)
                    self.assertEqual(self.config, before)
        self.writer.assert_not_called()
        self.user_config.assert_not_called()

    def test_ensure_accepts_matching_explicit_port_without_rewrite(self) -> None:
        for lock in (LOCKED_PORT, str(LOCKED_PORT)):
            for port in (None, LOCKED_PORT, str(LOCKED_PORT)):
                with self.subTest(lock=lock, port=port):
                    self.config["locked_port"] = lock
                    cfg, created, key = vg.ensure_gateway_config(port=port)
                    self.assertEqual(cfg["port"], LOCKED_PORT)
                    self.assertFalse(created)
                    self.assertEqual(key, "")
        self.writer.assert_not_called()

    def test_ensure_repairs_drift_and_regenerates_env_at_18080(self) -> None:
        for lock in (LOCKED_PORT, str(LOCKED_PORT)):
            for old_port in (FALLBACK_PORT, 0, None, "18081", "18080", "missing"):
                with self.subTest(lock=lock, old_port=old_port):
                    self.config["locked_port"] = lock
                    self.config["port"] = old_port
                    if old_port == "missing":
                        del self.config["port"]
                    self.user_config.return_value = {"gateway": {"port": 18099}}
                    self.writes.clear()
                    self.writer.reset_mock()
                    cfg, created, key = vg.ensure_gateway_config()
                    saved = json.loads(self.writes[self.config_file])
                    self.assertEqual(saved["port"], LOCKED_PORT)
                    self.assertEqual(saved["locked_port"], lock)
                    self.assertEqual(saved["keys"], self.original_keys)
                    self.assertEqual(cfg, saved)
                    self.assertFalse(created)
                    self.assertEqual(key, "")
                    self.assertIn("http://127.0.0.1:18080/v1", self.writes[self.env_file])
                    self.assertNotIn(":18081", self.writes[self.env_file])
                    self.assertNotIn(":18099", self.writes[self.env_file])
                    self.writer.assert_has_calls([mock.call(self.config_file, mock.ANY),
                                                 mock.call(self.env_file, mock.ANY)])
                    self.writer.reset_mock()
                    vg.ensure_gateway_config()
                    self.writer.assert_not_called()

    def test_ensure_explicit_matching_port_repairs_drift(self) -> None:
        self.config["port"] = FALLBACK_PORT
        cfg, _, _ = vg.ensure_gateway_config(port=LOCKED_PORT)
        self.assertEqual(cfg["port"], LOCKED_PORT)
        self.assertEqual(json.loads(self.writes[self.config_file])["port"], LOCKED_PORT)

    def test_controller_binds_locked_port_even_when_zero_requested(self) -> None:
        for lock in (LOCKED_PORT, str(LOCKED_PORT)):
            for port in (None, LOCKED_PORT, 0):
                with self.subTest(lock=lock, port=port):
                    self.config.update(locked_port=lock, port=FALLBACK_PORT)
                    self.server_factory.reset_mock()
                    controller = vg.VertexGatewayController()
                    try:
                        snapshot = controller.start(port=port)
                        self.assert_bound_to_lock()
                        self.assertEqual(controller.bound_port, LOCKED_PORT)
                        self.assertEqual(snapshot["urls"]["base_url"], "http://127.0.0.1:18080")
                        self.assertEqual(snapshot["config"]["port"], LOCKED_PORT)
                    finally:
                        controller.stop()
        self.probe.assert_not_called()
        self.bindable.assert_not_called()

    def test_controller_rejects_conflicting_explicit_port_before_start(self) -> None:
        with self.assertRaisesRegex(ValueError, "locked to 18080"):
            vg.VertexGatewayController().start(port=FALLBACK_PORT)
        self.server_factory.assert_not_called()
        self.thread_factory.assert_not_called()
        self.writer.assert_not_called()
        self.pick_port.assert_not_called()

    def test_controller_busy_locked_port_raises_without_fallback(self) -> None:
        self.server_factory.side_effect = OSError("address already in use")
        controller = vg.VertexGatewayController()
        with self.assertRaisesRegex(OSError, "address already in use"):
            controller.start()
        self.assert_bound_to_lock()
        self.assertFalse(controller.is_running)
        self.thread_factory.assert_not_called()
        self.writer.assert_not_called()

    def test_cli_foreground_binds_lock_for_default_matching_and_zero_ports(self) -> None:
        self.prepare_cli()
        for lock in (LOCKED_PORT, str(LOCKED_PORT)):
            for port in (None, LOCKED_PORT, 0):
                with self.subTest(lock=lock, port=port):
                    self.config.update(locked_port=lock, port=FALLBACK_PORT)
                    self.server_factory.reset_mock()
                    self.assertEqual(vg._cmd_gw_start(self.cli_args(port=port)), 0)
                    self.assert_bound_to_lock()
                    self.assertEqual(self.config["port"], LOCKED_PORT)
        self.probe.assert_not_called()
        self.bindable.assert_not_called()

    def test_cli_busy_locked_port_fails_without_fallback(self) -> None:
        self.prepare_cli()
        self.server_factory.side_effect = OSError("address already in use")
        self.assertEqual(vg._cmd_gw_start(self.cli_args()), 1)
        self.assert_bound_to_lock()
        self.thread_factory.assert_not_called()
        self.assertEqual(json.loads(self.writes[self.config_file])["port"], LOCKED_PORT)
        self.assertEqual(self.config["keys"], self.original_keys)

    def test_cli_rejects_conflicting_explicit_port_before_start(self) -> None:
        self.prepare_cli()
        for daemon in (False, True):
            with self.subTest(daemon=daemon):
                with self.assertRaisesRegex(ValueError, "locked to 18080"):
                    vg._cmd_gw_start(self.cli_args(port=FALLBACK_PORT, daemon=daemon))
        self.server_factory.assert_not_called()
        self.writer.assert_not_called()
        self.pick_port.assert_not_called()

    def test_cli_daemon_passes_locked_port_to_child_without_fallback(self) -> None:
        self.prepare_cli()
        self.config["port"] = FALLBACK_PORT
        self.patch(vg, "_read_pid_file", return_value=None)
        self.patch(vg.ga, "get_self_entrypoint_path", return_value=Path("test-agx.py"))
        self.patch(vg, "_gw_log_file", return_value=mock.Mock(spec=Path))
        pid_file = mock.sentinel.pid_file
        self.patch(vg, "_gw_pid_file", return_value=pid_file)
        self.patch(vg.os, "open", return_value=123)
        self.patch(vg.os, "chmod")
        self.patch(vg.os, "fdopen", return_value=mock.MagicMock())
        process = mock.Mock(pid=12345)
        process.poll.return_value = None
        self.patch(vg.subprocess, "Popen", return_value=process)
        self.probe.return_value = {"service": "agx-vertex-gateway"}
        self.assertEqual(vg._cmd_gw_start(self.cli_args(daemon=True)), 0)
        child_args = vg.subprocess.Popen.call_args.args[0]
        self.assertEqual(child_args[child_args.index("--port") + 1], str(LOCKED_PORT))
        self.assertEqual(self.config["port"], LOCKED_PORT)
        self.assertEqual(self.writes[pid_file], "12345\n")
        self.pick_port.assert_not_called()
        self.bindable.assert_not_called()
        self.server_factory.assert_not_called()

    def test_unlocked_controller_still_selects_and_saves_fallback(self) -> None:
        del self.config["locked_port"]
        controller = vg.VertexGatewayController()
        try:
            controller.start()
            self.pick_port.assert_called_once_with("127.0.0.1", LOCKED_PORT)
            self.assertEqual(self.server_factory.call_args.args[0][1], FALLBACK_PORT)
            self.assertEqual(self.config["port"], FALLBACK_PORT)
        finally:
            controller.stop()

    def test_unlocked_cli_still_selects_and_saves_fallback(self) -> None:
        self.prepare_cli()
        del self.config["locked_port"]
        self.assertEqual(vg._cmd_gw_start(self.cli_args()), 0)
        self.pick_port.assert_called_once_with("127.0.0.1", LOCKED_PORT)
        self.assertEqual(self.server_factory.call_args.args[0][1], FALLBACK_PORT)
        self.assertEqual(self.config["port"], FALLBACK_PORT)


if __name__ == "__main__":
    unittest.main()

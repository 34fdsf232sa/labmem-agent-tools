from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'windows_autostart.py'


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='agx-supervisor-test-')
        self.addCleanup(directory.cleanup)
        spec = importlib.util.spec_from_file_location('windows_autostart_test', SCRIPT)
        self.module = importlib.util.module_from_spec(spec)
        # Isolate import-time config/log setup from the user's installed service.
        with (
            mock.patch.object(Path, 'home', return_value=Path(directory.name)),
            mock.patch('logging.basicConfig'),
            mock.patch('urllib.request.build_opener'),
            mock.patch.dict(sys.modules, {'msvcrt': mock.Mock()}),
        ):
            spec.loader.exec_module(self.module)
        self.module.logging = mock.Mock()
        self.clock = 0.0
        self.start_patch('time.monotonic', side_effect=lambda: self.clock)
        self.probe = self.module.healthy
        self.health = self.start_patch('healthy', return_value=False)
        self.children = []
        self.popen = self.start_patch('subprocess.Popen', side_effect=self.make_child)
        self.start_patch('subprocess.CREATE_NO_WINDOW', 0x08000000, create=True)
        self.supervisor = self.module.Supervisor()

    def start_patch(self, target, *args, **kwargs):
        # Resolve against the isolated module without registering a global import.
        parts = target.split('.')
        owner = self.module
        for part in parts[:-1]:
            owner = getattr(owner, part)
        patch = mock.patch.object(owner, parts[-1], *args, **kwargs)
        result = patch.start()
        self.addCleanup(patch.stop)
        return result

    def make_child(self, *args, **kwargs):
        child = mock.Mock(pid=1000 + len(self.children), returncode=None)
        child.poll.return_value = None
        self.children.append(child)
        return child

    def tick(self, at, healthy=False):
        self.clock = at
        self.health.return_value = healthy
        self.supervisor.tick()

    def exit_child(self, code=1):
        child = self.supervisor.child
        child.returncode = code
        child.poll.return_value = code
        return child

    def test_launch_owns_foreground_child_on_fixed_port(self):
        self.tick(0)
        command = self.popen.call_args.args[0]
        self.assertEqual(command, [
            str(self.module.PYTHON), '-X', 'utf8', str(self.module.ARCHIVE),
            'gateway', 'start', '--host', '127.0.0.1', '--port', '18080',
            '--timeout', '600', '--feature-mode', 'auto',
        ])
        options = self.popen.call_args.kwargs
        self.assertEqual(options['stdin'], subprocess.DEVNULL)
        self.assertIs(options['stdout'], options['stderr'])
        self.assertEqual(options['creationflags'], 0x08000000)
        self.assertIs(self.supervisor.child, self.children[0])
        self.assertEqual((self.module.CONFIG / 'gateway.pid').read_text(), '1000')

    def test_child_exit_automatically_restarts_after_deadline(self):
        for code in (0, 1):
            with self.subTest(exit_code=code):
                self.supervisor = self.module.Supervisor()
                self.popen.reset_mock()
                self.tick(0)
                exited = self.exit_child(code)
                self.tick(9)
                self.assertIsNone(self.supervisor.child)
                self.assertEqual(self.popen.call_count, 1)
                self.tick(10)
                self.assertEqual(self.popen.call_count, 2)
                self.assertIsNot(self.supervisor.child, exited)
                exited.terminate.assert_not_called()
                exited.kill.assert_not_called()

    def test_three_consecutive_failed_probes_restart_owned_child(self):
        self.tick(0)
        child = self.supervisor.child
        self.tick(10)
        self.tick(20)
        child.terminate.assert_not_called()
        self.assertEqual(self.popen.call_count, 1)
        self.tick(30)
        child.terminate.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=5)
        child.kill.assert_not_called()
        self.assertEqual(self.popen.call_count, 2)
        self.assertIsNot(self.supervisor.child, child)
        self.assertEqual(self.supervisor.failures, 0)

    def test_unresponsive_child_is_killed_and_reaped_before_replacement(self):
        self.tick(0)
        child = self.supervisor.child
        child.wait.side_effect = [subprocess.TimeoutExpired('gateway', 5), 0]
        calls = mock.Mock()
        calls.attach_mock(child, 'child')
        calls.attach_mock(self.popen, 'spawn')
        self.tick(10)
        self.tick(20)
        self.tick(30)
        self.assertEqual(calls.mock_calls[:7], [
            mock.call.child.poll(), mock.call.child.poll(), mock.call.child.poll(),
            mock.call.child.terminate(), mock.call.child.wait(timeout=5),
            mock.call.child.kill(), mock.call.child.wait(timeout=5),
        ])
        self.assertEqual(calls.mock_calls[7][0], 'spawn')

    def test_failed_reap_preserves_child_handle_and_prevents_duplicate(self):
        self.tick(0)
        child = self.supervisor.child
        child.wait.side_effect = subprocess.TimeoutExpired('gateway', 5)
        self.tick(10)
        self.tick(20)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.tick(30)
        self.assertIs(self.supervisor.child, child)
        self.assertEqual(self.popen.call_count, 1)

    def test_healthy_gateway_without_owned_child_does_not_spawn(self):
        for at in (0, 10, 20, 100):
            self.tick(at, healthy=True)
        self.popen.assert_not_called()
        self.assertIsNone(self.supervisor.child)
        self.assertEqual(self.supervisor.failures, 0)

    def test_healthy_child_stays_owned_without_duplicates(self):
        self.tick(0)
        child = self.supervisor.child
        for at in (10, 20, 30, 100):
            self.tick(at, healthy=True)
        self.assertEqual(self.popen.call_count, 1)
        self.assertIs(self.supervisor.child, child)
        child.terminate.assert_not_called()
        child.kill.assert_not_called()

    def test_successful_probe_resets_consecutive_failure_count(self):
        self.tick(0)
        child = self.supervisor.child
        self.tick(10)
        self.tick(20)
        self.tick(30, healthy=True)
        self.tick(40)
        self.tick(50)
        child.terminate.assert_not_called()
        self.tick(60)
        child.terminate.assert_called_once_with()
        self.assertEqual(self.popen.call_count, 2)

    def test_repeated_exits_back_off_exponentially_and_cap_at_sixty(self):
        self.tick(0)
        for deadline, delay in ((10, 20), (30, 40), (70, 60), (130, 60), (190, 60)):
            with self.subTest(deadline=deadline):
                self.exit_child()
                starts = self.popen.call_count
                self.tick(deadline - 1)
                self.assertEqual(self.popen.call_count, starts)
                self.tick(deadline)
                self.assertEqual(self.popen.call_count, starts + 1)
                self.assertEqual(self.supervisor.next_start, deadline + delay)

    def test_healthy_probe_resets_backoff_for_next_restart(self):
        self.tick(0)
        self.exit_child()
        self.tick(10)
        self.assertEqual(self.supervisor.backoff, 40)
        self.tick(20, healthy=True)
        self.assertEqual(self.supervisor.backoff, 10)
        self.exit_child()
        self.tick(30)
        self.assertEqual(self.supervisor.next_start, 40)
        self.assertEqual(self.supervisor.backoff, 20)

    def test_spawn_errors_also_obey_exponential_backoff(self):
        self.popen.side_effect = OSError('process creation failed')
        for at, deadline in ((0, 10), (10, 30), (30, 70), (70, 130), (130, 190)):
            with self.subTest(at=at):
                with self.assertRaises(OSError):
                    self.tick(at)
                self.assertIsNone(self.supervisor.child)
                attempts = self.popen.call_count
                self.tick(deadline - 1)
                self.assertEqual(self.popen.call_count, attempts)
                self.assertEqual(self.supervisor.next_start, deadline)
        self.popen.side_effect = self.make_child
        self.tick(190)
        self.assertIs(self.supervisor.child, self.children[0])

    def test_health_probe_checks_status_identity_and_fixed_endpoint(self):
        for status, service, expected in (
            (200, 'agx-vertex-gateway', True),
            (503, 'agx-vertex-gateway', False),
            (200, 'other-service', False),
            (200, None, False),
        ):
            with self.subTest(status=status, service=service):
                response = io.BytesIO(json.dumps({'service': service}).encode())
                response.status = status
                self.module.OPENER.open.return_value = response
                self.assertIs(self.probe(), expected)
                self.module.OPENER.open.assert_called_with(
                    'http://127.0.0.1:18080/healthz', timeout=3,
                )

    def test_probe_network_errors_and_invalid_json_are_unhealthy(self):
        self.module.OPENER.open.side_effect = OSError('connection refused')
        self.assertFalse(self.probe())
        self.module.OPENER.open.side_effect = None
        for payload in (b'not json', b'[]', b'null'):
            with self.subTest(payload=payload):
                response = io.BytesIO(payload)
                response.status = 200
                self.module.OPENER.open.return_value = response
                self.assertFalse(self.probe())


if __name__ == '__main__':
    unittest.main()

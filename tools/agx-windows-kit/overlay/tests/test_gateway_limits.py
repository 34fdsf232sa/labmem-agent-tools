from __future__ import annotations

import concurrent.futures
import http.client
import json
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import agx_cli as ga
import vertex_gateway as vg


class GatewayAdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = mock.Mock(return_value=100.0)
        self.admission = vg.GatewayAdmission(clock=self.clock)

    def test_defaults_allow_four_active_generations_and_reuse_released_slot(self) -> None:
        self.assertEqual(self.admission.snapshot(), {
            "maxConcurrency": 4, "rpm": 12, "activeGenerations": 0,
        })
        for _ in range(4):
            self.assertEqual(self.admission.acquire(), ("", 0))
        for _ in range(3):
            self.assertEqual(self.admission.acquire(), ("concurrency", 5))
        self.assertEqual(self.admission.snapshot()["activeGenerations"], 4)
        self.assertEqual(len(self.admission.starts), 4)

        self.admission.release()
        self.assertEqual(self.admission.acquire(), ("", 0))
        self.assertEqual(self.admission.snapshot()["activeGenerations"], 4)
        self.assertEqual(len(self.admission.starts), 5)

    def test_simultaneous_acquires_admit_exactly_four(self) -> None:
        barrier = threading.Barrier(20)
        release = threading.Event()
        condition = threading.Condition()
        results = []

        def contender() -> None:
            barrier.wait(timeout=5)
            result = self.admission.acquire()
            with condition:
                results.append(result)
                condition.notify_all()
            if result == ("", 0):
                try:
                    if not release.wait(10):
                        raise AssertionError("admitted contender was never released")
                finally:
                    self.admission.release()

        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(contender) for _ in range(20)]
            try:
                with condition:
                    self.assertTrue(condition.wait_for(lambda: len(results) == 20, timeout=5))
                self.assertEqual(results.count(("", 0)), 4)
                self.assertEqual(results.count(("concurrency", 5)), 16)
                self.assertEqual(self.admission.snapshot()["activeGenerations"], 4)
                self.assertEqual(len(self.admission.starts), 4)
            finally:
                release.set()
            for future in futures:
                future.result(timeout=5)
        self.assertEqual(self.admission.snapshot()["activeGenerations"], 0)

    def test_release_keeps_rpm_history_and_thirteenth_start_is_rejected(self) -> None:
        for _ in range(12):
            self.assertEqual(self.admission.acquire(), ("", 0))
            self.admission.release()
        for _ in range(3):
            self.assertEqual(self.admission.acquire(), ("rpm", 60))
        self.assertEqual(self.admission.snapshot()["activeGenerations"], 0)
        self.assertEqual(len(self.admission.starts), 12)

    def test_sliding_window_expires_each_start_at_exactly_sixty_seconds(self) -> None:
        for timestamp in range(100, 112):
            self.clock.return_value = float(timestamp)
            self.assertEqual(self.admission.acquire(), ("", 0))
            self.admission.release()

        # A wall-clock minute boundary does not reset a sliding window.
        self.clock.return_value = 120.0
        self.assertEqual(self.admission.acquire(), ("rpm", 40))
        self.clock.return_value = 159.01
        self.assertEqual(self.admission.acquire(), ("rpm", 1))
        self.clock.return_value = 160.0
        self.assertEqual(self.admission.acquire(), ("", 0))
        self.admission.release()
        self.assertEqual(self.admission.acquire(), ("rpm", 1))

        self.clock.return_value = 165.0
        for _ in range(5):
            self.assertEqual(self.admission.acquire(), ("", 0))
            self.admission.release()
        self.assertEqual(self.admission.acquire(), ("rpm", 1))
        self.clock.return_value = 171.0
        for _ in range(6):
            self.assertEqual(self.admission.acquire(), ("", 0))
            self.admission.release()
        self.assertEqual(self.admission.acquire(), ("rpm", 49))

    def test_expiring_rpm_history_does_not_release_active_slots(self) -> None:
        for _ in range(4):
            self.assertEqual(self.admission.acquire(), ("", 0))
        self.clock.return_value = 160.0
        self.assertEqual(self.admission.acquire(), ("concurrency", 5))
        self.assertEqual(self.admission.snapshot()["activeGenerations"], 4)
        self.admission.release()
        self.assertEqual(self.admission.acquire(), ("", 0))


class GatewayRequestBodyTimeoutTests(unittest.TestCase):
    def _handler(self, previous_timeout: float | None, headers: dict, raw: bytes):
        reader_socket, writer_socket = socket.socketpair()
        self.addCleanup(writer_socket.close)
        self.addCleanup(reader_socket.close)
        reader_socket.settimeout(previous_timeout)
        handler = object.__new__(vg.VertexGatewayRequestHandler)
        handler.connection = mock.Mock(spec=socket.socket, wraps=reader_socket)
        handler.rfile = reader_socket.makefile("rb")
        self.addCleanup(handler.rfile.close)
        handler.headers = headers
        handler.close_connection = False
        handler._body_consumed = False
        if raw:
            writer_socket.sendall(raw)
        return handler, reader_socket

    def test_body_reader_applies_thirty_seconds_and_restores_previous_timeout(self) -> None:
        body = b'{"message": "hello"}'
        encodings = (
            ({"Content-Length": str(len(body))}, body),
            ({"Transfer-Encoding": "chunked"},
             f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"),
        )
        for previous_timeout in (None, 7.5):
            for headers, raw in encodings:
                with self.subTest(previous_timeout=previous_timeout, headers=headers):
                    handler, reader_socket = self._handler(previous_timeout, headers, raw)
                    original_reader = handler._read_json_body_with_timeout

                    def read_with_timeout():
                        self.assertEqual(reader_socket.gettimeout(), 30)
                        return original_reader()

                    with mock.patch.object(
                        handler, "_read_json_body_with_timeout", side_effect=read_with_timeout,
                    ) as reader:
                        self.assertEqual(handler._read_json_body(), {"message": "hello"})
                    reader.assert_called_once_with()
                    self.assertEqual(handler.connection.settimeout.call_args_list, [
                        mock.call(30), mock.call(previous_timeout),
                    ])
                    self.assertEqual(reader_socket.gettimeout(), previous_timeout)
                    self.assertTrue(handler._body_consumed)
                    self.assertFalse(handler.close_connection)

    def test_invalid_json_preserves_400_and_restores_previous_timeout(self) -> None:
        for previous_timeout in (None, 7.5):
            with self.subTest(previous_timeout=previous_timeout):
                handler, reader_socket = self._handler(
                    previous_timeout, {"Content-Length": "1"}, b"{",
                )
                with self.assertRaises(vg.VertexApiError) as raised:
                    handler._read_json_body()
                self.assertEqual(raised.exception.http_code, 400)
                self.assertEqual(raised.exception.rpc_status, "INVALID_ARGUMENT")
                self.assertEqual(handler.connection.settimeout.call_args_list, [
                    mock.call(30), mock.call(previous_timeout),
                ])
                self.assertEqual(reader_socket.gettimeout(), previous_timeout)
                self.assertFalse(handler.close_connection)

    def test_incomplete_body_times_out_as_408_and_restores_previous_timeout(self) -> None:
        incomplete_bodies = (
            ({"Content-Length": "20"}, b"{"),
            ({"Transfer-Encoding": "chunked"}, b""),
            ({"Transfer-Encoding": "chunked"}, b"10\r\n{"),
        )
        for previous_timeout in (None, 7.5):
            for headers, raw in incomplete_bodies:
                with self.subTest(previous_timeout=previous_timeout, headers=headers, raw=raw):
                    handler, reader_socket = self._handler(previous_timeout, headers, raw)

                    def bounded_timeout(timeout):
                        reader_socket.settimeout(0.02 if timeout == 30 else timeout)

                    handler.connection.settimeout.side_effect = bounded_timeout
                    with self.assertRaises(vg.VertexApiError) as raised:
                        handler._read_json_body()
                    self.assertEqual(raised.exception.http_code, 408)
                    self.assertEqual(raised.exception.rpc_status, "DEADLINE_EXCEEDED")
                    self.assertEqual(raised.exception.message, "Request body read timed out.")
                    self.assertIsInstance(raised.exception.__cause__, TimeoutError)
                    self.assertTrue(handler.close_connection)
                    self.assertFalse(handler._body_consumed)
                    self.assertEqual(handler.connection.settimeout.call_args_list, [
                        mock.call(30), mock.call(previous_timeout),
                    ])
                    self.assertEqual(reader_socket.gettimeout(), previous_timeout)


class GatewayDispatchLimitTests(unittest.TestCase):
    ROUTES = (
        ("/v1/chat/completions", {
            "model": "gemini-4-neon",
            "messages": [{"role": "user", "content": "Say hello."}],
        }, "_handle_openai_chat_completions"),
        ("/v1/responses", {
            "model": "gemini-4-neon", "input": "Say hello.",
        }, "_handle_openai_responses"),
        ("/v1/messages", {
            "model": "gemini-4-neon", "max_tokens": 16,
            "messages": [{"role": "user", "content": "Say hello."}],
        }, "_handle_anthropic_messages"),
        ("/v1beta/models/gemini-4-neon:generateContent", {
            "contents": [{"role": "user", "parts": [{"text": "Say hello."}]}],
        }, "_handle_generate_content"),
        ("/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse", {
            "contents": [{"role": "user", "parts": [{"text": "Say hello."}]}],
        }, "_handle_stream_generate_content"),
    )

    def setUp(self) -> None:
        config = {
            "keys": [
                {"id": "one", "key": "test-key-one", "enabled": True},
                {"id": "two", "key": "test-key-two", "enabled": True},
            ],
        }
        self.store = mock.Mock(spec=["get_config", "get_auth_and_state"])
        self.store.get_config.return_value = config
        self.store.get_auth_and_state.side_effect = lambda: (
            "SID=mock", {"logged_in": True, "available_models": []},
        )
        patch = mock.patch.object(ga, "stream_gemini_turn", side_effect=self._google_turn)
        self.upstream = patch.start()
        self.addCleanup(patch.stop)
        # Catch accidental session persistence or a real transport call.
        for name in ("save_state", "write_secret_file", "run_curl_request"):
            patch = mock.patch.object(ga, name, side_effect=AssertionError(f"unexpected {name}"))
            patch.start()
            self.addCleanup(patch.stop)

        self.finished = threading.Condition()
        self.server = vg.VertexThreadingHTTPServer(
            ("127.0.0.1", 0), self.store, on_log=self._request_finished,
        )
        self.addCleanup(self.server.server_close)
        self.clock = mock.Mock(return_value=100.0)
        self.server.admission.clock = self.clock
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True,
        )
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def _request_finished(self, entry: dict) -> None:
        with self.finished:
            self.finished.notify_all()

    def _wait_for_active(self, count: int) -> None:
        with self.finished:
            self.assertTrue(self.finished.wait_for(
                lambda: self.server.admission.snapshot()["activeGenerations"] == count,
                timeout=5,
            ), f"active generations did not reach {count}")

    @staticmethod
    def _google_turn(*args, **kwargs) -> dict:
        summary = {
            "text": "Hello from mocked Google.", "thoughts": [],
            "responseId": "mock-response", "phases": ["COMPLETED"],
        }
        on_frame = kwargs.get("on_frame")
        if on_frame is not None:
            on_frame(summary, {})
        return {"ok": True, "http_status": "200", "summary": summary}

    def _request(self, path: str, body: dict | None = None, *,
                 key: str = "test-key-one", timeout: float = 5) -> tuple[int, dict, str]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=timeout)
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            connection.request(
                "POST" if body is not None else "GET", path,
                body=json.dumps(body) if body is not None else None, headers=headers,
            )
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode("utf-8")
        finally:
            connection.close()

    def _assert_limited(self, response: tuple[int, dict, str], reason: str, retry: int) -> None:
        status, headers, raw = response
        self.assertEqual(status, 429, raw)
        self.assertEqual(headers.get("Retry-After"), str(retry))
        error = json.loads(raw)["error"]
        self.assertIn(f"AGX {reason} limit reached", error["message"])
        self.assertEqual(headers.get("Connection"), "close")

    def test_close_during_silent_upstream_cancels_and_releases_slot(self) -> None:
        for stream in (True, False):
            with self.subTest(stream=stream):
                entered = threading.Event()
                cancelled = threading.Event()

                def silent(*args, cancel_event, **kwargs):
                    entered.set()
                    if cancel_event.wait(4):
                        cancelled.set()
                    return {"ok": False, "cancelled": True, "summary": {}}

                self.upstream.side_effect = silent
                client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
                path, body, _ = self.ROUTES[0]
                try:
                    client.request("POST", path, json.dumps(dict(body, stream=stream)),
                                   {"Authorization": "Bearer test-key-one"})
                    self.assertTrue(entered.wait(2))
                    self.assertFalse(cancelled.wait(0.3))
                finally:
                    client.close()
                self.assertTrue(cancelled.wait(2))
                self._wait_for_active(0)
                self.assertEqual(self.server.recent_logs[-1]["status"], 499)

    def test_dispatch_rpm_is_shared_across_protocols_and_keys(self) -> None:
        for index in range(12):
            path, body, _ = self.ROUTES[index % len(self.ROUTES)]
            key = "test-key-one" if index % 2 else "test-key-two"
            status, _, raw = self._request(path, body, key=key)
            self.assertEqual(status, 200, raw)
            self.assertIn("Hello from mocked Google.", raw)
            self._wait_for_active(0)
        self.assertEqual(self.upstream.call_count, 12)
        auth_calls = self.store.get_auth_and_state.call_count
        for path, body, _ in self.ROUTES:
            with self.subTest(path=path):
                self._assert_limited(self._request(path, body), "rpm", 60)
        self.assertEqual(self.upstream.call_count, 12)
        self.assertEqual(self.store.get_auth_and_state.call_count, auth_calls)
        self.assertEqual(len(self.server.admission.starts), 12)

        self.clock.return_value = 159.1
        path, body, _ = self.ROUTES[3]
        self._assert_limited(self._request(path, body), "rpm", 1)
        self.clock.return_value = 160.0
        self.assertEqual(self._request(path, body)[0], 200)
        self._wait_for_active(0)
        self.assertEqual(self.upstream.call_count, 13)

    def test_send_json_429_clamps_retry_after_to_at_least_one_second(self) -> None:
        path, _, _ = self.ROUTES[3]
        for retry_after, expected in ((-5, 1), (0, 1), (1, 1), (9, 9)):
            with self.subTest(retry_after=retry_after), mock.patch.object(
                self.server.admission, "acquire", return_value=("rpm", retry_after),
            ):
                connection = http.client.HTTPConnection(
                    "127.0.0.1", self.server.server_port, timeout=5,
                )
                try:
                    connection.request(
                        "POST", path, body=b"",
                        headers={"Authorization": "Bearer test-key-one"},
                    )
                    response = connection.getresponse()
                    raw = response.read().decode("utf-8")
                    self.assertEqual(response.status, 429, raw)
                    self.assertEqual(response.getheader("Retry-After"), str(expected))
                    self.assertIn("AGX rpm limit reached", json.loads(raw)["error"]["message"])
                finally:
                    connection.close()
        self.upstream.assert_not_called()
        self.store.get_auth_and_state.assert_not_called()
        self.assertEqual(self.server.admission.snapshot()["activeGenerations"], 0)

    def test_body_timeout_returns_http_408_and_releases_admission_slot(self) -> None:
        path, body, _ = self.ROUTES[3]
        with mock.patch.object(
            vg.VertexGatewayRequestHandler, "_read_json_body_with_timeout",
            side_effect=TimeoutError("stalled request body"),
        ):
            status, headers, raw = self._request(path, body)
        self.assertEqual(status, 408, raw)
        self.assertEqual(headers.get("Connection"), "close")
        self.assertEqual(json.loads(raw)["error"], {
            "code": 408, "status": "DEADLINE_EXCEEDED",
            "message": "Request body read timed out.",
        })
        self._wait_for_active(0)
        self.upstream.assert_not_called()
        self.assertEqual(self._request(path, body)[0], 200)
        self._wait_for_active(0)
        self.upstream.assert_called_once()

    def test_concurrency_429_and_healthz_respond_while_four_upstreams_are_blocked(self) -> None:
        release = threading.Event()
        entered = threading.Condition()
        running = 0

        def blocked_google(*args, **kwargs) -> dict:
            nonlocal running
            with entered:
                running += 1
                entered.notify_all()
            if not release.wait(15):
                raise AssertionError("mocked Google was never released")
            return self._google_turn(*args, **kwargs)

        self.upstream.side_effect = blocked_google
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(self._request, path, body)
                       for path, body, _ in self.ROUTES[:4]]
            try:
                with entered:
                    self.assertTrue(entered.wait_for(lambda: running == 4, timeout=5))
                self.assertEqual(self.server.admission.snapshot()["activeGenerations"], 4)
                auth_calls = self.store.get_auth_and_state.call_count
                for path, body, _ in self.ROUTES:
                    with self.subTest(path=path):
                        self._assert_limited(
                            self._request(path, body, key="test-key-two", timeout=2),
                            "concurrency", 5,
                        )
                self.assertEqual(self.upstream.call_count, 4)
                self.assertEqual(self.store.get_auth_and_state.call_count, auth_calls)
                self.assertEqual(len(self.server.admission.starts), 4)

                # Liveness must bypass even a blocked runtime/authentication lock.
                with (
                    mock.patch.object(self.store, "get_config", side_effect=AssertionError("runtime config accessed")),
                    mock.patch.object(self.store, "get_auth_and_state", side_effect=AssertionError("runtime auth accessed")),
                ):
                    for _ in range(3):
                        status, _, raw = self._request("/healthz", key="", timeout=2)
                        self.assertEqual(status, 200, raw)
                        health = json.loads(raw)
                        self.assertEqual(health["status"], "ok")
                        self.assertEqual(health["limits"], {
                            "maxConcurrency": 4, "rpm": 12, "activeGenerations": 4,
                        })
                self.assertFalse(release.is_set())
                self.assertTrue(all(not future.done() for future in futures))
            finally:
                release.set()
            for future in futures:
                status, _, raw = future.result(timeout=5)
                self.assertEqual(status, 200, raw)
        self._wait_for_active(0)
        path, body, _ = self.ROUTES[3]
        self.assertEqual(self._request(path, body)[0], 200)
        self._wait_for_active(0)
        self.assertEqual(self.upstream.call_count, 5)

    def test_handler_exceptions_release_slots_for_every_generation_route(self) -> None:
        for path, body, handler in self.ROUTES:
            with self.subTest(path=path), mock.patch.object(
                vg.VertexGatewayRequestHandler, handler, side_effect=RuntimeError("handler exploded"),
            ) as failing_handler:
                status, _, raw = self._request(path, body)
                self.assertEqual(status, 500, raw)
                self.assertIn("handler exploded", json.loads(raw)["error"]["message"])
                failing_handler.assert_called_once()
                self._wait_for_active(0)
        self.upstream.assert_not_called()
        path, body, _ = self.ROUTES[3]
        self.assertEqual(self._request(path, body)[0], 200)
        self._wait_for_active(0)
        self.upstream.assert_called_once()

    def test_upstream_exception_releases_slot_and_next_generation_succeeds(self) -> None:
        path, body, _ = self.ROUTES[3]
        self.upstream.side_effect = RuntimeError("mock Google failed")
        status, _, raw = self._request(path, body)
        self.assertEqual(status, 500, raw)
        self.assertIn("mock Google failed", json.loads(raw)["error"]["message"])
        self._wait_for_active(0)
        self.upstream.side_effect = self._google_turn
        self.assertEqual(self._request(path, body)[0], 200)
        self._wait_for_active(0)
        self.assertEqual(self.upstream.call_count, 2)


if __name__ == "__main__":
    unittest.main()

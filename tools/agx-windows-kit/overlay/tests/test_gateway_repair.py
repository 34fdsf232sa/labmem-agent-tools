from __future__ import annotations

import io
import json
import sys
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import agx_cli as ga
import model_bridge as mb
import vertex_gateway as vg


NONCE = "deadbeef1234"
TOOL_NAME = "inspect_item"


def _call(marker: str) -> str:
    opening, closing = mb.make_tool_tags(NONCE)
    return opening + json.dumps({"name": TOOL_NAME, "arguments": {"item": marker}}) + closing


def _result(text: str) -> dict:
    return {"ok": True, "http_status": "200", "summary": {"text": text, "phases": ["COMPLETED"]}}


class GuardedUpstreamTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = object.__new__(vg.VertexGatewayRequestHandler)
        self.handler.server = SimpleNamespace(upstream_timeout=20, allow_unauth_upstream=False)
        self.clock = 0.0
        patch = mock.patch.object(vg.time, "monotonic", side_effect=lambda: self.clock)
        patch.start()
        self.addCleanup(patch.stop)

    def _run(self, fake_upstream, **options) -> dict:
        args = dict(
            prompt="Inspect the item.", state={}, cookie_str="", bg3_model="pro",
            mode_id=None, effort="high", transport="http", feature_mode="chat",
            conversation_id="", attachments=None, tool_nonce=NONCE,
            allowed_tool_names={TOOL_NAME}, tool_budget={"limit": 150, "used": 0, "remaining": 150},
        )
        args.update(options)
        with mock.patch.object(ga, "stream_gemini_turn", side_effect=fake_upstream) as upstream:
            result = self.handler._run_guarded_upstream_turn(**args)
        self.attempts = upstream.call_count
        return result

    def test_heartbeat_and_status_churn_do_not_count_as_progress(self) -> None:
        def heartbeats(*args, on_frame, cancel_event, **kwargs):
            for tick in range(1, 6):
                self.clock = float(tick)
                on_frame({
                    "phase": "STREAMING",
                    "responseId": str(tick),
                    "status_updates": [f"Still working ({tick})"],
                    "thoughts": ["Starting"],
                }, {})
                if cancel_event.is_set():
                    return {"ok": False, "cancelled": True, "summary": {}}
            self.fail("repeated snapshots kept the upstream alive")

        for nonce in ("", NONCE):
            with self.subTest(nonce=nonce), mock.patch.object(vg, "GW_UPSTREAM_PROGRESS_TIMEOUT", 3.0):
                self.clock = 0.0
                result = self._run(heartbeats, tool_nonce=nonce)
                self.assertEqual(self.clock, 4.0)
                self.assertEqual(vg.map_upstream_error_to_vertex(result).http_code, 504)
                self.assertFalse(result["cancelled"])
                self.assertEqual(result["gateway_timeout"], "no_progress")
                self.assertEqual(self.attempts, 1)

    def test_new_reasoning_renews_idle_window_but_hard_deadline_wins(self) -> None:
        def lengthy_reasoning(*args, on_frame, cancel_event, **kwargs):
            for tick in range(2, 21, 2):
                self.clock = float(tick)
                on_frame({"thoughts": ["reasoning " * tick]}, {})
                self.assertEqual(cancel_event.is_set(), tick == 20)
            return {"ok": False, "cancelled": True, "summary": {}}

        frames = []
        with mock.patch.object(vg, "GW_UPSTREAM_PROGRESS_TIMEOUT", 3.0):
            result = self._run(lengthy_reasoning, on_frame=lambda snap, raw: frames.append(snap))
        self.assertEqual(len(frames), 9)
        self.assertEqual(result["gateway_timeout"], "deadline")
        self.assertEqual(self.attempts, 1)

    def test_http_curl_is_terminated_even_while_receiving_keepalive_bytes(self) -> None:
        proc = mock.Mock(stdout=mock.Mock(), stderr=io.BytesIO())
        proc.poll.return_value = None
        selector = mock.Mock()

        def keepalive(timeout):
            self.clock += 1
            return [True]

        selector.select.side_effect = keepalive

        def http_transport(*args, on_frame, cancel_event, **kwargs):
            _, _, _, timed_out, _, cancelled = ga._stream_http_raw_callback(
                url="http://127.0.0.1/mock",
                headers=[],
                body="{}",
                timeout=20,
                on_frame=on_frame,
                cancel_event=cancel_event,
            )
            self.assertTrue(cancelled)
            self.assertFalse(timed_out)
            return {"ok": False, "cancelled": cancelled, "summary": {}}

        with (
            mock.patch.object(vg, "GW_UPSTREAM_PROGRESS_TIMEOUT", 3.0),
            mock.patch.object(ga.subprocess, "Popen", return_value=proc),
            mock.patch.object(ga, "_pipe_selector", return_value=selector),
            mock.patch.object(ga.os, "read", return_value=b"\n"),
        ):
            result = self._run(http_transport, tool_nonce="")
        self.assertEqual(self.clock, 3.0)
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once_with(timeout=2)
        selector.close.assert_called_once()
        self.assertEqual(result["gateway_timeout"], "no_progress")

    def test_correction_shares_deadline_and_cannot_outlive_it(self) -> None:
        refusal = "There are 0 remaining tool calls in the tool budget."
        received = []

        def drifting(prompt, *args, on_frame, cancel_event, timeout, **kwargs):
            received.append((prompt, timeout))
            if len(received) == 1:
                self.clock = 18.0
                on_frame({"text": refusal}, {})
                self.assertTrue(cancel_event.is_set())
                return _result(refusal)
            self.clock = 20.0
            self.assertTrue(cancel_event.is_set())
            return {"ok": False, "cancelled": True, "summary": {}}

        result = self._run(drifting)
        self.assertEqual(self.attempts, 2)
        self.assertIn("Gateway Protocol Correction", received[1][0])
        self.assertEqual(received[1][1], 2)
        self.assertEqual(result["gateway_timeout"], "deadline")

    def test_permanent_false_refusal_is_an_error_even_if_upstream_reports_success(self) -> None:
        refusal = "There are 0 remaining tool calls in the tool budget."
        frames = []

        def refuse(*args, on_frame, cancel_event, **kwargs):
            on_frame({"text": refusal}, {})
            self.assertTrue(cancel_event.is_set())
            return _result(refusal)

        result = self._run(refuse, on_frame=lambda snap, raw: frames.append(snap))
        self.assertEqual(frames, [])
        self.assertEqual(self.attempts, vg.GW_TOOL_MAX_DRIFT_RETRIES + 1)
        self.assertEqual(vg.map_upstream_error_to_vertex(result).http_code, 502)

    def test_web_recovery_respects_rpm_and_shared_concurrency_slot(self) -> None:
        error = "I encountered an error doing what you asked. Could you try again?"
        for rpm in (1, 2):
            with self.subTest(rpm=rpm):
                limiter = self.handler.server.admission = vg.GatewayAdmission(1, rpm)
                self.assertEqual(limiter.acquire(), ("", 0))
                result = self._run(lambda *args, **kwargs: _result(error))
                self.assertEqual(self.attempts, rpm)
                self.assertEqual(vg.map_upstream_error_to_vertex(result).http_code, 429 if rpm == 1 else 502)
                limiter.release()
                self.assertEqual(limiter.snapshot()["activeGenerations"], 0)
                self.assertEqual(limiter.acquire()[0], "rpm")

    def test_web_error_does_not_replay_bound_conversation_or_sent_tool(self) -> None:
        error = "I encountered an error doing what you asked. Could you try again?"
        for bound in (True, False):
            frames = []
            def upstream(*args, on_frame, **kwargs):
                if not bound:
                    on_frame({"text": _call("once")}, {})
                return _result(error)

            result = self._run(upstream, conversation_id="existing" if bound else "",
                               on_frame=lambda snap, raw: frames.append(snap["text"]))
            self.assertEqual(self.attempts, 1)
            self.assertEqual(frames, [] if bound else [_call("once")])
            self.assertEqual(vg.map_upstream_error_to_vertex(result).http_code, 502)

    def test_client_cancellation_takes_precedence_and_does_not_retry(self) -> None:
        client_event = threading.Event()

        def disconnected(*args, cancel_event, **kwargs):
            self.clock = 20.0
            client_event.set()
            self.assertTrue(cancel_event.wait(0))
            return {"ok": False, "cancelled": True, "summary": {}}

        result = self._run(disconnected, cancel_event=client_event)
        self.assertEqual(vg.map_upstream_error_to_vertex(result).http_code, 499)
        self.assertEqual(self.attempts, 1)


class LongRequestTests(unittest.TestCase):
    def test_current_exchange_precedes_large_archive_with_original_roles(self):
        archive = "previous work\n" * 4000
        body = {"messages": [
            {"role": "system", "content": "Read only"},
            {"role": "user", "content": archive},
            {"role": "user", "content": "Read a.txt"},
            {"role": "assistant", "tool_calls": [{"id": "one", "function": {"name": "read"}}]},
            {"role": "tool", "tool_call_id": "one", "content": "file value"},
        ], "tools": [{"type": "function", "name": "read"}]}
        prompt = mb.compile_openai_chat_to_prompt(body)["prompt"]
        markers = ["Read only", "[User]\nRead a.txt", "[Assistant Tool Call id=one",
                   "[Tool Result id=one]\nfile value", archive, "[Client Tool Continuation]"]
        positions = [prompt.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(prompt.count(archive), 1)

    def test_repeated_tool_output_preserves_call_ids_and_changed_versions(self):
        data = "archive log entry\n" * 2100
        tool = {"name": "read_file", "description": "Unique file lookup description"}
        body = {"tools": [{"type": "function", "function": tool}], "functions": [tool],
                "messages": [{"role": "tool", "tool_call_id": str(i), "content": content}
                             for i, content in enumerate((data, data, data + "changed"))]}
        plan = mb.compile_openai_chat_to_prompt(body)
        prompt = plan["prompt"]
        self.assertEqual(prompt.count(data), 2)
        self.assertIn(data + "changed", prompt)
        self.assertEqual(prompt.count("Unique file lookup description"), 1)
        for i in range(3):
            self.assertIn(f"[Tool Result id={i}]", prompt)
        self.assertIn(mb.make_tool_tags(plan["tool_nonce"])[0], prompt[-500:])
        self.assertIn("Batch up to 4", prompt)
        body["parallel_tool_calls"] = False
        self.assertNotIn("Batch up to", mb.compile_openai_chat_to_prompt(body)["prompt"])

    def test_responses_effort_resolution_without_recompiling_large_input(self):
        handler = object.__new__(vg.VertexGatewayRequestHandler)
        handler.server = SimpleNamespace(default_effort="medium")
        handler.headers = {}
        for explicit in (None, "low"):
            body = {"input": "x" * 40000, "reasoning": {"effort": explicit},
                    "tools": [{"type": "function", "name": "lookup"}], "parallel_tool_calls": False}
            compile_fn = mock.Mock(wraps=mb.compile_openai_responses_to_prompt)
            _, plan, resolve = handler._compile_compat_request_payload(
                compile_fn, body, {}, budget_protocol="openai_responses")
            self.assertEqual(resolve("high")[0], explicit or "high")
            self.assertEqual(resolve("")[0], explicit or "medium")
            self.assertNotIn("Batch up to", plan["prompt"])
            compile_fn.assert_called_once()


class GatewayProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        class Store:
            def get_config(self) -> dict:
                return {"rpm": 1000, "keys": [{"id": "local", "key": "test-key", "enabled": True}]}

            def get_auth_and_state(self) -> tuple[str, dict]:
                return "SID=mock", {"logged_in": True, "available_models": []}

        cls.server = vg.VertexThreadingHTTPServer(("127.0.0.1", 0), Store())
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(3)

    def _post(self, path: str, body: dict) -> tuple[int, str]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer test-key",
                "x-goog-api-key": "test-key",
                "x-api-key": "test-key",
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.read().decode("utf-8")

    def _requests(self, used: int, stream: bool):
        schema = {"type": "object", "properties": {"item": {"type": "string"}}}
        function = {"name": TOOL_NAME, "parameters": schema}
        chat_calls = [
            {"type": "function", "id": f"call_{i}", "function": {"name": TOOL_NAME, "arguments": "{}"}}
            for i in range(used)
        ]
        response_calls = [
            {"type": "function_call", "call_id": f"call_{i}", "name": TOOL_NAME, "arguments": "{}"}
            for i in range(used)
        ]
        anthropic_calls = [
            {"type": "tool_use", "id": f"toolu_{i}", "name": TOOL_NAME, "input": {}}
            for i in range(used)
        ]
        gemini_calls = [{"functionCall": {"name": TOOL_NAME, "args": {}}} for _ in range(used)]
        common = {"model": "gemini-4-neon", "stream": stream}
        yield "/v1/chat/completions", {
            **common,
            "messages": [
                {"role": "assistant", "tool_calls": chat_calls},
                {"role": "user", "content": "Check two items."},
            ],
            "tools": [{"type": "function", "function": function}],
        }
        yield "/v1/responses", {
            **common,
            "input": response_calls + [{"role": "user", "content": "Check two items."}],
            "tools": [{"type": "function", **function}],
        }
        yield "/v1/messages", {
            **common,
            "max_tokens": 100,
            "messages": [
                {"role": "assistant", "content": anthropic_calls},
                {"role": "user", "content": "Check two items."},
            ],
            "tools": [{"name": TOOL_NAME, "input_schema": schema}],
        }
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        yield f"/v1beta/models/gemini-4-neon:{action}", {
            "contents": [
                {"role": "model", "parts": gemini_calls},
                {"role": "user", "parts": [{"text": "Check two items."}]},
            ],
            "tools": [{"functionDeclarations": [function]}],
        }

    def test_remaining_budget_caps_streamed_and_buffered_protocol_output(self) -> None:
        for used in (149, 150, 151):
            first = _call("first-slot")
            final = first + _call("excess-slot")
            if used >= 150:
                final += "The local tool budget is exhausted."

            def upstream(prompt, *args, on_frame, **kwargs):
                self.assertIn("AGX client-tool budget", prompt)
                on_frame({"text": first}, {})
                return _result(final)

            for stream in (False, True):
                for path, body in self._requests(used, stream):
                    with self.subTest(used=used, stream=stream, path=path):
                        with (
                            mock.patch.object(ga, "stream_gemini_turn", side_effect=upstream) as turn,
                            mock.patch.object(mb, "new_tool_call_nonce", return_value=NONCE),
                        ):
                            status, output = self._post(path, body)
                        self.assertEqual(status, 200)
                        self.assertEqual(turn.call_count, 1)
                        self.assertNotIn("excess-slot", output)
                        self.assertNotIn("<agx_call_", output)
                        if used < 150:
                            self.assertIn("first-slot", output)
                        else:
                            self.assertNotIn("first-slot", output)
                            self.assertIn("The local tool budget is exhausted.", output)

    def test_failure_after_committed_output_does_not_retry_or_parse_failed_tail(self) -> None:
        prefix = "A" * (vg.GW_TOOL_PRECOMMIT_CHARS + 10)
        refusal = "There are 0 remaining tool calls in the tool budget."
        for sent_tool in (False, True):
            with self.subTest(sent_tool=sent_tool):
                committed = prefix + (_call("issued-once") if sent_tool else "")
                failed_tail = committed + "\n" + refusal + _call("unsafe-tail")

                def upstream(prompt, *args, on_frame, cancel_event, **kwargs):
                    on_frame({"text": committed}, {})
                    on_frame({"text": failed_tail}, {})
                    self.assertTrue(cancel_event.is_set())
                    return _result(failed_tail)

                path, body = next(self._requests(149 if not sent_tool else 148, True))
                with (
                    mock.patch.object(ga, "stream_gemini_turn", side_effect=upstream) as turn,
                    mock.patch.object(mb, "new_tool_call_nonce", return_value=NONCE),
                ):
                    status, output = self._post(path, body)
                self.assertEqual(status, 200)
                self.assertEqual(turn.call_count, 1)
                self.assertEqual(output.count("issued-once"), int(sent_tool))
                self.assertEqual(output.count(prefix), 1)
                self.assertNotIn("unsafe-tail", output)
                self.assertNotIn(refusal, output)
                if sent_tool:
                    self.assertNotIn('"error"', output)
                else:
                    self.assertIn('"error"', output)


if __name__ == "__main__":
    unittest.main()

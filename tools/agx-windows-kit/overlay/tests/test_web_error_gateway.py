from __future__ import annotations

import http.client
import io
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import account_pool as ap
import agx_cli as ga
import model_bridge as mb
import vertex_gateway as vg


ERROR_TEMPLATES = (
    "I seem to be encountering an error. Can I try something else for you?",
    "I encountered an error doing what you asked. Could you try again?",
)
NONCE = "deadbeef1234"
THOUGHT = "I will inspect the requested file."


def _tool_call(arguments: dict) -> str:
    opening, closing = mb.make_tool_tags(NONCE)
    return opening + json.dumps({
        "name": "read_file", "arguments": arguments,
    }) + closing


def _snapshot(text: str, *, thought: bool = False, completed: bool = False) -> dict:
    phase = "COMPLETED" if completed else "STREAMING"
    return {
        "text": text,
        "thoughts": [THOUGHT] if thought else [],
        "responseId": "mock-web-error-response",
        "phase": phase,
        "phases": [phase],
    }


def _error_snapshots(template: str, *, split: bool, thought: bool = False) -> list[dict]:
    if not split:
        return [_snapshot(template, thought=thought, completed=True)]
    # Gemini Web frames are cumulative snapshots, including repeated prefixes.
    prefix = template[:template.index(".") + 1]
    return [
        _snapshot("", thought=thought),
        _snapshot(template[:12], thought=thought),
        _snapshot(prefix, thought=thought),
        _snapshot(prefix, thought=thought),
        _snapshot(template, thought=thought, completed=True),
    ]


class OpenAIChatWebErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.wire = io.BytesIO()
        self.store = mock.Mock(spec=["get_config", "get_auth_and_state",
        ])
        self.store.get_config.return_value = {
            "transport": "http",
            "keys": [{"id": "test", "key": "test-key", "enabled": True}],
        }
        self.store.get_auth_and_state.side_effect = lambda: (
            "SID=mock", {"logged_in": True, "available_models": []},
        )
        self.server = SimpleNamespace(
            runtime_store=self.store,
            admission=vg.GatewayAdmission(rpm=1000),
            allow_unauth_upstream=False,
            default_model="",
            default_effort="",
            default_transport="",
            default_feature_mode="",
            upstream_timeout=20,
            stats_lock=threading.Lock(),
            total_requests=0,
            active_requests=0,
            record_log=mock.Mock(),
        )
        self._patch(ap, "has_pool_accounts", return_value=False)
        self._patch(mb, "new_tool_call_nonce", return_value=NONCE)
        # No network transport, subprocess, or account/session writes are allowed.
        self.forbidden = [
            self._patch(module, name, side_effect=AssertionError(f"unexpected {name}"))
            for module, name in (
                (ga, "run_curl_request"),
                (ga.subprocess, "Popen"),
                (ga, "save_state"),
                (ga, "write_secret_file"),
                (ap, "save_slot_runtime_state"),
            )
        ]

    def _patch(self, target, name: str, **kwargs):
        patch = mock.patch.object(target, name, **kwargs)
        result = patch.start()
        self.addCleanup(patch.stop)
        return result

    def _post(self, upstream, *, stream: bool, include_reasoning: bool = False):
        self.wire = io.BytesIO()
        body = json.dumps({
            "model": "gemini-4-neon",
            "stream": stream,
            "include_reasoning": include_reasoning,
            "messages": [{"role": "user", "content": "Read README.md."}],
            "tools": [{
                "type": "function",
                "function": {
                    "name": "read_file",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                },
            }],
        }).encode("utf-8")
        request = (
            b"POST /v1/chat/completions HTTP/1.1\r\n"
            b"Host: mock-gateway\r\n"
            b"Authorization: Bearer test-key\r\n"
            b"Content-Type: application/json\r\n"
            b"Connection: close\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        )
        # Exercise HTTP parsing, dispatch, headers, chunk framing and SSE without
        # binding a port or sending any request through an actual socket.
        connection = mock.Mock()
        connection.makefile.return_value = io.BytesIO(request)
        connection.sendall.side_effect = self.wire.write
        with mock.patch.object(ga, "stream_gemini_turn", side_effect=upstream) as turn:
            vg.VertexGatewayRequestHandler(connection, ("127.0.0.1", 12345), self.server)
        for forbidden in self.forbidden:
            forbidden.assert_not_called()
        self.assertEqual(self.server.active_requests, 0)
        self.assertEqual(self.server.admission.snapshot()["activeGenerations"], 0)
        response_socket = mock.Mock()
        response_socket.makefile.return_value = io.BytesIO(self.wire.getvalue())
        response = http.client.HTTPResponse(response_socket)
        response.begin()
        try:
            raw = response.read().decode("utf-8")
            status = response.status
            content_type = response.getheader("Content-Type", "")
        finally:
            response.close()
        if "text/event-stream" in content_type:
            data = [line[6:] for line in raw.splitlines() if line.startswith("data: ")]
            self.assertTrue(data, raw)
            self.assertEqual(data[-1], "[DONE]", raw)
            self.assertEqual(data.count("[DONE]"), 1, raw)
            payloads = [json.loads(value) for value in data[:-1]]
        else:
            payloads = [json.loads(raw)]
        return status, payloads, raw, turn.call_count

    def _assert_no_template_leaked(self, payloads: list[dict], raw: str) -> None:
        for template in ERROR_TEMPLATES:
            self.assertNotIn(template, raw)
        visible = "".join(
            choice.get("delta", choice.get("message", {})).get("content") or ""
            for payload in payloads for choice in payload.get("choices", [])
        )
        self.assertEqual(visible, "", raw)
        self.assertNotIn("<agx_call_", raw)

    def _assert_tool_once(self, payloads: list[dict], arguments: dict, *, stream: bool) -> None:
        self.assertFalse(any("error" in payload for payload in payloads), payloads)
        choices = [choice for payload in payloads for choice in payload.get("choices", [])]
        calls = [
            call for choice in choices
            for call in choice.get("delta", choice.get("message", {})).get("tool_calls", [])
        ]
        self.assertEqual(len(calls), 1, payloads)
        self.assertTrue(calls[0]["id"])
        self.assertEqual(calls[0]["type"], "function")
        self.assertEqual(calls[0]["function"]["name"], "read_file")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), arguments)
        if stream:
            self.assertEqual(calls[0]["index"], 0)
        self.assertEqual([
            choice["finish_reason"] for choice in choices if choice.get("finish_reason")
        ], ["tool_calls"])

    def test_complete_template_retries_once_before_output_then_emits_read_file_once(self) -> None:
        for template in ERROR_TEMPLATES:
            for stream in (False, True):
                for final_only in (False, True):
                    with self.subTest(template=template, stream=stream, final_only=final_only):
                        attempts = []
                        arguments = {"path": "README.md"}

                        def upstream(prompt, *args, on_frame, **kwargs):
                            attempts.append(prompt)
                            self.assertEqual(self.wire.getvalue(), b"")
                            self.assertFalse(kwargs["persist_conversation"])
                            self.assertEqual(kwargs["transport"], "http")
                            if len(attempts) == 1:
                                snap = _snapshot(template, completed=True)
                                if not final_only:
                                    on_frame(snap, {})
                                self.assertEqual(self.wire.getvalue(), b"")
                            else:
                                snap = _snapshot(_tool_call(arguments), completed=True)
                                on_frame(snap, {})
                                on_frame(snap, {})
                            return {"ok": True, "http_status": "200", "summary": snap}

                        status, payloads, raw, count = self._post(upstream, stream=stream)
                        self.assertEqual(status, 200, raw)
                        self.assertEqual(count, 2)
                        self._assert_no_template_leaked(payloads, raw)
                        self._assert_tool_once(payloads, arguments, stream=stream)

    def test_split_template_with_hidden_thought_retries_without_leaking_prefixes(self) -> None:
        for template in ERROR_TEMPLATES:
            for stream in (False, True):
                with self.subTest(template=template, stream=stream):
                    attempts = []
                    arguments = {"path": "README.md"}

                    def upstream(prompt, *args, on_frame, **kwargs):
                        attempts.append(prompt)
                        self.assertEqual(self.wire.getvalue(), b"")
                        if len(attempts) == 1:
                            snapshots = _error_snapshots(template, split=True, thought=True)
                        else:
                            call = _tool_call(arguments)
                            snapshots = [
                                _snapshot(call[:18]),
                                _snapshot(call, completed=True),
                                _snapshot(call, completed=True),
                            ]
                        for snap in snapshots:
                            on_frame(snap, {})
                            if len(attempts) == 1:
                                self.assertEqual(self.wire.getvalue(), b"")
                        return {"ok": True, "http_status": "200", "summary": snap}

                    status, payloads, raw, count = self._post(upstream, stream=stream)
                    self.assertEqual(status, 200, raw)
                    self.assertEqual(count, 2)
                    self.assertNotIn(THOUGHT, raw)
                    self._assert_no_template_leaked(payloads, raw)
                    self._assert_tool_once(payloads, arguments, stream=stream)

    def test_split_template_with_visible_thought_retries_then_emits_read_file_once(self) -> None:
        for template in ERROR_TEMPLATES:
            with self.subTest(template=template):
                attempts = []
                arguments = {"path": "README.md"}
                reasoning_wire = []

                def upstream(prompt, *args, on_frame, **kwargs):
                    attempts.append(prompt)
                    if len(attempts) == 1:
                        snapshots = _error_snapshots(template, split=True, thought=True)
                        on_frame(snapshots[0], {})
                        reasoning_wire.append(self.wire.getvalue())
                        self.assertIn(b"reasoning_content", reasoning_wire[0])
                        for snap in snapshots[1:]:
                            on_frame(snap, {})
                            self.assertEqual(self.wire.getvalue(), reasoning_wire[0])
                    else:
                        self.assertEqual(self.wire.getvalue(), reasoning_wire[0])
                        snap = _snapshot(_tool_call(arguments), thought=True, completed=True)
                        on_frame(snap, {})
                        on_frame(snap, {})
                    return {"ok": True, "http_status": "200", "summary": snap}

                status, payloads, raw, count = self._post(
                    upstream, stream=True, include_reasoning=True,
                )
                self.assertEqual(status, 200, raw)
                self.assertEqual(count, 2)
                reasoning = [
                    choice["delta"].get("reasoning_content", "")
                    for payload in payloads for choice in payload.get("choices", [])
                    if choice["delta"].get("reasoning_content")
                ]
                self.assertEqual(reasoning, [THOUGHT])
                self._assert_no_template_leaked(payloads, raw)
                self._assert_tool_once(payloads, arguments, stream=True)

    def test_persistent_template_returns_http_502_without_text_or_tools(self) -> None:
        for template in ERROR_TEMPLATES:
            for stream in (False, True):
                for split in (False, True):
                    with self.subTest(template=template, stream=stream, split=split):
                        def upstream(*args, on_frame, **kwargs):
                            for snap in _error_snapshots(template, split=split, thought=split):
                                on_frame(snap, {})
                                self.assertEqual(self.wire.getvalue(), b"")
                            return {"ok": True, "http_status": "200", "summary": snap}

                        status, payloads, raw, count = self._post(upstream, stream=stream)
                        self.assertEqual(status, 502, raw)
                        self.assertEqual(count, 2)
                        self.assertEqual(len(payloads), 1)
                        self.assertTrue(payloads[0]["error"]["message"])
                        self.assertNotIn("choices", payloads[0])
                        self._assert_no_template_leaked(payloads, raw)

    def test_persistent_template_after_committed_reasoning_emits_stream_error(self) -> None:
        for template in ERROR_TEMPLATES:
            with self.subTest(template=template):
                def upstream(*args, on_frame, **kwargs):
                    snapshots = _error_snapshots(template, split=True, thought=True)
                    on_frame(snapshots[0], {})
                    self.assertIn(b"reasoning_content", self.wire.getvalue())
                    for snap in snapshots[1:]:
                        on_frame(snap, {})
                    return {"ok": True, "http_status": "200", "summary": snap}

                status, payloads, raw, count = self._post(
                    upstream, stream=True, include_reasoning=True,
                )
                self.assertEqual(status, 200, raw)
                self.assertEqual(count, 2)
                reasoning = [
                    choice["delta"].get("reasoning_content", "")
                    for payload in payloads for choice in payload.get("choices", [])
                    if choice["delta"].get("reasoning_content")
                ]
                self.assertEqual(reasoning, [THOUGHT])
                errors = [payload["error"] for payload in payloads if "error" in payload]
                self.assertEqual(len(errors), 1, raw)
                self.assertTrue(errors[0]["message"])
                self.assertIn("error", payloads[-1])
                self.assertFalse(any(
                    choice["delta"].get("tool_calls") or choice.get("finish_reason")
                    for payload in payloads for choice in payload.get("choices", [])
                ), raw)
                self._assert_no_template_leaked(payloads, raw)

    def test_final_template_after_forwarded_text_or_tool_does_not_retry(self) -> None:
        for template in ERROR_TEMPLATES:
            for sent_tool in (False, True):
                with self.subTest(template=template, sent_tool=sent_tool):
                    arguments = {"path": "README.md"}
                    visible = "I will inspect the file. " * (vg.GW_TOOL_PRECOMMIT_CHARS + 1)
                    committed = _tool_call(arguments) if sent_tool else visible

                    def upstream(*args, on_frame, **kwargs):
                        on_frame(_snapshot(committed), {})
                        self.assertIn(b"read_file" if sent_tool else visible.encode(), self.wire.getvalue())
                        # The final summary replaces the provisional snapshot after
                        # an answer or actionable tool has already reached the client.
                        return {
                            "ok": True, "http_status": "200",
                            "summary": _snapshot(template, completed=True),
                        }

                    status, payloads, raw, count = self._post(upstream, stream=True)
                    self.assertEqual(status, 200, raw)
                    self.assertEqual(count, 1)
                    errors = [payload["error"] for payload in payloads if "error" in payload]
                    self.assertEqual(len(errors), 1, raw)
                    self.assertIn("error", payloads[-1])
                    for error_template in ERROR_TEMPLATES:
                        self.assertNotIn(error_template, raw)
                    choices = [
                        choice for payload in payloads for choice in payload.get("choices", [])
                    ]
                    self.assertEqual("".join(
                        choice["delta"].get("content") or "" for choice in choices
                    ), "" if sent_tool else visible)
                    calls = [
                        call for choice in choices for call in choice["delta"].get("tool_calls", [])
                    ]
                    self.assertEqual(len(calls), int(sent_tool), raw)
                    if sent_tool:
                        self.assertEqual(calls[0]["function"]["name"], "read_file")
                        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), arguments)
                    self.assertFalse(any(choice.get("finish_reason") for choice in choices), raw)

    def test_ordinary_explanation_containing_template_passes_without_retry(self) -> None:
        for template in ERROR_TEMPLATES:
            for stream in (False, True):
                with self.subTest(template=template, stream=stream):
                    explanation = (
                        "The screenshot shows a Gemini Web status message. "
                        f"Its exact wording is {json.dumps(template)} "
                        "This identifies the message displayed in the screenshot."
                    )

                    def upstream(*args, on_frame, **kwargs):
                        snap = _snapshot(explanation, completed=True)
                        on_frame(snap, {})
                        return {"ok": True, "http_status": "200", "summary": snap}

                    status, payloads, raw, count = self._post(upstream, stream=stream)
                    self.assertEqual(status, 200, raw)
                    self.assertEqual(count, 1)
                    self.assertFalse(any("error" in payload for payload in payloads), raw)
                    choices = [choice for payload in payloads for choice in payload["choices"]]
                    content = "".join(
                        choice.get("delta", choice.get("message", {})).get("content") or ""
                        for choice in choices
                    )
                    self.assertEqual(content, explanation)
                    self.assertFalse(any(
                        choice.get("delta", choice.get("message", {})).get("tool_calls")
                        for choice in choices
                    ))
                    self.assertEqual([
                        choice["finish_reason"] for choice in choices if choice.get("finish_reason")
                    ], ["stop"])

    def test_valid_read_file_argument_containing_template_passes_without_retry(self) -> None:
        for template in ERROR_TEMPLATES:
            for stream in (False, True):
                with self.subTest(template=template, stream=stream):
                    arguments = {"path": f"fixtures/{template}.txt"}
                    call = _tool_call(arguments)

                    def upstream(*args, on_frame, **kwargs):
                        # The template also arrives inside an incomplete envelope.
                        for text in (call[:call.index(template) + len(template)], call, call):
                            snap = _snapshot(text, completed=text == call)
                            on_frame(snap, {})
                        return {"ok": True, "http_status": "200", "summary": snap}

                    status, payloads, raw, count = self._post(upstream, stream=stream)
                    self.assertEqual(status, 200, raw)
                    self.assertEqual(count, 1)
                    self.assertNotIn("<agx_call_", raw)
                    self._assert_tool_once(payloads, arguments, stream=stream)


if __name__ == "__main__":
    unittest.main()

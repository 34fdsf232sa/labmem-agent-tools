from __future__ import annotations

import base64
import copy
import gc
import http.client
import io
import json
import re
import struct
import sys
import threading
import unittest
import weakref
import zlib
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


ERROR_REPLIES = (
    "I seem to be encountering an error. Can I try something else for you?",
    "I encountered an error doing what you asked. Could you try again?",
)


def _ref_estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk_count = 0
    other_chars = 0
    for ch in text:
        cp = ord(ch)
        if (
            0x4E00 <= cp <= 0x9FFF
            or 0x3400 <= cp <= 0x4DBF
            or 0x3040 <= cp <= 0x30FF
            or 0xAC00 <= cp <= 0xD7AF
        ):
            cjk_count += 1
        elif not ch.isspace():
            other_chars += 1
    return max(1, cjk_count + (other_chars + 3) // 4)


def _make_png_b64() -> str:
    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    raw = b"\x00\xff\x00\x00\xff\x00\x00" * 2

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    return base64.b64encode(png).decode("ascii")


PNG_B64 = _make_png_b64()


def _tool_decl(name: str = "read_file") -> list[dict[str, object]]:
    return [
        {
            "functionDeclarations": [
                {
                    "name": name,
                    "description": f"Execute {name}",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                }
            ]
        }
    ]


class _TrackedDict(dict):
    """Weakref-capable dict subclass used to verify request body release."""


class EstimateTokensParityTests(unittest.TestCase):
    def test_matches_reference_loop_across_unicode_classes_and_large_inputs(self) -> None:
        samples = [
            "",
            " ",
            " \t\r\n\u00a0\u3000\u2003",
            "a",
            "abcd",
            "abcde",
            "Hello, world! 12345 []{}()",
            "中文漢字繁體简体測試",
            "\u3400\u3401\u4dbe\u4dbf",  # CJK Extension A boundaries
            "\u4e00\u4e01\u9ffe\u9fff",  # CJK Unified boundaries
            "\u3040ぁあいうえお\u309f\u30a0アイウエオ\u30ff",  # Hiragana & Katakana
            "\uac00가나다라마바사아자차카타파하\ud7af",  # Hangul
            "\u303f\u3100\u33ff\u4dc0\u4dff\ua000\uabff\ud7b0",  # Just outside CJK ranges
            "🚀🎉🔥👨‍👩‍👧‍👦✨",
            "ASCII words\n\t中文句子 + ひらがな + カタカナ + 한글 + 🚀! ",
        ]
        # 100KB+ mixed string
        large_mixed = (
            "function test(x) {\n  return x + '中文テスト한국어🚀';\n}\n\t  " * 2400
        )
        self.assertGreater(len(large_mixed), 100_000)
        samples.append(large_mixed)

        for sample in samples:
            with self.subTest(sample_len=len(sample), prefix=sample[:24]):
                self.assertEqual(vg.estimate_tokens(sample), _ref_estimate_tokens(sample))

        self.assertEqual(vg.estimate_tokens(""), 0)
        self.assertEqual(vg.estimate_tokens("   \n\t"), 1)


class VertexSwarmParityTests(unittest.TestCase):
    def _compile(self, body: dict[str, object]) -> dict[str, object]:
        handler = object.__new__(vg.VertexGatewayRequestHandler)
        return handler._compile_vertex_request_payload(body)

    def test_strips_standalone_web_error_model_turns_only_when_tools_active(self) -> None:
        for reply in ERROR_REPLIES:
            variant = f" \n\t{reply.upper()}\n "
            for role in ("model", "assistant"):
                with self.subTest(reply=reply, role=role):
                    body = {
                        "contents": [
                            {"role": "user", "parts": [{"text": "Read README.md"}]},
                            {"role": role, "parts": [{"thought": True, "text": "hidden"}, {"text": variant}]},
                            {"role": "user", "parts": [{"text": "Continue"}]},
                        ],
                        "tools": _tool_decl(),
                    }
                    prep = self._compile(body)
                    self.assertNotIn(variant.strip(), prep["prompt"])
                    self.assertNotIn(reply, prep["prompt"])
                    self.assertIn("[User]\nRead README.md", prep["prompt"])
                    self.assertIn("[User]\nContinue", prep["prompt"])

                    # Without tools -> preserved
                    no_tools = {"contents": body["contents"]}
                    no_tools_prompt = vg.vertex_contents_to_prompt(no_tools)
                    self.assertIn(variant.strip(), no_tools_prompt)

                    # toolConfig NONE -> preserved
                    none_tools = {
                        **body,
                        "toolConfig": {"functionCallingConfig": {"mode": "NONE"}},
                    }
                    self.assertIn(variant.strip(), self._compile(none_tools)["prompt"])

    def test_preserves_web_error_text_when_accompanied_by_function_call_or_image(self) -> None:
        reply = ERROR_REPLIES[1]
        with_call = {
            "contents": [
                {"role": "user", "parts": [{"text": "Inspect file"}]},
                {
                    "role": "model",
                    "parts": [
                        {"text": reply},
                        {"functionCall": {"id": "c1", "name": "read_file", "args": {"path": "a.py"}}},
                    ],
                },
            ],
            "tools": _tool_decl(),
        }
        prep_call = self._compile(with_call)
        self.assertIn(reply, prep_call["prompt"])
        self.assertIn("[FunctionCall]", prep_call["prompt"])

        with_img = {
            "contents": [
                {"role": "user", "parts": [{"text": "Inspect image"}]},
                {
                    "role": "model",
                    "parts": [
                        {"text": reply},
                        {"inlineData": {"mimeType": "image/png", "data": PNG_B64}},
                    ],
                },
            ],
            "tools": _tool_decl(),
        }
        prep_img = self._compile(with_img)
        self.assertIn(reply, prep_img["prompt"])
        self.assertEqual(len(prep_img["media_items"]), 1)

    def test_deduplicates_repeated_large_function_responses_keeping_last_and_revisions(self) -> None:
        data = "archive log entry; " * 300  # 5700 chars >= 4096
        small = "short result"
        body = {
            "contents": [
                {"role": "user", "parts": [{"text": "Read log"}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c0", "name": "read_file", "args": {"p": "a"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "c0", "name": "read_file", "response": {"out": small}}}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c1", "name": "read_file", "args": {"p": "a"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "c1", "name": "read_file", "response": {"out": data}}}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c2", "name": "read_file", "args": {"p": "a"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "c2", "name": "read_file", "response": {"out": small}}}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c3", "name": "read_file", "args": {"p": "a"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "c3", "name": "read_file", "response": {"out": data + "rev2"}}}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c4", "name": "read_file", "args": {"p": "a"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "c4", "name": "read_file", "response": {"out": data}}}]},
            ],
            "tools": _tool_decl(),
        }
        prompt = self._compile(body)["prompt"]

        # data appears in c4 (kept) AND inside c3 (data + "rev2") => count == 2
        self.assertEqual(prompt.count(data), 2)
        self.assertIn(data + "rev2", prompt)
        # Small repeated results are never deduplicated
        self.assertEqual(prompt.count(small), 2)

        # Kept LAST copy has [FunctionResponse] [Result body #N] with c4
        m = re.search(r"\[FunctionResponse\] \[Result body #(\d+)\] .*\"id\": \"c4\"", prompt)
        self.assertIsNotNone(m, prompt)
        ref_num = m.group(1)  # type: ignore[union-attr]

        # Earlier copy c1 retains its [FunctionResponse] name/id prefix and points to later #N
        self.assertIn(
            f'[FunctionResponse] {{"id": "c1", "name": "read_file"}}\n'
            f"[Identical to later result body #{ref_num} in this conversation]",
            prompt,
        )

        # Backwards compatibility: tool_nonce="" via vertex_contents_to_prompt does NOT dedup
        legacy_prompt = vg.vertex_contents_to_prompt(body)
        self.assertEqual(legacy_prompt.count(data), 3)
        self.assertNotIn("[Result body #", legacy_prompt)
        self.assertNotIn("[Identical to later result body #", legacy_prompt)

    def test_deduplicates_function_response_with_nested_parts_and_keeps_distinct_revisions(self) -> None:
        nested = "nested part line\n" * 300  # 5100 chars >= 4096
        body = {
            "contents": [
                {"role": "user", "parts": [{"text": "Step 1"}]},
                {
                    "role": "user",
                    "parts": [{"functionResponse": {"id": "n1", "name": "read_file", "response": {"ok": True}, "parts": [{"text": nested}]}}],
                },
                {
                    "role": "user",
                    "parts": [{"functionResponse": {"id": "n2", "name": "read_file", "response": {"ok": False}, "parts": [{"text": nested}]}}],
                },
                {
                    "role": "user",
                    "parts": [{"functionResponse": {"id": "n3", "name": "read_file", "response": {"ok": True}, "parts": [{"text": nested}]}}],
                },
            ],
            "tools": _tool_decl(),
        }
        prompt = self._compile(body)["prompt"]
        # n1 and n3 share response+nested (n1 collapsed, n3 kept), n2 has ok=False so stays distinct => count == 2
        self.assertEqual(prompt.count(nested), 2)
        m = re.search(r"\[FunctionResponse\] \[Result body #(\d+)\] .*\"id\": \"n3\"", prompt)
        self.assertIsNotNone(m, prompt)
        ref_num = m.group(1)  # type: ignore[union-attr]
        self.assertIn(
            f'[FunctionResponse] {{"id": "n1", "name": "read_file"}}\n'
            f"[Identical to later result body #{ref_num} in this conversation]",
            prompt,
        )

    def test_deduplicates_plain_text_tool_results_inserting_header_at_start(self) -> None:
        data = "plain tool line\n" * 300  # 4800 chars >= 4096
        body = {
            "contents": [
                {"role": "user", "parts": [{"text": "Step 1"}]},
                {"role": "tool", "parts": [{"text": data}]},
                {"role": "user", "parts": [{"text": "Step 2"}]},
                {"role": "function", "parts": [{"text": data}]},
            ],
            "tools": _tool_decl(),
        }
        prompt = self._compile(body)["prompt"]
        self.assertEqual(prompt.count(data), 1)
        m = re.search(r"\[Tool Result\]\n\[Result body #(\d+)\]\n", prompt)
        self.assertIsNotNone(m, prompt)
        ref_num = m.group(1)  # type: ignore[union-attr]
        self.assertIn(f"[Tool Result]\n[Identical to later result body #{ref_num} in this conversation]", prompt)

    def test_hoists_current_exchange_and_appends_continuation_and_step_hint(self) -> None:
        archive = "historical log line\n" * 2000  # 40,000 chars >= 32KB
        body = {
            "systemInstruction": {"parts": [{"text": "Read only mode"}]},
            "contents": [
                {"role": "user", "parts": [{"text": archive}]},
                {"role": "model", "parts": [{"text": "Acknowledged old history."}]},
                {"role": "user", "parts": [{"text": "Read a.txt"}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c1", "name": "read_file", "args": {"path": "a.txt"}}}]},
                {
                    "role": "model",  # agy sends functionResponse with role="model"
                    "parts": [
                        {"thought": True, "text": ""},
                        {"functionResponse": {"id": "c1", "name": "read_file", "response": {"content": "file value"}}},
                    ],
                },
            ],
            "tools": _tool_decl(),
        }
        prep = self._compile(body)
        prompt = prep["prompt"]
        markers = [
            "Read only mode",
            "[Current exchange — latest user task and subsequent actions, in order]",
            "[User]\nRead a.txt",
            "[Model]\n[FunctionCall]",
            "[Tool Result]\n[FunctionResponse]",
            "[Earlier conversation — chronological background.",
            archive,
            "[End of earlier conversation.",
            "[Client Tool Continuation]",
            "[Client Tool Protocol]",
            "Batch up to 4 independent read-only lookups",
        ]
        positions = [prompt.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(prompt.count(archive), 1)
        self.assertIn(mb.make_tool_tags(prep["tool_nonce"])[0], prompt[-500:])

        # Forced tool mode omits "Batch up to" while keeping [Client Tool Protocol]
        forced_body = {
            **body,
            "toolConfig": {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["read_file"]}},
        }
        forced_prompt = self._compile(forced_body)["prompt"]
        self.assertIn("[Client Tool Protocol]", forced_prompt)
        self.assertNotIn("Batch up to", forced_prompt)

    def test_mixed_function_response_and_trailing_user_text_skips_continuation(self) -> None:
        body = {
            "contents": [
                {"role": "user", "parts": [{"text": "Initial task"}]},
                {"role": "model", "parts": [{"functionCall": {"id": "c1", "name": "read_file", "args": {}}}]},
                {
                    "role": "user",
                    "parts": [
                        {"functionResponse": {"id": "c1", "name": "read_file", "response": {"ok": True}}},
                        {"text": "New human instruction instead."},
                    ],
                },
            ],
            "tools": _tool_decl(),
        }
        prompt = self._compile(body)["prompt"]
        self.assertIn("[Tool Result]\n[FunctionResponse]", prompt)
        self.assertIn("[User]\nNew human instruction instead.", prompt)
        self.assertNotIn("[Client Tool Continuation]", prompt)

    def test_legacy_vertex_contents_to_prompt_backwards_compatibility(self) -> None:
        archive = "old data\n" * 4500
        body = {
            "contents": [
                {"role": "user", "parts": [{"text": archive}]},
                {"role": "user", "parts": [{"text": "Latest prompt"}]},
                {"role": "user", "parts": [{"functionResponse": {"id": "c1", "name": "read_file", "response": {"ok": True}}}]},
            ]
        }
        prompt = vg.vertex_contents_to_prompt(body)
        self.assertNotIn("[Current exchange", prompt)
        self.assertNotIn("[Client Tool Continuation]", prompt)
        self.assertNotIn("[Client Tool Protocol]", prompt)
        self.assertLess(prompt.index(archive), prompt.index("Latest prompt"))


class RequestBodyReleaseAndImmutabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = {
            "host": "127.0.0.1",
            "port": 0,
            "project": "agx-test",
            "location": "global",
            "transport": "http",
            "keys": [{"id": "k1", "key": "test-key", "enabled": True}],
        }
        self.state = {"logged_in": True, "available_models": []}
        self.store = mock.Mock(spec=["get_config", "get_auth_and_state"])
        self.store.get_config.return_value = self.cfg
        self.store.get_auth_and_state.side_effect = lambda: ("SID=mock", dict(self.state))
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
            error_requests=0,
            record_log=mock.Mock(),
        )
        p_pool = mock.patch.object(ap, "has_pool_accounts", return_value=False)
        p_pool.start()
        self.addCleanup(p_pool.stop)

    def _new_handler(self, *, headers: dict[str, str] | None = None) -> tuple[vg.VertexGatewayRequestHandler, io.BytesIO]:
        wire = io.BytesIO()
        handler = object.__new__(vg.VertexGatewayRequestHandler)
        handler.server = self.server  # type: ignore[assignment]
        handler.request_version = "HTTP/1.1"
        handler.headers = headers or {"Content-Type": "application/json", "x-goog-api-key": "test-key"}
        handler.close_connection = False
        handler.connection = mock.Mock()
        handler.connection.gettimeout.return_value = None
        handler.wfile = wire
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        return handler, wire

    def test_handle_methods_never_mutate_caller_body_and_preserve_thinking_options(self) -> None:
        observed_efforts: list[tuple[str, bool]] = []

        def _fake_turn(prompt: str, state: dict, cookie_str: str, **kwargs: object) -> dict:
            observed_efforts.append((str(kwargs.get("effort")), bool(kwargs.get("include_thoughts", True))))
            snap = {"text": "ok", "thoughts": ["t1"], "responseId": "r1", "phase": "COMPLETED", "phases": ["COMPLETED"]}
            on_frame = kwargs.get("on_frame")
            if callable(on_frame):
                on_frame(snap, {})
            return {"ok": True, "http_status": "200", "summary": snap}

        cases = [
            (
                "generateContent",
                lambda h, b: h._handle_generate_content({"model": "gemini-4-neon"}, b, self.cfg, self.state, "SID=1"),
                {
                    "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                    "generationConfig": {"thinkingConfig": {"includeThoughts": True, "thinkingLevel": "MEDIUM"}},
                },
            ),
            (
                "streamGenerateContent",
                lambda h, b: h._handle_stream_generate_content(
                    {"model": "gemini-4-neon"}, b, self.cfg, self.state, "SID=1", sse=True
                ),
                {
                    "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                    "generationConfig": {"thinkingConfig": {"includeThoughts": True, "thinkingLevel": "LOW"}},
                },
            ),
            (
                "openai_chat",
                lambda h, b: h._handle_openai_chat_completions(b, self.cfg, self.state, "SID=1"),
                {"model": "gemini-4-neon", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
            ),
            (
                "openai_responses",
                lambda h, b: h._handle_openai_responses(b, self.cfg, self.state, "SID=1"),
                {"model": "gemini-4-neon", "stream": False, "input": "hi"},
            ),
            (
                "anthropic_messages",
                lambda h, b: h._handle_anthropic_messages(b, self.cfg, self.state, "SID=1"),
                {"model": "gemini-4-neon", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
            ),
        ]

        with mock.patch.object(ga, "stream_gemini_turn", side_effect=_fake_turn):
            for name, fn, body in cases:
                with self.subTest(handler=name):
                    snapshot = copy.deepcopy(body)
                    handler, _ = self._new_handler()
                    status = fn(handler, body)
                    self.assertEqual(status, 200)
                    self.assertEqual(body, snapshot, f"{name} mutated caller body dict!")

        # Ensure pre-extracted thinking options still reached upstream after `body = {}`
        self.assertEqual(observed_efforts[0][0], "medium")
        self.assertEqual(observed_efforts[1][0], "low")

    def test_dispatch_and_handlers_release_raw_body_dict_before_upstream_wait(self) -> None:
        endpoints = [
            (
                "/v1beta/models/gemini-4-neon:generateContent",
                {
                    "contents": [{"role": "user", "parts": [{"text": "hi " + "x" * 1024}]}],
                    "generationConfig": {"thinkingConfig": {"includeThoughts": True}},
                },
            ),
            (
                "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
                {"contents": [{"role": "user", "parts": [{"text": "hi " + "x" * 1024}]}]},
            ),
            (
                "/v1/chat/completions",
                {"model": "gemini-4-neon", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
            ),
            (
                "/v1/responses",
                {"model": "gemini-4-neon", "stream": False, "input": "hi"},
            ),
            (
                "/v1/messages",
                {"model": "gemini-4-neon", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
            ),
        ]

        for path, raw_payload in endpoints:
            with self.subTest(path=path):
                tracked_refs: list[weakref.ref[_TrackedDict]] = []
                alive_at_upstream: list[bool] = []

                def _make_tracked_body() -> _TrackedDict:
                    d = _TrackedDict(copy.deepcopy(raw_payload))
                    tracked_refs.append(weakref.ref(d))
                    return d

                def _fake_turn(prompt: str, state: dict, cookie_str: str, **kwargs: object) -> dict:
                    gc.collect()
                    alive_at_upstream.append(tracked_refs[-1]() is not None)
                    snap = {"text": "done", "thoughts": [], "responseId": "r1", "phase": "COMPLETED", "phases": ["COMPLETED"]}
                    on_frame = kwargs.get("on_frame")
                    if callable(on_frame):
                        on_frame(snap, {})
                    return {"ok": True, "http_status": "200", "summary": snap}

                raw_http = (
                    f"POST {path} HTTP/1.1\r\n"
                    "Host: mock-gw\r\n"
                    "Authorization: Bearer test-key\r\n"
                    "x-goog-api-key: test-key\r\n"
                    "x-api-key: test-key\r\n"
                    "Content-Type: application/json\r\n"
                    "Connection: close\r\n"
                    "Content-Length: 2\r\n\r\n{}"
                ).encode("utf-8")
                wire = io.BytesIO()
                conn = mock.Mock()
                conn.makefile.return_value = io.BytesIO(raw_http)
                conn.sendall.side_effect = wire.write
                conn.gettimeout.return_value = None

                with (
                    mock.patch.object(vg.VertexGatewayRequestHandler, "_read_json_body", side_effect=_make_tracked_body),
                    mock.patch.object(ga, "stream_gemini_turn", side_effect=_fake_turn),
                ):
                    vg.VertexGatewayRequestHandler(conn, ("127.0.0.1", 12345), self.server)  # type: ignore[arg-type]

                self.assertEqual(len(tracked_refs), 1)
                self.assertEqual(alive_at_upstream, [False], f"{path} kept parsed body alive while awaiting upstream!")

                resp_sock = mock.Mock()
                resp_sock.makefile.return_value = io.BytesIO(wire.getvalue())
                resp = http.client.HTTPResponse(resp_sock)
                resp.begin()
                resp.read()
                resp.close()
                self.assertEqual(resp.status, 200)

    def test_read_json_body_with_timeout_chunked_and_content_length(self) -> None:
        payload = {"contents": [{"role": "user", "parts": [{"text": "chunked ok"}]}]}
        raw_json = json.dumps(payload).encode("utf-8")

        # Chunked transfer encoding
        chunked_bytes = f"{len(raw_json):x}\r\n".encode("ascii") + raw_json + b"\r\n0\r\n\r\n"
        h_chunked, _ = self._new_handler(headers={"Transfer-Encoding": "chunked"})
        h_chunked.rfile = io.BytesIO(chunked_bytes)
        self.assertEqual(h_chunked._read_json_body_with_timeout(), payload)
        self.assertTrue(h_chunked._body_consumed)

        # Content-Length encoding
        h_cl, _ = self._new_handler(headers={"Content-Length": str(len(raw_json))})
        h_cl.rfile = io.BytesIO(raw_json)
        self.assertEqual(h_cl._read_json_body_with_timeout(), payload)
        self.assertTrue(h_cl._body_consumed)


if __name__ == "__main__":
    unittest.main()

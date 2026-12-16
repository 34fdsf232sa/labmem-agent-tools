from __future__ import annotations

import io
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import agx_cli as ga


def _reference_slow_parse(chunks: list[str]) -> list[dict[str, Any]]:
    """Reference implementation matching the original char-by-char GraphQLArrayStreamParser."""
    started = False
    done = False
    prefix = ""
    item_chars: list[str] = []
    depth = 0
    in_string = False
    escaped = False
    out: list[dict[str, Any]] = []

    for chunk in chunks:
        if not chunk or done:
            continue
        data = chunk
        if not started:
            prefix += data
            stripped = ga.strip_xssi_prefix(prefix)
            idx_arr = stripped.find("[")
            idx_obj = stripped.find("{")
            if idx_arr == -1 and idx_obj == -1:
                continue
            if idx_arr != -1 and (idx_obj == -1 or idx_arr < idx_obj):
                data = stripped[idx_arr + 1 :]
            else:
                data = stripped[idx_obj:]
            prefix = ""
            started = True

        for ch in data:
            if done:
                break
            if depth > 0:
                item_chars.append(ch)
                if in_string:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        in_string = False
                    continue
                if ch == '"':
                    in_string = True
                    continue
                if ch in "{[":
                    depth += 1
                    continue
                if ch in "}]":
                    depth -= 1
                    if depth == 0:
                        raw_item = "".join(item_chars)
                        item_chars.clear()
                        try:
                            parsed = json.loads(raw_item)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(parsed, dict):
                            out.append(parsed)
                continue

            if ch in " \t\r\n,":
                continue
            if ch == "]":
                done = True
                break
            if ch == "{":
                item_chars = [ch]
                depth = 1
                in_string = False
                escaped = False
    return out


def _make_gql_frame(
    *,
    phase: str = "STREAMING",
    text: str = "",
    conv_id: str = "conv-1",
    req_id: str = "req-1",
    resp_id: str = "resp-1",
    thoughts: list[str] | None = None,
    thought_headers: list[str] | None = None,
    status_updates: list[str] | None = None,
    errors: list[dict[str, Any]] | None = None,
    model_attr: str = "gemini-test",
    mode_cat: str = "MODE_CATEGORY_PRO",
) -> dict[str, Any]:
    chosen: dict[str, Any] = {
        "responseId": resp_id,
        "modelAttributionName": model_attr,
        "resolvedModeCategory": mode_cat,
    }
    if text:
        chosen["markdownResponse"] = text
    if thoughts or thought_headers:
        blocks: list[dict[str, Any]] = []
        for idx, th in enumerate(thoughts or []):
            blk: dict[str, Any] = {"thoughtBody": th}
            if thought_headers and idx < len(thought_headers):
                blk["thoughtHeader"] = thought_headers[idx]
            blocks.append(blk)
        if thought_headers and len(thought_headers) > len(thoughts or []):
            for hdr in thought_headers[len(thoughts or []) :]:
                blocks.append({"thoughtHeader": hdr})
        chosen["thoughtBlocks"] = blocks

    resp: dict[str, Any] = {
        "selectedResponseId": resp_id,
        "modelResponses": [chosen],
    }
    if status_updates:
        resp["statusUpdateResponses"] = [{"displayMessage": s} for s in status_updates]

    frame: dict[str, Any] = {
        "data": {
            "generate": {
                "phase": phase,
                "conversationId": conv_id,
                "requestId": req_id,
                "turn": {
                    "currentTurnIdentifiers": {
                        "conversationId": conv_id,
                        "requestId": req_id,
                        "responseId": resp_id,
                    },
                    "response": resp,
                },
            }
        }
    }
    if errors:
        frame["errors"] = errors
    return frame


def _chunk_string(text: str, step: int) -> list[str]:
    return [text[i : i + step] for i in range(0, len(text), step)]


def _mock_pipe_reader(byte_chunks: list[bytes], *, returncode: int = 0) -> tuple[mock.Mock, mock.Mock, Any]:
    proc = mock.Mock(stdout=mock.Mock(), stderr=io.BytesIO())
    proc.stdout.fileno.return_value = 42
    proc.poll.return_value = None
    proc.returncode = returncode
    selector = mock.Mock()
    selector.select.return_value = [True]
    it = iter(byte_chunks)

    def _fake_read(fd: int, size: int) -> bytes:
        try:
            return next(it)
        except StopIteration:
            return b""

    return proc, selector, _fake_read


class GraphQLArrayStreamParserTests(unittest.TestCase):
    def _run_chunks(self, chunks: list[str]) -> list[dict[str, Any]]:
        parser = ga.GraphQLArrayStreamParser()
        got: list[dict[str, Any]] = []
        for c in chunks:
            got.extend(parser.push(c))
        return got

    def test_state_attributes_and_chunk_boundaries(self) -> None:
        samples = [
            ")]}'\n" + json.dumps([
                {"a": 1, "braces": "{[}]", "esc": 'quote " here \\ and \\" and \\\\'},
                {"b": {"nested": [1, 2, {"k": "}{][\\\""}]}, "c": "plain text"},
            ]),
            "  \n)]}'\r\n" + json.dumps([
                {"unicode": "中文{测试}\\n\"引用\"[]", "arr": [{"x": "\\\\"}]},
                {"tail": True},
            ]),
            '{"standalone": 1, "s": "a\\"b\\\\{c}"} {"second": [1, 2]}',
            ")]}'\n" + '{"single_xssi": "value with } and ] and \\\\\\""}',
            '[{"ok": 1}, {bad json}, {"a": [1,2}}, {"bad": ]}, {"ok": 2}], {"ignored_after_end": 3}',
            '[{"empty": ""}, {}, {"arr": ["{\\"inner\\": [1,2]}"]}]',
            '   [  "non-dict-ignored", 123, {"kept": "yes"}  ]  ',
        ]
        for raw in samples:
            for step in (1, 2, 3, 7, 19, len(raw)):
                chunks = _chunk_string(raw, step)
                expected = _reference_slow_parse(chunks)
                actual = self._run_chunks(chunks)
                self.assertEqual(actual, expected, msg=f"mismatch for step={step} raw={raw[:60]!r}")

    def test_fuzz_random_chunk_splits(self) -> None:
        rng = random.Random(20261216)
        payload = ")]}'\n[" + ",".join(
            json.dumps({
                "id": i,
                "text": f"chunk-{i} {{braces}} [arr] \\\"escaped\\\" \\\\ slash \\n newline",
                "nested": {"list": [{"v": i}, "{literal}"]},
            })
            for i in range(40)
        ) + "]"

        expected = _reference_slow_parse([payload])
        self.assertEqual(len(expected), 40)

        for _ in range(25):
            chunks: list[str] = []
            idx = 0
            while idx < len(payload):
                sz = rng.randint(1, 37)
                chunks.append(payload[idx : idx + sz])
                idx += sz
            self.assertEqual(self._run_chunks(chunks), expected)

    def test_mid_escape_and_mid_xssi_exact_states(self) -> None:
        parser = ga.GraphQLArrayStreamParser()
        self.assertEqual(parser.item_parts, [])
        self.assertFalse(parser.started)
        self.assertFalse(parser.done)

        # Split right inside )]}'\n and right inside \" and \\"
        parts = [")", "]}", "'", "\n", "[", "{", '"k"', ":", '"', "a", "\\", '"', "b", "\\", "\\", '"', "}", "]"]
        out: list[dict[str, Any]] = []
        for p in parts:
            out.extend(parser.push(p))
        self.assertEqual(out, [{"k": 'a"b\\'}])
        self.assertTrue(parser.started)
        self.assertTrue(parser.done)
        self.assertEqual(parser.depth, 0)
        self.assertEqual(parser.item_parts, [])
        self.assertEqual(parser.push(',{"after_done": 1}'), [])


class GraphQLSummaryAccumulatorTests(unittest.TestCase):
    def test_equivalence_with_summarize_graphql_items_and_persistence(self) -> None:
        frames = [
            _make_gql_frame(
                phase="THINKING",
                conv_id="conv-abc",
                req_id="req-1",
                resp_id="resp-1",
                thoughts=["step 1", "step 2"],
                thought_headers=["Planning", "Checking"],
                status_updates=["Searching"],
            ),
            _make_gql_frame(
                phase="THINKING",
                conv_id="conv-abc",
                req_id="req-1",
                resp_id="resp-1",
                text="Partial",
                thoughts=["step 2", "step 3"],
                thought_headers=["Checking", "Drafting"],
                status_updates=["Searching", "Writing"],
            ),
            _make_gql_frame(
                phase="STREAMING",
                conv_id="conv-abc",
                req_id="req-2",
                resp_id="resp-2",
                text="Partial answer grows longer",
                thoughts=["step 3"],
                status_updates=["Writing"],
            ),
            # Shorter text during non-terminal phase should NOT overwrite longer latest_text
            _make_gql_frame(
                phase="STREAMING",
                conv_id="conv-abc",
                req_id="req-2",
                resp_id="resp-2",
                text="Short",
            ),
            # Shorter text during terminal phase SHOULD overwrite latest_text
            _make_gql_frame(
                phase="COMPLETED",
                conv_id="conv-abc",
                req_id="req-2",
                resp_id="resp-3",
                text="Final authoritative",
                errors=[{"code": 0, "message": "warn"}],
            ),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            sf_ref = Path(tmpdir) / "state_ref.json"
            sf_acc = Path(tmpdir) / "state_acc.json"
            state_ref: dict[str, Any] = {"_state_file": str(sf_ref)}
            state_acc: dict[str, Any] = {"_state_file": str(sf_acc)}

            expected = ga.summarize_graphql_items(frames, state_ref, persist_conversation=True)
            acc = ga.GraphQLSummaryAccumulator()
            self.assertFalse(acc.has_items)
            for item in frames:
                acc.add_snapshot(ga.extract_frame_snapshot(item))
            self.assertTrue(acc.has_items)
            actual = acc.finalize(state_acc, persist_conversation=True)

            self.assertEqual(actual, expected)
            self.assertEqual(state_acc["last_conversation"], state_ref["last_conversation"])
            self.assertEqual(json.loads(sf_acc.read_text("utf-8")), json.loads(sf_ref.read_text("utf-8")))
            self.assertEqual(actual["phases"], ["THINKING", "STREAMING", "COMPLETED"])
            self.assertEqual(actual["text"], "Final authoritative")
            self.assertEqual(
                actual["thoughts"],
                ["Planning", "step 1", "Checking", "step 2", "Drafting", "step 3"],
            )
            self.assertEqual(actual["thought_headers"], ["Planning", "Checking", "Drafting"])
            self.assertEqual(actual["status_updates"], ["Searching", "Writing"])

            # Error-only follow-up for same conversation should preserve existing parentRequestId/parentResponseId
            err_only = [_make_gql_frame(phase="FAILED", conv_id="conv-abc", req_id="", resp_id="", errors=[{"code": 500}])]
            expected_err = ga.summarize_graphql_items(err_only, state_ref, persist_conversation=True)
            acc2 = ga.GraphQLSummaryAccumulator()
            for item in err_only:
                acc2.add_snapshot(ga.extract_frame_snapshot(item))
            actual_err = acc2.finalize(state_acc, persist_conversation=True)
            self.assertEqual(actual_err, expected_err)
            self.assertEqual(state_acc["last_conversation"], state_ref["last_conversation"])

            # persist_conversation=False should not modify state
            no_persist_state: dict[str, Any] = {"_state_file": str(Path(tmpdir) / "unused.json")}
            res_np = acc.finalize(no_persist_state, persist_conversation=False)
            self.assertEqual(res_np, actual)
            self.assertNotIn("last_conversation", no_persist_state)
            self.assertFalse(Path(no_persist_state["_state_file"]).exists())


class StreamHttpRawCallbackBoundedMemoryTests(unittest.TestCase):
    def test_200_large_frames_bounded_memory_and_single_snapshot_per_frame(self) -> None:
        pad = "X" * 10200
        frames = [
            _make_gql_frame(
                phase="COMPLETED" if i == 199 else "STREAMING",
                conv_id="conv-big",
                req_id="req-big",
                resp_id=f"resp-{i}",
                text=f"frame-{i:03d}:{pad}",
            )
            for i in range(200)
        ]
        final_text = f"frame-199:{pad}"
        wire = ")]}'\n" + json.dumps(frames) + "\n__HTTP_STATUS__:200"
        raw_bytes = wire.encode("utf-8")
        # Split into 4096-byte chunks so items and status marker cross chunk boundaries
        chunks = [raw_bytes[i : i + 4096] for i in range(0, len(raw_bytes), 4096)]

        proc, selector, fake_read = _mock_pipe_reader(chunks)
        acc = ga.GraphQLSummaryAccumulator()
        seen_snaps: list[str] = []

        with (
            mock.patch.object(ga.subprocess, "Popen", return_value=proc),
            mock.patch.object(ga, "_pipe_selector", return_value=selector),
            mock.patch.object(ga.os, "read", side_effect=fake_read),
            mock.patch.object(ga, "extract_frame_snapshot", wraps=ga.extract_frame_snapshot) as spy_snap,
        ):
            http_status, body_text, items, timed_out, stderr_text, cancelled = ga._stream_http_raw_callback(
                url="http://127.0.0.1/mock",
                headers=[],
                body="{}",
                timeout=30,
                on_frame=lambda snap, _raw: seen_snaps.append(snap["responseId"]),
                summary_acc=acc,
            )

        self.assertTrue(acc.has_items)
        self.assertEqual(http_status, "200")
        self.assertLessEqual(len(body_text), 8192)
        self.assertEqual(len(body_text), 8192)
        self.assertEqual(items, [])
        self.assertFalse(timed_out)
        self.assertFalse(cancelled)
        self.assertEqual(stderr_text, "")
        self.assertEqual(len(seen_snaps), 200)
        self.assertEqual(spy_snap.call_count, 200)

        summary = acc.finalize({}, persist_conversation=False)
        self.assertEqual(summary["text"], final_text)
        self.assertEqual(summary["phases"], ["STREAMING", "COMPLETED"])
        self.assertEqual(summary["conversationId"], "conv-big")
        self.assertEqual(summary["responseId"], "resp-199")

    def test_xsrf_400_detection_and_eof_fallback_with_summary_acc(self) -> None:
        xsrf_payload = json.dumps([
            {
                "error": {
                    "code": 400,
                    "message": "Invalid XSRF token",
                    "details": [{"@type": ga.XSRF_ERROR_TYPE_URL}],
                }
            }
        ])
        wire = f"{xsrf_payload}\n__HTTP_STATUS__:400".encode("utf-8")
        # Split mid-marker to verify sliding tail_buf parses status cleanly
        split_at = len(wire) - 7
        proc, selector, fake_read = _mock_pipe_reader([wire[:split_at], wire[split_at:]])
        acc = ga.GraphQLSummaryAccumulator()
        cb_frames: list[dict[str, Any]] = []

        with (
            mock.patch.object(ga.subprocess, "Popen", return_value=proc),
            mock.patch.object(ga, "_pipe_selector", return_value=selector),
            mock.patch.object(ga.os, "read", side_effect=fake_read),
        ):
            http_status, body_text, items, timed_out, _, cancelled = ga._stream_http_raw_callback(
                url="http://127.0.0.1/mock",
                headers=[],
                body="{}",
                timeout=30,
                on_frame=lambda snap, _raw: cb_frames.append(snap),
                summary_acc=acc,
            )

        self.assertEqual(http_status, "400")
        self.assertNotIn("__HTTP_STATUS__", body_text)
        self.assertTrue(ga._is_xsrf_400_error(http_status, body_text))
        self.assertEqual(items, [])
        self.assertEqual(cb_frames, [])
        self.assertFalse(timed_out)
        self.assertFalse(cancelled)

        # Verify EOF fallback path when parser.push did not emit during streaming
        fb_frame = _make_gql_frame(phase="COMPLETED", text="fallback recovered", conv_id="conv-fb")
        fb_wire = (json.dumps([fb_frame]) + "\n__HTTP_STATUS__:200").encode("utf-8")
        proc2, sel2, read2 = _mock_pipe_reader([fb_wire])
        acc2 = ga.GraphQLSummaryAccumulator()
        fb_seen: list[str] = []

        with (
            mock.patch.object(ga.subprocess, "Popen", return_value=proc2),
            mock.patch.object(ga, "_pipe_selector", return_value=sel2),
            mock.patch.object(ga.os, "read", side_effect=read2),
            mock.patch.object(ga.GraphQLArrayStreamParser, "push", return_value=[]),
        ):
            st2, body2, items2, _, _, _ = ga._stream_http_raw_callback(
                url="http://127.0.0.1/mock",
                headers=[],
                body="{}",
                timeout=30,
                on_frame=lambda snap, _raw: fb_seen.append(snap["text"]),
                summary_acc=acc2,
            )

        self.assertEqual(st2, "200")
        self.assertNotIn("__HTTP_STATUS__", body2)
        self.assertEqual(items2, [])
        self.assertTrue(acc2.has_items)
        self.assertEqual(fb_seen, ["fallback recovered"])
        self.assertEqual(acc2.finalize({}, persist_conversation=False)["text"], "fallback recovered")

    def test_stream_gemini_turn_http_xsrf_retry_resets_accumulator(self) -> None:
        xsrf_wire = (
            json.dumps([{"error": {"code": 400, "message": "XsrfException"}}])
            + "\n__HTTP_STATUS__:400"
        ).encode("utf-8")
        ok_frame = _make_gql_frame(phase="COMPLETED", text="After XSRF retry", conv_id="conv-retry")
        ok_wire = (")]}'\n" + json.dumps([ok_frame]) + "\n__HTTP_STATUS__:200").encode("utf-8")

        p1, s1, r1 = _mock_pipe_reader([xsrf_wire])
        p2, s2, r2 = _mock_pipe_reader([ok_wire])
        reads = [r1, r2]
        read_idx = {"i": 0}

        def _multi_read(fd: int, size: int) -> bytes:
            res = reads[read_idx["i"]](fd, size)
            if not res and read_idx["i"] == 0:
                read_idx["i"] = 1
            return res

        with (
            mock.patch.object(ga.subprocess, "Popen", side_effect=[p1, p2]),
            mock.patch.object(ga, "_pipe_selector", side_effect=[s1, s2]),
            mock.patch.object(ga.os, "read", side_effect=_multi_read),
            mock.patch.object(ga, "_refresh_xsrf_threadsafe", return_value="fresh-xsrf-tok"),
        ):
            res = ga.stream_gemini_turn(
                "hello",
                {"graphql_xsrf": "stale-tok"},
                "SID=abc",
                model="fast",
                effort="low",
                transport="http",
                feature_mode="chat",
                persist_conversation=False,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["http_status"], "200")
        self.assertEqual(res["summary"]["text"], "After XSRF retry")
        self.assertEqual(res["summary"]["errors"], [])
        self.assertEqual(res["summary"]["conversationId"], "conv-retry")


class StreamGeminiTurnWebChannelTests(unittest.TestCase):
    def test_webchannel_stream_bounded_raw_preview_and_complete_summary(self) -> None:
        pad = "W" * 5000
        gql_items = [
            _make_gql_frame(
                phase="STREAMING",
                conv_id="conv-wc",
                req_id="req-wc",
                resp_id="resp-wc-1",
                text=f"part1-{pad}",
                thoughts=["wc thought 1"],
                status_updates=["Running"],
            ),
            _make_gql_frame(
                phase="STREAMING",
                conv_id="conv-wc",
                req_id="req-wc",
                resp_id="resp-wc-2",
                text=f"part2-{pad}{pad}",
                thoughts=["wc thought 1", "wc thought 2"],
                status_updates=["Running", "Almost done"],
            ),
            _make_gql_frame(
                phase="COMPLETED",
                conv_id="conv-wc",
                req_id="req-wc",
                resp_id="resp-wc-3",
                text=f"final-{pad}{pad}",
                thoughts=["wc thought 2"],
                status_updates=["Almost done"],
            ),
        ]

        wire_parts: list[str] = []
        for idx, item in enumerate(gql_items, start=1):
            entry = [idx, [{"event": {"payloadJson": json.dumps(item)}}]]
            if idx == len(gql_items):
                entry[1].append({"complete": {}})
            frame_str = json.dumps([entry])
            wire_parts.append(f"{len(frame_str)}\n{frame_str}")
        wire_bytes = "".join(wire_parts).encode("utf-8")
        self.assertGreater(len(wire_bytes), 20000)
        byte_chunks = [wire_bytes[i : i + 2048] for i in range(0, len(wire_bytes), 2048)]

        proc, selector, fake_read = _mock_pipe_reader(byte_chunks)
        seen_texts: list[str] = []

        def _fake_curl_request(*, url: str, method: str, **kwargs: Any) -> tuple[str, str, str]:
            if "count=0" in str(kwargs.get("body") or ""):
                return "200", "", 'HTTP/1.1 200 OK\nx-http-session-id: gsid-1\n\n5\n[[0,[["c","sid-1","",8]]]]'
            if "TYPE=terminate" in url:
                return "200", "", ""
            return "200", "", "ok"

        with (
            mock.patch.object(ga, "run_curl_request", side_effect=_fake_curl_request),
            mock.patch.object(ga.subprocess, "Popen", return_value=proc),
            mock.patch.object(ga, "_pipe_selector", return_value=selector),
            mock.patch.object(ga.os, "read", side_effect=fake_read),
            mock.patch.object(ga.time, "sleep", return_value=None),
        ):
            res = ga.stream_gemini_turn(
                "hi webchannel",
                {},
                "",
                model="fast",
                effort="low",
                transport="webchannel",
                feature_mode="chat",
                allow_unauth=True,
                persist_conversation=False,
                on_frame=lambda snap, _raw: seen_texts.append(snap["text"]),
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["channel"], "webchannel")
        self.assertEqual(res["http_status"], "200")
        self.assertFalse(res["timed_out"])
        self.assertFalse(res["cancelled"])
        self.assertLessEqual(len(res["raw_preview"]), 600)
        self.assertEqual(res["raw_preview"], wire_bytes.decode("utf-8")[:600])
        self.assertEqual(res["summary"]["text"], f"final-{pad}{pad}")
        self.assertEqual(res["summary"]["phases"], ["STREAMING", "COMPLETED"])
        self.assertEqual(res["summary"]["conversationId"], "conv-wc")
        self.assertEqual(res["summary"]["thoughts"], ["wc thought 1", "wc thought 2"])
        self.assertEqual(res["summary"]["status_updates"], ["Running", "Almost done"])
        self.assertEqual(len(seen_texts), 3)


if __name__ == "__main__":
    unittest.main()

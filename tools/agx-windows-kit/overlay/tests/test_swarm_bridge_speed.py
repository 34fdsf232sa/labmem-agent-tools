from __future__ import annotations

import base64
import copy
import struct
import sys
import unittest
import zlib
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import model_bridge as mb


def _make_png_b64() -> str:
    row = bytes([0, 255, 0, 0])
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(row)) + _chunk(b"IEND", b"")
    return base64.b64encode(png).decode("ascii")


PNG_B64 = _make_png_b64()
PDF_B64 = base64.b64encode(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n").decode("ascii")

OPENAI_TOOL = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "Read a workspace file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
}
RESPONSES_TOOL = {
    "type": "function",
    "name": "read_file",
    "description": "Read a workspace file",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
}
ANTHROPIC_TOOL = {
    "name": "read_file",
    "description": "Read a workspace file",
    "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
}
ERROR_REPLIES = (
    "I seem to be encountering an error. Can I try something else for you?",
    "I encountered an error doing what you asked. Could you try again?",
)


class ToolDirectiveBatchingTests(unittest.TestCase):
    def test_directive_batch_cap_follows_remaining_budget_and_parallel_flag(self) -> None:
        canonical = [{"name": "read_file", "description": "Read", "parameters": {"type": "object"}}]

        d_unlimited = mb.build_tool_protocol_directive(canonical, nonce="abcd1234")
        self.assertIn("4. Batch up to 4 independent read-only tool calls in one turn", d_unlimited)
        self.assertIn("UNLIMITED budget", d_unlimited)
        self.assertIn("0 remaining tool calls", d_unlimited)
        self.assertIn("?code_reference", d_unlimited)

        d_rem2 = mb.build_tool_protocol_directive(
            canonical,
            nonce="abcd1234",
            tool_budget={"limit": 150, "used": 148, "remaining": 2},
        )
        self.assertIn("4. Batch up to 2 independent read-only tool calls in one turn", d_rem2)

        d_rem1 = mb.build_tool_protocol_directive(
            canonical,
            nonce="abcd1234",
            tool_budget={"limit": 150, "used": 149, "remaining": 1},
        )
        self.assertIn("4. Emit one tool envelope when a tool action is needed.", d_rem1)
        self.assertNotIn("Batch up to", d_rem1)

        d_no_parallel = mb.build_tool_protocol_directive(canonical, nonce="abcd1234", parallel=False)
        self.assertIn("4. Emit one tool envelope when a tool action is needed.", d_no_parallel)
        self.assertNotIn("Batch up to", d_no_parallel)

        d_forced = mb.build_tool_protocol_directive(
            canonical,
            nonce="abcd1234",
            mode="forced",
            forced_name="read_file",
            parallel=True,
        )
        self.assertIn("4. Emit one tool envelope when a tool action is needed.", d_forced)
        self.assertIn('MANDATORY FOR THIS TURN: You MUST invoke tool "read_file"', d_forced)
        self.assertNotIn("Batch up to", d_forced)

        d_exhausted = mb.build_tool_protocol_directive(
            canonical,
            nonce="abcd1234",
            tool_budget={"limit": 150, "used": 150, "remaining": 0},
        )
        self.assertIn("The local allowance is exhausted.", d_exhausted)
        self.assertNotIn("Batch up to", d_exhausted)
        self.assertNotIn("Emit one tool envelope", d_exhausted)


class LatestLargeToolDedupTests(unittest.TestCase):
    def test_openai_chat_latest_kept_dedup_hoists_full_body_into_current_exchange(self) -> None:
        big_body = ("LOG_ENTRY_ALPHA " * 300) + "\n"  # ~4801 chars (>= 4096)
        filler = "historical background padding\n" * 1200  # forces _focus_long_history (>= 32000)
        body = {
            "tools": [OPENAI_TOOL],
            "messages": [
                {"role": "user", "content": "Initial investigation\n" + filler},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "call_old", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a.log"}'}}
                    ],
                },
                {"role": "tool", "tool_call_id": "call_old", "name": "read_file", "content": big_body},
                {"role": "user", "content": "Re-read a.log and check revision."},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "call_new", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a.log"}'}},
                        {"id": "call_rev", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"b.log"}'}},
                    ],
                },
                {"role": "tool", "tool_call_id": "call_new", "name": "read_file", "content": big_body},
                {"role": "tool", "tool_call_id": "call_rev", "name": "read_file", "content": big_body + "REVISED"},
            ],
        }
        original = copy.deepcopy(body)
        prompt = mb.compile_openai_chat_to_prompt(body)["prompt"]
        self.assertEqual(body, original)

        cur_idx = prompt.index("[Current exchange")
        old_idx = prompt.index("[Earlier conversation")
        self.assertLess(cur_idx, old_idx)

        current_section = prompt[cur_idx:old_idx]
        earlier_section = prompt[old_idx:]

        self.assertIn("[Tool Result name=read_file id=call_new] [Result body #1]\n" + big_body, current_section)
        self.assertIn("[Tool Result name=read_file id=call_rev]\n" + big_body + "REVISED", current_section)
        self.assertIn(
            "[Tool Result name=read_file id=call_old]\n[Identical to later result body #1 in this conversation]",
            earlier_section,
        )
        self.assertNotIn(big_body, earlier_section)

    def test_anthropic_latest_kept_dedup_hoists_body_and_preserves_errors_and_revisions(self) -> None:
        big_body = ("ANTHROPIC_PAYLOAD_BETA " * 220) + "\n"  # ~5061 chars (>= 4096)
        filler = "earlier session details\n" * 1400  # forces _focus_long_history (>= 32000)
        body = {
            "tools": [ANTHROPIC_TOOL],
            "messages": [
                {"role": "user", "content": "Earlier task\n" + filler},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "t_old", "name": "read_file", "input": {"path": "x"}},
                        {"type": "tool_use", "id": "t_err_old", "name": "read_file", "input": {"path": "e"}},
                        {"type": "tool_use", "id": "t_rev", "name": "read_file", "input": {"path": "r"}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t_old", "content": big_body},
                        {"type": "tool_result", "tool_use_id": "t_err_old", "is_error": True, "content": big_body},
                        {"type": "tool_result", "tool_use_id": "t_rev", "content": big_body + "V2"},
                    ],
                },
                {"role": "user", "content": "Current turn check"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "t_new", "name": "read_file", "input": {"path": "x"}},
                        {"type": "tool_use", "id": "t_err_new", "name": "read_file", "input": {"path": "e"}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t_new", "content": big_body},
                        {"type": "tool_result", "tool_use_id": "t_err_new", "is_error": True, "content": big_body},
                    ],
                },
            ],
        }
        original = copy.deepcopy(body)
        prompt = mb.compile_anthropic_messages_to_prompt(body)["prompt"]
        self.assertEqual(body, original)

        cur_idx = prompt.index("[Current exchange")
        old_idx = prompt.index("[Earlier conversation")
        self.assertLess(cur_idx, old_idx)

        current_section = prompt[cur_idx:old_idx]
        earlier_section = prompt[old_idx:]

        # Both (False, big_body) and (True, big_body) keep their latest copies in [Current exchange]
        self.assertIn("[Tool Result id=t_new] [Result body #1]\n" + big_body, current_section)
        self.assertIn("[Tool Result id=t_err_new error=true] [Result body #2]\n" + big_body, current_section)

        # Earlier occurrences become placeholders, while distinct revision stays intact
        self.assertIn(
            "[Tool Result id=t_old]\n[Identical to later result body #1 in this conversation]",
            earlier_section,
        )
        self.assertIn(
            "[Tool Result id=t_err_old error=true]\n[Identical to later result body #2 in this conversation]",
            earlier_section,
        )
        self.assertIn("[Tool Result id=t_rev]\n" + big_body + "V2", earlier_section)

    def test_anthropic_distinct_is_error_is_never_collapsed_with_ok_result(self) -> None:
        big_body = ("ERROR_VS_OK_MARKER " * 240) + "\n"
        body = {
            "tools": [ANTHROPIC_TOOL],
            "messages": [
                {"role": "user", "content": "Run"},
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "ok_1", "content": big_body},
                        {"type": "tool_result", "tool_use_id": "err_1", "is_error": True, "content": big_body},
                    ],
                },
            ],
        }
        original = copy.deepcopy(body)
        prompt = mb.compile_anthropic_messages_to_prompt(body)["prompt"]
        self.assertEqual(body, original)
        self.assertNotIn("Identical to later result body", prompt)
        self.assertEqual(prompt.count(big_body), 2)
        self.assertIn("[Tool Result id=ok_1]\n" + big_body, prompt)
        self.assertIn("[Tool Result id=err_1 error=true]\n" + big_body, prompt)


class AnthropicParityTests(unittest.TestCase):
    def test_strips_standalone_web_error_replies_and_preserves_tool_use_and_media(self) -> None:
        for reply in ERROR_REPLIES:
            variant = " \n" + "\t".join(reply.upper().split()) + "\n"
            for err_content in (
                variant,
                [{"type": "text", "text": variant}],
                [{"type": "thinking", "thinking": "internal thought"}, {"type": "text", "text": variant}],
            ):
                with self.subTest(reply=reply, err_content=err_content):
                    body = {
                        "tools": [ANTHROPIC_TOOL],
                        "messages": [
                            {"role": "user", "content": "Read a.txt"},
                            {"role": "assistant", "content": err_content},
                            {"role": "assistant", "content": [{"type": "text", "text": "Proceeding with read."}]},
                            {"role": "user", "content": "Continue."},
                        ],
                    }
                    original = copy.deepcopy(body)
                    prompt = mb.compile_anthropic_messages_to_prompt(body)["prompt"]
                    self.assertEqual(body, original)
                    self.assertNotIn(variant, prompt)
                    self.assertEqual(prompt.count("[Model]\n"), 1)
                    self.assertIn("[Model]\nProceeding with read.", prompt)
                    self.assertIn("[User]\nContinue.", prompt)

            # Preserved when tools are inactive
            inactive_body = {
                "tools": [ANTHROPIC_TOOL],
                "tool_choice": {"type": "none"},
                "messages": [
                    {"role": "user", "content": "Hi"},
                    {"role": "assistant", "content": reply},
                ],
            }
            inactive_orig = copy.deepcopy(inactive_body)
            inactive_prompt = mb.compile_anthropic_messages_to_prompt(inactive_body)["prompt"]
            self.assertEqual(inactive_body, inactive_orig)
            self.assertIn(f"[Model]\n{reply}", inactive_prompt)

            # Preserved when assistant turn also contains tool_use, image, or document
            for extra_block in (
                {"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "a.txt"}},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG_B64}},
                {"type": "document", "title": "doc.pdf", "source": {"type": "base64", "media_type": "application/pdf", "data": PDF_B64}},
            ):
                with self.subTest(reply=reply, extra_type=extra_block["type"]):
                    preserved_body = {
                        "tools": [ANTHROPIC_TOOL],
                        "messages": [
                            {"role": "user", "content": "Check"},
                            {"role": "assistant", "content": [{"type": "text", "text": reply}, extra_block]},
                        ],
                    }
                    preserved_orig = copy.deepcopy(preserved_body)
                    plan = mb.compile_anthropic_messages_to_prompt(preserved_body)
                    self.assertEqual(preserved_body, preserved_orig)
                    self.assertIn(f"[Model]\n{reply}", plan["prompt"])

        # Trailing standalone web error after tool_result still triggers continuation
        cont_body = {
            "tools": [ANTHROPIC_TOOL],
            "messages": [
                {"role": "user", "content": "Read a.txt"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "a.txt"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "contents"}]},
                {"role": "assistant", "content": ERROR_REPLIES[0]},
            ],
        }
        cont_orig = copy.deepcopy(cont_body)
        cont_prompt = mb.compile_anthropic_messages_to_prompt(cont_body)["prompt"]
        self.assertEqual(cont_body, cont_orig)
        self.assertNotIn(ERROR_REPLIES[0], cont_prompt)
        self.assertIn("[Client Tool Continuation]", cont_prompt)

    def test_anthropic_disable_parallel_tool_use_and_forced_choice(self) -> None:
        for size_pad in ("short", "x" * 33000):
            enabled_body = {
                "tools": [ANTHROPIC_TOOL],
                "messages": [{"role": "user", "content": size_pad}],
            }
            enabled_orig = copy.deepcopy(enabled_body)
            enabled_prompt = mb.compile_anthropic_messages_to_prompt(enabled_body)["prompt"]
            self.assertEqual(enabled_body, enabled_orig)
            self.assertIn("Batch up to 4", enabled_prompt)

            disabled_body = {
                "tools": [ANTHROPIC_TOOL],
                "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
                "messages": [{"role": "user", "content": size_pad}],
            }
            disabled_orig = copy.deepcopy(disabled_body)
            disabled_prompt = mb.compile_anthropic_messages_to_prompt(disabled_body)["prompt"]
            self.assertEqual(disabled_body, disabled_orig)
            self.assertNotIn("Batch up to", disabled_prompt)
            self.assertIn("4. Emit one tool envelope when a tool action is needed.", disabled_prompt)

            forced_body = {
                "tools": [ANTHROPIC_TOOL],
                "tool_choice": {"type": "tool", "name": "read_file"},
                "messages": [{"role": "user", "content": size_pad}],
            }
            forced_orig = copy.deepcopy(forced_body)
            forced_prompt = mb.compile_anthropic_messages_to_prompt(forced_body)["prompt"]
            self.assertEqual(forced_body, forced_orig)
            self.assertNotIn("Batch up to", forced_prompt)
            self.assertIn("4. Emit one tool envelope when a tool action is needed.", forced_prompt)
            self.assertIn('MANDATORY FOR THIS TURN: You MUST invoke tool "read_file"', forced_prompt)


class OpenAIParallelAndMutationTests(unittest.TestCase):
    def test_openai_chat_and_responses_respect_parallel_false_and_forced_mode(self) -> None:
        for size_pad in ("short", "x" * 33000):
            # Chat: parallel disabled
            chat_disabled = {
                "tools": [OPENAI_TOOL],
                "parallel_tool_calls": False,
                "messages": [{"role": "user", "content": size_pad}],
            }
            chat_disabled_orig = copy.deepcopy(chat_disabled)
            chat_disabled_prompt = mb.compile_openai_chat_to_prompt(chat_disabled)["prompt"]
            self.assertEqual(chat_disabled, chat_disabled_orig)
            self.assertNotIn("Batch up to", chat_disabled_prompt)
            self.assertIn("4. Emit one tool envelope when a tool action is needed.", chat_disabled_prompt)

            # Chat: forced mode even with parallel_tool_calls=True
            chat_forced = {
                "tools": [OPENAI_TOOL],
                "tool_choice": {"type": "function", "function": {"name": "read_file"}},
                "parallel_tool_calls": True,
                "messages": [{"role": "user", "content": size_pad}],
            }
            chat_forced_orig = copy.deepcopy(chat_forced)
            chat_forced_prompt = mb.compile_openai_chat_to_prompt(chat_forced)["prompt"]
            self.assertEqual(chat_forced, chat_forced_orig)
            self.assertNotIn("Batch up to", chat_forced_prompt)
            self.assertIn("4. Emit one tool envelope when a tool action is needed.", chat_forced_prompt)

            # Responses: parallel disabled
            resp_disabled = {
                "tools": [RESPONSES_TOOL],
                "parallel_tool_calls": False,
                "input": size_pad,
            }
            resp_disabled_orig = copy.deepcopy(resp_disabled)
            resp_disabled_prompt = mb.compile_openai_responses_to_prompt(resp_disabled)["prompt"]
            self.assertEqual(resp_disabled, resp_disabled_orig)
            self.assertNotIn("Batch up to", resp_disabled_prompt)
            self.assertIn("4. Emit one tool envelope when a tool action is needed.", resp_disabled_prompt)

            # Responses: forced mode even with parallel_tool_calls=True
            resp_forced = {
                "tools": [RESPONSES_TOOL],
                "tool_choice": {"type": "function", "name": "read_file"},
                "parallel_tool_calls": True,
                "input": size_pad,
            }
            resp_forced_orig = copy.deepcopy(resp_forced)
            resp_forced_prompt = mb.compile_openai_responses_to_prompt(resp_forced)["prompt"]
            self.assertEqual(resp_forced, resp_forced_orig)
            self.assertNotIn("Batch up to", resp_forced_prompt)
            self.assertIn("4. Emit one tool envelope when a tool action is needed.", resp_forced_prompt)

            # Responses: enabled
            resp_enabled = {
                "tools": [RESPONSES_TOOL],
                "parallel_tool_calls": True,
                "input": size_pad,
            }
            resp_enabled_orig = copy.deepcopy(resp_enabled)
            resp_enabled_prompt = mb.compile_openai_responses_to_prompt(resp_enabled)["prompt"]
            self.assertEqual(resp_enabled, resp_enabled_orig)
            self.assertIn("Batch up to 4", resp_enabled_prompt)


if __name__ == "__main__":
    unittest.main()

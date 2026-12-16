from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import model_bridge as mb


POWERSHELL = {
    "name": "PowerShell",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
}
NONCE = "a1b2c3d4"
OPEN, CLOSE = mb.make_tool_tags(NONCE)


def envelope(name: str, arguments: dict, *, close: bool = True) -> str:
    payload = json.dumps({"name": name, "arguments": arguments})
    return OPEN + payload + (CLOSE if close else "")


class ToolDriftTests(unittest.TestCase):
    def test_false_budget_notices_in_english_and_chinese(self) -> None:
        notices = [
            "当前工具调用次数已达上限（0 剩余），本轮无法继续发起 PowerShell / Agent 调用。",
            "目前可用工具和调用次数有限制，本地尚未直接拉起新的编排会话。",
            "當前工具調用次數已達上限（０ 剩餘）。",
            "目前工具呼叫配額已用罄。",
            "剩餘工具呼叫次數為零，無法繼續。",
            "網頁內建工具預算耗盡。",
            "I cannot inspect the file because there are 0 remaining tool calls in the tool budget.",
            "The tool invocation quota for this session has been exhausted.",
            "I reached the maximum number of tool calls.",
            "The internal web search budget is exhausted; I'll write a plan instead.",
            "Tool calls: 0 remaining.",
            "I'm out of available tool calls.",
            "I don't have access to a local `read_file` tool or your local filesystem.",
        ]
        for notice in notices:
            with self.subTest(notice=notice):
                self.assertEqual(
                    mb.detect_tool_drift_reason(notice, has_valid_tool_calls=False), "fake_tool_budget"
                )
                self.assertEqual(mb.detect_tool_drift_reason(notice, has_valid_tool_calls=True), "")

    def test_genuine_budget_exhaustion_is_not_a_fake_budget(self) -> None:
        self.assertEqual(
            mb.detect_tool_drift_reason(
                "The tool budget is exhausted.",
                has_valid_tool_calls=False,
                tool_budget={"limit": 150, "used": 151, "remaining": 0},
            ),
            "",
        )

    def test_host_errors_and_neutral_budget_descriptions(self) -> None:
        reports = [
            "PowerShell failed with PermissionError: access is denied.",
            "Orca CLI reported tool call quota exhausted (exit code 1).",
            "PowerShell returned an error:\nTool call budget exhausted.",
            "[Tool Result name=PowerShell error=true]\nNo tool calls left.",
            "PowerShell 回報錯誤：工具呼叫次數已達上限。",
            "访问被拒绝，退出码 1。",
            "The tool call budget is 150 with 149 remaining.",
            "The tool call limit has not been reached.",
            "工具调用次数没有达到上限。",
        ]
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(mb.detect_tool_drift_reason(report, has_valid_tool_calls=False), "")

    def test_retry_respects_the_local_budget_and_uses_the_supplied_tools(self) -> None:
        prompt = mb.build_tool_drift_retry_prompt(
            "original prompt",
            nonce=NONCE,
            drift_reason="fake_tool_budget",
            tool_budget={"limit": 150, "used": 149, "remaining": 1},
        )
        self.assertIn("1 remaining of 150 (149 already used)", prompt)
        self.assertIn(OPEN, prompt)
        self.assertIn("JSON-encode shell command strings once", prompt)
        self.assertNotIn("UNLIMITED budget", prompt)


class ToolPlanTests(unittest.TestCase):
    def test_chat_plan_counts_parallel_history(self) -> None:
        call = {"type": "function", "function": {"name": "PowerShell", "arguments": "{}"}}
        plan = mb.compile_openai_chat_to_prompt({
            "messages": [
                {"role": "user", "content": "Launch a worker"},
                {"role": "assistant", "tool_calls": [call, call]},
                {"role": "tool", "content": "Guide loaded"},
            ],
            "tools": [POWERSHELL],
        })
        self.assertEqual(plan["tool_budget"], {"limit": 150, "used": 2, "remaining": 148})
        self.assertIn("148 remaining of 150 (2 already used)", plan["prompt"])
        self.assertIn("Guide loaded\n\n[Client Tool Continuation]", plan["prompt"])

    def test_responses_plan_uses_original_explicit_history(self) -> None:
        plan = mb.compile_openai_responses_to_prompt({
            "previous_response_id": "resp_example",
            "input": [
                {"role": "user", "content": "Use PowerShell"},
                {"type": "function_call", "name": "PowerShell", "call_id": "call_1", "arguments": "{}"},
                {"type": "function_call", "name": "PowerShell", "role": "user"},
                {"type": "function_call_output", "call_id": "call_1", "output": "guide"},
            ],
            "tools": [POWERSHELL],
        })
        self.assertEqual(plan["tool_budget"], {"limit": 150, "used": 1, "remaining": 149})
        self.assertIn("149 remaining of 150 (1 already used)", plan["prompt"])

    def test_anthropic_continues_after_a_long_tool_result(self) -> None:
        guide = "Orca orchestration guide\n" + "worker-start documentation\n" * 200
        plan = mb.compile_anthropic_messages_to_prompt({
            "messages": [
                {"role": "user", "content": "Launch a worker"},
                {"role": "assistant", "content": [
                    {"type": "tool_use", "name": "PowerShell", "id": "toolu_1", "input": {}},
                ]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_1", "content": guide},
                ]},
            ],
            "tools": [POWERSHELL],
        })
        self.assertEqual(plan["tool_budget"]["remaining"], 149)
        self.assertIn("\n[Client Tool Continuation]", plan["prompt"][-1000:])
        self.assertIn(mb.make_tool_tags(plan["tool_nonce"])[0], plan["prompt"][-500:])

    def test_exhaustion_overrides_a_forced_call_in_the_directive(self) -> None:
        directive = mb.build_tool_protocol_directive(
            [POWERSHELL], nonce=NONCE, mode="forced", forced_name="PowerShell",
            tool_budget={"limit": 150, "used": 151, "remaining": 0},
        )
        self.assertIn("0 remaining of 150 (151 already used)", directive)
        self.assertIn("emit no tool calls", directive)
        self.assertNotIn(OPEN, directive)
        self.assertNotIn("MANDATORY", directive)

    def test_orca_example_decodes_to_a_valid_powershell_command(self) -> None:
        with mock.patch.dict(mb.os.environ, {"ORCA_CLI_COMMAND": "C:/Orca's Tools/orca.exe"}):
            with mock.patch.object(Path, "is_file", return_value=True):
                directive = mb.build_orca_orchestration_directive([POWERSHELL])
        example = next(line for line in directive.splitlines() if line.startswith("Example arguments"))
        payload, _ = json.JSONDecoder().raw_decode(example.split(": ", 1)[1])
        self.assertEqual(payload, {"command": "& 'C:/Orca''s Tools/orca.exe' skills get orchestration"})


class StreamingToolCallBudgetTests(unittest.TestCase):
    def test_cap_in_batch_and_character_streams(self) -> None:
        for chunked in (False, True):
            with self.subTest(chunked=chunked):
                parser = mb.StreamingToolCallParser(NONCE, {"PowerShell"}, max_calls=1)
                emitted = "Opening\n```json\n" + "".join(
                    envelope("PowerShell", {"command": f"secret {i}"}) for i in range(3)
                ) + "\n```\nDone."
                chunks = emitted if chunked else [emitted]
                results = [parser.feed(chunk) for chunk in chunks] + [parser.flush()]
                calls = [call for _, batch in results for call in batch]
                self.assertEqual([call["arguments"]["command"] for call in calls], ["secret 0"])
                self.assertEqual(calls, parser.all_calls)
                self.assertEqual(parser.dropped_call_count, 2)
                self.assertEqual("".join(visible for visible, _ in results), "Opening\nDone.")

    def test_zero_budget_suppresses_complete_and_incomplete_envelopes(self) -> None:
        parser = mb.StreamingToolCallParser(NONCE, max_calls=0)
        self.assertEqual(parser.feed(envelope("PowerShell", {"command": "do not send"})), ("", []))
        self.assertEqual(parser.feed(envelope("PowerShell", {"command": "secret"}, close=False)), ("", []))
        self.assertEqual(parser.flush(), ("", []))
        self.assertEqual(parser.all_calls, [])
        self.assertEqual(parser.dropped_call_count, 2)

    def test_flush_only_uses_an_available_slot_once(self) -> None:
        parser = mb.StreamingToolCallParser(NONCE, max_calls=1)
        self.assertEqual(parser.feed(envelope("PowerShell", {}, close=False)), ("", []))
        self.assertEqual(len(parser.flush()[1]), 1)
        self.assertEqual(parser.flush(), ("", []))
        self.assertEqual(parser.feed(envelope("PowerShell", {})), ("", []))
        self.assertEqual(parser.dropped_call_count, 1)

    def test_unlimited_default_preserves_the_decoded_shell_string(self) -> None:
        command = r'''Write-Output '"C:\folder\test" contains \"' '''
        parser = mb.StreamingToolCallParser(NONCE, {"PowerShell"})
        visible, calls = parser.feed(envelope("powershell", {"command": command}) * 2)
        self.assertEqual(visible, "")
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call["name"], "PowerShell")
            self.assertEqual(call["arguments"]["command"], command)
            self.assertEqual(json.loads(call["arguments_json"])["command"], command)

    def test_undeclared_or_invalid_calls_do_not_consume_budget(self) -> None:
        parser = mb.StreamingToolCallParser(NONCE, {"PowerShell"}, max_calls=1)
        self.assertEqual(parser.feed(envelope("not_a_tool", {"cmd": "sensitive"})), ("", []))
        self.assertEqual(parser.feed(OPEN + "not JSON" + CLOSE), ("", []))
        self.assertEqual(parser.feed(envelope("PowerShell", {"arg": float("nan")})), ("", []))
        self.assertEqual(len(parser.feed(envelope("PowerShell", {}))[1]), 1)
        self.assertEqual(parser.dropped_call_count, 0)


if __name__ == "__main__":
    unittest.main()

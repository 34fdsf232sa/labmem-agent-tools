import sys
import unittest
from pathlib import Path


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tool_policy import tool_budget


class ToolBudgetTests(unittest.TestCase):
    def test_openai_chat_counts_parallel_and_legacy_calls(self):
        call = {"id": "a", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        legacy = {"name": "write", "arguments": "{}"}
        custom = {"id": "b", "type": "custom", "custom": {"name": "edit", "input": "text"}}
        body = {
            "messages": [
                {"role": "assistant", "tool_calls": [call, custom], "function_call": legacy},
                {"role": "assistant", "function_call": legacy},
                {"role": "tool", "tool_call_id": "a", "content": "result", "tool_calls": [call]},
                {"role": "function", "name": "write", "content": "result"},
                {"role": "user", "tool_calls": [call]},
                {"role": "system", "function_call": legacy},
                {"role": "assistant", "reasoning_content": {"tool_calls": [call]}},
                {"role": "assistant", "content": '{"tool_calls": [{"function": {"name": "read"}}]}'},
                {"role": "assistant", "tool_calls": [None, "read", {}, {"type": "web_search", "function": legacy}]},
            ],
            "tools": [{"type": "function", "function": legacy}],
            "examples": [{"role": "assistant", "tool_calls": [call]}],
        }
        self.assertEqual(tool_budget(body, "openai"), {"limit": 150, "used": 3, "remaining": 147})

    def test_anthropic_counts_only_assistant_client_tool_use(self):
        first_call = {"type": "tool_use", "id": "a", "name": "read", "input": {}}
        second_call = {"type": "tool_use", "id": "b", "name": "write", "input": {}}
        body = {
            "system": [{"type": "text", "text": "Example tool_use"}],
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        first_call,
                        second_call,
                        {"type": "thinking", "thinking": first_call},
                        {"type": "redacted_thinking", "data": "tool_use"},
                        {"type": "server_tool_use", "id": "c", "name": "web_search", "input": {}},
                        {"type": "mcp_tool_use", "id": "d", "name": "server_call", "input": {}},
                        {"type": "tool_use", "name": " "},
                    ],
                },
                {"role": "user", "content": [first_call, {"type": "tool_result", "tool_use_id": "a"}]},
                {"role": "assistant", "content": [{"type": "tool_result", "content": [first_call]}]},
                {"role": "assistant", "content": '{"type": "tool_use", "name": "read"}'},
            ],
        }
        self.assertEqual(tool_budget(body, "anthropic"), {"limit": 150, "used": 2, "remaining": 148})

    def test_responses_counts_only_top_level_function_calls(self):
        call = {"type": "function_call", "call_id": "a", "name": "read", "arguments": "{}"}
        body = {
            "input": [
                call,
                {"type": "function_call", "call_id": "b", "name": "write", "arguments": "{}"},
                {"type": "function_call_output", "call_id": "a", "output": [call]},
                {"type": "reasoning", "summary": [call]},
                {"type": "message", "role": "assistant", "content": [call]},
                {"type": "web_search_call", "name": "web_search"},
                {"type": "code_interpreter_call", "name": "code_interpreter"},
                {"type": "mcp_call", "name": "server_call"},
                {"type": "function_call", "role": "user", "name": "read"},
                '{"type": "function_call", "name": "read"}',
                None,
            ],
        }
        self.assertEqual(tool_budget(body, "responses"), {"limit": 150, "used": 2, "remaining": 148})

    def test_gemini_counts_model_function_calls_and_skips_internal_parts(self):
        call = {"functionCall": {"id": "a", "name": "read", "args": {}}}
        body = {
            "systemInstruction": {"parts": [call]},
            "tools": [{"googleSearch": {}}, {"codeExecution": {}}],
            "contents": [
                {"role": "model", "parts": [
                    call,
                    {"function_call": {"name": "write", "args": {}}, "thoughtSignature": "sig"},
                    {"thought": True, **call},
                    {"functionResponse": {"id": "a", "name": "read", "response": {"example": call}}},
                    {"executableCode": {"code": "print('read')"}},
                    {"codeExecutionResult": {"output": "read"}},
                    {"text": '{"functionCall": {"name": "read"}}'},
                ]},
                {"role": "user", "parts": [call]},
                {"role": "tool", "parts": [call]},
            ],
        }
        self.assertEqual(tool_budget(body, "gemini"), {"limit": 150, "used": 2, "remaining": 148})
        self.assertEqual(tool_budget(body, "vertex"), tool_budget(body, "gemini"))

    def test_149_150_and_over_limit_for_each_protocol(self):
        for used, remaining in ((149, 1), (150, 0), (151, 0)):
            calls = [{"name": "read", "id": f"call_{index}"} for index in range(used)]
            histories = {
                "openai": {"messages": [{"role": "assistant", "tool_calls": [
                    {"type": "function", "function": call} for call in calls
                ]}]},
                "anthropic": {"messages": [{"role": "assistant", "content": [
                    {"type": "tool_use", **call} for call in calls
                ]}]},
                "responses": {"input": [{"type": "function_call", **call} for call in calls]},
                "gemini": {"contents": [{"role": "model", "parts": [
                    {"functionCall": call} for call in calls
                ]}]},
            }
            for protocol, body in histories.items():
                with self.subTest(protocol=protocol, used=used):
                    self.assertEqual(tool_budget(body, protocol), {
                        "limit": 150, "used": used, "remaining": remaining,
                    })

    def test_explicitly_fresh_histories(self):
        histories = {
            "openai": {"messages": [{"role": "user", "content": "Start over"}]},
            "anthropic": {"messages": []},
            "responses": {"input": "Start over"},
            "gemini": {"contents": [{"role": "user", "parts": [{"text": "Start over"}]}]},
        }
        for protocol, body in histories.items():
            with self.subTest(protocol=protocol):
                self.assertEqual(tool_budget(body, protocol), {"limit": 150, "used": 0, "remaining": 150})

    def test_local_limit_is_bounded_and_validated(self):
        body = {"input": [{"type": "function_call", "name": "read"}], "limit": 1}
        for configured, limit, remaining in ((20, 20, 19), (500, 150, 149), (-1, 0, 0), (0, 0, 0)):
            with self.subTest(configured=configured):
                self.assertEqual(tool_budget(body, "responses", limit=configured), {
                    "limit": limit, "used": 1, "remaining": remaining,
                })
        self.assertEqual(tool_budget(body, "responses")["limit"], 150)
        for invalid in (True, 1.0, "150", None):
            with self.subTest(invalid=invalid), self.assertRaises(TypeError):
                tool_budget(body, "responses", limit=invalid)

    def test_unknown_protocol_fails(self):
        with self.assertRaises(ValueError):
            tool_budget({}, "unknown")


if __name__ == "__main__":
    unittest.main()

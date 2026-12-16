import copy
import sys
import unittest
from pathlib import Path


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import model_bridge as mb


ERROR_REPLIES = (
    "I seem to be encountering an error. Can I try something else for you?",
    "I encountered an error doing what you asked. Could you try again?",
)
READ_TOOL = {
    "type": "function",
    "function": {
        "name": "read_file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
}


class WebErrorMatchTests(unittest.TestCase):
    def test_exact_replies_and_whitespace_case_variants(self):
        for reply in ERROR_REPLIES:
            variants = (
                reply,
                reply.lower(),
                reply.upper(),
                " \t\r\n" + reply.swapcase() + "\r\n \t",
                "\t \n".join(reply.split()),
                "\u00a0".join(reply.split()),
            )
            for text in variants:
                with self.subTest(text=text):
                    self.assertTrue(mb.is_web_error_reply(text))

    def test_quotes_extra_content_and_near_matches_are_preserved(self):
        for reply in ERROR_REPLIES:
            variants = (
                f'"{reply}"',
                f"`{reply}`",
                f"> {reply}",
                f"```text\n{reply}\n```",
                f"The server said {reply}",
                f"{reply}\nI will read the file next.",
                f"{reply} {reply}",
                reply[:-1],
                reply.replace(".", "!"),
                reply.replace("error", "issue"),
            )
            for text in variants:
                with self.subTest(text=text):
                    self.assertFalse(mb.is_web_error_reply(text))
        for text in ("", " \n\t", "An error occurred.", "I encountered an error.", "发生错误，请重试。"):
            with self.subTest(text=text):
                self.assertFalse(mb.is_web_error_reply(text))

    def test_tool_requests_omit_only_standalone_assistant_errors(self):
        for reply in ERROR_REPLIES:
            variant = " \n" + "\t".join(reply.upper().split()) + "\n"
            for content in (variant, [{"type": "text", "text": variant}]):
                with self.subTest(content=content):
                    body = {
                        "tools": [READ_TOOL],
                        "messages": [
                            {"role": "user", "content": "Read only the requested file."},
                            {"role": "assistant", "content": content},
                            {"role": "assistant", "content": "I will read the requested file."},
                            {"role": "user", "content": "Continue."},
                        ],
                    }
                    original = copy.deepcopy(body)
                    prompt = mb.compile_openai_chat_to_prompt(body)["prompt"]
                    self.assertNotIn(variant, prompt)
                    self.assertEqual(prompt.count("[Model]\n"), 1)
                    self.assertIn("[Model]\nI will read the requested file.", prompt)
                    self.assertIn("[User]\nRead only the requested file.", prompt)
                    self.assertTrue(prompt.endswith("[User]\nContinue."))
                    self.assertEqual(body, original)

    def test_requests_without_active_tools_preserve_errors(self):
        for reply in ERROR_REPLIES:
            for settings in ({}, {"tools": []}, {"tools": [READ_TOOL], "tool_choice": "none"}):
                with self.subTest(reply=reply, settings=settings):
                    prompt = mb.compile_openai_chat_to_prompt({
                        **settings,
                        "messages": [
                            {"role": "user", "content": "Hello"},
                            {"role": "assistant", "content": reply},
                        ],
                    })["prompt"]
                    self.assertIn(f"[Model]\n{reply}", prompt)

    def test_tool_calls_and_accompanying_content_are_preserved(self):
        function = {"name": "read_file", "arguments": '{"path":"requested.txt"}'}
        for reply in ERROR_REPLIES:
            for calls in (
                {"tool_calls": [{"id": "read_one", "type": "function", "function": function}]},
                {"function_call": function},
            ):
                with self.subTest(reply=reply, calls=calls):
                    plan = mb.compile_openai_chat_to_prompt({
                        "tools": [READ_TOOL],
                        "messages": [
                            {"role": "user", "content": "Read requested.txt"},
                            {"role": "assistant", "content": reply, **calls},
                        ],
                    })
                    self.assertIn(f"[Model]\n{reply}\n[Assistant Tool Call", plan["prompt"])
                    self.assertIn('name=read_file]\n{"path":"requested.txt"}', plan["prompt"])
                    self.assertEqual(plan["tool_budget"]["used"], 1)

    def test_other_roles_and_assistant_context_are_preserved(self):
        for reply in ERROR_REPLIES:
            for role, label in (("system", "System Instruction"), ("developer", "System Instruction"),
                                ("user", "User"), ("tool", "Tool"), ("function", "Tool")):
                with self.subTest(reply=reply, role=role):
                    prompt = mb.compile_openai_chat_to_prompt({
                        "tools": [READ_TOOL],
                        "messages": [
                            {"role": role, "content": reply},
                            {"role": "user", "content": "Continue"},
                        ],
                    })["prompt"]
                    expected = f"[{label}]\n"
                    if role in ("tool", "function"):
                        expected += "[Tool Result]\n"
                    self.assertIn(expected + reply, prompt)
            for content, expected in (
                (f'"{reply}"', f'"{reply}"'),
                (reply + "\nMore context.", reply + "\nMore context."),
                ([{"type": "text", "text": reply}, {"type": "text", "text": " More context."}],
                 reply + " More context."),
                ("Host tool returned an error with exit code 1.", "Host tool returned an error with exit code 1."),
            ):
                with self.subTest(content=content):
                    prompt = mb.compile_openai_chat_to_prompt({
                        "tools": [READ_TOOL],
                        "messages": [{"role": "assistant", "content": content}],
                    })["prompt"]
                    self.assertIn(f"[Model]\n{expected}", prompt)

    def test_error_text_with_an_attachment_is_preserved(self):
        image_url = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
        for reply in ERROR_REPLIES:
            with self.subTest(reply=reply):
                plan = mb.compile_openai_chat_to_prompt({
                    "tools": [READ_TOOL],
                    "messages": [{
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": reply},
                            {"type": "image_url", "image_url": {"url": image_url}},
                        ],
                    }],
                })
                self.assertIn(f"[Model]\n{reply}", plan["prompt"])
                self.assertIn("[Attached Image #1", plan["prompt"])
                self.assertEqual(len(plan["media_items"]), 1)

    def test_filtering_keeps_tool_result_and_continuation(self):
        for reply in ERROR_REPLIES:
            with self.subTest(reply=reply):
                plan = mb.compile_openai_chat_to_prompt({
                    "functions": [READ_TOOL["function"]],
                    "messages": [
                        {"role": "user", "content": "Read requested.txt"},
                        {"role": "assistant", "function_call": {
                            "name": "read_file", "arguments": '{"path":"requested.txt"}',
                        }},
                        {"role": "function", "name": "read_file", "content": "file contents"},
                        {"role": "assistant", "content": reply},
                    ],
                })
                self.assertNotIn(reply, plan["prompt"])
                self.assertIn("[Assistant Tool Call name=read_file]", plan["prompt"])
                self.assertIn("[Tool]\n[Tool Result name=read_file]\nfile contents", plan["prompt"])
                self.assertIn("[Client Tool Continuation]", plan["prompt"])
                self.assertEqual(plan["tool_budget"]["used"], 1)

    def test_web_error_retry_requests_one_scoped_host_step_without_repeating_effects(self):
        prompt = mb.build_tool_drift_retry_prompt(
            "Read only requested.txt. The earlier write completed.",
            nonce="deadbeef1234",
            drift_reason="web_error_reply",
            already_emitted_text="I am continuing the task.",
            attempt=2,
        )
        self.assertTrue(prompt.startswith("Read only requested.txt. The earlier write completed.\n\n"))
        self.assertIn("Retry #2", prompt)
        self.assertIn("returned a standalone Gemini web error reply", prompt)
        self.assertIn("next single concrete step", prompt)
        self.assertIn("user's authorized scope", prompt)
        self.assertIn("actual host tool from the supplied definitions", prompt)
        self.assertIn("Do not repeat completed side effects", prompt)
        self.assertIn("check its status before deciding what remains to do", prompt)
        self.assertIn("Continue without repeating it.\nI am continuing the task.", prompt)
        self.assertIn("<agx_call_deadbeef1234>", prompt)
        self.assertIn("</agx_call_deadbeef1234>", prompt)
        self.assertIn("stop for the result", prompt)

    def test_web_error_retry_respects_exhausted_tool_budget(self):
        prompt = mb.build_tool_drift_retry_prompt(
            "Read only requested.txt.",
            nonce="deadbeef1234",
            drift_reason="web_error_reply",
            tool_budget={"limit": 150, "used": 150, "remaining": 0},
        )
        self.assertIn("0 remaining of 150", prompt)
        self.assertIn("within the client-tool budget", prompt)
        self.assertIn("Finish using the available results", prompt)
        self.assertNotIn("emit its envelope now", prompt)


if __name__ == "__main__":
    unittest.main()

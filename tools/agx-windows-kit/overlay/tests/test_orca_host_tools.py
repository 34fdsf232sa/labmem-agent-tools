import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import model_bridge as mb


class OrcaHostToolTests(unittest.TestCase):
    def test_shell_tools_discover_real_orca_lifecycle(self):
        with mock.patch.object(Path, 'is_file', return_value=True):
            directive = mb.build_tool_protocol_directive(
                [{'name':'execute','parameters':{'type':'object'}}], nonce='123abc')
        self.assertIn('skills get orchestration', directive)
        self.assertIn('worker-start', directive)
        self.assertIn('not an Orca agent ID', directive)

    def test_no_shell_does_not_claim_host_control(self):
        self.assertEqual(mb.build_orca_orchestration_directive([{'name':'read_file'}]), '')

    def test_uninstalled_orca_is_not_advertised(self):
        with mock.patch.object(Path, 'is_file', return_value=False):
            self.assertEqual(mb.build_orca_orchestration_directive([{'name':'Bash'}]), '')

    def test_screenshot_fake_budget_triggers_correction(self):
        text = '目前当前执行环境对可用工具和调用次数有限制，本地尚未直接拉起新的编排会话。'
        self.assertEqual(mb.detect_tool_drift_reason(text, has_valid_tool_calls=False), 'fake_tool_budget')
        self.assertEqual(mb.detect_tool_drift_reason(text, has_valid_tool_calls=True), '')

    def test_chinese_zero_remaining_limit_is_not_a_real_host_error(self):
        text = '当前工具调用次数已达上限（0 剩余），本轮无法继续直接发起新的 PowerShell / Agent 工具调用。'
        self.assertEqual(mb.detect_tool_drift_reason(text, has_valid_tool_calls=False), 'fake_tool_budget')


if __name__ == '__main__':
    unittest.main()

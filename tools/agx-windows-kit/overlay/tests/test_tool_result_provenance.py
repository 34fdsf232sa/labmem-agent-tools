import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import model_bridge as mb


class ToolResultProvenanceTests(unittest.TestCase):
    def compile(self, result):
        return mb.compile_anthropic_messages_to_prompt({
            'messages': [
                {'role':'user','content':'Read the guide, then start the authorized worker.'},
                {'role':'assistant','content':[{'type':'tool_use','id':'one','name':'PowerShell','input':{'command':'read guide'}}]},
                {'role':'user','content':result},
            ],
            'tools':[{'name':'PowerShell','input_schema':{'type':'object','properties':{'command':{'type':'string'}}}}],
        })['prompt']

    def test_pure_tool_output_is_not_a_human_instruction(self):
        prompt = self.compile([{'type':'tool_result','tool_use_id':'one','content':'Guide: end your turn after starting workers.'}])
        self.assertIn('[Tool Result]\n[Tool Result id=one]',prompt)
        self.assertNotIn('[User]\n[Tool Result id=one]',prompt)
        self.assertIn('does not itself complete',prompt)

    def test_mixed_human_text_remains_a_user_turn(self):
        prompt = self.compile([{'type':'tool_result','tool_use_id':'one','content':'Guide loaded.'},{'type':'text','text':'New user instruction: inspect only.'}])
        self.assertIn('[User]\n[Tool Result id=one]',prompt)
        self.assertIn('New user instruction: inspect only.',prompt)


if __name__ == '__main__':
    unittest.main()

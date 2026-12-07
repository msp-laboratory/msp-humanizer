import sys
import unittest
from pathlib import Path
import tempfile
import json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"adapters"))
import execute

def stream(*rows):
    return "\n".join(json.dumps(r) for r in rows).encode()

class AdapterTests(unittest.TestCase):
    def test_codex_events(self):
        self.assertEqual(execute.events(stream({"type":"thread.started","thread_id":"a"},{"type":"turn.completed"}),"codex"),("a",None))
    def test_codex_failure(self):
        with self.assertRaises(ValueError):
            execute.events(stream({"type":"thread.started","thread_id":"a"},{"type":"turn.failed"}),"codex")
    def test_claude_events(self):
        self.assertEqual(execute.events(stream({"type":"result","subtype":"success","is_error":False,"session_id":"b","result":"текст"}),"claude-code"),("b","текст"))
    def test_claude_failure(self):
        with self.assertRaises(ValueError):
            execute.events(stream({"type":"result","subtype":"error","is_error":True,"session_id":"b"}),"claude-code")
    def test_duplicate_sessions(self):
        with self.assertRaises(ValueError):
            execute.events(stream({"type":"thread.started","thread_id":"a"},{"type":"thread.started","thread_id":"b"},{"type":"turn.completed"}),"codex")
    def test_command_safety(self):
        cmd=execute.command("codex","codex","model",Path("last.txt"))
        self.assertIn("read-only",cmd)
        self.assertIn("--ephemeral",cmd)
        self.assertNotIn("--yolo",cmd)
        self.assertEqual(cmd[-1],"-")
        cmd=execute.command("claude-code","claude","model",Path("last.txt"))
        self.assertIn("--strict-mcp-config",cmd)
        self.assertIn("plan",cmd)
        self.assertNotIn("Bash",",".join(cmd))
    def test_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp)
            hashes=execute.stage(work,"codex",execute.runner.ROOT.parent)
            self.assertEqual(set(hashes),set(execute.SKILL_FILES))
            self.assertTrue((work/".agents/skills/msp-humanizer/SKILL.md").is_file())
            with self.assertRaises(FileExistsError):
                execute.stage(work,"codex",execute.runner.ROOT.parent)

if __name__=="__main__":
    unittest.main()

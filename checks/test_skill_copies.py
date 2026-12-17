import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class SkillCopiesTest(unittest.TestCase):
    """Claude Code reads .claude/skills and Codex reads .agents/skills: both must hold the same skills, word for word."""

    def test_both_skill_folders_match(self):
        claude, agents = ROOT / '.claude' / 'skills', ROOT / '.agents' / 'skills'
        files = lambda base: {path.relative_to(base) for path in base.rglob('*') if path.is_file()}
        self.assertEqual(files(claude), files(agents))
        for name in files(claude):
            self.assertEqual((claude / name).read_bytes(), (agents / name).read_bytes(), f'{name} differs; edit both copies')


if __name__ == '__main__':
    unittest.main()

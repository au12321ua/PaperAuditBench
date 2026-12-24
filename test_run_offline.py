"""Synthetic controller tests, no login, networking or real model calls."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import bench
from scripts import run_offline as runner


class RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.case = self.base/'case'
        self.dest = self.base/'records'
        self.dest.mkdir()
        self.case.mkdir()
        (self.case/'prompt.txt').write_bytes('合成测试\r\n'.encode())

    def execute(self, code):
        with patch.object(runner, 'command', return_value=[sys.executable, '-c', code]):
            runner.execute(self.case, self.dest, [], dict(cwd=self.case, env={'HOME': str(self.base)}))

    def test_exact_answer(self):
        self.execute("import sys; open('../final.txt','wb').write(sys.stdin.buffer.read())")
        raw = self.dest/'report.txt'
        self.assertEqual(raw.read_bytes(), (self.case/'prompt.txt').read_bytes())
        self.assertEqual(bench.digest(raw), bench.read(self.dest/'execution.json')['sha256'])
        with self.assertRaises(FileExistsError):
            self.execute("raise SystemExit(1)")

    def test_failure(self):
        self.execute('raise SystemExit(8)')
        self.assertEqual(bench.read(self.dest/'execution.json')['exit_code'], 8)
        self.assertFalse((self.dest/'report.txt').exists())
        self.assertTrue((self.dest/'failure.txt').exists())

    def test_timeout(self):
        with patch.object(runner, 'LIMIT', 0.1):
            self.execute('import time; time.sleep(15)')
        self.assertIn('预算', (self.dest/'failure.txt').read_text())

    def test_bounds_and_config(self):
        for ids in ([], ['01', '01'], ['21'], bench.IDS[:6]):
            with self.assertRaises(ValueError):
                runner.verify(self.dest, ids)
        cfg = runner.config(self.case, '/usr/bin/codex')
        self.assertIn('approval_policy = "never"', cfg)
        self.assertIn('memories = false', cfg)
        self.assertIn('[permissions.audit.network]\nenabled = false', cfg)
        self.assertIn('web_search = "disabled"', cfg)
        self.assertNotIn(str(bench.ROOT), cfg)

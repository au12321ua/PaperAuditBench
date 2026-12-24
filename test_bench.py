"""Synthetic fixtures only. The tests never invoke an agent or open real papers."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bench
import score


class BenchTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        for mod in (bench, score):
            change = patch.object(mod, 'ROOT', self.root)
            change.start()
            self.addCleanup(change.stop)
        (self.root/'dataset').mkdir()
        (self.root/'prompts').mkdir()
        manifest = '文件\tSHA256\n'
        for mode in bench.MODES:
            (self.root/f'prompts/{mode}.txt').write_text(mode)
        for i in bench.IDS:
            for name in [f'{i}/paper.pdf', f'{i}/materials/note']:
                file = self.root/'.local/inputs'/name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(name)
                manifest += f'{name}\t{bench.digest(file)}\n'
        (self.root/'dataset/files.tsv').write_text(manifest)
        self.key = self.root/'source'
        self.key.mkdir()
        truth = 'id\t组别\t标题\n'
        for i in bench.IDS:
            truth += f"{i}\t{'撤稿' if int(i) % 2 else '对照'}\t合成 {i}\n"
        (self.key/'manifest.tsv').write_text(truth)
        bench.write(self.root/'dataset/key-hashes.json', bench.key_hash(self.key))
        self.run = bench.run_path('synthetic')
        with patch.object(bench.subprocess, 'check_output', side_effect=['abc','']):
            bench.start(self.run, 'offline')
        config = bench.read(self.run/'config.json')
        config.update(dict.fromkeys(bench.FIELDS, 'synthetic'))
        (self.run/'config.json').write_text(bench.json.dumps(config))
        for i in bench.IDS:
            if i in ['07', '08']:
                (self.run/i/'failure.txt').write_text('timeout')
                continue
            n = {'01': 4, '02': 1, '03': 1, '04': 1, '05': 4, '06': 1}.get(i, 0)
            text = '严重问题\n' if n else '证据不足\n'
            text += ''.join(f'## 问题 {k} 示例 {k}\n证据\n' for k in range(1, n+1))
            (self.run/i/'report.txt').write_text(text)

    def seal(self):
        bench.write(self.run/'sealed.json', bench.snapshot(self.run))

    def test_single_case(self):
        for mode in bench.MODES:
            with patch.object(bench.tempfile, 'mkdtemp', return_value=str(self.root/mode)):
                case = bench.prepare(mode, '01')
                self.assertEqual((case/'paper.pdf').read_text(), '01/paper.pdf')
                self.assertEqual((case/'prompt.txt').read_text(), mode)
                self.assertEqual((case/'materials').exists(), mode == 'offline')
                self.assertFalse((case/'02').exists())
        (self.root/'.local/inputs/01/paper.pdf').write_text('changed')
        with self.assertRaises(ValueError):
            bench.check_inputs('offline')

    def test_seal_and_key(self):
        with self.assertRaises(FileNotFoundError):
            bench.reveal(self.run, self.key)
        self.seal()
        (self.key/'manifest.tsv').write_text('changed')
        with self.assertRaises(ValueError):
            bench.reveal(self.run, self.key)
        (self.run/'03/report.txt').write_text('changed')
        with self.assertRaises(ValueError):
            bench.verified(self.run)
        (self.run/'03/failure.txt').write_text('changed')
        with self.assertRaises(ValueError):
            bench.snapshot(self.run)

    def test_review(self):
        self.seal()
        bench.reveal(self.run, self.key)
        with self.assertRaises(ValueError):
            score.calculate(self.run)
        labels = {'01': ['误报', '目标命中', '重复', '无法裁定'], '02': ['误报'],
                  '03': ['目标命中'], '04': ['其他成立'], '05': ['误报']*3 + ['目标命中'],
                  '06': ['无法裁定']}
        for i in bench.IDS:
            p = self.run/i/'verdict.json'
            record = bench.read(p)
            self.assertEqual(len(record['items']), len(labels.get(i, [])))
            for item, label in zip(record['items'], labels.get(i, [])):
                item.update(verdict=label, reason='模拟判定')
                if label == '重复':
                    item.update(same_as=2)
            record.update(note='合成记录')
            p.write_text(bench.json.dumps(record))
        data = score.calculate(self.run)
        m = data['metrics']
        for k, n in [('1',1), ('3',2), ('All',3)]:
            self.assertEqual(m['Recall@'+k], score.ratio(n,10))
        self.assertEqual(m['Precision'], score.ratio(4,9))
        self.assertEqual(m['对照论文误报率'], score.ratio(1,7))
        self.assertEqual(m['每篇平均误报数'], score.ratio(5,18))
        self.assertEqual(m['运行失败'], ['07','08'])
        self.assertIn('07/failure.txt', score.markdown(self.run, data))
        self.assertIsNone(score.ratio(0,0)['value'])
        p = self.run/'01/verdict.json'
        record = bench.read(p)
        record['items'][2]['same_as'] = 4
        p.write_text(bench.json.dumps(record))
        with self.assertRaises(ValueError):
            score.calculate(self.run)


if __name__ == '__main__':
    unittest.main()

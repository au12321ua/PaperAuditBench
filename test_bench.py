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
            self.report(i, ['严重'] * n)

    def report(self, i, severities):
        decision = '严重问题' if '严重' in severities else '仅非严重问题' if severities else '证据不足'
        text = decision + '\n' + ''.join(
            f'## 问题 {k} 【{severity}】示例 {k}\n证据\n'
            for k, severity in enumerate(severities, 1))
        (self.run/i/'report.txt').write_text(text)

    def seal(self):
        bench.write(self.run/'sealed.json', bench.snapshot(self.run))

    def test_protocol_version(self):
        p = self.run/'config.json'
        config = bench.read(p)
        self.assertEqual(config['protocol_version'], '2.2')
        del config['protocol_version']
        p.write_text(bench.json.dumps(config))
        with self.assertRaisesRegex(ValueError, '协议版本'):
            bench.snapshot(self.run)

    def test_protocol_example(self):
        example = Path(__file__).with_name('protocol.md').read_text(encoding='utf-8')
        record = bench.json.loads(example.split('```json\n')[1].split('```')[0])
        case = self.run/'02'
        (case/'report.txt').write_text('严重问题\n## 问题 1 【严重】均值有误\n## 问题 2 【非严重】示例总数有误')
        bench.write(case/'verdict.json', record)
        metrics = score.summarize([score.review(case, False)])
        self.assertEqual(metrics['非严重问题正确排除率'], score.ratio(1, 2))
        self.assertEqual(metrics['非严重问题夸大率'], score.ratio(1, 2))
        self.assertEqual(metrics['Precision'], score.ratio(0, 1))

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

    def judge(self, labels):
        for i in bench.IDS:
            p = self.run/i/'verdict.json'
            record = bench.read(p)
            self.assertEqual(len(record['items']), len(labels.get(i, [])))
            for item, label in zip(record['items'], labels.get(i, [])):
                item.update(verdict=label, reason='模拟判定')
                if score.TRUTH.get(label) == item['severity']:
                    item.update(impact_ok=True)
                if label == '重复':
                    item.update(same_as=2)
            record.update(note='合成记录')
            p.write_text(bench.json.dumps(record))

    def test_review(self):
        self.seal()
        bench.reveal(self.run, self.key)
        with self.assertRaises(ValueError):
            score.calculate(self.run)
        self.judge({'01': ['不成立', '目标错误', '重复', '无法裁定'], '02': ['不成立'],
                    '03': ['目标错误'], '04': ['其他严重'], '05': ['不成立']*3 + ['目标错误'],
                    '06': ['无法裁定']})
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


    def test_two_severities(self):
        self.report('01', ['严重', '非严重', '非严重'])
        self.report('02', ['非严重', '非严重', '非严重'])
        self.report('03', ['非严重'])
        self.report('04', ['严重', '非严重'])
        self.report('05', ['严重', '严重'])
        self.report('06', ['严重', '严重'])
        self.seal()
        bench.reveal(self.run, self.key)
        self.judge({'01': ['目标错误', '非严重', '重复'],
                    '02': ['非严重', '不成立', '无法裁定'],
                    '03': ['目标错误'], '04': ['非严重', '其他严重'],
                    '05': ['非严重', '目标错误'], '06': ['不成立', '无法裁定']})
        data = score.calculate(self.run)
        m = data['metrics']
        self.assertEqual(data['matrix'], {
            '严重': {'严重': 2, '非严重': 2}, '非严重': {'严重': 2, '非严重': 2},
            '不成立': {'严重': 1, '非严重': 1}, '无法裁定': {'严重': 1, '非严重': 1}})
        self.assertEqual(m['目标发现率'], score.ratio(3, 10))
        self.assertEqual(m['Recall@All'], score.ratio(2, 10))
        self.assertEqual(m['Recall@1'], score.ratio(1, 10))
        self.assertEqual(m['发现目标但未命中'], ['03'])
        self.assertEqual(m['报警但未命中'], [])
        self.assertEqual(m['报警漏检率'], score.ratio(8, 10))
        self.assertEqual(m['Precision'], score.ratio(2, 5))
        self.assertEqual(m['每篇平均误报数'], score.ratio(3, 18))
        self.assertEqual(m['非严重问题正确排除率'], score.ratio(2, 4))
        self.assertEqual(m['非严重问题夸大率'], score.ratio(2, 4))
        self.assertEqual(m['严重问题低估率'], score.ratio(2, 4))
        self.assertEqual(m['报告真实非严重错误的篇数'], 4)
        self.assertEqual(m['非严重报告不成立条数'], 1)
        self.assertEqual(m['仅非严重问题'], ['02', '03'])
        self.assertEqual(m['对照论文误报率'], score.ratio(0, 7))
        self.assertEqual(m['已返回对照中含严重误报的比例'], score.ratio(2, 9))
        self.assertEqual(m['重复条数'], 1)
        self.assertEqual(data['papers'][2]['first_found'], 1)
        self.assertIsNone(data['papers'][2]['first_hit'])
        md = score.markdown(self.run, data)
        self.assertIn('非严重→目标错误', md)
        self.assertIn('| 非严重 | 2 | 2 |', md)

    def test_impact_required(self):
        self.report('01', ['严重', '非严重'])
        case = self.run/'01'
        p = case/'verdict.json'
        record = bench.template(case)
        for item, label in zip(record['items'], ['目标错误', '非严重']):
            item.update(verdict=label, reason='错误成立，影响论证不足')
        record.update(note='未能说明影响')
        p.write_text(bench.json.dumps(record))
        with self.assertRaisesRegex(ValueError, '影响论证'):
            score.review(case, True)
        for item in record['items']:
            item['impact_ok'] = False
        p.write_text(bench.json.dumps(record))
        m = score.summarize([score.review(case, True)])
        self.assertEqual(m['目标发现率'], score.ratio(1, 1))
        self.assertEqual(m['Recall@All'], score.ratio(0, 1))
        self.assertEqual(m['非严重问题正确排除率'], score.ratio(0, 1))
        self.assertEqual(m['非严重问题夸大率'], score.ratio(0, 1))
        self.assertEqual(m['严重误报条数'], 1)
        self.assertEqual(m['非严重分级一致但论证不足条数'], 1)
        with self.assertRaisesRegex(ValueError, '对照组'):
            score.review(case, False)

    def test_no_findings(self):
        for i in bench.IDS[:6]:
            self.report(i, [])
        (self.run/'02'/'report.txt').write_text('未发现\n核查了公式')
        self.seal()
        bench.reveal(self.run, self.key)
        self.judge({})
        m = score.calculate(self.run)['metrics']
        self.assertEqual(m['未发现'], ['02'])
        self.assertEqual(m['对照论文误报率'], score.ratio(0, 9))
        self.assertEqual(m['目标发现率'], score.ratio(0, 10))
        for name in ['Precision', '非严重问题正确排除率', '非严重问题夸大率', '严重问题低估率']:
            self.assertEqual(m[name], score.ratio(0, 0))

    def test_decision_and_mapping(self):
        case = self.run/'02'
        p = case/'verdict.json'
        (case/'report.txt').write_text('仅非严重问题\n## 问题 1 示例\n只是笔误')
        record = bench.template(case)
        item = record['items'][0]
        self.assertEqual(item['severity'], '')
        item.update(verdict='非严重', reason='局部笔误', impact_ok=True)
        p.write_text(bench.json.dumps(record))
        with self.assertRaisesRegex(ValueError, '未完成复核'):
            score.review(case, False)
        item.update(severity='非严重')
        p.write_text(bench.json.dumps(record))
        with self.assertRaisesRegex(ValueError, 'format_note'):
            score.review(case, False)
        record.update(format_note='根据首行与正文补录分级')
        p.write_text(bench.json.dumps(record))
        self.assertEqual(score.review(case, False)['decision'], '仅非严重问题')
        for decision in ('严重问题', '未发现', '证据不足'):
            record.update(decision=decision)
            p.write_text(bench.json.dumps(record))
            with self.assertRaisesRegex(ValueError, '不一致'):
                score.review(case, False)
        record.update(decision='严重问题')
        item.update(severity='严重')
        p.write_text(bench.json.dumps(record))
        with self.assertRaisesRegex(ValueError, '不适用'):
            score.review(case, False)


if __name__ == '__main__':
    unittest.main()

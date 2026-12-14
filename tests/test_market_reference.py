import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import market_reference as public


TODAY = dt.date(2027, 6, 12)
PATH = '202706/t20270610_1000001.htm'
TITLE = '2027年6月中国农产品供需形势分析（CASDE-No.999）'
LIST = f"""<a title="{TITLE}" href="./{PATH}">
<span class="title">{TITLE}</span><span>2027-06-10</span></a>"""
HTML = f"""<h1>{TITLE}</h1><div>中国食糖供需平衡表</div>
<table><tr><th>2025/26</th><th>2026/27 （6月估计）</th>
<th>2027/28 （5月预测）</th><th>2027/28 （6月预测）</th></tr>
<tr><td>万吨</td></tr><tr><td>元 / 吨（ yuan per ton ）</td></tr>
<tr><td>国内食糖价格</td><td>4800</td><td>4800-5000</td><td>4500—4900</td>
<td>4400-4800</td></tr></table>"""


class SugarReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / 'sugar.json'

    def test_nested_title_and_second_column_range(self):
        with patch.object(public, 'download', side_effect=[LIST, HTML]) as source:
            self.assertEqual(public.refresh(TODAY, self.file), '已更新')
            self.assertEqual([call.args[0] for call in source.call_args_list], ['', PATH])
        row = public.latest(TODAY, self.file)
        self.assertEqual(row['previous'], [4500, 4900])
        self.assertEqual((row['period'], row['low'], row['high']), ('2027/28', 4400, 4800))
        with patch.object(public, 'download', side_effect=AssertionError):
            self.assertEqual(public.refresh(TODAY, self.file), '沿用本期')

    def test_competing_entries_and_dates(self):
        other = LIST.replace('1000001', '1000002')
        external = LIST.replace('./', 'https://example.invalid/')
        malformed = LIST.replace('202706/', '202705/')
        future = LIST.replace('t20270610', 't20270615')
        with patch.object(public, 'download', side_effect=[external+malformed+future+LIST+LIST+other,
                                                           '<p>没有可核对的表格</p>', HTML]) as source:
            result = public.verify(TODAY)
            self.assertEqual(source.call_count, 3)
        self.assertEqual(result['path'], '202706/t20270610_1000002.htm')
        self.assertFalse(self.file.exists())

    def test_bad_units_dates_and_ambiguous_rows(self):
        for bad in [HTML.replace('元 / 吨', '美元 / 吨'), HTML.replace('4400-4800', '5400-4800'),
                    HTML.replace('2027年6月', '2027年4月'), HTML.replace('6月预测', '8月预测'),
                    HTML.replace('2027/28', '2027/26'), HTML+HTML]:
            with self.subTest(html=bad), self.assertRaises(ValueError):
                public.parse(bad, PATH, TODAY)

    def test_first_new_crop_has_no_previous_forecast(self):
        first = HTML.replace('2027/28 （5月预测）', '2026/27 （6月估计）')
        row = public.parse(first, PATH, TODAY)
        self.assertIsNone(row['previous'])
        import operator_analysis
        cards = {}
        def add(scene, *_, **data):
            cards[scene] = data
        with patch.object(public, 'latest', return_value=row):
            operator_analysis.market(add, [], {}, [], [['', '', '', '白砂糖', '']], TODAY, TODAY, TODAY)
        self.assertEqual(cards[29]['status'], '样本不足')
        self.assertIn('没有同年度', cards[29]['evidence'])
        self.assertIn('4,400', cards[29]['fact'])

    def test_forbidden_does_not_retry_or_replace(self):
        old = json.dumps(public.BASE).encode()
        self.file.write_bytes(old)
        other = LIST.replace('1000001', '1000002')
        with patch.object(public, 'download', side_effect=[LIST+other, PermissionError('403')]) as source:
            self.assertIn('保留', public.refresh(TODAY, self.file))
            self.assertEqual(source.call_count, 2)
        self.assertEqual(self.file.read_bytes(), old)

    def test_conflict_and_write_failure_keep_last_valid_record(self):
        self.file.write_text(json.dumps(public.parse(HTML, PATH, TODAY)), encoding='utf8')
        old = self.file.read_bytes()
        with patch.object(public, 'download', side_effect=[LIST, HTML.replace('4400', '4300')]):
            self.assertIn('保留', public.refresh(TODAY, self.file, force=True))
        self.assertEqual(self.file.read_bytes(), old)
        self.file.write_text(json.dumps(public.BASE), encoding='utf8')
        with patch.object(public, 'download', side_effect=[LIST, HTML]), \
             patch.object(public.os, 'replace', side_effect=OSError):
            self.assertIn('保留', public.refresh(TODAY, self.file))
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
        self.assertEqual(json.loads(self.file.read_text(encoding='utf8')), public.BASE)

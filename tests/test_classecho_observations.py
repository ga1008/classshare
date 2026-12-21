"""Anonymous offline pilot observations. All samples are generated in memory."""
import io
import unittest

from tools.classecho_lab.pilot_observations import COLUMNS, evaluate


def sample(n=10, reverse=True, risk="无", fallback="0", outcome="完成"):
    lines = [",".join(COLUMNS)]
    for lesson in (1, 2):
        groups = ("手动", "助教") if lesson == 1 or not reverse else ("助教", "手动")
        for group in groups:
            for i in range(n):
                manual = group == "手动"
                special = not manual and lesson == 2 and i == 0
                lines.append(f"{lesson},{group},提示,{1000 if manual else 750},0,0,0,"
                             f"{fallback if special else '0'},{outcome if special else '完成'},{risk if special else '无'}")
    return io.StringIO("\n".join(lines))


class ObservationTests(unittest.TestCase):
    def test_only_comparable_crossover(self):
        for n, reverse in ((9, True), (11, False)):
            self.assertEqual(evaluate(sample(n, reverse))["任务"]["提示"]["观察"], "继续采样")
        self.assertEqual(evaluate(sample())["任务"]["提示"]["观察"], "达到操作目标")
        self.assertEqual(evaluate(sample(risk="误播"))["后续"], "暂停试点")

    def test_fallbacks_and_missing_delivery_denominators(self):
        d = evaluate(sample(fallback="1", outcome="未完成"))["任务"]["提示"]
        self.assertEqual(d["助教"]["样本"], 20)
        self.assertEqual(d["助教"]["转人工次数"], 1)
        self.assertEqual(d["观察"], "需复盘")
        source = io.StringIO(",".join(COLUMNS)+"\n1,助教,抽答,1300,2,0,0,0,口头,无")
        self.assertIsNone(evaluate(source)["任务"]["抽答"]["助教"]["展示比例"])

    def test_reject_free_text_and_bad_values(self):
        for content in (",姓名", "\n1,助教,计时,12,1,1,1,1,完成,备注", "\n1,助教,提示,-1,2,0,0,0,完成,无"):
            with self.assertRaises(ValueError):
                evaluate(io.StringIO(",".join(COLUMNS)+content))
        self.assertEqual(evaluate(io.StringIO(",".join(COLUMNS)))["后续"], "尚未采样")

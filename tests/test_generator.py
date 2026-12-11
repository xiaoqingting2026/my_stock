import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "generate_report.py"
SPEC = importlib.util.spec_from_file_location("generate_report", MODULE_PATH)
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)


def bars_for_bottom(latest_low):
    lows = [10, 9, 8, 9, 10, 10, latest_low, latest_low + 1, latest_low + 1.5]
    highs = [11, 10, 10, 11, 12, 11, latest_low + 2, latest_low + 3, latest_low + 4]
    closes = [low + .5 for low in lows]
    closes[-1] = highs[6] + 1
    return [
        {"date": f"2026-01-{index + 1:02d}", "low": low, "high": high, "close": close}
        for index, (low, high, close) in enumerate(zip(lows, highs, closes))
    ]


class SignalTests(unittest.TestCase):
    def test_detects_first_buy_after_a_lower_low(self):
        signal = report.find_signal(bars_for_bottom(7))
        self.assertEqual(signal["signal"], "一买")

    def test_detects_second_buy_after_a_higher_low(self):
        signal = report.find_signal(bars_for_bottom(9))
        self.assertEqual(signal["signal"], "二买")

    def test_detects_third_buy_after_breakout_and_retest(self):
        highs = [8, 9, 10, 9, 10.5, 11, 12, 11, 11.5, 12]
        lows = [7, 8, 8.5, 8.7, 9, 10, 10.2, 10.6, 10.4, 10.5]
        closes = [7.5, 8.5, 9.5, 8.9, 10, 10.5, 11.5, 10.8, 11, 11.8]
        bars = [
            {"date": f"2026-01-{index + 1:02d}", "low": low, "high": high, "close": close}
            for index, (low, high, close) in enumerate(zip(lows, highs, closes))
        ]
        signal = report.find_signal(bars)
        self.assertEqual(signal["signal"], "三买")

    def test_groups_industry_candidates(self):
        result = report.top_industries([
            {"industry": "医药制造业"},
            {"industry": "医药制造业"},
            {"industry": "食品制造业"},
        ])
        self.assertEqual(result[0], {"name": "医药制造业", "count": 2})


if __name__ == "__main__":
    unittest.main()

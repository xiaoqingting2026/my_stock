import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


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

    def test_sina_fallback_reads_quotes_when_eastmoney_is_unavailable(self):
        sina_rows = [{
            "symbol": "sh600000",
            "code": "600000",
            "name": "浦发银行",
            "trade": "10.5",
            "changepercent": "1.2",
            "amount": "1000000",
            "nmc": "5000000",
        }]
        with patch.object(report, "fetch_eastmoney_universe", side_effect=RuntimeError("upstream unavailable")), \
                patch.object(report, "request_payload", return_value=sina_rows):
            stocks, source = report.fetch_stock_universe()
        self.assertEqual(source, "新浪财经备用源")
        self.assertEqual(stocks[0]["code"], "600000")
        self.assertEqual(stocks[0]["provider"], "sina")
        self.assertEqual(stocks[0]["float_cap"], 5_000_000_000_000)

    def test_partial_eastmoney_universe_falls_back_to_full_sina_list(self):
        primary = [{"code": f"{index:06d}"} for index in range(report.MIN_A_SHARE_UNIVERSE - 1)]
        backup = [{"code": "600000", "name": "浦发银行"}]
        with patch.object(report, "fetch_eastmoney_universe", return_value=primary), \
                patch.object(report, "fetch_sina_universe", return_value=backup):
            stocks, source = report.fetch_stock_universe()
        self.assertEqual(source, "新浪财经备用源")
        self.assertEqual(stocks, backup)

    def test_sina_daily_bars_parse_and_calculate_change(self):
        rows = [
            {"day": "2026-12-10", "open": "10", "high": "11", "low": "9.5", "close": "10"},
            {"day": "2026-12-11", "open": "10", "high": "11.5", "low": "10", "close": "11"},
        ]
        with patch.object(report, "request_payload", return_value=rows):
            bars = report.fetch_sina_klines("1.600000", 2)
        self.assertEqual(bars[-1]["date"], "2026-12-11")
        self.assertEqual(bars[-1]["change_percent"], 10)

    def test_sina_universe_paginates_beyond_the_provider_page_limit(self):
        first_page = [
            {"symbol": f"sz000{i:03d}", "code": f"000{i:03d}", "name": f"股票{i}", "trade": "10"}
            for i in range(report.SINA_PAGE_SIZE)
        ]
        second_page = [{"symbol": "sh600000", "code": "600000", "name": "浦发银行", "trade": "10"}]
        with patch.object(report, "request_payload", side_effect=[first_page, second_page]), \
                patch.object(report.time, "sleep"):
            stocks = report.fetch_sina_universe()
        self.assertEqual(len(stocks), report.SINA_PAGE_SIZE + 1)
        self.assertEqual(stocks[-1]["code"], "600000")


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Build the daily mobile report from Eastmoney and Sina public quote endpoints."""

import concurrent.futures
import datetime as dt
import json
import math
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo
from threading import Lock


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
OUTFILE = DATA_DIR / "latest.json"
QUOTE_API = "https://push2.eastmoney.com/api/qt"
HISTORY_API = "https://push2his.eastmoney.com/api/qt"
SINA_API = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php"
SINA_KLINE_API = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php"
WORKERS = int(os.environ.get("SCAN_WORKERS", "8"))
EASTMONEY_HISTORY_DISABLED = False
EASTMONEY_HISTORY_LOCK = Lock()
STOCK_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81"
STOCK_FIELDS = "f12,f13,f14,f2,f3,f6,f20,f21,f100,f127"
KLINE_FIELDS = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
SINA_PAGE_SIZE = 100
MIN_A_SHARE_UNIVERSE = 4000
INDEXES = [
    ("上证综指", "1.000001"),
    ("深证成指", "0.399001"),
    ("创业板指", "0.399006"),
    ("沪深 300", "1.000300"),
    ("中证 500", "1.000905"),
    ("中证 1000", "1.000852"),
    ("科创 50", "1.000688"),
]


def request_json(url, attempts=4):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; DailyChanReport/1.0)",
            "Accept": "application/json,text/plain,*/*",
        },
    )
    last_error = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("rc") not in (0, None):
                raise RuntimeError(payload.get("message") or f"行情接口错误 rc={payload.get('rc')}")
            data = payload.get("data")
            if data is None:
                raise RuntimeError("行情接口没有返回 data")
            return data
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, RuntimeError) as error:
            last_error = error
            if attempt + 1 < attempts:
                time.sleep(min(2 ** attempt + random.random(), 12))
    raise RuntimeError(f"行情请求失败：{last_error}") from last_error


def request_payload(url, attempts=2):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
            "Referer": "https://finance.sina.com.cn/",
            "Accept": "application/json,text/plain,*/*",
        },
    )
    last_error = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                body = response.read().decode("utf-8").strip()
            return json.loads(body)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            last_error = error
            if attempt + 1 < attempts:
                time.sleep(min(2 ** attempt + random.random(), 8))
    raise RuntimeError(f"备用行情请求失败：{last_error}") from last_error


def endpoint(base, path, params):
    return f"{base}/{path}?{urllib.parse.urlencode(params)}"


def rows_from_diff(data):
    diff = data.get("diff") or []
    return list(diff.values()) if isinstance(diff, dict) else diff


def fetch_eastmoney_universe():
    params = {
        "pn": 1, "pz": 1000, "po": 1, "np": 1, "fltt": 2, "invt": 2,
        "fid": "f3", "fs": STOCK_FS, "fields": STOCK_FIELDS,
    }
    first = request_json(endpoint(QUOTE_API, "clist/get", params))
    pages = max(1, math.ceil(int(first.get("total") or 0) / 1000))
    all_pages = [first]
    if pages > 1:
        def fetch_page(page):
            page_params = dict(params, pn=page)
            return request_json(endpoint(QUOTE_API, "clist/get", page_params))

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            all_pages.extend(pool.map(fetch_page, range(2, pages + 1)))

    stocks = {}
    for page in all_pages:
        for item in rows_from_diff(page):
            code = str(item.get("f12") or "").strip()
            name = str(item.get("f14") or "").strip()
            if not code or not name:
                continue
            stocks[code] = {
                "code": code,
                "market": str(item.get("f13") or ("1" if code.startswith(("6", "9")) else "0")),
                "name": name,
                "latest_price": number(item.get("f2")),
                "change_percent": number(item.get("f3")),
                "amount": number(item.get("f6")),
                "float_cap": number(item.get("f21")),
                "industry": str(item.get("f100") or "").strip(),
                "raw_concepts": str(item.get("f127") or "").strip(),
            }
    if not stocks:
        raise RuntimeError("A 股列表为空，未生成新报告")
    return list(stocks.values())


def fetch_sina_universe():
    stocks = {}
    page = 1
    page_size = SINA_PAGE_SIZE
    while True:
        params = {
            "page": page,
            "num": page_size,
            "sort": "changepercent",
            "asc": 0,
            "node": "hs_a",
            "symbol": "",
            "_s_r_a": "init",
        }
        rows = request_payload(endpoint(SINA_API, "Market_Center.getHQNodeData", params))
        if not isinstance(rows, list) or not rows:
            break
        for row in rows:
            raw_symbol = str(row.get("symbol") or "").strip().lower()
            code = str(row.get("code") or raw_symbol[-6:]).strip()
            name = str(row.get("name") or "").strip()
            if not code or not name:
                continue
            stocks[code] = {
                "code": code,
                "market": "1" if raw_symbol.startswith("sh") or code.startswith(("6", "9")) else "0",
                "name": name,
                "latest_price": number(row.get("trade")),
                "change_percent": number(row.get("changepercent")),
                "amount": number(row.get("amount")),
                "float_cap": number(row.get("nmc")) * 1_000_000 if number(row.get("nmc")) is not None else None,
                "industry": str(row.get("industry") or "未分类").strip(),
                "raw_concepts": "",
                "provider": "sina",
            }
        if len(rows) < page_size:
            break
        page += 1
        time.sleep(0.25)
    if not stocks:
        raise RuntimeError("新浪备用源没有返回 A 股列表")
    return list(stocks.values())


def fetch_stock_universe():
    try:
        stocks = fetch_eastmoney_universe()
        if len(stocks) >= MIN_A_SHARE_UNIVERSE:
            return stocks, "东方财富"
        print(
            f"东方财富仅返回 {len(stocks)} 只，低于全 A 股数量阈值；切换新浪备用源",
            flush=True,
        )
    except Exception as primary_error:
        print(f"东方财富股票列表不可用，切换新浪备用源：{primary_error}", flush=True)
    stocks = fetch_sina_universe()
    return stocks, "新浪财经备用源"


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def fetch_sina_klines(secid, limit=260):
    market, code = secid.split(".", 1)
    symbol = ("sh" if market == "1" else "sz") + code
    params = {"symbol": symbol, "scale": 240, "ma": "no", "datalen": limit}
    payload = request_payload(endpoint(SINA_KLINE_API, "CN_MarketData.getKLineData", params))
    bars = []
    for row in payload if isinstance(payload, list) else []:
        bar = {
            "date": str(row.get("day") or ""),
            "open": number(row.get("open")),
            "close": number(row.get("close")),
            "high": number(row.get("high")),
            "low": number(row.get("low")),
            "amount": number(row.get("volume")),
        }
        if all(bar[key] is not None for key in ("close", "high", "low")):
            bars.append(bar)
    for index, bar in enumerate(bars):
        if index:
            previous = bars[index - 1]["close"]
            bar["change_percent"] = (bar["close"] - previous) / previous * 100 if previous else None
        else:
            bar["change_percent"] = None
    if not bars:
        raise RuntimeError(f"新浪备用源没有返回 {symbol} 日线")
    return bars


def fetch_klines(secid, limit=260, prefer_sina=False):
    global EASTMONEY_HISTORY_DISABLED
    if prefer_sina:
        return fetch_sina_klines(secid, limit)
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": KLINE_FIELDS,
        "klt": 101,
        "fqt": 1,
        "lmt": limit,
        "end": "20500101",
    }
    if EASTMONEY_HISTORY_DISABLED:
        return fetch_sina_klines(secid, limit)
    try:
        data = request_json(endpoint(HISTORY_API, "stock/kline/get", params))
        bars = []
        for raw in data.get("klines") or []:
            fields = raw.split(",")
            if len(fields) < 9:
                continue
            bar = {
                "date": fields[0],
                "open": number(fields[1]),
                "close": number(fields[2]),
                "high": number(fields[3]),
                "low": number(fields[4]),
                "amount": number(fields[6]),
                "change_percent": number(fields[8]),
            }
            if all(bar[key] is not None for key in ("close", "high", "low")):
                bars.append(bar)
        if bars:
            return bars
        raise RuntimeError(f"{secid} 没有日线数据")
    except Exception as primary_error:
        with EASTMONEY_HISTORY_LOCK:
            EASTMONEY_HISTORY_DISABLED = True
        print(f"{secid} 东方财富日线不可用，切换新浪：{primary_error}", flush=True)
        return fetch_sina_klines(secid, limit)


def find_signal(bars):
    bottoms, tops = [], []
    for index in range(1, len(bars) - 1):
        if bars[index]["low"] < bars[index - 1]["low"] and bars[index]["low"] < bars[index + 1]["low"]:
            bottoms.append(index)
        if bars[index]["high"] > bars[index - 1]["high"] and bars[index]["high"] > bars[index + 1]["high"]:
            tops.append(index)
    if len(bars) < 5:
        return None

    close = bars[-1]["close"]
    bottom = bottoms[-1] if bottoms else None
    previous_bottom = bottoms[-2] if len(bottoms) > 1 else None
    top = tops[-1] if tops else None
    previous_top = tops[-2] if len(tops) > 1 else None
    if bottom is None or len(bars) - bottom > 8:
        return None

    signal = None
    if (previous_top is not None and top is not None and previous_top < top < bottom
            and bars[top]["high"] > bars[previous_top]["high"]
            and bars[bottom]["low"] > bars[previous_top]["high"]
            and close > bars[bottom]["high"]):
        signal = ("三买", bars[bottom]["high"], "离开区间后回试未破")
    elif previous_bottom is not None and top is not None and previous_bottom < top < bottom and close > bars[bottom]["high"]:
        if bars[bottom]["low"] < bars[previous_bottom]["low"]:
            signal = ("一买", bars[bottom]["high"], "新低后底分型确认")
        elif bars[bottom]["low"] > bars[previous_bottom]["low"]:
            signal = ("二买", bars[bottom]["high"], "回试低点抬高")

    if not signal:
        return None
    return {
        "signal": signal[0],
        "signal_price": round(signal[1], 3),
        "explanation": signal[2],
        "trade_date": bars[-1]["date"],
    }


def candidate_from_stock(stock):
    secid = f"{stock['market']}.{stock['code']}"
    bars = fetch_klines(secid, prefer_sina=stock.get("provider") == "sina")
    signal = find_signal(bars)
    if not signal:
        return None
    concepts = []
    raw_concepts = stock["raw_concepts"]
    if raw_concepts and not raw_concepts.isdigit() and raw_concepts not in ("-", "—", "None"):
        concepts = [part.strip() for part in raw_concepts.replace("，", ",").split(",") if part.strip()]
    return {
        "code": stock["code"],
        "name": stock["name"],
        "industry": stock["industry"] or "未分类",
        "concepts": concepts,
        "latest_price": stock["latest_price"] if stock["latest_price"] is not None else bars[-1]["close"],
        "float_cap_yi": round(stock["float_cap"] / 100_000_000, 1) if stock["float_cap"] is not None else None,
        "signal": signal["signal"],
        "signal_price": signal["signal_price"],
        "explanation": signal["explanation"],
        "buy_points": [signal["signal"]],
        "trade_date": signal["trade_date"],
    }


def fetch_index(index):
    name, secid = index
    bars = fetch_klines(secid, limit=80)
    close = bars[-1]["close"]
    recent = [bar["close"] for bar in bars[-20:]]
    average = sum(recent) / len(recent)
    percent = bars[-1]["change_percent"]
    return {
        "name": name,
        "secid": secid,
        "close": round(close, 2),
        "change_percent": round(percent, 2) if percent is not None else 0,
        "date": bars[-1]["date"],
        "trend": "收盘在 20 日均线上" if close >= average else "收盘在 20 日均线下",
        "amount_yi": round((bars[-1]["amount"] or 0) / 100_000_000, 2),
    }


def fetch_concept_boards():
    params = {
        "pn": 1, "pz": 1000, "po": 1, "np": 1, "fltt": 2, "invt": 2,
        "fid": "f3", "fs": "m:90+t:3", "fields": "f12,f14",
    }
    return [
        (str(item.get("f12")), str(item.get("f14")))
        for item in rows_from_diff(request_json(endpoint(QUOTE_API, "clist/get", params)))
        if str(item.get("f12") or "").startswith("BK") and item.get("f14")
    ]


def fetch_board_codes(board):
    code, _name = board
    params = {
        "pn": 1, "pz": 1000, "po": 1, "np": 1, "fltt": 2,
        "fs": f"b:{code}", "fields": "f12",
    }
    data = request_json(endpoint(QUOTE_API, "clist/get", params))
    return {str(item.get("f12")) for item in rows_from_diff(data) if item.get("f12")}


def top_industries(candidates):
    counts = {}
    for stock in candidates:
        industry = stock.get("industry") or "未分类"
        counts[industry] = counts.get(industry, 0) + 1
    return [{"name": name, "count": amount} for name, amount in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:10]]


def top_concepts(candidates, allow_eastmoney=True):
    if not candidates:
        return [], 0, 0, {}
    if not allow_eastmoney:
        return [], 1, 0, {}
    try:
        boards = fetch_concept_boards()
    except Exception:
        return [], 1, 0, {}
    candidate_codes = {stock["code"] for stock in candidates}
    counts = {}
    candidate_concepts = defaultdict(list)
    failures = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = {pool.submit(fetch_board_codes, board): board for board in boards}
        for future in concurrent.futures.as_completed(futures):
            board = futures[future]
            try:
                members = candidate_codes.intersection(future.result())
                matched = len(members)
                if matched:
                    counts[board[1]] = matched
                    for code in members:
                        candidate_concepts[code].append(board[1])
            except Exception:
                failures += 1
    result = [{"name": name, "count": amount} for name, amount in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:10]]
    return result, failures, len(boards), candidate_concepts


def write_report():
    print("获取 A 股列表…", flush=True)
    universe, stock_source = fetch_stock_universe()
    print(f"使用{stock_source}扫描 {len(universe)} 只 A 股日线…", flush=True)
    candidates, failures = [], 0
    scan_workers = min(WORKERS, 4) if stock_source == "新浪财经备用源" else WORKERS
    with concurrent.futures.ThreadPoolExecutor(max_workers=scan_workers) as pool:
        futures = {pool.submit(candidate_from_stock, stock): stock for stock in universe}
        for index, future in enumerate(concurrent.futures.as_completed(futures), start=1):
            try:
                candidate = future.result()
                if candidate:
                    candidate.update({key: futures[future][key] for key in ("industry",)})
                    candidates.append(candidate)
            except Exception:
                failures += 1
            if index % 250 == 0 or index == len(futures):
                print(f"已扫描 {index}/{len(futures)}，候选 {len(candidates)}，失败 {failures}", flush=True)

    print("获取指数日线…", flush=True)
    indices = [fetch_index(index) for index in INDEXES]
    dates = [index["date"] for index in indices]
    trade_date = max(dates)
    candidates = [stock for stock in candidates if stock["trade_date"] == trade_date]
    candidates.sort(key=lambda stock: ({"一买": 0, "二买": 1, "三买": 2}.get(stock["signal"], 9), stock["code"]))
    print("统计行业与概念热度…", flush=True)
    concept_top, concept_failures, concept_total, candidate_concepts = top_concepts(
        candidates, allow_eastmoney=stock_source == "东方财富"
    )
    for stock in candidates:
        if candidate_concepts.get(stock["code"]):
            stock["concepts"] = sorted(set(candidate_concepts[stock["code"]]))
    totals = {
        "one": sum(stock["signal"] == "一买" for stock in candidates),
        "two": sum(stock["signal"] == "二买" for stock in candidates),
        "three": sum(stock["signal"] == "三买" for stock in candidates),
        "total": len(candidates),
    }
    warnings = []
    if failures:
        warnings.append(f"{failures} 只股票日线获取失败")
    if concept_failures:
        warnings.append(f"{concept_failures}/{concept_total} 个概念板块读取失败")
    report = {
        "status": "ok",
        "trade_date": trade_date,
        "generated_at": dt.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "scanned_count": len(universe),
        "scan_failures": failures,
        "summary": totals,
        "indices": indices,
        "industry_top": top_industries(candidates),
        "concept_top": concept_top,
        "stocks": candidates,
        "warnings": warnings,
        "source": f"{stock_source} + 东方财富/新浪财经日线双源",
        "signal_model": "简化日线底分型筛选",
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = OUTFILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(OUTFILE)
    print(f"报告已生成：{OUTFILE}（{trade_date}，{len(candidates)} 个买点候选）", flush=True)


if __name__ == "__main__":
    try:
        write_report()
    except Exception as error:
        print(f"报告生成失败：{error}", file=sys.stderr, flush=True)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        OUTFILE.write_text(json.dumps({
            "status": "pending",
            "message": "本次行情源暂时不可用，定时任务将继续重试。",
            "generated_at": dt.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
            "warnings": [str(error)],
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

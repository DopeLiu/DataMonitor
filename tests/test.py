"""trigger / 交易日历 / QQ 通道 / 查询服务 / 引擎 / 界面 单元测试（不依赖网络）。"""

import os
import sys
from datetime import date, datetime, timedelta

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:      # 允许在任意工作目录下直接运行 tests/test.py
    sys.path.insert(0, _ROOT)

from core import trading_calendar as tc
from core import trigger

# ---- 建行交易时段配置（本地测试用简化版） ----
SCHED = {
    "open_time": "09:10",
    "close_time": "02:30",
    "paused_windows": [
        ["2026-12-25 15:30", "2026-12-28 09:10"],
        ["2026-12-31 15:30", "2027-01-04 09:10"],
    ],
    "holidays": [],
}

CFG = {
    "alert": {
        "cooldown_seconds": 600,
        "jump_alert_diff": 1.0,
        "price_tolerance": 0.01,
        "buy_below": None,
        "sell_above": None,
    },
    "schedule": SCHED,
}


def make_quote(key, price, name, buy_label="买入价", sell_label="卖出价", **extra):
    quote = {
        "key": key, "name": name, "unit": "元/克",
        "buy_label": buy_label, "sell_label": sell_label,
        "buy_price": price, "sell_price": price - 6, "price": price,
    }
    quote.update(extra)
    return quote


def make_data(*quotes):
    if not quotes:
        quotes = (
            make_quote("jicunjin", 784.42, "积存金", "主动积存价", "赎回价"),
            make_quote("yicunjin", 798.30, "易存金", "买入价", "回购价"),
        )
    return {"ts": "2026-12-24 10:00:00", "products": list(quotes)}


def one_product_state(key, high, low, reported_high=None, reported_low=None, last_alert_ts=0):
    return {"date": "2026-12-24", "products": {key: {
        "seen_high": high, "seen_low": low,
        "reported_high": high if reported_high is None else reported_high,
        "reported_low": low if reported_low is None else reported_low,
        "last_alert_ts": last_alert_ts,
    }}}


def run():
    t0 = datetime(2026, 12, 24, 10, 0, 0)   # 盘中，非开盘播报窗口
    state = {}

    # 1. 日切首轮：各产品以当前价初始化基准，不告警
    a = trigger.evaluate(make_data(), state, CFG, now=t0)
    assert a == [], f"日切首轮不应告警: {a}"
    p = state["products"]
    assert p["jicunjin"]["seen_high"] == 784.42 and p["yicunjin"]["seen_low"] == 798.30, state
    assert p["jicunjin"]["reported_high"] == 784.42, state
    print("✅ 1 日切初始化（双产品各自取当前价为基准）")

    # 2. 首次突破当日新高 -> 告警（同时开启 10 分钟冷却）
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 785.00, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=15))
    assert len(a) == 1 and a[0]["type"] == "high" and a[0]["product"] == "jicunjin", a
    pj = state["products"]["jicunjin"]
    assert pj["reported_high"] == 785.00 and pj["last_alert_ts"] == (t0 + timedelta(seconds=15)).timestamp(), pj
    assert "积存金" in a[0]["label"], a
    print("✅ 2 积存金创当日新高告警（进入冷却）")

    # 3. 冷却期内小幅突破（<1 元）-> 暂缓，只更新 seen 极值，更新 reported 不变
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 785.50, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=60))
    assert a == [], f"冷却期内小幅突破不应告警: {a}"
    assert pj["seen_high"] == 785.50 and pj["reported_high"] == 785.00, pj
    print("✅ 3 冷却期内小幅突破暂缓报告")

    # 4. 冷却期内差价超过 1 元 -> 例外立即告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 786.60, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=120))
    assert len(a) == 1 and a[0]["type"] == "high" and a[0]["price"] == 786.60, a
    assert pj["reported_high"] == 786.60, pj
    assert pj["last_alert_ts"] == (t0 + timedelta(seconds=120)).timestamp(), pj
    print("✅ 4 冷却期内涨超 1 元立即告警")

    # 5. 冷却期结束后，无需再创新价也补报未推送的突破
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 787.10, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=180))
    assert a == [] and pj["seen_high"] == 787.10 and pj["reported_high"] == 786.60, (a, pj)
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 787.10, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=120 + 601))
    assert len(a) == 1 and a[0]["type"] == "high" and a[0]["price"] == 787.10, a
    assert pj["reported_high"] == 787.10, pj
    print("✅ 5 冷却结束后补报待报告突破")

    # 6. 全局 10 分钟一次：新高告警后，冷却内的小幅新低也不推送
    st = {}
    trigger.evaluate(make_data(make_quote("jicunjin", 784.00, "积存金")), st, CFG, now=t0)
    a = trigger.evaluate(make_data(make_quote("jicunjin", 787.00, "积存金")), st, CFG,
                         now=t0 + timedelta(seconds=10))
    assert len(a) == 1 and a[0]["type"] == "high", a
    a = trigger.evaluate(make_data(make_quote("jicunjin", 783.50, "积存金")), st, CFG,
                         now=t0 + timedelta(seconds=30))
    ps = st["products"]["jicunjin"]
    assert a == [] and ps["seen_low"] == 783.50 and ps["reported_low"] == 784.00, (a, ps)
    print("✅ 6 同产品 10 分钟内最多一次告警")

    # 7. 新低差价超过 1 元 -> 立即告警
    st = {}
    trigger.evaluate(make_data(make_quote("jicunjin", 784.42, "积存金")), st, CFG, now=t0)
    a = trigger.evaluate(make_data(make_quote("jicunjin", 782.90, "积存金")), st, CFG,
                         now=t0 + timedelta(seconds=10))
    assert len(a) == 1 and a[0]["type"] == "low", a
    a = trigger.evaluate(make_data(make_quote("jicunjin", 782.50, "积存金")), st, CFG,
                         now=t0 + timedelta(seconds=70))
    assert a == [] and st["products"]["jicunjin"]["seen_low"] == 782.50, a
    a = trigger.evaluate(make_data(make_quote("jicunjin", 781.50, "积存金")), st, CFG,
                         now=t0 + timedelta(seconds=130))
    assert len(a) == 1 and a[0]["type"] == "low" and a[0]["price"] == 781.50, a
    print("✅ 7 新低冷却与跌超 1 元立即告警")

    # 8. 双产品独立：易存金创新高不影响积存金
    st = {}
    trigger.evaluate(make_data(), st, CFG, now=t0)
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 784.42, "积存金"),
        make_quote("yicunjin", 800.30, "易存金"),
    ), st, CFG, now=t0 + timedelta(seconds=60))
    assert len(a) == 1 and a[0]["product"] == "yicunjin" and a[0]["type"] == "high", a
    assert st["products"]["jicunjin"]["seen_high"] == 784.42, st
    print("✅ 8 双产品独立判定")

    # 8b. 仅展示产品（alert_enabled=False）突破不告警，但极值仍回写供界面展示
    st8b = {}
    d = make_data(
        make_quote("jicunjin", 784.42, "积存金"),
        make_quote("yicunjin", 798.30, "易存金", alert_enabled=False),
    )
    trigger.evaluate(d, st8b, CFG, now=t0)
    d = make_data(
        make_quote("jicunjin", 784.42, "积存金"),
        make_quote("yicunjin", 805.00, "易存金", alert_enabled=False),
    )
    a = trigger.evaluate(d, st8b, CFG, now=t0 + timedelta(seconds=60))
    qy = d["products"][1]
    assert a == [], f"仅展示产品不应触发告警: {a}"
    assert qy["range_high"] == 805.00 and qy["range_low"] == 798.30, qy
    assert st8b["products"]["yicunjin"]["reported_high"] == 798.30, st8b
    print("✅ 8b 仅展示产品不触发告警（仍记录极值）")

    # 9. 无变化 -> 不告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 784.42, "积存金"),
        make_quote("yicunjin", 800.30, "易存金"),
    ), st, CFG, now=t0 + timedelta(seconds=90))
    assert a == [], f"无变化不应告警: {a}"
    print("✅ 9 无变化不告警")

    # 10. 跨交易日 -> 重置基准，不告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 770.00, "积存金"),
        make_quote("yicunjin", 800.00, "易存金"),
    ), st, CFG, now=t0 + timedelta(days=1))
    assert a == [] and st["products"]["jicunjin"]["seen_high"] == 770.00, (a, st)
    print("✅ 10 跨交易日重置")

    # 11. 隔夜时段（凌晨 01:00）仍属前一交易日，不误切基准
    st = one_product_state("jicunjin", 790.00, 780.00)
    a = trigger.evaluate(make_data(make_quote("jicunjin", 785.00, "积存金")), st, CFG,
                         now=datetime(2026, 12, 25, 1, 0, 0))
    assert a == [] and st["date"] == "2026-12-24", (a, st)
    print("✅ 11 隔夜时段不跨日误切")

    # 12. 开盘窗口内首轮 -> 开盘播报
    st = {}
    a = trigger.evaluate(make_data(), st, CFG, now=datetime(2026, 12, 24, 9, 12, 0))
    assert [x["type"] for x in a] == ["open"], a
    print("✅ 12 开盘后 5 分钟内首轮播报")

    # 13. 开盘窗口外启动 -> 不补发播报
    st = {}
    a = trigger.evaluate(make_data(), st, CFG, now=datetime(2026, 12, 24, 9, 20, 0))
    assert a == [], f"窗口外不应播报: {a}"
    print("✅ 13 盘中启动不补发开盘播报")

    # 14. 自定义买入价支持按产品分别配置，且受冷却约束
    cfg14 = dict(CFG, alert=dict(CFG["alert"], buy_below={"jicunjin": 781}))
    st = {"date": "2026-12-24", "products": {
        "jicunjin": {"seen_high": 790.00, "seen_low": 780.00,
                     "reported_high": 790.00, "reported_low": 780.00, "last_alert_ts": 0},
        "yicunjin": {"seen_high": 805.00, "seen_low": 780.00,
                     "reported_high": 805.00, "reported_low": 780.00, "last_alert_ts": 0},
    }}
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 780.00, "积存金"),
        make_quote("yicunjin", 780.00, "易存金"),
    ), st, cfg14, now=t0)
    buys = [x for x in a if x["type"] == "buy"]
    assert len(buys) == 1 and buys[0]["product"] == "jicunjin", a
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 780.00, "积存金"),
        make_quote("yicunjin", 780.00, "易存金"),
    ), st, cfg14, now=t0 + timedelta(seconds=60))
    assert a == [], f"自定义价位同样受冷却约束: {a}"
    print("✅ 14 自定义买入价按产品生效且受冷却")

    # 15. 精度识别与监控高低回写
    cfg15 = dict(CFG, alert=dict(CFG["alert"], price_tolerance=0.001))
    st = one_product_state("jicunjin", 784.40, 784.00)
    d15 = make_data(make_quote("jicunjin", 784.41, "积存金"))
    a = trigger.evaluate(d15, st, cfg15, now=t0)
    assert len(a) == 1 and a[0]["type"] == "high", f"0.01 级变化应被识别: {a}"
    assert (d15["products"][0]["range_high"], d15["products"][0]["range_low"]) == (784.41, 784.00), d15
    print("✅ 15 小数精度识别与监控高低回写")

    print("\n🎉 全部 trigger 测试通过")


def run_calendar():
    # 16. 常规交易时段：无午休，09:10-次日02:30 连续
    assert tc.is_market_open(datetime(2026, 12, 24, 10, 0), SCHED) is True
    assert tc.is_market_open(datetime(2026, 12, 24, 12, 0), SCHED) is True, "无午休"
    assert tc.is_market_open(datetime(2026, 12, 24, 21, 0), SCHED) is True, "夜间开市"
    assert tc.is_market_open(datetime(2026, 12, 25, 1, 0), SCHED) is True, "凌晨承接前一日"
    assert tc.is_market_open(datetime(2026, 12, 25, 2, 40), SCHED) is False, "每日日切休市"
    assert tc.is_market_open(datetime(2026, 12, 24, 9, 9), SCHED) is False, "09:10 前未开盘"
    assert tc.is_market_open(datetime(2026, 12, 24, 9, 10), SCHED) is True, "09:10 开盘"
    print("✅ 16 常规交易时段（含夜盘与每日日切）")

    # 17. 官方暂停窗口：圣诞、元旦
    assert tc.is_market_open(datetime(2026, 12, 25, 15, 29), SCHED) is True
    assert tc.is_market_open(datetime(2026, 12, 25, 15, 30), SCHED) is False, "圣诞前提前收盘"
    assert tc.is_market_open(datetime(2026, 12, 26, 1, 0), SCHED) is False, "暂停窗口内"
    assert tc.is_market_open(datetime(2026, 12, 28, 9, 9), SCHED) is False
    assert tc.is_market_open(datetime(2026, 12, 28, 9, 10), SCHED) is True, "暂停结束恢复"
    assert tc.is_market_open(datetime(2027, 1, 1, 10, 0), SCHED) is False, "元旦暂停"
    assert tc.is_market_open(datetime(2027, 1, 4, 9, 10), SCHED) is True, "元旦后恢复"
    print("✅ 17 节假日暂停窗口（提前收盘/恢复时刻）")

    # 18. 周末规则
    assert tc.is_market_open(datetime(2027, 1, 9, 1, 0), SCHED) is True, "周六凌晨承接周五"
    assert tc.is_market_open(datetime(2027, 1, 9, 4, 0), SCHED) is False, "周六白天休市"
    assert tc.is_market_open(datetime(2027, 1, 10, 10, 0), SCHED) is False, "周日休市"
    assert tc.is_market_open(datetime(2027, 1, 11, 8, 0), SCHED) is False, "周一开盘前"
    assert tc.is_market_open(datetime(2027, 1, 11, 9, 10), SCHED) is True, "周一开盘"
    print("✅ 18 周末与周一开盘规则")

    # 19. 交易日判定
    assert tc.is_trading_day(date(2026, 12, 28), SCHED) is True
    assert tc.is_trading_day(date(2026, 12, 31), SCHED) is True, "提前收盘日仍为交易日"
    assert tc.is_trading_day(date(2027, 1, 1), SCHED) is False, "暂停窗口内非交易日"
    assert tc.is_trading_day(date(2027, 1, 9), SCHED) is False, "周六非交易日"
    assert tc.day_status_text(date(2026, 12, 26), SCHED) == "否（周末休市）"
    print("✅ 19 交易日判定")

    # 20. 交易日归属（隔夜盘算前一日）
    assert tc.trading_date(datetime(2026, 12, 26, 1, 0), SCHED) == date(2026, 12, 25)
    assert tc.trading_date(datetime(2026, 12, 25, 9, 10), SCHED) == date(2026, 12, 25)
    print("✅ 20 交易日归属")

    # 21. 距下次开盘
    assert tc.seconds_to_next_open(datetime(2026, 12, 24, 10, 0), SCHED) == 1
    assert tc.seconds_to_next_open(datetime(2026, 12, 24, 3, 0), SCHED) == 6 * 3600 + 10 * 60
    assert tc.seconds_to_next_open(datetime(2026, 12, 25, 15, 30), SCHED) == 65 * 3600 + 40 * 60
    assert tc.seconds_to_next_open(datetime(2027, 1, 9, 10, 0), SCHED) == 47 * 3600 + 10 * 60
    print("✅ 21 距下次开盘计算")

    # 22. 市场状态文案
    assert tc.window_status_text(datetime(2026, 12, 24, 10, 0), SCHED) == "交易中"
    assert tc.window_status_text(datetime(2026, 12, 25, 16, 0), SCHED) == "节假日暂停交易"
    assert tc.window_status_text(datetime(2027, 1, 9, 10, 0), SCHED) == "周末休市"
    assert tc.window_status_text(datetime(2027, 1, 11, 8, 0), SCHED) == "未开盘"
    print("✅ 22 市场状态文案")

    # 23. 自定义节假日兜底（已移除 chinese_calendar 依赖）
    sched_custom = dict(SCHED, paused_windows=[], holidays=["2027-05-03"])
    assert tc.is_market_open(datetime(2027, 5, 3, 10, 0), sched_custom) is False
    assert tc.is_market_open(datetime(2027, 5, 4, 10, 0), sched_custom) is True
    assert not hasattr(tc, "_cc"), "不应再依赖 chinese_calendar"
    print("✅ 23 自定义节假日兜底（无第三方日历库）")

    print("\n🎉 全部交易日历测试通过")


def run_alert_window():
    """自定义告警时段：输入校验、跨零点判定、开市/节假日优先、下次窗口与查询解耦。"""
    import json
    import os
    import tempfile
    from unittest import mock

    from core import qq_bot

    base = dict(SCHED)
    # 合法输入与规范化（含不补零的小时）
    assert tc.parse_alert_window("09:10", "15:30", base) == ("09:10", "15:30")
    assert tc.parse_alert_window("20:00", "02:30", base) == ("20:00", "02:30")
    assert tc.parse_alert_window("21:00", "01:00", base) == ("21:00", "01:00")
    assert tc.parse_alert_window("9:10", "15:30", base) == ("09:10", "15:30")
    assert tc.parse_alert_window("00:00", "02:30", base) == ("00:00", "02:30")
    assert tc.parse_alert_window("  ", "", base) is None, "两项留空应为全时段"

    # 非法输入：必须拒绝并给出可读原因
    bad = [("", "15:30"), ("09:10", ""), ("08:00", "15:30"), ("09:09", "15:30"),
           ("09:10", "02:31"), ("02:30", "02:30"), ("22:00", "21:00"),
           ("04:00", "05:00"), ("abc", "15:30"), ("09:10", "24:00")]
    for start, end in bad:
        try:
            tc.parse_alert_window(start, end, base)
            raise AssertionError(f"应拒绝非法时段：{start!r}~{end!r}")
        except ValueError as exc:
            assert str(exc), "拒绝时应说明原因"
    print("✅ 23b 告警时段校验（合法规范化 / 非法拒绝并说明原因）")

    sched = dict(base, alert_window=["20:00", "02:30"])
    # 开市中但不在自定义时段：不监控
    assert tc.is_market_open(datetime(2026, 12, 24, 14, 0), sched) is True
    assert tc.is_monitor_window(datetime(2026, 12, 24, 14, 0), sched) is False
    assert tc.window_status_text(datetime(2026, 12, 24, 14, 0), sched) == "非告警时段"
    # 时段内且开市：监控（含跨零点的凌晨段）
    assert tc.is_monitor_window(datetime(2026, 12, 24, 20, 0), sched) is True
    assert tc.is_monitor_window(datetime(2026, 12, 25, 1, 0), sched) is True
    assert tc.in_alert_window(datetime(2026, 12, 24, 2, 30), sched) is False, "结束时刻不含"
    # 先看节假日：12-25 20:00 在自定义时段内，但处于圣诞暂停窗口 → 不监控
    assert tc.in_alert_window(datetime(2026, 12, 25, 20, 0), sched) is True
    assert tc.is_monitor_window(datetime(2026, 12, 25, 20, 0), sched) is False
    # 先看开市：周日 01:00 在时段内但休市 → 不监控
    assert tc.in_alert_window(datetime(2026, 12, 27, 1, 0), sched) is True
    assert tc.is_monitor_window(datetime(2026, 12, 27, 1, 0), sched) is False
    # 时段外睡到自定义时段起点，而不是 09:10
    assert tc.seconds_to_next_open(datetime(2026, 12, 24, 10, 0), sched) == 10 * 3600
    assert tc.seconds_to_next_open(datetime(2026, 12, 24, 21, 0), sched) == 1
    # 文案：未配置 = 全时段
    assert tc.alert_window_text(base) == "全时段（跟随开市）"
    assert tc.alert_window_text(sched) == "20:00–02:30"
    print("✅ 23c 自定义告警时段判定（跨零点、开市/节假日优先、下次窗口）")

    # 非告警时段主动查询仍实时取数：查询链路不依赖监控窗口
    query_cfg = {
        "schedule": sched, "alert": CFG["alert"], "query": {"enabled": False},
        "notify": {"qq": {"enabled": True, "api_base": "http://127.0.0.1:1",
                          "timeout_seconds": 1, "targets": {"groups": [], "users": []}}},
    }
    with tempfile.TemporaryDirectory() as tmp:
        state_path = os.path.join(tmp, "state.json")
        with open(state_path, "w", encoding="utf-8") as fp:
            json.dump({}, fp)
        bot = qq_bot.QueryServer(query_cfg, state_path)
        with mock.patch.object(qq_bot.collector, "fetch_all", return_value=make_data()) as fetch, \
             mock.patch.object(qq_bot.notifier, "build_query_message", return_value="ok") as build, \
             mock.patch.object(qq_bot.notifier, "push_qq_to", return_value=True) as push:
            bot._reply(None, 1)
        assert fetch.called, "主动查询必须实时取数，不受告警时段限制"
        assert build.called and push.called
        assert tc.is_monitor_window(datetime(2026, 12, 24, 14, 0), sched) is False
    print("✅ 23d 非告警时段主动查询仍实时取数回复")


def run_qq_channel():
    """用本地 mock 模拟 OneBot v11 协议端，验证 QQ 推送链路。"""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from core import notifier

    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            received.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","retcode":0}')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    cfg = {"notify": {"qq": {
        "enabled": True,
        "api_base": f"http://127.0.0.1:{port}",
        "access_token": "testtoken",
        "timeout_seconds": 5,
        "rate_limit_per_minute": 20,
        "targets": {"groups": [123456], "users": [654321]},
    }}}
    data = make_data(
        make_quote("jicunjin", 784.42, "积存金", "主动积存价", "赎回价",
                   range_high=785.00, range_low=780.00,
                   date=datetime.now().strftime("%Y-%m-%d"), time="10:49:46",
                   time_is_fetch=False),
        make_quote("yicunjin", 798.30, "易存金", "买入价", "回购价",
                   range_high=798.80, range_low=798.00,
                   date=datetime.now().strftime("%Y-%m-%d"), time="10:50:00",
                   time_is_fetch=True),
    )
    alerts = [{"type": "high", "label": "积存金 创当日新高", "price": 784.42}]

    assert notifier.notify(alerts, data, cfg) is True, "QQ 推送应成功"
    server.shutdown()
    server.server_close()

    paths = [p for p, _, _ in received]
    assert "/send_group_msg" in paths, f"缺少群消息请求: {paths}"
    assert "/send_private_msg" in paths, f"缺少私聊请求: {paths}"
    assert all(auth == "Bearer testtoken" for _, auth, _ in received), "鉴权头不正确"

    group_body = [b for p, _, b in received if p.endswith("send_group_msg")][0]
    assert group_body["group_id"] == 123456, group_body
    msg = group_body["message"]
    assert "积存金 创当日新高" in msg and "784.42" in msg and "798.30" in msg, msg
    user_body = [b for p, _, b in received if p.endswith("send_private_msg")][0]
    assert user_body["user_id"] == 654321, user_body
    print("✅ 24 QQ(OneBot) 群/私聊推送与鉴权（双产品行情）")

    text = notifier.build_message(alerts, data, "text")
    assert "**" not in text and "> " not in text and "积存金 创当日新高" in text
    print("✅ 25 QQ 纯文本样式渲染")

    opening = notifier.build_opening_message(data, "text")
    assert "今日开盘" in opening and "创新高" not in opening and "784.42" in opening
    print("✅ 26 开盘播报模板")

    empty_cfg = {"notify": {"qq": {"enabled": True, "api_base": "http://127.0.0.1:1",
                                   "access_token": "x", "targets": {}}}}
    assert notifier.notify(alerts, data, empty_cfg) is False, "未配置目标不应发送"
    print("✅ 27 未配置目标时安全跳过")

    print("\n🎉 全部 QQ 通道测试通过")


def run_qq_bot():
    """用 mock NapCat 与 mock 取数，验证查询服务的识别、路由与回复内容。"""
    import json
    import os
    import socket
    import tempfile
    import threading
    import time as _time
    import urllib.request
    from datetime import datetime as _dt
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from unittest import mock

    from core import qq_bot

    received = []

    class NapCat(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            received.append((self.path, json.loads(self.rfile.read(length) or b"{}")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","retcode":0}')

        def log_message(self, *args):
            pass

    napcat = HTTPServer(("127.0.0.1", 0), NapCat)
    threading.Thread(target=napcat.serve_forever, daemon=True).start()
    napcat_port = napcat.server_address[1]

    today = _dt.now().strftime("%Y-%m-%d")
    quote = make_data(
        make_quote("jicunjin", 784.42, "积存金", "主动积存价", "赎回价",
                   date=today, time="14:19:05", time_is_fetch=False),
        make_quote("yicunjin", 798.30, "易存金", "买入价", "回购价",
                   date=today, time="14:19:05", time_is_fetch=True, alert_enabled=False),
    )
    cfg = {
        "alert": {"cooldown_seconds": 600, "jump_alert_diff": 1.0,
                  "price_tolerance": 0.01, "buy_below": None, "sell_above": None},
        "schedule": SCHED,
        "notify": {"qq": {
            "enabled": True, "api_base": f"http://127.0.0.1:{napcat_port}",
            "access_token": "", "timeout_seconds": 5, "targets": {},
        }},
        "query": {"enabled": True, "listen_host": "127.0.0.1", "listen_port": 0,
                  "commands": ["#查询金价"], "access_token": "",
                  "reply_cooldown_seconds": 60},
    }
    state_today = {
        "date": today,
        "products": {
            "jicunjin": {"seen_high": 784.50, "seen_low": 780.00,
                         "reported_high": 784.50, "reported_low": 780.00, "last_alert_ts": 0},
            "yicunjin": {"seen_high": 800.00, "seen_low": 795.00,
                         "reported_high": 800.00, "reported_low": 795.00, "last_alert_ts": 0},
        },
    }

    def trigger(event, expect=1, settle=0.6):
        before = len(received)
        req = urllib.request.Request(
            f"http://127.0.0.1:{bot.port}/",
            data=json.dumps(event).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            status = resp.status
        deadline = _time.time() + settle
        while len(received) - before < expect and _time.time() < deadline:
            _time.sleep(0.05)
        _time.sleep(0.05)
        return status, received[before:]

    with tempfile.TemporaryDirectory() as tmp:
        state_path = os.path.join(tmp, "state.json")
        with open(state_path, "w", encoding="utf-8") as fp:
            json.dump(state_today, fp)

        bot = qq_bot.QueryServer(cfg, state_path, on_status=lambda: True)
        assert bot.start() is True, "查询服务应启动成功"
        try:
            with mock.patch.object(qq_bot.collector, "fetch_all", return_value=quote):
                status, replies = trigger({
                    "post_type": "message", "message_type": "group", "self_id": 10001,
                    "group_id": 123456, "user_id": 654321,
                    "raw_message": "[CQ:at,qq=10001] #查询金价",
                })
                assert status == 204, f"上报应先回 204 再异步处理: {status}"
                assert len(replies) == 1, f"应回复一条: {replies}"
                path, body = replies[0]
                assert path.endswith("/send_group_msg"), path
                assert body["group_id"] == 123456, body
                assert isinstance(body["message"], list), "群回复应以数组形式 @ 提问者"
                assert body["message"][0]["type"] == "at", body["message"]
                assert body["message"][0]["data"]["qq"] == 654321, body["message"]
                text = body["message"][1]["data"]["text"]
                assert "784.42" in text and "798.30" in text, text
                assert "涨破 784.51" in text and "跌破 779.99" in text, text
                assert "易存金 仅展示行情，不触发告警" in text, text
                print("✅ 28 群聊查询：@ 提问者并回复双产品价格与阈值")

                _, replies = trigger({
                    "post_type": "message", "message_type": "private", "self_id": 10001,
                    "user_id": 654321, "raw_message": "#查询金价",
                })
                path, body = replies[0]
                assert path.endswith("/send_private_msg"), path
                assert body["user_id"] == 654321 and isinstance(body["message"], str), body
                print("✅ 29 私聊查询：直接回复纯文本")

                _, replies = trigger({
                    "post_type": "message", "message_type": "group", "self_id": 10001,
                    "group_id": 123456, "user_id": 654321, "raw_message": "今天金价咋样",
                }, expect=0)
                assert replies == [], f"非指令不应回复: {replies}"
                print("✅ 30 非指令消息不响应")

                _, replies = trigger({
                    "post_type": "message", "message_type": "group", "self_id": 10001,
                    "group_id": 123456, "user_id": 10001, "raw_message": "#查询金价",
                }, expect=0)
                assert replies == [], f"自身消息不应回复: {replies}"
                print("✅ 31 机器人自身消息不响应")

                trigger({"post_type": "message", "message_type": "private",
                         "self_id": 10001, "user_id": 777, "raw_message": "#查询金价"})
                _, replies = trigger({"post_type": "message", "message_type": "private",
                                      "self_id": 10001, "user_id": 777,
                                      "raw_message": "#查询金价"}, expect=0)
                assert replies == [], f"冷却期内不应重复回复: {replies}"
                print("✅ 32 冷却期内重复查询只回一次")

                with open(state_path, "w", encoding="utf-8") as fp:
                    json.dump({"date": "2026-01-01", "products": {}}, fp)
                _, replies = trigger({
                    "post_type": "message", "message_type": "private",
                    "self_id": 10001, "user_id": 888, "raw_message": "#查询金价",
                })
                assert "尚未建立基准" in replies[0][1]["message"], replies[0][1]
                print("✅ 33 非当日 state 不展示过期阈值")

            with mock.patch.object(qq_bot.collector, "fetch_all", return_value=None):
                _, replies = trigger({
                    "post_type": "message", "message_type": "private",
                    "self_id": 10001, "user_id": 999, "raw_message": "#查询金价",
                })
                assert "取数失败" in replies[0][1]["message"], replies[0][1]
                print("✅ 34 取数失败时如实提示")

            with mock.patch.object(qq_bot.collector, "fetch_all", return_value=quote):
                payload = json.dumps({
                    "post_type": "message", "message_type": "private", "self_id": 10001,
                    "user_id": 555, "raw_message": "#查询金价",
                }, ensure_ascii=False).encode("utf-8")
                chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(payload), payload)
                before = len(received)
                sock = socket.create_connection(("127.0.0.1", bot.port), timeout=5)
                sock.sendall(
                    b"POST / HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                    b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n" + chunked
                )
                resp = b""
                while True:
                    part = sock.recv(4096)
                    if not part:
                        break
                    resp += part
                sock.close()
                assert b"204" in resp.split(b"\r\n")[0], resp[:80]
                deadline = _time.time() + 2
                while len(received) - before < 1 and _time.time() < deadline:
                    _time.sleep(0.05)
                assert len(received) - before == 1, "chunked 上报应被正常处理"
                assert received[-1][0].endswith("/send_private_msg"), received[-1][0]
                print("✅ 35 chunked 上报（无 Content-Length）可正常接收")
        finally:
            bot.stop()
            napcat.shutdown()
            napcat.server_close()

    assert bot.is_running is False, "stop 后不应处于监听态"
    print("\n🎉 全部 QQ 指令查询测试通过")


def run_engine():
    """验证监控引擎的启停、回调与分档间隔（mock 取数，不依赖网络）。"""
    import os
    import tempfile
    import time
    from unittest import mock

    from core import monitor

    fake = make_data(
        make_quote("jicunjin", 784.42, "积存金", "主动积存价", "赎回价"),
        make_quote("yicunjin", 798.30, "易存金", "买入价", "回购价"),
    )
    cfg = {
        "sources": {"products": [
            {"key": "jicunjin", "name": "积存金", "type": "ccb_jicunjin"},
            {"key": "yicunjin", "name": "易存金", "type": "ccb_yicunjin"},
        ]},
        "alert": {"cooldown_seconds": 600, "jump_alert_diff": 1.0,
                  "price_tolerance": 0.01, "buy_below": None, "sell_above": None},
        "schedule": dict(SCHED, trading_interval_seconds=60),
        "notify": {"qq": {"enabled": False}},
    }

    events = []
    with tempfile.TemporaryDirectory() as tmp:
        state_path = os.path.join(tmp, "state.json")
        engine = monitor.MonitorEngine(
            cfg, state_path,
            on_data=lambda d: events.append(("data", d)),
            on_state=lambda r: events.append(("state", r)),
        )

        engine.stop()
        assert not engine.is_running, "未启动时不应处于运行态"

        assert engine.next_interval(datetime(2026, 12, 24, 10, 0)) == 60
        assert engine.next_interval(datetime(2026, 12, 24, 3, 0)) == 6 * 3600 + 10 * 60
        assert engine.next_interval(datetime(2026, 12, 25, 16, 0)) == 65 * 3600 + 10 * 60, \
            "圣诞暂停应等到 12-28 09:10"
        assert engine.next_interval(datetime(2027, 1, 9, 10, 0)) == 47 * 3600 + 10 * 60, \
            "周六应等到周一 09:10"
        print("✅ 36 引擎下次唤醒时刻（开市 60s 一次，休市等到开盘）")

        with mock.patch.object(monitor.collector, "fetch_all", return_value=fake), \
             mock.patch.object(monitor.notifier, "notify_startup", return_value=True), \
             mock.patch.object(monitor.notifier, "notify", return_value=True), \
             mock.patch.object(monitor.trading_calendar, "is_monitor_window", return_value=True):
            engine.start()
            deadline = time.time() + 10
            while not any(e[0] == "data" for e in events) and time.time() < deadline:
                time.sleep(0.05)
            assert engine.is_running, "启动后应处于运行态"
            engine.stop()

        assert any(e[0] == "state" and e[1] is True for e in events), "应收到启动状态回调"
        assert any(e[0] == "state" and e[1] is False for e in events), "应收到停止状态回调"
        assert any(e[0] == "data" for e in events), "应收到数据回调"
        assert not engine.is_running, "stop 后不应处于运行态"
        assert os.path.exists(state_path), "应写入状态文件"

        # wake()：非监控时段长睡中，配置变更（如改告警时段）后立即唤醒取数
        events.clear()
        wake_state = os.path.join(tmp, "state_wake.json")
        wake_engine = monitor.MonitorEngine(cfg, wake_state,
                                            on_data=lambda d: events.append(("data", d)))
        with mock.patch.object(monitor.trading_calendar, "is_monitor_window", return_value=False), \
             mock.patch.object(monitor.trading_calendar, "seconds_to_next_open", return_value=3600), \
             mock.patch.object(monitor.collector, "fetch_all", return_value=fake), \
             mock.patch.object(monitor.notifier, "notify_startup", return_value=True), \
             mock.patch.object(monitor.notifier, "notify", return_value=True):
            wake_engine.start()
            deadline = time.time() + 3
            while wake_engine.next_poll_at is None and time.time() < deadline:
                time.sleep(0.05)
            assert wake_engine.next_poll_at is not None, "非监控时段应进入等待"
            assert not any(e[0] == "data" for e in events), "非监控时段不应取数"
            with mock.patch.object(monitor.trading_calendar, "is_monitor_window", return_value=True):
                wake_engine.wake()
                deadline = time.time() + 5
                while not any(e[0] == "data" for e in events) and time.time() < deadline:
                    time.sleep(0.05)
            wake_engine.stop()
        assert any(e[0] == "data" for e in events), "wake 后应立即按新配置取数"
    print("✅ 37 引擎启停、wake 唤醒、回调与状态持久化")


def run_version():
    """版本号唯一来源校验：代码读取 config。"""
    import json as _json
    import os as _os
    import tempfile

    from core import monitor
    from core import notifier

    base = _ROOT
    with open(_os.path.join(base, "config.json"), encoding="utf-8") as fp:
        cfg = _json.load(fp)

    app_name, version = monitor.app_info(cfg)
    assert app_name and version, "config 应配置 app.name 与 app.version"
    assert monitor.app_info({}) == (monitor.DEFAULT_APP_NAME, monitor.DEFAULT_VERSION)

    with tempfile.TemporaryDirectory() as tmp:
        engine = monitor.MonitorEngine(cfg, _os.path.join(tmp, "state.json"))
        assert engine.version == version, "引擎版本号应取自 config"
        assert engine.app_name == app_name

    assert version in notifier.build_startup_message(None, cfg, version)


def run_icon():
    """窗口图标资源校验：文件齐备、ICO 结构合法且档位齐全、Tk 能实际加载。"""
    import os as _os
    import struct
    import sys as _sys
    from unittest import mock

    from core import appicon

    d = appicon.assets_dir()
    assert _os.path.isdir(d), f"图标目录不存在：{d}"
    for name in (appicon.ICO_NAME, appicon.PNG_NAME, appicon.GIF_NAME):
        path = _os.path.join(d, name)
        assert _os.path.isfile(path) and _os.path.getsize(path) > 0, f"图标缺失或为空：{name}"

    with open(_os.path.join(d, appicon.ICO_NAME), "rb") as fp:
        blob = fp.read()
    reserved, kind, count = struct.unpack("<HHH", blob[:6])
    assert reserved == 0 and kind == 1, "ICO 文件头非法"
    sizes, offsets = [], []
    for i in range(count):
        w, h, _, _, planes, bpp, length, offset = struct.unpack(
            "<BBBBHHII", blob[6 + 16 * i:22 + 16 * i])
        assert w == h and planes == 1 and bpp == 32, f"第 {i} 档 ICO 表项非法"
        assert offset + length <= len(blob), f"第 {i} 档数据越界"
        sizes.append(w or 256)
        offsets.append(offset)
    assert tuple(sizes) == appicon.EXPECTED_ICO_SIZES, f"ICO 档位不符：{sizes}"
    assert len(set(offsets)) == count, "ICO 各档数据偏移重复"
    print("✅ 38 图标资源齐备且 ICO 含 9 档尺寸")

    with mock.patch.object(_sys, "_MEIPASS", _os.path.join("fake", "meipass"), create=True):
        assert appicon.assets_dir() == _os.path.join("fake", "meipass", appicon.ASSET_DIR), \
            "打包模式下图标目录应取 sys._MEIPASS"

    if _os.name == "nt":
        import ctypes
        handle = ctypes.windll.user32.LoadImageW(
            None, _os.path.join(d, appicon.ICO_NAME), 1, 0, 0, 0x0010)
        assert handle, "Windows LoadImage 无法加载该 ICO"
        ctypes.windll.user32.DestroyIcon(handle)
        print("✅ 39 Windows 可正常加载该 ICO")

    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"⏭️  40 跳过 Tk 加载校验（无图形环境：{exc}）")
        return
    root.withdraw()
    try:
        applied = appicon.apply_icon(root)
        assert "png" in applied and "ico" in applied, f"图标未生效：{applied}"
        assert appicon._keep_alive, "PhotoImage 引用未保留，可能被 GC 回收"
    finally:
        root.destroy()
    print(f"✅ 40 Tk 实际加载生效（{applied}）")


def run_gui_defaults():
    """界面默认状态：监控默认关闭、双产品占位、参数保存可落盘。"""
    import json
    import os as _os
    import tempfile
    import tkinter as tk

    import gui

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"⏭️  41 跳过界面默认状态校验（无图形环境：{exc}）")
        return
    root.withdraw()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "app": {"name": "T", "version": "v9.9.9"},
                "runtime": {"state_file": _os.path.join(tmp, "state.json")},
                "sources": {"products": [
                    {"key": "jicunjin", "name": "积存金", "unit": "元/克",
                     "buy_label": "主动积存价", "sell_label": "赎回价", "alert": True},
                    {"key": "yicunjin", "name": "易存金", "unit": "元/克",
                     "buy_label": "买入价", "sell_label": "回购价", "alert": False},
                ]},
                "alert": {"cooldown_seconds": 600, "jump_alert_diff": 1.0,
                          "price_tolerance": 0.01},
                "schedule": {"trading_interval_seconds": 60},
            }
            config_path = _os.path.join(tmp, "config.json")
            app = gui.MonitorApp(root, cfg, config_path=config_path)
            assert app.toggle_var.get() is False, "界面启动时监控开关应为关闭"
            assert not app.engine.is_running, "界面启动时不应运行监控引擎"
            assert app.status_label.cget("text") == "● 已暂停", "启动时徽标应为「已暂停」"
            assert app.settings_button.cget("text") == "参数设置"
            assert len(gui.PARAM_SPECS) == 4
            assert str(app.log_text.cget("wrap")) == "word", "日志区应自动换行"
            assert int(app.log_text.tag_cget("INFO", "lmargin2")) > 0, "日志续行应缩进"
            assert app.log_text.master.winfo_class() == "Frame", "日志文本框应位于容器 Frame 内"
            depth, node = 0, app.log_text.master
            while node is not app.root and depth < 20:
                node, depth = node.master, depth + 1
            assert node is app.root and depth >= 3, f"日志文本框嵌套层级异常：depth={depth}"
            for key in ("jicunjin_buy", "jicunjin_sell", "jicunjin_high", "jicunjin_low",
                        "yicunjin_buy", "yicunjin_sell", "yicunjin_high", "yicunjin_low"):
                assert app.metric_labels[key].cget("text") == "--", f"{key} 未启动时应为占位符"
            assert "cross" not in app.quality_labels, "已移除交叉校验展示"

            # 易存金卡片标题应标注「仅展示」
            titles = []

            def walk(widget):
                for child in widget.winfo_children():
                    try:
                        if "仅展示" in str(child.cget("text")):
                            titles.append(str(child.cget("text")))
                    except tk.TclError:
                        pass
                    walk(child)

            walk(root)
            assert len(titles) == 1 and "易存金" in titles[0], titles

            # 参数保存落盘：写临时配置并读回校验
            app.config["schedule"]["trading_interval_seconds"] = 120
            app.config["alert"]["cooldown_seconds"] = 900
            gui.write_config(config_path, app.config)
            with open(config_path, encoding="utf-8") as fp:
                saved = json.load(fp)
            assert saved["schedule"]["trading_interval_seconds"] == 120
            assert saved["alert"]["cooldown_seconds"] == 900
    finally:
        root.destroy()
    print("✅ 41 界面默认暂停、双产品占位与参数落盘")


def run_gui_alert_window():
    """界面保存告警时段：非法输入弹窗并拒绝，合法写入配置，留空恢复全时段。"""
    import json
    import os as _os
    import tempfile
    import tkinter as tk
    from unittest import mock

    import gui

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"⏭️  42 跳过告警时段界面校验（无图形环境：{exc}）")
        return
    root.withdraw()

    class Entry:
        def __init__(self, value=""):
            self.value = value
            self.focused = False

        def get(self):
            return self.value

        def focus_set(self):
            self.focused = True

    class Win:
        def __init__(self):
            self.destroyed = False

        def destroy(self):
            self.destroyed = True

    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "app": {"name": "T", "version": "v9.9.9"},
                "runtime": {"state_file": _os.path.join(tmp, "state.json")},
                "sources": {"products": [
                    {"key": "jicunjin", "name": "积存金", "unit": "元/克",
                     "buy_label": "主动积存价", "sell_label": "赎回价", "alert": True},
                ]},
                "alert": {"cooldown_seconds": 600, "jump_alert_diff": 1.0,
                          "price_tolerance": 0.01},
                "schedule": {"trading_interval_seconds": 60, "open_time": "09:10",
                             "close_time": "02:30", "paused_windows": [], "holidays": [],
                             "alert_window": None},
            }
            config_path = _os.path.join(tmp, "config.json")
            app = gui.MonitorApp(root, cfg, config_path=config_path)

            def entries(start, end):
                return {
                    "trading_interval_seconds": Entry("60"),
                    "cooldown_seconds": Entry("600"),
                    "jump_alert_diff": Entry("1.0"),
                    "price_tolerance": Entry("0.01"),
                    "alert_start": Entry(start),
                    "alert_end": Entry(end),
                }

            errors = []
            with mock.patch.object(gui.messagebox, "showerror",
                                   side_effect=lambda title, msg, **kw: errors.append((title, msg))):
                win = Win()
                app._save_settings(win, entries("08:00", "15:30"))
            assert errors and "不在日常开市时间" in errors[0][1], errors
            assert not win.destroyed, "非法时段不应关闭设置窗口"
            assert not _os.path.exists(config_path), "非法时段不应写入配置"
            assert app.config["schedule"]["alert_window"] is None, "非法时段不应改动内存配置"
            assert app.quality_labels["window"].cget("text") == "全时段（跟随开市）"

            win = Win()
            app._save_settings(win, entries("20:00", "02:30"))
            assert win.destroyed, "合法时段应保存并关闭窗口"
            with open(config_path, encoding="utf-8") as fp:
                saved = json.load(fp)
            assert saved["schedule"]["alert_window"] == ["20:00", "02:30"], saved["schedule"]
            assert app.quality_labels["window"].cget("text") == "20:00–02:30"

            win = Win()
            app._save_settings(win, entries("", ""))
            with open(config_path, encoding="utf-8") as fp:
                saved = json.load(fp)
            assert saved["schedule"]["alert_window"] is None, "留空应恢复全时段"
            assert app.quality_labels["window"].cget("text") == "全时段（跟随开市）"
        print("✅ 42 界面告警时段：非法弹窗拒绝、合法落盘、留空恢复全时段")
    finally:
        root.destroy()


if __name__ == "__main__":
    run()
    run_calendar()
    run_alert_window()
    run_qq_channel()
    run_qq_bot()
    run_engine()
    run_version()
    run_icon()
    run_gui_defaults()
    run_gui_alert_window()

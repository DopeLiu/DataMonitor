"""trigger / 交易日历 / QQ 通道 / 查询服务 / 引擎 / 界面 单元测试（不依赖网络）。"""

from datetime import date, datetime, timedelta

import trading_calendar as tc
import trigger

# ---- 新建行交易时段配置（本地测试用简化版，不依赖外部库） ----
SCHED = {
    "open_time": "09:10",
    "close_time": "02:30",
    "paused_windows": [
        ["2026-12-25 15:30", "2026-12-28 09:10"],
        ["2026-12-31 15:30", "2027-01-04 09:10"],
    ],
    "use_cn_calendar": False,
    "holidays": [],
}

CFG = {
    "alert": {
        "cooldown_seconds": 300,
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
    return {"ts": "2026-12-25 10:00:00", "products": list(quotes)}


def run():
    t0 = datetime(2026, 12, 24, 10, 0, 0)   # 盘中，非开盘播报窗口
    state = {}

    # 1. 日切首轮：各产品以当前价初始化基准，不告警
    a = trigger.evaluate(make_data(), state, CFG, now=t0)
    assert a == [], f"日切首轮不应告警: {a}"
    p = state["products"]
    assert p["jicunjin"]["seen_high"] == 784.42 and p["yicunjin"]["seen_low"] == 798.30, state
    print("✅ 1 日切初始化（双产品各自取当前价为基准）")

    # 2. 积存金刷新当日新高 -> 仅该产品告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 790.00, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=15))
    assert len(a) == 1 and a[0]["type"] == "high" and a[0]["product"] == "jicunjin", a
    assert "积存金" in a[0]["label"], a
    print("✅ 2 积存金创当日新高告警")

    # 3. 冷却期内再创新高 -> 不告警，但基准已更新
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 792.00, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=60))
    assert a == [], f"冷却期内不应告警: {a}"
    assert state["products"]["jicunjin"]["seen_high"] == 792.00, state
    print("✅ 3 冷却期抑制重复告警")

    # 4. 冷却期过后再创新高 -> 告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 794.00, "积存金"),
        make_quote("yicunjin", 798.30, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=400))
    assert len(a) == 1 and a[0]["type"] == "high", a
    print("✅ 4 冷却期后恢复告警")

    # 5. 易存金创新高、积存金创新低 -> 两条独立告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 780.00, "积存金"),
        make_quote("yicunjin", 805.00, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=420))
    types = {(x["product"], x["type"]) for x in a}
    assert types == {("jicunjin", "low"), ("yicunjin", "high")}, a
    print("✅ 5 双产品独立高低告警")

    # 6. 无变化 -> 不告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 780.00, "积存金"),
        make_quote("yicunjin", 805.00, "易存金"),
    ), state, CFG, now=t0 + timedelta(seconds=440))
    assert a == [], f"无变化不应告警: {a}"
    print("✅ 6 无变化不告警")

    # 7. 跨交易日 -> 重置基准，不告警
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 770.00, "积存金"),
        make_quote("yicunjin", 800.00, "易存金"),
    ), state, CFG, now=t0 + timedelta(days=1))
    assert a == [] and state["products"]["jicunjin"]["seen_high"] == 770.00, (a, state)
    print("✅ 7 跨交易日重置")

    # 8. 隔夜时段（凌晨 01:00）仍属前一交易日，不误切基准
    st = {"date": "2026-12-24", "products": {
        "jicunjin": {"seen_high": 790.00, "seen_low": 780.00,
                     "last_high_alert_ts": 0, "last_low_alert_ts": 0},
        "yicunjin": {"seen_high": 805.00, "seen_low": 800.00,
                     "last_high_alert_ts": 0, "last_low_alert_ts": 0},
    }}
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 785.00, "积存金"),
        make_quote("yicunjin", 802.00, "易存金"),
    ), st, CFG, now=datetime(2026, 12, 25, 1, 0, 0))
    assert a == [] and st["date"] == "2026-12-24", (a, st)
    print("✅ 8 隔夜时段不跨日误切")

    # 9. 开盘窗口内首轮 -> 开盘播报
    st = {}
    a = trigger.evaluate(make_data(), st, CFG, now=datetime(2026, 12, 24, 9, 12, 0))
    assert [x["type"] for x in a] == ["open"], a
    print("✅ 9 开盘后 5 分钟内首轮播报")

    # 10. 开盘窗口外启动 -> 不补发播报
    st = {}
    a = trigger.evaluate(make_data(), st, CFG, now=datetime(2026, 12, 24, 9, 20, 0))
    assert a == [], f"窗口外不应播报: {a}"
    print("✅ 10 盘中启动不补发开盘播报")

    # 11. 自定义买入价支持按产品分别配置
    cfg11 = dict(CFG, alert=dict(CFG["alert"], buy_below={"jicunjin": 781}))
    st11 = {"date": "2026-12-24", "products": {
        "jicunjin": {"seen_high": 790.00, "seen_low": 785.00,
                     "last_high_alert_ts": 0, "last_low_alert_ts": 0},
        "yicunjin": {"seen_high": 805.00, "seen_low": 800.00,
                     "last_high_alert_ts": 0, "last_low_alert_ts": 0},
    }}
    a = trigger.evaluate(make_data(
        make_quote("jicunjin", 780.00, "积存金"),
        make_quote("yicunjin", 780.00, "易存金"),
    ), st11, cfg11, now=t0)
    buys = [x for x in a if x["type"] == "buy"]
    assert len(buys) == 1 and buys[0]["product"] == "jicunjin", a
    print("✅ 11 自定义买入价按产品生效")

    # 12. 价格精度：小数不再被 int() 截断
    cfg12 = dict(CFG, alert=dict(CFG["alert"], price_tolerance=0.001))
    st12 = {"date": "2026-12-24", "products": {
        "jicunjin": {"seen_high": 784.40, "seen_low": 784.00,
                     "last_high_alert_ts": 0, "last_low_alert_ts": 0},
    }}
    a = trigger.evaluate(make_data(make_quote("jicunjin", 784.41, "积存金")),
                         st12, cfg12, now=t0)
    assert len(a) == 1 and a[0]["type"] == "high", f"0.01 级变化应被识别: {a}"
    print("✅ 12 小数精度识别")

    # 13. 消息展示的高/低取监控值，而非数据源字段
    st13 = {"date": "2026-12-24", "products": {
        "jicunjin": {"seen_high": 790.00, "seen_low": 780.00,
                     "last_high_alert_ts": 0, "last_low_alert_ts": 0},
        "yicunjin": {"seen_high": 805.00, "seen_low": 800.00,
                     "last_high_alert_ts": 0, "last_low_alert_ts": 0},
    }}
    d13 = make_data(make_quote("jicunjin", 785.00, "积存金"),
                    make_quote("yicunjin", 802.00, "易存金"))
    trigger.evaluate(d13, st13, CFG, now=t0)
    q13 = {q["key"]: q for q in d13["products"]}
    assert (q13["jicunjin"]["range_high"], q13["jicunjin"]["range_low"]) == (790.00, 780.00), q13
    assert (q13["yicunjin"]["range_high"], q13["yicunjin"]["range_low"]) == (805.00, 800.00), q13
    print("✅ 13 消息高/低取监控值")

    print("\n🎉 全部 trigger 测试通过")


def run_calendar():
    # 常规交易日：无午休，09:10-次日02:30 连续
    assert tc.is_market_open(datetime(2026, 12, 24, 10, 0), SCHED) is True
    assert tc.is_market_open(datetime(2026, 12, 24, 12, 0), SCHED) is True, "无午休"
    assert tc.is_market_open(datetime(2026, 12, 24, 21, 0), SCHED) is True, "夜间开市"
    assert tc.is_market_open(datetime(2026, 12, 25, 1, 0), SCHED) is True, "凌晨承接前一日"
    assert tc.is_market_open(datetime(2026, 12, 25, 2, 40), SCHED) is False, "每日日切休市"
    assert tc.is_market_open(datetime(2026, 12, 24, 9, 9), SCHED) is False, "09:10 前未开盘"
    assert tc.is_market_open(datetime(2026, 12, 24, 9, 10), SCHED) is True, "09:10 开盘"
    print("✅ 14 常规交易时段（含夜盘与每日日切）")

    # 官方暂停窗口：圣诞、元旦
    assert tc.is_market_open(datetime(2026, 12, 25, 15, 29), SCHED) is True
    assert tc.is_market_open(datetime(2026, 12, 25, 15, 30), SCHED) is False, "圣诞前提前收盘"
    assert tc.is_market_open(datetime(2026, 12, 26, 1, 0), SCHED) is False, "暂停窗口内"
    assert tc.is_market_open(datetime(2026, 12, 28, 9, 9), SCHED) is False
    assert tc.is_market_open(datetime(2026, 12, 28, 9, 10), SCHED) is True, "暂停结束恢复"
    assert tc.is_market_open(datetime(2027, 1, 1, 10, 0), SCHED) is False, "元旦暂停"
    assert tc.is_market_open(datetime(2027, 1, 4, 9, 10), SCHED) is True, "元旦后恢复"
    print("✅ 15 节假日暂停窗口（提前收盘/恢复时刻）")

    # 周末规则
    assert tc.is_market_open(datetime(2027, 1, 9, 1, 0), SCHED) is True, "周六凌晨承接周五"
    assert tc.is_market_open(datetime(2027, 1, 9, 4, 0), SCHED) is False, "周六白天休市"
    assert tc.is_market_open(datetime(2027, 1, 10, 10, 0), SCHED) is False, "周日休市"
    assert tc.is_market_open(datetime(2027, 1, 11, 8, 0), SCHED) is False, "周一开盘前"
    assert tc.is_market_open(datetime(2027, 1, 11, 9, 10), SCHED) is True, "周一开盘"
    print("✅ 16 周末与周一开盘规则")

    # 交易日判定
    assert tc.is_trading_day(date(2026, 12, 28), SCHED) is True
    assert tc.is_trading_day(date(2026, 12, 31), SCHED) is True, "提前收盘日仍为交易日"
    assert tc.is_trading_day(date(2027, 1, 1), SCHED) is False, "暂停窗口内非交易日"
    assert tc.is_trading_day(date(2027, 1, 9), SCHED) is False, "周六非交易日"
    assert tc.day_status_text(date(2026, 12, 26), SCHED) == "否（周末休市）"
    print("✅ 17 交易日判定")

    # 交易日归属（隔夜盘算前一日）
    assert tc.trading_date(datetime(2026, 12, 26, 1, 0), SCHED) == date(2026, 12, 25)
    assert tc.trading_date(datetime(2026, 12, 25, 9, 10), SCHED) == date(2026, 12, 25)
    print("✅ 18 交易日归属")

    # 距下次开盘
    assert tc.seconds_to_next_open(datetime(2026, 12, 24, 10, 0), SCHED) == 1
    assert tc.seconds_to_next_open(datetime(2026, 12, 24, 3, 0), SCHED) == 6 * 3600 + 10 * 60
    assert tc.seconds_to_next_open(datetime(2026, 12, 25, 15, 30), SCHED) == 65 * 3600 + 40 * 60
    assert tc.seconds_to_next_open(datetime(2027, 1, 9, 10, 0), SCHED) == 47 * 3600 + 10 * 60
    print("✅ 19 距下次开盘计算")

    # 市场状态文案
    assert tc.window_status_text(datetime(2026, 12, 24, 10, 0), SCHED) == "交易中"
    assert tc.window_status_text(datetime(2026, 12, 25, 16, 0), SCHED) == "节假日暂停交易"
    assert tc.window_status_text(datetime(2027, 1, 9, 10, 0), SCHED) == "周末休市"
    assert tc.window_status_text(datetime(2027, 1, 11, 8, 0), SCHED) == "未开盘"
    print("✅ 20 市场状态文案")

    # 无暂停窗口时的法定节假日兜底（不依赖 chinese_calendar）
    sched_custom = dict(SCHED, paused_windows=[], holidays=["2027-05-03"])
    assert tc.is_market_open(datetime(2027, 5, 3, 10, 0), sched_custom) is False
    assert tc.is_market_open(datetime(2027, 5, 4, 10, 0), sched_custom) is True
    print("✅ 21 自定义节假日兜底")

    print("\n🎉 全部交易日历测试通过")


def run_qq_channel():
    """用本地 mock 模拟 OneBot v11 协议端，验证 QQ 推送链路。"""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    import notifier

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

        def log_message(self, *args):  # 静音 HTTP 日志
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
    print("✅ 22 QQ(OneBot) 群/私聊推送与鉴权（双产品行情）")

    # 纯文本样式不应包含 markdown 标记
    text = notifier.build_message(alerts, data, "text")
    assert "**" not in text and "> " not in text and "积存金 创当日新高" in text
    print("✅ 23 QQ 纯文本样式渲染")

    # 开盘播报为独立模板，不含「创新高」字样
    opening = notifier.build_opening_message(data, "text")
    assert "今日开盘" in opening and "创新高" not in opening and "784.42" in opening
    print("✅ 24 开盘播报模板")

    # 未配置目标时应安全跳过
    empty_cfg = {"notify": {"qq": {"enabled": True, "api_base": "http://127.0.0.1:1",
                                   "access_token": "x", "targets": {}}}}
    assert notifier.notify(alerts, data, empty_cfg) is False, "未配置目标不应发送"
    print("✅ 25 未配置目标时安全跳过")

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

    import qq_bot

    received = []

    class NapCat(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            received.append((self.path, json.loads(self.rfile.read(length) or b"{}")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","retcode":0}')

        def log_message(self, *args):   # 静音 HTTP 日志
            pass

    napcat = HTTPServer(("127.0.0.1", 0), NapCat)
    threading.Thread(target=napcat.serve_forever, daemon=True).start()
    napcat_port = napcat.server_address[1]

    today = _dt.now().strftime("%Y-%m-%d")
    quote = make_data(
        make_quote("jicunjin", 784.42, "积存金", "主动积存价", "赎回价",
                   date=today, time="14:19:05", time_is_fetch=False),
        make_quote("yicunjin", 798.30, "易存金", "买入价", "回购价",
                   date=today, time="14:19:05", time_is_fetch=True),
    )
    cfg = {
        "alert": {"cooldown_seconds": 300, "price_tolerance": 0.01,
                  "buy_below": None, "sell_above": None},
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
                         "last_high_alert_ts": 0, "last_low_alert_ts": 0},
            "yicunjin": {"seen_high": 800.00, "seen_low": 795.00,
                         "last_high_alert_ts": 0, "last_low_alert_ts": 0},
        },
    }

    def trigger(event, expect=1, settle=0.6):
        """发送一条上报，返回 (HTTP 状态码, 期间收到的回复列表)。"""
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
                # 群聊 @ 机器人后发指令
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
                assert "涨破 800.01" in text and "跌破 794.99" in text, text
                print("✅ 32 群聊查询：@ 提问者并回复双产品价格与阈值")

                # 私聊指令
                _, replies = trigger({
                    "post_type": "message", "message_type": "private", "self_id": 10001,
                    "user_id": 654321, "raw_message": "#查询金价",
                })
                path, body = replies[0]
                assert path.endswith("/send_private_msg"), path
                assert body["user_id"] == 654321 and isinstance(body["message"], str), body
                print("✅ 33 私聊查询：直接回复纯文本")

                # 非指令文本
                _, replies = trigger({
                    "post_type": "message", "message_type": "group", "self_id": 10001,
                    "group_id": 123456, "user_id": 654321, "raw_message": "今天金价咋样",
                }, expect=0)
                assert replies == [], f"非指令不应回复: {replies}"
                print("✅ 34 非指令消息不响应")

                # 机器人自身消息（防自问自答）
                _, replies = trigger({
                    "post_type": "message", "message_type": "group", "self_id": 10001,
                    "group_id": 123456, "user_id": 10001, "raw_message": "#查询金价",
                }, expect=0)
                assert replies == [], f"自身消息不应回复: {replies}"
                print("✅ 35 机器人自身消息不响应")

                # 冷却期内重复查询只回一次
                trigger({"post_type": "message", "message_type": "private",
                         "self_id": 10001, "user_id": 777, "raw_message": "#查询金价"})
                _, replies = trigger({"post_type": "message", "message_type": "private",
                                      "self_id": 10001, "user_id": 777,
                                      "raw_message": "#查询金价"}, expect=0)
                assert replies == [], f"冷却期内不应重复回复: {replies}"
                print("✅ 36 冷却期内重复查询只回一次")

                # 非当日 state：不得展示过期阈值
                with open(state_path, "w", encoding="utf-8") as fp:
                    json.dump({"date": "2026-01-01", "products": {}}, fp)
                _, replies = trigger({
                    "post_type": "message", "message_type": "private",
                    "self_id": 10001, "user_id": 888, "raw_message": "#查询金价",
                })
                assert "尚未建立基准" in replies[0][1]["message"], replies[0][1]
                print("✅ 37 非当日 state 不展示过期阈值")

            # 取数失败：如实提示，不编造价格
            with mock.patch.object(qq_bot.collector, "fetch_all", return_value=None):
                _, replies = trigger({
                    "post_type": "message", "message_type": "private",
                    "self_id": 10001, "user_id": 999, "raw_message": "#查询金价",
                })
                assert "取数失败" in replies[0][1]["message"], replies[0][1]
                print("✅ 38 取数失败时如实提示")

            # NapCat 实际使用 chunked 传输（无 Content-Length），早期只认
            # Content-Length 会把所有上报判成空请求并回 400，导致指令永不触发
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
                print("✅ 39 chunked 上报（无 Content-Length）可正常接收")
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

    import monitor

    fake = make_data(
        make_quote("jicunjin", 784.42, "积存金", "主动积存价", "赎回价"),
        make_quote("yicunjin", 798.30, "易存金", "买入价", "回购价"),
    )
    cfg = {
        "sources": {"products": [
            {"key": "jicunjin", "name": "积存金", "type": "ccb_jicunjin"},
            {"key": "yicunjin", "name": "易存金", "type": "ccb_yicunjin"},
        ]},
        "alert": {"cooldown_seconds": 300, "price_tolerance": 0.01,
                  "buy_below": None, "sell_above": None},
        "schedule": dict(SCHED, trading_interval_seconds=15),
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

        # 未启动时 stop 应安全
        engine.stop()
        assert not engine.is_running, "未启动时不应处于运行态"

        # 下次唤醒：监控时段内按间隔，其余等到下一个开盘
        assert engine.next_interval(datetime(2026, 12, 24, 10, 0)) == 15
        assert engine.next_interval(datetime(2026, 12, 24, 3, 0)) == 6 * 3600 + 10 * 60
        assert engine.next_interval(datetime(2026, 12, 25, 16, 0)) == 65 * 3600 + 10 * 60, \
            "圣诞暂停应等到 12-28 09:10"
        assert engine.next_interval(datetime(2027, 1, 9, 10, 0)) == 47 * 3600 + 10 * 60, \
            "周六应等到周一 09:10"
        print("✅ 26 引擎下次唤醒时刻")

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
    print("✅ 27 引擎启停、回调与状态持久化")


def run_version():
    """版本号唯一来源校验：代码读取 config，文档标记与 config 一致。"""
    import json as _json
    import os as _os
    import tempfile

    import monitor
    import notifier

    base = _os.path.dirname(_os.path.abspath(__file__))
    with open(_os.path.join(base, "config.json"), encoding="utf-8") as fp:
        cfg = _json.load(fp)

    app_name, version = monitor.app_info(cfg)
    assert app_name and version, "config 应配置 app.name 与 app.version"

    # 缺失 app 段时回退到兜底值，不应抛异常
    assert monitor.app_info({}) == (monitor.DEFAULT_APP_NAME, monitor.DEFAULT_VERSION)

    # 引擎应从 config 读取版本号
    with tempfile.TemporaryDirectory() as tmp:
        engine = monitor.MonitorEngine(cfg, _os.path.join(tmp, "state.json"))
        assert engine.version == version, "引擎版本号应取自 config"
        assert engine.app_name == app_name

    # 启动通知应包含该版本号
    assert version in notifier.build_startup_message(None, cfg, version)


def run_icon():
    """窗口图标资源校验：文件齐备、ICO 结构合法且档位齐全、Tk 能实际加载。"""
    import os as _os
    import struct
    import sys as _sys
    from unittest import mock

    import appicon

    d = appicon.assets_dir()
    assert _os.path.isdir(d), f"图标目录不存在：{d}"
    for name in (appicon.ICO_NAME, appicon.PNG_NAME, appicon.GIF_NAME):
        path = _os.path.join(d, name)
        assert _os.path.isfile(path) and _os.path.getsize(path) > 0, f"图标缺失或为空：{name}"

    # ICO 目录结构：档位应为 16~256px 共 9 档，表项与数据偏移均须合法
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
    print("✅ 28 图标资源齐备且 ICO 含 9 档尺寸")

    # 打包模式：存在 sys._MEIPASS 时应指向解包目录
    with mock.patch.object(_sys, "_MEIPASS", _os.path.join("fake", "meipass"), create=True):
        assert appicon.assets_dir() == _os.path.join("fake", "meipass", appicon.ASSET_DIR), \
            "打包模式下图标目录应取 sys._MEIPASS"

    # Windows 能否实际解析该 ICO（手工封装的容器需经系统 LoadImage 验证）
    if _os.name == "nt":
        import ctypes
        handle = ctypes.windll.user32.LoadImageW(
            None, _os.path.join(d, appicon.ICO_NAME), 1, 0, 0, 0x0010)  # IMAGE_ICON, LR_LOADFROMFILE
        assert handle, "Windows LoadImage 无法加载该 ICO"
        ctypes.windll.user32.DestroyIcon(handle)
        print("✅ 29 Windows 可正常加载该 ICO")

    # 真实加载（无图形环境时跳过，不影响其余用例）
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"⏭️  30 跳过 Tk 加载校验（无图形环境：{exc}）")
        return
    root.withdraw()
    try:
        applied = appicon.apply_icon(root)
        assert "png" in applied and "ico" in applied, f"图标未生效：{applied}"
        assert appicon._keep_alive, "PhotoImage 引用未保留，可能被 GC 回收"
    finally:
        root.destroy()
    print(f"✅ 30 Tk 实际加载生效（{applied}）")


def run_gui_defaults():
    """界面默认状态：监控默认关闭（不启引擎、不发通知）、日志区自动换行。"""
    import os as _os
    import tempfile
    import tkinter as tk

    import gui

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"⏭️  31 跳过界面默认状态校验（无图形环境：{exc}）")
        return
    root.withdraw()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "app": {"name": "T", "version": "v9.9.9"},
                "runtime": {"state_file": _os.path.join(tmp, "state.json")},
                "sources": {"products": [
                    {"key": "jicunjin", "name": "积存金", "unit": "元/克",
                     "buy_label": "主动积存价", "sell_label": "赎回价"},
                    {"key": "yicunjin", "name": "易存金", "unit": "元/克",
                     "buy_label": "买入价", "sell_label": "回购价"},
                ]},
            }
            app = gui.MonitorApp(root, cfg)
            assert app.toggle_var.get() is False, "界面启动时监控开关应为关闭"
            assert not app.engine.is_running, "界面启动时不应运行监控引擎"
            assert app.status_label.cget("text") == "● 已暂停", "启动时徽标应为「已暂停」"
            assert str(app.log_text.cget("wrap")) == "word", "日志区应自动换行"
            assert int(app.log_text.tag_cget("INFO", "lmargin2")) > 0, "日志续行应缩进"
            assert app.log_text.master.winfo_class() == "Frame", "日志文本框应位于容器 Frame 内"
            # 必须嵌在根窗口之下若干层：漏传 master 会让它直接挂到根窗口，挤坏整个布局
            # （缩放的窗口不参与真实布局计算，故用结构层级而非像素宽度来判定）
            depth, node = 0, app.log_text.master
            while node is not app.root and depth < 20:
                node, depth = node.master, depth + 1
            assert node is app.root and depth >= 3, f"日志文本框嵌套层级异常：depth={depth}"
            for key in ("jicunjin_buy", "jicunjin_sell", "jicunjin_high", "jicunjin_low",
                        "yicunjin_buy", "yicunjin_sell", "yicunjin_high", "yicunjin_low"):
                assert app.metric_labels[key].cget("text") == "--", f"{key} 未启动时应为占位符"
            assert "cross" not in app.quality_labels, "已移除交叉校验展示"
    finally:
        root.destroy()
    print("✅ 31 界面默认暂停且双产品占位正常")


if __name__ == "__main__":
    run()
    run_calendar()
    run_qq_channel()
    run_qq_bot()
    run_engine()
    run_version()
    run_icon()
    run_gui_defaults()

"""
通知模块：QQ 推送（第三方协议端 OneBot v11，如 NapCat / SnowLuma / LLOneBot）。

· 客户只需在 QQ 内接收，无需安装任何额外软件
· 通过 HTTP 接口 /send_group_msg、/send_private_msg 主动推送
· ⚠ 第三方协议违反 QQ 用户协议，存在封号/掉线风险：
    务必使用小号、HTTP 服务仅监听 127.0.0.1、必须设置强 access_token，
    并保持较低发送频率。

消息渲染支持 text（默认，QQ 使用）与 markdown 两种样式，便于日后接入其它渠道。
"""

import json
import logging
import os
import platform
import time
from datetime import datetime

import requests

from . import trading_calendar
from . import trigger

log = logging.getLogger("datamonitor")

# 按通道记录最近一分钟内的发送时间戳，用于本地限流
_SENT_TS = {}
# 配置类问题只提示一次，避免告警频繁刷屏
_WARNED = set()


def _warn_once(key, message):
    if key not in _WARNED:
        _WARNED.add(key)
        log.warning(message)


def _rate_ok(channel, limit_per_minute):
    now = time.time()
    bucket = _SENT_TS.setdefault(channel, [])
    bucket[:] = [t for t in bucket if now - t < 60]
    if len(bucket) >= limit_per_minute:
        log.warning("[%s] 触发本地限流(%s 条/分钟)，本条暂缓", channel, limit_per_minute)
        return False
    bucket.append(now)
    return True


# --------------------------------------------------------------------------- #
# QQ（OneBot v11）
# --------------------------------------------------------------------------- #
def _post_onebot(url, payload, headers, timeout, label):
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.error("QQ 推送异常(%s): %s", label, exc)
        return False
    if data.get("status") == "ok" or data.get("retcode") == 0:
        return True
    log.error("QQ 推送失败(%s): %s", label, data)
    return False


def push_qq(text, qq_cfg):
    """通过 OneBot v11 协议端向配置的群/好友推送纯文本消息。

    返回 True 表示所有目标均发送成功。
    """
    base = (qq_cfg.get("api_base") or "").rstrip("/")
    token = qq_cfg.get("access_token") or ""
    timeout = qq_cfg.get("timeout_seconds", 10)
    targets = qq_cfg.get("targets") or {}
    groups = targets.get("groups") or []
    users = targets.get("users") or []

    if not base:
        _warn_once("qq_base", "QQ 通道未配置 api_base，跳过")
        return False
    if not groups and not users:
        _warn_once("qq_targets", "QQ 通道未配置推送目标(targets)，跳过")
        return False

    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    all_ok = True
    for group_id in groups:
        ok = _post_onebot(
            f"{base}/send_group_msg",
            {"group_id": group_id, "message": text},
            headers, timeout, f"群 {group_id}",
        )
        all_ok = all_ok and ok
    for user_id in users:
        ok = _post_onebot(
            f"{base}/send_private_msg",
            {"user_id": user_id, "message": text},
            headers, timeout, f"好友 {user_id}",
        )
        all_ok = all_ok and ok
    return all_ok


def push_qq_to(text, qq_cfg, group_id=None, user_id=None, at_user=None):
    """向指定群/好友发送一条消息（被动回复用，不走 targets、不占告警限流）。

    群聊且指定 at_user 时以 message 数组形式 @ 提问者，私聊发送纯文本。
    """
    base = (qq_cfg.get("api_base") or "").rstrip("/")
    if not qq_cfg.get("enabled") or not base:
        _warn_once("qq_reply_cfg", "QQ 通道未启用或未配置 api_base，无法回复查询")
        return False

    headers = {"Content-Type": "application/json"}
    token = qq_cfg.get("access_token") or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    timeout = qq_cfg.get("timeout_seconds", 10)

    if group_id:
        message = text
        if at_user:
            message = [
                {"type": "at", "data": {"qq": at_user}},
                {"type": "text", "data": {"text": "\n" + text}},
            ]
        return _post_onebot(
            f"{base}/send_group_msg",
            {"group_id": group_id, "message": message},
            headers, timeout, f"群 {group_id}",
        )
    if user_id:
        return _post_onebot(
            f"{base}/send_private_msg",
            {"user_id": user_id, "message": text},
            headers, timeout, f"好友 {user_id}",
        )
    _warn_once("qq_reply_target", "查询回复缺少会话标识，跳过")
    return False


# --------------------------------------------------------------------------- #
# 消息渲染
# --------------------------------------------------------------------------- #
def _render(title, fields, style):
    """按样式渲染消息：text（默认，QQ）或 markdown（供其它渠道扩展）。"""
    lines = [f"【{title}】"]
    for key, value in fields:
        lines.append(f"> {key}：{value}" if style == "markdown" else f"{key}：{value}")
    if style == "markdown":
        lines[0] = f"**{lines[0]}**"
    return "\n".join(lines)


def _range_text(quote):
    high = quote.get("range_high")
    low = quote.get("range_low")
    if high is None or low is None:
        return ""
    return f"（监控高/低 {high:.2f} / {low:.2f}）"


def _quote_line(quote):
    """单产品一行行情：买入价、卖出价与当日监控高低。"""
    unit = quote.get("unit", "元/克")
    return (
        f"{quote['buy_label']} {quote['buy_price']:.2f} ｜ "
        f"{quote['sell_label']} {quote['sell_price']:.2f} {unit}"
        f"{_range_text(quote)}"
    )


def _quote_time_text(quote):
    """行情时间；取数时间与源时间分开标注，避免把本地时间当成银行报价时间。"""
    date = quote.get("date") or ""
    clock = quote.get("time") or ""
    stamp = " ".join(x for x in (date, clock) if x).strip()
    if not stamp:
        return datetime.now().strftime("%Y.%m.%d %H:%M:%S")
    if quote.get("time_is_fetch") and clock:
        stamp = f"{stamp}（本地取数时间，源报价无时间戳）"
    if date and date != datetime.now().strftime("%Y-%m-%d"):
        stamp = f"{stamp}（非当日，当前休市）"
    return stamp


def _alert_fields(alerts, data):
    fields = [
        ("时间", datetime.now().strftime("%Y.%m.%d %H:%M:%S")),
        ("触发", "、".join(a["label"] for a in alerts)),
    ]
    for quote in data.get("products", []):
        fields.append((quote["name"], _quote_line(quote)))
    fields.append(("数据源", "建设银行官网（积存金实时报价、易存金报价）"))
    return fields


def build_message(alerts, data, style="text"):
    """组装告警消息。"""
    return _render("金价提醒", _alert_fields(alerts, data), style)


def build_opening_message(data, style="text"):
    """组装开盘播报消息，与「创新高/新低」告警完全分开。"""
    fields = [("时间", datetime.now().strftime("%Y.%m.%d %H:%M:%S"))]
    for quote in data.get("products", []):
        fields.append((quote["name"], _quote_line(quote)))
    fields.append(("数据源", "建设银行官网（积存金实时报价、易存金报价）"))
    return _render("今日开盘", fields, style)


def _threshold_fields(state, config, quote):
    """单产品的触发阈值行；只展示本交易日基准，避免过期数字误导。"""
    schedule = config.get("schedule", {})
    today = trading_calendar.trading_date(datetime.now(), schedule).isoformat()
    recorded = (state or {}).get("date")
    name = quote.get("name") or quote.get("key")
    if not quote.get("alert_enabled", True):
        return [("触发阈值", f"{name} 仅展示行情，不触发告警")]
    if recorded != today:
        hint = f"（记录停留在 {recorded}）" if recorded else ""
        return [("触发阈值", f"{name} 本交易日尚未建立基准{hint}")]

    limits = trigger.thresholds(state, config, quote.get("key"))
    if not limits:
        return [("触发阈值", f"{name} 本交易日尚未建立基准")]
    return [
        ("触发阈值",
         f"{name} 涨破 {limits['high']:.2f} 提醒 ｜ 跌破 {limits['low']:.2f} 提醒"),
    ]


def _status_text(config, running):
    """市场状态；running 为 None 表示调用方不提供监控运行状态。"""
    schedule = config.get("schedule", {})
    parts = [trading_calendar.window_status_text(datetime.now(), schedule)]
    if running is not None:
        parts.append("监控运行中" if running else "监控已暂停")
    return " · ".join(parts)


def build_query_message(data, state, config, running=None, style="text"):
    """组装「查询金价」回复：实时行情 + 当前告警阈值。

    data 为 None 表示取数失败，只回一条提示，不编造价格。
    """
    if not data:
        return _render("金价查询", [("结果", "取数失败，请稍后重试")], style)

    alert_cfg = config.get("alert", {})
    cooldown = alert_cfg.get("cooldown_seconds", 300)

    fields = []
    for quote in data.get("products", []):
        fields.append((f"{quote['name']}最新", _quote_line(quote)))
        fields.append((f"{quote['name']}报价时间", _quote_time_text(quote)))
    for quote in data.get("products", []):
        fields.extend(_threshold_fields(state, config, quote))

    fields.append(("告警冷却", f"同一产品同一方向 {cooldown} 秒内只提醒一次"))

    buy_below = alert_cfg.get("buy_below")
    sell_above = alert_cfg.get("sell_above")
    if buy_below or sell_above:
        fields.append(("自定义价位", f"买入 {buy_below} ｜ 卖出 {sell_above}"))

    fields.append(("数据源", "建设银行官网（积存金实时报价、易存金报价）"))
    fields.append(("状态", _status_text(config, running)))
    return _render("金价查询", fields, style)


def _startup_fields(data, config, version, pid):
    schedule = config.get("schedule", {})
    alert_cfg = config.get("alert", {})
    products = (config.get("sources") or {}).get("products") or []
    names = "、".join(p.get("name", p.get("key", "")) for p in products) or "未配置"
    open_time = schedule.get("open_time", "09:10")
    close_time = schedule.get("close_time", "02:30")
    today = datetime.now().date()
    now = datetime.now()

    fields = [
        ("启动时间", now.strftime("%Y.%m.%d %H:%M:%S")),
        ("程序版本", f"DataMonitor {version} ｜ Python {platform.python_version()} ｜ PID {pid}"),
        ("监控标的", f"建设银行 {names}"),
        ("轮询频率",
         f"开市 {schedule.get('trading_interval_seconds')}s ｜ "
         f"告警时段外与休市期间暂停检测 ｜ "
         f"告警冷却 {alert_cfg.get('cooldown_seconds')}s"),
        ("交易时段",
         f"周一 {open_time} 至周六 {close_time}（每日 {close_time}-{open_time} 休市；"
         f"节假日按建行公告暂停）"),
        ("告警时段", trading_calendar.alert_window_text(schedule)),
        ("今日交易日", trading_calendar.day_status_text(today, schedule)),
    ]

    if data:
        for quote in data.get("products", []):
            fields.append((quote["name"], _quote_line(quote)))
    elif (trading_calendar.is_market_open(now, schedule)
          and not trading_calendar.in_alert_window(now, schedule)):
        fields.append(("当前金价", "当前为非告警时段，未取数；进入告警时段后开始检测"))
    elif trading_calendar.is_monitor_window(now, schedule):
        fields.append(("当前金价", "⚠ 本次启动取数失败，稍后重试"))
    else:
        fields.append(("当前金价", "非监控时段（休市），开盘后开始检测"))

    fields.append(("数据源", "建设银行官网（积存金实时报价、易存金报价）"))
    fields.append(("通知渠道", channel_status(config)))
    return fields


def build_startup_message(data, config, version, pid=None, style="text"):
    """组装启动通知。data 允许为 None（启动取数失败时）。"""
    pid = pid if pid is not None else os.getpid()
    return _render("金价监控已启动", _startup_fields(data, config, version, pid), style)


# --------------------------------------------------------------------------- #
# 渠道状态与分发
# --------------------------------------------------------------------------- #
def _qq_targets(qq_cfg):
    targets = qq_cfg.get("targets") or {}
    return (targets.get("groups") or []) + (targets.get("users") or [])


def _qq_ready(notify_cfg):
    qq = notify_cfg.get("qq", {})
    return bool(qq.get("enabled")) and bool(qq.get("api_base")) and bool(_qq_targets(qq))


def channel_status(config):
    """返回通知渠道配置状态的简要描述，用于启动日志/通知。"""
    notify_cfg = config.get("notify", {})
    qq = notify_cfg.get("qq", {})
    if not qq.get("enabled"):
        return "QQ 通道未启用"
    n = len(_qq_targets(qq))
    return f"QQ(OneBot){'✅' if _qq_ready(notify_cfg) else '⚠未配置'}" + (f"[{n}个目标]" if n else "")


def _dispatch(text, config, kind):
    """推送到启用的渠道；返回 True 表示发送成功。"""
    notify_cfg = config.get("notify", {})
    qq_cfg = notify_cfg.get("qq", {})

    if not qq_cfg.get("enabled"):
        _warn_once("qq_disabled", "QQ 通道未启用，跳过推送")
        return False
    if not _qq_ready(notify_cfg):
        _warn_once("qq_cfg", "QQ 通道未配置 api_base 或 targets，跳过")
        return False
    if not _rate_ok("qq", qq_cfg.get("rate_limit_per_minute", 20)):
        return False
    if push_qq(text, qq_cfg):
        log.info("✅ %s已推送到 QQ", kind)
        return True
    return False


def notify(alerts, data, config):
    """推送告警。返回 True 表示发送成功。"""
    if not alerts:
        return False
    return _dispatch(build_message(alerts, data, "text"), config, "告警")


def notify_opening(data, config):
    """推送开盘播报。返回 True 表示发送成功。"""
    return _dispatch(build_opening_message(data, "text"), config, "开盘播报")


def notify_startup(data, config, version, pid=None):
    """推送启动通知。返回 True 表示发送成功。"""
    return _dispatch(
        build_startup_message(data, config, version, pid, "text"), config, "启动通知"
    )


if __name__ == "__main__":
    # 用伪造数据自测推送链路（需先在 config.json 填好 QQ 通道）
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # core/ 的上一级为项目根目录
    with open(os.path.join(base, "config.json"), "r", encoding="utf-8") as fp:
        cfg = json.load(fp)
    demo_data = {
        "ts": "2026-12-25 10:50:00",
        "products": [
            {"key": "jicunjin", "name": "积存金", "unit": "元/克",
             "buy_label": "主动积存价", "sell_label": "赎回价",
             "buy_price": 784.42, "sell_price": 778.42, "price": 784.42,
             "range_high": 785.00, "range_low": 780.00,
             "date": "2026-12-25", "time": "10:49:46", "time_is_fetch": False},
            {"key": "yicunjin", "name": "易存金", "unit": "元/克",
             "buy_label": "买入价", "sell_label": "回购价",
             "buy_price": 798.30, "sell_price": 778.80, "price": 798.30,
             "range_high": 798.80, "range_low": 798.00,
             "date": "2026-12-25", "time": "10:50:00", "time_is_fetch": True},
        ],
    }
    demo_alerts = [{"type": "high", "label": "积存金 创当日新高", "price": 784.42}]
    print("渠道状态:", channel_status(cfg))
    print("--- 消息预览 ---")
    print(build_message(demo_alerts, demo_data, "text"))
    print("--- 发送 ---")
    print(notify(demo_alerts, demo_data, cfg))

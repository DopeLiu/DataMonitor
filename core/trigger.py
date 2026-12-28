"""
触发逻辑与状态持久化（多产品：积存金 / 易存金）。

告警节流规则：
- 每个产品 10 分钟内（`alert.cooldown_seconds`，默认 600 秒）最多推送一次告警；
- 冷却期内出现小幅突破（新高/新低）不立即推送，持续记录极值，等冷却结束后补报；
- 例外：若本次极值相对「上次已报告的极值」涨/跌超过 `alert.jump_alert_diff`
  （默认 1.0 元/克），则不受冷却限制，立即推送。

其它：
- 每个产品各自用每轮最新价累计当日高/低，不采信数据源的 high/low 字段
- 日切按「交易日」重置（09:10 开始，次日 02:30 结束），隔夜时段不误切
- 交易日开盘后 5 分钟内的首轮取数，额外给出一条「今日开盘」播报
- 状态写入 state.json，进程重启不丢：
    {"date": "YYYY-MM-DD", "products": {"jicunjin": {...}, "yicunjin": {...}}}
"""

import json
import logging
import os
from datetime import datetime

from . import trading_calendar

log = logging.getLogger("datamonitor")

# 开盘播报窗口：开盘后 5 分钟内才播报，盘中重启不补发
OPEN_NOTICE_SECONDS = 300
DEFAULT_COOLDOWN_SECONDS = 600
DEFAULT_JUMP_DIFF = 1.0


def load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as fp:
            return json.load(fp)
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("读取状态文件失败，使用空状态: %s", exc)
        return {}


def save_state(state, path):
    """原子写入：先写临时文件再替换，避免其它线程读到半截 JSON。"""
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(state, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError as exc:
        log.error("写入状态文件失败: %s", exc)


def _round2(value, default=0.0):
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return default


def _break_price(seen, tolerance, up=True):
    """突破某个基准价所需的价格界线：涨破取 +，跌破取 -。

    判定（evaluate）与阈值展示（thresholds）共用本函数，
    避免两处口径漂移导致「显示涨破 908.21、实际 908.30 才响」。
    """
    return seen + tolerance if up else seen - tolerance


def _level(value, key):
    """告警价位支持统一数值，或按产品 key 分别配置。"""
    if isinstance(value, dict):
        return value.get(key)
    return value


def thresholds(state, config, key):
    """指定产品当前的触发阈值，返回 {seen_high, seen_low, high, low}；无基准返回 None。"""
    products = state.get("products") if isinstance(state, dict) else None
    pstate = (products or {}).get(key) or {}
    if "seen_high" not in pstate or "seen_low" not in pstate:
        return None
    try:
        seen_high = float(pstate["seen_high"])
        seen_low = float(pstate["seen_low"])
    except (TypeError, ValueError):
        return None
    tolerance = config.get("alert", {}).get("price_tolerance", 0.01)
    return {
        "seen_high": _round2(seen_high),
        "seen_low": _round2(seen_low),
        "high": _round2(_break_price(seen_high, tolerance)),
        "low": _round2(_break_price(seen_low, tolerance, up=False)),
    }


def _in_open_notice_window(now, schedule):
    """是否处于开盘播报窗口：交易时段开始后的 OPEN_NOTICE_SECONDS 内。"""
    try:
        hour, minute = (schedule.get("open_time") or "09:10").split(":")
        start = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    except (ValueError, AttributeError):
        return False
    return 0 <= (now - start).total_seconds() <= OPEN_NOTICE_SECONDS


def evaluate(data, state, config, now=None):
    """判定是否产生告警，并在 state 上就地更新状态。

    返回告警列表（可能为空）。调用方负责随后 save_state。
    告警项：{"type": "high"/"low"/"open"/"buy"/"sell", "label": str,
             "price": float, "product": key}
    同时把各产品实际监控到的当日高/低写入 quote["range_high"]/["range_low"]。
    """
    alerts = []
    products = (data or {}).get("products") or []
    if not products:
        return alerts

    now = now or datetime.now()
    alert_cfg = config.get("alert", {})
    cooldown = alert_cfg.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS)
    jump_diff = alert_cfg.get("jump_alert_diff", DEFAULT_JUMP_DIFF)
    tolerance = alert_cfg.get("price_tolerance", 0.01)
    schedule = config.get("schedule", {})
    today = trading_calendar.trading_date(now, schedule).isoformat()
    now_ts = now.timestamp()

    # 交易日切换：清空上一交易日的极值；隔夜时段仍归属前一交易日，不会误切
    if state.get("date") != today or not isinstance(state.get("products"), dict):
        state.clear()
        state.update({"date": today, "products": {}})
        log.info("日切重置：date=%s", today)
        if _in_open_notice_window(now, schedule):
            alerts.append({"type": "open", "label": "今日开盘", "price": 0.0})

    for quote in products:
        price_raw = quote.get("price")
        if not price_raw:
            continue
        key = quote.get("key") or quote.get("name")
        name = quote.get("name") or key
        price = _round2(price_raw)

        pstate = state["products"].setdefault(key, {})
        if "seen_high" not in pstate or "seen_low" not in pstate:
            pstate.update({
                "seen_high": price,
                "seen_low": price,
                "reported_high": price,
                "reported_low": price,
                "last_alert_ts": 0,
            })
        # 兼容旧状态文件字段缺失
        pstate.setdefault("reported_high", pstate["seen_high"])
        pstate.setdefault("reported_low", pstate["seen_low"])
        pstate.setdefault("last_alert_ts", 0)

        if price > pstate["seen_high"]:
            pstate["seen_high"] = price
        if price < pstate["seen_low"]:
            pstate["seen_low"] = price

        # 仅展示的产品（alert_enabled=False）只记录极值供界面展示，不参与触发判定
        if not quote.get("alert_enabled", True):
            quote["range_high"] = _round2(pstate["seen_high"])
            quote["range_low"] = _round2(pstate["seen_low"])
            continue

        high_gap = pstate["seen_high"] - pstate["reported_high"]
        low_gap = pstate["reported_low"] - pstate["seen_low"]
        high_break = high_gap > tolerance
        low_break = low_gap > tolerance
        cooldown_ok = now_ts - pstate["last_alert_ts"] >= cooldown
        alert_sent = False

        if high_break or low_break:
            jump_hit = ((high_break and high_gap > jump_diff)
                        or (low_break and low_gap > jump_diff))
            if cooldown_ok or jump_hit:
                if high_break and (not low_break or high_gap >= low_gap):
                    pstate["reported_high"] = pstate["seen_high"]
                    alerts.append({"type": "high", "label": f"{name} 创当日新高",
                                   "price": _round2(pstate["seen_high"]), "product": key})
                else:
                    pstate["reported_low"] = pstate["seen_low"]
                    alerts.append({"type": "low", "label": f"{name} 创当日新低",
                                   "price": _round2(pstate["seen_low"]), "product": key})
                pstate["last_alert_ts"] = now_ts
                alert_sent = True
            else:
                log.debug("%s 极值突破处于冷却期，等待补报（高差=%.2f 低差=%.2f）",
                          name, high_gap, low_gap)

        # 可选：自定义关键价位（同样受 10 分钟冷却约束，可按产品 key 单独配置或统一数值）
        if not alert_sent and cooldown_ok:
            buy_below = _level(alert_cfg.get("buy_below"), key)
            if buy_below and price <= buy_below:
                alerts.append({"type": "buy", "label": f"{name} 跌至买入价 {buy_below}",
                               "price": price, "product": key})
                alert_sent = True
            sell_above = _level(alert_cfg.get("sell_above"), key)
            if sell_above and price >= sell_above:
                alerts.append({"type": "sell", "label": f"{name} 涨至卖出价 {sell_above}",
                               "price": price, "product": key})
                alert_sent = True
            if alert_sent:
                pstate["last_alert_ts"] = now_ts

        quote["range_high"] = _round2(pstate["seen_high"])
        quote["range_low"] = _round2(pstate["seen_low"])

    return alerts

"""
交易时段日历：判断建设银行个人黄金积存（积存金）是否开市。

依据建行官方规则与公告：
- 常规时段：每周一 09:10 至周六 02:30；每日 02:30-09:10 为日切休市。
  即：
    · 周一至周五 09:10-24:00 开市
    · 周二至周六 00:00-02:30 开市（承接前一日，故周五夜间延续至周六凌晨）
    · 周一 00:00-02:30、周六 09:10 之后、周日全天休市
- 节假日：以 `schedule.paused_windows` 中的官方暂停时段为准（起点含、终点不含）。
  这些时段来自建行《关于个人黄金积存业务…节假日期间交易安排的公告》，
  已包含节前提前收盘、节后恢复开盘（均为 09:10）等特殊安排。
- 兜底：`schedule.holidays` 可手工列出一整天休市的日期（如未列入暂停窗口的节假日）。
- 自定义告警时段：`schedule.alert_window = ["HH:MM", "HH:MM"]`（可为空/缺省）。
  实际监控窗口 = 开市（含节假日暂停窗口）且 落在自定义告警时段内：
  先判断是否开市/是否节假日暂停，再看自定义时段；时段本身必须落在日常开市
  09:10–次日 02:30 内，允许跨零点（如 20:00–02:30）。未配置时默认全时段。

易存金属于实物贵金属业务，交易时段在白天，包含在积存金交易时段之内；
本工具统一按积存金开市时段取数（休市时段易存金报价也不变）。

其它约定：
- 交易日从 09:10 开始，跨零点后仍归属前一交易日（trading_date）。
- `is_market_open` 描述建行是否开市；`is_monitor_window` 在此基础上再叠加自定义告警时段：
  先开市、后时段，开市/节假日暂停优先于自定义时段。
"""

import datetime
import logging
import re

log = logging.getLogger("datamonitor")

_DEFAULT_OPEN = "09:10"
_DEFAULT_CLOSE = "02:30"
_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_WARNED_WINDOWS = set()   # 非法告警时段配置只告警一次，避免轮询刷屏


def _holiday_set(schedule):
    return set(schedule.get("holidays") or [])


def _parse_time(hhmm):
    hour, minute = hhmm.split(":")
    return datetime.time(int(hour), int(minute))


def _parse_dt(text):
    return datetime.datetime.strptime(text.strip(), "%Y-%m-%d %H:%M")


def _times(schedule):
    return (
        _parse_time(schedule.get("open_time") or _DEFAULT_OPEN),
        _parse_time(schedule.get("close_time") or _DEFAULT_CLOSE),
    )


def _clock_minutes(text):
    """把 "HH:MM" 解析为当日分钟数；格式或取值非法时抛 ValueError。"""
    match = _CLOCK_RE.match(str(text or "").strip())
    if not match:
        raise ValueError(f"时间格式应为 HH:MM：{text!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"时间取值超出范围：{text!r}")
    return hour * 60 + minute


def _format_clock(minutes):
    minutes %= 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _session_bounds(schedule):
    """日常开市区间的分钟数 (开盘, 收市)；收市跨零点时加 24 小时并入同一交易日。"""
    open_m = _clock_minutes(schedule.get("open_time") or _DEFAULT_OPEN)
    close_m = _clock_minutes(schedule.get("close_time") or _DEFAULT_CLOSE)
    if close_m <= open_m:
        close_m += 1440
    return open_m, close_m


def _to_session_minute(minutes, open_m):
    """把时钟分钟数换算到交易日轴上：早于开盘时刻的按次日计（+1440）。"""
    return minutes if minutes >= open_m else minutes + 1440


def _alert_bounds(schedule):
    """解析自定义告警时段，返回交易日轴上的 (start, end)；未配置或非法返回 None。"""
    window = (schedule or {}).get("alert_window")
    if not window:
        return None
    try:
        start_text, end_text = window
        open_m, close_m = _session_bounds(schedule)
        start_m = _to_session_minute(_clock_minutes(start_text), open_m)
        end_m = _to_session_minute(_clock_minutes(end_text), open_m)
    except (TypeError, ValueError):
        if repr(window) not in _WARNED_WINDOWS:
            _WARNED_WINDOWS.add(repr(window))
            log.warning("忽略非法的自定义告警时段配置：%r", window)
        return None
    if not (open_m <= start_m < end_m <= close_m):
        if repr(window) not in _WARNED_WINDOWS:
            _WARNED_WINDOWS.add(repr(window))
            log.warning("自定义告警时段超出日常开市时间，按全时段处理：%r", window)
        return None
    return start_m, end_m


def parse_alert_window(start_text, end_text, schedule=None):
    """校验界面输入的自定义告警时段（只按日常开市时间校验，不考虑节假日与周末）。

    返回规范化的 ("HH:MM", "HH:MM")；两项都留空返回 None（表示全时段）。
    输入不合理时抛 ValueError，消息可直接展示给用户。
    """
    schedule = schedule or {}
    start_raw = (start_text or "").strip()
    end_raw = (end_text or "").strip()
    if not start_raw and not end_raw:
        return None
    if not start_raw or not end_raw:
        raise ValueError("开始时间与结束时间需同时填写；两项都留空表示全时段（跟随开市）。")

    open_m, close_m = _session_bounds(schedule)
    open_txt, close_txt = _format_clock(open_m), _format_clock(close_m)
    span = f"日常开市时间 {open_txt} 至次日 {close_txt}"
    try:
        start_m = _to_session_minute(_clock_minutes(start_raw), open_m)
    except ValueError:
        raise ValueError(f"开始时间格式不正确：{start_raw!r}，请按 HH:MM 填写，如 09:10。") from None
    try:
        end_m = _to_session_minute(_clock_minutes(end_raw), open_m)
    except ValueError:
        raise ValueError(f"结束时间格式不正确：{end_raw!r}，请按 HH:MM 填写，如 02:30。") from None

    if not (open_m <= start_m < close_m):
        raise ValueError(f"开始时间 {start_raw} 不在{span}内。")
    if not (open_m < end_m <= close_m):
        raise ValueError(f"结束时间 {end_raw} 不在{span}内。")
    if end_m <= start_m:
        raise ValueError(
            f"结束时间必须晚于开始时间：{start_raw} 至 {end_raw} 没有有效时长"
            f"（跨零点时段按同一交易日填写，如 20:00 至 02:30）。"
        )
    return _format_clock(start_m), _format_clock(end_m)


def in_alert_window(now, schedule):
    """当前时刻是否落在自定义告警时段内；未配置视为全时段。

    只看时间点，不看是否开市；判断是否真正监控需再叠加 is_market_open。
    """
    bounds = _alert_bounds(schedule or {})
    if bounds is None:
        return True
    open_m, _ = _session_bounds(schedule or {})
    minute = _to_session_minute(now.hour * 60 + now.minute, open_m)
    start_m, end_m = bounds
    return start_m <= minute < end_m


def alert_window_text(schedule):
    """自定义告警时段的中文描述，用于界面、日志与通知。"""
    bounds = _alert_bounds(schedule or {})
    if bounds is None:
        return "全时段（跟随开市）"
    return f"{_format_clock(bounds[0])}–{_format_clock(bounds[1])}"


def _paused_windows(schedule):
    """把配置中的暂停窗口解析成 datetime 对（非法项跳过）。"""
    windows = []
    for item in schedule.get("paused_windows") or []:
        try:
            windows.append((_parse_dt(item[0]), _parse_dt(item[1])))
        except (TypeError, ValueError, IndexError):
            log.warning("忽略非法的暂停窗口配置：%s", item)
    return windows


def _in_paused_window(now, schedule):
    return any(start <= now < end for start, end in _paused_windows(schedule))


def holiday_name(day, schedule):
    """返回自定义节假日名称；不在 holidays 列表中返回 None。"""
    if day.isoformat() in _holiday_set(schedule):
        return "自定义节假日"
    return None


def is_trading_day(day, schedule):
    """是否为交易日：周一至周五、不在 holidays、且 10:00 不在官方暂停窗口内。"""
    if day.weekday() >= 5:
        return False
    if day.isoformat() in _holiday_set(schedule):
        return False
    probe = datetime.datetime.combine(day, datetime.time(10, 0))
    if _in_paused_window(probe, schedule):
        return False
    return True


def trading_date(now, schedule=None):
    """当前时刻所属交易日：09:10 之前仍算前一交易日（隔夜盘归属前一日）。"""
    open_t = _times(schedule or {})[0]
    if now.time() < open_t:
        return (now - datetime.timedelta(days=1)).date()
    return now.date()


def day_status_text(day, schedule):
    """交易日状态的中文描述，用于日志/通知。"""
    if is_trading_day(day, schedule):
        return "是"
    name = holiday_name(day, schedule)
    if name:
        return f"否（{name}休市）"
    if day.weekday() >= 5:
        return "否（周末休市）"
    return "否（休市）"


def is_market_open(now, schedule):
    """给定时刻建行积存金是否开市。"""
    if _in_paused_window(now, schedule):
        return False
    if now.date().isoformat() in _holiday_set(schedule):
        return False

    open_t, close_t = _times(schedule)
    current = now.time()

    # 00:00-02:30 的隔夜段承接前一日交易日
    if current < close_t:
        prev = now.date() - datetime.timedelta(days=1)
        return is_trading_day(prev, schedule)

    # 09:10 之后属于当日交易
    if current >= open_t:
        return is_trading_day(now.date(), schedule)

    return False


def is_monitor_window(now, schedule):
    """当前是否处于监控（告警）窗口：建行开市 且 落在自定义告警时段内。

    判断顺序：先看开市（含节假日暂停窗口、周末休市等），再看自定义告警时段；
    自定义时段外或休市期间都不监控、不取数。未配置自定义时段时等同于开市即监控。
    """
    return is_market_open(now, schedule) and in_alert_window(now, schedule)


def window_status_text(now, schedule):
    """当前市场状态的中文描述，用于查询回复、日志等需要「一句话说明」的场景。"""
    if is_monitor_window(now, schedule):
        return "交易中"
    if _in_paused_window(now, schedule):
        return "节假日暂停交易"
    name = holiday_name(now.date(), schedule)
    if name:
        return f"{name}休市"
    if is_market_open(now, schedule):
        return "非告警时段"     # 开市中，但在自定义告警时段之外
    if now.weekday() >= 5:
        return "周末休市"
    open_t, _ = _times(schedule)
    if now.time() < open_t:
        return "未开盘"
    return "已收盘"


def seconds_to_next_open(now, schedule):
    """距下一个监控窗口开始的秒数；已在窗口内返回 1。

    监控窗口 = 开市 且 自定义告警时段内，因此候选起点既包括每日开盘时刻，
    也包括自定义告警时段的起点，以及节假日暂停窗口的结束时刻。
    """
    if is_monitor_window(now, schedule):
        return 1

    open_t, _ = _times(schedule)
    bounds = _alert_bounds(schedule)
    candidates = []
    for offset in range(0, 46):
        day = now.date() + datetime.timedelta(days=offset)
        candidates.append(datetime.datetime.combine(day, open_t))
        if bounds is not None:
            # 交易日 day 的告警起点：分钟数 >= 1440 时自然落到次日凌晨
            candidates.append(datetime.datetime.combine(day, datetime.time())
                              + datetime.timedelta(minutes=bounds[0]))
    # 暂停窗口的结束时刻也可能就是下一次开市时刻
    candidates.extend(end for _, end in _paused_windows(schedule))

    for candidate in sorted(c for c in candidates if c > now):
        if is_monitor_window(candidate, schedule):
            return max(int((candidate - now).total_seconds()), 1)
    return 3600  # 兜底：极端情况下 1 小时后重试

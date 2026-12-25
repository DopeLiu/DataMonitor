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
- 兜底：未列入暂停窗口的日期，仍用 chinese_calendar 识别法定节假日、
  以及 `schedule.holidays` 自定义列表。

易存金属于实物贵金属业务，交易时段在白天，包含在积存金交易时段之内；
本工具统一按积存金开市时段取数（休市时段易存金报价也不变）。

其它约定：
- 交易日从 09:10 开始，跨零点后仍归属前一交易日（trading_date）。
- `is_market_open` 描述建行是否开市；`is_monitor_window` 与之一致。
"""

import datetime
import logging

log = logging.getLogger("datamonitor")

try:
    import chinese_calendar as _cc
except ImportError:  # pragma: no cover
    _cc = None

_warned_years = set()

_HOLIDAY_CN = {
    "New Year's Day": "元旦",
    "Spring Festival": "春节",
    "Tomb-sweeping Day": "清明节",
    "Labour Day": "劳动节",
    "Labor Day": "劳动节",
    "Dragon Boat Festival": "端午节",
    "Mid-autumn Festival": "中秋节",
    "National Day": "国庆节",
}

_DEFAULT_OPEN = "09:10"
_DEFAULT_CLOSE = "02:30"


def _lib_ready(schedule, day):
    """节假日库是否可用且覆盖该日期。"""
    if not schedule.get("use_cn_calendar", True) or _cc is None:
        return False
    try:
        _cc.is_workday(day)
        return True
    except NotImplementedError:
        if day.year not in _warned_years:
            _warned_years.add(day.year)
            log.warning("节假日库未覆盖 %s 年，回退为『工作日+自定义节假日+暂停窗口』规则", day.year)
        return False
    except Exception:  # noqa: BLE001
        return False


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


def is_statutory_holiday(day, schedule):
    """是否为法定节假日（不含普通周末；调休上班的周末不算）。"""
    if day.isoformat() in _holiday_set(schedule):
        return True
    if _lib_ready(schedule, day):
        on_holiday, name = _cc.get_holiday_detail(day)
        return bool(on_holiday and name)
    return False


def holiday_name(day, schedule):
    """返回节假日名称；普通周末或非节假日返回 None。"""
    if day.isoformat() in _holiday_set(schedule):
        return "自定义节假日"
    if _lib_ready(schedule, day):
        on_holiday, name = _cc.get_holiday_detail(day)
        if on_holiday and name:
            return _HOLIDAY_CN.get(name, name)
    return None


def is_trading_day(day, schedule):
    """是否为交易日：周一至周五、非法定节假日、且 10:00 不在官方暂停窗口内。"""
    if day.weekday() >= 5:
        return False
    if is_statutory_holiday(day, schedule):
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
    if is_statutory_holiday(now.date(), schedule):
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
    """当前是否处于监控窗口：建行开市即监控（含夜间时段）。"""
    return is_market_open(now, schedule)


def window_status_text(now, schedule):
    """当前市场状态的中文描述，用于查询回复等需要「一句话说明」的场景。"""
    if is_monitor_window(now, schedule):
        return "交易中"
    if _in_paused_window(now, schedule):
        return "节假日暂停交易"
    name = holiday_name(now.date(), schedule)
    if name:
        return f"{name}休市"
    if now.weekday() >= 5:
        return "周末休市"
    open_t, _ = _times(schedule)
    if now.time() < open_t:
        return "未开盘"
    return "已收盘"


def seconds_to_next_open(now, schedule):
    """距下一个监控窗口开始的秒数；已在窗口内返回 1。"""
    if is_monitor_window(now, schedule):
        return 1

    open_t, _ = _times(schedule)
    candidates = [
        datetime.datetime.combine(now.date() + datetime.timedelta(days=offset), open_t)
        for offset in range(0, 46)
    ]
    # 暂停窗口的结束时刻也可能就是下一次开市时刻
    candidates.extend(end for _, end in _paused_windows(schedule))

    for candidate in sorted(c for c in candidates if c > now):
        if is_monitor_window(candidate, schedule):
            return max(int((candidate - now).total_seconds()), 1)
    return 3600  # 兜底：极端情况下 1 小时后重试

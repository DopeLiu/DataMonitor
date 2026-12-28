"""
建行金价取数模块（基于 requests，无浏览器依赖）。

数据源（均为建设银行官网公开接口，无需登录）：
- 积存金（个人黄金积存）实时报价：
    先访问 TXCODE=100119 建立会话，再取 TXCODE=NGJS01，
    返回 JSON：Cst_Buy_Prc=主动积存价、Cst_Sell_Prc=赎回价、Tms=报价时间。
- 易存金（标准建行金）报价：
    依次尝试 http://www.ccb.com 与 http://gold.ccb.com 下的
    /cn/home/news/gjsycj01.xml，取 PM_PD_ID=291000001 行：
    Br_Sell_Prc=买入价、Br_Bybk_Prc=回购价。
    XML 本身不含报价时间，使用响应的 Last-Modified（源文件更新时间，转北京时间）。

要点：
- 积存金接口返回 Content-Type 是 text/html，但正文是 JSON；
  且必须先拿到会话 Cookie，否则会被重定向到网上银行登录页。
- 易存金的两个域名会轮流返回陈旧缓存（实测某一时刻一个是最新、另一个是
  2026-07-28 的旧文件），因此两个都请求，按 Last-Modified 选最新的一份。
- Python 3.13 的 OpenSSL 默认拒绝这些域名的旧式 TLS 重协商，
  故易存金走 HTTP（公开报价，不含账号或敏感信息）。
"""

import json
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests

log = logging.getLogger("datamonitor")

CCB_ORIGIN = "https://company1.ccb.com"
CCB_SESSION_URL = (
    CCB_ORIGIN + "/tran/WCCMainPlatV5?CCB_IBSVersion=V5"
    "&SERVLET_NAME=WCCMainPlatV5&TXCODE=100119"
)
CCB_JICUNJIN_URL = (
    CCB_ORIGIN + "/tran/WCCMainPlatV5?CCB_IBSVersion=V5"
    "&SERVLET_NAME=WCCMainPlatV5&TXCODE=NGJS01"
)
CCB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://company1.ccb.com/chn/home/gold_new/gjssy/index.shtml",
}
CCB_YICUNJIN_URLS = [
    "http://www.ccb.com/cn/home/news/gjsycj01.xml",
    "http://gold.ccb.com/cn/home/news/gjsycj01.xml",
]
YICUNJIN_PD_ID = "291000001"  # 易存金标的：标准建行金


def _price(value, label):
    """把接口返回的价格字符串转成正数，异常时抛 ValueError。"""
    try:
        price = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 非数值: {value!r}") from None
    if price <= 0:
        raise ValueError(f"{label} 价格异常: {price}")
    return price


def fetch_ccb_jicunjin(timeout=10):
    """取建行积存金实时报价（主动积存价 / 赎回价）。"""
    with requests.Session() as session:
        session.get(CCB_SESSION_URL, headers=CCB_HEADERS, timeout=timeout)
        resp = session.get(CCB_JICUNJIN_URL, headers=CCB_HEADERS, timeout=timeout)
    resp.raise_for_status()
    try:
        payload = json.loads(resp.text.strip())
    except ValueError as exc:
        raise ValueError(f"积存金接口返回不是 JSON：{resp.text[:60]!r}") from exc
    if str(payload.get("SUCCESS")).lower() != "true":
        raise ValueError(f"积存金接口返回失败：{payload.get('retMsg') or payload}")

    stamp = (payload.get("Tms") or "").strip()
    date, _, clock = stamp.partition(" ")
    return {
        "buy_price": _price(payload.get("Cst_Buy_Prc"), "主动积存价"),
        "sell_price": _price(payload.get("Cst_Sell_Prc"), "赎回价"),
        "date": date,
        "time": clock[:8],
        "time_is_fetch": False,
    }


def _parse_yicunjin_response(resp):
    """解析一份易存金 XML，返回 (更新时间戳, 报价 dict)。"""
    root = ET.fromstring(resp.content)
    for node in root.findall("ReferencePriceSettlement"):
        if (node.findtext("PM_PD_ID") or "").strip() != YICUNJIN_PD_ID:
            continue
        stamp = resp.headers.get("Last-Modified")
        updated_ts = 0.0
        if stamp:
            try:
                updated = parsedate_to_datetime(stamp).astimezone(
                    timezone(timedelta(hours=8)))
                date, clock, is_fetch, updated_ts = (
                    updated.strftime("%Y-%m-%d"), updated.strftime("%H:%M:%S"),
                    False, updated.timestamp())
            except (TypeError, ValueError):
                stamp = None
        if not stamp:
            now = datetime.now()
            date, clock, is_fetch = (
                now.strftime("%Y-%m-%d"), now.strftime("%H:%M:%S"), True)
        return updated_ts, {
            "buy_price": _price(node.findtext("Br_Sell_Prc"), "易存金买入价"),
            "sell_price": _price(node.findtext("Br_Bybk_Prc"), "易存金回购价"),
            "date": date,
            "time": clock,
            "time_is_fetch": is_fetch,
        }
    raise ValueError(f"易存金 XML 中未找到产品 {YICUNJIN_PD_ID}")


def fetch_ccb_yicunjin(timeout=10):
    """取建行易存金（标准建行金）买入价 / 回购价。

    两个域名会轮流返回旧缓存，因此都请求一遍，按 Last-Modified 选最新的一份。
    """
    candidates = []
    last_err = None
    for url in CCB_YICUNJIN_URLS:
        try:
            resp = requests.get(
                url, headers={"User-Agent": CCB_HEADERS["User-Agent"]}, timeout=timeout)
            resp.raise_for_status()
            candidates.append(_parse_yicunjin_response(resp))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            log.warning("易存金报价获取失败(%s): %s", url, exc)
    if not candidates:
        raise ValueError(f"易存金所有报价地址均失败：{last_err}")
    _, quote = max(candidates, key=lambda item: item[0])
    return quote


_FETCHERS = {
    "ccb_jicunjin": fetch_ccb_jicunjin,
    "ccb_yicunjin": fetch_ccb_yicunjin,
}


def fetch_all(config, retries=1):
    """逐个产品取数，返回统一结构；全部失败返回 None。

    返回：{"ts": 本地取数时间, "products": [quote, ...]}
    quote 字段：key/name/unit/buy_label/sell_label/alert_enabled/
                buy_price/sell_price/price(=买入价)/date/time/time_is_fetch/source
    单个产品失败只跳过该产品，不影响其余产品。
    """
    products = (config.get("sources") or {}).get("products") or []
    quotes = []
    for cfg in products:
        fetcher = _FETCHERS.get(cfg.get("type"))
        name = cfg.get("name") or cfg.get("key") or "未知产品"
        if fetcher is None:
            log.warning("%s 配置的数据源类型未知：%s", name, cfg.get("type"))
            continue

        quote = None
        last_err = None
        for attempt in range(retries + 1):
            try:
                quote = fetcher()
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                log.warning("%s 取数失败(第 %s 次): %s", name, attempt + 1, exc)
        if quote is None:
            log.error("%s 取数彻底失败: %s", name, last_err)
            continue

        quote.update({
            "key": cfg.get("key") or name,
            "name": name,
            "unit": cfg.get("unit", "元/克"),
            "buy_label": cfg.get("buy_label", "买入价"),
            "sell_label": cfg.get("sell_label", "卖出价"),
            "alert_enabled": bool(cfg.get("alert", True)),
            "source": f"建设银行({name})",
        })
        quote["price"] = quote["buy_price"]
        quotes.append(quote)
        log.info(
            "取数成功 %s ｜ %s=%.2f %s=%.2f 报价时间=%s %s",
            quote["source"], quote["buy_label"], quote["buy_price"],
            quote["sell_label"], quote["sell_price"], quote["date"], quote["time"],
        )

    if not quotes:
        log.error("全部产品取数失败")
        return None
    return {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "products": quotes,
    }


if __name__ == "__main__":
    import os

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # core/ 的上一级为项目根目录
    with open(os.path.join(base, "config.json"), "r", encoding="utf-8") as fp:
        cfg = json.load(fp)
    print(json.dumps(fetch_all(cfg), ensure_ascii=False, indent=2))

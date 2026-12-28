"""金价监控主程序（命令行入口）。图形界面入口见 gui.py。"""

import os
import time
from datetime import datetime

from core import notifier
from core import qq_bot
from core import trading_calendar
from core.monitor import (
    MonitorEngine,
    app_info,
    base_dir,
    load_config,
    setup_logging,
)

CONFIG_PATH = os.path.join(base_dir(), "config.json")


def main():
    config = load_config(CONFIG_PATH)
    runtime = config.get("runtime", {})
    log = setup_logging(os.path.join(base_dir(), runtime.get("log_file", "monitor.log")))
    state_path = os.path.join(base_dir(), runtime.get("state_file", "state.json"))

    today = datetime.now().date()
    app_name, version = app_info(config)
    log.info("=" * 52)
    log.info("%s %s 启动 (%s)", app_name, version,
             datetime.now().strftime("%Y.%m.%d %H:%M:%S"))
    products = (config.get("sources") or {}).get("products") or []
    log.info("数据源: 建设银行官网 ｜ %s",
             "、".join(f"{p.get('name', p.get('key'))}（{p.get('buy_label', '买入价')}）"
                      for p in products))
    log.info("通知渠道: %s", notifier.channel_status(config))
    log.info("告警时段: %s", trading_calendar.alert_window_text(config["schedule"]))
    log.info("今日 %s 是否交易日: %s", today,
             trading_calendar.day_status_text(today, config["schedule"]))
    log.info("=" * 52)

    engine = MonitorEngine(config, state_path)
    # 查询服务与监控循环解耦：关掉监控也能随时在 QQ 里查价
    query_server = qq_bot.QueryServer(
        config, state_path, on_status=lambda: engine.is_running
    )
    query_server.start()
    engine.start()
    try:
        while engine.is_running:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        query_server.stop()
        print("\n已停止监控。")


if __name__ == "__main__":
    main()

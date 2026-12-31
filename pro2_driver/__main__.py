"""Command-line and GUI entry point for Switch Pro 2 Wireless Driver."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time

from . import __app_name__, __version__
from .ble_driver import Pro2DriverManager, check_environment
from .config import DriverConfig, get_app_dir


def run_cli(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    print(f"=== {__app_name__} v{__version__} (CLI 模式) ===")

    env = check_environment()
    print(f"蓝牙适配器: {'OK (' + env.bluetooth_mac + ')' if env.bluetooth_available else env.bluetooth_error}")
    print(f"ViGEmBus : {'OK' if env.vigembus_available else env.vigembus_error}")
    if not env.vigembus_available:
        return 1

    cfg = DriverConfig.load()
    if args.mode:
        cfg.emulation_mode = args.mode
    if args.abxy:
        cfg.abxy_layout = args.abxy
    if args.no_pair:
        cfg.auto_pair_on_sync = False

    manager = Pro2DriverManager(cfg)
    manager.start()

    stop = False

    def _handle_sig(_sig, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    print("正在扫描 Switch 2 Pro 手柄... 长按顶部 Sync 键或按已配对手柄的任意键连接 (Ctrl+C 退出)")
    try:
        while not stop:
            time.sleep(0.5)
    finally:
        print("\n正在断开手柄并退出...")
        manager.stop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__app_name__)
    parser.add_argument("--cli", action="store_true", help="无界面命令行模式运行")
    parser.add_argument("--mode", choices=["xbox360", "ds4"], help="虚拟手柄模式")
    parser.add_argument("--abxy", choices=["xbox", "switch"], help="ABXY 键位布局")
    parser.add_argument("--no-pair", action="store_true", help="Sync 连接时不写入本机 MAC")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    args = parser.parse_args()

    if args.cli:
        return run_cli(args)

    try:
        from .gui import launch_gui

        launch_gui()
    except Exception:
        import ctypes
        import traceback
        from pathlib import Path

        err_text = traceback.format_exc()
        log_path = get_app_dir() / "crash.log"
        try:
            log_path.write_text(err_text, encoding="utf-8")
        except Exception:
            pass
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                f"Switch Pro 2 驱动启动失败，错误已保存到 crash.log:\n\n{err_text}",
                __app_name__,
                0x10,
            )
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

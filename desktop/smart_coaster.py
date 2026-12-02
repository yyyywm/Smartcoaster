#!/usr/bin/env python3
"""Smart Coaster desktop entry point."""
from __future__ import annotations

import argparse
from pathlib import Path
import queue
import sqlite3
import sys
import unittest

from coaster_app import __version__
from coaster_app.diagnostics import LOG, diagnostic_logging
from coaster_app.storage import Store, default_database_path, saved_database_path
from coaster_app.transport import DemoFeed, SerialFeed, available_ports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="智能杯垫桌面端")
    parser.add_argument("--port", default="auto", help="串口名，如 COM18；默认自动查找 ESP32-C3")
    parser.add_argument("--simulate", action="store_true", help="无硬件演示")
    parser.add_argument("--list", action="store_true", help="列出可用串口")
    parser.add_argument("--db", type=Path, help="临时覆盖 SQLite 数据库位置")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--selftest", action="store_true", help="运行离线测试")
    args = parser.parse_args(argv)

    if args.selftest:
        tests = unittest.defaultTestLoader.discover(str(Path(__file__).parent / "tests"))
        return 0 if unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful() else 1

    if args.list:
        try:
            ports = available_ports()
        except ImportError:
            print("缺少 pyserial：pip install -r desktop/requirements.txt", file=sys.stderr)
            return 1
        for name, description in ports:
            print(f"{name}  {description}")
        return 0

    if not args.simulate:
        try:
            import serial  # noqa: F401
        except ImportError:
            print("缺少 pyserial：pip install -r desktop/requirements.txt", file=sys.stderr)
            return 1

    with diagnostic_logging(default_database_path().parent / "logs", demo=args.simulate) as log_path:
        LOG.info("app.start version=%s demo=%s db_override=%s", __version__, args.simulate, args.db is not None)
        try:
            return run_app(args, log_path)
        finally:
            LOG.info("app.stop")


def run_app(args: argparse.Namespace, log_path: Path | None) -> int:
    from coaster_app.ui import App

    messages: queue.Queue = queue.Queue()
    feed = DemoFeed(messages) if args.simulate else SerialFeed(args.port, messages)
    path = args.db or default_database_path()
    try:
        saved = saved_database_path() if args.db is None and not args.simulate else None
        if saved is not None:
            path = saved
        if args.simulate and args.db is None:
            path = path.with_name("demo.db")
        store = Store(path, existing=saved is not None)
    except (OSError, ValueError, sqlite3.Error) as exc:
        LOG.error("database.open_failed error=%r", exc)
        import tkinter as tk
        from tkinter import messagebox

        dialog = tk.Tk()
        dialog.withdraw()
        try:
            messagebox.showerror("无法打开饮水数据库",
                                 f"请确认数据目录仍可访问。\n{path}\n{exc}",
                                 parent=dialog)
        finally:
            dialog.destroy()
        return 1
    app = None
    try:
        app = App(store, feed, messages, can_change_data_directory=args.db is None and not args.simulate,
                  log_path=log_path)
        app.mainloop()
    finally:
        if app is not None and not app._closing:
            app._shutdown()
        elif app is None:
            store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

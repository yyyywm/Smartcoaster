"""Tkinter dashboard and fullscreen drinking reminder."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import math
import os
import queue
import sqlite3
import sys
import time

from . import __version__
from .dpi import enable_native_dpi, set_windows_app_id

enable_native_dpi()
set_windows_app_id()

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from PIL import ImageTk

from .displays import monitor_bounds, position_window
from .diagnostics import LOG
from .calendar_view import ACHIEVED, MISSED, EMPTY, DrinkingCalendar
from .model import HydrationCore, Settings
from .reminder_image import frost_text_panel, import_picture, load_picture, render_picture
from .rounded_panel import RoundedField, RoundedPanel
from .soft_button import SoftButton
from .storage import Store
from .tray import TrayIcon
from .transport import DemoFeed, SerialFeed, available_ports
from .water_view import WaterLevelView


BG = "#F3F6F7"
PANEL = "#FFFFFF"
PANEL_ALT = "#E9F0F2"
TEXT = "#1D2B31"
MUTED = "#687982"
ACCENT = "#087DA4"
WATER = "#46B1D3"
ALERT = "#B96C43"
DANGER = "#A94C4C"
REMINDER_BG = "#10232C"
REMINDER_TEXT = "#F4FBFD"
REMINDER_MUTED = "#BDD0D7"
REMINDER_ACCENT = "#80DCCC"
RECORDS_PAGE_SIZE = 10
GOLDEN_RATIO = (1 + math.sqrt(5)) / 2
WINDOW_WIDTH = 1080
MIN_WINDOW_WIDTH = 960
IMAGE_MODES = {"智能适配": "smart", "铺满（会裁切）": "cover", "完整显示": "contain"}


class App(tk.Tk):
    def __init__(self, store: Store, feed, messages: queue.Queue, *,
                 can_change_data_directory=False, log_path: Path | None = None):
        super().__init__()
        self.store = store
        self.can_change_data_directory = can_change_data_directory
        self.log_path = log_path
        self._last_logged_status: tuple[str, float, float] | None = None
        self.feed = feed
        self.demo_mode = isinstance(feed, DemoFeed)
        self.messages = messages
        self.tray_actions: queue.Queue[str] = queue.Queue()
        self.tray = TrayIcon(Path(__file__).resolve().parent.parent / "assets" / "coaster.png",
                             self.tray_actions.put)
        self._tray_hidden = False
        settings = store.load_settings()
        last, alert, progress = store.load_runtime()
        self.core = HydrationCore(settings, last)
        self.cup_baseline_day = store.load_cup_baseline_day()
        LOG.info("app.settings empty_g=%r full_g=%r cup_baseline_day=%s interval_min=%s",
                 settings.cup_tare_g, settings.cup_full_g, self.cup_baseline_day, settings.interval_min)
        if alert is not None or progress:
            store.save_runtime(last, None, 0)
        self.core.begin_session(datetime.now().astimezone())
        self.weight_g: float | None = None
        self.device_state = "unknown"
        self.connection = False
        self.connection_detail = "连接中"
        self.calibration_sync_error = False
        self.last_frame_at: datetime | None = None
        self.alert_window: tk.Toplevel | None = None
        self.alert_windows: list[tk.Toplevel] = []
        self.alert_bounds: list[tuple[int, int, int, int]] = []
        self.alert_images: list[ImageTk.PhotoImage] = []
        self.alert_text_items: list[tuple[tk.Canvas, int]] = []
        self._closing = False
        self._tick_jobs: list[str] = []
        self.tare_pending: tuple[float, float] | None = None
        self.full_pending: tuple[float, float] | None = None
        self.zero_pending: float | None = None
        self.zero_in_flight_at: float | None = None
        self.records_page = 0
        self.records_dirty = True
        self.statistics_month = date.today().replace(day=1)
        self._statistics_signature = None
        self.delete_pending: tuple[str, float, tuple[int, ...]] | None = None

        self.title(f"智能杯垫 · 饮水提醒 · v{__version__}")
        self.configure(bg=BG)
        available_width = self.winfo_screenwidth() - 80
        available_height = self.winfo_screenheight() - 120
        width = min(WINDOW_WIDTH, available_width, round(available_height * GOLDEN_RATIO))
        height = round(width / GOLDEN_RATIO)
        left = max(0, (self.winfo_screenwidth() - width) // 2)
        top = max(0, (self.winfo_screenheight() - height - 60) // 2)
        self.geometry(f"{width}x{height}+{left}+{top}")
        self.minsize(min(MIN_WINDOW_WIDTH, width),
                     min(round(MIN_WINDOW_WIDTH / GOLDEN_RATIO), height))
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Unmap>", self._on_unmap)
        self._set_app_icon()
        self.bind_all("<Control-Shift-Q>", self._dismiss_alert)
        self._build()
        self.feed.start()
        self._schedule_tick(250)

    def _schedule_tick(self, delay_ms: int) -> None:
        self._tick_jobs.append(self.after(delay_ms, self._tick))

    def _set_app_icon(self) -> None:
        assets = Path(__file__).resolve().parent.parent / "assets"
        try:
            self.iconbitmap(str(assets / "coaster.ico"))
        except tk.TclError:
            try:
                self._app_icon = tk.PhotoImage(file=str(assets / "coaster.png"))
                self.iconphoto(True, self._app_icon)
            except tk.TclError:
                pass

    def _label(self, parent, text: str, size: int = 11, color: str = TEXT,
               bold: bool = False, **kwargs) -> tk.Label:
        return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=color,
                        font=("Microsoft YaHei UI", size, "bold" if bold else "normal"),
                        **kwargs)

    def _panel(self, parent, title: str) -> tk.Frame:
        panel = RoundedPanel(parent, surface=PANEL, padx=14, pady=10)
        self._label(panel, title, 10, MUTED, True).pack(anchor="w", pady=(0, 7))
        return panel

    def _build(self) -> None:
        settings = self.core.settings
        page = tk.Frame(self, bg=BG)
        page.pack(fill="both", expand=True)

        top = tk.Frame(page, bg=BG)
        top.pack(fill="x", padx=18, pady=(12, 8))
        top.columnconfigure(2, weight=1)
        self._label(top, "智能杯垫", 17, TEXT, True).grid(row=0, column=0, padx=(0, 16))
        navigation = tk.Frame(top, bg=PANEL_ALT, padx=3, pady=3)
        navigation.grid(row=0, column=1)
        self.view_buttons: dict[str, SoftButton] = {}
        for key, label in (("overview", "总览"), ("statistics", "统计"),
                           ("settings", "设置"), ("records", "数据")):
            button = SoftButton(navigation, text=label, command=lambda name=key: self._show_view(name),
                               bg=PANEL_ALT, fg=MUTED, relief="flat", padx=12, pady=4,
                               activebackground=PANEL, activeforeground=TEXT,
                               cursor="hand2")
            button.pack(side="left", padx=1)
            self.view_buttons[key] = button
        self.mode_var = tk.StringVar(value="提醒自动运行")
        tk.Label(top, textvariable=self.mode_var, bg=BG, fg=ACCENT,
                 font=("Microsoft YaHei UI", 9), anchor="w").grid(
                     row=0, column=2, sticky="ew", padx=(10, 8))
        self.conn_var = tk.StringVar(value="连接中")
        tk.Label(top, textvariable=self.conn_var, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9), padx=10, pady=4).grid(row=0, column=4)

        if not self.demo_mode:
            devices = tk.Frame(top, bg=BG)
            devices.grid(row=0, column=3, padx=(0, 8))
            self.port_var = tk.StringVar()
            self.port_combo = ttk.Combobox(devices, textvariable=self.port_var,
                                           state="readonly", width=15)
            self.port_combo.pack(side="left", padx=(0, 5))
            SoftButton(devices, text="刷新", command=self._refresh_ports,
                      bg=PANEL_ALT, fg=TEXT, relief="flat", padx=8, pady=4).pack(side="left", padx=(0, 5))
            self.connect_button = SoftButton(devices, text="断开连接", command=self._toggle_connection,
                                            bg=PANEL_ALT, fg=TEXT, relief="flat", padx=8, pady=4)
            self.connect_button.pack(side="left")
            self._refresh_ports()

        self.view_area = tk.Frame(page, bg=BG)
        self.view_area.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        self.views = {name: tk.Frame(self.view_area, bg=BG)
                      for name in ("overview", "statistics", "settings", "records")}
        content = self.views["overview"]
        content.columnconfigure(0, weight=1618, uniform="dashboard")
        content.columnconfigure(1, weight=1000, uniform="dashboard")
        content.rowconfigure(0, weight=1)

        left = tk.Frame(content, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        right = tk.Frame(content, bg=BG)
        right.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        water_panel = self._panel(left, "杯中水量")
        water_panel.pack(fill="both", expand=True)
        inner = tk.Frame(water_panel, bg=PANEL)
        inner.pack(fill="both", expand=True)
        display = tk.Frame(inner, bg=PANEL)
        display.pack(expand=True)
        self.water_view = WaterLevelView(display, surface=PANEL,
                                         outline="#78AAB9", water=WATER,
                                         highlight="#C9EFF8", text=MUTED)
        self.water_view.pack(side="left", padx=(0, 12))
        numbers = tk.Frame(display, bg=PANEL)
        numbers.pack(side="left", anchor="n", pady=(29, 0))
        self.water_status_var = tk.StringVar(value="等待杯垫")
        tk.Label(numbers, textvariable=self.water_status_var, bg=PANEL, fg=ACCENT,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w")
        self.water_var = tk.StringVar(value="-- ml")
        tk.Label(numbers, textvariable=self.water_var, bg=PANEL, fg=TEXT,
                 font=("Segoe UI Variable Display", 30, "bold")).pack(anchor="w", pady=(8, 2))
        self.water_meta_var = tk.StringVar(value="")
        tk.Label(numbers, textvariable=self.water_meta_var, bg=PANEL, fg=WATER,
                 font=("Microsoft YaHei UI", 10)).pack(anchor="w")
        self.water_note = tk.StringVar(value="等待杯垫数据")
        tk.Label(numbers, textvariable=self.water_note, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9), wraplength=220,
                 justify="left").pack(anchor="w", pady=(12, 0))
        self.water_action = SoftButton(numbers, text="管理杯子标定 →",
                                       command=lambda: self._show_view("settings"),
                                       bg=PANEL, fg=ACCENT, activebackground=PANEL,
                                       activeforeground=TEXT, relief="flat",
                                       font=("Microsoft YaHei UI", 9), padx=0, pady=0)
        self.water_action.pack(anchor="w", pady=(14, 0))
        if self.demo_mode:
            SoftButton(numbers, text="模拟喝水 150 ml", command=lambda: self.feed.simulate_drink(150),
                      bg=PANEL_ALT, fg=TEXT, relief="flat", padx=8, pady=5).pack(anchor="w", pady=12)

        right.rowconfigure(0, weight=1618, uniform="summary")
        right.rowconfigure(1, weight=1000, uniform="summary")
        right.columnconfigure(0, weight=1)
        today_panel = self._panel(right, "今日饮水")
        today_panel.grid(row=0, column=0, sticky="nsew", pady=(0, 5))
        today_body = tk.Frame(today_panel, bg=PANEL)
        today_body.pack(fill="x", expand=True)
        self.today_var = tk.StringVar(value="0 ml")
        self._label(today_body, "已确认饮水", 10, MUTED).pack(anchor="w")
        tk.Label(today_body, textvariable=self.today_var, bg=PANEL, fg=ACCENT,
                 font=("Segoe UI Variable Display", 28, "bold")).pack(anchor="w", pady=(6, 8))
        self.progress_canvas = tk.Canvas(today_body, height=12, bg=PANEL,
                                         highlightthickness=0)
        self.progress_canvas.pack(fill="x", pady=(4, 8))
        self.goal_var = tk.StringVar(value="")
        tk.Label(today_body, textvariable=self.goal_var, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.goal_remaining_var = tk.StringVar(value="")
        tk.Label(today_body, textvariable=self.goal_remaining_var, bg=PANEL,
                 fg=ACCENT, font=("Microsoft YaHei UI", 10)).pack(
                     anchor="w", pady=(16, 0))

        schedule = self._panel(right, "提醒计划")
        schedule.grid(row=1, column=0, sticky="nsew")
        schedule_body = tk.Frame(schedule, bg=PANEL)
        schedule_body.pack(fill="x", expand=True)
        self.next_var = tk.StringVar(value="等待设备")
        tk.Label(schedule_body, textvariable=self.next_var, bg=PANEL, fg=ALERT,
                 font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
        self.next_detail_var = tk.StringVar(value="")
        tk.Label(schedule_body, textvariable=self.next_detail_var, bg=PANEL,
                 fg=MUTED, font=("Microsoft YaHei UI", 9),
                 wraplength=260, justify="left").pack(anchor="w", pady=(9, 0))

        settings_view = self.views["settings"]
        settings_view.columnconfigure(0, weight=1618, uniform="settings")
        settings_view.columnconfigure(1, weight=1000, uniform="settings")
        settings_view.rowconfigure(0, weight=0)
        settings_panel = self._panel(settings_view, "饮水计划")
        settings_panel.grid(row=0, column=0, sticky="new", padx=(0, 5))
        calibration_panel = self._panel(settings_view, "杯子标定")
        calibration_panel.grid(row=0, column=1, sticky="new", padx=(5, 0))
        self.entries: dict[str, tk.Entry] = {}
        fields = (
            ("work_start", "上班时间", settings.work_start),
            ("work_end", "下班时间", settings.work_end),
            ("interval_min", "喝水间隔（分钟）", settings.interval_min),
            ("sip_target_ml", "每次提醒需喝（ml）", settings.sip_target_ml),
            ("daily_goal_ml", "每日目标（ml）", settings.daily_goal_ml),
            ("cup_capacity_ml", "参考杯容量（未标满杯）", settings.cup_capacity_ml),
        )
        grid = tk.Frame(settings_panel, bg=PANEL)
        grid.pack(fill="x")
        for index, (key, label, value) in enumerate(fields):
            row, col = divmod(index, 2)
            cell = tk.Frame(grid, bg=PANEL)
            cell.grid(row=row, column=col, sticky="ew", padx=(0, 8), pady=2)
            self._label(cell, label, 9, MUTED).pack(anchor="w")
            field = RoundedField(cell, surface="#EEF3F5", foreground=TEXT)
            entry = field.entry
            entry.insert(0, str(value))
            field.pack(fill="x")
            self.entries[key] = entry
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        SoftButton(settings_panel, text="保存设置", command=self._save_settings,
                  bg=ACCENT, fg=BG, activebackground=ACCENT, relief="flat",
                  font=("Microsoft YaHei UI", 10, "bold"), pady=5).pack(fill="x", pady=(8, 6))
        self._label(settings_panel, "提醒背景", 10, TEXT, True).pack(anchor="w", pady=(8, 3))
        self.image_name_var = tk.StringVar(value=settings.reminder_image_name or "默认纯色背景")
        self.image_path_var = tk.StringVar(value=settings.reminder_image_path)
        tk.Label(settings_panel, textvariable=self.image_name_var, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x")
        image_actions = tk.Frame(settings_panel, bg=PANEL)
        image_actions.pack(fill="x", pady=(5, 4))
        SoftButton(image_actions, text="选择图片", command=self._choose_reminder_image,
                  bg=PANEL_ALT, fg=TEXT, relief="flat", padx=10).pack(side="left", padx=(0, 6))
        SoftButton(image_actions, text="恢复默认", command=self._clear_reminder_image,
                  bg=PANEL_ALT, fg=TEXT, relief="flat", padx=10).pack(side="left", padx=(0, 8))
        self.image_mode_var = tk.StringVar(value=next(
            (label for label, mode in IMAGE_MODES.items()
             if mode == settings.reminder_image_mode), "智能适配"))
        self.image_mode_menu = SoftButton(
            image_actions, text=self.image_mode_var.get() + "  ⌄", bg=PANEL_ALT,
            fg=TEXT, padx=10, command=self._show_image_mode_menu)
        mode_menu = tk.Menu(self.image_mode_menu, tearoff=False, bg=PANEL_ALT,
                            fg=TEXT, activebackground=ACCENT, activeforeground=BG)
        for label in IMAGE_MODES:
            mode_menu.add_radiobutton(label=label, value=label,
                                      variable=self.image_mode_var)
        self.image_mode_popup = mode_menu
        self.image_mode_var.trace_add("write", lambda *_: self.image_mode_menu.configure(
            text=self.image_mode_var.get() + "  ⌄"))
        self.image_mode_menu.pack(side="left", fill="x", expand=True)
        self.image_status = tk.StringVar(value="小图智能居中，大图按比例铺满；选择后点保存设置。")
        tk.Label(settings_panel, textvariable=self.image_status, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9), anchor="w",
                 wraplength=520, justify="left").pack(fill="x")
        self._label(calibration_panel, "杯垫空着却显示有杯？移走所有物品后归零；杯子标定需重做。",
                    9, MUTED, wraplength=340, justify="left").pack(anchor="w", pady=(0, 8))
        self.zero_button = SoftButton(calibration_panel, text="杯垫空载归零",
                                     command=self._zero_pad,
                                     bg=PANEL_ALT, fg=TEXT, relief="flat", pady=5)
        self.zero_button.pack(fill="x", pady=(0, 14))
        self._label(calibration_panel, "先放空杯并记录；再装满水记录满杯重。",
                    9, MUTED, wraplength=340, justify="left").pack(anchor="w", pady=(0, 14))
        self.tare_button = SoftButton(calibration_panel, text="空杯放上后，记录空杯重",
                                     command=self._calibrate_cup,
                                     bg=PANEL_ALT, fg=TEXT, relief="flat", pady=5)
        self.tare_button.pack(fill="x")
        self.full_button = SoftButton(calibration_panel, text="加满水后，记录满杯重",
                                     command=self._calibrate_full,
                                     bg=PANEL_ALT, fg=TEXT, relief="flat", pady=5)
        self.full_button.pack(fill="x", pady=(6, 0))
        self.calibration_mode_var = tk.StringVar(value="")
        tk.Label(calibration_panel, textvariable=self.calibration_mode_var, bg=PANEL,
                 fg=ACCENT, font=("Microsoft YaHei UI", 10, "bold"),
                 anchor="w").pack(fill="x", pady=(22, 6))
        self.action_status = tk.StringVar(value="")
        self.action_status_label = tk.Label(calibration_panel, textvariable=self.action_status,
                                            bg=PANEL, fg=ACCENT,
                                            font=("Microsoft YaHei UI", 9), anchor="w",
                                            justify="left", wraplength=335)
        self.action_status_label.pack(fill="x", pady=(5, 12))
        self.tare_var = tk.StringVar(value="")
        tk.Label(calibration_panel, textvariable=self.tare_var, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(2, 0))
        self.full_var = tk.StringVar(value="")
        tk.Label(calibration_panel, textvariable=self.full_var, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(2, 0))

        recent_panel = self._panel(self.views["records"], "饮水记录")
        recent_panel.pack(fill="both", expand=True)
        location = tk.Frame(recent_panel, bg=PANEL)
        location.pack(fill="x", pady=(0, 8))
        self._label(location, "存储目录", 9, MUTED).pack(side="left", padx=(0, 8))
        self.data_directory_var = tk.StringVar(value=str(self.store.path.parent))
        if self.can_change_data_directory:
            SoftButton(location, text="更改目录…", command=self._change_data_directory,
                       bg=PANEL_ALT, fg=TEXT, padx=12, pady=5).pack(side="right", padx=(8, 0))
        ttk.Entry(location, textvariable=self.data_directory_var, state="readonly").pack(
            side="left", fill="x", expand=True)
        actions = tk.Frame(recent_panel, bg=PANEL)
        actions.pack(fill="x", pady=(0, 8))
        SoftButton(actions, text="诊断日志", command=self._open_log_directory,
                   bg=PANEL_ALT, fg=TEXT, padx=12, pady=5).pack(side="right")
        for label, callback in (("导出 CSV", self._export_records),
                                ("删除选中", self._delete_selected),
                                ("清空今日", lambda: self._clear_records("today")),
                                ("清空全部", lambda: self._clear_records("all"))):
            SoftButton(actions, text=label, command=callback, bg=PANEL_ALT,
                      fg=DANGER if label != "导出 CSV" else TEXT,
                      relief="flat", padx=12, pady=5).pack(side="left", padx=(0, 8))
        style = ttk.Style(self)
        style.configure("Coaster.Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, rowheight=26)
        style.configure("Coaster.Treeview.Heading", foreground=TEXT,
                        background=PANEL_ALT)
        style.map("Coaster.Treeview", background=[("selected", "#D9F0F5")],
                  foreground=[("selected", TEXT)])
        self.records_tree = ttk.Treeview(recent_panel, columns=("time", "amount", "kind"),
                                         show="headings", selectmode="extended",
                                         style="Coaster.Treeview", height=10)
        for key, title, width in (("time", "时间", 280), ("amount", "饮水量", 180),
                                  ("kind", "类型", 180)):
            self.records_tree.heading(key, text=title)
            self.records_tree.column(key, width=width, anchor="w")
        self.records_tree.pack(fill="both", expand=True)
        self.records_empty_var = tk.StringVar(value="")
        self.records_empty_label = tk.Label(self.records_tree, textvariable=self.records_empty_var,
                                             bg=PANEL, fg=MUTED,
                                             font=("Microsoft YaHei UI", 10))
        self.records_status = tk.StringVar(value="可导出备份，再删除选中的记录或清空统计。")
        tk.Label(recent_panel, textvariable=self.records_status, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x", pady=(7, 0))
        pager = tk.Frame(recent_panel, bg=PANEL)
        pager.pack(fill="x", pady=(8, 0))
        SoftButton(pager, text="上一页", command=lambda: self._change_records_page(-1),
                  bg=PANEL_ALT, fg=TEXT, relief="flat", padx=10).pack(side="left")
        self.records_page_label = tk.StringVar(value="第 1 页")
        self._label(pager, f"每页 {RECORDS_PAGE_SIZE} 条", 9, MUTED).pack(side="right")
        SoftButton(pager, text="下一页", command=lambda: self._change_records_page(1),
                  bg=PANEL_ALT, fg=TEXT, relief="flat", padx=10).pack(side="right", padx=(0, 8))
        tk.Label(pager, textvariable=self.records_page_label, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=12)
        self._build_statistics()
        self._show_view("overview")

    def _build_statistics(self) -> None:
        panel = RoundedPanel(self.views["statistics"], surface=PANEL, padx=14, pady=10)
        panel.pack(fill="both", expand=True)
        header = tk.Frame(panel, bg=PANEL)
        header.pack(fill="x")
        self._label(header, "饮水统计", 14, TEXT, True).pack(side="left")
        navigation = tk.Frame(header, bg=PANEL)
        navigation.pack(side="right")
        self.statistics_previous = SoftButton(
            navigation, text="‹", command=lambda: self._change_statistics_month(-1),
            bg=PANEL_ALT, fg=TEXT, padx=12, pady=3)
        self.statistics_previous.pack(side="left")
        self.statistics_month_var = tk.StringVar()
        tk.Label(navigation, textvariable=self.statistics_month_var, bg=PANEL,
                 fg=TEXT, width=13, font=("Microsoft YaHei UI", 12, "bold")).pack(side="left", padx=6)
        self.statistics_next = SoftButton(
            navigation, text="›", command=lambda: self._change_statistics_month(1),
            bg=PANEL_ALT, fg=TEXT, padx=12, pady=3)
        self.statistics_next.pack(side="left")
        SoftButton(navigation, text="回到本月", command=self._statistics_this_month,
                   bg=PANEL_ALT, fg=TEXT, padx=12, pady=3).pack(side="left", padx=(10, 0))
        summary = tk.Frame(panel, bg=PANEL)
        summary.pack(fill="x", pady=(7, 10))
        self.statistics_goal_var = tk.StringVar()
        tk.Label(summary, textvariable=self.statistics_goal_var, bg=PANEL, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.statistics_achieved_var = tk.StringVar()
        tk.Label(summary, textvariable=self.statistics_achieved_var, bg=PANEL, fg=ACHIEVED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=20)
        footer = tk.Frame(panel, bg=PANEL)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        for label, color in (("● 达标", ACHIEVED), ("● 未达标", MISSED),
                             ("● 无记录 / 未到日期", EMPTY)):
            self._label(footer, label, 9, color).pack(side="left", padx=(0, 18))
        self._label(footer, "今日数据持续更新", 9, MUTED).pack(side="right")
        self.statistics_calendar = DrinkingCalendar(panel)
        self.statistics_calendar.pack(fill="both", expand=True)

    def _change_statistics_month(self, direction: int) -> None:
        index = (self.statistics_month.year - 1) * 12 + self.statistics_month.month - 1 + direction
        if 0 <= index < 9999 * 12:
            year, month = divmod(index, 12)
            self.statistics_month = date(year + 1, month + 1, 1)
            self._refresh_statistics()

    def _statistics_this_month(self) -> None:
        self.statistics_month = date.today().replace(day=1)
        self._refresh_statistics()

    def _refresh_statistics(self) -> None:
        today = date.today()
        goal = self.core.settings.daily_goal_ml
        signature = (self.statistics_month, today, goal, self.store.conn.total_changes)
        if signature == self._statistics_signature:
            return
        month = self.statistics_month
        totals = self.store.month_totals(month.year, month.month)
        achieved = sum(ml >= goal for day, ml in totals.items() if day <= today)
        self.statistics_month_var.set(f"{month.year}年{month.month}月")
        self.statistics_goal_var.set(f"当前每日目标 {goal} ml · 仅统计称重确认")
        self.statistics_achieved_var.set(f"本月已达标 {achieved} 天")
        self.statistics_previous.configure(state="disabled" if month == date.min else "normal")
        self.statistics_next.configure(state="disabled" if month == date(9999, 12, 1) else "normal")
        self.statistics_calendar.set_month(month, totals, goal, today)
        self._statistics_signature = signature

    def _show_view(self, name: str) -> None:
        if name != "records":
            self.delete_pending = None
        self.active_view = name
        self.mode_var.set("设置中 · 提醒暂缓" if name == "settings" else "提醒自动运行")
        for view in self.views.values():
            view.pack_forget()
        self.views[name].pack(fill="both", expand=True)
        for key, button in self.view_buttons.items():
            button.configure(bg=PANEL if key == name else PANEL_ALT,
                             fg=TEXT if key == name else MUTED)
        if name == "records":
            self._refresh_records()
        elif name == "statistics":
            self._refresh_statistics()

    def _show_image_mode_menu(self) -> None:
        button = self.image_mode_menu
        try:
            self.image_mode_popup.tk_popup(button.winfo_rootx(),
                                          button.winfo_rooty() + button.winfo_height())
        finally:
            self.image_mode_popup.grab_release()

    def _refresh_records(self) -> None:
        self.records_tree.delete(*self.records_tree.get_children())
        rows = self.store.list_drinks(RECORDS_PAGE_SIZE,
                                      self.records_page * RECORDS_PAGE_SIZE)
        for id_, at, ml, estimated in rows:
            self.records_tree.insert("", "end", iid=str(id_), values=(
                datetime.fromisoformat(at).strftime("%Y-%m-%d %H:%M"),
                f"{ml:.0f} ml", "估算" if estimated else "称重确认"))
        if rows:
            self.records_empty_label.place_forget()
        else:
            self.records_empty_var.set("还没有饮水记录。喝水后放回杯垫，记录会出现在这里。")
            self.records_empty_label.place(relx=0.5, rely=0.5, anchor="center")
        self.records_page_label.set(f"第 {self.records_page + 1} 页")
        self.records_dirty = False

    def _change_records_page(self, direction: int) -> None:
        page = max(0, self.records_page + direction)
        if page > self.records_page and not self.store.list_drinks(1, page * RECORDS_PAGE_SIZE):
            return
        self.records_page = page
        self._refresh_records()

    def _export_records(self) -> None:
        path = filedialog.asksaveasfilename(parent=self, title="导出饮水记录",
                                            defaultextension=".csv",
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            count = self.store.export_csv(Path(path))
        except OSError as exc:
            self.records_status.set(f"导出失败：{exc}")
            return
        self.records_status.set(f"已导出 {count} 条记录：{Path(path).name}")

    def _open_log_directory(self) -> None:
        if self.log_path is None:
            self.records_status.set("本次未能创建诊断日志，请检查本机数据目录的写入权限。")
            return
        directory = str(self.log_path.parent)
        if sys.platform == "win32":
            try:
                os.startfile(directory)
                return
            except OSError:
                pass
        self.clipboard_clear()
        self.clipboard_append(directory)
        self.records_status.set("已复制诊断日志目录。")

    def _change_data_directory(self) -> None:
        if self.image_path_var.get() != self.core.settings.reminder_image_path:
            self.records_status.set("请先保存设置中的提醒背景，再更改目录。")
            return
        selected = filedialog.askdirectory(parent=self, title="选择新的数据存储目录",
                                           initialdir=self.store.path.parent, mustexist=True)
        if not selected:
            return
        try:
            destination = Path(selected).resolve() / "coaster.db"
            if destination == self.store.path.resolve():
                return
            target, image_path = self.store.relocate(destination)
        except FileExistsError:
            self.records_status.set("目标已有数据库文件，请选其他目录，以免覆盖历史记录。")
            return
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            messagebox.showerror("无法更改存储目录", str(exc), parent=self)
            return
        previous = self.store
        self.store = target
        self.core.settings.reminder_image_path = image_path
        self.image_path_var.set(image_path)
        self.data_directory_var.set(str(target.path.parent))
        self.delete_pending = None
        previous.close()
        self.records_status.set("已切换存储目录，原目录中的数据保留为备份。")

    def _confirm_delete(self, action: str, ids: tuple[int, ...], label: str) -> bool:
        pending = self.delete_pending
        if (pending is None or pending[0] != action or pending[2] != ids or
                time.monotonic() - pending[1] > 30):
            self.delete_pending = (action, time.monotonic(), ids)
            self.records_status.set(f"再次点击「{label}」确认；建议先导出 CSV 备份。")
            return False
        self.delete_pending = None
        return True

    def _delete_selected(self) -> None:
        ids = tuple(sorted(int(item) for item in self.records_tree.selection()))
        if not ids:
            self.records_status.set("请先选中要删除的记录。")
            return
        if not self._confirm_delete("selected", ids, "删除选中"):
            return
        count = self.store.delete_drinks(list(ids))
        self.records_status.set(f"已删除 {count} 条记录。")
        self._refresh_records()
        self._render()

    def _clear_records(self, scope: str) -> None:
        label = "清空今日" if scope == "today" else "清空全部"
        if not self._confirm_delete(scope, (), label):
            return
        day = datetime.now().astimezone().date().isoformat() if scope == "today" else None
        count = self.store.clear_drinks(day)
        self.records_page = 0
        self.records_status.set(f"已删除 {count} 条记录。")
        self._refresh_records()
        self._render()

    def _save_settings(self) -> None:
        try:
            old = self.core.settings
            settings = Settings(
                work_start=self.entries["work_start"].get().strip(),
                work_end=self.entries["work_end"].get().strip(),
                interval_min=int(self.entries["interval_min"].get()),
                sip_target_ml=int(self.entries["sip_target_ml"].get()),
                daily_goal_ml=int(self.entries["daily_goal_ml"].get()),
                cup_capacity_ml=int(self.entries["cup_capacity_ml"].get()),
                cup_tare_g=old.cup_tare_g,
                cup_full_g=old.cup_full_g,
                reminder_image_path=self.image_path_var.get().strip(),
                reminder_image_name=(self.image_name_var.get().strip()
                                     if self.image_path_var.get().strip() else ""),
                reminder_image_mode=IMAGE_MODES.get(self.image_mode_var.get(), "smart"),
            )
            settings.validate()
        except ValueError as exc:
            self._set_action_status(f"设置无效：{exc}", error=True)
            return
        self.store.save_settings(settings)
        self.core.settings = settings
        self._render()
        self._set_action_status("已保存设置")
        self.image_status.set("提醒背景已保存。" if settings.reminder_image_path
                              else "已使用默认纯色背景。")

    def _choose_reminder_image(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self, title="选择提醒背景图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp")])
        if not selected:
            return
        try:
            managed, size = import_picture(Path(selected), self.store.path.parent)
        except (OSError, ValueError) as exc:
            self.image_status.set(f"图片不可用：{exc}")
            return
        self.image_path_var.set(str(managed))
        self.image_name_var.set(Path(selected).name[:150])
        screens = monitor_bounds() or [(0, 0, self.winfo_screenwidth(),
                                        self.winfo_screenheight())]
        small = any(size[0] < width or size[1] < height
                    for _x, _y, width, height in screens)
        advice = "小于部分屏幕，建议用智能适配。" if small else "可按比例铺满屏幕。"
        self.image_status.set(
            f"已导入 {size[0]} × {size[1]}；{advice}保存设置后生效。")

    def _clear_reminder_image(self) -> None:
        self.image_path_var.set("")
        self.image_name_var.set("默认纯色背景")
        self.image_status.set("将恢复默认背景；点击保存设置后生效。")

    def _set_action_status(self, message: str, error: bool = False) -> None:
        self.action_status.set(message)
        self.action_status_label.configure(fg=ALERT if error else ACCENT)

    def _reset_tare_confirmation(self) -> None:
        self.tare_pending = None
        self.tare_button.configure(text="空杯放上后，记录空杯重")

    def _reset_full_confirmation(self) -> None:
        self.full_pending = None
        self.full_button.configure(text="加满水后，记录满杯重")

    def _zero_pad(self) -> None:
        if self.demo_mode or not self._connected(datetime.now().astimezone()):
            self.zero_pending = None
            self.zero_button.configure(text="杯垫空载归零")
            self._set_action_status("请先连接真实杯垫，再执行空载归零。", error=True)
            return
        if self.zero_pending is None or time.monotonic() - self.zero_pending > 30:
            self.zero_pending = time.monotonic()
            self.zero_button.configure(text="确认杯垫为空，执行归零")
            self._set_action_status("确认杯垫上没有杯子或其他物品，再点击一次归零。")
            return
        self.zero_pending = None
        self.zero_in_flight_at = time.monotonic()
        self.zero_button.configure(text="正在归零…", state="disabled")
        LOG.info("calibration.zero_requested state=%s weight_g=%r", self.device_state, self.weight_g)
        self.feed.send_command({"cmd": "calibrate_empty"})
        self._set_action_status("正在等待杯垫归零结果…")

    def _sync_calibration(self) -> None:
        if (self.core.settings.cup_tare_g is not None and self.feed is not None
                and hasattr(self.feed, "send_command")):
            self.calibration_sync_error = False
            LOG.info("calibration.sync_requested empty_g=%r full_g=%r",
                     self.core.settings.cup_tare_g, self.core.settings.cup_full_g)
            self.feed.send_command({"cmd": "set_cup_calibration",
                                    "empty_g": self.core.settings.cup_tare_g or 0,
                                    "full_g": self.core.settings.cup_full_g or 0})

    def _calibrate_cup(self) -> None:
        if (not self._connected(datetime.now().astimezone()) or
                self.device_state != "stable" or self.weight_g is None or
                not 0 < self.weight_g <= 5000):
            self._reset_tare_confirmation()
            self._set_action_status("请先把空杯放在杯垫上，等待重量稳定。", error=True)
            return
        pending = self.tare_pending
        if (pending is None or time.monotonic() - pending[1] > 30
                or abs(self.weight_g - pending[0]) > 2):
            self.tare_pending = (self.weight_g, time.monotonic())
            self.tare_button.configure(text=f"确认空杯，记录 {self.weight_g:.1f} g")
            self._set_action_status("确认杯子已倒空后，再点击一次记录。")
            return
        self.core.settings.cup_tare_g = round(self.weight_g, 1)
        self.core.settings.cup_full_g = None
        self.store.save_settings(self.core.settings)
        self._reset_tare_confirmation()
        self._reset_full_confirmation()
        self._sync_calibration()
        self._render()
        self._set_action_status(f"已记录空杯重：{self.core.settings.cup_tare_g:.1f} g")

    def _calibrate_full(self) -> None:
        tare = self.core.settings.cup_tare_g
        if (tare is None or not self._connected(datetime.now().astimezone()) or
                self.device_state != "stable" or self.weight_g is None or
                not tare + 50 <= self.weight_g <= 8000):
            self._reset_full_confirmation()
            self._set_action_status("请先记录空杯重，再加满水并等待重量稳定。", error=True)
            return
        pending = self.full_pending
        if (pending is None or time.monotonic() - pending[1] > 30 or
                abs(self.weight_g - pending[0]) > 2):
            self.full_pending = (self.weight_g, time.monotonic())
            self.full_button.configure(text=f"确认满杯，记录 {self.weight_g:.1f} g")
            self._set_action_status("确认杯子已经加满后，再点击一次记录。")
            return
        self.core.settings.cup_full_g = round(self.weight_g, 1)
        self.store.save_settings(self.core.settings)
        self._reset_full_confirmation()
        self._sync_calibration()
        self._render()
        self._set_action_status(f"已记录满杯重：{self.core.settings.cup_full_g:.1f} g")

    def _connected(self, now: datetime) -> bool:
        return (self.connection and self.last_frame_at is not None
                and (now - self.last_frame_at).total_seconds() < 6)

    def _handle_frame(self, frame: dict, now: datetime) -> None:
        ack = frame.get("ack")
        if ack in ("calibrate_empty", "set_cup_calibration"):
            LOG.info("calibration.ack command=%s ok=%r", ack, frame.get("ok"))
        if frame.get("ack") == "calibrate_empty":
            self.zero_in_flight_at = None
            self.zero_button.configure(text="杯垫空载归零", state="normal")
            if frame.get("ok"):
                self.core.settings.cup_tare_g = None
                self.core.settings.cup_full_g = None
                self.store.save_settings(self.core.settings)
                self.weight_g = None
                self.device_state = "unknown"
                self._reset_tare_confirmation()
                self._reset_full_confirmation()
                self._set_action_status("杯垫已归零；请重新记录空杯重和满杯重。")
                if hasattr(self.feed, "send_command"):
                    self.feed.send_command({"cmd": "get_config"})
                self._render()
            else:
                self._set_action_status("杯垫归零失败，请检查设备连接或固件版本。", error=True)
            return
        if frame.get("ack") == "set_cup_calibration":
            self.calibration_sync_error = not bool(frame.get("ok"))
            if self.calibration_sync_error:
                self._set_action_status("设备未接受杯子标定，请更新固件或检查连接。", error=True)
            return
        config = frame.get("config")
        if isinstance(config, dict):
            LOG.info("device.config baseline_raw=%r scale=%r empty_g=%r full_g=%r",
                     config.get("baseline_raw"), config.get("scale"),
                     config.get("empty_cup_g"), config.get("full_cup_g"))
        if isinstance(config, dict) and self.core.settings.cup_tare_g is None:
            empty = config.get("empty_cup_g")
            full = config.get("full_cup_g")
            if isinstance(empty, (int, float)) and empty > 0:
                settings = self.core.settings
                settings.cup_tare_g = float(empty)
                settings.cup_full_g = float(full) if isinstance(full, (int, float)) and full > 0 else None
                try:
                    settings.validate()
                except ValueError:
                    settings.cup_tare_g = settings.cup_full_g = None
                else:
                    self.store.save_settings(settings)
            return
        status = frame.get("status")
        if isinstance(status, dict):
            weight = status.get("weight_g")
            state = status.get("state")
            if isinstance(weight, (int, float)) and math.isfinite(weight) and isinstance(state, str):
                self.weight_g = float(weight)
                self.device_state = state
                self.last_frame_at = now
                self._log_device_status(state, self.weight_g, status.get("session_ml"))
            return
        event = frame.get("event")
        if event in ("cup_placed", "cup_removed", "drink", "refill"):
            LOG.info("device.event name=%s weight_g=%r ml=%r estimated=%r",
                     event, frame.get("weight_g"), frame.get("ml"), frame.get("estimated"))
        if event == "cup_placed":
            weight = frame.get("weight_g")
            if (not isinstance(weight, (int, float)) or isinstance(weight, bool)
                    or not math.isfinite(weight) or not 0 < weight <= 8000):
                LOG.warning("cup_placed.ignored reason=invalid_weight")
                return
            if self.cup_baseline_day != now.date():
                # Firmware sends drink/refill BEFORE cup_placed, then adopts
                # this stable weight as its next reference. Never zero the sensor.
                self.store.save_cup_baseline_day(now.date())
                self.cup_baseline_day = now.date()
                self.core.register_refill(now)
                self._persist_runtime()
                LOG.info("reminder.reset reason=daily_first_placement next_due=%s", self.core.due_at(now))
                self._hide_alert()
            return
        if event == "refill":
            amount = frame.get("ml")
            if (not isinstance(amount, (int, float)) or isinstance(amount, bool)
                    or not math.isfinite(amount) or not 0 < amount <= 8000):
                LOG.warning("refill.ignored reason=invalid_amount")
                return
            if self.cup_baseline_day != now.date():
                LOG.info("refill.ignored reason=daily_first_placement_pending")
                return  # Finish the daily baseline only once the cup is placed.
            self.core.register_refill(now)
            self._persist_runtime()
            LOG.info("reminder.reset reason=refill next_due=%s", self.core.due_at(now))
            self._hide_alert()
            return
        if event == "drink":
            amount = frame.get("ml")
            if (not isinstance(amount, (int, float)) or isinstance(amount, bool) or not math.isfinite(amount)
                    or not 0 < amount <= 3000):
                LOG.warning("drink.ignored reason=invalid_amount")
                return
            if self.cup_baseline_day != now.date():
                LOG.info("drink.ignored reason=daily_first_placement_pending")
                return  # The first return can include yesterday's discarded water.
            estimated = bool(frame.get("estimated", False))
            try:
                self.store.add_drink(now, float(amount), estimated)
            except sqlite3.Error as exc:
                LOG.error("drink.write_failed ml=%s estimated=%s error=%r", amount, estimated, exc)
                raise
            LOG.info("drink.saved ml=%s estimated=%s", amount, estimated)
            self.records_dirty = True
            was_active = self.core.alert_active
            satisfied = self.core.register_drink(now, float(amount), estimated)
            self._persist_runtime()
            if satisfied:
                self._hide_alert()
            elif was_active:
                self._update_alert()

    def _log_device_status(self, state: str, weight_g: float, session_ml) -> None:
        previous = self._last_logged_status
        tick = time.monotonic()
        if (previous is None or state != previous[0] or tick - previous[2] >= 30
                or (state == "stable" and abs(weight_g - previous[1]) >= 5)):
            LOG.info("device.status state=%r weight_g=%.1f session_ml=%r", state, weight_g, session_ml)
            self._last_logged_status = (state, weight_g, tick)

    def _persist_runtime(self) -> None:
        self.store.save_runtime(self.core.last_qualified, self.core.alert_started,
                                self.core.alert_progress_ml)

    def _refresh_ports(self) -> None:
        selected = self.port_choices.get(self.port_var.get()) if hasattr(self, "port_choices") else None
        if selected is None:
            selected = self.feed.requested_port if self.feed is not None else "auto"
        self.port_choices = {"自动查找 ESP32-C3": "auto"}
        try:
            for port, description in available_ports():
                self.port_choices[f"{port}  {description}"] = port
        except (ImportError, OSError) as exc:
            self.connection_detail = f"读取串口列表失败：{exc}"
        if selected != "auto" and selected not in self.port_choices.values():
            self.port_choices[selected] = selected
        self.port_combo["values"] = list(self.port_choices)
        self.port_var.set(next(label for label, port in self.port_choices.items() if port == selected))

    def _consume_messages(self, now: datetime, include_connection: bool = True,
                          limit: int | None = 200) -> None:
        count = 0
        while limit is None or count < limit:
            try:
                message = self.messages.get_nowait()
            except queue.Empty:
                break
            count += 1
            if message[0] == "connection":
                if include_connection:
                    connected, detail = bool(message[1]), str(message[2])
                    if (connected, detail) != (self.connection, self.connection_detail):
                        LOG.info("serial.connection connected=%s detail=%r", connected, detail)
                        self._last_logged_status = None
                    self.connection, self.connection_detail = connected, detail
                    if self.connection:
                        if hasattr(self.feed, "send_command"):
                            self.feed.send_command({"cmd": "get_config"})
                        self._sync_calibration()
                    if not self.connection:
                        self.last_frame_at = None
            elif message[0] == "frame":
                self._handle_frame(message[1], now)

    def _disconnect(self) -> None:
        if self.demo_mode:
            return
        if self.feed is not None:
            LOG.info("serial.disconnect_requested")
            self.feed.stop()
            self._consume_messages(datetime.now().astimezone(), include_connection=False, limit=None)
            self.feed = None
        self.connection = False
        self.connection_detail = "已断开"
        self._last_logged_status = None
        self.calibration_sync_error = False
        self.zero_pending = None
        self.zero_in_flight_at = None
        self.zero_button.configure(text="杯垫空载归零", state="normal")
        self.last_frame_at = None
        self.weight_g = None
        self.device_state = "unknown"
        self._render()

    def _toggle_connection(self) -> None:
        if self.feed is None:
            self._connect_selected()
        else:
            self._disconnect()

    def _connect_selected(self) -> None:
        if self.demo_mode:
            return
        selected = self.port_choices.get(self.port_var.get())
        if selected is None:
            return
        self._disconnect()
        self.connection_detail = "连接中"
        self.feed = SerialFeed(selected, self.messages)
        self.feed.start()
        self._render()

    def _tick(self) -> None:
        if self._closing:
            return
        self._consume_tray_actions()
        if self._closing:
            return
        now = datetime.now().astimezone()
        try:
            self._consume_messages(now)
            if (self.zero_in_flight_at is not None and
                    time.monotonic() - self.zero_in_flight_at > 10):
                self.zero_in_flight_at = None
                LOG.warning("calibration.zero_timeout")
                self.zero_button.configure(text="杯垫空载归零", state="normal")
                self._set_action_status("等待杯垫归零响应超时，请检查连接后重试。", error=True)
            connected = self._connected(now)
            if self.active_view != "settings" and self.core.tick(now, connected):
                self._persist_runtime()
                LOG.info("reminder.started")
            if self.core.alert_active and connected and self.active_view != "settings":
                self._show_alert()
            else:
                self._hide_alert()
            self._render()
        finally:
            if not self._closing:
                self._schedule_tick(500)

    def _render(self) -> None:
        now = datetime.now().astimezone()
        connected = self._connected(now)
        detail = (f"{self.connection_detail} · 标定未同步" if connected and self.calibration_sync_error
                  else self.connection_detail)
        self.conn_var.set(f"● {detail}" if connected else f"● {detail[:42]}")
        if not self.demo_mode:
            self.connect_button.configure(text="连接设备" if self.feed is None else "断开连接",
                                          bg=ACCENT if self.feed is None else PANEL_ALT,
                                          fg=BG if self.feed is None else TEXT)
        self.tare_var.set(f"空杯重：{self.core.settings.cup_tare_g:.1f} g" if self.core.settings.cup_tare_g is not None
                          else "尚未记录空杯重")
        self.calibration_mode_var.set("空杯 + 满杯标定" if self.core.settings.cup_full_g is not None
                                      else "仅空杯标定" if self.core.settings.cup_tare_g is not None
                                      else "尚未标定杯子")
        self.full_var.set(f"满杯重：{self.core.settings.cup_full_g:.1f} g · 容量 {self.core.settings.calibrated_capacity_ml:.0f} ml"
                          if self.core.settings.cup_full_g is not None else "尚未记录满杯重：仅按净重量差统计")
        water = self.core.water_ml(self.weight_g, self.device_state) if connected else None
        level = self.core.calibrated_level(self.weight_g, self.device_state) if connected else None
        placeholder = "等待杯子"
        if level is not None:
            self.water_var.set(f"{water:.0f} ml")
            capacity = self.core.settings.calibrated_capacity_ml
            self.water_status_var.set("实时水位 · 杯子稳定")
            self.water_meta_var.set(f"{level:.0%} · 满杯约 {capacity:.0f} ml")
            if (self.core.settings.cup_full_g is not None and self.weight_g is not None
                    and self.weight_g > self.core.settings.cup_full_g + 4):
                self.water_note.set("当前重量超过满杯标定，请检查杯子或重新标定。")
            else:
                self.water_note.set("水位随稳定称重变化；约按 1 g ≈ 1 ml 估算。")
        elif water is not None:
            self.water_var.set(f"{water:.0f} ml")
            self.water_status_var.set("已记录空杯")
            self.water_meta_var.set("水位尚未启用")
            self.water_note.set("记录满杯重量后，才能显示有依据的水位比例。")
            placeholder = "待满杯标定"
        elif connected and self.device_state == "stable" and self.weight_g is not None:
            self.water_var.set(f"{self.weight_g:.1f} g")
            self.water_status_var.set("已检测到杯子")
            self.water_meta_var.set("当前为杯和水的总重")
            self.water_note.set("请将空杯放上并记录空杯重，之后才能显示水量。")
            placeholder = "已放杯"
        elif not connected:
            self.water_var.set("-- ml")
            self.water_status_var.set("等待设备")
            self.water_meta_var.set("连接杯垫后显示")
            self.water_note.set("等待杯垫连接")
            placeholder = "等待设备"
        elif self.device_state == "no_cup":
            self.water_var.set("-- ml")
            self.water_status_var.set("杯子未放置")
            self.water_meta_var.set("把杯子放回杯垫")
            self.water_note.set("杯垫上暂未检测到杯子")
            placeholder = "未放杯"
        else:
            self.water_var.set("-- ml")
            self.water_status_var.set("正在称重")
            self.water_meta_var.set("稍等片刻")
            self.water_note.set("正在等待杯子重量稳定")
            placeholder = "稳定中"
        self.water_action.configure(text=("管理杯子标定 →" if self.core.settings.cup_full_g is not None
                                          else "记录满杯重量 →" if self.core.settings.cup_tare_g is not None
                                          else "记录空杯重量 →"))
        self.water_view.set_reading(level, placeholder)

        confirmed, estimated = self.store.today_totals(now)
        self.today_var.set(f"{confirmed:.0f} ml")
        self.goal_var.set(f"每日目标 {self.core.settings.daily_goal_ml} ml · 达成 {confirmed / self.core.settings.daily_goal_ml:.0%}"
                          + (f" · 另有估算 {estimated:.0f} ml" if estimated else ""))
        remaining_goal = max(0, self.core.settings.daily_goal_ml - confirmed)
        self.goal_remaining_var.set("今天的目标已完成" if remaining_goal == 0
                                    else f"距离目标还差 {remaining_goal:.0f} ml")
        self._draw_progress(min(1.0, confirmed / self.core.settings.daily_goal_ml))
        if self.core.alert_active and not connected:
            self.next_var.set("设备离线 · 提醒待完成")
            self.next_detail_var.set("杯垫恢复连接后，继续显示这次提醒。")
        elif self.core.alert_active:
            remaining = max(0, self.core.settings.sip_target_ml - self.core.alert_progress_ml)
            self.next_var.set(f"提醒中 · 还需 {remaining:.0f} ml")
            self.next_detail_var.set("喝足后自动结束，也可以选择稍后提醒。")
        elif not connected:
            self.next_var.set("等待杯垫连接")
            self.next_detail_var.set("连接后会按工作时间开始提醒。")
        else:
            due = self.core.due_at(now)
            self.next_var.set(f"下次提醒 {due:%H:%M}" if due else "工作时段外")
            if due is not None:
                minutes = max(0, math.ceil((due - now).total_seconds() / 60))
                self.next_detail_var.set(f"约 {minutes} 分钟后 · 达到时间会显示提醒")
            else:
                self.next_detail_var.set("下一工作时段会自动恢复提醒。")
        if self.active_view == "records" and self.records_dirty:
            self._refresh_records()
        if self.active_view == "statistics":
            self._refresh_statistics()

    def _draw_progress(self, ratio: float) -> None:
        canvas = self.progress_canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 100)
        canvas.create_rectangle(0, 2, width, 10, fill=PANEL_ALT, outline="")
        if ratio > 0:
            canvas.create_rectangle(0, 2, width * ratio, 10, fill=ACCENT, outline="")

    def _show_alert(self) -> None:
        bounds = monitor_bounds() or [(0, 0, self.winfo_screenwidth(),
                                       self.winfo_screenheight())]
        if self.alert_window is not None:
            if bounds == self.alert_bounds:
                self._update_alert()
                return
            self._hide_alert()
        self.alert_text = tk.StringVar()
        self.alert_bounds = bounds
        picture = None
        if self.core.settings.reminder_image_path:
            try:
                picture = load_picture(Path(self.core.settings.reminder_image_path))
            except ValueError as exc:
                self.image_status.set(f"背景加载失败，已使用默认背景：{exc}")
        for rect in bounds:
            self._create_alert_window(rect, picture)
        if self.alert_window is not None:
            self.alert_window.focus_force()
        self._update_alert()

    def _create_alert_window(self, bounds: tuple[int, int, int, int],
                             picture=None) -> None:
        window = tk.Toplevel(self)
        window.withdraw()
        if self.alert_window is None:
            self.alert_window = window
        self.alert_windows.append(window)
        window.configure(bg=REMINDER_BG)
        window.overrideredirect(True)
        window.geometry(f"{bounds[2]}x{bounds[3]}+0+0")
        window.attributes("-topmost", True)
        window.attributes("-alpha", 0)
        window.protocol("WM_DELETE_WINDOW", self._dismiss_alert)
        window.bind("<Escape>", self._dismiss_alert)
        window.bind("<Alt-F4>", self._dismiss_alert)
        if picture is not None:
            try:
                rendered = render_picture(picture, bounds[2:],
                                          self.core.settings.reminder_image_mode)
                self._build_picture_alert(window, rendered)
                window.update_idletasks()
                window.deiconify()
                position_window(window, bounds)
                window.attributes("-alpha", 1)
                return
            except (ValueError, OSError, MemoryError, tk.TclError) as exc:
                self.image_status.set(f"背景显示失败，已使用默认背景：{exc}")
        body = tk.Frame(window, bg=REMINDER_BG)
        body.place(relx=0.5, rely=0.5, anchor="center")
        self._label(body, "该喝水了", 48, REMINDER_TEXT, True).pack(pady=(0, 20))
        tk.Label(body, textvariable=self.alert_text, bg=REMINDER_BG, fg=REMINDER_ACCENT,
                 font=("Microsoft YaHei UI", 22)).pack(pady=(0, 24))
        self._label(body, "拿起杯子喝水，放回杯垫后会自动解除提醒。",
                    15, REMINDER_MUTED).pack()
        if self.demo_mode:
            SoftButton(body, text="模拟喝水", command=lambda: self.feed.simulate_drink(self.core.settings.sip_target_ml),
                      bg=REMINDER_ACCENT, fg=REMINDER_BG, relief="flat", padx=26, pady=10,
                      activebackground="#A9EBDD", activeforeground=REMINDER_BG,
                      cursor="hand2", highlightcolor=REMINDER_ACCENT).pack(pady=25)
        dismiss_button = SoftButton(body, text=f"稍后提醒（{self._snooze_text()}）",
                                   command=self._dismiss_alert, bg="#284550",
                                   fg=REMINDER_TEXT, relief="flat", padx=26, pady=10,
                                   activebackground="#355B68",
                                   activeforeground=REMINDER_TEXT, cursor="hand2",
                                   highlightcolor=REMINDER_ACCENT)
        if window is self.alert_window:
            self.dismiss_button = dismiss_button
        dismiss_button.pack(pady=(25, 10))
        self._label(body, "关闭后不会记录饮水；稍后会再次提醒。",
                    11, REMINDER_MUTED).pack()
        self._label(body, "Esc / Alt + F4 / Ctrl + Shift + Q 也可关闭提醒",
                    10, REMINDER_MUTED).pack(pady=(28, 0))
        window.update_idletasks()
        window.deiconify()
        position_window(window, bounds)
        window.attributes("-alpha", 1)

    def _snooze_text(self) -> str:
        seconds = int(self.core.snooze_delay().total_seconds())
        if seconds < 60:
            return f"{seconds} 秒"
        minutes, remaining = divmod(seconds, 60)
        return f"{minutes} 分钟" if remaining == 0 else f"{minutes} 分 {remaining} 秒"

    def _build_picture_alert(self, window: tk.Toplevel, rendered) -> None:
        width, height = rendered.size
        scale = min(1.0, width / 850, height / 650)
        panel_width = min(width - 32, round(650 * scale))
        panel_height = min(height - 32, round((490 if self.demo_mode else 440) * scale))
        left = (width - panel_width) // 2
        top = (height - panel_height) // 2
        panel = (left, top, left + panel_width, top + panel_height)
        surface = frost_text_panel(rendered, panel)
        center = width // 2
        backdrop = "#" + "".join(f"{channel:02x}" for channel in
                                 surface.getpixel((center, top + panel_height // 2)))
        photo = ImageTk.PhotoImage(surface, master=window)
        self.alert_images.append(photo)
        canvas = tk.Canvas(window, width=width, height=height, bg=backdrop,
                           highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_image(0, 0, image=photo, anchor="nw")

        def add_text(message: str, y: int, size: int, color: str,
                     bold: bool = False, wrap: int | None = None) -> int:
            return canvas.create_text(center, top + round(y * scale), text=message,
                                      anchor="n", fill=color,
                                      font=("Microsoft YaHei UI", max(9, round(size * scale)),
                                            "bold" if bold else "normal"),
                                      width=wrap or panel_width - 54, justify="center")

        add_text("该喝水了", 32, 42, TEXT, True)
        text_item = add_text("", 135, 22, ACCENT)
        self.alert_text_items.append((canvas, text_item))
        add_text("拿起杯子喝水，放回杯垫后会自动解除提醒。", 190, 14, TEXT)
        if self.demo_mode:
            simulate = SoftButton(canvas, text="模拟喝水",
                                  command=lambda: self.feed.simulate_drink(self.core.settings.sip_target_ml),
                                  bg=ACCENT, fg="#FFFFFF", padx=26, pady=9)
            canvas.create_window(center, top + round(265 * scale), window=simulate)
        dismiss_y = 325 if self.demo_mode else 265
        dismiss = SoftButton(canvas, text=f"稍后提醒（{self._snooze_text()}）",
                             command=self._dismiss_alert, bg=ACCENT, fg="#FFFFFF",
                             padx=24, pady=9)
        canvas.create_window(center, top + round(dismiss_y * scale), window=dismiss)
        if window is self.alert_window:
            self.dismiss_button = dismiss
        hint_y = 380 if self.demo_mode else 325
        add_text("关闭后不会记录饮水；稍后会再次提醒。", hint_y, 11, MUTED)
        add_text("Esc / Alt + F4 / Ctrl + Shift + Q 也可关闭提醒",
                 hint_y + 46, 10, MUTED)

    def _update_alert(self) -> None:
        if self.alert_window is None:
            return
        remaining = max(0, self.core.settings.sip_target_ml - self.core.alert_progress_ml)
        message = f"建议再喝 {remaining:.0f} ml"
        self.alert_text.set(message)
        for canvas, item in self.alert_text_items:
            canvas.itemconfigure(item, text=message)

    def _hide_alert(self) -> None:
        for window in self.alert_windows:
            window.destroy()
        self.alert_windows.clear()
        self.alert_bounds.clear()
        self.alert_images.clear()
        self.alert_text_items.clear()
        self.alert_window = None

    def _on_close(self) -> None:
        self._shutdown()

    def _on_unmap(self, event) -> None:
        if event.widget is self and not self._closing and not self._tray_hidden:
            self.after_idle(self._minimize_to_tray)

    def _minimize_to_tray(self) -> None:
        if sys.platform != "win32" or self._closing or self._tray_hidden or self.state() != "iconic":
            return
        try:
            self.tray.show()
        except (ImportError, OSError, RuntimeError) as exc:
            self.deiconify()
            messagebox.showerror("系统托盘不可用", f"无法缩到托盘：{exc}", parent=self)
            return
        self._tray_hidden = True
        self.withdraw()

    def _restore_from_tray(self) -> None:
        if not self._tray_hidden or self._closing:
            return
        self._tray_hidden = False
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()
        self.tray.hide()

    def _consume_tray_actions(self) -> None:
        while True:
            try:
                action = self.tray_actions.get_nowait()
            except queue.Empty:
                return
            if action == "open":
                self._restore_from_tray()
            elif action == "quit":
                self._shutdown()
                return

    def _dismiss_alert(self, _event=None) -> str:
        if self.core.dismiss_alert(datetime.now().astimezone()):
            self._persist_runtime()
            LOG.info("reminder.snoozed until=%s", self.core.snoozed_until)
            self._hide_alert()
            self._render()
        return "break"

    def _shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        for job in self._tick_jobs:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        self._tick_jobs.clear()
        self.tray.hide()
        self._hide_alert()
        if self.feed is not None:
            self.feed.stop()
        self.store.close()
        self.destroy()

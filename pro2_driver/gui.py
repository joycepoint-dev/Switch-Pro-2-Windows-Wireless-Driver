"""Modern dark-themed Tkinter desktop GUI + System Tray for Switch Pro 2 Wireless Driver."""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from typing import Optional

from PIL import Image, ImageDraw
import pystray

from . import __app_name__, __version__
from .ble_driver import ControllerSnapshot, Pro2DriverManager, check_environment
from .config import (
    REMAP_TARGET_LABELS,
    REMAP_TARGETS,
    DriverConfig,
    get_resource_path,
)
from .protocol import Pro2Button

# --- Dark Theme Palette ---
BG_DARK = "#14171F"
BG_CARD = "#1D222E"
BG_ELEVATED = "#252B3A"
BORDER_COLOR = "#2F374A"
FG_PRIMARY = "#F1F5F9"
FG_SECONDARY = "#94A3B8"
ACCENT_RED = "#E60012"     # Nintendo Red
ACCENT_BLUE = "#38BDF8"
ACCENT_GREEN = "#22C55E"
ACCENT_AMBER = "#F59E0B"
BTN_PRESSED = "#EF4444"
BTN_IDLE = "#2C3446"


class QueueLogHandler(logging.Handler):
    """Thread-safe log handler pushing formatted records into a Tkinter-readable queue."""

    def __init__(self, log_queue: queue.Queue[str]) -> None:
        super().__init__()
        self._queue = log_queue
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._queue.put_nowait(self.format(record))
        except Exception:
            pass


def _create_tray_icon_image() -> Image.Image:
    """Generate a crisp 64x64 Nintendo-inspired Pro Controller tray icon."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Rounded red background badge
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(230, 0, 18, 255))
    # Stylized white gamepad silhouette
    draw.rounded_rectangle([14, 21, 50, 42], radius=8, fill=(255, 255, 255, 255))
    draw.ellipse([12, 30, 26, 48], fill=(255, 255, 255, 255))
    draw.ellipse([38, 30, 52, 48], fill=(255, 255, 255, 255))
    # Stick / button dots
    draw.ellipse([20, 27, 27, 34], fill=(230, 0, 18, 255))
    draw.ellipse([38, 26, 43, 31], fill=(230, 0, 18, 255))
    draw.ellipse([43, 31, 48, 36], fill=(230, 0, 18, 255))
    return img


class Pro2DriverApp:
    """Main desktop GUI window with live visualizer, settings, and system tray."""

    def __init__(self) -> None:
        self.config = DriverConfig.load()
        self.manager = Pro2DriverManager(self.config)
        self.log_queue: queue.Queue[str] = queue.Queue(maxsize=400)
        self._selected_mac: Optional[str] = None
        self._tray_icon: Optional[pystray.Icon] = None
        self._quitting = False

        # Attach GUI log handler
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        self._log_handler = QueueLogHandler(self.log_queue)
        root_logger.addHandler(self._log_handler)

        self.root = tk.Tk()
        self.root.title(f"{__app_name__} v{__version__}")
        self.root.geometry("1040x740")
        self.root.minsize(960, 680)
        self.root.configure(bg=BG_DARK)
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        try:
            ico_path = get_resource_path("assets/app.ico")
            if ico_path.exists():
                self.root.iconbitmap(default=str(ico_path))
        except Exception:
            pass

        self._configure_ttk_styles()
        self._build_ui()
        self._start_tray_icon()

        # Run startup environment probe in background so UI opens instantly
        threading.Thread(target=self._run_env_check, daemon=True).start()

        # Start BLE wireless driver
        self.manager.start()

        # Begin 30 FPS UI refresh loop
        self.root.after(33, self._ui_tick)

    def _configure_ttk_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure(".", background=BG_DARK, foreground=FG_PRIMARY, font=("Microsoft YaHei UI", 9))
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("Elevated.TFrame", background=BG_ELEVATED)
        style.configure("TLabel", background=BG_DARK, foreground=FG_PRIMARY)
        style.configure("Card.TLabel", background=BG_CARD, foreground=FG_PRIMARY)
        style.configure("Muted.TLabel", background=BG_CARD, foreground=FG_SECONDARY)
        style.configure("Title.TLabel", background=BG_DARK, foreground=FG_PRIMARY, font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("Section.TLabel", background=BG_CARD, foreground=FG_PRIMARY, font=("Microsoft YaHei UI", 10, "bold"))

        style.configure(
            "Accent.TButton",
            background=ACCENT_RED,
            foreground="#FFFFFF",
            borderwidth=0,
            padding=(12, 6),
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        style.map("Accent.TButton", background=[("active", "#C40010"), ("pressed", "#A0000D")])

        style.configure(
            "Dark.TButton",
            background=BG_ELEVATED,
            foreground=FG_PRIMARY,
            borderwidth=0,
            padding=(10, 5),
        )
        style.map("Dark.TButton", background=[("active", "#333C52")])

        style.configure(
            "Dark.TCheckbutton",
            background=BG_CARD,
            foreground=FG_PRIMARY,
            indicatorbackground=BG_ELEVATED,
            indicatorforeground=ACCENT_BLUE,
        )
        style.map("Dark.TCheckbutton", background=[("active", BG_CARD)])

        style.configure(
            "Dark.TRadiobutton",
            background=BG_CARD,
            foreground=FG_PRIMARY,
        )
        style.map("Dark.TRadiobutton", background=[("active", BG_CARD)])

        style.configure(
            "Dark.TCombobox",
            fieldbackground=BG_ELEVATED,
            background=BG_ELEVATED,
            foreground=FG_PRIMARY,
            arrowcolor=FG_PRIMARY,
            borderwidth=0,
        )
        style.map("Dark.TCombobox", fieldbackground=[("readonly", BG_ELEVATED)], foreground=[("readonly", FG_PRIMARY)])

        style.configure(
            "Dark.Horizontal.TScale",
            background=BG_CARD,
            troughcolor=BG_ELEVATED,
        )

    def _build_ui(self) -> None:
        # --- Top Header Bar ---
        header = tk.Frame(self.root, bg=BG_CARD, height=56, highlightbackground=BORDER_COLOR, highlightthickness=1)
        header.pack(fill=tk.X, padx=12, pady=(12, 8))
        header.pack_propagate(False)

        left_hdr = tk.Frame(header, bg=BG_CARD)
        left_hdr.pack(side=tk.LEFT, padx=14, pady=8)

        tk.Label(
            left_hdr,
            text="●",
            bg=BG_CARD,
            fg=ACCENT_RED,
            font=("Segoe UI", 14, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            left_hdr,
            text="Switch Pro 2 Windows 无线驱动",
            bg=BG_CARD,
            fg=FG_PRIMARY,
            font=("Microsoft YaHei UI", 12, "bold"),
        ).pack(side=tk.LEFT)

        right_hdr = tk.Frame(header, bg=BG_CARD)
        right_hdr.pack(side=tk.RIGHT, padx=14)

        self.lbl_bt_badge = tk.Label(
            right_hdr, text="蓝牙: 检测中...", bg=BG_ELEVATED, fg=FG_SECONDARY, padx=8, pady=3, font=("Microsoft YaHei UI", 8)
        )
        self.lbl_bt_badge.pack(side=tk.LEFT, padx=4)

        self.lbl_vigem_badge = tk.Label(
            right_hdr, text="ViGEmBus: 检测中...", bg=BG_ELEVATED, fg=FG_SECONDARY, padx=8, pady=3, font=("Microsoft YaHei UI", 8)
        )
        self.lbl_vigem_badge.pack(side=tk.LEFT, padx=4)

        self.lbl_dsu_badge = tk.Label(
            right_hdr, text="DSU: 26760", bg=BG_ELEVATED, fg=ACCENT_GREEN, padx=8, pady=3, font=("Microsoft YaHei UI", 8)
        )
        self.lbl_dsu_badge.pack(side=tk.LEFT, padx=4)

        self.btn_scan = ttk.Button(right_hdr, text="暂停扫描", style="Accent.TButton", command=self._toggle_scan)
        self.btn_scan.pack(side=tk.LEFT, padx=(10, 0))

        # --- Main Two-Column Area ---
        main = tk.Frame(self.root, bg=BG_DARK)
        main.pack(fill=tk.BOTH, expand=True, padx=12, pady=4)

        left_col = tk.Frame(main, bg=BG_DARK)
        left_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        right_col = tk.Frame(main, bg=BG_DARK, width=370)
        right_col.pack(side=tk.RIGHT, fill=tk.Y, padx=(6, 0))
        right_col.pack_propagate(False)

        # --- Left Top: Controller Status Card ---
        status_card = tk.Frame(left_col, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        status_card.pack(fill=tk.X, pady=(0, 8))

        st_top = tk.Frame(status_card, bg=BG_CARD)
        st_top.pack(fill=tk.X, padx=14, pady=(10, 4))

        self.lbl_conn_title = tk.Label(
            st_top,
            text="等待 Switch 2 Pro 手柄连接...",
            bg=BG_CARD,
            fg=FG_PRIMARY,
            font=("Microsoft YaHei UI", 11, "bold"),
        )
        self.lbl_conn_title.pack(side=tk.LEFT)

        self.lbl_hz = tk.Label(
            st_top,
            text="0 Hz",
            bg=BG_ELEVATED,
            fg=ACCENT_BLUE,
            padx=8,
            pady=2,
            font=("Consolas", 9, "bold"),
        )
        self.lbl_hz.pack(side=tk.RIGHT)

        self.lbl_conn_sub = tk.Label(
            status_card,
            text="配对方法：长按手柄顶部 Sync 键直到指示灯闪烁（切勿在 Windows 蓝牙设置中手动配对）。已配对后按任意键即可一键回连。",
            bg=BG_CARD,
            fg=FG_SECONDARY,
            wraplength=590,
            justify=tk.LEFT,
            font=("Microsoft YaHei UI", 8),
        )
        self.lbl_conn_sub.pack(fill=tk.X, padx=14, pady=(0, 8))

        # Telemetry & Action Row
        st_actions = tk.Frame(status_card, bg=BG_CARD)
        st_actions.pack(fill=tk.X, padx=14, pady=(0, 10))

        self.lbl_battery = tk.Label(
            st_actions, text="电量: --", bg=BG_ELEVATED, fg=FG_PRIMARY, padx=8, pady=4, font=("Microsoft YaHei UI", 9)
        )
        self.lbl_battery.pack(side=tk.LEFT, padx=(0, 6))

        self.lbl_temp = tk.Label(
            st_actions, text="温度: --", bg=BG_ELEVATED, fg=FG_SECONDARY, padx=8, pady=4, font=("Microsoft YaHei UI", 9)
        )
        self.lbl_temp.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(st_actions, text="测试震动", style="Dark.TButton", command=self._on_test_rumble).pack(side=tk.LEFT, padx=3)
        ttk.Button(st_actions, text="校准陀螺仪", style="Dark.TButton", command=self._on_calibrate_gyro).pack(side=tk.LEFT, padx=3)
        ttk.Button(st_actions, text="断开连接", style="Dark.TButton", command=self._on_disconnect_selected).pack(side=tk.RIGHT)

        # Player LED selector row
        led_row = tk.Frame(status_card, bg=BG_CARD)
        led_row.pack(fill=tk.X, padx=14, pady=(0, 10))
        tk.Label(led_row, text="玩家指示灯:", bg=BG_CARD, fg=FG_SECONDARY, font=("Microsoft YaHei UI", 8)).pack(side=tk.LEFT, padx=(0, 8))
        for p in (1, 2, 3, 4):
            ttk.Button(
                led_row,
                text=f"P{p}",
                width=4,
                style="Dark.TButton",
                command=lambda num=p: self._on_set_led(num),
            ).pack(side=tk.LEFT, padx=2)

        self.lbl_gyro_cal = tk.Label(led_row, text="", bg=BG_CARD, fg=ACCENT_AMBER, font=("Microsoft YaHei UI", 8, "bold"))
        self.lbl_gyro_cal.pack(side=tk.RIGHT)

        # --- Left Middle: Live Input Visualizer Canvas ---
        viz_card = tk.Frame(left_col, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        viz_card.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        tk.Label(
            viz_card, text="实时手柄按键 / 摇杆 / 陀螺仪监视器", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 9, "bold")
        ).pack(anchor=tk.W, padx=14, pady=(8, 2))

        self.viz_canvas = tk.Canvas(viz_card, bg=BG_CARD, highlightthickness=0, height=270)
        self.viz_canvas.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 8))

        # --- Left Bottom: Live Logs ---
        log_card = tk.Frame(left_col, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        log_card.pack(fill=tk.X)

        log_hdr = tk.Frame(log_card, bg=BG_CARD)
        log_hdr.pack(fill=tk.X, padx=12, pady=(6, 2))
        tk.Label(log_hdr, text="运行日志", bg=BG_CARD, fg=FG_SECONDARY, font=("Microsoft YaHei UI", 8, "bold")).pack(side=tk.LEFT)
        ttk.Button(log_hdr, text="清空", width=6, style="Dark.TButton", command=self._clear_logs).pack(side=tk.RIGHT)

        self.txt_log = scrolledtext.ScrolledText(
            log_card,
            height=6,
            bg="#0E1117",
            fg="#CBD5E1",
            insertbackground="#FFFFFF",
            font=("Consolas", 8),
            relief=tk.FLAT,
            state=tk.DISABLED,
        )
        self.txt_log.pack(fill=tk.X, padx=10, pady=(0, 8))

        # --- Right Column: Settings Panel ---
        settings_card = tk.Frame(right_col, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        settings_card.pack(fill=tk.BOTH, expand=True)

        pad = tk.Frame(settings_card, bg=BG_CARD)
        pad.pack(fill=tk.BOTH, expand=True, padx=14, pady=10)

        # 1. Emulation Mode
        tk.Label(pad, text="虚拟手柄模式 (ViGEmBus)", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 9, "bold")).pack(anchor=tk.W)
        self.var_mode = tk.StringVar(value=self.config.emulation_mode)
        mode_row = tk.Frame(pad, bg=BG_CARD)
        mode_row.pack(fill=tk.X, pady=(4, 10))
        ttk.Radiobutton(
            mode_row, text="Xbox 360 (XInput)", value="xbox360", variable=self.var_mode, style="Dark.TRadiobutton", command=self._on_mode_change
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Radiobutton(
            mode_row, text="DualShock 4 (含原生陀螺仪)", value="ds4", variable=self.var_mode, style="Dark.TRadiobutton", command=self._on_mode_change
        ).pack(side=tk.LEFT)

        # 2. ABXY Layout
        tk.Label(pad, text="ABXY 键位布局", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 9, "bold")).pack(anchor=tk.W)
        self.var_abxy = tk.StringVar(value=self.config.abxy_layout)
        abxy_row = tk.Frame(pad, bg=BG_CARD)
        abxy_row.pack(fill=tk.X, pady=(4, 10))
        ttk.Radiobutton(
            abxy_row, text="Xbox 位置布局 (推荐)", value="xbox", variable=self.var_abxy, style="Dark.TRadiobutton", command=self._on_settings_change
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Radiobutton(
            abxy_row, text="Switch 字母布局", value="switch", variable=self.var_abxy, style="Dark.TRadiobutton", command=self._on_settings_change
        ).pack(side=tk.LEFT)

        # 3. Extra Pro 2 Button Remapping (GL / GR / C / Capture / Home)
        tk.Label(pad, text="Pro 2 背键与扩展键映射", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 9, "bold")).pack(anchor=tk.W, pady=(2, 4))

        self._label_to_key = {REMAP_TARGET_LABELS[k]: k for k in REMAP_TARGETS}
        self._combo_values = [REMAP_TARGET_LABELS[k] for k in REMAP_TARGETS]

        self.var_gl = self._add_remap_row(pad, "GL 左侧背键:", self.config.gl_mapping)
        self.var_gr = self._add_remap_row(pad, "GR 右侧背键:", self.config.gr_mapping)
        self.var_c = self._add_remap_row(pad, "C 键 (新增):", self.config.c_mapping)
        self.var_capt = self._add_remap_row(pad, "截图键 (Capture):", self.config.capture_mapping)
        self.var_home = self._add_remap_row(pad, "Home 键:", self.config.home_mapping)

        # 4. Deadzone & Rumble Sliders
        ttk.Separator(pad, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=10)

        dz_hdr = tk.Frame(pad, bg=BG_CARD)
        dz_hdr.pack(fill=tk.X)
        tk.Label(dz_hdr, text="摇杆死区 (Deadzone)", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 9, "bold")).pack(side=tk.LEFT)
        self.lbl_dz_val = tk.Label(dz_hdr, text=f"{int(self.config.stick_deadzone * 100)}%", bg=BG_CARD, fg=ACCENT_BLUE)
        self.lbl_dz_val.pack(side=tk.RIGHT)

        self.var_deadzone = tk.DoubleVar(value=self.config.stick_deadzone * 100.0)
        ttk.Scale(
            pad, from_=0.0, to=25.0, variable=self.var_deadzone, style="Dark.Horizontal.TScale", command=self._on_sliders_change
        ).pack(fill=tk.X, pady=(2, 8))

        rb_hdr = tk.Frame(pad, bg=BG_CARD)
        rb_hdr.pack(fill=tk.X)
        self.var_rumble_en = tk.BooleanVar(value=self.config.rumble_enabled)
        ttk.Checkbutton(
            rb_hdr, text="启用 HD 震动反馈", variable=self.var_rumble_en, style="Dark.TCheckbutton", command=self._on_settings_change
        ).pack(side=tk.LEFT)
        self.lbl_rb_val = tk.Label(rb_hdr, text=f"{int(self.config.rumble_strength * 100)}%", bg=BG_CARD, fg=ACCENT_BLUE)
        self.lbl_rb_val.pack(side=tk.RIGHT)

        self.var_rumble_str = tk.DoubleVar(value=self.config.rumble_strength * 100.0)
        ttk.Scale(
            pad, from_=0.0, to=150.0, variable=self.var_rumble_str, style="Dark.Horizontal.TScale", command=self._on_sliders_change
        ).pack(fill=tk.X, pady=(2, 10))

        # 5. Bluetooth & DSU Checkboxes
        ttk.Separator(pad, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)
        tk.Label(pad, text="蓝牙与高级服务", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 9, "bold")).pack(anchor=tk.W, pady=(2, 4))

        self.var_auto_pair = tk.BooleanVar(value=self.config.auto_pair_on_sync)
        ttk.Checkbutton(
            pad,
            text="Sync 配对时自动写入本机 MAC (下次一键回连)",
            variable=self.var_auto_pair,
            style="Dark.TCheckbutton",
            command=self._on_settings_change,
        ).pack(anchor=tk.W, pady=2)

        self.var_allow_other = tk.BooleanVar(value=self.config.allow_other_host_devices)
        ttk.Checkbutton(
            pad,
            text="无损直连已配对 Switch 2 主机的手柄",
            variable=self.var_allow_other,
            style="Dark.TCheckbutton",
            command=self._on_settings_change,
        ).pack(anchor=tk.W, pady=2)

        self.var_dsu = tk.BooleanVar(value=self.config.dsu_enabled)
        ttk.Checkbutton(
            pad,
            text=f"Cemuhook DSU 体感服务器 ({self.config.dsu_host}:{self.config.dsu_port})",
            variable=self.var_dsu,
            style="Dark.TCheckbutton",
            command=self._on_dsu_toggle,
        ).pack(anchor=tk.W, pady=2)

        self.var_tray = tk.BooleanVar(value=self.config.minimize_to_tray)
        ttk.Checkbutton(
            pad,
            text="关闭窗口时最小化到系统托盘后台运行",
            variable=self.var_tray,
            style="Dark.TCheckbutton",
            command=self._on_settings_change,
        ).pack(anchor=tk.W, pady=2)

    def _add_remap_row(self, parent: tk.Frame, label_text: str, initial_key: str) -> tk.StringVar:
        row = tk.Frame(parent, bg=BG_CARD)
        row.pack(fill=tk.X, pady=3)
        tk.Label(row, text=label_text, bg=BG_CARD, fg=FG_SECONDARY, width=16, anchor=tk.W, font=("Microsoft YaHei UI", 8)).pack(side=tk.LEFT)
        var = tk.StringVar(value=REMAP_TARGET_LABELS.get(initial_key, REMAP_TARGET_LABELS["None"]))
        combo = ttk.Combobox(row, textvariable=var, values=self._combo_values, state="readonly", style="Dark.TCombobox")
        combo.pack(side=tk.RIGHT, fill=tk.X, expand=True)
        combo.bind("<<ComboboxSelected>>", lambda _e: self._on_settings_change())
        return var

    def _run_env_check(self) -> None:
        env = check_environment()

        def _apply() -> None:
            if env.bluetooth_available:
                self.lbl_bt_badge.config(text=f"蓝牙: OK ({env.bluetooth_mac})", fg=ACCENT_GREEN)
            else:
                self.lbl_bt_badge.config(text="蓝牙: 未就绪", fg=ACCENT_RED)
                logging.warning(env.bluetooth_error)

            if env.vigembus_available:
                self.lbl_vigem_badge.config(text="ViGEmBus: OK", fg=ACCENT_GREEN)
            else:
                self.lbl_vigem_badge.config(text="ViGEmBus: 缺失", fg=ACCENT_RED)
                logging.error(env.vigembus_error)
                messagebox.showwarning(
                    "缺少 ViGEmBus 虚拟手柄驱动",
                    f"{env.vigembus_error}\n\n请先安装官方 ViGEmBus 驱动 (https://github.com/nefarius/ViGEmBus/releases) 后重启本程序。",
                )

        self.root.after(0, _apply)

    def _toggle_scan(self) -> None:
        new_state = not self.manager.is_scanning
        self.manager.set_scanning(new_state)
        self.btn_scan.config(text="暂停扫描" if new_state else "开始扫描")

    def _on_mode_change(self) -> None:
        mode = self.var_mode.get()
        self.manager.apply_emulation_mode_all(mode)
        logging.info("Switched virtual controller mode to %s", mode)

    def _on_dsu_toggle(self) -> None:
        enabled = self.var_dsu.get()
        self.manager.set_dsu_enabled(enabled)

    def _on_sliders_change(self, _val=None) -> None:
        dz = round(self.var_deadzone.get() / 100.0, 3)
        rb = round(self.var_rumble_str.get() / 100.0, 2)
        self.lbl_dz_val.config(text=f"{int(round(dz * 100))}%")
        self.lbl_rb_val.config(text=f"{int(round(rb * 100))}%")
        self.config.stick_deadzone = dz
        self.config.rumble_strength = rb
        self.config.save()

    def _on_settings_change(self) -> None:
        self.config.abxy_layout = self.var_abxy.get()
        self.config.gl_mapping = self._label_to_key.get(self.var_gl.get(), "None")
        self.config.gr_mapping = self._label_to_key.get(self.var_gr.get(), "None")
        self.config.c_mapping = self._label_to_key.get(self.var_c.get(), "None")
        self.config.capture_mapping = self._label_to_key.get(self.var_capt.get(), "None")
        self.config.home_mapping = self._label_to_key.get(self.var_home.get(), "None")
        self.config.rumble_enabled = self.var_rumble_en.get()
        self.config.auto_pair_on_sync = self.var_auto_pair.get()
        self.config.allow_other_host_devices = self.var_allow_other.get()
        self.config.minimize_to_tray = self.var_tray.get()
        self.config.save()

    def _on_test_rumble(self) -> None:
        if self._selected_mac:
            self.manager.trigger_test_rumble(self._selected_mac)

    def _on_calibrate_gyro(self) -> None:
        if self._selected_mac:
            self.manager.trigger_gyro_calibration(self._selected_mac)

    def _on_set_led(self, player_num: int) -> None:
        if self._selected_mac:
            self.manager.trigger_set_led(self._selected_mac, player_num)

    def _on_disconnect_selected(self) -> None:
        if self._selected_mac:
            self.manager.trigger_disconnect(self._selected_mac)

    def _clear_logs(self) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _drain_logs(self) -> None:
        lines = []
        while True:
            try:
                lines.append(self.log_queue.get_nowait())
            except queue.Empty:
                break
        if lines:
            self.txt_log.configure(state=tk.NORMAL)
            for line in lines:
                self.txt_log.insert(tk.END, line + "\n")
            self.txt_log.see(tk.END)
            self.txt_log.configure(state=tk.DISABLED)

    def _ui_tick(self) -> None:
        if self._quitting:
            return
        self._drain_logs()

        # Update DSU badge
        if self.manager.dsu_server.is_running:
            self.lbl_dsu_badge.config(text=f"DSU: {self.config.dsu_port}", fg=ACCENT_GREEN)
        else:
            self.lbl_dsu_badge.config(text="DSU: 关闭", fg=FG_SECONDARY)

        # Update scan button text
        self.btn_scan.config(text="暂停扫描" if self.manager.is_scanning else "开始扫描")

        snapshots = self.manager.get_snapshots()
        active: Optional[ControllerSnapshot] = None
        if snapshots:
            if self._selected_mac:
                for s in snapshots:
                    if s.mac == self._selected_mac:
                        active = s
                        break
            if active is None:
                active = snapshots[0]
                self._selected_mac = active.mac
        else:
            self._selected_mac = None

        self._render_status(active, len(snapshots))
        self._render_visualizer(active)

        self.root.after(33, self._ui_tick)

    def _render_status(self, snap: Optional[ControllerSnapshot], total: int) -> None:
        if snap is None:
            self.lbl_conn_title.config(text="等待 Switch 2 Pro 手柄连接...", fg=FG_PRIMARY)
            self.lbl_conn_sub.config(
                text="配对方法：长按手柄顶部 Sync 键直到指示灯闪烁（请勿在 Windows 蓝牙设置中手动配对）。已配对后按任意键即可一键回连。"
            )
            self.lbl_hz.config(text="0 Hz", fg=FG_SECONDARY)
            self.lbl_battery.config(text="电量: --", fg=FG_SECONDARY)
            self.lbl_temp.config(text="温度: --")
            self.lbl_gyro_cal.config(text="")
            return

        extra_cnt = f" (共 {total} 台已连)" if total > 1 else ""
        self.lbl_conn_title.config(text=f"已连接: P{snap.player_number} Switch 2 Pro Controller{extra_cnt}", fg=ACCENT_GREEN)
        headset = " | 🎧 耳机已插入" if snap.headset_connected else ""
        pair_tag = "已配对本机" if snap.paired_to_pc else "临时直连"
        self.lbl_conn_sub.config(text=f"MAC: {snap.mac}  |  S/N: {snap.serial}  |  {pair_tag}{headset}")
        self.lbl_hz.config(text=f"{snap.polling_hz:.0f} Hz", fg=ACCENT_BLUE if snap.polling_hz >= 40 else ACCENT_AMBER)

        chg_txt = " ⚡充满" if snap.is_full_charged else (" ⚡充电中" if snap.is_charging else "")
        batt_color = ACCENT_GREEN if snap.battery_percent >= 35 else (ACCENT_AMBER if snap.battery_percent >= 15 else ACCENT_RED)
        self.lbl_battery.config(text=f"电量: {snap.battery_percent}% ({snap.battery_mv}mV){chg_txt}", fg=batt_color)
        self.lbl_temp.config(text=f"温度: {snap.temperature_c:.1f}°C")

        if snap.calibrating_gyro:
            pct = int(snap.gyro_cal_progress * 100)
            self.lbl_gyro_cal.config(text=f"陀螺仪静置校准中... {pct}%")
        else:
            self.lbl_gyro_cal.config(text="")

    def _render_visualizer(self, snap: Optional[ControllerSnapshot]) -> None:
        c = self.viz_canvas
        c.delete("all")
        w = max(560, c.winfo_width())
        h = max(250, c.winfo_height())

        btns = snap.raw_buttons if snap else Pro2Button.NONE
        lx, ly = snap.left_stick if snap else (0.0, 0.0)
        rx, ry = snap.right_stick if snap else (0.0, 0.0)
        gx, gy, gz = snap.gyro_dps if snap else (0.0, 0.0, 0.0)

        def draw_pill(x1, y1, x2, y2, text, active: bool, active_col=BTN_PRESSED):
            fill = active_col if active else BTN_IDLE
            outline = "#FCA5A5" if active else BORDER_COLOR
            c.create_rectangle(x1, y1, x2, y2, fill=fill, outline=outline, width=1.5)
            c.create_text((x1 + x2) / 2, (y1 + y2) / 2, text=text, fill="#FFFFFF" if active else FG_SECONDARY, font=("Segoe UI", 8, "bold"))

        def draw_circle_btn(cx, cy, r, text, active: bool, active_col=BTN_PRESSED):
            fill = active_col if active else BTN_IDLE
            outline = "#FCA5A5" if active else BORDER_COLOR
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=fill, outline=outline, width=1.5)
            c.create_text(cx, cy, text=text, fill="#FFFFFF" if active else FG_PRIMARY, font=("Segoe UI", 9, "bold"))

        def draw_stick(cx, cy, radius, sx, sy, clicked: bool, title: str):
            c.create_oval(cx - radius, cy - radius, cx + radius, cy + radius, fill="#11151E", outline=BORDER_COLOR, width=2)
            # Deadzone ring
            dz_r = radius * self.config.stick_deadzone
            if dz_r > 2:
                c.create_oval(cx - dz_r, cy - dz_r, cx + dz_r, cy + dz_r, outline="#334155", dash=(2, 2))
            # Crosshairs
            c.create_line(cx - radius, cy, cx + radius, cy, fill="#1E293B")
            c.create_line(cx, cy - radius, cx, cy + radius, fill="#1E293B")
            # Stick dot
            px = cx + sx * (radius - 8)
            py = cy - sy * (radius - 8)
            dot_col = ACCENT_RED if clicked else ACCENT_BLUE
            c.create_oval(px - 8, py - 8, px + 8, py + 8, fill=dot_col, outline="#FFFFFF", width=1.5)
            c.create_text(cx, cy + radius + 14, text=f"{title} ({sx:+.2f}, {sy:+.2f})", fill=FG_SECONDARY, font=("Consolas", 8))

        mid_x = w / 2

        # Shoulder & Trigger row (top)
        draw_pill(mid_x - 230, 12, mid_x - 140, 34, "ZL", bool(btns & Pro2Button.ZL), ACCENT_BLUE)
        draw_pill(mid_x - 130, 12, mid_x - 50, 34, "L", bool(btns & Pro2Button.L), ACCENT_BLUE)
        draw_pill(mid_x + 50, 12, mid_x + 130, 34, "R", bool(btns & Pro2Button.R), ACCENT_BLUE)
        draw_pill(mid_x + 140, 12, mid_x + 230, 34, "ZR", bool(btns & Pro2Button.ZR), ACCENT_BLUE)

        # Left & Right Sticks
        draw_stick(mid_x - 175, 108, 46, lx, ly, bool(btns & Pro2Button.L_STICK), "L-Stick")
        draw_stick(mid_x + 175, 108, 46, rx, ry, bool(btns & Pro2Button.R_STICK), "R-Stick")

        # Center system buttons (-, +, Capture, C, Home)
        draw_pill(mid_x - 78, 52, mid_x - 42, 74, "-", bool(btns & Pro2Button.MINUS))
        draw_pill(mid_x + 42, 52, mid_x + 78, 74, "+", bool(btns & Pro2Button.PLUS))
        draw_pill(mid_x - 86, 84, mid_x - 34, 106, "CAPT", bool(btns & Pro2Button.CAPTURE), ACCENT_AMBER)
        draw_pill(mid_x - 24, 84, mid_x + 24, 106, "C", bool(btns & Pro2Button.C), ACCENT_AMBER)
        draw_pill(mid_x + 34, 84, mid_x + 86, 106, "HOME", bool(btns & Pro2Button.HOME), ACCENT_AMBER)

        # Back Paddles (GL / GR)
        draw_pill(mid_x - 86, 122, mid_x - 10, 148, "GL 背键", bool(btns & Pro2Button.GL), ACCENT_GREEN)
        draw_pill(mid_x + 10, 122, mid_x + 86, 148, "GR 背键", bool(btns & Pro2Button.GR), ACCENT_GREEN)

        # D-Pad (bottom left)
        dx, dy = mid_x - 175, 208
        draw_pill(dx - 14, dy - 32, dx + 14, dy - 10, "↑", bool(btns & Pro2Button.UP))
        draw_pill(dx - 14, dy + 10, dx + 14, dy + 32, "↓", bool(btns & Pro2Button.DOWN))
        draw_pill(dx - 38, dy - 11, dx - 12, dy + 11, "←", bool(btns & Pro2Button.LEFT))
        draw_pill(dx + 12, dy - 11, dx + 38, dy + 11, "→", bool(btns & Pro2Button.RIGHT))

        # ABXY (bottom right - Nintendo physical layout)
        ax, ay = mid_x + 175, 208
        draw_circle_btn(ax, ay - 24, 13, "X", bool(btns & Pro2Button.X))
        draw_circle_btn(ax, ay + 24, 13, "B", bool(btns & Pro2Button.B))
        draw_circle_btn(ax - 24, ay, 13, "Y", bool(btns & Pro2Button.Y))
        draw_circle_btn(ax + 24, ay, 13, "A", bool(btns & Pro2Button.A))

        # Live Gyro Motion Bars (bottom center)
        gy_x = mid_x - 86
        gy_w = 172
        c.create_text(mid_x, 168, text="陀螺仪 (°/s)", fill=FG_SECONDARY, font=("Microsoft YaHei UI", 8))
        for idx, (axis_lbl, val) in enumerate([("X", gx), ("Y", gy), ("Z", gz)]):
            y_bar = 184 + idx * 20
            c.create_text(gy_x - 10, y_bar + 5, text=axis_lbl, fill=FG_SECONDARY, font=("Consolas", 8, "bold"))
            c.create_rectangle(gy_x, y_bar, gy_x + gy_w, y_bar + 10, fill="#0E1117", outline=BORDER_COLOR)
            norm = max(-1.0, min(1.0, val / 300.0))
            cx_bar = gy_x + gy_w / 2
            bx = cx_bar + norm * (gy_w / 2)
            c.create_rectangle(min(cx_bar, bx), y_bar + 1, max(cx_bar, bx), y_bar + 9, fill=ACCENT_BLUE, outline="")

    def _start_tray_icon(self) -> None:
        try:
            menu = pystray.Menu(
                pystray.MenuItem("显示主界面", self._tray_show_window, default=True),
                pystray.MenuItem("退出驱动", self._tray_quit),
            )
            self._tray_icon = pystray.Icon("switch_pro2_driver", _create_tray_icon_image(), __app_name__, menu)
            threading.Thread(target=self._tray_icon.run, name="TrayIcon", daemon=True).start()
        except Exception as exc:
            logger.warning("Tray icon unavailable: %s", exc)
            self._tray_icon = None

    def _tray_show_window(self, _icon=None, _item=None) -> None:
        self.root.after(0, self._restore_window)

    def _restore_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _tray_quit(self, _icon=None, _item=None) -> None:
        self.root.after(0, self._shutdown)

    def _on_window_close(self) -> None:
        if self.config.minimize_to_tray and self._tray_icon is not None:
            self.root.withdraw()
            logging.info("已最小化到系统托盘，后台持续驱动手柄。右键托盘图标可退出。")
        else:
            self._shutdown()

    def _shutdown(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        try:
            if self._tray_icon is not None:
                self._tray_icon.stop()
        except Exception:
            pass
        self.manager.stop()
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def launch_gui() -> None:
    app = Pro2DriverApp()
    app.run()

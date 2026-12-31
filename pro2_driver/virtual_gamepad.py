"""Virtual Xbox 360 / DualShock 4 gamepad output via ViGEmBus."""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import vgamepad as vg
import vgamepad.win.vigem_client as vcli

from .config import DriverConfig
from .protocol import ControllerInputReport, Pro2Button
from .vigem_ds4 import (
    DS4_REPORT_EX,
    DS4Buttons,
    DS4SpecialButtons,
    compute_ds4_dpad,
)

logger = logging.getLogger(__name__)

# Windows virtual key codes for screenshot & shortcut actions
_VK_LWIN = 0x5B
_VK_SNAPSHOT = 0x2C
_VK_G = 0x47
_KEYEVENTF_KEYUP = 0x0002


def _send_key_combo(*vk_codes: int) -> None:
    try:
        user32 = ctypes.windll.user32
        for vk in vk_codes:
            user32.keybd_event(vk, 0, 0, 0)
        for vk in reversed(vk_codes):
            user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
    except Exception as exc:
        logger.warning("Failed to send key combo: %s", exc)


def _trigger_system_action(action: str) -> None:
    try:
        if action == "SCREENSHOT":
            _send_key_combo(_VK_LWIN, _VK_SNAPSHOT)
        elif action == "XBOX_GAME_BAR":
            try:
                os.startfile("ms-gamingoverlay://")
            except Exception:
                _send_key_combo(_VK_LWIN, _VK_G)
        elif action == "STEAM_BIG_PICTURE":
            os.startfile("steam://open/bigpicture")
    except Exception as exc:
        logger.warning("System action %s failed: %s", action, exc)


def _clamp_short(value: float) -> int:
    return max(-32768, min(32767, int(round(value))))


def _float_to_u8(val: float) -> int:
    return max(0, min(255, int(round(val * 127.5 + 128.0))))


@dataclass
class MappedGamepadState:
    """Normalized logical gamepad state after ABXY layout and extra button remapping."""

    a: bool = False  # Xbox A / DS4 Cross (bottom)
    b: bool = False  # Xbox B / DS4 Circle (right)
    x: bool = False  # Xbox X / DS4 Square (left)
    y: bool = False  # Xbox Y / DS4 Triangle (top)
    l: bool = False
    r: bool = False
    zl: bool = False
    zr: bool = False
    l_stick: bool = False
    r_stick: bool = False
    plus: bool = False
    minus: bool = False
    up: bool = False
    down: bool = False
    left: bool = False
    right: bool = False
    guide: bool = False
    ds4_touchpad: bool = False
    lx: float = 0.0
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0
    accel_raw: tuple[int, int, int] = (0, 0, 0)
    gyro_raw: tuple[int, int, int] = (0, 0, 0)
    battery_percent: int = 100
    is_charging: bool = False


def map_input_report(
    report: ControllerInputReport,
    config: DriverConfig,
    prev_extra_pressed: dict[str, bool],
) -> tuple[MappedGamepadState, list[str]]:
    """Translate raw Pro2Button bitfield into logical MappedGamepadState + triggered one-shot system actions."""
    btns = report.buttons
    state = MappedGamepadState(
        l=bool(btns & Pro2Button.L),
        r=bool(btns & Pro2Button.R),
        zl=bool(btns & Pro2Button.ZL),
        zr=bool(btns & Pro2Button.ZR),
        l_stick=bool(btns & Pro2Button.L_STICK),
        r_stick=bool(btns & Pro2Button.R_STICK),
        plus=bool(btns & Pro2Button.PLUS),
        minus=bool(btns & Pro2Button.MINUS),
        up=bool(btns & Pro2Button.UP),
        down=bool(btns & Pro2Button.DOWN),
        left=bool(btns & Pro2Button.LEFT),
        right=bool(btns & Pro2Button.RIGHT),
        lx=report.left_stick[0],
        ly=report.left_stick[1],
        rx=report.right_stick[0],
        ry=report.right_stick[1],
        accel_raw=report.accel_raw,
        gyro_raw=report.gyro_raw,
        battery_percent=report.battery_percent,
        is_charging=report.is_charging,
    )

    sw_a = bool(btns & Pro2Button.A)  # Physical right
    sw_b = bool(btns & Pro2Button.B)  # Physical bottom
    sw_x = bool(btns & Pro2Button.X)  # Physical top
    sw_y = bool(btns & Pro2Button.Y)  # Physical left

    if config.abxy_layout == "switch":
        # Match printed letters: Switch A -> Xbox A, Switch B -> Xbox B, etc.
        state.a = sw_a
        state.b = sw_b
        state.x = sw_x
        state.y = sw_y
    else:
        # "xbox" (default): match physical positions on Xbox/PS layout
        # Physical bottom (Switch B) -> Xbox A / Cross
        # Physical right  (Switch A) -> Xbox B / Circle
        # Physical left   (Switch Y) -> Xbox X / Square
        # Physical top    (Switch X) -> Xbox Y / Triangle
        state.a = sw_b
        state.b = sw_a
        state.x = sw_y
        state.y = sw_x

    # Process remappable extra buttons (GL, GR, C, CAPTURE, HOME)
    extra_defs = [
        ("GL", bool(btns & Pro2Button.GL), config.gl_mapping),
        ("GR", bool(btns & Pro2Button.GR), config.gr_mapping),
        ("C", bool(btns & Pro2Button.C), config.c_mapping),
        ("CAPTURE", bool(btns & Pro2Button.CAPTURE), config.capture_mapping),
        ("HOME", bool(btns & Pro2Button.HOME), config.home_mapping),
    ]

    triggered_actions: list[str] = []
    target_attr_map = {
        "A": "a",
        "B": "b",
        "X": "x",
        "Y": "y",
        "L": "l",
        "R": "r",
        "ZL": "zl",
        "ZR": "zr",
        "L_STICK": "l_stick",
        "R_STICK": "r_stick",
        "PLUS": "plus",
        "MINUS": "minus",
        "UP": "up",
        "DOWN": "down",
        "LEFT": "left",
        "RIGHT": "right",
        "GUIDE": "guide",
        "DS4_TOUCHPAD": "ds4_touchpad",
    }

    for name, is_pressed, target in extra_defs:
        was_pressed = prev_extra_pressed.get(name, False)
        prev_extra_pressed[name] = is_pressed

        if not is_pressed or target == "None":
            continue

        if target in target_attr_map:
            setattr(state, target_attr_map[target], True)
        elif target in ("SCREENSHOT", "XBOX_GAME_BAR", "STEAM_BIG_PICTURE"):
            if not was_pressed:
                triggered_actions.append(target)

    return state, triggered_actions


class VirtualGamepad:
    """Manages a single ViGEmBus virtual controller (Xbox 360 or DualShock 4)."""

    def __init__(
        self,
        mode: str = "xbox360",
        on_rumble: Optional[Callable[[int, int], None]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._mode = mode
        self._on_rumble = on_rumble
        self._gamepad = None
        self._ds4_report_ex: Optional[DS4_REPORT_EX] = None
        self._ds4_timestamp: int = 0
        self._ds4_last_ts_time: float = time.perf_counter()
        self._touch_tracking_id: int = 0
        self._touch_pkt_counter: int = 0
        self._was_touching: bool = False
        self._prev_extra_pressed: dict[str, bool] = {}

        self._create_device(mode)

    @property
    def mode(self) -> str:
        return self._mode

    def _create_device(self, mode: str) -> None:
        had_previous = self._gamepad is not None
        self._destroy_device()
        if had_previous:
            # Give ViGEmBus a brief moment to finish unplugging the previous target
            time.sleep(0.25)
        self._mode = mode

        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                if mode == "ds4":
                    self._gamepad = vg.VDS4Gamepad()
                    self._ds4_report_ex = DS4_REPORT_EX()
                    r = self._ds4_report_ex.Report
                    r.bThumbLX = 128
                    r.bThumbLY = 128
                    r.bThumbRX = 128
                    r.bThumbRY = 128
                    r.wButtons = int(compute_ds4_dpad(False, False, False, False))
                    r.bBatteryLvl = 0x0A
                    r.bBatteryLvlSpecial = 0x08
                    r.sCurrentTouch.bIsUpTrackingNum1 = 0x80
                    r.sCurrentTouch.bIsUpTrackingNum2 = 0x80
                    self._ds4_timestamp = 0
                    self._ds4_last_ts_time = time.perf_counter()
                    logger.info("Created virtual DualShock 4 controller via ViGEmBus")
                else:
                    self._gamepad = vg.VX360Gamepad()
                    self._ds4_report_ex = None
                    logger.info("Created virtual Xbox 360 (XInput) controller via ViGEmBus")
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                logger.warning("ViGEmBus target attach attempt %d/3 failed: %s", attempt + 1, exc)
                time.sleep(0.25)
        if last_err is not None:
            raise last_err

        try:
            self._gamepad.register_notification(callback_function=self._handle_vigem_notification)
        except Exception as exc:
            logger.warning("Failed to register ViGEmBus rumble callback: %s", exc)

    def _handle_vigem_notification(self, client, target, large_motor, small_motor, led_number, user_data) -> None:
        if self._on_rumble is not None:
            try:
                self._on_rumble(int(large_motor), int(small_motor))
            except Exception as exc:
                logger.debug("Rumble callback error: %s", exc)

    def set_mode(self, mode: str) -> None:
        with self._lock:
            if mode != self._mode:
                self._create_device(mode)

    def update(self, report: ControllerInputReport, config: DriverConfig) -> MappedGamepadState:
        """Apply a decoded Pro 2 input report to the virtual controller."""
        state, actions = map_input_report(report, config, self._prev_extra_pressed)
        for act in actions:
            threading.Thread(target=_trigger_system_action, args=(act,), daemon=True).start()

        with self._lock:
            if self._gamepad is None:
                return state
            if self._mode == "ds4":
                self._update_ds4_locked(state)
            else:
                self._update_xbox360_locked(state)
        return state

    def _update_xbox360_locked(self, s: MappedGamepadState) -> None:
        xb = 0
        if s.a:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_A
        if s.b:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_B
        if s.x:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_X
        if s.y:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_Y
        if s.l:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_SHOULDER
        if s.r:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_SHOULDER
        if s.plus:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_START
        if s.minus:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_BACK
        if s.l_stick:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_THUMB
        if s.r_stick:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_THUMB
        if s.up:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_UP
        if s.down:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_DOWN
        if s.left:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_LEFT
        if s.right:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_RIGHT
        if s.guide:
            xb |= vg.XUSB_BUTTON.XUSB_GAMEPAD_GUIDE

        self._gamepad.report.wButtons = xb
        self._gamepad.left_trigger(255 if s.zl else 0)
        self._gamepad.right_trigger(255 if s.zr else 0)
        self._gamepad.left_joystick_float(s.lx, s.ly)
        self._gamepad.right_joystick_float(s.rx, s.ry)
        self._gamepad.update()

    def _update_ds4_locked(self, s: MappedGamepadState) -> None:
        r = self._ds4_report_ex.Report
        ds4_btns = 0
        if s.x:
            ds4_btns |= DS4Buttons.SQUARE
        if s.a:
            ds4_btns |= DS4Buttons.CROSS
        if s.b:
            ds4_btns |= DS4Buttons.CIRCLE
        if s.y:
            ds4_btns |= DS4Buttons.TRIANGLE
        if s.l:
            ds4_btns |= DS4Buttons.SHOULDER_LEFT
        if s.r:
            ds4_btns |= DS4Buttons.SHOULDER_RIGHT
        if s.zl:
            ds4_btns |= DS4Buttons.TRIGGER_LEFT
        if s.zr:
            ds4_btns |= DS4Buttons.TRIGGER_RIGHT
        if s.minus:
            ds4_btns |= DS4Buttons.SHARE
        if s.plus:
            ds4_btns |= DS4Buttons.OPTIONS
        if s.l_stick:
            ds4_btns |= DS4Buttons.THUMB_LEFT
        if s.r_stick:
            ds4_btns |= DS4Buttons.THUMB_RIGHT

        r.wButtons = ds4_btns | int(compute_ds4_dpad(s.up, s.down, s.left, s.right))

        special = 0
        if s.guide:
            special |= DS4SpecialButtons.PS
        if s.ds4_touchpad:
            special |= DS4SpecialButtons.TOUCHPAD
            if not self._was_touching:
                self._touch_tracking_id = (self._touch_tracking_id + 1) & 0x7F
            r.sCurrentTouch.bIsUpTrackingNum1 = self._touch_tracking_id
            r.sCurrentTouch.bTouchData1[0] = 0xC0
            r.sCurrentTouch.bTouchData1[1] = 0x73
            r.sCurrentTouch.bTouchData1[2] = 0x1D
        else:
            r.sCurrentTouch.bIsUpTrackingNum1 = 0x80 | self._touch_tracking_id
        self._was_touching = s.ds4_touchpad
        r.sCurrentTouch.bIsUpTrackingNum2 = 0x80
        r.bSpecial = special

        r.bTriggerL = 255 if s.zl else 0
        r.bTriggerR = 255 if s.zr else 0
        r.bThumbLX = _float_to_u8(s.lx)
        r.bThumbLY = _float_to_u8(-s.ly)
        r.bThumbRX = _float_to_u8(s.rx)
        r.bThumbRY = _float_to_u8(-s.ry)

        # DS4 battery nibble (0..10) + cable bit
        batt_level = max(0, min(10, s.battery_percent // 10))
        r.bBatteryLvl = batt_level | (0x10 if s.is_charging else 0x00)
        r.bBatteryLvlSpecial = batt_level | (0x10 if s.is_charging else 0x00)

        # Map Switch 2 Pro IMU axes to DualShock 4 coordinate frame
        # DS4: +X right, +Y up, +Z toward player
        gx, gy, gz = s.gyro_raw
        ax, ay, az = s.accel_raw
        r.wGyroX = _clamp_short(gx)
        r.wGyroY = _clamp_short(gz)
        r.wGyroZ = _clamp_short(-gy)
        r.wAccelX = _clamp_short(ax)
        r.wAccelY = _clamp_short(az)
        r.wAccelZ = _clamp_short(-ay)

        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._ds4_last_ts_time))
        self._ds4_last_ts_time = now
        self._ds4_timestamp = (self._ds4_timestamp + int(dt * 187500)) & 0xFFFF
        r.wTimestamp = self._ds4_timestamp
        r.bTouchPacketsN = 1
        self._touch_pkt_counter = (self._touch_pkt_counter + 1) & 0xFF
        r.sCurrentTouch.bPacketCounter = self._touch_pkt_counter

        try:
            vcli.vigem_target_ds4_update_ex_ptr.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(DS4_REPORT_EX),
            ]
            busp = self._gamepad.vbus.get_busp()
            devicep = self._gamepad._devicep
            vcli.vigem_target_ds4_update_ex_ptr(busp, devicep, ctypes.byref(self._ds4_report_ex))
        except Exception:
            # Fallback to standard DS4 report if extended call unavailable
            self._gamepad.left_joystick_float(s.lx, -s.ly)
            self._gamepad.right_joystick_float(s.rx, -s.ry)
            self._gamepad.left_trigger(r.bTriggerL)
            self._gamepad.right_trigger(r.bTriggerR)
            self._gamepad.update()

    def _destroy_device(self) -> None:
        if self._gamepad is not None:
            try:
                self._gamepad.unregister_notification()
            except Exception:
                pass
            try:
                del self._gamepad
            except Exception:
                pass
            self._gamepad = None
            self._ds4_report_ex = None

    def close(self) -> None:
        with self._lock:
            self._destroy_device()

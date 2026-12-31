"""Nintendo Switch 2 Pro Controller BLE Wireless Driver Engine for Windows."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .config import DriverConfig
from .dsu_server import DsuServer
from .protocol import (
    ADDR_CONTROLLER_INFO,
    ADDR_FACTORY_STICK_L,
    ADDR_FACTORY_STICK_R,
    ADDR_USER_STICK_L,
    ADDR_USER_STICK_R,
    CMD_FEATURE_SELECT,
    CMD_FLASH_MEMORY,
    CMD_PAIRING,
    CMD_PLAYER_LEDS,
    CMD_VIBRATION,
    COMMAND_RESPONSE_UUID,
    COMMAND_WRITE_UUID,
    FEATURE_BUTTONS,
    FEATURE_IMU,
    FEATURE_RUMBLE,
    FEATURE_STICKS,
    INPUT_REPORT_05_UUID,
    NINTENDO_MANUFACTURER_ID,
    PLAYER_LED_PATTERNS,
    PRO_CONTROLLER_2_PID,
    SUBCMD_FEATURE_ENABLE,
    SUBCMD_FEATURE_SET_MASK,
    SUBCMD_LEDS_SET_PATTERN,
    SUBCMD_MEMORY_READ,
    SUBCMD_PAIR_CONFIRM_LTK,
    SUBCMD_PAIR_EXCHANGE_ADDR,
    SUBCMD_PAIR_EXCHANGE_KEYS,
    SUBCMD_PAIR_FINALISE,
    SUBCMD_VIBRATION_PLAY_PRESET,
    VIBRATION_PRESET_CONNECT_CLICK,
    VIBRATION_WRITE_PRO_UUID,
    ControllerFactoryInfo,
    ControllerInputReport,
    Pro2Button,
    StickCalibration,
    VibrationData,
    build_command_packet,
    build_memory_read_payload,
    build_pro_vibration_packet,
    decode_u,
    format_mac_from_int,
    parse_nintendo_advertisement,
    xinput_rumble_to_vibration,
)
from .virtual_gamepad import MappedGamepadState, VirtualGamepad

logger = logging.getLogger(__name__)

# Improve Windows timer resolution for low-latency rumble/UI loops
if sys.platform == "win32":
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
    except Exception:
        pass


@dataclass
class EnvironmentStatus:
    bluetooth_available: bool = False
    bluetooth_mac: str = "Unknown"
    vigembus_available: bool = False
    vigembus_error: str = ""
    bluetooth_error: str = ""


@dataclass
class ControllerSnapshot:
    """Thread-safe snapshot of a connected Switch 2 Pro Controller for GUI display."""

    slot: int
    player_number: int
    mac: str
    name: str
    serial: str
    connected: bool
    paired_to_pc: bool
    polling_hz: float
    battery_percent: int
    battery_mv: int
    is_charging: bool
    is_full_charged: bool
    temperature_c: float
    headset_connected: bool
    raw_buttons: Pro2Button
    mapped_state: MappedGamepadState
    left_stick: tuple[float, float]
    right_stick: tuple[float, float]
    accel_g: tuple[float, float, float]
    gyro_dps: tuple[float, float, float]
    calibrating_gyro: bool
    gyro_cal_progress: float
    rumble_active: bool
    body_color: str = "#232323"


async def get_local_bluetooth_mac() -> int:
    """Return local Windows Bluetooth adapter address as a 48-bit integer (0 if unavailable)."""
    try:
        from winrt.windows.devices.bluetooth import BluetoothAdapter

        adapter = await BluetoothAdapter.get_default_async()
        if adapter is None:
            return 0
        return int(adapter.bluetooth_address)
    except Exception as exc:
        logger.warning("Could not query local Bluetooth adapter via WinRT: %s", exc)
        return 0


def check_environment() -> EnvironmentStatus:
    """Probe local Bluetooth adapter and ViGEmBus driver availability."""
    status = EnvironmentStatus()

    # Check Bluetooth adapter via WinRT
    try:
        loop = asyncio.new_event_loop()
        try:
            mac_val = loop.run_until_complete(get_local_bluetooth_mac())
        finally:
            loop.close()
        if mac_val > 0:
            status.bluetooth_available = True
            status.bluetooth_mac = format_mac_from_int(mac_val)
        else:
            status.bluetooth_available = False
            status.bluetooth_error = "未检测到已开启的蓝牙适配器，请在 Windows 设置中开启蓝牙。"
    except Exception as exc:
        status.bluetooth_available = False
        status.bluetooth_error = f"蓝牙检测失败: {exc}"

    # Check ViGEmBus via singleton bus handle (avoids plugging a ghost virtual gamepad)
    try:
        from vgamepad.win.virtual_gamepad import VBUS

        if VBUS.get_busp():
            status.vigembus_available = True
        else:
            status.vigembus_available = False
            status.vigembus_error = "ViGEmBus 句柄无效。"
    except Exception as exc:
        status.vigembus_available = False
        status.vigembus_error = (
            f"ViGEmBus 虚拟手柄驱动未就绪 ({exc})。请安装 ViGEmBus 驱动后重试。"
        )

    return status


class Pro2ControllerSession:
    """Manages one connected Switch 2 Pro Controller over BLE GATT."""

    def __init__(
        self,
        device: BLEDevice,
        slot: int,
        config: DriverConfig,
        dsu_server: Optional[DsuServer],
        local_mac: int,
        need_pair: bool,
        on_disconnect: Callable[["Pro2ControllerSession"], None],
    ) -> None:
        self.device = device
        self.mac = device.address.upper()
        self.slot = slot
        self.player_number = slot + 1
        self.config = config
        self.dsu_server = dsu_server
        self.local_mac = local_mac
        self.need_pair = need_pair
        self.paired_to_pc = not need_pair
        self._on_disconnect = on_disconnect

        self.client: Optional[BleakClient] = None
        self.virtual_gamepad: Optional[VirtualGamepad] = None
        self.factory_info = ControllerFactoryInfo()
        self.left_cal = StickCalibration()
        self.right_cal = StickCalibration()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._cmd_lock = asyncio.Lock()
        self._response_future: Optional[asyncio.Future[bytes]] = None
        self._connected = False
        self._closing = False

        # Rumble state
        self._vib_pkt_id = 0
        self._rumble_large = 0
        self._rumble_small = 0
        self._rumble_dirty = False
        self._rumble_task: Optional[asyncio.Task] = None

        # Polling rate & telemetry
        self._report_times: deque[float] = deque(maxlen=250)
        self._state_lock = threading.Lock()
        self._last_report: Optional[ControllerInputReport] = None
        self._last_mapped = MappedGamepadState()

        # Gyro calibration
        self._gyro_bias: tuple[float, float, float] = tuple(
            config.gyro_calibration.get(self.mac, [0.0, 0.0, 0.0])
        )  # type: ignore[assignment]
        self._calibrating_gyro = False
        self._gyro_cal_start = 0.0
        self._gyro_cal_duration = 2.0
        self._gyro_cal_samples: list[tuple[int, int, int]] = []

    async def start(self) -> None:
        """Connect BLE GATT, initialize controller, read calibration, and start streaming."""
        self._loop = asyncio.get_running_loop()

        def _ble_disconnected(_client: BleakClient) -> None:
            if not self._closing:
                logger.info("Controller disconnected: %s (P%d)", self.mac, self.player_number)
                self._connected = False
                if self._loop and self._loop.is_running():
                    self._loop.create_task(self.close(notify_manager=True))

        logger.info("Connecting to Switch 2 Pro Controller %s (P%d)...", self.mac, self.player_number)
        self.client = BleakClient(self.device, disconnected_callback=_ble_disconnected)
        await self.client.connect(timeout=18.0)
        self._connected = True

        # Apply Windows 11 BLE ThroughputOptimized connection parameters
        await self._apply_winrt_low_latency()
        await asyncio.sleep(0.45)

        # Subscribe to command response notifications
        await self._subscribe_command_responses()

        # Optional Nintendo proprietary Command 0x15 pairing (non-SMP)
        if self.need_pair and self.config.auto_pair_on_sync and self.local_mac > 0:
            try:
                await self._perform_nintendo_pairing()
                self.paired_to_pc = True
                logger.info("Paired controller %s to this PC for 1-button auto-reconnect!", self.mac)
            except Exception as exc:
                logger.warning("Pairing skipped/failed on %s (controller will still work): %s", self.mac, exc)

        # Read factory info & stick calibration from SPI flash
        try:
            await self._read_factory_info()
        except Exception as exc:
            logger.warning("Could not read factory info from %s: %s", self.mac, exc)

        try:
            await self._read_stick_calibration()
        except Exception as exc:
            logger.warning("Could not read stick calibration from %s, using defaults: %s", self.mac, exc)

        # Create virtual Xbox 360 / DS4 device via ViGEmBus
        self.virtual_gamepad = VirtualGamepad(
            mode=self.config.emulation_mode,
            on_rumble=self._on_game_rumble,
        )

        # Enable IMU + buttons + sticks + rumble features
        try:
            flags = FEATURE_BUTTONS | FEATURE_STICKS | FEATURE_IMU | FEATURE_RUMBLE
            await self.enable_features(flags)
        except Exception as exc:
            logger.warning("Enable features failed on %s: %s", self.mac, exc)

        # Set player LED & play Nintendo official connection click
        try:
            await self.set_player_led(self.player_number)
        except Exception as exc:
            logger.warning("Set player LED failed on %s: %s", self.mac, exc)

        try:
            await self.play_vibration_preset(VIBRATION_PRESET_CONNECT_CLICK)
        except Exception:
            pass

        # Subscribe to Common Input Report 0x05 notifications
        await self.client.start_notify(INPUT_REPORT_05_UUID, self._on_input_report)

        # Start HD rumble pump task
        self._rumble_task = asyncio.create_task(self._rumble_loop())

        logger.info(
            "Ready: Switch 2 Pro Controller [%s] Serial=%s Slot=P%d Mode=%s",
            self.mac,
            self.factory_info.serial_number,
            self.player_number,
            self.config.emulation_mode,
        )

    async def _apply_winrt_low_latency(self) -> None:
        if sys.platform != "win32" or self.client is None:
            return
        try:
            import winrt.windows.devices.bluetooth as wd_bt

            if hasattr(wd_bt, "BluetoothLEPreferredConnectionParameters"):
                params = wd_bt.BluetoothLEPreferredConnectionParameters.throughput_optimized
                requester = getattr(self.client._backend, "_requester", None)
                if requester is not None:
                    if hasattr(requester, "request_preferred_connection_parameters_async"):
                        await requester.request_preferred_connection_parameters_async(params)
                    elif hasattr(requester, "request_preferred_connection_parameters"):
                        requester.request_preferred_connection_parameters(params)
                    logger.info("Applied WinRT BLE ThroughputOptimized for %s", self.mac)
        except Exception as exc:
            logger.debug("WinRT ThroughputOptimized not applied: %s", exc)

    async def _subscribe_command_responses(self) -> None:
        assert self.client is not None

        def _resp_cb(_sender, data: bytearray) -> None:
            fut = self._response_future
            if fut is not None and not fut.done():
                fut.set_result(bytes(data))

        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                await self.client.start_notify(COMMAND_RESPONSE_UUID, _resp_cb)
                return
            except Exception as exc:
                last_err = exc
                logger.warning("Command notify retry %d/3 on %s: %s", attempt + 1, self.mac, exc)
                await asyncio.sleep(0.6)
        if last_err:
            raise last_err

    async def write_command(
        self,
        command_id: int,
        subcommand_id: int,
        payload: bytes = b"",
        timeout: float = 2.5,
    ) -> bytes:
        """Send a Switch 2 BLE command and wait for its matching response payload."""
        if not self.client or not self.client.is_connected:
            raise RuntimeError("Controller not connected")

        async with self._cmd_lock:
            pkt = build_command_packet(command_id, subcommand_id, payload)
            loop = asyncio.get_running_loop()
            self._response_future = loop.create_future()
            try:
                await self.client.write_gatt_char(COMMAND_WRITE_UUID, pkt, response=False)
                resp = await asyncio.wait_for(self._response_future, timeout=timeout)
            finally:
                self._response_future = None

            if len(resp) < 8 or resp[0] != command_id or resp[1] != 0x01:
                raise RuntimeError(f"Unexpected command response for 0x{command_id:02X}/0x{subcommand_id:02X}: {resp.hex()}")
            return resp[8:]

    async def read_memory(self, address: int, length: int) -> bytes:
        payload = build_memory_read_payload(address, length)
        resp = await self.write_command(CMD_FLASH_MEMORY, SUBCMD_MEMORY_READ, payload)
        if len(resp) < 8 or resp[0] != length or decode_u(resp[4:8]) != address:
            raise RuntimeError(f"Unexpected memory read response at 0x{address:06X}")
        return resp[8:]

    async def _read_factory_info(self) -> None:
        raw = await self.read_memory(ADDR_CONTROLLER_INFO, 0x40)
        self.factory_info = ControllerFactoryInfo.from_bytes(raw)
        logger.info(
            "Factory info [%s]: S/N=%s VID=0x%04X PID=0x%04X Color=%s",
            self.mac,
            self.factory_info.serial_number,
            self.factory_info.vendor_id,
            self.factory_info.product_id,
            self.factory_info.body_color,
        )

    async def _read_stick_calibration(self) -> None:
        # Try user calibration first, fall back to factory calibration
        left_raw = await self.read_memory(ADDR_USER_STICK_L, 0x0B)
        if len(left_raw) < 9 or decode_u(left_raw[:3]) == 0xFFFFFF:
            left_raw = await self.read_memory(ADDR_FACTORY_STICK_L, 0x0B)

        right_raw = await self.read_memory(ADDR_USER_STICK_R, 0x0B)
        if len(right_raw) < 9 or decode_u(right_raw[:3]) == 0xFFFFFF:
            right_raw = await self.read_memory(ADDR_FACTORY_STICK_R, 0x0B)

        self.left_cal = StickCalibration.from_bytes(left_raw)
        self.right_cal = StickCalibration.from_bytes(right_raw)
        logger.info(
            "Stick cal [%s]: L(center=%d,%d +[%d,%d] -[%d,%d]) R(center=%d,%d +[%d,%d] -[%d,%d])",
            self.mac,
            self.left_cal.center_x,
            self.left_cal.center_y,
            self.left_cal.max_x,
            self.left_cal.max_y,
            self.left_cal.min_x,
            self.left_cal.min_y,
            self.right_cal.center_x,
            self.right_cal.center_y,
            self.right_cal.max_x,
            self.right_cal.max_y,
            self.right_cal.min_x,
            self.right_cal.min_y,
        )

    async def _perform_nintendo_pairing(self) -> None:
        """Perform Nintendo Switch 2 Command 0x15 pseudo-OOB BLE pairing."""
        mac_le = self.local_mac.to_bytes(6, byteorder="little", signed=False)
        # 1. Exchange addresses (2 host addresses)
        await self.write_command(CMD_PAIRING, SUBCMD_PAIR_EXCHANGE_ADDR, b"\x00\x02" + mac_le + mac_le)
        # 2. Exchange 16-byte host key A1
        await self.write_command(CMD_PAIRING, SUBCMD_PAIR_EXCHANGE_KEYS, b"\x00" + os.urandom(16))
        # 3. Send 16-byte LTK challenge A2
        await self.write_command(CMD_PAIRING, SUBCMD_PAIR_CONFIRM_LTK, b"\x00" + os.urandom(16))
        # 4. Commit pairing record to controller flash (0x1FA000)
        await self.write_command(CMD_PAIRING, SUBCMD_PAIR_FINALISE, b"\x00")

    async def enable_features(self, flags: int) -> None:
        data = flags.to_bytes(4, byteorder="little")
        await self.write_command(CMD_FEATURE_SELECT, SUBCMD_FEATURE_SET_MASK, data)
        await self.write_command(CMD_FEATURE_SELECT, SUBCMD_FEATURE_ENABLE, data)

    async def set_player_led(self, player_number: int) -> None:
        self.player_number = max(1, min(8, player_number))
        pattern = PLAYER_LED_PATTERNS.get(self.player_number, 0x01)
        data = bytes([pattern]) + b"\x00" * 7
        await self.write_command(CMD_PLAYER_LEDS, SUBCMD_LEDS_SET_PATTERN, data)

    async def play_vibration_preset(self, preset_id: int) -> None:
        data = bytes([preset_id & 0xFF, 0x00, 0x00, 0x00])
        await self.write_command(CMD_VIBRATION, SUBCMD_VIBRATION_PLAY_PRESET, data)

    async def send_vibration(self, left: VibrationData, right: Optional[VibrationData] = None) -> None:
        if not self.client or not self.client.is_connected:
            return
        pkt = build_pro_vibration_packet(self._vib_pkt_id, left, right)
        self._vib_pkt_id = (self._vib_pkt_id + 1) & 0x0F
        try:
            await self.client.write_gatt_char(VIBRATION_WRITE_PRO_UUID, pkt, response=False)
        except Exception as exc:
            logger.debug("Vibration write error on %s: %s", self.mac, exc)

    async def test_rumble(self) -> None:
        """Trigger a short dual-motor haptic test pulse."""
        if not self._connected:
            return
        bass = VibrationData(lf_freq=0x078, lf_amp=0x320, hf_freq=0x160, hf_amp=0x180)
        click = VibrationData(lf_freq=0x0D0, lf_amp=0x080, hf_freq=0x1F0, hf_amp=0x320)
        silence = VibrationData()
        for _ in range(5):
            await self.send_vibration(bass, bass)
            await asyncio.sleep(0.03)
        await self.send_vibration(silence, silence)
        await asyncio.sleep(0.06)
        for _ in range(4):
            await self.send_vibration(click, click)
            await asyncio.sleep(0.03)
        await self.send_vibration(silence, silence)

    def start_gyro_calibration(self) -> None:
        """Start 2-second stationary gyro zero-bias calibration."""
        with self._state_lock:
            self._calibrating_gyro = True
            self._gyro_cal_start = time.perf_counter()
            self._gyro_cal_samples.clear()
        logger.info("Gyro calibration started for %s — keep controller flat and still for 2s...", self.mac)

    def apply_emulation_mode(self, mode: str) -> None:
        if self.virtual_gamepad is not None:
            self.virtual_gamepad.set_mode(mode)

    def _on_game_rumble(self, large_motor: int, small_motor: int) -> None:
        self._rumble_large = large_motor
        self._rumble_small = small_motor
        self._rumble_dirty = True

    async def _rumble_loop(self) -> None:
        silence = VibrationData()
        was_rumbling = False
        while self._connected and not self._closing:
            enabled = self.config.rumble_enabled and self.config.rumble_strength > 0.0
            large = self._rumble_large if enabled else 0
            small = self._rumble_small if enabled else 0

            if large > 0 or small > 0:
                left_v, right_v = xinput_rumble_to_vibration(large, small, self.config.rumble_strength)
                await self.send_vibration(left_v, right_v)
                was_rumbling = True
                self._rumble_dirty = False
                await asyncio.sleep(0.032)
            else:
                if was_rumbling or self._rumble_dirty:
                    await self.send_vibration(silence, silence)
                    was_rumbling = False
                    self._rumble_dirty = False
                await asyncio.sleep(0.02)

    def _on_input_report(self, _sender, data: bytearray) -> None:
        now = time.perf_counter()
        self._report_times.append(now)

        report = ControllerInputReport.parse(
            data=data,
            left_cal=self.left_cal,
            right_cal=self.right_cal,
            deadzone=self.config.stick_deadzone,
            outer_threshold=self.config.stick_outer_threshold,
            gyro_bias=self._gyro_bias,
        )
        if report is None:
            return

        # Handle 2-second stationary gyro zero-bias calibration
        if self._calibrating_gyro:
            elapsed = now - self._gyro_cal_start
            if elapsed < self._gyro_cal_duration:
                self._gyro_cal_samples.append(report.gyro_raw)
            else:
                self._calibrating_gyro = False
                if self._gyro_cal_samples:
                    n = len(self._gyro_cal_samples)
                    bx = sum(s[0] for s in self._gyro_cal_samples) / n
                    by = sum(s[1] for s in self._gyro_cal_samples) / n
                    bz = sum(s[2] for s in self._gyro_cal_samples) / n
                    self._gyro_bias = (bx, by, bz)
                    self.config.gyro_calibration[self.mac] = [round(bx, 2), round(by, 2), round(bz, 2)]
                    self.config.save()
                    logger.info(
                        "Gyro calibration complete for %s (%d samples): bias=(%.1f, %.1f, %.1f)",
                        self.mac,
                        n,
                        bx,
                        by,
                        bz,
                    )

        mapped = MappedGamepadState()
        if self.virtual_gamepad is not None:
            mapped = self.virtual_gamepad.update(report, self.config)

        if self.dsu_server is not None and self.dsu_server.is_running:
            self.dsu_server.update_slot(
                slot=self.slot,
                mac_str=self.mac,
                mapped_state=mapped,
                accel_g=report.accel_g,
                gyro_dps=report.gyro_dps,
            )

        with self._state_lock:
            self._last_report = report
            self._last_mapped = mapped

    def get_snapshot(self) -> ControllerSnapshot:
        now = time.perf_counter()
        # Compute polling rate over last 1.0 second
        while self._report_times and (now - self._report_times[0]) > 1.0:
            self._report_times.popleft()
        hz = float(len(self._report_times))

        with self._state_lock:
            rep = self._last_report
            mapped = self._last_mapped
            cal_active = self._calibrating_gyro
            cal_prog = min(1.0, (now - self._gyro_cal_start) / self._gyro_cal_duration) if cal_active else 0.0

        return ControllerSnapshot(
            slot=self.slot,
            player_number=self.player_number,
            mac=self.mac,
            name="Switch 2 Pro Controller",
            serial=self.factory_info.serial_number,
            connected=self._connected,
            paired_to_pc=self.paired_to_pc,
            polling_hz=hz,
            battery_percent=rep.battery_percent if rep else 0,
            battery_mv=rep.battery_mv if rep else 0,
            is_charging=rep.is_charging if rep else False,
            is_full_charged=rep.is_full_charged if rep else False,
            temperature_c=rep.temperature_c if rep else 0.0,
            headset_connected=rep.headset_connected if rep else False,
            raw_buttons=rep.buttons if rep else Pro2Button.NONE,
            mapped_state=mapped,
            left_stick=rep.left_stick if rep else (0.0, 0.0),
            right_stick=rep.right_stick if rep else (0.0, 0.0),
            accel_g=rep.accel_g if rep else (0.0, 0.0, 0.0),
            gyro_dps=rep.gyro_dps if rep else (0.0, 0.0, 0.0),
            calibrating_gyro=cal_active,
            gyro_cal_progress=cal_prog,
            rumble_active=(self._rumble_large > 0 or self._rumble_small > 0),
            body_color=self.factory_info.body_color,
        )

    async def close(self, notify_manager: bool = True) -> None:
        if self._closing:
            return
        self._closing = True
        self._connected = False

        if self._rumble_task is not None:
            self._rumble_task.cancel()
            try:
                await self._rumble_task
            except BaseException:
                pass
            self._rumble_task = None

        if self.dsu_server is not None:
            self.dsu_server.set_slot_disconnected(self.slot)

        if self.virtual_gamepad is not None:
            self.virtual_gamepad.close()
            self.virtual_gamepad = None

        if self.client is not None:
            try:
                if self.client.is_connected:
                    await asyncio.wait_for(self.client.disconnect(), timeout=2.0)
            except Exception:
                pass
            self.client = None

        if notify_manager:
            self._on_disconnect(self)


class Pro2DriverManager:
    """High-level background BLE scanner & multi-controller session coordinator."""

    def __init__(self, config: DriverConfig) -> None:
        self.config = config
        self.dsu_server = DsuServer(host=config.dsu_host, port=config.dsu_port)

        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._running = False
        self._scanning = False
        self._local_mac = 0

        self._sessions_lock = threading.Lock()
        self._sessions: dict[str, Pro2ControllerSession] = {}
        self._connecting_macs: set[str] = set()
        self._cooldown_until: dict[str, float] = {}

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_scanning(self) -> bool:
        return self._scanning

    @property
    def local_mac_str(self) -> str:
        return format_mac_from_int(self._local_mac) if self._local_mac > 0 else "Unknown"

    def start(self) -> None:
        if self._running:
            return
        if self.config.dsu_enabled:
            self.dsu_server.start()
        self._running = True
        self._thread = threading.Thread(target=self._run_event_loop, name="Pro2BLEDriver", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._scanning = False
        if self._loop and self._loop.is_running() and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=4.0)
        self._thread = None
        self.dsu_server.stop()

    def set_scanning(self, enabled: bool) -> None:
        self._scanning = enabled
        logger.info("BLE scanning %s", "enabled" if enabled else "paused")

    def set_dsu_enabled(self, enabled: bool) -> None:
        self.config.dsu_enabled = enabled
        self.config.save()
        if enabled:
            self.dsu_server.start()
        else:
            self.dsu_server.stop()

    def apply_emulation_mode_all(self, mode: str) -> None:
        self.config.emulation_mode = mode
        self.config.save()
        with self._sessions_lock:
            sessions = list(self._sessions.values())
        for s in sessions:
            s.apply_emulation_mode(mode)

    def get_snapshots(self) -> list[ControllerSnapshot]:
        with self._sessions_lock:
            sessions = sorted(self._sessions.values(), key=lambda x: x.slot)
        return [s.get_snapshot() for s in sessions]

    def trigger_test_rumble(self, mac: str) -> None:
        with self._sessions_lock:
            sess = self._sessions.get(mac.upper())
        if sess and self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(sess.test_rumble(), self._loop)

    def trigger_set_led(self, mac: str, player_num: int) -> None:
        with self._sessions_lock:
            sess = self._sessions.get(mac.upper())
        if sess and self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(sess.set_player_led(player_num), self._loop)

    def trigger_gyro_calibration(self, mac: str) -> None:
        with self._sessions_lock:
            sess = self._sessions.get(mac.upper())
        if sess:
            sess.start_gyro_calibration()

    def trigger_disconnect(self, mac: str) -> None:
        with self._sessions_lock:
            sess = self._sessions.get(mac.upper())
        if sess and self._loop and self._loop.is_running():
            # Prevent immediate re-capture for 6 seconds after manual disconnect
            self._cooldown_until[mac.upper()] = time.monotonic() + 6.0
            asyncio.run_coroutine_threadsafe(sess.close(notify_manager=True), self._loop)

    def _allocate_slot(self) -> Optional[int]:
        used = {s.slot for s in self._sessions.values()}
        for slot in range(4):
            if slot not in used:
                return slot
        return None

    def _on_session_disconnected(self, session: Pro2ControllerSession) -> None:
        with self._sessions_lock:
            self._sessions.pop(session.mac, None)
            self._connecting_macs.discard(session.mac)

    def _run_event_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._async_main())
        except Exception as exc:
            logger.exception("BLE driver event loop crashed: %s", exc)
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _async_main(self) -> None:
        self._stop_event = asyncio.Event()
        self._local_mac = await get_local_bluetooth_mac()
        logger.info("Local Bluetooth adapter MAC: %s", self.local_mac_str)
        self._scanning = self.config.auto_scan_on_start

        async def _connect_device(device: BLEDevice, need_pair: bool) -> None:
            mac = device.address.upper()
            try:
                with self._sessions_lock:
                    slot = self._allocate_slot()
                    if slot is None:
                        logger.warning("Maximum 4 controllers reached; ignoring %s", mac)
                        return

                session = Pro2ControllerSession(
                    device=device,
                    slot=slot,
                    config=self.config,
                    dsu_server=self.dsu_server,
                    local_mac=self._local_mac,
                    need_pair=need_pair,
                    on_disconnect=self._on_session_disconnected,
                )
                await session.start()
                with self._sessions_lock:
                    self._sessions[mac] = session
            except Exception as exc:
                logger.error("Failed to connect to %s: %s", mac, exc)
                self._cooldown_until[mac] = time.monotonic() + 3.0
            finally:
                with self._sessions_lock:
                    self._connecting_macs.discard(mac)

        def _detection_callback(device: BLEDevice, adv: AdvertisementData) -> None:
            if not self._scanning or not self._running:
                return
            mac = device.address.upper()
            if time.monotonic() < self._cooldown_until.get(mac, 0.0):
                return

            mdata = adv.manufacturer_data.get(NINTENDO_MANUFACTURER_ID)
            if not mdata:
                return

            parsed = parse_nintendo_advertisement(mdata)
            if parsed is None or parsed.product_id != PRO_CONTROLLER_2_PID:
                return

            is_pairing = parsed.is_pairing_mode
            is_our_host = self._local_mac > 0 and parsed.reconnect_host_mac == self._local_mac
            is_other_host = (not is_pairing) and (not is_our_host)

            if is_other_host and not self.config.allow_other_host_devices:
                return

            with self._sessions_lock:
                if mac in self._sessions or mac in self._connecting_macs:
                    return
                if len(self._sessions) >= 4:
                    return
                self._connecting_macs.add(mac)

            mode_desc = (
                "配对模式 (Sync)"
                if is_pairing
                else ("已配对本机一键回连" if is_our_host else "接管已配对其他主机的手柄")
            )
            logger.info("Discovered Switch 2 Pro Controller %s [%s]", mac, mode_desc)
            asyncio.create_task(_connect_device(device, need_pair=is_pairing))

        try:
            async with BleakScanner(detection_callback=_detection_callback):
                logger.info("BLE Scanner started. Hold Sync button or press any button on paired Pro 2 controller.")
                await self._stop_event.wait()
        except Exception as exc:
            logger.error("BLE Scanner failed to start (check Windows Bluetooth is ON): %s", exc)
            await self._stop_event.wait()
        finally:
            # Gracefully close all active controller sessions
            with self._sessions_lock:
                sessions = list(self._sessions.values())
            for sess in sessions:
                await sess.close(notify_manager=False)
            with self._sessions_lock:
                self._sessions.clear()
                self._connecting_macs.clear()

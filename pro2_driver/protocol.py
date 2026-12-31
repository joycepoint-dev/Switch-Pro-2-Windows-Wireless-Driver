"""Switch 2 Pro Controller BLE GATT protocol constants, parsers, and encoders.

Based on community reverse-engineering of the Nintendo Switch 2 Bluetooth LE
proprietary GATT interface (VID 0x057E, PID 0x2069, Manufacturer ID 0x0553).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntFlag
from typing import Optional

# --- Nintendo BLE Identification ---
NINTENDO_MANUFACTURER_ID = 0x0553
NINTENDO_VENDOR_ID = 0x057E

PRO_CONTROLLER_2_PID = 0x2069
JOYCON_2_RIGHT_PID = 0x2066
JOYCON_2_LEFT_PID = 0x2067
NSO_GAMECUBE_PID = 0x2073

SUPPORTED_PIDS = {
    PRO_CONTROLLER_2_PID: "Switch 2 Pro Controller",
}

ALL_SWITCH2_PIDS = {
    PRO_CONTROLLER_2_PID: "Switch 2 Pro Controller",
    JOYCON_2_LEFT_PID: "Joy-Con 2 (L)",
    JOYCON_2_RIGHT_PID: "Joy-Con 2 (R)",
    NSO_GAMECUBE_PID: "NSO GameCube Controller",
}

# --- Proprietary BLE GATT UUIDs ---
NINTENDO_SERVICE_UUID = "ab7de9be-89fe-49ad-828f-118f09df7fd0"

# Common HID Input Report 0x05 (64 bytes: counter, buttons, sticks, battery, temp, accel, gyro)
INPUT_REPORT_05_UUID = "ab7de9be-89fe-49ad-828f-118f09df7fd2"
# Pro Controller 2 specific Input Report 0x09 (kept for reference / diagnostics)
INPUT_REPORT_09_PRO_UUID = "7492866c-ec3e-4619-8258-32755ffcc0f8"

# Output Reports & Command Channels
VIBRATION_WRITE_PRO_UUID = "cc483f51-9258-427d-a939-630c31f72b05"
VIBRATION_CMD_PRO_UUID = "3dacbc7e-6955-40b5-8eaf-6f9809e8b379"
COMMAND_WRITE_UUID = "649d4ac9-8eb7-4e6c-af44-1ea54fe5f005"
COMMAND_RESPONSE_UUID = "c765a961-d9d8-4d36-a20a-5315b111836a"

# --- Command IDs & Subcommands ---
CMD_FLASH_MEMORY = 0x02
SUBCMD_MEMORY_READ = 0x04

CMD_PLAYER_LEDS = 0x09
SUBCMD_LEDS_SET_PATTERN = 0x07
SUBCMD_LEDS_FLASH = 0x08

CMD_VIBRATION = 0x0A
SUBCMD_VIBRATION_PLAY_PRESET = 0x02

CMD_FEATURE_SELECT = 0x0C
SUBCMD_FEATURE_SET_MASK = 0x02
SUBCMD_FEATURE_ENABLE = 0x04
SUBCMD_FEATURE_DISABLE = 0x05

CMD_PAIRING = 0x15
SUBCMD_PAIR_EXCHANGE_ADDR = 0x01
SUBCMD_PAIR_CONFIRM_LTK = 0x02
SUBCMD_PAIR_FINALISE = 0x03
SUBCMD_PAIR_EXCHANGE_KEYS = 0x04

# --- Feature Flags (Command 0x0C) ---
FEATURE_BUTTONS = 0x01
FEATURE_STICKS = 0x02
FEATURE_IMU = 0x04
FEATURE_MOUSE = 0x10
FEATURE_RUMBLE = 0x20
FEATURE_MAGNETOMETER = 0x80

# --- Vibration Preset IDs (Command 0x0A / 0x02) ---
VIBRATION_PRESET_SILENCE = 0x00
VIBRATION_PRESET_LOW_BUZZ = 0x01
VIBRATION_PRESET_FIND_ALARM = 0x02
VIBRATION_PRESET_CONNECT_CLICK = 0x03
VIBRATION_PRESET_LOW_BATTERY = 0x04
VIBRATION_PRESET_STRONG_CLICK = 0x05
VIBRATION_PRESET_SHORT_BEEP = 0x06

# --- Internal SPI Flash Addresses ---
ADDR_CONTROLLER_INFO = 0x00013000
ADDR_FACTORY_STICK_L = 0x000130A8
ADDR_FACTORY_STICK_R = 0x000130E8
ADDR_USER_STICK_L = 0x001FC042
ADDR_USER_STICK_R = 0x001FC062

# --- Player LED Bitmasks ---
PLAYER_LED_PATTERNS = {
    1: 0x01,  # ●○○○
    2: 0x03,  # ●●○○
    3: 0x07,  # ●●●○
    4: 0x0F,  # ●●●●
    5: 0x09,  # ●○○●
    6: 0x05,  # ●○●○
    7: 0x0D,  # ●○●●
    8: 0x06,  # ○●●○
}

# --- IMU Scaling Constants (Input Report 0x05, ICM-42670-P defaults) ---
ACCEL_LSB_PER_G = 32767.0 / 8.0      # ±8G full-scale range (~4095.875 LSB/G)
GYRO_DPS_PER_LSB = 2000.0 / 32767.0  # ±2000 dps full-scale range


class Pro2Button(IntFlag):
    """Button bitfield in Switch 2 Common Input Report 0x05 (bytes 4..7 LE)."""

    NONE = 0
    # Byte 0 (bits 0..7)
    Y = 1 << 0
    X = 1 << 1
    B = 1 << 2
    A = 1 << 3
    SR_R = 1 << 4
    SL_R = 1 << 5
    R = 1 << 6
    ZR = 1 << 7
    # Byte 1 (bits 8..15)
    MINUS = 1 << 8
    PLUS = 1 << 9
    R_STICK = 1 << 10
    L_STICK = 1 << 11
    HOME = 1 << 12
    CAPTURE = 1 << 13
    C = 1 << 14
    # Byte 2 (bits 16..23)
    DOWN = 1 << 16
    UP = 1 << 17
    RIGHT = 1 << 18
    LEFT = 1 << 19
    SR_L = 1 << 20
    SL_L = 1 << 21
    L = 1 << 22
    ZL = 1 << 23
    # Byte 3 (bits 24..31)
    GR = 1 << 24
    GL = 1 << 25
    HEADSET = 1 << 28


def decode_u(data: bytes | bytearray) -> int:
    return int.from_bytes(data, byteorder="little", signed=False)


def decode_s(data: bytes | bytearray) -> int:
    return int.from_bytes(data, byteorder="little", signed=True)


def unpack_stick_12bit(data: bytes | bytearray) -> tuple[int, int]:
    """Unpack 3 bytes of packed 12-bit unsigned (x, y) stick coordinates."""
    if len(data) < 3:
        return (2048, 2048)
    raw = data[0] | (data[1] << 8) | (data[2] << 16)
    return (raw & 0xFFF, (raw >> 12) & 0xFFF)


def format_mac_from_int(mac_int: int) -> str:
    """Format a 48-bit integer MAC address as AA:BB:CC:DD:EE:FF."""
    b = mac_int.to_bytes(6, byteorder="big", signed=False)
    return ":".join(f"{x:02X}" for x in b)


@dataclass(frozen=True)
class Switch2Advertisement:
    """Parsed Nintendo Manufacturer Specific Data (AD Type 0xFF, key 0x0553)."""

    vendor_id: int
    product_id: int
    is_wake_adv: bool
    reconnect_host_mac: int  # 0 when in Sync/pairing mode

    @property
    def is_pairing_mode(self) -> bool:
        return self.reconnect_host_mac == 0

    @property
    def product_name(self) -> str:
        return ALL_SWITCH2_PIDS.get(self.product_id, f"Switch 2 Device (0x{self.product_id:04X})")


def parse_nintendo_advertisement(manufacturer_payload: bytes) -> Optional[Switch2Advertisement]:
    """Parse payload under Manufacturer ID 0x0553.

    Payload layout (after 2-byte manufacturer ID 0x0553 stripped by Bleak):
      [0..2]  : 01 00 03
      [3..4]  : Vendor ID LE (0x057E)
      [5..6]  : Product ID LE (0x2069 for Pro Controller 2)
      [7..8]  : 00 01
      [9]     : 0x81 for wake console adv, 0x00 otherwise
      [10..15]: Host BT address (reverse byte order / little-endian uint48)
    """
    if len(manufacturer_payload) < 16:
        return None
    if manufacturer_payload[0] != 0x01 or manufacturer_payload[1] != 0x00 or manufacturer_payload[2] != 0x03:
        return None
    vendor_id = decode_u(manufacturer_payload[3:5])
    if vendor_id != NINTENDO_VENDOR_ID:
        return None
    product_id = decode_u(manufacturer_payload[5:7])
    is_wake = manufacturer_payload[9] == 0x81
    reconnect_mac = decode_u(manufacturer_payload[10:16])
    return Switch2Advertisement(
        vendor_id=vendor_id,
        product_id=product_id,
        is_wake_adv=is_wake,
        reconnect_host_mac=reconnect_mac,
    )


@dataclass
class StickCalibration:
    """9-byte SPI flash calibration (center, +range, -range) for a 12-bit stick."""

    center_x: int = 2048
    center_y: int = 2048
    max_x: int = 1550
    max_y: int = 1550
    min_x: int = 1550
    min_y: int = 1550

    @classmethod
    def from_bytes(cls, data: bytes | bytearray) -> "StickCalibration":
        if len(data) < 9:
            return cls()
        if data[0] == 0xFF and data[1] == 0xFF and data[2] == 0xFF:
            return cls()
        cx, cy = unpack_stick_12bit(data[0:3])
        mx, my = unpack_stick_12bit(data[3:6])
        nx, ny = unpack_stick_12bit(data[6:9])
        # Sanity checks against uninitialized/corrupted flash
        if not (500 <= cx <= 3600 and 500 <= cy <= 3600):
            return cls()
        if mx < 400 or my < 400 or nx < 400 or ny < 400:
            return cls()
        return cls(center_x=cx, center_y=cy, max_x=mx, max_y=my, min_x=nx, min_y=ny)

    def normalize(
        self,
        raw_x: int,
        raw_y: int,
        deadzone: float = 0.06,
        outer_threshold: float = 0.96,
    ) -> tuple[float, float]:
        """Apply calibration, radial deadzone, outer scaling, and circular clamp to [-1.0, 1.0]."""
        dx = raw_x - self.center_x
        dy = raw_y - self.center_y

        nx = (dx / self.max_x) if dx >= 0 else (dx / self.min_x)
        ny = (dy / self.max_y) if dy >= 0 else (dy / self.min_y)

        # Radial deadzone with smooth rescaling so edge of deadzone starts cleanly at 0.0
        mag = math.hypot(nx, ny)
        dz = max(0.0, min(0.45, deadzone))
        outer = max(dz + 0.1, min(1.0, outer_threshold))

        if mag <= dz:
            return (0.0, 0.0)

        scaled_mag = (mag - dz) / (outer - dz)
        if scaled_mag > 1.0:
            scaled_mag = 1.0

        scale = scaled_mag / mag
        return (
            max(-1.0, min(1.0, nx * scale)),
            max(-1.0, min(1.0, ny * scale)),
        )


@dataclass
class ControllerFactoryInfo:
    """Factory data read from SPI flash 0x013000 (0x40 bytes)."""

    serial_number: str = "Unknown"
    vendor_id: int = NINTENDO_VENDOR_ID
    product_id: int = PRO_CONTROLLER_2_PID
    body_color: str = "#232323"
    button_color: str = "#A0A0A0"
    highlight_color: str = "#E6E6E6"
    grip_color: str = "#323232"

    @classmethod
    def from_bytes(cls, data: bytes | bytearray) -> "ControllerFactoryInfo":
        if len(data) < 37:
            return cls()
        serial_raw = bytes(data[2:18]).split(b"\x00", 1)[0]
        serial = serial_raw.decode("ascii", errors="ignore").strip() or "Unknown"
        vid = decode_u(data[18:20])
        pid = decode_u(data[20:22])
        return cls(
            serial_number=serial,
            vendor_id=vid,
            product_id=pid,
            body_color=f"#{data[25]:02X}{data[26]:02X}{data[27]:02X}",
            button_color=f"#{data[28]:02X}{data[29]:02X}{data[30]:02X}",
            highlight_color=f"#{data[31]:02X}{data[32]:02X}{data[33]:02X}",
            grip_color=f"#{data[34]:02X}{data[35]:02X}{data[36]:02X}",
        )


def estimate_battery_percent(voltage_mv: int) -> int:
    """Convert Switch 2 Pro Controller ADC battery voltage (mV) to percentage.

    Switch 2 Pro Controller reports an internal ADC voltage spanning roughly
    2589 mV (cutoff, 0%) to ~3687-3740 mV (full charge, 100%), rather than a
    standard 3.35V-4.20V raw cell scale. Curve calibrated from real Switch 2
    Pro hardware discharge measurements and matches the SPI flash table at
    0x1FB042.
    """
    if voltage_mv <= 0 or voltage_mv < 2400 or voltage_mv > 5000:
        return 0
    curve = [
        (3687, 100),
        (3650, 95),
        (3600, 87),
        (3550, 80),
        (3500, 72),
        (3450, 66),
        (3400, 55),
        (3350, 51),
        (3300, 45),
        (3250, 34),
        (3200, 22),
        (3150, 10),
        (3100, 5),
        (3000, 3),
        (2589, 0),
    ]
    if voltage_mv >= curve[0][0]:
        return 100
    if voltage_mv <= curve[-1][0]:
        return 0
    for i in range(len(curve) - 1):
        v_hi, p_hi = curve[i]
        v_lo, p_lo = curve[i + 1]
        if v_lo <= voltage_mv <= v_hi:
            t = (voltage_mv - v_lo) / (v_hi - v_lo)
            return int(round(p_lo + t * (p_hi - p_lo)))
    return 0


@dataclass
class ControllerInputReport:
    """Decoded Switch 2 Common Input Report 0x05."""

    counter: int
    buttons: Pro2Button
    left_stick_raw: tuple[int, int]
    right_stick_raw: tuple[int, int]
    left_stick: tuple[float, float]
    right_stick: tuple[float, float]
    battery_mv: int
    battery_percent: int
    charging_state: int  # 0x00 = discharging, 0x20 = full, other nonzero = charging
    temperature_c: float
    accel_raw: tuple[int, int, int]
    gyro_raw: tuple[int, int, int]
    accel_g: tuple[float, float, float]
    gyro_dps: tuple[float, float, float]
    headset_connected: bool

    @property
    def is_charging(self) -> bool:
        return self.charging_state != 0 and self.charging_state != 0x20

    @property
    def is_full_charged(self) -> bool:
        return self.charging_state == 0x20

    @classmethod
    def parse(
        cls,
        data: bytes | bytearray,
        left_cal: StickCalibration,
        right_cal: StickCalibration,
        deadzone: float = 0.06,
        outer_threshold: float = 0.96,
        gyro_bias: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> Optional["ControllerInputReport"]:
        """Parse a 60-64 byte Input Report 0x05 notification."""
        if len(data) < 60:
            return None

        counter = decode_u(data[0:4])
        buttons_int = decode_u(data[4:8])
        buttons = Pro2Button(buttons_int & 0xFFFFFFFF)

        ls_raw = unpack_stick_12bit(data[10:13])
        rs_raw = unpack_stick_12bit(data[13:16])
        ls_norm = left_cal.normalize(ls_raw[0], ls_raw[1], deadzone=deadzone, outer_threshold=outer_threshold)
        rs_norm = right_cal.normalize(rs_raw[0], rs_raw[1], deadzone=deadzone, outer_threshold=outer_threshold)

        battery_mv = decode_u(data[31:33])
        charging_state = data[33]
        battery_pct = 100 if charging_state == 0x20 else estimate_battery_percent(battery_mv)

        temp_raw = decode_s(data[46:48])
        temperature_c = 25.0 + (temp_raw / 126.9)

        ax_raw = decode_s(data[48:50])
        ay_raw = decode_s(data[50:52])
        az_raw = decode_s(data[52:54])

        gx_raw = decode_s(data[54:56])
        gy_raw = decode_s(data[56:58])
        gz_raw = decode_s(data[58:60])

        gx_cal = gx_raw - gyro_bias[0]
        gy_cal = gy_raw - gyro_bias[1]
        gz_cal = gz_raw - gyro_bias[2]

        accel_g = (
            ax_raw / ACCEL_LSB_PER_G,
            ay_raw / ACCEL_LSB_PER_G,
            az_raw / ACCEL_LSB_PER_G,
        )
        gyro_dps = (
            gx_cal * GYRO_DPS_PER_LSB,
            gy_cal * GYRO_DPS_PER_LSB,
            gz_cal * GYRO_DPS_PER_LSB,
        )

        return cls(
            counter=counter,
            buttons=buttons,
            left_stick_raw=ls_raw,
            right_stick_raw=rs_raw,
            left_stick=ls_norm,
            right_stick=rs_norm,
            battery_mv=battery_mv,
            battery_percent=battery_pct,
            charging_state=charging_state,
            temperature_c=temperature_c,
            accel_raw=(ax_raw, ay_raw, az_raw),
            gyro_raw=(gx_raw, gy_raw, gz_raw),
            accel_g=accel_g,
            gyro_dps=gyro_dps,
            headset_connected=bool(buttons & Pro2Button.HEADSET),
        )


def build_command_packet(command_id: int, subcommand_id: int, payload: bytes = b"") -> bytes:
    """Build a Switch 2 BLE command packet (8-byte header + payload).

    Header layout:
      [0] Command ID
      [1] 0x91 (Host -> Device)
      [2] 0x01 (Bluetooth transport)
      [3] Subcommand ID
      [4] 0x00
      [5] Payload length
      [6..7] 0x00 0x00
    """
    return (
        bytes([command_id & 0xFF, 0x91, 0x01, subcommand_id & 0xFF, 0x00, len(payload) & 0xFF, 0x00, 0x00])
        + payload
    )


def build_memory_read_payload(address: int, length: int) -> bytes:
    """Build payload for Command 0x02 / Subcommand 0x04 (SPI Flash Read)."""
    if not (1 <= length <= 0x4F):
        raise ValueError(f"Memory read length must be 1..0x4F, got {length}")
    return bytes([length, 0x7E, 0x00, 0x00]) + address.to_bytes(4, byteorder="little")


@dataclass
class VibrationData:
    """Single 5-byte Switch 2 HD Rumble LRA sample."""

    lf_freq: int = 0x0E1
    lf_en_tone: bool = False
    lf_amp: int = 0x000
    hf_freq: int = 0x1E1
    hf_en_tone: bool = False
    hf_amp: int = 0x000

    def to_bytes(self) -> bytes:
        val = 0
        val |= self.lf_freq & 0x1FF
        val |= (1 if self.lf_en_tone else 0) << 9
        val |= (self.lf_amp & 0x3FF) << 10
        val |= (self.hf_freq & 0x1FF) << 20
        val |= (1 if self.hf_en_tone else 0) << 29
        val |= (self.hf_amp & 0x3FF) << 30
        return val.to_bytes(5, byteorder="little")


def build_pro_vibration_packet(
    packet_id: int,
    left: VibrationData,
    right: Optional[VibrationData] = None,
) -> bytes:
    """Build Output Report 0x02 for Pro Controller 2 BLE (UUID cc483f51-...-2b05).

    Layout (33 bytes):
      [0]      : 0x00 (Bluetooth Report ID)
      [1..16]  : Left LRA (1 byte header 0x50 | id&0xF + 3x 5-byte samples)
      [17..32] : Right LRA (1 byte header 0x50 | id&0xF + 3x 5-byte samples)
    """
    if right is None:
        right = left
    header = bytes([0x50 | (packet_id & 0x0F)])
    silence = VibrationData().to_bytes()
    left_block = header + left.to_bytes() + silence + silence
    right_block = header + right.to_bytes() + silence + silence
    return b"\x00" + left_block + right_block


def xinput_rumble_to_vibration(
    large_motor: int,
    small_motor: int,
    strength: float = 1.0,
) -> tuple[VibrationData, VibrationData]:
    """Convert XInput/DS4 (0..255) large/small motor levels to Switch 2 Pro HD Rumble."""
    scale = max(0.0, min(1.5, strength))
    # Large motor -> low-frequency heavy rumble (primarily left grip + balanced right)
    # Small motor -> high-frequency sharp rumble (primarily right grip + balanced left)
    lf_amp = min(0x3FF, int((large_motor / 255.0) * 820.0 * scale))
    hf_amp = min(0x3FF, int((small_motor / 255.0) * 780.0 * scale))

    left_vib = VibrationData(
        lf_freq=0x090,
        lf_amp=lf_amp,
        hf_freq=0x1C0,
        hf_amp=int(hf_amp * 0.7),
    )
    right_vib = VibrationData(
        lf_freq=0x0A8,
        lf_amp=int(lf_amp * 0.7),
        hf_freq=0x1E8,
        hf_amp=hf_amp,
    )
    return left_vib, right_vib

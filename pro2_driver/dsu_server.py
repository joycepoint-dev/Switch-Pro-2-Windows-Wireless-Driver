"""Cemuhook DSU (UDP) Motion Server for Cemu, Ryujinx, Yuzu/Eden, Dolphin, etc.

Implements DSU protocol v1001 over UDP (default 127.0.0.1:26760), exposing
calibrated 6-axis gyro/accelerometer, buttons, and sticks for up to 4 slots.
"""

from __future__ import annotations

import logging
import random
import socket
import struct
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Optional

from .virtual_gamepad import MappedGamepadState

logger = logging.getLogger(__name__)

DSU_PROTOCOL_VERSION = 1001
MSG_VERSION = 0x100000
MSG_CONTROLLER_INFO = 0x100001
MSG_CONTROLLER_DATA = 0x100002

CLIENT_TIMEOUT_SEC = 5.0


@dataclass
class DsuSlotState:
    slot: int
    connected: bool = False
    mac_bytes: bytes = field(default_factory=lambda: b"\x00\x00\x00\x00\x00\x00")
    packet_counter: int = 0
    battery_status: int = 0x05  # 0x05 = Full
    state: MappedGamepadState = field(default_factory=MappedGamepadState)
    accel_g: tuple[float, float, float] = (0.0, 0.0, 0.0)
    gyro_dps: tuple[float, float, float] = (0.0, 0.0, 0.0)
    timestamp_us: int = 0


def finalize_dsu_packet(buf: bytearray) -> bytes:
    """Fill payload length and IEEE CRC32 fields in a DSU server packet."""
    payload_len = len(buf) - 16
    struct.pack_into("<H", buf, 6, payload_len)
    struct.pack_into("<I", buf, 8, 0)
    crc = zlib.crc32(buf) & 0xFFFFFFFF
    struct.pack_into("<I", buf, 8, crc)
    return bytes(buf)


def build_dsu_header(server_id: int, msg_type: int) -> bytearray:
    buf = bytearray(20)
    buf[0:4] = b"DSUS"
    struct.pack_into("<HHIII", buf, 4, DSU_PROTOCOL_VERSION, 0, 0, server_id, msg_type)
    return buf


def _append_slot_header(buf: bytearray, slot_state: DsuSlotState) -> None:
    buf.append(slot_state.slot & 0xFF)
    buf.append(2 if slot_state.connected else 0)  # state: 2=Connected, 0=Disconnected
    buf.append(2 if slot_state.connected else 0)  # model: 2=Full Gyro (DS4-like)
    buf.append(2 if slot_state.connected else 0)  # connection: 2=Bluetooth
    mac = slot_state.mac_bytes if len(slot_state.mac_bytes) == 6 else b"\x00\x00\x00\x00\x00\x10"
    buf.extend(mac)
    buf.append(slot_state.battery_status if slot_state.connected else 0)


def build_version_packet(server_id: int) -> bytes:
    buf = build_dsu_header(server_id, MSG_VERSION)
    buf.extend(struct.pack("<H", DSU_PROTOCOL_VERSION))
    return finalize_dsu_packet(buf)


def build_info_packet(server_id: int, slot_state: DsuSlotState) -> bytes:
    buf = build_dsu_header(server_id, MSG_CONTROLLER_INFO)
    _append_slot_header(buf, slot_state)
    buf.append(0)
    return finalize_dsu_packet(buf)


def build_data_packet(server_id: int, slot_state: DsuSlotState) -> bytes:
    s = slot_state.state
    buf = build_dsu_header(server_id, MSG_CONTROLLER_DATA)
    _append_slot_header(buf, slot_state)
    buf.append(1 if slot_state.connected else 0)
    buf.extend(struct.pack("<I", slot_state.packet_counter & 0xFFFFFFFF))

    b1 = 0
    if s.left:
        b1 |= 0x80
    if s.down:
        b1 |= 0x40
    if s.right:
        b1 |= 0x20
    if s.up:
        b1 |= 0x10
    if s.plus:
        b1 |= 0x08
    if s.r_stick:
        b1 |= 0x04
    if s.l_stick:
        b1 |= 0x02
    if s.minus:
        b1 |= 0x01

    b2 = 0
    if s.x:
        b2 |= 0x80  # Square
    if s.a:
        b2 |= 0x40  # Cross
    if s.b:
        b2 |= 0x20  # Circle
    if s.y:
        b2 |= 0x10  # Triangle
    if s.r:
        b2 |= 0x08
    if s.l:
        b2 |= 0x04
    if s.zr:
        b2 |= 0x02
    if s.zl:
        b2 |= 0x01

    buf.append(b1)
    buf.append(b2)
    buf.append(1 if s.guide else 0)
    buf.append(1 if s.ds4_touchpad else 0)

    def _axis_u8(v: float) -> int:
        return max(0, min(255, int(round(v * 127.5 + 128.0))))

    buf.append(_axis_u8(s.lx))
    buf.append(_axis_u8(s.ly))
    buf.append(_axis_u8(s.rx))
    buf.append(_axis_u8(s.ry))

    # Analog button pressures (12 bytes)
    buf.extend(
        bytes(
            [
                255 if s.left else 0,
                255 if s.down else 0,
                255 if s.right else 0,
                255 if s.up else 0,
                255 if s.x else 0,
                255 if s.a else 0,
                255 if s.b else 0,
                255 if s.y else 0,
                255 if s.r else 0,
                255 if s.l else 0,
                255 if s.zr else 0,
                255 if s.zl else 0,
            ]
        )
    )

    # Touch data (2 fingers x 6 bytes = 12 bytes, unused)
    buf.extend(b"\x00" * 12)

    # Motion timestamp (u64 us) + accel (3x f32 G) + gyro (3x f32 deg/s: pitch, yaw, roll)
    ts = slot_state.timestamp_us or int(time.monotonic() * 1_000_000)
    ax, ay, az = slot_state.accel_g
    gx, gy, gz = slot_state.gyro_dps
    # Cemuhook convention: Pitch (X), Yaw (Z), Roll (-Y)
    buf.extend(struct.pack("<Qffffff", ts, ax, az, -ay, gx, gz, -gy))

    return finalize_dsu_packet(buf)


def _battery_percent_to_dsu(percent: int, is_charging: bool) -> int:
    if is_charging:
        return 0xEE
    if percent >= 85:
        return 0x05
    if percent >= 60:
        return 0x04
    if percent >= 35:
        return 0x03
    if percent >= 15:
        return 0x02
    return 0x01


class DsuServer:
    """Background UDP server speaking the Cemuhook DSU protocol."""

    def __init__(self, host: str = "127.0.0.1", port: int = 26760) -> None:
        self.host = host
        self.port = port
        self.server_id = random.randint(1, 0x7FFFFFFF)
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()
        self._slots = [DsuSlotState(slot=i) for i in range(4)]
        # Map client_addr -> (expiry_monotonic, subscribed_slots_set)
        self._clients: dict[tuple[str, int], tuple[float, set[int]]] = {}

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> bool:
        if self._running:
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.port))
            sock.settimeout(0.25)
            self._sock = sock
            self._running = True
            self._thread = threading.Thread(target=self._recv_loop, name="DSUServer", daemon=True)
            self._thread.start()
            logger.info("DSU motion server listening on %s:%d", self.host, self.port)
            return True
        except Exception as exc:
            logger.warning("Failed to start DSU server on %s:%d: %s", self.host, self.port, exc)
            self._sock = None
            self._running = False
            return False

    def stop(self) -> None:
        self._running = False
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def set_slot_disconnected(self, slot: int) -> None:
        if not (0 <= slot < 4):
            return
        with self._lock:
            self._slots[slot].connected = False

    def update_slot(
        self,
        slot: int,
        mac_str: str,
        mapped_state: MappedGamepadState,
        accel_g: tuple[float, float, float],
        gyro_dps: tuple[float, float, float],
    ) -> None:
        if not (0 <= slot < 4):
            return
        try:
            mac_bytes = bytes(int(x, 16) for x in mac_str.split(":"))
            if len(mac_bytes) != 6:
                mac_bytes = bytes([0, 0, 0, 0, 0, 0x10 + slot])
        except Exception:
            mac_bytes = bytes([0, 0, 0, 0, 0, 0x10 + slot])

        now = time.monotonic()
        with self._lock:
            st = self._slots[slot]
            st.connected = True
            st.mac_bytes = mac_bytes
            st.state = mapped_state
            st.accel_g = accel_g
            st.gyro_dps = gyro_dps
            st.battery_status = _battery_percent_to_dsu(mapped_state.battery_percent, mapped_state.is_charging)
            st.timestamp_us = int(now * 1_000_000)
            st.packet_counter = (st.packet_counter + 1) & 0xFFFFFFFF

            if not self._running or self._sock is None or not self._clients:
                return

            pkt = build_data_packet(self.server_id, st)
            expired = []
            for addr, (expiry, sub_slots) in self._clients.items():
                if expiry < now:
                    expired.append(addr)
                    continue
                if slot in sub_slots:
                    try:
                        self._sock.sendto(pkt, addr)
                    except OSError:
                        pass
            for addr in expired:
                self._clients.pop(addr, None)

    def _recv_loop(self) -> None:
        while self._running and self._sock is not None:
            try:
                data, addr = self._sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break

            if len(data) < 20 or data[0:4] != b"DSUC":
                continue

            msg_type = struct.unpack_from("<I", data, 16)[0]
            if msg_type == MSG_VERSION:
                self._send_safe(build_version_packet(self.server_id), addr)
            elif msg_type == MSG_CONTROLLER_INFO and len(data) >= 24:
                count = struct.unpack_from("<I", data, 20)[0]
                count = min(count, 4, len(data) - 24)
                with self._lock:
                    for i in range(count):
                        slot = data[24 + i]
                        if 0 <= slot < 4:
                            self._send_safe(build_info_packet(self.server_id, self._slots[slot]), addr)
            elif msg_type == MSG_CONTROLLER_DATA and len(data) >= 28:
                flags = data[20]
                slot_id = data[21]
                now = time.monotonic()
                with self._lock:
                    if flags == 0:
                        slots = {0, 1, 2, 3}
                    elif flags & 0x01:
                        slots = {slot_id} if 0 <= slot_id < 4 else set()
                    else:
                        slots = {0, 1, 2, 3}
                    self._clients[addr] = (now + CLIENT_TIMEOUT_SEC, slots)
                    for s in slots:
                        if self._slots[s].connected:
                            self._send_safe(build_data_packet(self.server_id, self._slots[s]), addr)

    def _send_safe(self, payload: bytes, addr: tuple[str, int]) -> None:
        if self._sock is not None:
            try:
                self._sock.sendto(payload, addr)
            except OSError:
                pass

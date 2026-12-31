"""Unit and integration tests for Switch Pro 2 Wireless Driver."""

from __future__ import annotations

import struct
import time
import zlib

import pytest

from pro2_driver.ble_driver import check_environment
from pro2_driver.config import DriverConfig
from pro2_driver.dsu_server import (
    DSU_PROTOCOL_VERSION,
    MSG_CONTROLLER_DATA,
    MSG_VERSION,
    DsuServer,
    DsuSlotState,
    build_data_packet,
    build_version_packet,
)
from pro2_driver.protocol import (
    ADDR_FACTORY_STICK_L,
    CMD_PLAYER_LEDS,
    NINTENDO_VENDOR_ID,
    PRO_CONTROLLER_2_PID,
    SUBCMD_LEDS_SET_PATTERN,
    ControllerFactoryInfo,
    ControllerInputReport,
    Pro2Button,
    StickCalibration,
    VibrationData,
    build_command_packet,
    build_memory_read_payload,
    build_pro_vibration_packet,
    estimate_battery_percent,
    parse_nintendo_advertisement,
    unpack_stick_12bit,
    xinput_rumble_to_vibration,
)
from pro2_driver.virtual_gamepad import VirtualGamepad, map_input_report


def _pack_stick_12bit(x: int, y: int) -> bytes:
    val = (x & 0xFFF) | ((y & 0xFFF) << 12)
    return val.to_bytes(3, byteorder="little")


def test_parse_nintendo_advertisement_pairing_and_reconnect():
    # Standard pairing advertisement payload (after 0x0553 manufacturer ID)
    pair_payload = bytes.fromhex("01 00 03 7e 05 69 20 00 01 00 00 00 00 00 00 00 0f 00 00 00 00 00 00 00")
    adv = parse_nintendo_advertisement(pair_payload)
    assert adv is not None
    assert adv.vendor_id == NINTENDO_VENDOR_ID
    assert adv.product_id == PRO_CONTROLLER_2_PID
    assert adv.is_pairing_mode is True
    assert adv.is_wake_adv is False
    assert adv.reconnect_host_mac == 0

    # Wake advertisement payload with target host MAC
    wake_payload = bytes.fromhex("01 00 03 7e 05 69 20 00 01 81 5f 11 85 eb f1 48 0f 00 00 00 00 00 00 00")
    adv_wake = parse_nintendo_advertisement(wake_payload)
    assert adv_wake is not None
    assert adv_wake.is_pairing_mode is False
    assert adv_wake.is_wake_adv is True
    assert adv_wake.reconnect_host_mac == int.from_bytes(bytes.fromhex("5f1185ebf148"), "little")


def test_unpack_stick_and_calibration():
    packed = _pack_stick_12bit(2048, 2048) + _pack_stick_12bit(1500, 1500) + _pack_stick_12bit(1500, 1500)
    cal = StickCalibration.from_bytes(packed)
    assert (cal.center_x, cal.center_y) == (2048, 2048)
    assert (cal.max_x, cal.max_y) == (1500, 1500)

    # Inside deadzone -> (0, 0)
    assert cal.normalize(2060, 2040, deadzone=0.06) == (0.0, 0.0)
    # Full right deflection -> (+1.0, 0.0)
    nx, ny = cal.normalize(2048 + 1500, 2048, deadzone=0.06)
    assert nx == pytest.approx(1.0, abs=1e-3)
    assert ny == pytest.approx(0.0, abs=1e-3)
    # Full down deflection -> (0.0, -1.0)
    nx, ny = cal.normalize(2048, 2048 - 1500, deadzone=0.06)
    assert nx == pytest.approx(0.0, abs=1e-3)
    assert ny == pytest.approx(-1.0, abs=1e-3)


def test_parse_input_report_05_and_button_mapping():
    raw = bytearray(64)
    struct.pack_into("<I", raw, 0, 42)  # counter
    btns = int(Pro2Button.B | Pro2Button.GL | Pro2Button.ZR | Pro2Button.UP | Pro2Button.HEADSET)
    struct.pack_into("<I", raw, 4, btns)
    raw[10:13] = _pack_stick_12bit(2048 + 1500, 2048)  # left stick right
    raw[13:16] = _pack_stick_12bit(2048, 2048)         # right stick center
    struct.pack_into("<H", raw, 31, 3715)              # 3715 mV (full on Switch 2 Pro ADC)
    raw[33] = 0x34                                     # charging
    struct.pack_into("<h", raw, 46, 635)               # ~30.0 C
    struct.pack_into("<hhh", raw, 48, 0, 0, 4096)      # +1G on Z
    struct.pack_into("<hhh", raw, 54, 1638, -1638, 0)  # ~+100/-100 dps

    cal = StickCalibration(center_x=2048, center_y=2048, max_x=1500, max_y=1500, min_x=1500, min_y=1500)
    rep = ControllerInputReport.parse(raw, cal, cal, deadzone=0.05)
    assert rep is not None
    assert rep.counter == 42
    assert rep.battery_mv == 3715
    assert rep.battery_percent == 100
    assert rep.is_charging is True
    assert rep.headset_connected is True
    assert rep.left_stick[0] == pytest.approx(1.0, abs=1e-2)
    assert rep.accel_g[2] == pytest.approx(1.0, abs=1e-2)
    assert rep.gyro_dps[0] == pytest.approx(100.0, abs=0.5)

    # Xbox physical layout: Switch B (bottom) -> Xbox A, GL -> L_STICK
    cfg = DriverConfig(abxy_layout="xbox", gl_mapping="L_STICK")
    mapped, actions = map_input_report(rep, cfg, {})
    assert mapped.a is True
    assert mapped.b is False
    assert mapped.l_stick is True
    assert mapped.zr is True
    assert mapped.up is True
    assert actions == []

    # Switch label layout: Switch B -> Xbox B
    cfg_sw = DriverConfig(abxy_layout="switch", gl_mapping="None")
    mapped_sw, _ = map_input_report(rep, cfg_sw, {})
    assert mapped_sw.b is True
    assert mapped_sw.a is False
    assert mapped_sw.l_stick is False


def test_switch2_pro_battery_curve():
    assert estimate_battery_percent(3740) == 100
    assert estimate_battery_percent(3712) == 100
    assert estimate_battery_percent(3687) == 100
    assert estimate_battery_percent(3650) == 95
    assert estimate_battery_percent(3400) == 55
    assert estimate_battery_percent(3250) == 34
    assert estimate_battery_percent(3100) == 5
    assert estimate_battery_percent(2589) == 0
    assert estimate_battery_percent(0) == 0


def test_command_and_vibration_encoding():
    pkt = build_command_packet(CMD_PLAYER_LEDS, SUBCMD_LEDS_SET_PATTERN, bytes([0x01]) + b"\x00" * 7)
    assert pkt == bytes.fromhex("09 91 01 07 00 08 00 00 01 00 00 00 00 00 00 00")

    mem_payload = build_memory_read_payload(ADDR_FACTORY_STICK_L, 0x0B)
    assert mem_payload == bytes.fromhex("0b 7e 00 00 a8 30 01 00")

    lv, rv = xinput_rumble_to_vibration(255, 128, strength=1.0)
    vib_pkt = build_pro_vibration_packet(3, lv, rv)
    assert len(vib_pkt) == 33
    assert vib_pkt[0] == 0x00
    assert vib_pkt[1] == 0x53
    assert vib_pkt[17] == 0x53


def test_factory_info_parser():
    buf = bytearray(0x40)
    buf[2:16] = b"HEJ71001121247"
    struct.pack_into("<HH", buf, 18, 0x057E, 0x2069)
    buf[25:28] = bytes([0x23, 0x23, 0x23])
    info = ControllerFactoryInfo.from_bytes(buf)
    assert info.serial_number == "HEJ71001121247"
    assert info.vendor_id == 0x057E
    assert info.product_id == 0x2069
    assert info.body_color == "#232323"


def test_dsu_packet_crc_and_server_lifecycle():
    vpkt = build_version_packet(12345)
    assert vpkt[0:4] == b"DSUS"
    ver, plen, crc, sid, mtype = struct.unpack_from("<HHIII", vpkt, 4)
    assert ver == DSU_PROTOCOL_VERSION
    assert mtype == MSG_VERSION
    # Verify CRC32 matches IEEE CRC32 with CRC field zeroed
    check_buf = bytearray(vpkt)
    struct.pack_into("<I", check_buf, 8, 0)
    assert crc == (zlib.crc32(check_buf) & 0xFFFFFFFF)

    slot_st = DsuSlotState(slot=0, connected=True, accel_g=(0.0, 0.0, 1.0), gyro_dps=(12.5, -3.0, 4.0))
    dpkt = build_data_packet(12345, slot_st)
    assert struct.unpack_from("<I", dpkt, 16)[0] == MSG_CONTROLLER_DATA
    assert len(dpkt) == 100

    srv = DsuServer(host="127.0.0.1", port=0)
    assert srv.start() is True
    srv.stop()


def test_windows_environment_and_virtual_gamepad():
    env = check_environment()
    assert env.vigembus_available is True
    assert env.bluetooth_available is True

    vg_pad = VirtualGamepad(mode="xbox360")
    try:
        vg_pad.set_mode("ds4")
        time.sleep(0.05)
        vg_pad.set_mode("xbox360")
    finally:
        vg_pad.close()

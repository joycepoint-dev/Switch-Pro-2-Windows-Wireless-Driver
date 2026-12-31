"""ViGEmBus DualShock 4 Extended Report (with native 6-axis gyro/accel & touchpad)."""

from __future__ import annotations

from ctypes import Structure, Union, c_short, c_ubyte, c_ushort
from enum import IntEnum, IntFlag

c_byte = c_ubyte


class DS4Buttons(IntFlag):
    SQUARE = 1 << 4
    CROSS = 1 << 5
    CIRCLE = 1 << 6
    TRIANGLE = 1 << 7
    SHOULDER_LEFT = 1 << 8
    SHOULDER_RIGHT = 1 << 9
    TRIGGER_LEFT = 1 << 10
    TRIGGER_RIGHT = 1 << 11
    SHARE = 1 << 12
    OPTIONS = 1 << 13
    THUMB_LEFT = 1 << 14
    THUMB_RIGHT = 1 << 15


class DS4SpecialButtons(IntFlag):
    PS = 1 << 0
    TOUCHPAD = 1 << 1


class DS4Dpad(IntEnum):
    NORTH = 0x0
    NORTHEAST = 0x1
    EAST = 0x2
    SOUTHEAST = 0x3
    SOUTH = 0x4
    SOUTHWEST = 0x5
    WEST = 0x6
    NORTHWEST = 0x7
    NONE = 0x8


def compute_ds4_dpad(up: bool, down: bool, left: bool, right: bool) -> DS4Dpad:
    if up and right:
        return DS4Dpad.NORTHEAST
    if down and right:
        return DS4Dpad.SOUTHEAST
    if down and left:
        return DS4Dpad.SOUTHWEST
    if up and left:
        return DS4Dpad.NORTHWEST
    if up:
        return DS4Dpad.NORTH
    if down:
        return DS4Dpad.SOUTH
    if left:
        return DS4Dpad.WEST
    if right:
        return DS4Dpad.EAST
    return DS4Dpad.NONE


class DS4_TOUCH(Structure):
    _pack_ = 1
    _fields_ = [
        ("bPacketCounter", c_byte),
        ("bIsUpTrackingNum1", c_byte),
        ("bTouchData1", c_byte * 3),
        ("bIsUpTrackingNum2", c_byte),
        ("bTouchData2", c_byte * 3),
    ]


class DS4_SUB_REPORT_EX(Structure):
    _pack_ = 1
    _fields_ = [
        ("bThumbLX", c_byte),
        ("bThumbLY", c_byte),
        ("bThumbRX", c_byte),
        ("bThumbRY", c_byte),
        ("wButtons", c_ushort),
        ("bSpecial", c_byte),
        ("bTriggerL", c_byte),
        ("bTriggerR", c_byte),
        ("wTimestamp", c_ushort),
        ("bBatteryLvl", c_byte),
        ("wGyroX", c_short),
        ("wGyroY", c_short),
        ("wGyroZ", c_short),
        ("wAccelX", c_short),
        ("wAccelY", c_short),
        ("wAccelZ", c_short),
        ("_bUnknown1", c_byte * 5),
        ("bBatteryLvlSpecial", c_byte),
        ("_bUnknown2", c_byte * 2),
        ("bTouchPacketsN", c_byte),
        ("sCurrentTouch", DS4_TOUCH),
        ("sPreviousTouch", DS4_TOUCH * 2),
        ("_padding", c_byte * 3),
    ]


class DS4_REPORT_EX(Union):
    _fields_ = [
        ("Report", DS4_SUB_REPORT_EX),
        ("ReportBuffer", c_ubyte * 63),
    ]

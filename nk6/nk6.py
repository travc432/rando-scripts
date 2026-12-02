#!/usr/bin/env python3
"""
nk6.py - local control for the Atomic Voyage NK6 hub ("AV - DialHub").

The NK6's controller enumerates as USB VID 1209 / PID C550 ("DialHub") and
exposes a USB CDC serial port. The vendor web app (keyboard.atomicvoyage.com)
talks to it with Web Serial at 921600 8N1 using a small binary protocol,
re-implemented here so you don't need the browser.

Frame format (both directions):
    AA <cmd> <len> <payload...> EE <sum>
    len = total frame length - 1
    sum = (sum of every byte before it) & 0xFF
Set-commands reply with the same <cmd> and 0x77 ('w') meaning OK.

Requires: pip install pyserial
Close the web app (or any other program holding the port) before using this.
"""

import argparse
import sys
import time

import serial
from serial.tools import list_ports

VID, PID = 0x1209, 0xC550
BAUD = 921600
OK = 0x77

DEVICE_TYPES = {1: "AV - Keyboard III", 2: "MX2KEY", 3: "EM-PAD", 4: "EM-PAD II",
                11: "EM-OKHUB", 12: "EM-TouchFish II", 13: "EM-MIX8KEY", 14: "AV - DialHub"}
VERSION_PREFIX = {102: "TF3", 115: "GK2"}

# Physical controls on the NK6/DialHub, by the key numbers the firmware uses.
KEYS = {"button1": 1, "button2": 2, "button3": 3,
        "dial-press": 19, "dial-left": 22, "dial-right": 23}

# Lighting effects (command 0x17). 1-16 are fixed-colour presets.
EFFECTS = {
    "red": 1, "orange": 2, "yellow": 3, "green": 4, "blue": 5, "cyan": 6, "purple": 7, "white": 8,
    "red-breathe": 9, "orange-breathe": 10, "yellow-breathe": 11, "green-breathe": 12,
    "blue-breathe": 13, "cyan-breathe": 14, "purple-breathe": 15, "white-breathe": 16,
    "flow": 17, "rainbow": 18, "press": 19, "off": 20, "random": 23,
}
EFFECT_NAMES = {v: k for k, v in EFFECTS.items()}
EFFECT_NAMES.update({21: "custom-solid", 22: "custom-breathe"})

# "Common function" actions assignable to a key (command 0x13).
FUNCTIONS = {
    "vol-up": 1, "vol-down": 2, "bright-up": 3, "bright-down": 4, "music-app": 5,
    "prev-track": 6, "next-track": 7, "play-pause": 8, "task-manager": 9, "mute": 10,
    "browser": 11, "calculator": 12, "mail": 13, "forward": 14, "back": 15, "refresh": 16,
    "lock": 17, "screenshot": 18, "search": 19, "favorites": 20, "file-manager": 21,
    "copy": 22, "select-all": 24, "cut": 25, "paste": 26, "save": 28, "undo": 29,
}
FUNCTION_NAMES = {v: k for k, v in FUNCTIONS.items()}

# Factory defaults the web app restores for the DialHub.
DEFAULT_KEYMAP = {"button1": "prev-track", "button2": "play-pause", "button3": "next-track",
                  "dial-press": "mute", "dial-left": "vol-down", "dial-right": "vol-up"}

# HID usage codes for standard-key mapping (command 0x12).
HID = {**{chr(c): 4 + i for i, c in enumerate(range(ord("a"), ord("z") + 1))},
       **{str(d): 30 + (d - 1) for d in range(1, 10)}, "0": 39,
       "enter": 40, "esc": 41, "backspace": 42, "tab": 43, "space": 44, "-": 45, "=": 46,
       "[": 47, "]": 48, "\\": 49, ";": 51, "'": 52, "`": 53, ",": 54, ".": 55, "/": 56,
       "capslock": 57, **{f"f{n}": 57 + n for n in range(1, 13)}, "printscreen": 70,
       "scrolllock": 71, "pause": 72, "insert": 73, "home": 74, "pageup": 75, "delete": 76,
       "end": 77, "pagedown": 78, "right": 79, "left": 80, "down": 81, "up": 82, "menu": 101}
MODIFIERS = {"ctrl": 0, "shift": 1, "alt": 2, "win": 3, "gui": 3,
             "rctrl": 4, "rshift": 5, "ralt": 6, "rwin": 7}


def checksum(frame):
    return sum(frame[:-1]) & 0xFF


def build(cmd, *payload):
    frame = [0xAA, cmd, 0, *payload, 0xEE, 0]
    frame[2] = len(frame) - 1
    frame[-1] = checksum(frame)
    return bytes(frame)


def find_port():
    for p in list_ports.comports():
        if p.vid == VID and p.pid == PID:
            return p.device
    return None


class NK6:
    def __init__(self, port=None, verbose=False):
        port = port or find_port()
        if not port:
            sys.exit("NK6 not found (looking for USB 1209:C550). Is it plugged in?")
        self.verbose = verbose
        try:
            self.ser = serial.Serial(port, BAUD, timeout=0.1)
        except serial.SerialException as e:
            sys.exit(f"Could not open {port}: {e}\n(Close the web app / other serial tools first.)")
        self.ser.reset_input_buffer()

    def close(self):
        self.ser.close()

    def _read_frame(self, timeout=1.0):
        """Read one AA ... EE <sum> frame."""
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while time.monotonic() < deadline:
            b = self.ser.read(1)
            if not b:
                continue
            if not buf and b[0] != 0xAA:
                continue
            buf += b
            # The length byte isn't always right (e.g. the 0x08 reply), so a
            # frame ends at the first "EE <valid checksum>" trailer instead.
            if len(buf) >= 5 and buf[-2] == 0xEE and buf[-1] == checksum(buf):
                if self.verbose:
                    print("<<", buf.hex(" "), file=sys.stderr)
                return bytes(buf)
            if len(buf) > 255:
                buf.clear()
        if buf:
            print(f"warning: incomplete frame {buf.hex(' ')}", file=sys.stderr)
        return None

    def request(self, cmd, *payload, timeout=1.0):
        frame = build(cmd, *payload)
        if self.verbose:
            print(">>", frame.hex(" "), file=sys.stderr)
        self.ser.write(frame)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            resp = self._read_frame(deadline - time.monotonic())
            if resp is None:
                break
            if resp[1] == cmd:
                return resp
        return None

    def set_cmd(self, cmd, *payload, ok_index=3):
        resp = self.request(cmd, *payload)
        if resp is None:
            raise RuntimeError(f"no reply to command 0x{cmd:02X}")
        if resp[ok_index] != OK:
            raise RuntimeError(f"device rejected command 0x{cmd:02X}: {resp.hex(' ')}")
        return resp

    # ---- queries -------------------------------------------------------
    def device_type(self):
        r = self.request(0x01)
        if not r:
            return None
        n = r[3] - 101
        return n, DEVICE_TYPES.get(n, f"unknown ({n})")

    def firmware(self):
        r = self.request(0x09)
        if not r:
            return None
        prefix = VERSION_PREFIX.get(r[3], str(r[3]))
        return f"{prefix}_v{r[4]}.{r[5]:02d}{r[6]:02d}.{r[7]:02d}"

    def light_effect(self):
        r = self.request(0x07)
        return r[3] if r else None

    def brightness_speed(self):
        r = self.request(0x08)
        return (r[3], r[4]) if r else None

    def key_function(self, key, layer=1):
        """Return the 'common function' assigned to a key, or None."""
        r = self.request(0x03, layer, key)
        return r[5] if r else None

    # ---- setters -------------------------------------------------------
    def set_effect(self, effect):
        self.set_cmd(0x17, effect)

    def set_rgb(self, r, g, b, breathe=False):
        self.set_cmd(0x1C if breathe else 0x1B, r, g, b)

    def set_brightness_speed(self, brightness, speed):
        self.set_cmd(0x18, brightness, speed)

    def set_key_function(self, key, func, layer=1):
        self.set_cmd(0x13, layer, key, func, ok_index=5)

    def set_key_combo(self, key, keys, layer=1):
        """Map a control to a key combo, e.g. ['ctrl', 'shift', 'esc']."""
        mods, codes = 0, []
        for k in keys:
            k = k.lower()
            if k in MODIFIERS:
                mods |= 1 << MODIFIERS[k]
            elif k in HID:
                codes.append(HID[k])
            else:
                raise ValueError(f"unknown key name: {k}")
        if len(codes) > 6:
            raise ValueError("at most 6 non-modifier keys")
        report = [mods, 0] + codes + [0] * (6 - len(codes))
        self.set_cmd(0x12, layer, key, *report, ok_index=5)

    def set_key_text(self, key, text, layer=1):
        """Make a control type a short ASCII string."""
        data = text.encode("ascii")
        self.set_cmd(0x14, layer, key, *data, ok_index=5)


def parse_color(s):
    s = s.strip().lstrip("#")
    if "," in s:
        parts = [int(x) for x in s.split(",")]
    elif len(s) == 6:
        parts = [int(s[i:i + 2], 16) for i in (0, 2, 4)]
    else:
        raise argparse.ArgumentTypeError("use #RRGGBB or R,G,B")
    if len(parts) != 3 or not all(0 <= p <= 255 for p in parts):
        raise argparse.ArgumentTypeError("colour components must be 0-255")
    return parts


def pct(s):
    v = int(s)
    if not 0 <= v <= 100:
        raise argparse.ArgumentTypeError("must be 0-100")
    return v


def key_arg(s):
    if s in KEYS:
        return KEYS[s]
    raise argparse.ArgumentTypeError(f"key must be one of: {', '.join(KEYS)}")


def main():
    ap = argparse.ArgumentParser(description="Control an Atomic Voyage NK6 / DialHub over USB serial.")
    ap.add_argument("--port", help="serial port (default: auto-detect 1209:C550)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print raw frames")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ports", help="list serial ports")
    sub.add_parser("info", help="show device type, firmware, lighting and key mappings")

    p = sub.add_parser("color", help="set a custom colour")
    p.add_argument("color", type=parse_color, help="#RRGGBB or R,G,B")
    p.add_argument("--breathe", action="store_true", help="breathing instead of solid")

    p = sub.add_parser("effect", help="set a lighting effect")
    p.add_argument("effect", choices=list(EFFECTS))

    p = sub.add_parser("brightness", help="set brightness (and optionally speed), 0-100")
    p.add_argument("brightness", type=pct)
    p.add_argument("--speed", type=pct, help="effect speed 0-100 (default: keep current)")

    p = sub.add_parser("speed", help="set effect speed 0-100")
    p.add_argument("speed", type=pct)

    p = sub.add_parser("map", help="assign a media/system function to a control")
    p.add_argument("key", type=key_arg, help=", ".join(KEYS))
    p.add_argument("function", choices=list(FUNCTIONS))

    p = sub.add_parser("combo", help="assign a key combo to a control, e.g. ctrl shift esc")
    p.add_argument("key", type=key_arg, help=", ".join(KEYS))
    p.add_argument("keys", nargs="+")

    p = sub.add_parser("text", help="make a control type a string")
    p.add_argument("key", type=key_arg, help=", ".join(KEYS))
    p.add_argument("text")

    sub.add_parser("reset", help="restore factory key mapping and lighting")

    args = ap.parse_args()

    if args.cmd == "ports":
        for p in list_ports.comports():
            tag = "  <-- NK6" if (p.vid, p.pid) == (VID, PID) else ""
            print(f"{p.device}\t{p.description}{tag}")
        return

    dev = NK6(args.port, args.verbose)
    try:
        if args.cmd == "info":
            dt = dev.device_type()
            print(f"Port:        {dev.ser.port}")
            print(f"Device:      {dt[1] if dt else 'no reply'}")
            print(f"Firmware:    {dev.firmware() or 'no reply'}")
            eff = dev.light_effect()
            print(f"Light:       {EFFECT_NAMES.get(eff, eff)}")
            bs = dev.brightness_speed()
            if bs:
                print(f"Brightness:  {bs[0]}   Speed: {bs[1]}")
            print("Keys (media/system function, if one is assigned):")
            for name, k in KEYS.items():
                f = dev.key_function(k)
                print(f"  {name:11s} {FUNCTION_NAMES.get(f, f if f else '-')}")
        elif args.cmd == "color":
            dev.set_rgb(*args.color, breathe=args.breathe)
            print("ok")
        elif args.cmd == "effect":
            dev.set_effect(EFFECTS[args.effect])
            print("ok")
        elif args.cmd in ("brightness", "speed"):
            cur = dev.brightness_speed() or (50, 50)
            b = args.brightness if args.cmd == "brightness" else cur[0]
            s = args.speed if args.cmd == "speed" else (args.speed if args.speed is not None else cur[1])
            dev.set_brightness_speed(b, s)
            print(f"ok (brightness {b}, speed {s})")
        elif args.cmd == "map":
            dev.set_key_function(args.key, FUNCTIONS[args.function])
            print("ok")
        elif args.cmd == "combo":
            dev.set_key_combo(args.key, args.keys)
            print("ok")
        elif args.cmd == "text":
            dev.set_key_text(args.key, args.text)
            print("ok")
        elif args.cmd == "reset":
            for name, func in DEFAULT_KEYMAP.items():
                dev.set_key_function(KEYS[name], FUNCTIONS[func])
                time.sleep(0.1)
            dev.set_effect(EFFECTS["rainbow"])
            time.sleep(0.1)
            dev.set_brightness_speed(50, 50)
            print("ok (factory keymap, rainbow, brightness/speed 50)")
    except RuntimeError as e:
        sys.exit(f"error: {e}")
    finally:
        dev.close()


if __name__ == "__main__":
    main()

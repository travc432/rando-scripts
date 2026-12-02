#!/usr/bin/env python3
"""
dialhub.py - local control for the Atomic Voyage DialHub ("AV - DialHub"),
the volume knob with three buttons and RGB lighting.

The DialHub enumerates as USB VID 1209 / PID C550 and exposes a USB CDC
serial port. The vendor web app (keyboard.atomicvoyage.com)
talks to it with Web Serial at 921600 8N1 using a small binary protocol,
re-implemented here so you don't need the browser.

Frame format (both directions):
    AA <cmd> <len> <payload...> EE <sum>
    len = total frame length - 1 (the firmware doesn't always get this right)
    sum = (sum of every byte before it) & 0xFF
Set-commands reply with the same <cmd> and 0x77 ('w') meaning OK.

Requires: pip install pyserial
Close the web app (or any other program holding the port) before using this.
The GUI is in dialhub_gui.py.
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

# Physical controls on the DialHub, by the key numbers the firmware uses.
KEYS = {"button1": 1, "button2": 2, "button3": 3,
        "dial-press": 19, "dial-left": 22, "dial-right": 23}
KEY_LABELS = {"button1": "Button 1", "button2": "Button 2", "button3": "Button 3",
              "dial-press": "Dial press", "dial-left": "Dial left", "dial-right": "Dial right"}

# What kind of action a control is mapped to (reported in every key query).
MAP_COMBO, MAP_FUNCTION, MAP_TEXT, MAP_MOUSE, MAP_MACRO = 1, 2, 3, 4, 5
MAP_TYPE_NAMES = {MAP_COMBO: "key combo", MAP_FUNCTION: "function", MAP_TEXT: "text",
                  MAP_MOUSE: "mouse", MAP_MACRO: "macro"}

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

# Mouse actions assignable to a key (command 0x15).
MOUSE_ACTIONS = {
    "left-click": 1, "right-click": 2, "move-up": 3, "move-down": 4, "middle-click": 5,
    "random-move": 6, "move-left": 7, "move-right": 8, "scroll-up": 9, "scroll-down": 10,
}
MOUSE_NAMES = {v: k for k, v in MOUSE_ACTIONS.items()}

# Factory defaults the web app restores for the DialHub.
DEFAULT_KEYMAP = {"button1": "prev-track", "button2": "play-pause", "button3": "next-track",
                  "dial-press": "mute", "dial-left": "vol-down", "dial-right": "vol-up"}

# HID usage codes for key combos (0x12) and macros (0x16).
HID = {**{chr(c): 4 + i for i, c in enumerate(range(ord("a"), ord("z") + 1))},
       **{str(d): 30 + (d - 1) for d in range(1, 10)}, "0": 39,
       "enter": 40, "esc": 41, "backspace": 42, "tab": 43, "space": 44, "-": 45, "=": 46,
       "[": 47, "]": 48, "\\": 49, ";": 51, "'": 52, "`": 53, ",": 54, ".": 55, "/": 56,
       "capslock": 57, **{f"f{n}": 57 + n for n in range(1, 13)}, "printscreen": 70,
       "scrolllock": 71, "pause": 72, "insert": 73, "home": 74, "pageup": 75, "delete": 76,
       "end": 77, "pagedown": 78, "right": 79, "left": 80, "down": 81, "up": 82,
       "numlock": 83, "num/": 84, "num*": 85, "num-": 86, "num+": 87, "numenter": 88,
       **{f"num{d}": 89 + (d - 1) for d in range(1, 10)}, "num0": 98, "num.": 99, "menu": 101}
MODIFIERS = {"ctrl": 0, "shift": 1, "alt": 2, "win": 3,
             "rctrl": 4, "rshift": 5, "ralt": 6, "rwin": 7}
# Macros use the same codes, plus mouse buttons and modifiers as ordinary keys.
MACRO_KEYS = {"mouse-left": 1, "mouse-middle": 2, "mouse-right": 3, **HID,
              **{name: 224 + bit for name, bit in MODIFIERS.items()}}
MACRO_KEY_NAMES = {v: k for k, v in MACRO_KEYS.items()}
HID_NAMES = {v: k for k, v in HID.items()}

MIN_GAP = 0.08            # seconds between a reply and the next command
MACRO_CHUNK = 57         # data bytes per macro frame
MACRO_MAX_STEPS = 200     # sanity cap; firmware limit is unknown


class DialHubError(Exception):
    pass


def checksum(frame):
    return sum(frame[:-1]) & 0xFF


def build(cmd, *payload, length=None):
    frame = [0xAA, cmd, 0, *payload, 0xEE, 0]
    frame[2] = len(frame) - 1 if length is None else length
    frame[-1] = checksum(frame)
    return bytes(frame)


def find_port():
    for p in list_ports.comports():
        if p.vid == VID and p.pid == PID:
            return p.device
    return None


class DialHub:
    def __init__(self, port=None, verbose=False):
        port = port or find_port()
        if not port:
            raise DialHubError("DialHub not found (looking for USB 1209:C550). Is it plugged in?")
        self.verbose = verbose
        self._last_io = 0.0
        try:
            self.ser = serial.Serial(port, BAUD, timeout=0.1)
        except serial.SerialException as e:
            raise DialHubError(f"Could not open {port}: {e}\n"
                           "(Close the web app or any other program using the port.)") from e
        self.ser.reset_input_buffer()

    @property
    def port(self):
        return self.ser.port

    def close(self):
        self.ser.close()

    # ---- framing -------------------------------------------------------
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
        if buf and self.verbose:
            print(f"warning: incomplete frame {buf.hex(' ')}", file=sys.stderr)
        return None

    def _send(self, frame):
        # The firmware drops a command that arrives too soon after its last
        # reply (seen after the 0x20 sleep query), so keep a minimum gap.
        wait = self._last_io + MIN_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        if self.verbose:
            print(">>", frame.hex(" "), file=sys.stderr)
        self.ser.write(frame)

    def _wait_for(self, cmd, timeout=1.0):
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                resp = self._read_frame(deadline - time.monotonic())
                if resp is None:
                    return None
                if resp[1] == cmd:
                    return resp
            return None
        finally:
            self._last_io = time.monotonic()

    def request(self, cmd, *payload, timeout=1.0, retries=1):
        frame = build(cmd, *payload)
        for _ in range(retries + 1):
            self.ser.reset_input_buffer()
            self._send(frame)
            resp = self._wait_for(cmd, timeout)
            if resp is not None:
                return resp
        return None

    def _expect_ok(self, resp, cmd, ok_index):
        if resp is None:
            raise DialHubError(f"no reply to command 0x{cmd:02X}")
        if len(resp) <= ok_index or resp[ok_index] != OK:
            raise DialHubError(f"device rejected command 0x{cmd:02X}: {resp.hex(' ')}")
        return resp

    def set_cmd(self, cmd, *payload, ok_index=3):
        return self._expect_ok(self.request(cmd, *payload), cmd, ok_index)

    # ---- device info ---------------------------------------------------
    def device_type(self):
        r = self.request(0x01)
        if not r:
            return None
        n = r[3] - 101
        return n, DEVICE_TYPES.get(n, f"unknown ({n})")

    def firmware(self):
        r = self.request(0x09)
        if not r or len(r) < 10:
            return None
        prefix = VERSION_PREFIX.get(r[3], str(r[3]))
        return f"{prefix}_v{r[4]}.{r[5]:02d}{r[6]:02d}.{r[7]:02d}"

    # ---- lighting ------------------------------------------------------
    def light_effect(self):
        r = self.request(0x07)
        return r[3] if r else None

    def brightness_speed(self):
        r = self.request(0x08)
        return (r[3], r[4]) if r else None

    def set_effect(self, effect):
        self.set_cmd(0x17, effect)

    def set_rgb(self, r, g, b, breathe=False):
        self.set_cmd(0x1C if breathe else 0x1B, r, g, b)

    def set_brightness_speed(self, brightness, speed):
        self.set_cmd(0x18, brightness, speed)

    # ---- sleep (the vendor app hides this for the DialHub) -------------
    def sleep_settings(self):
        """(enabled, minutes), or None if the device doesn't answer."""
        r = self.request(0x20, timeout=0.5)
        if not r or len(r) < 7:
            return None
        return bool(r[3]), r[4] or 3

    def set_sleep_enabled(self, enabled):
        self.set_cmd(0x1D, 1 if enabled else 0)

    def set_sleep_minutes(self, minutes):
        if not 1 <= minutes <= 60:
            raise ValueError("sleep minutes must be 1-60")
        self.set_cmd(0x1E, minutes)

    # ---- key mapping: queries ------------------------------------------
    def key_mapping(self, key, layer=1):
        """Return (type, value) for a control's current mapping.

        type is one of MAP_COMBO/FUNCTION/TEXT/MOUSE/MACRO; value is
        (modifier names, key names) / function id / text / mouse id / macro steps.
        """
        r = self.request(0x03, layer, key)
        if not r:
            raise DialHubError("no reply to key query")
        kind = r[-3]
        if kind == MAP_FUNCTION:
            return kind, r[5]
        if kind == MAP_COMBO:
            return kind, self.key_combo(key, layer)
        if kind == MAP_TEXT:
            return kind, self.key_text(key, layer)
        if kind == MAP_MOUSE:
            return kind, self.key_mouse(key, layer)
        if kind == MAP_MACRO:
            return kind, self.key_macro(key, layer)
        return kind, None

    def key_combo(self, key, layer=1):
        r = self.request(0x02, layer, key)
        if not r:
            raise DialHubError("no reply to key-combo query")
        mods = [name for name, bit in MODIFIERS.items() if r[5] & (1 << bit)]
        keys = [HID_NAMES.get(c, str(c)) for c in r[7:13] if c]
        return mods, keys

    def key_text(self, key, layer=1):
        r = self.request(0x04, layer, key)
        if not r:
            raise DialHubError("no reply to text query")
        return bytes(r[5:-2]).decode("ascii", "replace")

    def key_mouse(self, key, layer=1):
        r = self.request(0x05, layer, key)
        if not r:
            raise DialHubError("no reply to mouse query")
        return r[5]

    def key_macro(self, key, layer=1):
        """Return the macro as a list of (key code, pressed, delay ms)."""
        self.ser.reset_input_buffer()
        self._send(build(0x06, layer, key, 1))
        data = []
        first = True
        while True:
            r = self._wait_for(0x06)
            if r is None:
                raise DialHubError("no reply to macro query")
            data += r[7:-2] if first else r[5:-2]
            first = False
            if r[2] <= 64:          # a full-length frame means more follow
                break
        steps = []
        for i in range(0, len(data) - len(data) % 4, 4):
            code, state, hi, lo = data[i:i + 4]
            steps.append((code, bool(state), hi * 256 + lo))
        return steps

    # ---- key mapping: setters ------------------------------------------
    def set_key_function(self, key, func, layer=1):
        self.set_cmd(0x13, layer, key, func, ok_index=5)

    def set_key_mouse(self, key, action, layer=1):
        self.set_cmd(0x15, layer, key, action, ok_index=5)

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
        if not codes and not mods:
            raise ValueError("no keys given")
        if len(codes) > 6:
            raise ValueError("at most 6 non-modifier keys")
        report = [mods, 0] + codes + [0] * (6 - len(codes))
        self.set_cmd(0x12, layer, key, *report, ok_index=5)

    def set_key_text(self, key, text, layer=1):
        """Make a control type a short ASCII string."""
        try:
            data = text.encode("ascii")
        except UnicodeEncodeError:
            raise ValueError("text must be plain ASCII") from None
        if not 1 <= len(data) <= 50:
            raise ValueError("text must be 1-50 characters")
        self.set_cmd(0x14, layer, key, *data, ok_index=5)

    def set_key_macro(self, key, steps, layer=1):
        """steps: list of (key code, pressed, delay ms). Sent in 57-byte frames."""
        if not steps:
            raise ValueError("macro is empty")
        if len(steps) > MACRO_MAX_STEPS:
            raise ValueError(f"at most {MACRO_MAX_STEPS} steps")
        data = [1, 1]
        for code, pressed, delay in steps:
            delay = max(0, min(65535, int(delay)))
            data += [code, 1 if pressed else 0, delay // 256, delay % 256]
        chunks = [data[i:i + MACRO_CHUNK] for i in range(0, len(data), MACRO_CHUNK)]
        # Full frames are flagged with length 127; the last one has its real length.
        # (Matches the vendor app, including an empty final frame when the data
        # is an exact multiple of 57 bytes.)
        if len(chunks[-1]) == MACRO_CHUNK:
            chunks.append([])
        for i, chunk in enumerate(chunks):
            last = i == len(chunks) - 1
            frame = build(0x16, layer, key, *chunk, length=None if last else 127)
            for attempt in range(3):
                self.ser.reset_input_buffer()
                self._send(frame)
                r = self._wait_for(0x16, timeout=3.0)
                if r is not None and len(r) > 5 and r[5] == OK:
                    break
            else:
                raise DialHubError(f"macro frame {i + 1}/{len(chunks)} was not accepted")

    # ---- reset ---------------------------------------------------------
    def factory_reset(self):
        """Restore the DialHub's default keymap, rainbow lighting, 50/50 brightness/speed."""
        for name, func in DEFAULT_KEYMAP.items():
            self.set_key_function(KEYS[name], FUNCTIONS[func])
            time.sleep(0.1)
        self.set_effect(EFFECTS["rainbow"])
        time.sleep(0.1)
        self.set_brightness_speed(50, 50)


def describe_mapping(kind, value):
    if kind == MAP_FUNCTION:
        return f"function: {FUNCTION_NAMES.get(value, value)}"
    if kind == MAP_MOUSE:
        return f"mouse: {MOUSE_NAMES.get(value, value)}"
    if kind == MAP_TEXT:
        return f"text: {value!r}"
    if kind == MAP_COMBO:
        return "key combo: " + "+".join(value[0] + value[1])
    if kind == MAP_MACRO:
        return f"macro: {len(value)} steps"
    return f"unknown mapping type {kind}"


def parse_macro(spec):
    """Parse 'ctrl down, c down 50, c up, ctrl up' -> steps.

    Each step is '<key> down|up [delay ms]' (default delay 30 ms).
    """
    steps = []
    for part in spec.split(","):
        words = part.split()
        if not words:
            continue
        if len(words) not in (2, 3) or words[1] not in ("down", "up"):
            raise ValueError(f"bad macro step {part.strip()!r}; use '<key> down|up [ms]'")
        name = words[0].lower()
        if name not in MACRO_KEYS:
            raise ValueError(f"unknown key name: {name}")
        delay = int(words[2]) if len(words) == 3 else 30
        steps.append((MACRO_KEYS[name], words[1] == "down", delay))
    return steps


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
    ap = argparse.ArgumentParser(description="Control an Atomic Voyage DialHub over USB serial.")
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

    p = sub.add_parser("mouse", help="assign a mouse action to a control")
    p.add_argument("key", type=key_arg, help=", ".join(KEYS))
    p.add_argument("action", choices=list(MOUSE_ACTIONS))

    p = sub.add_parser("combo", help="assign a key combo to a control, e.g. ctrl shift esc")
    p.add_argument("key", type=key_arg, help=", ".join(KEYS))
    p.add_argument("keys", nargs="+")

    p = sub.add_parser("text", help="make a control type a string")
    p.add_argument("key", type=key_arg, help=", ".join(KEYS))
    p.add_argument("text")

    p = sub.add_parser("macro", help="assign a macro, e.g. \"ctrl down, c down 50, c up, ctrl up\"")
    p.add_argument("key", type=key_arg, help=", ".join(KEYS))
    p.add_argument("steps", help="comma-separated '<key> down|up [delay ms]' steps")

    p = sub.add_parser("sleep", help="show or change sleep settings (if the device supports it)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--off", action="store_true", help="disable sleep")
    g.add_argument("--minutes", type=int, help="enable sleep after N minutes (1-60)")

    sub.add_parser("reset", help="restore factory key mapping and lighting")

    args = ap.parse_args()

    if args.cmd == "ports":
        for p in list_ports.comports():
            tag = "  <-- DialHub" if (p.vid, p.pid) == (VID, PID) else ""
            print(f"{p.device}\t{p.description}{tag}")
        return

    try:
        dev = DialHub(args.port, args.verbose)
    except DialHubError as e:
        sys.exit(str(e))
    try:
        if args.cmd == "info":
            dt = dev.device_type()
            print(f"Port:        {dev.port}")
            print(f"Device:      {dt[1] if dt else 'no reply'}")
            print(f"Firmware:    {dev.firmware() or 'no reply'}")
            eff = dev.light_effect()
            print(f"Light:       {EFFECT_NAMES.get(eff, eff)}")
            bs = dev.brightness_speed()
            if bs:
                print(f"Brightness:  {bs[0]}   Speed: {bs[1]}")
            sl = dev.sleep_settings()
            print(f"Sleep:       {('on, ' + str(sl[1]) + ' min') if sl and sl[0] else 'off' if sl else 'not supported'}")
            print("Controls:")
            for name, k in KEYS.items():
                print(f"  {name:11s} {describe_mapping(*dev.key_mapping(k))}")
        elif args.cmd == "color":
            dev.set_rgb(*args.color, breathe=args.breathe)
        elif args.cmd == "effect":
            dev.set_effect(EFFECTS[args.effect])
        elif args.cmd in ("brightness", "speed"):
            cur = dev.brightness_speed() or (50, 50)
            b = args.brightness if args.cmd == "brightness" else cur[0]
            s = args.speed if args.cmd == "speed" else (args.speed if args.speed is not None else cur[1])
            dev.set_brightness_speed(b, s)
            print(f"brightness {b}, speed {s}")
        elif args.cmd == "map":
            dev.set_key_function(args.key, FUNCTIONS[args.function])
        elif args.cmd == "mouse":
            dev.set_key_mouse(args.key, MOUSE_ACTIONS[args.action])
        elif args.cmd == "combo":
            dev.set_key_combo(args.key, args.keys)
        elif args.cmd == "text":
            dev.set_key_text(args.key, args.text)
        elif args.cmd == "macro":
            dev.set_key_macro(args.key, parse_macro(args.steps))
        elif args.cmd == "sleep":
            if args.off:
                dev.set_sleep_enabled(False)
            elif args.minutes is not None:
                dev.set_sleep_minutes(args.minutes)
            sl = dev.sleep_settings()
            print("sleep not supported" if sl is None else
                  f"sleep {'on' if sl[0] else 'off'}, {sl[1]} min")
            return
        elif args.cmd == "reset":
            dev.factory_reset()
            print("factory keymap, rainbow, brightness/speed 50")
        if args.cmd != "info":
            print("ok")
    except (DialHubError, ValueError) as e:
        sys.exit(f"error: {e}")
    finally:
        dev.close()


if __name__ == "__main__":
    main()

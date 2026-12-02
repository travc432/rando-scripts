#!/usr/bin/env python3
"""
dialhub_gui.py - desktop GUI for the Atomic Voyage DialHub ("AV - DialHub").

Uses the protocol layer in dialhub.py. Run with:  python dialhub_gui.py
(or pythonw dialhub_gui.py for no console window).
"""

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, messagebox, ttk

from serial.tools import list_ports

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dialhub  # noqa: E402

PAD = 6
EFFECT_BUTTONS = ["rainbow", "flow", "press", "random", "off"]
PRESET_COLOURS = ["red", "orange", "yellow", "green", "blue", "cyan", "purple", "white"]
PRESET_HEX = {"red": "#ff0000", "orange": "#ffa500", "yellow": "#ffff00", "green": "#00ff00",
              "blue": "#0000ff", "cyan": "#00ffff", "purple": "#800080", "white": "#ffffff"}
KEY_CHOICES = [""] + sorted(dialhub.HID, key=lambda k: dialhub.HID[k])
MACRO_KEY_CHOICES = sorted(dialhub.MACRO_KEYS, key=lambda k: dialhub.MACRO_KEYS[k])


class Worker:
    """Runs device calls one at a time on a background thread.

    Results come back through a queue that the Tk main loop polls, so no Tk
    call is ever made from the worker thread.
    """

    def __init__(self, root):
        self.root = root
        self.jobs = queue.Queue()
        self.results = queue.Queue()
        threading.Thread(target=self._loop, daemon=True).start()
        self._poll()

    def submit(self, fn, on_done=None, on_error=None):
        self.jobs.put((fn, on_done, on_error))

    def _loop(self):
        while True:
            fn, on_done, on_error = self.jobs.get()
            try:
                self.results.put((on_done, fn(), None, on_error))
            except Exception as e:  # reported back on the main thread
                self.results.put((on_done, None, e, on_error))

    def _poll(self):
        try:
            while True:
                on_done, value, err, on_error = self.results.get_nowait()
                if err is not None:
                    (on_error or self.default_error)(err)
                elif on_done:
                    on_done(value)
        except queue.Empty:
            pass
        self.root.after(40, self._poll)

    default_error = None  # set by the app


class App:
    def __init__(self, root):
        self.root = root
        self.dev = None
        self.busy = 0
        root.title("DialHub Control")
        root.minsize(640, 520)
        self.worker = Worker(root)
        self.worker.default_error = self.show_error

        self._build_connection_bar()
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=PAD, pady=(0, PAD))
        self._build_lighting_tab()
        self._build_controls_tab()
        self._build_device_tab()

        self.status = tk.StringVar(value="Not connected")
        ttk.Label(root, textvariable=self.status, anchor="w", relief="sunken",
                  padding=(PAD, 2)).pack(fill="x", side="bottom")

        self.set_connected(False)
        self.refresh_ports()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(200, self.auto_connect)

    # ------------------------------------------------------------------
    # helpers
    def run(self, label, fn, on_done=None, on_error=None):
        """Run fn(dev) on the worker; show progress in the status bar."""
        if not self.dev:
            self.show_error("Not connected.")
            return
        dev = self.dev
        self.busy += 1
        self.status.set(label + "…")
        self.root.config(cursor="watch")

        def finish():
            self.busy -= 1
            if not self.busy:
                self.root.config(cursor="")

        def done(v):
            finish()
            self.status.set(label + " — done")
            if on_done:
                on_done(v)

        def failed(e):
            finish()
            self.status.set(label + " — failed")
            (on_error or self.show_error)(e)

        self.worker.submit(lambda: fn(dev), done, failed)

    def show_error(self, err):
        messagebox.showerror("DialHub", str(err), parent=self.root)

    # ------------------------------------------------------------------
    # connection
    def _build_connection_bar(self):
        bar = ttk.Frame(self.root, padding=PAD)
        bar.pack(fill="x")
        ttk.Label(bar, text="Port:").pack(side="left")
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(bar, textvariable=self.port_var, width=44, state="readonly")
        self.port_box.pack(side="left", padx=(4, 4))
        ttk.Button(bar, text="↻", width=3, command=self.refresh_ports).pack(side="left")
        self.conn_btn = ttk.Button(bar, text="Connect", command=self.toggle_connection)
        self.conn_btn.pack(side="left", padx=PAD)
        self.dev_label = ttk.Label(bar, text="", foreground="#555")
        self.dev_label.pack(side="left", padx=PAD)

    def refresh_ports(self):
        ports = list_ports.comports()
        self._ports = {}
        values = []
        hub_entry = None
        for p in ports:
            text = f"{p.device} — {p.description}"
            if (p.vid, p.pid) == (dialhub.VID, dialhub.PID):
                text += "  (DialHub)"
                hub_entry = text
            self._ports[text] = p.device
            values.append(text)
        self.port_box["values"] = values
        if hub_entry:
            self.port_var.set(hub_entry)
        elif values and self.port_var.get() not in values:
            self.port_var.set(values[0])
        return hub_entry

    def auto_connect(self):
        if self.refresh_ports():
            self.connect()

    def toggle_connection(self):
        self.disconnect() if self.dev else self.connect()

    def connect(self):
        port = self._ports.get(self.port_var.get())
        if not port:
            self.show_error("Pick a serial port first.")
            return
        self.status.set(f"Connecting to {port}…")

        def opened(dev):
            self.dev = dev
            self.set_connected(True)
            self.refresh_all()

        def failed(e):
            self.status.set("Not connected")
            self.show_error(e)

        self.worker.submit(lambda: dialhub.DialHub(port), opened, failed)

    def disconnect(self):
        dev, self.dev = self.dev, None
        if dev:
            self.worker.submit(dev.close)
        self.set_connected(False)
        self.status.set("Disconnected — the port is free for other programs")

    def set_connected(self, connected):
        self.conn_btn.config(text="Disconnect" if connected else "Connect")
        self.port_box.config(state="disabled" if connected else "readonly")
        if not connected:
            self.dev_label.config(text="")
        state = "normal" if connected else "disabled"
        for w in self._device_widgets:
            try:
                w.config(state=state)
            except tk.TclError:
                pass

    def on_close(self):
        if self.dev:
            dev = self.dev
            self.dev = None
            try:
                dev.close()
            except Exception:
                pass
        self.root.destroy()

    _device_widgets = []

    def _dw(self, widget):
        """Register a widget that is only enabled while connected."""
        self._device_widgets.append(widget)
        return widget

    # ------------------------------------------------------------------
    # lighting tab
    def _build_lighting_tab(self):
        tab = ttk.Frame(self.tabs, padding=PAD * 2)
        self.tabs.add(tab, text="Lighting")

        cur = ttk.Frame(tab)
        cur.pack(fill="x")
        ttk.Label(cur, text="Current effect:").pack(side="left")
        self.effect_var = tk.StringVar(value="—")
        ttk.Label(cur, textvariable=self.effect_var, font=("Segoe UI", 10, "bold")).pack(side="left", padx=PAD)

        col = ttk.LabelFrame(tab, text="Custom colour", padding=PAD)
        col.pack(fill="x", pady=PAD)
        self.colour = "#00ff00"
        self.swatch = tk.Label(col, width=6, height=2, bg=self.colour, relief="groove")
        self.swatch.pack(side="left", padx=(0, PAD))
        self.swatch.bind("<Button-1>", lambda e: self.pick_colour())
        self._dw(ttk.Button(col, text="Pick colour…", command=self.pick_colour)).pack(side="left")
        self.breathe_var = tk.BooleanVar(value=False)
        ttk.Radiobutton(col, text="Solid", variable=self.breathe_var, value=False).pack(side="left", padx=(PAD * 2, 0))
        ttk.Radiobutton(col, text="Breathing", variable=self.breathe_var, value=True).pack(side="left", padx=PAD)
        self._dw(ttk.Button(col, text="Apply colour", command=self.apply_colour)).pack(side="left", padx=PAD)

        eff = ttk.LabelFrame(tab, text="Effects", padding=PAD)
        eff.pack(fill="x", pady=PAD)
        for i, name in enumerate(EFFECT_BUTTONS):
            self._dw(ttk.Button(eff, text=name.capitalize(),
                                command=lambda n=name: self.apply_effect(n))).grid(row=0, column=i, padx=2, pady=2, sticky="ew")

        pre = ttk.LabelFrame(tab, text="Preset colours", padding=PAD)
        pre.pack(fill="x", pady=PAD)
        for i, name in enumerate(PRESET_COLOURS):
            tk.Label(pre, bg=PRESET_HEX[name], width=2, relief="groove").grid(row=0, column=i * 2, padx=(6, 1))
            self._dw(ttk.Button(pre, text=name.capitalize(), width=8,
                                command=lambda n=name: self.apply_effect(n))).grid(row=0, column=i * 2 + 1)
            self._dw(ttk.Button(pre, text="Breathe", width=8,
                                command=lambda n=name: self.apply_effect(n + "-breathe"))).grid(row=1, column=i * 2 + 1)

        sl = ttk.LabelFrame(tab, text="Brightness and speed", padding=PAD)
        sl.pack(fill="x", pady=PAD)
        self.bright_var = tk.IntVar(value=50)
        self.speed_var = tk.IntVar(value=50)
        self._slider_job = None
        self._suppress_slider = False
        for row, (label, var) in enumerate((("Brightness", self.bright_var), ("Speed", self.speed_var))):
            ttk.Label(sl, text=label, width=11).grid(row=row, column=0, sticky="w")
            s = self._dw(ttk.Scale(sl, from_=0, to=100, variable=var, length=360,
                                   command=lambda v, var=var: self._slider_moved(var)))
            s.grid(row=row, column=1, sticky="ew", pady=2)
            ttk.Label(sl, textvariable=var, width=4).grid(row=row, column=2)
        sl.columnconfigure(1, weight=1)

    def pick_colour(self):
        rgb, hexv = colorchooser.askcolor(color=self.colour, parent=self.root, title="Light colour")
        if hexv:
            self.colour = hexv
            self.swatch.config(bg=hexv)

    def apply_colour(self):
        r, g, b = (int(self.colour[i:i + 2], 16) for i in (1, 3, 5))
        breathe = self.breathe_var.get()
        self.run("Setting colour", lambda d: (d.set_rgb(r, g, b, breathe), d.light_effect())[1],
                 self._show_effect)

    def apply_effect(self, name):
        self.run(f"Setting effect '{name}'",
                 lambda d: (d.set_effect(dialhub.EFFECTS[name]), d.light_effect())[1], self._show_effect)

    def _show_effect(self, eff):
        self.effect_var.set(dialhub.EFFECT_NAMES.get(eff, str(eff)) if eff is not None else "—")

    def _slider_moved(self, var):
        var.set(round(float(var.get())))
        if self._suppress_slider or not self.dev:
            return
        if self._slider_job:
            self.root.after_cancel(self._slider_job)
        self._slider_job = self.root.after(500, self._send_sliders)

    def _send_sliders(self):
        self._slider_job = None
        b, s = self.bright_var.get(), self.speed_var.get()
        self.run(f"Brightness {b}, speed {s}", lambda d: d.set_brightness_speed(b, s))

    def _set_sliders(self, bs):
        if not bs:
            return
        self._suppress_slider = True
        self.bright_var.set(bs[0])
        self.speed_var.set(bs[1])
        self._suppress_slider = False

    # ------------------------------------------------------------------
    # controls tab
    def _build_controls_tab(self):
        tab = ttk.Frame(self.tabs, padding=PAD * 2)
        self.tabs.add(tab, text="Buttons & dial")

        left = ttk.LabelFrame(tab, text="Control", padding=PAD)
        left.pack(side="left", fill="y")
        self.key_var = tk.StringVar(value="button1")
        self.key_summary = {}
        for name in dialhub.KEYS:
            f = ttk.Frame(left)
            f.pack(fill="x", pady=2)
            ttk.Radiobutton(f, text=dialhub.KEY_LABELS[name], variable=self.key_var, value=name,
                            command=self.load_mapping, width=11).pack(side="left")
            lbl = ttk.Label(f, text="", foreground="#555", width=22)
            lbl.pack(side="left")
            self.key_summary[name] = lbl

        right = ttk.Frame(tab)
        right.pack(side="left", fill="both", expand=True, padx=(PAD * 2, 0))
        self.map_tabs = ttk.Notebook(right)
        self.map_tabs.pack(fill="both", expand=True)

        # function
        f = ttk.Frame(self.map_tabs, padding=PAD)
        self.map_tabs.add(f, text="Function")
        ttk.Label(f, text="Media / system function:").pack(anchor="w")
        self.func_var = tk.StringVar(value="play-pause")
        ttk.Combobox(f, textvariable=self.func_var, values=list(dialhub.FUNCTIONS),
                     state="readonly", width=24).pack(anchor="w", pady=PAD)

        # key combo
        f = ttk.Frame(self.map_tabs, padding=PAD)
        self.map_tabs.add(f, text="Key combo")
        mods = ttk.Frame(f)
        mods.pack(anchor="w")
        self.mod_vars = {}
        for i, m in enumerate(dialhub.MODIFIERS):
            v = tk.BooleanVar()
            self.mod_vars[m] = v
            ttk.Checkbutton(mods, text=m, variable=v).grid(row=i // 4, column=i % 4, sticky="w", padx=(0, PAD))
        keys = ttk.Frame(f)
        keys.pack(anchor="w", pady=PAD)
        ttk.Label(keys, text="Keys (up to 6):").grid(row=0, column=0, columnspan=3, sticky="w")
        self.combo_keys = []
        for i in range(6):
            v = tk.StringVar()
            ttk.Combobox(keys, textvariable=v, values=KEY_CHOICES, width=12,
                         state="readonly").grid(row=1 + i // 3, column=i % 3, padx=(0, 4), pady=2)
            self.combo_keys.append(v)

        # text
        f = ttk.Frame(self.map_tabs, padding=PAD)
        self.map_tabs.add(f, text="Text")
        ttk.Label(f, text="Text to type (ASCII, up to 50 characters):").pack(anchor="w")
        self.text_var = tk.StringVar()
        ttk.Entry(f, textvariable=self.text_var, width=50).pack(anchor="w", pady=PAD, fill="x")

        # mouse
        f = ttk.Frame(self.map_tabs, padding=PAD)
        self.map_tabs.add(f, text="Mouse")
        ttk.Label(f, text="Mouse action:").pack(anchor="w")
        self.mouse_var = tk.StringVar(value="left-click")
        ttk.Combobox(f, textvariable=self.mouse_var, values=list(dialhub.MOUSE_ACTIONS),
                     state="readonly", width=24).pack(anchor="w", pady=PAD)

        # macro
        f = ttk.Frame(self.map_tabs, padding=PAD)
        self.map_tabs.add(f, text="Macro")
        self._build_macro_editor(f)

        self.map_tab_for_type = {dialhub.MAP_FUNCTION: 0, dialhub.MAP_COMBO: 1, dialhub.MAP_TEXT: 2,
                                 dialhub.MAP_MOUSE: 3, dialhub.MAP_MACRO: 4}

        btns = ttk.Frame(right)
        btns.pack(fill="x", pady=(PAD, 0))
        self._dw(ttk.Button(btns, text="Apply to control", command=self.apply_mapping)).pack(side="right")
        self._dw(ttk.Button(btns, text="Reload from device", command=self.load_mapping)).pack(side="right", padx=PAD)
        self.map_note = ttk.Label(btns, text="", foreground="#555")
        self.map_note.pack(side="left")

    def _build_macro_editor(self, f):
        cols = ("key", "action", "delay")
        self.macro_tree = ttk.Treeview(f, columns=cols, show="headings", height=8, selectmode="browse")
        for c, w in zip(cols, (120, 80, 90)):
            self.macro_tree.heading(c, text=c.capitalize() + (" (ms)" if c == "delay" else ""))
            self.macro_tree.column(c, width=w, anchor="w")
        self.macro_tree.grid(row=0, column=0, columnspan=6, sticky="nsew")
        sb = ttk.Scrollbar(f, orient="vertical", command=self.macro_tree.yview)
        sb.grid(row=0, column=6, sticky="ns")
        self.macro_tree.config(yscrollcommand=sb.set)
        f.rowconfigure(0, weight=1)
        f.columnconfigure(5, weight=1)

        self.mk_key = tk.StringVar(value="a")
        self.mk_act = tk.StringVar(value="tap")
        self.mk_delay = tk.StringVar(value="30")
        ttk.Combobox(f, textvariable=self.mk_key, values=MACRO_KEY_CHOICES, width=12,
                     state="readonly").grid(row=1, column=0, pady=PAD, sticky="w")
        ttk.Combobox(f, textvariable=self.mk_act, values=("tap", "down", "up"), width=6,
                     state="readonly").grid(row=1, column=1, padx=2)
        ttk.Spinbox(f, from_=0, to=65535, increment=10, textvariable=self.mk_delay,
                    width=7).grid(row=1, column=2, padx=2)
        ttk.Button(f, text="Add", command=self.macro_add).grid(row=1, column=3, padx=2)
        row2 = ttk.Frame(f)
        row2.grid(row=2, column=0, columnspan=6, sticky="w")
        ttk.Button(row2, text="Remove", command=self.macro_remove).pack(side="left")
        ttk.Button(row2, text="▲", width=3, command=lambda: self.macro_move(-1)).pack(side="left", padx=2)
        ttk.Button(row2, text="▼", width=3, command=lambda: self.macro_move(1)).pack(side="left")
        ttk.Button(row2, text="Clear", command=lambda: self.macro_tree.delete(*self.macro_tree.get_children())
                   ).pack(side="left", padx=PAD)
        ttk.Label(row2, text="'tap' adds a press and a release.", foreground="#555").pack(side="left")

    def macro_add(self):
        key = self.mk_key.get()
        try:
            delay = max(0, min(65535, int(self.mk_delay.get())))
        except ValueError:
            self.show_error("Delay must be a number of milliseconds.")
            return
        acts = ("down", "up") if self.mk_act.get() == "tap" else (self.mk_act.get(),)
        for a in acts:
            self.macro_tree.insert("", "end", values=(key, a, delay))

    def macro_remove(self):
        for item in self.macro_tree.selection():
            self.macro_tree.delete(item)

    def macro_move(self, step):
        sel = self.macro_tree.selection()
        if not sel:
            return
        item = sel[0]
        idx = self.macro_tree.index(item) + step
        if 0 <= idx < len(self.macro_tree.get_children()):
            self.macro_tree.move(item, "", idx)

    def macro_steps(self):
        steps = []
        for item in self.macro_tree.get_children():
            key, act, delay = self.macro_tree.item(item, "values")
            steps.append((dialhub.MACRO_KEYS[key], act == "down", int(delay)))
        return steps

    def current_key(self):
        return dialhub.KEYS[self.key_var.get()]

    def load_mapping(self):
        if not self.dev:
            return
        name = self.key_var.get()
        key = dialhub.KEYS[name]
        self.run(f"Reading {dialhub.KEY_LABELS[name]}", lambda d: d.key_mapping(key),
                 lambda m: self._show_mapping(name, m))

    def _show_mapping(self, name, mapping):
        kind, value = mapping
        self.key_summary[name].config(text=dialhub.describe_mapping(kind, value)[:30])
        if name != self.key_var.get():
            return
        if kind in self.map_tab_for_type:
            self.map_tabs.select(self.map_tab_for_type[kind])
        if kind == dialhub.MAP_FUNCTION:
            self.func_var.set(dialhub.FUNCTION_NAMES.get(value, str(value)))
        elif kind == dialhub.MAP_COMBO:
            mods, keys = value
            for m, v in self.mod_vars.items():
                v.set(m in mods)
            for i, v in enumerate(self.combo_keys):
                v.set(keys[i] if i < len(keys) else "")
        elif kind == dialhub.MAP_TEXT:
            self.text_var.set(value)
        elif kind == dialhub.MAP_MOUSE:
            self.mouse_var.set(dialhub.MOUSE_NAMES.get(value, str(value)))
        elif kind == dialhub.MAP_MACRO:
            self.macro_tree.delete(*self.macro_tree.get_children())
            for code, pressed, delay in value:
                self.macro_tree.insert("", "end", values=(dialhub.MACRO_KEY_NAMES.get(code, str(code)),
                                                          "down" if pressed else "up", delay))
        self.map_note.config(text=f"Currently: {dialhub.MAP_TYPE_NAMES.get(kind, kind)}")

    def apply_mapping(self):
        name = self.key_var.get()
        key = dialhub.KEYS[name]
        tab = self.map_tabs.index(self.map_tabs.select())
        try:
            if tab == 0:
                func = dialhub.FUNCTIONS[self.func_var.get()]
                fn = lambda d: d.set_key_function(key, func)
            elif tab == 1:
                keys = [m for m, v in self.mod_vars.items() if v.get()] + \
                       [v.get() for v in self.combo_keys if v.get()]
                if not keys:
                    raise ValueError("Choose at least one key or modifier.")
                fn = lambda d: d.set_key_combo(key, keys)
            elif tab == 2:
                text = self.text_var.get()
                text.encode("ascii")
                if not 1 <= len(text) <= 50:
                    raise ValueError("Text must be 1-50 characters.")
                fn = lambda d: d.set_key_text(key, text)
            elif tab == 3:
                action = dialhub.MOUSE_ACTIONS[self.mouse_var.get()]
                fn = lambda d: d.set_key_mouse(key, action)
            else:
                steps = self.macro_steps()
                if not steps:
                    raise ValueError("The macro is empty.")
                fn = lambda d: d.set_key_macro(key, steps)
        except UnicodeEncodeError:
            self.show_error("Text must be plain ASCII.")
            return
        except (ValueError, KeyError) as e:
            self.show_error(e)
            return
        self.run(f"Updating {dialhub.KEY_LABELS[name]}", lambda d: (fn(d), d.key_mapping(key))[1],
                 lambda m: self._show_mapping(name, m))

    # ------------------------------------------------------------------
    # device tab
    def _build_device_tab(self):
        tab = ttk.Frame(self.tabs, padding=PAD * 2)
        self.tabs.add(tab, text="Device")

        info = ttk.LabelFrame(tab, text="Device", padding=PAD)
        info.pack(fill="x")
        self.info_vars = {}
        for row, label in enumerate(("Port", "Device", "Firmware")):
            ttk.Label(info, text=label + ":", width=10).grid(row=row, column=0, sticky="w")
            v = tk.StringVar(value="—")
            ttk.Label(info, textvariable=v).grid(row=row, column=1, sticky="w")
            self.info_vars[label] = v
        self._dw(ttk.Button(info, text="Refresh everything", command=self.refresh_all)).grid(
            row=0, column=2, rowspan=3, padx=PAD * 3)

        sleep = ttk.LabelFrame(tab, text="Sleep", padding=PAD)
        sleep.pack(fill="x", pady=PAD)
        self.sleep_on = tk.BooleanVar(value=False)
        self.sleep_min = tk.StringVar(value="3")
        self._dw(ttk.Checkbutton(sleep, text="Sleep after", variable=self.sleep_on)).pack(side="left")
        self._dw(ttk.Spinbox(sleep, from_=1, to=60, textvariable=self.sleep_min, width=4)).pack(side="left", padx=4)
        ttk.Label(sleep, text="minutes").pack(side="left")
        self._dw(ttk.Button(sleep, text="Apply", command=self.apply_sleep)).pack(side="left", padx=PAD * 2)
        ttk.Label(tab, text="The vendor app hides the sleep setting for the DialHub, so it may have no visible effect.",
                  foreground="#555", wraplength=560).pack(anchor="w")

        reset = ttk.LabelFrame(tab, text="Factory reset", padding=PAD)
        reset.pack(fill="x", pady=PAD * 2)
        ttk.Label(reset, text="Restores the default button and dial mapping (previous / play-pause / next, "
                              "mute, volume), rainbow lighting, and brightness and speed of 50.",
                  wraplength=440).pack(side="left")
        self._dw(ttk.Button(reset, text="Reset…", command=self.factory_reset)).pack(side="right")

    def apply_sleep(self):
        on = self.sleep_on.get()
        try:
            minutes = int(self.sleep_min.get())
            if on and not 1 <= minutes <= 60:
                raise ValueError
        except ValueError:
            self.show_error("Minutes must be a whole number from 1 to 60.")
            return

        def go(d):
            if on:
                d.set_sleep_minutes(minutes)
            else:
                d.set_sleep_enabled(False)
            return d.sleep_settings()

        self.run("Updating sleep", go, self._show_sleep)

    def _show_sleep(self, sl):
        if sl is None:
            return
        self.sleep_on.set(sl[0])
        if sl[1]:
            self.sleep_min.set(str(sl[1]))

    def factory_reset(self):
        if not messagebox.askyesno("Factory reset",
                                   "Reset all six controls and the lighting to factory defaults?",
                                   parent=self.root):
            return
        self.run("Factory reset", lambda d: d.factory_reset(), lambda _: self.refresh_all())

    # ------------------------------------------------------------------
    def refresh_all(self):
        def read(d):
            data = {"port": d.port, "type": d.device_type(), "fw": d.firmware(),
                    "effect": d.light_effect(), "bs": d.brightness_speed(),
                    "sleep": d.sleep_settings(), "keys": {}}
            for name, key in dialhub.KEYS.items():
                data["keys"][name] = d.key_mapping(key)
            return data

        def show(data):
            self.info_vars["Port"].set(data["port"])
            dtype = data["type"][1] if data["type"] else "no reply"
            self.info_vars["Device"].set(dtype)
            self.info_vars["Firmware"].set(data["fw"] or "no reply")
            self.dev_label.config(text=f"{dtype}  ·  {data['fw'] or ''}")
            self._show_effect(data["effect"])
            self._set_sliders(data["bs"])
            self._show_sleep(data["sleep"])
            for name, m in data["keys"].items():
                self._show_mapping(name, m)

        self.run("Reading device", read, show)


def main():
    root = tk.Tk()
    try:
        ttk.Style(root).theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

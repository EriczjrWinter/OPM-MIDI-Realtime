# -*- coding: utf-8 -*-
"""L0-L2 HOOT-like visualizer prototype for OPNA-RT.

This lives in the UI experiment branch only. It wraps the existing Session
core with a small tap: register writes, audio blocks, and current time.
"""
from __future__ import annotations

import argparse
import ctypes
import glob
import math
import os
import os
import queue
import re
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque
from tkinter import filedialog, messagebox, ttk

import numpy as np

import ui_config

# ---- 配色方案 -----------------------------------------------------------
# 名字沿用 DOS_*，只换色值，代码不用动。用环境变量 OPM_UI_THEME 切换。
_PALETTES = {
    # Human68k：米白纸底 + 黑字，桌面底色 (208,192,176)
    "human68k": {
        "BLACK": "#D0C0B0", "BLUE": "#2E4A8A", "GREEN": "#3A6A32",
        "CYAN": "#2A6A78", "RED": "#A02820", "MAGENTA": "#8A3A7A",
        "BROWN": "#7A4A1E", "LIGHTGRAY": "#6B5F55", "DARKGRAY": "#B8A898",
        "BRIGHTBLUE": "#2A4E9A", "BRIGHTGREEN": "#2E6B24",
        "BRIGHTCYAN": "#1F6E80", "BRIGHTRED": "#B02818",
        "BRIGHTMAGENTA": "#8E2F80", "YELLOW": "#8A6410", "WHITE": "#141010",
    },
    # Motorola 68000 陶瓷封装：深紫身 + 金盖
    "motorola": {
        "BLACK": "#0E0A14", "BLUE": "#2A1B3D", "GREEN": "#8A6A1E",
        "CYAN": "#9C7BC4", "RED": "#7A1F1F", "MAGENTA": "#A855C9",
        "BROWN": "#8C5A2B", "LIGHTGRAY": "#CBBFA8", "DARKGRAY": "#3A2E45",
        "BRIGHTBLUE": "#7A5FA8", "BRIGHTGREEN": "#E0B84A",
        "BRIGHTCYAN": "#C9A6E8", "BRIGHTRED": "#D9433F",
        "BRIGHTMAGENTA": "#D98AF0", "YELLOW": "#F5D76E", "WHITE": "#F2EAD8",
    },
}
THEME = os.environ.get("OPM_UI_THEME", "human68k").lower()
_P = _PALETTES.get(THEME, _PALETTES["human68k"])
DOS_BLACK = _P["BLACK"]
DOS_BLUE = _P["BLUE"]
DOS_GREEN = _P["GREEN"]
DOS_CYAN = _P["CYAN"]
DOS_RED = _P["RED"]
DOS_MAGENTA = _P["MAGENTA"]
DOS_BROWN = _P["BROWN"]
DOS_LIGHTGRAY = _P["LIGHTGRAY"]
DOS_DARKGRAY = _P["DARKGRAY"]
DOS_BRIGHTBLUE = _P["BRIGHTBLUE"]
DOS_BRIGHTGREEN = _P["BRIGHTGREEN"]
DOS_BRIGHTCYAN = _P["BRIGHTCYAN"]
DOS_BRIGHTRED = _P["BRIGHTRED"]
DOS_BRIGHTMAGENTA = _P["BRIGHTMAGENTA"]
DOS_YELLOW = _P["YELLOW"]
DOS_WHITE = _P["WHITE"]


UI_FONT_FAMILY = "俐方体11号"
UI_FONT_FALLBACK = "Microsoft JhengHei UI"

# OKI 时钟预设：芯片和时钟是一对的，不能拆开选
#   6295（街机）1.056 MHz / 132 → 8 000 Hz
#   6258（X68000）4 MHz / 256  → 15 625 Hz
OKI_PRESETS = (
    ("Default 1.056MHz", "6295", 1_056_000),
    ("X68K 4MHz", "6258", 4_000_000),
)


def _clock_label(chip: str, clock: int) -> str:
    for label, c, value in OKI_PRESETS:
        if c == chip and value == clock:
            return label
    for label, c, value in OKI_PRESETS:
        if value == clock:
            return label
    return f"{clock // 1000}kHz"


def _preset_of(label: str):
    for item in OKI_PRESETS:
        if item[0] == label:
            return item
    return OKI_PRESETS[0]


def _clock_for_chip(chip: str) -> str:
    for label, c, _value in OKI_PRESETS:
        if c == chip:
            return label
    return OKI_PRESETS[0][0]


def _bundled_font_path() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "fonts", "Cubic_11.ttf")


def _register_private_font() -> bool:
    path = _bundled_font_path()
    if not os.path.exists(path):
        return False
    try:
        ctypes.windll.gdi32.AddFontResourceExW(path, 0x10, 0)  # FR_PRIVATE
        return True
    except Exception:
        return False


def _use_ui_font(root: tk.Tk) -> None:
    global UI_FONT_FAMILY
    _register_private_font()
    try:
        if UI_FONT_FAMILY not in tkfont.families(root):
            UI_FONT_FAMILY = UI_FONT_FALLBACK
    except Exception:
        UI_FONT_FAMILY = UI_FONT_FALLBACK


def dos_heat(v: int) -> str:
    """Map a byte to one of the 16 DOS colors (coarse, no gradients)."""
    v = max(0, min(255, int(v)))
    if v == 0:
        return DOS_BLACK
    if v < 32:
        return DOS_BLUE
    if v < 80:
        return DOS_CYAN
    if v < 144:
        return DOS_BRIGHTCYAN
    if v < 208:
        return DOS_LIGHTGRAY
    return DOS_WHITE


def detect_midi_type(events, path: str) -> str:
    """Best-effort label, not a spec-conformance test.

    MT-32/CM-64: Roland model-16 SysEx, or a path marker.
    GS/SC-88: GS Reset, or a path marker.
    GM: GM System On/Reset, otherwise the default.
    CM-64 and SC-88 have no universal identity marker; the folder/file
    marker is used as a supplement.
    """
    full = (path or "").lower()
    stem = os.path.basename(full)
    sysex = []
    for e in events:
        if getattr(e, "kind", "") == "sysex" and getattr(e, "extra", None):
            try:
                sysex.append(bytes(e.extra))
            except Exception:
                pass
    for s in sysex:
        if s[:5] == b"\xf0\x41\x10\x16\x12":
            return "CM-64" if ("cm64" in full or "cm-64" in full) else "MT-32"
        if s[:5] == b"\xf0\x41\x10\x42\x12":
            return "SC-88" if ("sc88" in full or "sc-88" in full) else "GS"
    # A folder like "[PC-9801] ... (MT-32)" is a strong hint even when the
    # file contains no SysEx at all.
    if "cm64" in full or "cm-64" in full:
        return "CM-64"
    if "mt32" in full or "mt-32" in full:
        return "MT-32"
    if "sc88" in full or "sc-88" in full:
        return "SC-88"
    for s in sysex:
        if s[:5] == b"\xf0\x7e\x7f\x09\x01" or s[:5] == b"\xf0\x7e\x7f\x09\x03":
            return "GM"
    if re.search(r"(^|[ _\-/])gs([ _\-./]|$)", stem):
        return "GS"
    return "GM"


# ---- OPM adapter: tap core + Config/Session shims ----------------------
import opm_ui as opm_ui_mod                       # noqa: E402
from opm_ui import Config, Session, UiTapCore     # noqa: E402
from version import VERSION                       # noqa: E402


CH_COLORS = (
    DOS_BRIGHTRED, DOS_YELLOW, DOS_BRIGHTGREEN, DOS_BRIGHTCYAN,
    DOS_BRIGHTBLUE, DOS_BRIGHTMAGENTA, DOS_WHITE, DOS_LIGHTGRAY,
    DOS_RED, DOS_BROWN, DOS_GREEN, DOS_CYAN, DOS_BLUE, DOS_MAGENTA,
    DOS_DARKGRAY, DOS_BRIGHTRED,
)


class Visualizer:
    W, H = 1500, 880
    LEFT_W = 880
    RIGHT_W = 590
    TOP_H = 40

    def __init__(self, root: tk.Tk, cfg: Config, settings: dict | None = None):
        self.root = root
        self.cfg = cfg
        self.settings = settings or ui_config.load()
        self._saved_device_index = int(self.settings.get("device", 0) or 0)
        self.recent = [x for x in self.settings.get("recent", []) if isinstance(x, str)]
        self.session: Session | None = None
        self.tap: UiTapCore | None = None
        self.notes = []
        self.playing = False
        self._last_pos = 0.0
        self._static_job = None
        self._ch_items = {}
        self._ch_last = {}
        self._fm_active = {}
        self._ch_slots = []
        self.mute = set()
        self.solo = set()
        self._drum_last = {}
        self._debug_built = False
        self.playlist_visible = False
        self.playlist_paths = []
        self._frame = 0
        self._ui_dirty = True
        self._was_playing = False
        self.crt_on = bool(self.settings.get("crt", False))
        self.zoom = 1.0
        self.zoom_y = 1.0
        self.view_t0 = 0.0
        self.note_lo = 0
        self.note_span = 128
        self.follow_var = tk.BooleanVar(master=root,
                                        value=bool(self.settings.get("follow", True)))
        self._audio_snapshot = np.zeros(0, dtype=np.int16)
        self._ui_dirty = True
        self._paused_pos = None
        self._export_thread = None
        self._export_queue = None
        self._export_cancel = None
        self._export_path = ""
        self._export_tmp = ""
        self._export_kind = ""
        self.bank_var = tk.StringVar(value=(cfg.banks[0] if cfg.banks else cfg.bank))
        self.drum_path_var = tk.StringVar(value=(cfg.drum_dir or ""))
        self.oki_chip_var = tk.StringVar(value=str(getattr(cfg, "oki_chip", "6295")))
        self.oki_clock_var = tk.StringVar(
            value=_clock_label(str(getattr(cfg, "oki_chip", "6295")),
                               int(getattr(cfg, "oki_clock", 1_056_000))))
        self.translate_var = tk.BooleanVar(value=not bool(getattr(cfg, "raw", False)))
        self.device_var = tk.StringVar(value="Default")
        self._devices = [None]
        self.ssg_atten_var = tk.DoubleVar(value=float(getattr(cfg, "ssg_atten_db", 2.0)))
        self.rhy_atten_var = tk.DoubleVar(value=float(getattr(cfg, "drum_atten_db", 0.0)))

        root.title(f"OPM-RT UI v{VERSION}")
        self._build_menu()
        root.configure(bg=DOS_BLACK)
        _use_ui_font(root)
        self._setup_dos_style()
        root.geometry(self.settings.get("geometry", f"{self.W}x{self.H}"))
        root.minsize(1100, 650)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind("<KeyPress>", self._on_key)

        self._build_toolbar()
        self._build_settings()
        # Pack the transport before the expanding body; otherwise pack()
        # gives the body all remaining space and the bottom bar ends up 1px.
        self._build_transport()
        self._build_panes()
        self._build_playlist()
        self._refresh_devices()
        try:
            self.zoom = max(1.0, min(16.0, float(self.settings.get("zoom", 1.0))))
            if hasattr(self, "zoom_label"):
                self.zoom_label.config(text=f"{self.zoom:4.1f}x")
        except Exception:
            self.zoom = 1.0
        for c in (self.piano, self.channels, self.regs):
            c.bind("<Configure>", self._schedule_static)
        self._load(cfg.midi, cfg)
        if self.crt_on:
            self.root.after(200, self._redraw_crt_all)
        self.root.after(33, self._refresh)

    def _on_key(self, event):
        widget = event.widget
        if event.keysym == "Escape" and self.playlist_visible:
            self._toggle_playlist()
            return "break"
        if isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox)):
            return
        if event.keysym == "space":
            if self.session is None:
                return
            if self.session.playing:
                self._pause()
            else:
                self._play()
            return "break"
        if event.keysym in ("Left", "Right"):
            if self.session is None:
                return
            delta = -5.0 if event.keysym == "Left" else 5.0
            self._on_seek((self._pos() + delta) / max(0.001, self.session.total_sec) * 1000)
            return "break"
        if event.keysym in ("Home", "End"):
            if self.session is None:
                return
            t = 0.0 if event.keysym == "Home" else max(0.0, self.session.total_sec - 0.05)
            self._on_seek(t / max(0.001, self.session.total_sec) * 1000)
            return "break"
        if event.keysym.lower() == "o" and (event.state & 0x0004):
            self._open()
            return "break"

    def _build_menu(self):
        self.menubar = tk.Menu(self.root)
        file_menu = tk.Menu(self.menubar, tearoff=0)
        self.recent_menu = tk.Menu(file_menu, tearoff=0)
        file_menu.add_command(label="Open MIDI…", command=self._open)
        file_menu.add_cascade(label="Recent", menu=self.recent_menu)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self._on_close)
        self.menubar.add_cascade(label="File", menu=file_menu)
        self.root.config(menu=self.menubar)
        self._rebuild_recent()

    def _rebuild_recent(self):
        if not hasattr(self, "recent_menu"):
            return
        self.recent_menu.delete(0, "end")
        if not self.recent:
            self.recent_menu.add_command(label="(empty)", state="disabled")
            return
        for p in self.recent[:10]:
            self.recent_menu.add_command(
                label=os.path.basename(p),
                command=lambda q=p: self._open_recent(q),
            )

    def _add_recent(self, path: str):
        path = os.path.abspath(path)
        self.recent = [p for p in self.recent if p != path]
        self.recent.insert(0, path)
        self.recent = self.recent[:10]
        self._rebuild_recent()

    def _open_recent(self, path: str):
        if not os.path.exists(path):
            messagebox.showerror("OPM-RT UI", f"file not found:\n{path}")
            self.recent = [p for p in self.recent if p != path]
            self._rebuild_recent()
            return
        try:
            cfg = self._make_config(path)
        except Exception as e:
            messagebox.showerror("OPM-RT UI", str(e))
            return
        self._load(path, cfg)

    # -- layout ------------------------------------------------------------
    def _setup_dos_style(self):
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        self.root.option_add("*Font", (UI_FONT_FAMILY, 9))
        self.root.option_add("*TCombobox*Listbox.background", DOS_BLACK)
        self.root.option_add("*TCombobox*Listbox.foreground", DOS_WHITE)
        self.root.option_add("*TCombobox*Listbox.selectBackground", DOS_BLUE)
        self.root.option_add("*TCombobox*Listbox.selectForeground", DOS_WHITE)
        st.configure("TCombobox",
                     fieldbackground=DOS_BLACK, background=DOS_LIGHTGRAY,
                     foreground=DOS_WHITE, arrowcolor=DOS_WHITE,
                     bordercolor=DOS_LIGHTGRAY, lightcolor=DOS_LIGHTGRAY,
                     darkcolor=DOS_DARKGRAY, selectbackground=DOS_BLUE,
                     selectforeground=DOS_WHITE, padding=(4, 3))
        st.map("TCombobox",
               fieldbackground=[("readonly", DOS_BLACK)],
               foreground=[("readonly", DOS_WHITE)],
               background=[("active", DOS_CYAN)])
        st.configure("TCheckbutton", background=DOS_BLACK,
                     foreground=DOS_LIGHTGRAY, indicatorcolor=DOS_BLACK,
                     indicatorbackground=DOS_BLACK)
        st.map("TCheckbutton", background=[("active", DOS_BLACK)],
               foreground=[("selected", DOS_WHITE)])
        st.configure("TScale", background=DOS_DARKGRAY,
                     troughcolor=DOS_BLACK, bordercolor=DOS_LIGHTGRAY,
                     lightcolor=DOS_LIGHTGRAY, darkcolor=DOS_DARKGRAY)
        st.configure("TNotebook", background=DOS_BLACK,
                     bordercolor=DOS_LIGHTGRAY, tabmargins=(2, 2, 2, 0))
        st.configure("TNotebook.Tab", background=DOS_DARKGRAY,
                     foreground=DOS_LIGHTGRAY, padding=(6, 2),
                     lightcolor=DOS_LIGHTGRAY, darkcolor=DOS_DARKGRAY)
        st.map("TNotebook.Tab",
               background=[("selected", DOS_LIGHTGRAY)],
               foreground=[("selected", DOS_BLACK)])
        st.configure("TScrollbar", background=DOS_DARKGRAY,
                     troughcolor=DOS_BLACK, bordercolor=DOS_LIGHTGRAY,
                     arrowcolor=DOS_LIGHTGRAY, lightcolor=DOS_LIGHTGRAY,
                     darkcolor=DOS_DARKGRAY)

    def _build_toolbar(self):
        bar = tk.Frame(self.root, bg=DOS_DARKGRAY, height=44)
        bar.pack(side="top", fill="x")
        bar.pack_propagate(False)
        tk.Button(bar, text="Open MIDI", command=self._open,
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=6)
        self.playlist_btn = tk.Button(bar, text="PLAYLIST", command=self._toggle_playlist,
                                      bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid")
        self.playlist_btn.pack(side="left", padx=(4, 2))
        self.crt_btn = tk.Button(bar, text="[ ] CRT", command=self._toggle_crt,
                                 bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY, relief="flat", bd=0)
        self.crt_btn.pack(side="left", padx=(2, 6))
        self.midi_type_label = tk.Label(bar, text="MIDI: --", bg=DOS_DARKGRAY,
                                        fg=DOS_YELLOW, width=10, anchor="w")
        self.midi_type_label.pack(side="left", padx=(10, 4))
        tk.Button(bar, text="Zoom -", command=lambda: self._zoom(1 / 1.5),
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=(12, 2))
        tk.Button(bar, text="Zoom +", command=lambda: self._zoom(1.5),
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=2)
        self.zoom_label = tk.Label(bar, text="1.0x", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY,
                                   width=5, anchor="w")
        self.zoom_label.pack(side="left", padx=2)
        tk.Button(bar, text="Y -", command=lambda: self._zoom_y(1 / 1.5),
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=(10, 2))
        tk.Button(bar, text="Y +", command=lambda: self._zoom_y(1.5),
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=2)
        self.follow_btn = tk.Button(
            bar,
            text=("[X] FOLLOW" if self.follow_var.get() else "[ ] FOLLOW"),
            command=self._toggle_follow,
            bg=DOS_DARKGRAY,
            fg=(DOS_WHITE if self.follow_var.get() else DOS_LIGHTGRAY),
            relief="flat", bd=0,
            activebackground=DOS_DARKGRAY,
            activeforeground=DOS_WHITE,
        )
        self.follow_btn.pack(side="left", padx=8)
        self.chip_var = tk.StringVar(value=getattr(self.cfg, "chip", "opm"))
        tk.Label(bar, text="CHIP", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(
            side="left", padx=(8, 2))
        self.chip_combo = ttk.Combobox(bar, textvariable=self.chip_var, width=6,
                                       values=("opm", "opp", "opz"), state="readonly")
        self.chip_combo.pack(side="left", padx=2)
        self.chip_combo.bind("<<ComboboxSelected>>", self._on_chip_changed)

        tk.Label(bar, text="DRUMS", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(
            side="left", padx=(8, 2))
        self.drums_var = tk.StringVar(value=getattr(self.cfg, "drums", "fm"))
        self.drums_combo = ttk.Combobox(
            bar, textvariable=self.drums_var, width=10,
            values=("fm", "ssg", "ssg-clean", "pcm", "oki"), state="readonly")
        self.drums_combo.pack(side="left", padx=2)
        self.drums_combo.bind("<<ComboboxSelected>>", self._on_drums_changed)
        self.status = tk.Label(bar, text="", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY,
                               anchor="w")
        self.status.pack(side="left", fill="x", expand=True, padx=12)

    def _build_settings(self):
        bar = tk.Frame(self.root, bg=DOS_DARKGRAY, height=34)
        bar.pack(side="top", fill="x")
        bar.pack_propagate(False)

        tk.Label(bar, text="BANK", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(side="left", padx=(8, 2))
        tk.Entry(bar, textvariable=self.bank_var, bg=DOS_BLACK, fg=DOS_WHITE,
                 insertbackground=DOS_WHITE, width=34).pack(side="left", padx=2)
        tk.Button(bar, text="...", command=self._browse_bank,
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=2)

        tk.Label(bar, text="DRUM DIR", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(side="left", padx=(10, 2))
        tk.Entry(bar, textvariable=self.drum_path_var, bg=DOS_BLACK, fg=DOS_WHITE,
                 insertbackground=DOS_WHITE, width=26).pack(side="left", padx=2)
        tk.Button(bar, text="...", command=self._browse_rhythm,
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=2)

        tk.Label(bar, text="Device", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(side="left", padx=(10, 2))
        self.device_combo = ttk.Combobox(bar, textvariable=self.device_var,
                                         width=18, state="readonly")
        self.device_combo.pack(side="left", padx=2)
        tk.Button(bar, text="Refresh", command=self._refresh_devices,
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=2)

        self.export_wav_btn = tk.Button(bar, text="Export WAV", command=self._export_wav,
                                        bg=DOS_GREEN, fg=DOS_BLACK, relief="solid")
        self.export_wav_btn.pack(side="left", padx=(12, 2))
        tk.Button(bar, text="Reload", command=self._reload_current,
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid").pack(side="left", padx=(12, 2))

        # 第二行：OKI 芯片 / 时钟 / 翻译层
        bar2 = tk.Frame(self.root, bg=DOS_DARKGRAY, height=30)
        bar2.pack(side="top", fill="x")
        bar2.pack_propagate(False)
        tk.Label(bar2, text="OKI", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(
            side="left", padx=(8, 2))
        self.oki_chip_combo = ttk.Combobox(
            bar2, textvariable=self.oki_chip_var, width=6,
            values=("6295", "6258"), state="readonly")
        self.oki_chip_combo.pack(side="left", padx=2)
        self.oki_chip_combo.bind("<<ComboboxSelected>>", self._on_chip_select)

        tk.Label(bar2, text="CLOCK", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(
            side="left", padx=(10, 2))
        self.oki_clock_combo = ttk.Combobox(
            bar2, textvariable=self.oki_clock_var, width=14,
            values=[label for label, _c, _v in OKI_PRESETS], state="readonly")
        self.oki_clock_combo.pack(side="left", padx=2)
        self.oki_clock_combo.bind("<<ComboboxSelected>>", self._on_clock_select)

        ttk.Checkbutton(bar2, text="TRANSLATE", variable=self.translate_var,
                        command=self._on_translate).pack(side="left", padx=(16, 2))
        tk.Label(bar2, text="(off for X68K)", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(
            side="left")

    def _on_chip_select(self, _event=None):
        # 换芯片时时钟跟着换成配套的那档，避免 6295@4MHz 这种不存在的组合
        self.oki_clock_var.set(_clock_for_chip(self.oki_chip_var.get()))
        self._reload_current()

    def _on_clock_select(self, _event=None):
        # 时钟预设本身就锁定了芯片
        _label, chip, _clock = _preset_of(self.oki_clock_var.get())
        self.oki_chip_var.set(chip)
        self._reload_current()

    def _on_translate(self):
        self._reload_current()

    def _browse_bank(self):
        p = filedialog.askopenfilename(filetypes=[("OPM", "*.opm *.OPM"), ("All", "*.*")])
        if p:
            self.bank_var.set(p)
            self._reload_current()

    def _browse_rhythm(self):
        p = filedialog.askdirectory()
        if p:
            self.drum_path_var.set(p)
            self._reload_current()

    def _reload_current(self):
        if not self.cfg.midi:
            return
        try:
            cfg = self._make_config(self.cfg.midi)
        except Exception as e:
            self.status.config(text=f"config: {e}")
            return
        self._load(self.cfg.midi, cfg)

    def _on_chip_changed(self, _event=None):
        self._reload_current()

    def _on_drums_changed(self, _event=None):
        self._reload_current()

    def _update_profile_controls(self):
        pass

    def _refresh_devices(self):
        names = ["Default"]
        devices = [None]
        try:
            import sounddevice as sd
            for i, d in enumerate(sd.query_devices()):
                if int(d.get("max_output_channels", 0)) <= 0:
                    continue
                devices.append(i)
                names.append(f"{i}: {d.get('name', '?')}")
        except Exception as e:
            names = [f"Default ({e})"]
        self._devices = devices
        self.device_combo["values"] = names
        idx = int(getattr(self, "_saved_device_index", 0) or 0)
        if not (0 <= idx < len(names)):
            idx = 0
        self.device_combo.current(idx)
        self.device_var.set(names[idx])

    def _current_device(self):
        try:
            i = self.device_combo.current()
            if 0 <= i < len(self._devices):
                return self._devices[i]
        except Exception:
            pass
        return None

    def _make_config(self, midi: str) -> Config:
        bank = self.bank_var.get().strip()
        drum_dir = self.drum_path_var.get().strip()
        if not bank:
            raise ValueError("bank (.opm) is required")
        if not os.path.isfile(bank):
            raise ValueError(f"bank not found: {bank}")
        if drum_dir and not os.path.isdir(drum_dir):
            raise ValueError(f"drum dir not found: {drum_dir}")
        return Config(
            midi=midi,
            bank=bank,
            banks=[bank],
            chip=self.chip_var.get() or "opm",
            chip_mode=self.chip_var.get() or "opm",
            drums=self.drums_var.get() or "fm",
            drum_dir=drum_dir,
            oki_chip=self.oki_chip_var.get() or "6295",
            oki_clock=_preset_of(self.oki_clock_var.get())[2],
            raw=not bool(self.translate_var.get()),
            profile="opm",
            device=self._current_device(),
            volume=float(self.volume_var.get()) if hasattr(self, "volume_var") else 1.0,
            loop=bool(self.loop_var.get()) if hasattr(self, "loop_var") else False,
        )

    def _build_panes(self):
        body = tk.Frame(self.root, bg=DOS_BLACK)
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, weight=3, minsize=self.LEFT_W)
        body.grid_columnconfigure(1, weight=2, minsize=self.RIGHT_W)
        body.grid_rowconfigure(0, weight=1)

        piano_wrap = tk.Frame(body, bg=DOS_BLACK)
        piano_wrap.grid(row=0, column=0, sticky="nsew", padx=(4, 2), pady=4)
        piano_wrap.grid_rowconfigure(0, weight=1)
        piano_wrap.grid_columnconfigure(0, weight=1)
        self.piano = tk.Canvas(piano_wrap, bg=DOS_BLACK, highlightthickness=1,
                               highlightbackground=DOS_LIGHTGRAY)
        self.piano.grid(row=0, column=0, sticky="nsew")
        self.piano.bind("<Button-1>", self._seek_click)
        self.piano.bind("<MouseWheel>", self._on_wheel)
        self.yscroll = ttk.Scrollbar(piano_wrap, orient="vertical", command=self._yview)
        self.yscroll.grid(row=0, column=1, sticky="ns")
        self.xscroll = ttk.Scrollbar(piano_wrap, orient="horizontal", command=self._xview)
        self.xscroll.grid(row=1, column=0, sticky="ew")

        right = tk.Frame(body, bg=DOS_BLACK)
        right.grid(row=0, column=1, sticky="nsew", padx=(2, 4), pady=4)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(0, weight=0)
        right.grid_rowconfigure(1, weight=2)
        right.grid_rowconfigure(2, weight=1)
        right.grid_rowconfigure(3, weight=3)

        self.channels = tk.Canvas(right, bg=DOS_BLACK, height=78,
                                  highlightthickness=1, highlightbackground=DOS_LIGHTGRAY)
        self.channels.grid(row=0, column=0, sticky="ew", pady=(0, 4))

        self.scope = tk.Canvas(right, bg=DOS_BLACK,
                               highlightthickness=1, highlightbackground=DOS_LIGHTGRAY)
        self.scope.grid(row=1, column=0, sticky="nsew", pady=(0, 4))

        self.spectrum = tk.Canvas(right, bg=DOS_BLACK, height=150,
                                  highlightthickness=1, highlightbackground=DOS_LIGHTGRAY)
        self.spectrum.grid(row=2, column=0, sticky="ew", pady=(0, 4))

        self.notebook = ttk.Notebook(right)
        self.notebook.grid(row=3, column=0, sticky="nsew")
        self.reg_frame = tk.Frame(self.notebook, bg=DOS_BLACK)
        self.regs = tk.Canvas(self.reg_frame, bg=DOS_BLACK,
                              highlightthickness=0)
        self.regs.pack(fill="both", expand=True)
        self.notebook.add(self.reg_frame, text="REGS")

        self.driver_frame = tk.Frame(self.notebook, bg=DOS_BLACK)
        self.driver = tk.Canvas(self.driver_frame, bg=DOS_BLACK,
                                highlightthickness=0)
        self.driver.pack(fill="both", expand=True)
        self.notebook.add(self.driver_frame, text="DRIVER")

        self.work_frame = tk.Frame(self.notebook, bg=DOS_BLACK)
        self.work = tk.Canvas(self.work_frame, bg=DOS_BLACK,
                              highlightthickness=0)
        self.work.pack(fill="both", expand=True)
        self.notebook.add(self.work_frame, text="WORK")

        self.debug_frame = tk.Frame(self.notebook, bg=DOS_BLACK)
        self.debug_labels = {}
        self.debug_mute = {}
        self.debug_solo = {}
        self.drum_labels = []
        self._build_debug()
        self.notebook.add(self.debug_frame, text="DEBUG")
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab)
        self._work_last = 0.0

    def _build_debug(self):
        # The DEBUG table is taller than the notebook pane at 880px, so put
        # it in a scrollable canvas instead of shrinking the type again.
        outer = tk.Frame(self.debug_frame, bg=DOS_BLACK)
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, bg=DOS_BLACK, highlightthickness=0, bd=0)
        sb = tk.Scrollbar(outer, orient="vertical", command=canvas.yview,
                          bg=DOS_DARKGRAY, troughcolor=DOS_BLACK)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        f = tk.Frame(canvas, bg=DOS_BLACK)
        win = canvas.create_window((0, 0), window=f, anchor="nw")
        f.bind("<Configure>",
               lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfigure(win, width=e.width))
        self.debug_canvas = canvas
        headers = ("key", "MIDI*", "note", "vel", "prog", "alg", "TL", "REG LVL", "M", "S")
        for c, h in enumerate(headers):
            tk.Label(f, text=h, bg=DOS_BLACK, fg=DOS_LIGHTGRAY,
                     font=(UI_FONT_FAMILY, 8)).grid(row=0, column=c, sticky="w", padx=2)
        for i in range(10):
            d = {}
            for c, name in enumerate(("key", "midi", "note", "vel", "prog", "alg", "tl", "lvl")):
                lab = tk.Label(f, text="-", bg=DOS_BLACK, fg=DOS_LIGHTGRAY,
                               font=(UI_FONT_FAMILY, 9), anchor="w")
                lab.grid(row=i + 1, column=c, sticky="w", padx=2)
                d[name] = lab
            d["m"] = tk.Button(f, text="[ ]", width=2, bg=DOS_LIGHTGRAY,
                               fg=DOS_BLACK, relief="solid",
                               font=(UI_FONT_FAMILY, 8),
                               command=lambda idx=i: self._toggle_debug_mute(idx))
            d["s"] = tk.Button(f, text="[ ]", width=2, bg=DOS_LIGHTGRAY,
                               fg=DOS_BLACK, relief="solid",
                               font=(UI_FONT_FAMILY, 8),
                               command=lambda idx=i: self._toggle_debug_solo(idx))
            d["m"].grid(row=i + 1, column=8, padx=1)
            d["s"].grid(row=i + 1, column=9, padx=1)
            self.debug_labels[i] = d
        tk.Label(f, text="DRUM ENGINE", bg=DOS_BLACK, fg=DOS_LIGHTGRAY,
                 font=(UI_FONT_FAMILY, 8)).grid(row=12, column=0, columnspan=2,
                                                sticky="w", pady=(8, 2))
        self.drum_mode_label = tk.Label(
            f, text=str(getattr(self.cfg, "drums", "fm")), bg=DOS_BLACK,
            fg=DOS_BROWN, font=(UI_FONT_FAMILY, 8), width=14, anchor="w")
        self.drum_mode_label.grid(row=12, column=2, columnspan=6, sticky="w")
        f.grid_columnconfigure(6, weight=1)
        self._debug_built = True

    def _build_playlist(self):
        self.playlist_frame = tk.Frame(self.root, bg=DOS_DARKGRAY, bd=1,
                                       relief="solid", width=300)
        top = tk.Frame(self.playlist_frame, bg=DOS_DARKGRAY)
        top.pack(fill="x")
        self.playlist_title = tk.Label(top, text="PLAYLIST", bg=DOS_DARKGRAY,
                                       fg=DOS_WHITE, font=(UI_FONT_FAMILY, 8))
        self.playlist_title.pack(side="left", padx=4, pady=3)
        tk.Button(top, text="X", command=self._toggle_playlist,
                  bg=DOS_RED, fg=DOS_WHITE, relief="solid",
                  font=(UI_FONT_FAMILY, 7)).pack(side="right", padx=3, pady=3)
        tools = tk.Frame(self.playlist_frame, bg=DOS_DARKGRAY)
        tools.pack(fill="x", padx=4, pady=(0, 3))
        tk.Button(tools, text="Refresh", command=self._refresh_playlist,
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid",
                  font=(UI_FONT_FAMILY, 7)).pack(side="left")
        tk.Button(tools, text="<", command=lambda: self._playlist_step(-1),
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid",
                  font=(UI_FONT_FAMILY, 7)).pack(side="left", padx=(8, 2))
        tk.Button(tools, text=">", command=lambda: self._playlist_step(1),
                  bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid",
                  font=(UI_FONT_FAMILY, 7)).pack(side="left", padx=2)
        wrap = tk.Frame(self.playlist_frame, bg=DOS_BLACK)
        wrap.pack(fill="both", expand=True, padx=4, pady=(0, 4))
        self.playlist_list = tk.Listbox(
            wrap, bg=DOS_BLACK, fg=DOS_LIGHTGRAY, selectbackground=DOS_BLUE,
            selectforeground=DOS_WHITE, font=(UI_FONT_FAMILY, 7),
            activestyle="none", highlightthickness=0, bd=0,
        )
        sb = tk.Scrollbar(wrap, orient="vertical", command=self.playlist_list.yview,
                          bg=DOS_DARKGRAY, troughcolor=DOS_BLACK)
        self.playlist_list.configure(yscrollcommand=sb.set)
        self.playlist_list.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.playlist_list.bind("<Double-Button-1>", self._playlist_activate)
        self.playlist_list.bind("<Return>", self._playlist_activate)

    def _toggle_playlist(self):
        self.playlist_visible = not self.playlist_visible
        if self.playlist_visible:
            self._refresh_playlist()
            self.playlist_frame.place(relx=0.0, rely=0.08, relwidth=0.22,
                                      relheight=0.84, x=4)
        else:
            self.playlist_frame.place_forget()

    def _refresh_playlist(self):
        if not hasattr(self, "playlist_list"):
            return
        folder = os.path.dirname(self.cfg.midi) if self.cfg.midi else ""
        if not folder or not os.path.isdir(folder):
            self.playlist_paths = []
        else:
            # Do not use glob here: folder names such as
            # "[PC-9801] ... (MT-32)" contain glob metacharacters.
            try:
                self.playlist_paths = sorted(
                    (e.path for e in os.scandir(folder)
                     if e.is_file() and e.name.lower().endswith(".mid")),
                    key=lambda x: os.path.basename(x).lower(),
                )
            except OSError:
                self.playlist_paths = []
        self.playlist_list.delete(0, "end")
        cur_type = detect_midi_type([], self.cfg.midi) if self.cfg.midi else "GM"
        if hasattr(self, "playlist_title"):
            self.playlist_title.config(text=f"PLAYLIST [{cur_type}]")
        for path in self.playlist_paths:
            t = detect_midi_type([], path)
            suffix = "" if t == "GM" else f"  [{t}]"
            self.playlist_list.insert("end", os.path.basename(path) + suffix)
        if self.cfg.midi:
            cur = os.path.abspath(self.cfg.midi)
            for i, path in enumerate(self.playlist_paths):
                if os.path.abspath(path) == cur:
                    self.playlist_list.selection_clear(0, "end")
                    self.playlist_list.selection_set(i)
                    self.playlist_list.see(i)
                    break

    def _playlist_activate(self, _event=None):
        sel = self.playlist_list.curselection()
        if not sel:
            return
        path = self.playlist_paths[sel[0]]
        try:
            cfg = self._make_config(path)
        except Exception as e:
            messagebox.showerror("OPM-RT UI", str(e))
            return
        self._load(path, cfg)

    def _playlist_step(self, delta: int):
        if not self.playlist_paths:
            return
        sel = self.playlist_list.curselection()
        cur = sel[0] if sel else 0
        nxt = max(0, min(len(self.playlist_paths) - 1, cur + delta))
        self.playlist_list.selection_clear(0, "end")
        self.playlist_list.selection_set(nxt)
        self.playlist_list.see(nxt)
        self._playlist_activate()

    def _build_transport(self):
        bar = tk.Frame(self.root, bg=DOS_DARKGRAY, height=44)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        tk.Button(bar, text="Play", command=self._play,
                  bg=DOS_GREEN, fg=DOS_BLACK, relief="solid").pack(side="left", padx=(8, 3), pady=6)
        self.pause_btn = tk.Button(bar, text="Pause", command=self._pause,
                                   bg=DOS_LIGHTGRAY, fg=DOS_BLACK, relief="solid")
        self.pause_btn.pack(side="left", padx=3, pady=6)
        tk.Button(bar, text="Stop", command=self._stop,
                  bg=DOS_RED, fg=DOS_BLACK, relief="solid").pack(side="left", padx=3, pady=6)
        self.seek_var = tk.DoubleVar(value=0.0)
        self.seek_scale = ttk.Scale(bar, from_=0, to=1000, variable=self.seek_var,
                                    command=self._on_seek)
        self.seek_scale.pack(side="left", fill="x", expand=True, padx=10)
        self.time_label = tk.Label(bar, text="0.00 / 0.00", bg=DOS_DARKGRAY,
                                   fg=DOS_LIGHTGRAY, width=18, anchor="e")
        self.time_label.pack(side="left", padx=4)
        self.loop_var = tk.BooleanVar(value=bool(getattr(self.cfg, "loop", False)))
        self.loop_btn = tk.Button(bar, text="[X] LOOP" if self.loop_var.get() else "[ ] LOOP",
                                  command=self._toggle_loop,
                                  bg=DOS_DARKGRAY, fg=DOS_WHITE if self.loop_var.get() else DOS_LIGHTGRAY,
                                  relief="flat", bd=0,
                                  activebackground=DOS_DARKGRAY,
                                  activeforeground=DOS_WHITE)
        self.loop_btn.pack(side="left", padx=8)
        tk.Label(bar, text="Vol", bg=DOS_DARKGRAY, fg=DOS_LIGHTGRAY).pack(side="left")
        self.volume_var = tk.DoubleVar(value=float(getattr(self.cfg, "volume", 1.0)))
        ttk.Scale(bar, from_=0.0, to=1.5, variable=self.volume_var,
                  command=self._on_volume, length=100).pack(side="left", padx=(2, 8))
        self.export_progress = ttk.Progressbar(bar, length=130, mode="determinate")
        self.export_progress.pack(side="right", padx=(4, 8))
        self.export_cancel_btn = tk.Button(bar, text="Cancel", command=self._cancel_export,
                                           bg=DOS_RED, fg=DOS_WHITE, relief="solid",
                                           state="disabled")
        self.export_cancel_btn.pack(side="right", padx=4)
        self.export_progress.pack_forget()
        self.export_cancel_btn.pack_forget()

    def _on_seek(self, value):
        if self.session is None or self.session.total_sec <= 0:
            return
        t = max(0.0, min(1.0, float(value) / 1000.0)) * self.session.total_sec
        try:
            self.session.seek(t)
            self._last_pos = t
            self._paused_pos = None
            self._ui_dirty = True
            self._set_follow_ui(True)
            if hasattr(self, "pause_btn"):
                self.pause_btn.config(text="Pause")
            if hasattr(self, "time_label"):
                self.time_label.config(text=f"{t:6.2f} / {self.session.total_sec:6.2f}s")
        except Exception:
            pass

    def _on_volume(self, value):
        v = max(0.0, float(value))
        self.cfg.volume = v
        if self.session is not None:
            self.session.cfg.volume = v
            r = getattr(self.session, "renderer", None)
            if r is not None:
                import math
                r.master = (10 ** (self.cfg.master_gain_db / 20.0)) * v

    def _set_follow_ui(self, enabled: bool):
        v = bool(enabled)
        self.follow_var.set(v)
        if hasattr(self, "follow_btn"):
            self.follow_btn.config(text=("[X] FOLLOW" if v else "[ ] FOLLOW"),
                                   fg=DOS_WHITE if v else DOS_LIGHTGRAY)

    def _toggle_follow(self):
        self._set_follow_ui(not bool(self.follow_var.get()))

    def _toggle_loop(self):
        self.loop_var.set(not bool(self.loop_var.get()))
        self._on_loop()

    def _on_loop(self):
        v = bool(self.loop_var.get())
        self.cfg.loop = v
        if self.session is not None:
            self.session.cfg.loop = v
        if hasattr(self, "loop_btn"):
            self.loop_btn.config(text=("[X] LOOP" if v else "[ ] LOOP"),
                                 fg=DOS_WHITE if v else DOS_LIGHTGRAY)

    # -- session -----------------------------------------------------------
    def _open(self):
        p = filedialog.askopenfilename(filetypes=[("MIDI", "*.mid *.MID"), ("All", "*.*")])
        if not p:
            return
        try:
            cfg = self._make_config(p)
        except Exception as e:
            self.status.config(text=f"config: {e}")
            return
        self._load(p, cfg)

    def _load(self, midi: str, cfg: Config):
        if self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass
        self.session = None
        self.notes = []
        self.cfg = cfg
        # 启动时的 cfg.device 来自配置文件里的下拉框序号（0 = Default），
        # 不能直接当 PortAudio 设备号用——0 往往是个输入设备。
        cfg.device = self._current_device()
        self._reset_piano_pool()
        if hasattr(self, "midi_type_label"):
            self.midi_type_label.config(text="MIDI: --")
        if hasattr(self, "loop_var"):
            self.loop_var.set(bool(cfg.loop))
            if hasattr(self, "loop_btn"):
                self.loop_btn.config(text=("[X] LOOP" if cfg.loop else "[ ] LOOP"),
                                     fg=DOS_WHITE if cfg.loop else DOS_LIGHTGRAY)
        if hasattr(self, "profile_var"):
            self.profile_var.set(cfg.profile)
        # Keep the UI paths across profile switches. cfg intentionally
        # carries an empty bank/rhythm for profiles that do not use them.
        if hasattr(self, "bank_var") and cfg.banks:
            self.bank_var.set(cfg.banks[0])
        if hasattr(self, "rhythm_var") and cfg.rhythm_dir:
            self.rhythm_var.set(cfg.rhythm_dir)
        if hasattr(self, "remap_var") and cfg.profile == "ibgm" and cfg.ibgm_remap:
            self.remap_var.set(cfg.ibgm_remap)
        if hasattr(self, "poly_var") and cfg.profile == "ibgm" and cfg.ibgm_poly:
            self.poly_var.set(cfg.ibgm_poly)
        if hasattr(self, "ssg_atten_var"):
            self.ssg_atten_var.set(float(cfg.ssg_atten_db))
        if hasattr(self, "rhy_atten_var"):
            self.rhy_atten_var.set(float(cfg.drum_atten_db))
        self._update_profile_controls()
        self._audio_snapshot = np.zeros(0, dtype=np.int16)
        self._ch_last = {}
        self._fm_active = {}
        self._ch_items = {}
        self._ch_slots = []
        self._drum_last = {}
        if not midi or not os.path.exists(midi):
            self.status.config(text="no MIDI loaded")
            self.piano.delete("all")
            return
        try:
            self.session = Session(cfg)
            self.tap = opm_ui_mod._current_tap
            if self.tap is not None:
                self.tap.set_atten(cfg.ssg_atten_db, cfg.drum_atten_db)
                self._apply_mute()
            self.notes = self._build_notes(self.session.events)
            if hasattr(self, "midi_type_label"):
                self.midi_type_label.config(text=f"MIDI: {detect_midi_type(self.session.events, midi)}")
            self._add_recent(midi)
            self._refresh_playlist()
            self.status.config(
                text=f"{os.path.basename(midi)}  {cfg.profile}/{cfg.chip_mode}  "
                     f"{self.session.total_sec:.1f}s  "
                     f"{len(self.notes)} notes"
            )
            self._draw_static()
        except Exception as e:
            self.status.config(text=f"load failed: {e}")
            messagebox.showerror("OPM-RT UI", f"load failed:\n{e}")

    def _play(self):
        if self.session is None:
            return
        try:
            if self._paused_pos is not None:
                self.session.seek(self._paused_pos)
                self._paused_pos = None
            self.session.play()
            self._ui_dirty = True
            self.tap = opm_ui_mod._current_tap
            if self.tap is not None:
                self.tap.set_atten(self.cfg.ssg_atten_db, self.cfg.drum_atten_db)
                self._apply_mute()
            self.playing = True
            if hasattr(self, "pause_btn"):
                self.pause_btn.config(text="Pause")
        except Exception as e:
            self.status.config(text=f"play failed: {e}")
            messagebox.showerror("OPM-RT UI", f"playback failed:\n{e}")

    def _pause(self):
        if self.session is None or not self.session.playing:
            return
        try:
            self._paused_pos = float(self.session.position or 0.0)
            self.session.stop()
            self.playing = False
            self._ui_dirty = True
            if hasattr(self, "pause_btn"):
                self.pause_btn.config(text="Resume")
            self.status.config(text=f"paused at {self._paused_pos:6.2f}s")
        except Exception as e:
            self.status.config(text=f"pause failed: {e}")

    def _stop(self):
        if self.session is not None:
            try:
                self.session.stop()
            except Exception:
                pass
        self.playing = False
        self._paused_pos = None
        self._ui_dirty = True
        if hasattr(self, "pause_btn"):
            self.pause_btn.config(text="Pause")

    def _clamp_view(self):
        if self.session is None:
            return
        total = max(0.001, self.session.total_sec)
        dur = total / max(1.0, self.zoom)
        self.view_t0 = max(0.0, min(max(0.0, total - dur), self.view_t0))

    def _update_scrollbars(self):
        if self.session is None:
            return
        total = max(0.001, self.session.total_sec)
        dur = total / max(1.0, self.zoom)
        if self.zoom <= 1.0001:
            self.xscroll.set(0.0, 1.0)
        else:
            self.xscroll.set(self.view_t0 / total,
                             min(1.0, (self.view_t0 + dur) / total))
        lo = self.note_lo / 128.0
        hi = (self.note_lo + self.note_span) / 128.0
        self.yscroll.set(lo, hi)

    def _zoom(self, factor: float):
        if self.session is None:
            return
        total = max(0.001, self.session.total_sec)
        old_t0, old_dur = self._view()
        pos = self._pos()
        frac = max(0.0, min(1.0, (pos - old_t0) / old_dur))
        self.zoom = max(1.0, min(16.0, self.zoom * factor))
        new_dur = total / max(1.0, self.zoom)
        self.view_t0 = pos - frac * new_dur
        self._clamp_view()
        if hasattr(self, "zoom_label"):
            self.zoom_label.config(text=f"{self.zoom:4.1f}x")
        self._draw_piano()
        self._update_scrollbars()

    def _zoom_y(self, factor: float):
        center = self.note_lo + self.note_span / 2
        self.note_span = int(max(24, min(128, round(self.note_span * factor))))
        self.note_lo = int(max(0, min(128 - self.note_span,
                                      round(center - self.note_span / 2))))
        self._draw_piano()
        self._update_scrollbars()

    def _xview(self, *args):
        if self.session is None:
            return
        total = max(0.001, self.session.total_sec)
        dur = total / max(1.0, self.zoom)
        if args and args[0] == "moveto":
            frac = float(args[1])
        elif args and args[0] == "scroll":
            n = int(args[1])
            frac = self.view_t0 / total + n * max(0.02, dur / total * 0.5)
        else:
            return
        self.view_t0 = max(0.0, min(max(0.0, total - dur), frac * total))
        self._set_follow_ui(False)
        self._draw_piano()
        self._update_scrollbars()

    def _yview(self, *args):
        max_lo = 128 - self.note_span
        if args and args[0] == "moveto":
            self.note_lo = int(max(0, min(max_lo, round(float(args[1]) * 128))))
        elif args and args[0] == "scroll":
            n = int(args[1])
            self.note_lo = int(max(0, min(max_lo,
                                          self.note_lo + n * max(1, self.note_span // 4))))
        else:
            return
        self._draw_piano()
        self._update_scrollbars()

    def _on_wheel(self, ev):
        if ev.state & 0x0001:
            self._zoom_y(1 / 1.25 if ev.delta > 0 else 0.8)
        else:
            self._zoom(1.25 if ev.delta > 0 else 0.8)

    def _view(self):
        total = max(0.001, self.session.total_sec if self.session else 0.001)
        dur = max(0.05, total / max(1.0, self.zoom))
        if self.zoom <= 1.0001:
            return 0.0, total
        self._clamp_view()
        return self.view_t0, dur

    def _seek_click(self, ev):
        if self.session is None or self.session.total_sec <= 0:
            return
        x0, x1 = 48, self.piano.winfo_width() - 8
        if x1 <= x0:
            return
        t0, dur = self._view()
        t = t0 + max(0.0, min(1.0, (ev.x - x0) / (x1 - x0))) * dur
        t = max(0.0, min(t, self.session.total_sec))
        try:
            self.session.seek(t)
            self._last_pos = t
            self._set_follow_ui(True)
        except Exception:
            pass

    # -- data --------------------------------------------------------------
    @staticmethod
    def _build_notes(events):
        active = {}
        notes = []
        for e in events:
            key = (e.ch, e.d1)
            if e.kind == "on" and e.d2 > 0:
                active[key] = e.t
            elif e.kind == "off" or (e.kind == "on" and e.d2 == 0):
                t0 = active.pop(key, None)
                if t0 is not None and e.t >= t0:
                    notes.append((t0, e.t, e.ch, e.d1))
        for (ch, note), t0 in active.items():
            notes.append((t0, max(t0 + 0.05, t0 + 0.1), ch, note))
        notes.sort(key=lambda x: x[0])
        return notes

    # -- drawing -----------------------------------------------------------
    def _schedule_static(self, *_):
        if self._static_job is not None:
            try:
                self.root.after_cancel(self._static_job)
            except Exception:
                pass
        self._static_job = self.root.after(40, self._redraw_static)

    def _redraw_static(self):
        self._static_job = None
        if self.session is None:
            self.piano.delete("all")
            self.channels.delete("all")
            self.regs.delete("all")
            return
        self._draw_piano()
        self._refresh_channels(reset=True)
        self._draw_regs()
        self._update_scrollbars()

    def _draw_static(self):
        self._redraw_static()

    def _draw_channel_axis(self):
        self.channels.delete("all")
        w = max(1, self.channels.winfo_width())
        for ch in range(16):
            x0 = ch * w / 16
            x1 = (ch + 1) * w / 16
            self.channels.create_text((x0 + x1) / 2, 10, text=f"{ch}",
                                      fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 8))
            self.channels.create_rectangle(x0 + 2, 20, x1 - 2, 52,
                                           outline=DOS_DARKGRAY, fill=DOS_BLACK)
            self.channels.create_rectangle(x0 + 2, 55, x1 - 2, 66,
                                           outline="", fill=DOS_BLACK)

    def _reset_piano_pool(self):
        # Song switch: trim the old song's excess note items after the next
        # draw. Do not delete the whole canvas, which creates Tk item churn
        # and can leak more than it frees.
        pool = getattr(self, "_piano_pool", None) or {}
        self._trim_piano_pool = len(pool.get("notes", [])) > 2000

    def _draw_piano(self):
        c = self.piano
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        left, right, top, bottom = 48, w - 8, 8, h - 24
        t0, dur = self._view()
        lo = self.note_lo
        hi = lo + self.note_span
        span = max(1, hi - lo)
        if getattr(self, "_piano_pool", None) is None:
            self._piano_pool = {"pitch_lines": [], "pitch_labels": [],
                                "time_lines": [], "time_labels": [], "notes": []}

        def ensure(pool, factory, count):
            while len(pool) < count:
                pool.append(factory())
            return pool

        # pitch grid / note names
        pitch_data = []
        start_note = ((lo + 11) // 12) * 12
        for note in range(start_note, hi + 1, 12):
            y = top + (hi - note) / span * (bottom - top)
            pitch_data.append((note, y))
        lines = ensure(self._piano_pool["pitch_lines"],
                       lambda: c.create_line(0, 0, 0, 0, fill=DOS_DARKGRAY), len(pitch_data))
        labels = ensure(self._piano_pool["pitch_labels"],
                        lambda: c.create_text(0, 0, text="", anchor="w",
                                              fill=DOS_LIGHTGRAY,
                                              font=(UI_FONT_FAMILY, 7)), len(pitch_data))
        for i, (note, y) in enumerate(pitch_data):
            c.coords(lines[i], left, y, right, y)
            c.itemconfigure(lines[i], state="normal")
            c.coords(labels[i], 4, y)
            c.itemconfigure(labels[i], text=f"{note:3d}", state="normal")
        for i in range(len(pitch_data), len(lines)):
            c.itemconfigure(lines[i], state="hidden")
            c.itemconfigure(labels[i], state="hidden")

        # time grid
        step = max(0.1, dur / 12)
        t = t0
        time_data = []
        while t <= t0 + dur + 1e-9:
            x = left + (t - t0) / dur * (right - left)
            time_data.append((t, x))
            t += step
        tlines = ensure(self._piano_pool["time_lines"],
                        lambda: c.create_line(0, 0, 0, 0, fill=DOS_DARKGRAY), len(time_data))
        tlabels = ensure(self._piano_pool["time_labels"],
                         lambda: c.create_text(0, 0, text="", anchor="nw",
                                               fill=DOS_LIGHTGRAY,
                                               font=(UI_FONT_FAMILY, 7)), len(time_data))
        for i, (tv, x) in enumerate(time_data):
            c.coords(tlines[i], x, top, x, bottom)
            c.itemconfigure(tlines[i], state="normal")
            c.coords(tlabels[i], x + 2, bottom + 6)
            c.itemconfigure(tlabels[i], text=f"{tv:.0f}", state="normal")
        for i in range(len(time_data), len(tlines)):
            c.itemconfigure(tlines[i], state="hidden")
            c.itemconfigure(tlabels[i], state="hidden")

        # notes; reuse rectangles instead of deleting/recreating the layer.
        visible = []
        for nt0, nt1, ch, note in self.notes:
            if not (lo <= note <= hi):
                continue
            if nt1 < t0 or nt0 > t0 + dur:
                continue
            x0 = left + max(0.0, nt0 - t0) / dur * (right - left)
            x1 = left + min(dur, nt1 - t0) / dur * (right - left)
            y = top + (hi - note) / span * (bottom - top)
            visible.append((x0, x1, y, ch))
        notes = ensure(self._piano_pool["notes"],
                       lambda: c.create_rectangle(0, 0, 0, 0, outline="",
                                                  fill=DOS_LIGHTGRAY),
                       len(visible))
        for i, (x0, x1, y, ch) in enumerate(visible):
            c.coords(notes[i], x0, y, max(x0 + 1, x1), y + 2)
            c.itemconfigure(notes[i], fill=CH_COLORS[ch % 16], state="normal")
        for i in range(len(visible), len(notes)):
            c.itemconfigure(notes[i], state="hidden")
        if getattr(self, "_trim_piano_pool", False):
            keep = len(visible)
            for item in notes[keep:]:
                c.delete(item)
            self._piano_pool["notes"] = notes[:keep]
            self._trim_piano_pool = False

        # playhead
        if getattr(self, "piano_playhead", None) is None:
            self.piano_playhead = c.create_line(left, top, left, bottom,
                                                fill=DOS_WHITE, width=1)
        c.coords(self.piano_playhead, left, top, left, bottom)
        self._crt_lines(c)

    def _draw_regs(self):
        c = self.regs
        c.delete("all")
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        left, top = 38, 30
        gap = 16
        grid_w = max(80.0, w - left - 8)
        cw = grid_w / 16
        ch = max(4.0, (h - top - 14) / 16)
        cells = {}
        for port in (0,):
            gx = left + port * (grid_w + gap)
            c.create_text(gx, 6, text="OPM REGS  00-FF", anchor="nw",
                          fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 8))
            for r in range(16):
                c.create_text(4, top + r * ch + ch / 2, text=f"{r:02X}",
                              fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 7))
                if port == 1:
                    c.create_text(gx - 4, top + r * ch + ch / 2, text=f"{r:02X}",
                                  anchor="e", fill=DOS_DARKGRAY, font=(UI_FONT_FAMILY, 6))
            for col in range(16):
                c.create_text(gx + col * cw + cw / 2, top - 8,
                              text=f"{col:02X}", fill=DOS_LIGHTGRAY,
                              font=(UI_FONT_FAMILY, 6))
            for r in range(16):
                for col in range(16):
                    reg = (r << 4) | col
                    x = gx + col * cw
                    y = top + r * ch
                    cells[(port, reg)] = c.create_rectangle(
                        x, y, x + cw - 1, y + ch - 1,
                        outline=DOS_DARKGRAY, fill=DOS_BLACK)
        self.reg_cells = cells
        self.reg_geom = (left, top, cw, ch, gap, grid_w)
        self._refresh_regs()
        self._crt_lines(c)

    def _refresh_regs(self):
        if not hasattr(self, "reg_cells") or self.tap is None:
            return
        for (port, reg), val in list(self.tap.regs.items()):
            if not (0 <= reg < 256) or port not in (0, 1):
                continue
            rect = self.reg_cells.get((port, reg))
            if rect is None:
                continue
            level = min(255, val)
            self.regs.itemconfigure(rect, fill=dos_heat(level))

    def _on_tab(self, _event=None):
        if not hasattr(self, "notebook"):
            return
        idx = self.notebook.index("current")
        if idx == 0:
            self.root.after_idle(self._draw_regs)
        elif idx == 1:
            self.root.after_idle(self._draw_driver)
        elif idx == 2:
            self.root.after_idle(lambda: self._draw_work(force=True))
        elif idx == 3:
            self.root.after_idle(self._refresh_debug)

    def _driver_impl(self):
        if self.session is None:
            return None
        return getattr(self.session, "system", None)

    @staticmethod
    def _slot_rows(p):
        rows = []
        if p is None:
            return rows
        slots = getattr(p, "slots", []) or []
        vstates = getattr(p, "vstates", None)
        poly_lane = getattr(p, "poly_lane", {}) or {}
        lane_owner = {lane: key for key, lane in poly_lane.items()}
        for i, s in enumerate(slots[:10]):
            midi = getattr(s, "ch", getattr(s, "midi_ch", None))
            if midi is None and hasattr(s, "raw"):
                midi = getattr(s, "note", "-")
            if midi is None:
                midi = "-"
            # IBGM keeps the driver's internal channel number in ``note``;
            # ``raw`` is the real incoming MIDI note.
            note = getattr(s, "raw", None)
            if note is None:
                note = getattr(s, "note", 0)
            vel = getattr(s, "vel", getattr(s, "velocity", 0))
            level = getattr(s, "level", 0)
            phase = getattr(s, "phase", 0)
            prog = getattr(s, "prog", getattr(s, "program", 0x7F))
            alg = getattr(s, "alg", 0)
            tl = list(getattr(s, "tl", []) or [])
            # NECOPN only stores note/channel/active on Slot; the live
            # operator TL lives in VoiceState, and the voice holds algorithm.
            if vstates is not None and i < len(vstates):
                vs = vstates[i]
                if getattr(vs, "tl_base", None):
                    tl = list(vs.tl_base[:4])
                try:
                    alg = p.current_voice(i).head & 7
                except Exception:
                    pass
                if hasattr(p, "programs") and hasattr(s, "midi_ch"):
                    prog = p.programs[s.midi_ch & 0x0F]
            active = getattr(s, "active", None)
            if active is None:
                active = bool(getattr(s, "keyed", False) or note)
            src = lane_owner.get(i)
            # OPM：算法和 TL 直接读 tap 抓到的寄存器
            _tap = opm_ui_mod._current_tap
            if _tap is not None:
                _v = _tap.regs.get((0, 0x20 + i))
                if _v is not None:
                    alg = _v & 0x07
                tl = [_tap.regs.get((0, 0x40 + op * 8 + i), 0) for op in range(4)]
            rows.append({
                "slot": i, "midi": midi, "note": note, "vel": vel,
                "level": level, "phase": phase, "prog": prog,
                "alg": alg, "tl": tl, "borrowed": src is not None,
                "poly_src": src,
                "active": bool(active),
            })
        return rows

    def _draw_driver(self):
        c = self.driver
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        if self.session is None:
            return
        p = self._driver_impl()
        profile = getattr(self.cfg, "profile", "?")
        cols = (("slot", 26), ("MIDI", 30), ("note", 32), ("vel", 32),
                ("level", 52), ("phase", 42), ("prog", 38), ("on", 28))
        if not hasattr(self, "_driver_items"):
            c.delete("all")
            self._driver_items = {
                "title": c.create_text(6, 5, text="", anchor="nw",
                                       fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 7)),
                "headers": [],
                "rows": [],
                "footer": c.create_text(8, h - 14, text="", anchor="nw",
                                        fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 6)),
            }
            x = 8
            for name, width in cols:
                self._driver_items["headers"].append(
                    c.create_text(x, 26, text=name, anchor="nw",
                                  fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 6)))
                x += width
            for i in range(10):
                x = 8
                row = []
                for name, width in cols:
                    row.append(c.create_text(x, 44 + i * 16, text="", anchor="nw",
                                             fill=DOS_LIGHTGRAY,
                                             font=(UI_FONT_FAMILY, 7)))
                    x += width
                self._driver_items["rows"].append(row)
        items = self._driver_items
        c.coords(items["footer"], 8, h - 14)
        c.itemconfigure(items["title"],
                        text=f"DRIVER STATE — {profile}  (L3 model, not CPU)")
        rows = self._slot_rows(p)
        for i in range(10):
            row = items["rows"][i]
            if i >= len(rows):
                for item in row:
                    c.itemconfigure(item, text="", fill=DOS_LIGHTGRAY)
                continue
            r = rows[i]
            midi_txt = str(r["midi"]) + ("*" if r.get("borrowed") else "")
            vals = (f"{r['slot']:02d}", midi_txt, f"{r['note']:3d}",
                    f"{r['vel']:3d}", f"0x{r['level'] & 0xFFFF:04X}",
                    f"0x{r['phase'] & 0xFF:02X}", f"0x{r['prog'] & 0xFF:02X}",
                    "ON" if r["active"] else ".")
            color = DOS_BRIGHTGREEN if r["active"] else DOS_LIGHTGRAY
            for item, val in zip(row, vals):
                c.itemconfigure(item, text=val,
                                fill=color if val == "ON" else DOS_LIGHTGRAY)
        try:
            tick = getattr(p, "cur_tick", getattr(p, "tick", 0))
            t = getattr(p, "time", getattr(p, "t", 0.0))
            drum = getattr(p, "drum_velocity", None)
        except Exception:
            tick, t, drum = 0, 0.0, None
        extra = f"tick={tick}  time={float(t):.3f}s"
        if drum is not None:
            extra += f"  drum={drum}"
        c.itemconfigure(items["footer"], text=extra)
        self._crt_lines(c)

    @staticmethod
    def _work_values(p):
        vals = [0] * 512
        def put(addr, v):
            if 0 <= addr < 512:
                vals[addr] = int(v) & 0xFF
        if p is None:
            return vals
        rows = Visualizer._slot_rows(p)
        for r in rows:
            base = (r["slot"] & 0x0F) * 16
            put(base + 0, r["midi"] if isinstance(r["midi"], int) else 0)
            put(base + 1, r["note"])
            put(base + 2, r["vel"])
            put(base + 3, r["level"] & 0xFF)
            put(base + 4, (r["level"] >> 8) & 0xFF)
            put(base + 5, r["phase"])
            put(base + 6, r["prog"])
        midi = getattr(p, "midi", []) or []
        for ch, m in enumerate(midi[:16]):
            put(0x100 + ch, getattr(m, "prog", 0))
            put(0x110 + ch, getattr(m, "vol", 0))
        put(0x1F0, 0xAA)
        ti = getattr(p, "time", 0.0)
        put(0x1F1, int(float(ti) * 1000) & 0xFF)
        put(0x1F2, int(float(ti) * 1000) >> 8 & 0xFF)
        return vals

    def _draw_work(self, force: bool = False):
        c = self.work
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        if self.session is None:
            return
        now = time.monotonic()
        if not force and self.crt_on and now - self._work_last < 0.15:
            return
        self._work_last = now
        cols, rows = 32, 16
        x0, y0 = 28, 42
        cw = max(4.0, (w - x0 - 4) / cols)
        ch = max(4.0, (h - y0 - 4) / rows)
        geom = (w, h, x0, y0, cw, ch)
        if getattr(self, "_work_geom", None) != geom:
            c.delete("all")
            self._work_geom = geom
            self._work_cells = []
            self._work_row_labels = []
            self._work_col_labels = []
            c.create_text(6, 4, text="SYNTHETIC DRIVER WORK — not X68K RAM",
                          anchor="nw", fill=DOS_LIGHTGRAY,
                          font=(UI_FONT_FAMILY, 7))
            for r in range(rows):
                self._work_row_labels.append(
                    c.create_text(4, y0 + r * ch + ch / 2, text=f"{r:02X}",
                                  fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 6)))
            for col in range(cols):
                self._work_col_labels.append(
                    c.create_text(x0 + col * cw + cw / 2, y0 - 9,
                                  text=f"{col:02X}", fill=DOS_LIGHTGRAY,
                                  font=(UI_FONT_FAMILY, 5)))
            for r in range(rows):
                for col in range(cols):
                    x = x0 + col * cw
                    y = y0 + r * ch
                    self._work_cells.append(
                        c.create_rectangle(x, y, x + cw - 1, y + ch - 1,
                                           outline=DOS_DARKGRAY, fill=DOS_BLACK))
        vals = self._work_values(self._driver_impl())
        for idx, cell in enumerate(self._work_cells):
            c.itemconfigure(cell, fill=dos_heat(vals[idx]))
        self._crt_lines(c)

    def _scope_draw(self):
        c = self.scope
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        if not hasattr(self, "_scope_items"):
            c.delete("all")
            self._scope_items = {
                "title": c.create_text(6, 6, text="SCOPE", anchor="nw",
                                       fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 8)),
                "idle_line": c.create_line(0, h / 2, w, h / 2,
                                           fill=DOS_LIGHTGRAY, state="hidden"),
                "idle_text": c.create_text(w / 2, h / 2 - 10,
                                           text="audio idle — press Play",
                                           fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 9),
                                           state="hidden"),
                "halo": c.create_line(0, 0, 0, 0, fill=DOS_BLUE, width=3,
                                      stipple="gray25", state="hidden"),
                "red": c.create_line(0, 0, 0, 0, fill=DOS_RED, width=1,
                                     state="hidden"),
                "blue": c.create_line(0, 0, 0, 0, fill=DOS_BLUE, width=1,
                                      state="hidden"),
                "trace": c.create_line(0, 0, 0, 0, fill=DOS_BRIGHTCYAN, width=1,
                                       state="hidden"),
                "peak": c.create_text(w - 6, 6, text="", anchor="ne",
                                      fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 7)),
            }
        items = self._scope_items
        c.coords(items["title"], 6, 6)
        c.coords(items["peak"], w - 6, 6)
        if self._audio_snapshot.size < 2:
            c.itemconfigure(items["idle_line"], state="normal")
            c.coords(items["idle_line"], 0, h / 2, w, h / 2)
            c.itemconfigure(items["idle_text"], state="normal")
            c.coords(items["idle_text"], w / 2, h / 2 - 10)
            for name in ("halo", "red", "blue", "trace"):
                c.itemconfigure(items[name], state="hidden")
            c.itemconfigure(items["peak"], text="")
            self._crt_lines(c)
            return
        a = self._audio_snapshot
        mono = (a[0::2].astype(np.int32) + a[1::2].astype(np.int32)) / 2
        n = min(len(mono), 2048)
        if n < 2:
            return
        mono = mono[-n:]
        peak = int(np.abs(mono).max())
        scale = (h / 2 - 12) / max(1, peak)
        step = max(1, n // max(1, w - 8))
        pts = []
        for i in range(0, n, step):
            x = 4 + i / (n - 1) * (w - 8)
            y = h / 2 - mono[i] * scale
            pts.extend((x, y))
        c.itemconfigure(items["idle_line"], state="hidden")
        c.itemconfigure(items["idle_text"], state="hidden")
        c.itemconfigure(items["trace"], state="normal")
        c.coords(items["trace"], *pts)
        c.coords(items["halo"], *pts)
        c.itemconfigure(items["halo"], state="normal")
        if self.crt_on:
            blue = [v for x, y in zip(pts[0::2], pts[1::2]) for v in (x - 1, y)]
            red = [v for x, y in zip(pts[0::2], pts[1::2]) for v in (x + 1, y)]
            c.coords(items["blue"], *blue)
            c.coords(items["red"], *red)
            c.itemconfigure(items["blue"], state="normal")
            c.itemconfigure(items["red"], state="normal")
        else:
            c.itemconfigure(items["blue"], state="hidden")
            c.itemconfigure(items["red"], state="hidden")
        c.itemconfigure(items["peak"], text=f"peak {peak}")
        self._crt_lines(c)

    def _spectrum_draw(self):
        c = self.spectrum
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        if not hasattr(self, "_spectrum_items"):
            c.delete("all")
            self._spectrum_items = {
                "title": c.create_text(6, 6, text="SPECTRUM", anchor="nw",
                                       fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 8)),
                "idle": c.create_text(w / 2, h / 2, text="audio idle — press Play",
                                      fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 9),
                                      state="hidden"),
                "peak": c.create_text(w - 6, 6, text="", anchor="ne",
                                      fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 7)),
                "bars": [],
            }
            for i in range(64):
                self._spectrum_items["bars"].append(
                    c.create_rectangle(0, 0, 0, 0, outline="", fill=DOS_GREEN,
                                       state="hidden"))
        items = self._spectrum_items
        c.coords(items["title"], 6, 6)
        c.coords(items["peak"], w - 6, 6)
        c.coords(items["idle"], w / 2, h / 2)
        if self._audio_snapshot.size < 128:
            c.itemconfigure(items["idle"], text="audio idle — press Play",
                            state="normal")
            for bar in items["bars"]:
                c.itemconfigure(bar, state="hidden")
            c.itemconfigure(items["peak"], text="")
            self._crt_lines(c)
            return
        a = self._audio_snapshot
        left = a[0::2].astype(np.float32)
        right = a[1::2].astype(np.float32)
        mono = (left + right) / 2
        n = min(len(mono), 4096)
        if n < 64:
            return
        mono = mono[-n:]
        peak = float(np.abs(mono).max())
        if peak < 1.0:
            c.itemconfigure(items["idle"], text="no signal", state="normal")
            for bar in items["bars"]:
                c.itemconfigure(bar, state="hidden")
            self._crt_lines(c)
            return
        c.itemconfigure(items["idle"], state="hidden")
        mono = mono * np.hanning(n)
        spec = np.abs(np.fft.rfft(mono)) / max(1, n)
        bars = 64
        idx = np.linspace(0, len(spec) - 1, bars).astype(int)
        vals = spec[idx]
        mx = max(1e-9, float(vals.max()))
        for i, v in enumerate(vals):
            x0 = 4 + i * (w - 8) / bars
            x1 = 4 + (i + 1) * (w - 8) / bars - 1
            hh = (v / mx) ** 0.5 * (h - 26)
            ratio = i / max(1, bars - 1)
            if ratio < 0.25:
                col = DOS_GREEN
            elif ratio < 0.50:
                col = DOS_BRIGHTGREEN
            elif ratio < 0.75:
                col = DOS_YELLOW
            else:
                col = DOS_BRIGHTRED
            bar = items["bars"][i]
            c.coords(bar, x0, h - 4 - hh, x1, h - 4)
            c.itemconfigure(bar, fill=col, state="normal")
        c.itemconfigure(items["peak"], text=f"peak {int(peak)}")
        self._crt_lines(c)

    def _channel_activity(self):
        c = self.channels
        c.delete("all")
        w = max(1, c.winfo_width())
        for ch in range(16):
            x0 = ch * w / 16
            x1 = (ch + 1) * w / 16
            c.create_text((x0 + x1) / 2, 10, text=f"{ch}",
                          fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 8))
            c.create_rectangle(x0 + 2, 20, x1 - 2, 52,
                               outline=DOS_DARKGRAY, fill=DOS_BLACK)
            c.create_rectangle(x0 + 2, 55, x1 - 2, 66,
                               outline="", fill=DOS_BLACK)

    def _channel_slots(self):
        slots = [f"FM{i}" for i in range(8)]
        if getattr(self.cfg, "drums", "fm") != "fm":
            slots.append("DRUM")
        return slots

    def _channel_layout(self, slots):
        c = self.channels
        c.delete("all")
        self._ch_items = {}
        w = max(1, c.winfo_width())
        n = max(1, len(slots))
        for i, label in enumerate(slots):
            x0 = i * w / n
            x1 = (i + 1) * w / n
            c.create_text((x0 + x1) / 2, 9, text=label,
                          fill=DOS_LIGHTGRAY, font=(UI_FONT_FAMILY, 7))
            c.create_rectangle(x0 + 2, 19, x1 - 2, 52,
                               outline=DOS_DARKGRAY, fill=DOS_BLACK)
            led = c.create_rectangle(x0 + 5, 23, x1 - 5, 48,
                                     outline="", fill=DOS_BLACK)
            self._ch_items[label] = led

    def _scan_channels(self):
        """OPM：0x08 是键控寄存器（低 3 位通道，bit3-6 算子掩码，0=全放）。
        鼓来自 SSG/PCM/OKI，由 opm_ui 里挂的钩子记录时间戳。"""
        last = {}
        active = dict(self._fm_active)
        if self.tap is not None:
            for t, port, reg, val in self.tap.log:
                if reg == 0x08:
                    ch = val & 0x07
                    key = f"FM{ch}"
                    if val & 0x78:
                        last[key] = max(last.get(key, -1.0), t)
                        active[key] = True
                    else:
                        active[key] = False
            drum_t = opm_ui_mod.last_drum_time()
            if drum_t is not None and "DRUM" in self._ch_slots:
                last["DRUM"] = max(last.get("DRUM", -1.0), drum_t)
        return last, active

    def _refresh_channels(self, reset: bool = False):
        slots = self._channel_slots()
        if reset or slots != self._ch_slots or not self._ch_items:
            self._ch_slots = slots
            self._channel_layout(slots)
        last, active = self._scan_channels()
        self._fm_active = active
        self._last_channel_last = last
        now = self._pos() if (self.session is not None and self.session.playing) else (
            self.tap.time if self.tap is not None else self._pos())
        now = max(now, self._pos())
        for label, led in self._ch_items.items():
            if label.startswith("FM"):
                on = active.get(label, False)
                lt = last.get(label, -1.0)
                hot = max(0.0, 1.0 - (now - lt) / 0.50) if now >= lt else 0.0
                if on:
                    color = DOS_BRIGHTGREEN if hot else DOS_GREEN
                elif hot > 0:
                    color = DOS_GREEN
                else:
                    color = DOS_BLACK
            elif label in ("RHY", "DRUM"):
                lt = last.get(label, -1.0)
                hot = max(0.0, 1.0 - (now - lt) / 0.50) if now >= lt else 0.0
                color = DOS_RED if hot <= 0 else DOS_BRIGHTRED
            else:
                lt = last.get(label, -1.0)
                hot = max(0.0, 1.0 - (now - lt) / 0.50) if now >= lt else 0.0
                color = DOS_YELLOW if hot > 0 else DOS_BROWN

            self.channels.itemconfigure(led, fill=color)
        self._crt_lines(self.channels)

    def _pos(self) -> float:
        if self.session is None:
            return 0.0
        try:
            p = self.session.position
            if p is not None:
                self._last_pos = float(p)
        except Exception:
            pass
        return self._last_pos

    # -- refresh -----------------------------------------------------------
    def _follow_scroll(self, pos: float) -> bool:
        """Page-follow: let the playhead cross the view, then jump the view.

        Continuous centering made the playhead look frozen at 82% while only
        the X scrollbar moved. Page-follow keeps the playhead visibly moving:
        10% -> 95%, then the view jumps forward by 85%.
        """
        if not self.follow_var.get() or self.zoom <= 1.0001:
            return False
        old_t0 = self.view_t0
        t0, dur = self._view()
        if pos > t0 + dur * 0.95:
            self.view_t0 = pos - dur * 0.10
        elif pos < t0:
            self.view_t0 = pos - dur * 0.10
        else:
            return False
        self._clamp_view()
        return abs(self.view_t0 - old_t0) > 1e-9

    def _refresh(self):
        playing = False
        try:
            self._frame += 1
            frame = self._frame
            playing = bool(self.session is not None and self.session.playing)
            # 播完之后：循环就从头重建，不循环就停
            if (self.session is not None and self.session.playing
                    and self.session.finished):
                if self.loop_var.get():
                    try:
                        self.session.seek(0.0)
                        self._last_pos = 0.0
                        self._paused_pos = None
                        self._audio_snapshot = np.zeros(0, dtype=np.int16)
                        self._ch_last = {}
                        self._fm_active = {}
                        self._ui_dirty = True
                    except Exception as e:
                        self.status.config(text=f"loop failed: {e}")
                else:
                    self._stop()
                    self.root.after(33, self._refresh)
                    return
            if self._was_playing and not playing:
                self._ui_dirty = True
            self._was_playing = playing
            if self.session is not None and not playing and not self._ui_dirty:
                # Idle: do not rebuild/update canvas state every 33 ms. This
                # was a slow Tk/Tcl memory growth source when left on a song.
                self.root.after(500, self._refresh)
                return
            if self.session is not None:
                _cur = opm_ui_mod._current_tap
                if _cur is not None:
                    if self.tap is not _cur:
                        self.tap = _cur
                        self.tap.set_atten(self.cfg.ssg_atten_db, self.cfg.drum_atten_db)
                        self._apply_mute()
                if self.tap is not None and self.tap.audio.size:
                    if int(np.abs(self.tap.audio).max()) > 0:
                        self._audio_snapshot = self.tap.audio.copy()
                pos = self._pos()
                total = max(0.001, self.session.total_sec)
                if self._follow_scroll(pos):
                    # the viewport jumped a page; redraw notes/grid too
                    self._draw_piano()
                t0, dur = self._view()
                self._update_scrollbars()
                w = max(1, self.piano.winfo_width())
                x = 48 + (pos - t0) / dur * (w - 56)
                if hasattr(self, "piano_playhead"):
                    self.piano.coords(self.piano_playhead, x, 8, x,
                                      max(9, self.piano.winfo_height() - 24))
                # Normal mode is full 30 fps. CRT mode deliberately skips
                # visual frames to make room for the scanline/phosphor cost.
                skip = self.crt_on
                if (not skip) or frame % 2 == 0:
                    self._refresh_channels()
                tab = self.notebook.index("current")
                if tab == 0 and ((not skip) or frame % 2 == 0):
                    self._refresh_regs()
                elif tab == 1 and ((not skip) or frame % 3 == 0):
                    self._draw_driver()
                elif tab == 2 and ((not skip) or frame % 3 == 0):
                    self._draw_work()
                elif tab == 3 and frame % 3 == 0:
                    self._refresh_debug()
                if (not skip) or frame % 2 == 0:
                    self._scope_draw()
                if (not skip) or frame % 3 == 0:
                    self._spectrum_draw()
                if hasattr(self, "seek_var"):
                    self.seek_var.set(0.0 if total <= 0 else pos / total * 1000.0)
                if hasattr(self, "time_label"):
                    self.time_label.config(text=f"{pos:6.2f} / {total:6.2f}s")
                tap = self.tap
                audio_n = tap.audio.size if tap else 0
                audio_pk = int(np.abs(tap.audio).max()) if tap and audio_n else 0
                self.status.config(
                    text=f"{os.path.basename(self.cfg.midi)}  "
                         f"{self.cfg.profile}/{self.cfg.chip_mode}  "
                         f"{pos:6.2f}/{total:6.2f}s  "
                         f"{len(self.notes)} notes  "
                         f"{len(tap.log) if tap else 0} regs  "
                         f"audio {audio_n}/{audio_pk}"
                )
        except Exception as e:
            self.status.config(text=f"UI error: {e}")
        self._ui_dirty = False
        self.root.after(33 if playing else 500, self._refresh)


    def _toggle_crt(self):
        self._set_crt(not self.crt_on)

    def _set_crt(self, on: bool):
        self.crt_on = bool(on)
        self.crt_btn.config(text="[X] CRT" if self.crt_on else "[ ] CRT",
                            fg=DOS_WHITE if self.crt_on else DOS_LIGHTGRAY)
        self._redraw_crt_all()

    def _crt_lines(self, c):
        try:
            if not self.crt_on:
                c.delete("crt")
                c._crt_cache = None
                return
            w = max(1, c.winfo_width())
            h = max(1, c.winfo_height())
            # Reuse the scanline items while the canvas size is unchanged.
            # Recreating hundreds of Canvas items every frame is slow and
            # leaves Tcl/Tk memory growth over long playback.
            if getattr(c, "_crt_cache", None) == (w, h) and c.find_withtag("crt"):
                c.tag_raise("crt")
            else:
                c.delete("crt")
                for y in range(0, h, 3):
                    c.create_line(0, y, w, y, fill=DOS_BLACK, tags="crt")
                c.tag_raise("crt")
                c._crt_cache = (w, h)
            for item in c.find_all():
                if c.type(item) == "text":
                    c.tag_raise(item)
        except Exception:
            pass

    def _redraw_crt_all(self):
        if self.session is None:
            return
        self._draw_piano()
        self._refresh_channels(reset=True)
        self._draw_regs()
        if self.notebook.index("current") == 1:
            self._draw_driver()
        elif self.notebook.index("current") == 2:
            self._draw_work(force=True)
        self._scope_draw()
        self._spectrum_draw()

    def _on_close(self):
        self._stop()
        if self._export_cancel is not None:
            self._export_cancel.set()
        try:
            geometry = self.root.geometry()
        except Exception:
            geometry = self.settings.get("geometry", f"{self.W}x{self.H}")
        try:
            device_idx = self.device_combo.current()
        except Exception:
            device_idx = 0
        ui_config.save({
            "chip": self.chip_var.get(),
            "drums": self.drums_var.get(),
            "bank": self.bank_var.get(),
            "drum_dir": self.drum_path_var.get(),
            "oki_chip": self.oki_chip_var.get(),
            "oki_clock": _preset_of(self.oki_clock_var.get())[2],
            "translate": bool(self.translate_var.get()),
            "device": max(0, device_idx),
            "volume": float(self.volume_var.get()),
            "loop": bool(self.loop_var.get()),
            "follow": bool(self.follow_var.get()),
            "zoom": float(self.zoom),
            "geometry": geometry,
            "recent": self.recent[:10],
            "crt": bool(self.crt_on),
        })
        if self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass
        self.root.destroy()

    def _on_ssg_atten(self, value):
        v = max(0.0, float(value))
        self.cfg.ssg_atten_db = v
        if self.tap is not None:
            self.tap.set_atten(v, self.cfg.drum_atten_db)

    def _on_rhy_atten(self, value):
        v = max(0.0, float(value))
        self.cfg.drum_atten_db = v
        if self.tap is not None:
            self.tap.set_atten(self.cfg.ssg_atten_db, v)

    def _ssg_labels(self):
        return ("SSG6", "SSG7", "SSG8") if self.cfg.profile in ("necopn", "ibgm") \
            else ("SSG3", "SSG4", "SSG5")

    def _apply_mute(self):
        if self.tap is not None:
            self.tap.set_mute(self.mute, self.solo, self._ssg_labels())

    def _toggle_debug_mute(self, idx: int):
        slots = self._channel_slots()
        if 0 <= idx < len(slots):
            self._toggle_mute(slots[idx])

    def _toggle_debug_solo(self, idx: int):
        slots = self._channel_slots()
        if 0 <= idx < len(slots):
            self._toggle_solo(slots[idx])

    def _toggle_mute(self, key: str):
        if key in self.mute:
            self.mute.discard(key)
        else:
            self.mute.add(key)
        self._apply_mute()
        self._refresh_debug()

    def _toggle_solo(self, key: str):
        if key in self.solo:
            self.solo.discard(key)
        else:
            self.solo.add(key)
        self._apply_mute()
        self._refresh_debug()

    def _refresh_debug(self):
        if not self._debug_built:
            return
        if hasattr(self, "drum_mode_label"):
            self.drum_mode_label.config(text=str(getattr(self.cfg, "drums", "fm")))
        slots = self._channel_slots()
        rows = self._slot_rows(self._driver_impl())
        now = self._pos()
        for i in range(10):
            d = self.debug_labels.get(i)
            if d is None:
                continue
            if i >= len(slots):
                for name in ("key", "midi", "note", "vel", "prog", "alg", "tl", "lvl"):
                    d[name].config(text="")
                d["m"].config(text="[ ]", state="disabled")
                d["s"].config(text="[ ]", state="disabled")
                continue
            key = slots[i]
            r = rows[i] if i < len(rows) else {}
            d["key"].config(text=key)
            d["midi"].config(text=str(r.get("midi", "-")) + ("*" if r.get("borrowed") else ""))
            d["note"].config(text=f"{r.get('note', 0):3d}")
            d["vel"].config(text=f"{r.get('vel', 0):3d}")
            d["prog"].config(text=f"0x{r.get('prog', 0x7F) & 0xFF:02X}")
            d["alg"].config(text=f"{r.get('alg', 0)}")
            tl = r.get("tl") or []
            d["tl"].config(text="/".join(str(x) for x in tl[:4]) if tl else "-")
            if key in ("DRUM", "RHY") or key.startswith("SSG"):
                lt = getattr(self, "_last_channel_last", {}).get(key, -1.0)
                hot = max(0.0, 1.0 - (now - lt) / 0.5) if now >= lt else 0.0
                lvl = hot
            elif not r.get("active", False):
                lvl = 0.0
            elif tl:
                lvl = 1.0 - (sum(tl[:4]) / 4.0) / 127.0
            else:
                lvl = min(1.0, (r.get("level", 0) & 0x7F) / 127.0)
            d["lvl"].config(text="#" * max(0, min(6, int(round(lvl * 6)))))
            m_on = key in self.mute
            s_on = key in self.solo
            d["m"].config(text="[M]" if m_on else "[ ]",
                          bg=DOS_RED if m_on else DOS_LIGHTGRAY,
                          fg=DOS_WHITE if m_on else DOS_BLACK,
                          state="normal")
            d["s"].config(text="[S]" if s_on else "[ ]",
                          bg=DOS_YELLOW if s_on else DOS_LIGHTGRAY,
                          fg=DOS_BLACK,
                          state="normal")
        for bit, lab in enumerate(self.drum_labels):
            lt = self._drum_last.get(bit, -1.0)
            hot = max(0.0, 1.0 - (now - lt) / 0.5) if now >= lt else 0.0
            lab.config(fg=DOS_BRIGHTRED if hot > 0 else DOS_DARKGRAY)

    def _export_wav(self):
        self._start_export("wav")

    def _export_vgm(self):
        self._start_export("vgm")

    def _start_export(self, kind: str):
        if not self.cfg.midi:
            return
        if self._export_thread is not None and self._export_thread.is_alive():
            messagebox.showinfo("OPM-RT UI", "an export is already running")
            return
        if kind == "wav":
            path = filedialog.asksaveasfilename(defaultextension=".wav",
                                                filetypes=[("WAV", "*.wav")])
        else:
            path = filedialog.asksaveasfilename(defaultextension=".vgm",
                                                filetypes=[("VGM", "*.vgm")])
        if not path:
            return
        try:
            cfg = self._make_config(self.cfg.midi)
        except Exception as e:
            messagebox.showerror("OPM-RT UI", str(e))
            return
        tmp = ""
        if kind == "vgm":
            cfg.vgm_path = path
            f = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            f.close()
            tmp = f.name
        target = tmp if kind == "vgm" else path
        self._stop()
        self._export_kind = kind
        self._export_path = path
        self._export_tmp = tmp
        self._export_queue = queue.Queue()
        self._export_cancel = threading.Event()
        self._export_thread = threading.Thread(
            target=self._export_worker,
            args=(cfg, target, path, tmp, self._export_queue, self._export_cancel),
            daemon=True,
        )
        self.export_wav_btn.config(state="disabled")
        self.export_vgm_btn.config(state="disabled")
        self.export_progress.pack(side="right", padx=(4, 8))
        self.export_cancel_btn.pack(side="right", padx=4)
        self.export_cancel_btn.config(state="normal")
        self.export_progress["value"] = 0
        self.status.config(text=f"exporting {kind.upper()}…")
        self._export_thread.start()
        self.root.after(100, self._poll_export)

    @staticmethod
    def _export_worker(cfg, target, path, tmp, q, cancel):
        old_tap = opm_ui_mod._current_tap
        s = None
        ok = False
        try:
            s = Session(cfg)
            s.render_wav(target, progress=lambda p: q.put(("progress", p)),
                         cancel=cancel.is_set)
            ok = not cancel.is_set()
            s.close()
            s = None
            q.put(("done" if ok else "cancelled", path))
        except Exception as e:
            q.put(("error", str(e)))
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
            opm_ui_mod._current_tap = old_tap
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _poll_export(self):
        if self._export_queue is None:
            return
        finished = None
        while True:
            try:
                kind, value = self._export_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self.export_progress["value"] = max(0, min(100, float(value) * 100))
            else:
                finished = (kind, value)
                break
        if finished is not None:
            kind, value = finished
            self._finish_export()
            if kind == "error":
                self.status.config(text="export failed")
                messagebox.showerror("OPM-RT UI", value)
            elif kind == "cancelled":
                self.status.config(text="export cancelled")
                for pth in (value, self._export_path):
                    try:
                        if pth:
                            os.unlink(pth)
                    except OSError:
                        pass
            else:
                self.status.config(text=f"exported: {value}")
            return
        if self._export_thread is not None and self._export_thread.is_alive():
            self.root.after(100, self._poll_export)

    def _finish_export(self):
        self._export_thread = None
        self._export_queue = None
        self._export_cancel = None
        self.export_wav_btn.config(state="normal")
        self.export_vgm_btn.config(state="normal")
        self.export_progress.pack_forget()
        self.export_cancel_btn.pack_forget()
        self.export_cancel_btn.config(state="disabled")

    def _cancel_export(self):
        if self._export_cancel is not None:
            self._export_cancel.set()
            self.status.config(text="cancelling export…")
            self.export_cancel_btn.config(state="disabled")

def _default_drums() -> str:
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "drum_samples")
    return d if os.path.isdir(d) else ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"OPM-RT UI v{VERSION}")
    ap.add_argument("--version", action="version", version=f"OPM-RT UI {VERSION}")
    ap.add_argument("midi", nargs="?", default="")
    ap.add_argument("--chip", default=None, choices=("opm", "opp", "opz"))
    ap.add_argument("--drums", default=None,
                    choices=("fm", "ssg", "ssg-clean", "pcm", "oki"))
    ap.add_argument("--bank", default=None)
    ap.add_argument("--drum-dir", default=None)
    ap.add_argument("--volume", type=float, default=None)
    ap.add_argument("--selftest-audio", action="store_true")
    args = ap.parse_args(argv)

    if args.selftest_audio:
        import sounddevice as sd
        print("frozen:", getattr(sys, "frozen", False), flush=True)
        for i, d in enumerate(sd.query_devices()):
            print(i, d["name"], "out:", d["max_output_channels"], flush=True)
        print("default:", sd.default.device, flush=True)
        for dev in (None, 0):
            try:
                s = sd.OutputStream(device=dev, samplerate=48000, channels=2,
                                    dtype="int16", blocksize=256)
                print(f"device={dev}: OK", flush=True)
                s.close()
            except Exception as e:
                print(f"device={dev}: FAIL {e}", flush=True)
        return 0

    st = ui_config.load()
    builtin = opm_ui_mod._built_in_banks()
    bank = args.bank or st.get("bank") or (builtin[0] if builtin else "")
    cfg = Config(
        midi=args.midi,
        bank=bank,
        banks=[bank] if bank else list(builtin),
        chip=(args.chip or st.get("chip", "opm")),
        chip_mode=(args.chip or st.get("chip", "opm")),
        drums=(args.drums or st.get("drums", "fm")),
        drum_dir=(args.drum_dir if args.drum_dir is not None
                  else (st.get("drum_dir") or _default_drums())),
        oki_chip=st.get("oki_chip", "6295"),
        oki_clock=int(st.get("oki_clock", 1_056_000)),
        raw=not bool(st.get("translate", True)),
        profile="opm",
        volume=(args.volume if args.volume is not None
                else float(st.get("volume", 1.0))),
        loop=bool(st.get("loop", False)),
        device=int(st.get("device", 0) or 0),
    )
    _register_private_font()
    root = tk.Tk()
    Visualizer(root, cfg, st)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

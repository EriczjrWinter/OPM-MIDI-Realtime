# -*- coding: utf-8 -*-
"""Small separate config store for the experimental UI player (OPM edition)."""
from __future__ import annotations

import json
import os

APP_DIR = "OPM-RT-UI"
FILE = "ui_config.json"

DEFAULTS = {
    "chip": "opm",
    "drums": "fm",
    "bank": "",
    "drum_dir": "",
    "oki_chip": "6295",
    "oki_clock": 1056000,
    "translate": True,
    "device": 0,
    "volume": 1.0,
    "loop": False,
    "follow": True,
    "zoom": 1.0,
    "geometry": "1500x880",
    "recent": [],
    "crt": False,
}


def path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, APP_DIR, FILE)


def load() -> dict:
    data = dict(DEFAULTS)
    try:
        with open(path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            data.update({k: raw[k] for k in DEFAULTS if k in raw})
    except Exception:
        pass
    return data


def save(data: dict) -> None:
    p = path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        payload = {k: data.get(k, DEFAULTS[k]) for k in DEFAULTS}
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass

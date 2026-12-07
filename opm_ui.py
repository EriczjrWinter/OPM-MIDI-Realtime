# -*- coding: utf-8 -*-
"""把 OPNA-RT 的可视化 UI 接到 OPM 播放器上。

UI 原本假设：
  - `session.YmfmCore` 能被替换成一个 tap 工厂
  - core 的写寄存器是 write(port, reg, val)（OPNA 双端口）
  - Config 有 banks / profile / rhythm_dir / ssg_atten_db 等字段
  - Session 有 play() / playing / events / total_sec / profile

OPM 这边：
  - 核心是 OpmCore，write(reg, val) 单端口
  - Session 叫 start()，事件在 _events
所以这里做一层薄适配，UI 主体不用动。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

import player_session as ps
from core import OpmCore as _OpmCore


# ---------------------------------------------------------------------------
# 核心 tap：把寄存器写入和音频块留下来给 UI 看
# ---------------------------------------------------------------------------
class UiTapCore:
    def __init__(self, core):
        self.core = core
        self.time = 0.0
        self.log = []                    # [(time, port, reg, val)]
        self.regs = {}
        self.audio = np.zeros(0, dtype=np.int16)
        self.mute = set()
        self.solo = set()

    # UI 会调用这两个（OPNA 版本用来做 SSG/RHY 衰减）
    def set_atten(self, ssg_db: float, rhy_db: float) -> None:
        self.ssg_atten_db = max(0.0, float(ssg_db))
        self.rhy_atten_db = max(0.0, float(rhy_db))

    def set_mute(self, mute, solo, ssg_labels=("SSG0", "SSG1", "SSG2")) -> None:
        self.mute = set(mute)
        self.solo = set(solo)
        self.ssg_labels = tuple(ssg_labels)

    def _blocked(self, key: str) -> bool:
        if self.solo:
            return key not in self.solo
        return key in self.mute

    @staticmethod
    def _channel_of(reg: int, val: int) -> int | None:
        """OPM 的通道号：键控在 0x08 的低 3 位，其余 0x20-0xFF 都是 reg&7。"""
        if reg == 0x08:
            return val & 0x07
        if 0x20 <= reg <= 0xFF:
            return reg & 0x07
        return None

    def set_capture_time(self, seconds: float) -> None:
        self.time = float(seconds)

    # --- 核心代理 ---
    def write(self, *args) -> None:
        """OPM 驱动调用 write(reg, val)；UI 那边按 OPNA 习惯传 write(port, reg, val)。
        两种都接。"""
        if len(args) == 3:
            port, reg, val = args
        elif len(args) == 2:
            (reg, val), port = args, 0
        else:
            raise TypeError(f"write() 参数个数不对: {len(args)}")
        r = reg & 0xFF
        v = val & 0xFF
        # 静音/独奏：键控丢弃 + 算子 TL 拉到最轻
        ch = self._channel_of(r, v)
        if ch is not None and self._blocked(f"FM{ch}"):
            if r == 0x08 and (v & 0x78):
                return
            if 0x40 <= r <= 0x5F:
                v = 0x7F
        self.core.write(r, v)
        self.log.append((self.time, port & 1, r, v))
        if len(self.log) > 20000:
            del self.log[:10000]
        self.regs[(port & 1, r)] = v

    def read(self, port: int, reg: int) -> int:
        try:
            return int(self.core.read_status())
        except Exception:
            return 0

    def sample_rate(self) -> int:
        return self.core.sample_rate()

    def generate_into(self, n: int, buf) -> None:
        if n <= 0:
            return
        self.core.generate_into(n, buf)
        try:
            arr = np.ctypeslib.as_array(buf, shape=(2 * n,)).astype(np.int16, copy=True)
            if arr.size and int(np.abs(arr).max()) > 0:
                nz = np.flatnonzero(arr)
                if nz.size:
                    arr = arr[:min(arr.size, (int(nz[-1]) // 2 + 1) * 2)]
                self.audio = arr
        except Exception:
            pass

    def close(self) -> None:
        self.core.close()

    def __getattr__(self, name):
        return getattr(self.core, name)


_current_tap: UiTapCore | None = None


def _core_factory(*args, **kwargs):
    global _current_tap
    _current_tap = UiTapCore(_OpmCore(*args, **kwargs))
    return _current_tap


# ---------------------------------------------------------------------------
# 鼓的时间戳：SSG / PCM / OKI 都不走 OPM 寄存器，单独挂钩子
# ---------------------------------------------------------------------------
_drum_ts = 0.0


def _mark_drum() -> None:
    global _drum_ts
    if _current_tap is not None:
        _drum_ts = _current_tap.time


def last_drum_time() -> float | None:
    return _drum_ts if _drum_ts > 0 else None


def _install_hooks() -> None:
    try:
        import pcm_core
        if not getattr(pcm_core.PcmCore, "_uv_hooked", False):
            _orig = pcm_core.PcmCore.play

            def _play(self, *a, **k):
                _mark_drum()
                return _orig(self, *a, **k)

            pcm_core.PcmCore.play = _play
            pcm_core.PcmCore._uv_hooked = True
    except Exception:
        pass
    try:
        import oki_core
        if not getattr(oki_core.OkiChip, "_uv_hooked", False):
            _orig2 = oki_core.OkiChip.trigger

            def _trig(self, *a, **k):
                _mark_drum()
                return _orig2(self, *a, **k)

            oki_core.OkiChip.trigger = _trig
            oki_core.OkiChip._uv_hooked = True
    except Exception:
        pass
    try:
        import driver
        if not getattr(driver.OpmSystem, "_uv_hooked", False):
            _orig3 = driver.OpmSystem._play_ssg_drum

            def _ssg(self, *a, **k):
                _mark_drum()
                return _orig3(self, *a, **k)

            driver.OpmSystem._play_ssg_drum = _ssg
            driver.OpmSystem._uv_hooked = True
    except Exception:
        pass


_install_hooks()


# player_session.build() 里写的是 OpmCore(clock=..., flags=...)，运行时查全局名
ps.OpmCore = _core_factory


# ---------------------------------------------------------------------------
# Config：补上 UI 需要的字段
# ---------------------------------------------------------------------------
@dataclass
class Config(ps.Config):
    profile: str = "opm"          # UI 里当"模式"用
    chip_mode: str = "opm"
    banks: list = field(default_factory=list)
    rhythm_dir: str = ""          # UI 里的鼓目录
    ssg_atten_db: float = 0.0
    drum_atten_db: float = 0.0
    master_gain_db: float = 0.0
    ibgm_remap: str = "off"
    ibgm_poly: str = "off"
    vgm_path: str = ""


def _built_in_banks() -> list[str]:
    import glob
    import os

    here = os.path.dirname(os.path.abspath(__file__))
    out = []
    for name in ("FB01_GM_v7.opm", "FB01_GM_v4.opm", "TOUHOU_GM.opm",
                 "NECOPN_GM.opm", "TOUHOU_PC98.opm", "xg.opm"):
        p = os.path.join(here, name)
        if os.path.exists(p):
            out.append(p)
    extra = sorted(glob.glob(os.path.join(here, "*.opm")))
    for p in extra:
        if p not in out:
            out.append(p)
    return out


# ---------------------------------------------------------------------------
# Session：补 play() / playing / events / profile
# ---------------------------------------------------------------------------
class Session(ps.Session):
    def __init__(self, cfg):
        super().__init__(cfg)
        # UI 假设 Session(cfg) 之后 events / total_sec 就可用（OPNA 版就是这样的）
        self.build()
        self._built = True

    def build(self):
        super().build()
        self._built = True
        self.events = self._events

    @property
    def playing(self) -> bool:
        return getattr(self, "stream", None) is not None

    @property
    def profile(self) -> str:
        return "opm"

    def play(self):
        if not self._built:
            self.build()
        # stop()/pause() 会停掉 Engine 线程，但 Engine 的 _stop 事件不会复位，
        # 再用同一个 Engine 起线程会立刻退出（表现为"按播放没声"）。
        # 这里直接换一个新的 Engine，位置靠 _offset 接上。
        eng = self.engine
        alive = (eng is not None
                 and getattr(eng, "_thread", None) is not None
                 and eng._thread.is_alive())
        if not alive:
            if eng is not None:
                try:
                    eng.stop()
                except Exception:
                    pass
            if self.renderer is not None and self.core is not None:
                self._offset = self.renderer.frame / self.core.sample_rate()
                self.engine = ps.Engine(self.renderer, sr_out=48_000,
                                        blocksize=self.cfg.blocksize,
                                        target_blocks=6)
        if getattr(self, "stream", None) is None:
            self.start()

    def stop(self):
        super().stop()

    def render_wav(self, out_path: str, progress=None, cancel=None) -> dict:
        """UI 的导出线程用这个接口（OPNA 版的 Session 自带）。"""
        return ps.render_wav(self.cfg, out_path, progress=progress,
                             cancelled=cancel)

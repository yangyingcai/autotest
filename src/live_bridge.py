# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - LiveBridge (面板运行态 / 曲线分析 共用)
==========================================================
统一「读回总线帧 → 解码信号物理值」的公共逻辑:
  · msg_id_index(profile, msg_names)   报文ID → MessageDef(仅关心的报文)
  · decode_frames(profile, frames, want)  原始帧 → [{"key": "MSG|SIG", "v": 物理值}]

frames 约定: [[arb_id:int, hex_data:str, ts_us:int], ...]  (来自 CanSession.live_read)
  兼容 (arb_id, bytes, ts) 元组形式。
解码用 project_profile 的报文定义 + signal_catalog.extract_signal(Intel 位布局)。
"""
from __future__ import annotations

import logging
from typing import Iterable, List, Optional, Set

import signal_catalog as _sc

log = logging.getLogger("ic_popup.live_bridge")


def msg_id_index(profile, msg_names: Iterable[str]) -> dict:
    """{arb_id(int) → MessageDef}，只含關心報文。"""
    import project_profile as pp
    if profile is None:
        return {}
    names = set(msg_names or ())
    if not names:
        return {}
    try:
        defs = pp.load_message_defs(profile)
    except Exception as e:                        # noqa: BLE001
        log.warning("加载报文定义失败: %s", e)
        return {}
    out = {}
    for m in defs.values():
        if m.name in names:
            out[int(m.msg_id) & 0x1FFFFFFF] = m
    return out


def _normalize_frame(frame):
    """统一帧形式 → (arb_id, data(bytes)) 或 None"""
    if not isinstance(frame, (list, tuple)) or len(frame) < 2:
        return None
    try:
        arb = int(frame[0]) & 0x1FFFFFFF
    except (TypeError, ValueError):
        return None
    raw = frame[1]
    try:
        data = raw if isinstance(raw, (bytes, bytearray)) else \
            bytes.fromhex(str(raw))
    except Exception:                             # noqa: BLE001
        return None
    return arb, bytes(data)


def decode_frames(profile, frames, want: Optional[Set[str]] = None,
                  idx: Optional[dict] = None) -> List[dict]:
    """原始帧 → [{"key": "MSG|SIG", "v": float}]（按 want 过滤, want=None=全部）。"""
    out: List[dict] = []
    if not frames or profile is None:
        return out
    idx = idx or msg_id_index(profile, {
        str(k).split("|", 1)[0] for k in (want or ())})
    if not idx:
        return out
    meta_cache = {}
    for r in frames:
        nf = _normalize_frame(r)
        if nf is None:
            continue
        arb, data = nf
        msg = idx.get(arb)
        if msg is None:
            continue
        for sn in msg.signals:
            key = f"{msg.name}|{sn}"
            if want is not None and key not in want:
                continue
            meta = meta_cache.get(key)
            if meta is None:
                meta = _sc.find_signal(profile, msg.name, sn)
                meta_cache[key] = meta
            if not meta:
                continue
            v = _sc.extract_signal(data, meta)
            if v is None:
                continue
            out.append({"key": key, "v": v})
    return out

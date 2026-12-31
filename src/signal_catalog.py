# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 信号目录 (Signal Catalog)
==============================================
把项目 DBC/矩阵的信号元信息整理成前端「面板设计 / 曲线分析」用的目录:
  信号 → 报文(msg_id/周期/dlc)、位布局(start_bit/length/byte_order)、
  scale/offset、单位、min/max、值表(choices)、是否有符号

数据来源: project_profile._raw_msgdefs(profile)（项目矩阵 + DBC 合并）
按矩阵/DBC 文件 mtime 缓存，上传新文件后自动失效。

同时提供与 can_interface.pack_signals 对称的位级编解码:
  extract_signal(data, meta) / insert_signal(buf, meta, value)
"""
from __future__ import annotations

import logging
import math
import os
from typing import Optional

log = logging.getLogger("ic_popup.signal_catalog")

_CACHE: dict = {}


def _num(v, default):
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _choices(d: dict) -> list:
    ch = d.get("choices")
    if not isinstance(ch, dict) or not ch:
        return []
    out = []
    for k, v in ch.items():
        try:
            raw = int(k)
        except (TypeError, ValueError):
            continue
        out.append({"value": raw, "label": str(v)})
    out.sort(key=lambda x: x["value"])
    return out


def catalog(profile) -> dict:
    """返回 {"messages": [...], "signal_index": {...}}（按文件 mtime 缓存）。"""
    if profile is None:
        return {"messages": [], "signal_index": {}}
    try:
        import project_profile as pp
        raw = pp._raw_msgdefs(profile)
    except Exception as e:                        # noqa: BLE001
        log.warning("信号目录生成失败: %s", e)
        return {"messages": [], "signal_index": {}}

    mtx_path = dbc_path = ""
    try:
        mtx_path = profile.resolve_source(profile.sources.get("matrix") or "") or ""
        dbc_path = profile.resolve_source(profile.sources.get("dbc") or "dbc/active.dbc") or ""
    except Exception:                             # noqa: BLE001
        pass
    key = (profile.id, len(raw),
           os.path.getmtime(mtx_path) if mtx_path and os.path.isfile(mtx_path) else 0,
           os.path.getmtime(dbc_path) if dbc_path and os.path.isfile(dbc_path) else 0)
    hit = _CACHE.get(key)
    if hit is not None:
        return hit

    messages = []
    signal_index = {}
    for name in sorted(raw):
        d = raw.get(name) or {}
        try:
            mid = int(d.get("msg_id") or 0)
        except (TypeError, ValueError):
            mid = 0
        sigs = []
        for sn in sorted((d.get("signals") or {}).keys()):
            sd = d["signals"][sn]
            sigs.append({
                "name": sn,
                "start_bit": int(sd.get("start_bit", 0)),
                "length": int(sd.get("length", 1)),
                "scale": _num(sd.get("scale"), 1.0),
                "offset": _num(sd.get("offset"), 0.0),
                "init": sd.get("init", 0),
                "unit": str(sd.get("unit") or ""),
                "min": sd.get("min"),
                "max": sd.get("max"),
                "is_signed": bool(sd.get("is_signed")),
                "byte_order": str(sd.get("byte_order") or "little_endian"),
                "choices": _choices(sd),
            })
            signal_index.setdefault(sn, name)
        messages.append({
            "msg": name, "id": f"0x{mid:08X}", "msg_id": mid,
            "cycle_ms": int(d.get("cycle_ms") or 100),
            "dlc": int(d.get("dlc") or 8),
            "signals": sigs,
        })
    data = {"messages": messages, "signal_index": signal_index}
    _CACHE[key] = data
    return data


def find_signal(profile, msg_name: str, sig_name: str) -> Optional[dict]:
    """按 MSG_xxx + 信号名查元信息；未找到返回 None。"""
    cat = catalog(profile)
    for m in cat.get("messages", []):
        if m.get("msg") != msg_name:
            continue
        for s in m.get("signals", []):
            if s.get("name") == sig_name:
                return {**s, "msg": msg_name, "msg_id": m["msg_id"],
                        "cycle_ms": m["cycle_ms"], "dlc": m["dlc"]}
    return None


def decode_signal(raw_val: int, meta: dict) -> float:
    """raw 整数 → 物理值(scale/offset)。"""
    scale = _num(meta.get("scale"), 1.0) or 1.0
    offset = _num(meta.get("offset"), 0.0)
    v = raw_val * scale + offset
    if isinstance(v, float) and v.is_integer():
        return float(int(v))
    return round(v, 6)


def encode_signal(value: float, meta: dict) -> int:
    """物理值 → raw 整数(与 pack_signals 同语义)，按位宽/符号钳位。"""
    scale = _num(meta.get("scale"), 1.0) or 1.0
    offset = _num(meta.get("offset"), 0.0)
    length = max(1, int(meta.get("length", 1)))
    try:
        raw = int(round((float(value) - offset) / scale))
    except (TypeError, ValueError):
        raw = 0
    if bool(meta.get("is_signed")):
        lo = -(1 << (length - 1))
        hi = (1 << (length - 1)) - 1
    else:
        lo, hi = 0, (1 << length) - 1
    return max(lo, min(hi, raw))


def clamp_phys(value, meta: dict) -> float:
    """物理值按 min/max 钳位；没有范围原样返回。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(v) or math.isinf(v):
        return 0.0
    lo, hi = meta.get("min"), meta.get("max")
    try:
        if lo is not None and v < float(lo):
            v = float(lo)
        if hi is not None and v > float(hi):
            v = float(hi)
    except (TypeError, ValueError):
        pass
    return v


def extract_signal(data: bytes, meta: dict) -> Optional[float]:
    """从 CAN 帧 data 按位布局取 raw → 物理值。仅 Intel(小端)布局。"""
    bo = str(meta.get("byte_order") or "little_endian")
    if bo not in ("little_endian", "Intel Standard", "0", ""):
        return None
    start = int(meta.get("start_bit", 0))
    length = int(meta.get("length", 1))
    if start < 0 or length <= 0 or length > 64:
        return None
    raw = 0
    for i in range(length):
        bit_pos = start + i
        byte_idx, bit_in_byte = divmod(bit_pos, 8)
        if byte_idx >= len(data):
            return None
        if (data[byte_idx] >> bit_in_byte) & 1:
            raw |= (1 << i)
    if bool(meta.get("is_signed")) and length < 64 and (raw & (1 << (length - 1))):
        raw -= (1 << length)
    return decode_signal(raw, meta)


def insert_signal(buf: bytearray, meta: dict, value: float) -> None:
    """把物理值按位布局写入 buf（与 extract_signal 对称）。"""
    start = int(meta.get("start_bit", 0))
    length = int(meta.get("length", 1))
    raw = encode_signal(value, meta)
    if bool(meta.get("is_signed")):
        raw &= (1 << length) - 1
    for i in range(length):
        bit_pos = start + i
        byte_idx, bit_in_byte = divmod(bit_pos, 8)
        if byte_idx >= len(buf):
            break
        mask = 1 << bit_in_byte
        if raw & (1 << i):
            buf[byte_idx] |= mask
        else:
            buf[byte_idx] &= (~mask) & 0xFF

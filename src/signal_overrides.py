# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 信号手动修正(override)模块
=============================================
测试员在GUI用例清单中直接修改某步骤的模拟信号(报文/信号名/值)后,
以 case_id 为键保存到 config/signal_overrides.yaml, 运行用例时自动
覆盖导入用例的对应步骤(不改动 imported_*.yaml 原文件)。

文件格式:
overrides:
  IC常显-017:
    steps:
      1: {msg: MSG_18FF0F19, signal: CCU_ExtAmbT, value: 400}
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

import yaml

import runtime as _rt

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OVERRIDES_PATH = os.path.join(BASE, "config", "signal_overrides.yaml")

_MATRIX_CACHE = None


# ---------------------------------------------------------------- 读写

def load_overrides(path: Optional[str] = None) -> Dict[str, dict]:
    """读取全部用例的覆盖项 {case_id: {"steps": {int: {msg,signal,value}}}}"""
    p = path or OVERRIDES_PATH
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception:                             # noqa: BLE001
        return {}
    raw = data.get("overrides") or {}
    out: Dict[str, dict] = {}
    for case_id, ent in raw.items():
        if not isinstance(ent, dict):
            continue
        steps = {}
        for k, v in (ent.get("steps") or {}).items():
            try:
                idx = int(k)
            except (ValueError, TypeError):
                continue
            if isinstance(v, dict):
                steps[idx] = v
        if steps:
            out[str(case_id)] = {"steps": steps}
    return out


def _save_all(overrides: Dict[str, dict], path: Optional[str] = None) -> None:
    p = path or OVERRIDES_PATH
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _rt.atomic_write_yaml(
        p, {"overrides": overrides},
        header="# 信号手动修正: 在GUI用例清单中点击 ✎ 修改后自动写入\n")


def set_case_override(case_id: str, steps: List[dict],
                      path: Optional[str] = None) -> None:
    """保存某用例的修改项; steps=[{index, action?, expect?, msg?, signal?, value?}, ...]
    (文件锁 + 原子写, 多人同时修改不丢数据)"""
    p = path or OVERRIDES_PATH
    clean = {}
    for st in steps or []:
        try:
            idx = int(st.get("index"))
        except (ValueError, TypeError):
            continue
        entry = {}
        if "action" in st and st.get("action") is not None:
            entry["action"] = str(st.get("action"))
        if "expect" in st and st.get("expect") is not None:
            entry["expect"] = str(st.get("expect"))
        msg = str(st.get("msg", "") or "").strip()
        sig = str(st.get("signal", "") or "").strip()
        val = st.get("value")
        if msg or sig or str(val if val is not None else "").strip():
            entry.update({"msg": msg, "signal": sig, "value": val})
        if not entry:
            continue
        clean[idx] = entry
    with _rt.file_lock(p):
        all_ov = load_overrides(p)
        if not clean:
            all_ov.pop(case_id, None)
        else:
            all_ov[case_id] = {"steps": clean}
        _save_all(all_ov, p)


def clear_case_override(case_id: str, path: Optional[str] = None) -> None:
    p = path or OVERRIDES_PATH
    with _rt.file_lock(p):
        all_ov = load_overrides(p)
        if case_id in all_ov:
            all_ov.pop(case_id, None)
            _save_all(all_ov, p)


class OverridesStore:
    """按项目路径封装的覆盖项存储(GUI 使用)"""

    def __init__(self, path: str):
        self.path = path

    def load(self) -> Dict[str, dict]:
        return load_overrides(self.path)

    def set(self, case_id: str, steps: List[dict]) -> None:
        set_case_override(case_id, steps, self.path)

    def clear(self, case_id: str) -> None:
        clear_case_override(case_id, self.path)


# ---------------------------------------------------------------- 应用

def apply_to_case(case: dict, overrides: Optional[dict] = None) -> bool:
    """把覆盖项应用到用例步骤(原地修改)。返回是否命中覆盖。"""
    case_id = str(case.get("case_id", ""))
    ov = overrides if overrides is not None else load_overrides()
    ent = ov.get(case_id)
    if not ent:
        return False
    steps = case.get("steps") or []
    hit = False
    for idx, patch in ent.get("steps", {}).items():
        if idx < 1 or idx > len(steps):
            continue
        st = steps[idx - 1]
        # 人工验证点标记(manual)在编辑步骤文本后仍保留, 避免 runner 不再弹人工确认
        if st.get("manual") or "人工" in str(st.get("action", "")):
            st["manual"] = True
        if "action" in patch and patch.get("action") is not None:
            st["action"] = str(patch.get("action"))
        if "expect" in patch and patch.get("expect") is not None:
            st["expect"] = str(patch.get("expect"))
        msg = str(patch.get("msg", "") or "").strip()
        sig = str(patch.get("signal", "") or "").strip()
        val = patch.get("value")
        has_val = str(val if val is not None else "").strip() != ""
        if msg:
            st["msg"] = msg
        if sig:
            st["signal"] = sig
        if has_val:
            st["value"] = val
        # 三个字段齐全且原步骤不是tx(如被降级的人工等待) → 转为可发送tx步骤
        if msg and sig and has_val:
            st["op"] = "tx"
            st.pop("duration_ms", None)
        hit = True
    return hit


# ---------------------------------------------------------------- 矩阵兜底

def _matrix() -> dict:
    global _MATRIX_CACHE
    if _MATRIX_CACHE is None:
        try:
            import json
            p = _rt.resource_path("src", "can_matrix.json")
            with open(p, encoding="utf-8") as f:
                _MATRIX_CACHE = json.load(f)
        except Exception:                         # noqa: BLE001
            _MATRIX_CACHE = {"messages": {}, "signal_index": {}}
    return _MATRIX_CACHE


def _scale_offset(msg_name: str, sig_name: str, profile=None):
    """信号scale/offset: 项目档案(DBC/矩阵/内置) → popup_db内置 → 内置矩阵"""
    if profile is not None:
        try:
            import project_profile as pp
            meta = pp.signal_meta(profile, msg_name, sig_name)
            if meta:
                return (float(meta.get("scale", 1.0) or 1.0),
                        float(meta.get("offset", 0.0) or 0.0))
        except Exception:                         # noqa: BLE001
            pass
    try:
        from popup_db import MESSAGES as _BUILTIN
        m = _BUILTIN.get(msg_name)
        if m is not None and sig_name in m.signals:
            sd = m.signals[sig_name]
            return (float(getattr(sd, "scale", 1.0) or 1.0),
                    float(getattr(sd, "offset", 0.0) or 0.0))
    except Exception:                             # noqa: BLE001
        pass
    if msg_name.startswith("MSG_"):
        try:
            fid = int(msg_name[4:], 16)
        except ValueError:
            return 1.0, 0.0
        for d in _matrix().get("messages", {}).values():
            try:
                if int(str(d.get("msg_id", "0x0")), 16) != fid:
                    continue
            except ValueError:
                continue
            sd = (d.get("signals") or {}).get(sig_name)
            if sd:
                return (float(sd.get("scale", 1.0) or 1.0),
                        float(sd.get("offset", 0.0) or 0.0))
            break
    return 1.0, 0.0


def normalize_value(msg_name: str, sig_name: str, raw_text, profile=None):
    """GUI输入值 → 物理值(runner.tx_signal接收物理值):
    0x.. 视为raw原始值, 按scale/offset换算成物理值; 其余按物理值。"""
    t = str(raw_text).strip()
    if t.lower().startswith("0x"):
        scale, offset = _scale_offset(msg_name, sig_name, profile)
        phys = int(t, 16) * scale + offset
    else:
        phys = float(t)
    return int(phys) if float(phys).is_integer() else round(phys, 6)


def matrix_message_yaml(msg_name: str, profile=None) -> Optional[dict]:
    """按报文名 MSG_XXXXXXXX 生成yaml messages段定义(项目档案优先)"""
    if profile is not None:
        try:
            import project_profile as pp
            d = pp.resolve_message_yaml(profile, msg_name)
            if d:
                return d
        except Exception:                         # noqa: BLE001
            pass
    if not msg_name.startswith("MSG_"):
        return None
    try:
        fid = int(msg_name[4:], 16)
    except ValueError:
        return None
    for d in _matrix().get("messages", {}).values():
        try:
            if int(str(d.get("msg_id", "0x0")), 16) != fid:
                continue
        except ValueError:
            continue
        sigs = [{"name": sn, "start_bit": int(sd.get("start_bit", 0)),
                 "length": int(sd.get("length", 1)),
                 "scale": float(sd.get("scale", 1.0) or 1.0),
                 "offset": float(sd.get("offset", 0.0) or 0.0),
                 "init": 0}
                for sn, sd in (d.get("signals") or {}).items()]
        # 合并popup_db同名报文的自定义信号(矩阵中不存在)
        try:
            from popup_db import MESSAGES as _BUILTIN
            bm = _BUILTIN.get(msg_name)
            if bm is not None:
                have = {x["name"] for x in sigs}
                for sn, sd in bm.signals.items():
                    if sn not in have:
                        sigs.append({"name": sn, "start_bit": sd.start_bit,
                                     "length": sd.length, "scale": sd.scale,
                                     "offset": sd.offset, "init": 0})
        except Exception:                         # noqa: BLE001
            pass
        return {
            "name": msg_name,
            "msg_id": f"0x{fid:08X}",
            "cycle_ms": int(d.get("cycle_ms", 100) or 100),
            "dlc": int(d.get("dlc", 8) or 8),
            "signals": sigs,
        }
    return None

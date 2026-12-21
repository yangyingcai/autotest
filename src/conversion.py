# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 用例转换上下文与阈值换算
============================================
ConversionContext 把"当前项目"的数据源(别名/矩阵/DBC/报文定义/转换规则)
打包给导入器使用, 使导入转换不依赖任何硬编码项目数据:

    from project_profile import load_project
    from conversion import ConversionContext
    ctx = ConversionContext.from_profile(load_project())
    import_xlsx("用例.xlsx", ctx=ctx, ...)

无项目档案时 ConversionContext.from_builtin() 复用内置徐工数据(兼容旧行为)。

阈值写法换算: "模拟发送CCU_ExtAmbT ＞ 85℃" 按信号 scale/offset/位宽/范围
取"下一个可表示的物理值"(如 86), 生成真实 tx 步骤; 不可表示则返回原因转人工。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------- lite defs

@dataclass
class SigDefLite:
    name: str
    start_bit: int = 0
    length: int = 1
    scale: float = 1.0
    offset: float = 0.0
    init: int = 0


@dataclass
class MsgDefLite:
    name: str
    frame_id: int
    cycle_ms: int = 100
    dlc: int = 8
    signals: Dict[str, SigDefLite] = field(default_factory=dict)


# ---------------------------------------------------------------- threshold

_OP_NORM = {"＞": ">", "≥": ">=", "＜": "<", "≤": "<=",
            ">": ">", ">=": ">=", "<": "<", "<=": "<=",
            "≧": ">=", "≦": "<="}


def normalize_op(op: str) -> str:
    return _OP_NORM.get(str(op).strip(), str(op).strip())


def _clean_num(v: float):
    if isinstance(v, float) and abs(v - round(v)) < 1e-9:
        return int(round(v))
    return round(float(v), 6)


def resolve_threshold(meta: dict, op: str, threshold: float,
                      unit: str = "", rules: Optional[dict] = None) -> Tuple[Optional[float], str]:
    """按信号元信息把 '信号 op 阈值[单位]' 换算成可发送的物理值。
    返回 (value, "ok") 或 (None, 原因)。
    原因: unit_mismatch | threshold_unrepresentable | no_signal_meta
    """
    if not meta:
        return None, "no_signal_meta"
    rules = rules or {}
    op = normalize_op(op)
    if op not in (">", ">=", "<", "<="):
        return None, "threshold_unrepresentable"
    scale = float(meta.get("scale", 1.0) or 1.0)
    offset = float(meta.get("offset", 0.0) or 0.0)
    length = int(meta.get("length", 0) or 0)
    signed = bool(meta.get("signed", False))
    # 单位校验
    sig_unit = str(meta.get("unit") or "").strip()
    u = str(unit or "").strip()
    if u:
        ua = (rules.get("unit_aliases") or {})
        u = ua.get(u, u)
        su = ua.get(sig_unit, sig_unit)
        if su and su != u:
            return None, "unit_mismatch"
    # 物理范围: 以位宽可表示范围为硬边界(测试常故意发超规范范围的值,
    # 如 >85℃ 测仪表显示"--", 所以不把矩阵/DBC的 min/max 当硬边界)
    if length > 0:
        if signed:
            raw_lo, raw_hi = -(1 << (length - 1)), (1 << (length - 1)) - 1
        else:
            raw_lo, raw_hi = 0, (1 << length) - 1
        phys_min = raw_lo * scale + offset
        phys_max = raw_hi * scale + offset
    else:
        phys_min = meta.get("min")
        phys_max = meta.get("max")
    # 阈值 → raw 浮点
    if scale == 0:
        return None, "threshold_unrepresentable"
    r = (threshold - offset) / scale
    eps = 1e-9
    if op == ">":
        k = math.floor(r + eps) + 1
        while offset + k * scale <= threshold + 1e-12:
            k += 1
    elif op == ">=":
        k = math.ceil(r - eps)
        while offset + k * scale < threshold - 1e-12:
            k += 1
    elif op == "<":
        k = math.ceil(r - eps) - 1
        while offset + k * scale >= threshold - 1e-12:
            k -= 1
    else:  # "<="
        k = math.floor(r + eps)
        while offset + k * scale > threshold + 1e-12:
            k -= 1
    val = offset + k * scale
    if phys_min is not None and val < float(phys_min) - 1e-9:
        return None, "threshold_unrepresentable"
    if phys_max is not None and val > float(phys_max) + 1e-9:
        return None, "threshold_unrepresentable"
    return _clean_num(val), "ok"


_QTY_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*([^\d\s].*?)?\s*$")


def parse_quantity(text: str) -> Optional[Tuple[float, str]]:
    """'85℃' → (85.0, '℃'); '-40' → (-40.0, '')"""
    m = _QTY_RE.match(str(text or ""))
    if not m:
        return None
    try:
        v = float(m.group(1))
    except ValueError:
        return None
    return v, (m.group(2) or "").strip()


# ---------------------------------------------------------------- context

def _default_bg_rules() -> list:
    """无项目档案时的默认伴随报文规则(与 legacy 项目一致)"""
    try:
        import project_profile as pp
        return [dict(r) for r in pp.DEFAULT_BACKGROUND_TX]
    except Exception:                             # noqa: BLE001
        return []


class ConversionContext:
    """导入转换所需的全部项目数据(别名/矩阵/DBC/报文定义/规则)"""

    def __init__(self, aliases: Optional[dict] = None,
                 matrix: Optional[dict] = None, dbc=None,
                 msg_defs: Optional[dict] = None,
                 rules: Optional[dict] = None,
                 profile=None,
                 bg_rules: Optional[list] = None):
        self.aliases: Dict[str, Tuple[str, str]] = dict(aliases or {})
        self.matrix: dict = matrix or {"messages": {}, "signal_index": {}}
        self.dbc = dbc
        self.msg_defs: Dict[str, dict] = msg_defs or {}
        self.rules: dict = rules or {}
        self.profile = profile
        self.bg_rules: list = list(bg_rules or [])

    def background_msgs(self, module: str, case_name: str,
                        case_id: str = "") -> List[str]:
        """该用例需伴随持续发送的报文(project.yaml: background_tx 规则)"""
        if not self.bg_rules:
            return []
        try:
            import project_profile as pp
            return pp.match_background_msgs(self.bg_rules, module, case_name,
                                            case_id)
        except Exception:                         # noqa: BLE001
            return []

    # ---- 构造 ----
    @classmethod
    def from_profile(cls, profile) -> "ConversionContext":
        import project_profile as pp
        return cls(
            aliases=pp.load_aliases(profile),
            matrix=pp.load_matrix(profile),
            dbc=pp.load_dbc(profile),
            msg_defs=pp._raw_msgdefs(profile),
            rules=pp.load_conversion_rules(profile),
            profile=profile,
            bg_rules=pp.load_background_rules(profile),
        )

    @classmethod
    def from_builtin(cls, dbc_path: Optional[str] = None) -> "ConversionContext":
        """无项目档案时的兜底: 内置徐工 ALIAS / can_matrix / popup_db"""
        aliases = {}
        try:
            from generate_from_xlsx import ALIAS
            aliases = dict(ALIAS)
        except Exception:                         # noqa: BLE001
            pass
        matrix = {"messages": {}, "signal_index": {}}
        try:
            import json
            import runtime as _rt
            p = _rt.resource_path("src", "can_matrix.json")
            with open(p, encoding="utf-8") as f:
                matrix = json.load(f)
        except Exception:                         # noqa: BLE001
            pass
        dbc = None
        if dbc_path:
            try:
                from dbc_importer import parse_dbc
                dbc = parse_dbc(dbc_path)
            except Exception:                     # noqa: BLE001
                dbc = None
        msg_defs: Dict[str, dict] = {}
        try:
            from popup_db import MESSAGES as _B
            for name, m in _B.items():
                msg_defs[name] = {
                    "name": name, "msg_id": m.msg_id,
                    "cycle_ms": m.cycle_ms, "dlc": m.dlc,
                    "signals": {sn: {"start_bit": sd.start_bit,
                                     "length": sd.length,
                                     "scale": float(sd.scale or 1.0),
                                     "offset": float(sd.offset or 0.0),
                                     "init": getattr(sd, "init", 0)}
                                for sn, sd in m.signals.items()},
                }
        except Exception:                         # noqa: BLE001
            pass
        # 矩阵信号并入 msg_defs
        for mn, md in (matrix.get("messages") or {}).items():
            try:
                fid = int(str(md.get("msg_id", "0x0")), 16)
            except ValueError:
                continue
            name = f"MSG_{fid:08X}"
            ent = msg_defs.setdefault(name, {"name": name, "msg_id": fid,
                                             "cycle_ms": md.get("cycle_ms", 100),
                                             "dlc": md.get("dlc", 8),
                                             "signals": {}})
            for sn, sd in (md.get("signals") or {}).items():
                ent["signals"].setdefault(sn, {
                    "start_bit": int(sd.get("start_bit", 0)),
                    "length": int(sd.get("length", 1)),
                    "scale": float(sd.get("scale", 1.0) or 1.0),
                    "offset": float(sd.get("offset", 0.0) or 0.0),
                    "init": sd.get("init", 0)})
        if dbc is not None:
            for m in dbc.messages.values():
                name = f"MSG_{m.frame_id:08X}"
                ent = msg_defs.setdefault(name, {"name": name, "msg_id": m.frame_id,
                                                 "cycle_ms": m.cycle_ms or 100,
                                                 "dlc": m.dlc or 8, "signals": {}})
                for sn, sd in m.signals.items():
                    ent["signals"][sn] = {"start_bit": sd.start_bit,
                                          "length": sd.length,
                                          "scale": float(sd.scale or 1.0),
                                          "offset": float(sd.offset or 0.0),
                                          "init": 0,
                                          "unit": sd.unit,
                                          "min": sd.minimum, "max": sd.maximum}
        return cls(aliases=aliases, matrix=matrix, dbc=dbc,
                   msg_defs=msg_defs, rules={},
                   bg_rules=list(_default_bg_rules()))

    # ---- 查询 ----
    def msg_def(self, msg_name: str) -> Optional[dict]:
        return self.msg_defs.get(msg_name or "")

    def signal_meta(self, msg_name: str, sig_name: str) -> Optional[dict]:
        d = self.msg_defs.get(msg_name or "")
        if not d:
            return None
        sd = d["signals"].get(sig_name)
        if not sd:
            return None
        out = dict(sd)
        # DBC 额外元信息(unit/min/max/signed)
        if self.dbc is not None:
            try:
                m = re.match(r"MSG_([0-9A-Fa-f]+)", msg_name or "")
                if m:
                    dm = self.dbc.by_id.get(int(m.group(1), 16))
                    if dm and sig_name in dm.signals:
                        ds = dm.signals[sig_name]
                        if ds.minimum is not None and out.get("min") is None:
                            out["min"] = ds.minimum
                        if ds.maximum is not None and out.get("max") is None:
                            out["max"] = ds.maximum
                        if ds.unit and not out.get("unit"):
                            out["unit"] = ds.unit
            except Exception:                     # noqa: BLE001
                pass
        return out

    def signals_of(self, msg_name: str) -> List[str]:
        d = self.msg_defs.get(msg_name or "")
        return list(d["signals"].keys()) if d else []

    def register_msg_def(self, mid_hex: str, name: str, dbc_out: Optional[dict]) -> None:
        """把报文定义(优先项目DBC/矩阵/内置)登记到 dbc_out(导入产物用)"""
        if dbc_out is None or name in dbc_out:
            return
        try:
            fid = int(str(mid_hex), 16)
        except (ValueError, TypeError):
            return
        d = self.msg_defs.get(name)
        if d is not None:
            dbc_out[name] = MsgDefLite(
                name=name, frame_id=int(d.get("msg_id", fid)),
                cycle_ms=int(d.get("cycle_ms") or 100),
                dlc=int(d.get("dlc") or 8),
                signals={sn: SigDefLite(name=sn, **{k: sd.get(k, dv)
                                                    for k, dv in
                                                    (("start_bit", 0), ("length", 1),
                                                     ("scale", 1.0), ("offset", 0.0),
                                                     ("init", 0))})
                         for sn, sd in d["signals"].items()})
            return
        # 按ID在 DBC / 矩阵里找
        dm = None
        if self.dbc is not None:
            dm = self.dbc.by_id.get(fid)
        if dm is not None:
            dbc_out[name] = MsgDefLite(
                name=name, frame_id=dm.frame_id, cycle_ms=int(dm.cycle_ms or 100),
                dlc=int(dm.dlc or 8),
                signals={sn: SigDefLite(name=sn, start_bit=sd.start_bit,
                                        length=sd.length, scale=float(sd.scale or 1.0),
                                        offset=float(sd.offset or 0.0))
                         for sn, sd in dm.signals.items()})
            return
        for mn, md in (self.matrix.get("messages") or {}).items():
            try:
                if int(str(md.get("msg_id", "0x0")), 16) != fid:
                    continue
            except ValueError:
                continue
            dbc_out[name] = MsgDefLite(
                name=name, frame_id=fid, cycle_ms=int(md.get("cycle_ms", 100) or 100),
                dlc=int(md.get("dlc", 8) or 8),
                signals={sn: SigDefLite(name=sn,
                                        start_bit=int(sd.get("start_bit", 0)),
                                        length=int(sd.get("length", 1)),
                                        scale=float(sd.get("scale", 1.0) or 1.0),
                                        offset=float(sd.get("offset", 0.0) or 0.0),
                                        init=sd.get("init", 0))
                         for sn, sd in (md.get("signals") or {}).items()})
            return

    def find_msg_for_signal(self, sig: str) -> Tuple[str, str]:
        """仅按信号名找报文: 项目DBC → 项目矩阵 → msg_defs扫描; 返回 (msg_name, sig) 或 ('', sig)"""
        if self.dbc is not None:
            try:
                hits = self.dbc.find_by_signal(sig)
            except Exception:                     # noqa: BLE001
                hits = []
            if hits:
                dm, _ds = hits[0]
                return f"MSG_{dm.frame_id:08X}", sig
        mname = (self.matrix.get("signal_index") or {}).get(sig)
        if mname:
            md = (self.matrix.get("messages") or {}).get(mname) or {}
            try:
                fid = int(str(md.get("msg_id", "0x0")), 16)
                return f"MSG_{fid:08X}", sig
            except ValueError:
                pass
        for name, d in self.msg_defs.items():
            if sig in d["signals"]:
                return name, sig
        return "", sig

    def matrix_msg_by_signal(self, sig: str) -> Optional[Tuple[str, str]]:
        """矩阵兜底: 信号 → (msg_name, 矩阵报文名) 或 None"""
        mname = (self.matrix.get("signal_index") or {}).get(sig)
        if not mname:
            return None
        md = (self.matrix.get("messages") or {}).get(mname) or {}
        try:
            fid = int(str(md.get("msg_id", "0x0")), 16)
        except ValueError:
            return None
        return f"MSG_{fid:08X}", mname

    def message_yaml_for(self, msg_name: str) -> Optional[dict]:
        d = self.msg_defs.get(msg_name or "")
        if not d:
            return None
        return {
            "name": msg_name,
            "msg_id": f"0x{int(d.get('msg_id', 0)):08X}",
            "cycle_ms": int(d.get("cycle_ms") or 100),
            "dlc": int(d.get("dlc") or 8),
            "signals": [{"name": sn, "start_bit": sd["start_bit"],
                         "length": sd["length"], "scale": sd["scale"],
                         "offset": sd["offset"], "init": sd.get("init", 0)}
                        for sn, sd in d["signals"].items()],
        }

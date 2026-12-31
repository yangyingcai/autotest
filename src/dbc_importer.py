# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - DBC导入解析与用例交叉验证模块
================================================
功能:
  1. DBC导入解析(cantools): Message/Signal→ 名称/ID/周期/起始位/长度/
     因子/偏移/最小最大值/单位, 与框架popup_db的MessageDef对齐
  2. 用例-DBC交叉验证: 导入的xlsx用例(tx步骤: 报文/信号/值)逐条对照DBC——
     ① 报文ID在DBC中是否存在
     ② 信号在该报文中是否存在
     ③ 用例值是否在信号物理范围内(min/max, 含因子换算)
     ④ 位宽能否容纳raw值
     验证结果分三级: OK / WARN(值超物理范围但位宽够) / FAIL(报文/信号不存在)
  3. CLI自检: python dbc_importer.py <dbc路径> [--verify-yaml cases/xxx.yaml]

产出: DbcDatabase(messages dict) + verify_cases() 供gui_server/xlsx_importer调用
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

log = __import__("logging").getLogger("ic_popup.dbc")


# ---------------------------------------------------------------- 数据结构

@dataclass
class DbcSignal:
    name: str
    start_bit: int
    length: int
    scale: float = 1.0
    offset: float = 0.0
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    unit: str = ""
    is_float: bool = False
    is_signed: bool = False
    byte_order: str = "little_endian"
    choices: Dict[int, str] = field(default_factory=dict)


@dataclass
class DbcMessage:
    name: str
    frame_id: int
    cycle_ms: Optional[int] = None
    dlc: int = 8
    extended: bool = True
    signals: Dict[str, DbcSignal] = field(default_factory=dict)

    def has_signal(self, name: str) -> bool:
        return name in self.signals


@dataclass
class DbcDatabase:
    path: str = ""
    messages: Dict[str, DbcMessage] = field(default_factory=dict)       # by name
    by_id: Dict[int, DbcMessage] = field(default_factory=dict)          # by frame id

    @property
    def message_count(self) -> int:
        return len(self.messages)

    @property
    def signal_count(self) -> int:
        return sum(len(m.signals) for m in self.messages.values())

    def find_by_signal(self, sig_name: str) -> List[Tuple[DbcMessage, DbcSignal]]:
        """信号名 → [(报文, 信号)] (信号可出现在多个报文)"""
        out = []
        for m in self.messages.values():
            if m.has_signal(sig_name):
                out.append((m, m.signals[sig_name]))
        return out


# ---------------------------------------------------------------- 解析

def parse_dbc(path: str) -> DbcDatabase:
    """cantools解析DBC → DbcDatabase"""
    import cantools
    db = cantools.database.load_file(path)
    dbc = DbcDatabase(path=path)
    for m in db.messages:
        dm = DbcMessage(
            name=m.name,
            frame_id=m.frame_id,
            cycle_ms=m.cycle_time,
            dlc=m.length,
            extended=m.is_extended_frame,
        )
        for s in m.signals:
            choices: Dict[int, str] = {}
            raw_choices = getattr(s, "choices", None)
            if raw_choices:
                for k, v in raw_choices.items():
                    try:
                        choices[int(k)] = str(v)
                    except (TypeError, ValueError):
                        continue
            dm.signals[s.name] = DbcSignal(
                name=s.name,
                start_bit=s.start,
                length=s.length,
                scale=float(s.scale or 1.0),
                offset=float(s.offset or 0.0),
                minimum=s.minimum,
                maximum=s.maximum,
                unit=s.unit or "",
                is_float=bool(getattr(s, "is_float", False)),
                is_signed=bool(getattr(s, "is_signed", False)),
                byte_order=str(getattr(s, "byte_order", "little_endian") or
                               "little_endian"),
                choices=choices,
            )
        dbc.messages[dm.name] = dm
        dbc.by_id[dm.frame_id] = dm
    return dbc


# ---------------------------------------------------------------- 交叉验证

@dataclass
class VerifyResult:
    case_id: str
    total_tx: int = 0
    ok: int = 0
    warn: int = 0
    fail: int = 0
    details: List[dict] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.fail:
            return "FAIL"
        if self.warn:
            return "WARN"
        return "OK"

    def to_dict(self) -> dict:
        return {"case_id": self.case_id, "status": self.status,
                "total_tx": self.total_tx, "ok": self.ok,
                "warn": self.warn, "fail": self.fail,
                "details": self.details}


def verify_tx_step(dbc: DbcDatabase, msg: str, signal: str,
                   value: float) -> Tuple[str, str]:
    """单个tx步骤对照DBC → (级别, 说明)
    级别: OK / WARN(值超物理范围) / FAIL(报文或信号不存在, 位宽溢出)
    msg: 框架报文名 MSG_<hex>"""
    m = re.match(r"MSG_([0-9A-Fa-f]+)", msg or "")
    frame_id = int(m.group(1), 16) if m else None

    dm = dbc.by_id.get(frame_id) if frame_id else None
    if dm is None:
        # 报文名匹配(大小写/0x前缀差异兜底)
        dm = dbc.messages.get(msg)
    if dm is None:
        return "FAIL", f"报文 {msg} 不在DBC中"
    if not dm.has_signal(signal):
        return "FAIL", f"信号 {signal} 不在DBC报文 {dm.name}(0x{dm.frame_id:X}) 中"
    ds = dm.signals[signal]
    # 物理值范围检查
    if ds.minimum is not None and value < ds.minimum - 1e-9:
        return "WARN", (f"值{value} < 物理最小{ds.minimum} "
                        f"({signal}, raw位宽{ds.length}bit)")
    if ds.maximum is not None and value > ds.maximum + 1e-9:
        return "WARN", (f"值{value} > 物理最大{ds.maximum} "
                        f"({signal}, raw位宽{ds.length}bit)")
    # raw位宽检查: raw = (value-offset)/scale
    raw = (value - ds.offset) / (ds.scale or 1.0)
    max_raw = (1 << ds.length) - 1 if not ds.is_float else float("inf")
    if raw > max_raw or raw < 0:
        return "FAIL", (f"raw值{raw:g} 超出{ds.length}bit无符号范围(0~{max_raw}) "
                        f"({signal} in {dm.name})")
    return "OK", f"{signal}={value:g} ∈ {dm.name}(0x{dm.frame_id:X}) ✓"


def verify_cases(dbc: DbcDatabase, cases: List[dict]) -> List[VerifyResult]:
    """批量验证导入用例(框架格式: steps含op=tx) → 逐用例VerifyResult"""
    results = []
    for c in cases:
        vr = VerifyResult(case_id=c.get("case_id", "?"))
        for st in c.get("steps", []):
            if st.get("op") != "tx":
                continue
            vr.total_tx += 1
            level, detail = verify_tx_step(dbc, st.get("msg", ""),
                                           st.get("signal", ""),
                                           float(st.get("value", 0)))
            if level == "OK":
                vr.ok += 1
            elif level == "WARN":
                vr.warn += 1
            else:
                vr.fail += 1
            if level != "OK":
                vr.details.append({"step": st.get("action", ""),
                                   "level": level, "detail": detail})
        results.append(vr)
    return results


# ---------------------------------------------------------------- 模块划分

def guess_module(case_name: str, case_id: str = "") -> str:
    """按用例名称推断功能模块（xlsx导入用例的模块归类）"""
    n = case_name or ""
    rules = [
        ("断电", "电源/断电"), ("热失控", "电源/断电"),
        ("跛行", "跛行"), ("水壶", "冷却系统"), ("电机过温", "电机"),
        ("电机", "电机"), ("变速箱", "变速箱"), ("变速", "变速箱"),
        ("差速锁", "差速锁"), ("胎压", "胎压"), ("TPMS", "胎压"),
        ("地理围栏", "定位/围栏"), ("超速", "超速"),
        ("钥匙", "钥匙/IMMO"), ("IMMO", "钥匙/IMMO"), ("防盗", "钥匙/IMMO"),
        ("EPB", "EPB/驻车"), ("驻车", "EPB/驻车"),
        ("ABS", "ABS/ESC"), ("ESC", "ABS/ESC"), ("制动", "ABS/ESC"),
        ("转向", "转向/EPS"), ("EPS", "转向/EPS"), ("DEPS", "转向/EPS"),
        ("空调", "空调/EAC"), ("EAC", "空调/EAC"),
        ("BMS", "BMS"), ("绝缘", "BMS"),
        ("DCDC", "DCDC"), ("TMS", "TMS"), (" Timer", "提醒类"),
        ("提醒", "提醒类"), ("保养", "提醒类"),
        ("故障码", "故障码类"), ("故障", "故障类"),
    ]
    for kw, mod in rules:
        if kw in n:
            return mod
    return "其他/通用"


# ---------------------------------------------------------------- CLI

def _cli() -> int:
    import sys
    import json
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    dbc = parse_dbc(sys.argv[1])
    print(f"DBC解析OK: {dbc.message_count}报文 / {dbc.signal_count}信号 ← {dbc.path}")
    if "--verify-yaml" in sys.argv:
        import yaml
        yp = sys.argv[sys.argv.index("--verify-yaml") + 1]
        data = yaml.safe_load(open(yp, encoding="utf-8")) or {}
        results = verify_cases(dbc, data.get("cases", []))
        n_ok = sum(1 for r in results if r.status == "OK")
        n_w, n_f = sum(1 for r in results if r.status == "WARN"), \
                   sum(1 for r in results if r.status == "FAIL")
        print(f"用例交叉验证: {len(results)}条 → OK {n_ok} / WARN {n_w} / FAIL {n_f}")
        for r in results:
            if r.status != "OK":
                print(f"  [{r.status}] {r.case_id}: " +
                      "; ".join(d["detail"][:60] for d in r.details[:2]))
        # 信号覆盖统计
        hit = sum(1 for r in results if r.ok > 0)
        print(f"含DBC命中tx步骤的用例: {hit}/{len(results)}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_cli())

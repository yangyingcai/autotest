# -*- coding: utf-8 -*-
"""
从《徐工IC报警弹窗测试用例_新.xlsx》自动生成自动化资产
========================================================
输入:
  1. 用例xlsx (222条用例: 用例行+步骤行)
  2. CAN矩阵 can_matrix.json (E20_VP1 xlsx解析产物, 位级布局)

输出:
  1. src/popup_db.py          — 弹窗规则库 (报文定义+触发规则, 矩阵布局优先)
  2. cases/auto_*.yaml        — 自动化用例 (全部222条映射为步骤原语)
  3. reports/signal_coverage.md — 信号覆盖报告 (矩阵命中/别名/未命中清单)

用法: python generate_from_xlsx.py [用例xlsx路径]
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict

import openpyxl
import yaml

SRC = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SRC)
CAN_MATRIX = os.path.join(SRC, "can_matrix.json")

# ---------------------------------------------------------------- 别名映射
# 用例xlsx逻辑信号名 → CAN矩阵真实信号名（已逐个核对矩阵xlsx得出）
# 布局(start_bit/length)以矩阵为准; 别名未列出的信号 → 用例定义布局+标注。
ALIAS = {
    # CCU 0x18F345D0 (矩阵: CCU_CruiseSts)
    "CCU_VehFltLvl":  ("CCU_VehFltLvl",  "0x18F345D0"),
    "CCU_SpdLmtFail": ("CCU_SpdLimFailSts", "0x18F348D0"),      # 矩阵在0x18F348D0, 用例写0x18F345D0
    "CCU_VehSpd":     ("CCU_VehSpd",     "0x18FEF100"),
    "CCU_LimpSts":    ("CCU_LimpSts",    "0x18F348D0"),          # 矩阵实际在0x18F348D0(用例写0x18F345D0)
    # 差速锁 0x18F34ED0 (矩阵: CCU_DftlLockAdEgy)
    "CCU_WhlDftlLockSts":       ("CCU_WhlDftlLockSts", "0x18F34ED0"),
    "CCU_WhlDftlLockFlt":       ("CCU_WhlDftlLockErrorSts", "0x18F34ED0"),
    "CCU_WhlDftlLockShiftWarn": ("CCU_WhlDftlLockShiftWarn", "0x18F34ED0"),
    "CCU_ShiftFailrMsg":        ("CCU_ShiftFailrMsg", "0x18F34ED0"),
    # EPB 0x18FE1250 (矩阵: EPB_EPBS1)
    "EPB_WarmingStatus": ("EPB_WarmingStatus", "0x18FE1250"),   # 矩阵无同名, 保留用例布局
    "EPB_FuncLimit":     ("EPB_LowPreRelParkLimit", "0x18FE1250"),
    "EPB_SysFlt":        ("EPB_SysFlt", "0x18FE1250"),          # 保留用例布局
    # BMS 0x18FF06F3 (矩阵: BMS_StsMsg)
    "BMS_FaultLev":        ("BMS_BMSFltLvl", "0x18FF06F3"),
    "BMSFltCode":          ("BMS_BMSFltCode", "0x18FF06F3"),
    "BMS_OvrTmpWarn":      ("BMS_OvrTmpWarn", "0x18FF06F3"),    # 保留
    "BMS_ThermRunawaySt":  ("BMS_ThermRunawaySt", "0x18FF06F3"),
    "BMS_InsuFlt":         ("BMS_InsuFlt", "0x18FF06F3"),
    "BMS_ExtPwrSpySt":     ("BMS_ExtPwrSpySt", "0x18FF06F3"),
    # 电机/电控故障码
    "MTR_FltWarn":    ("MCUM_Fault_LevMCUM", "0x18FF11F0"),
    "MTR_OvrTmpWarn": ("MCUM_Mot_HiTemp_FlgMCUM", "0x18FF12F0"),
    "FaultCode":      ("TMS_FaultCode", "0x18FF0E3A"),           # TMS
    "FaultLev":       ("MCUR_Fault_LevMCUR", "0x18FF21F1"),
    "FltLvl":         ("RCDM_GearRFltLvl", "0x18FF0B03"),
    "CCU_GbxFltlvl":  ("RCDM_GearMFltLvl", "0x18FF0A03"),
    "DCDCFltCod":     ("DCDC_DCDCFltCod", "0x18FF21A0"),
    "DEPSFltCod":     ("DEPS_DEPSFltCod", "0x18FF16A9"),
    "EACFltCod":      ("EAC_EACFltCod", "0x18FF23A2"),
    "EPSFltCod":      ("EPS_EPSFltCod", "0x18FF22A1"),
    # 钥匙/IMMO 0x18FF8000 (矩阵无此报文; 真实信号在BDM_KeySt/BDM_DoorSt)
    "KeyLowBattWarn": ("BDM_KeyBattLoWarn", "0x18A12721"),
    "KeyAwayWarn":    ("BDM_KeyNotInCarWarn", "0x18A12721"),
    "IMMO_AuthFail":  ("BDM_IMMOWarn", "0x18F66321"),
    "KeyInsertSt":    ("KeyInsertSt", "0x18FF8000"),             # 矩阵无, 保留
    # 地理围栏
    "GeoFenceWarn":  ("TBOX_GeographicfenceNoti", "0x18F481FB"),
    "RemoteHVLock":  ("RemoteHVLock", "0x18FEBF00"),             # 保留
    # ADAS
    "FCS_ADASLDSHandsOffWarn": ("IDD_ADASLDSHandsOffWarn", "0x18FFD02A"),
    "TSR_WarnSign":  ("FCS_TSRWarnReq", "0x18FFD02A"),           # 近似: TSR报警请求
    "ACC_TakeOverReq": ("ACC_TakeOverReq", "0x18FEF100"),        # 保留(矩阵无)
    "ACC_FltExit":   ("ACC_FltExit", "0x18FEF100"),              # 保留
    # DMS (矩阵: IDCU_AVM_FUSE 0x18FF0717)
    "DMS_FatigueLvl":      ("IDCU_DMSAlrmLvl", "0x18FF0717"),
    "DMS_DistractionLvl":  ("IDCU_DMSDistractionWarn", "0x18FF0717"),
    # 水壶液位 (矩阵: TMS_LowLiquidLevelWarn@0x18FF0D3A 近似)
    "CCU_WtrKettleFltLvl": ("CCU_WtrKettleFltLvl", "0x18F345D0"),  # 保留
    # TPMS 0x18FEF433 (矩阵有TPMS_TireSt但信号组织不同, 保留用例布局)
    "TPMS_FastLeak": ("TPMS_FastLeak", "0x18FEF000"),
    "TPMS_SensorLost": ("TPMS_SensorLost", "0x18FEF000"),
    "TPMS_LowBatt": ("TPMS_LowBatt", "0x18FEF000"),
    "TPMS_PressureAbnormal": ("TPMS_PressureAbnormal", "0x18FEF000"),
    "TPMS_HighTemp": ("TPMS_HighTemp", "0x18FEF000"),
    # 灯光/保养/其他 (矩阵无对应报文, 保留用例布局)
    "LampFltSt": ("LampFltSt", "0x18FF00E0"),
    "PosLampNotOffWarn": ("PosLampNotOffWarn", "0x18FF00E0"),
    "MntRemind": ("MntRemind", "0x18FF0000"),
    "TimerRemind": ("TimerRemind", "0x18FF0000"),
    "DM1_ABS_ESC": ("ABS_ESC_MalfunctionIndcrLamp", "0x18FECA0B"),
    "CCU_LimpSts_REAL": ("CCU_LimpSts", "0x18F348D0"),   # 矩阵实际位置(用例写在0x18F345D0)
}

# 默认布局（矩阵/别名都取不到时: byte0起, 长度按触发值位宽估计）
def default_layout(trigger) -> dict:
    t = int(trigger) if trigger is not None else 1
    for bits in (1, 2, 3, 4, 8, 12, 16):
        if t < (1 << bits):
            break
    return {"start_bit": 0, "length": bits, "scale": 1.0, "offset": 0.0, "init": 0}


# ---------------------------------------------------------------- 用例解析

def parse_cases(xlsx_path: str) -> list:
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    ws = wb["IC报警弹窗"]
    cases, cur = [], None
    for row in ws.iter_rows(min_row=9, max_col=13, values_only=True):
        a, b, c, d, e, f, g, h, i = row[:9]
        if c == "用例":
            cur = {
                "req": str(b or "").strip(), "name": str(d or "").strip(),
                "method": str(e or "").strip(), "pre": str(f or ""),
                "level": str(g or "").strip(), "strategy": str(h or ""),
                "steps": [],
            }
            cases.append(cur)
        elif c == "步骤" and cur is not None:
            cur["steps"].append({"action": str(h or ""), "expect": str(i or "")})
    return cases


# ---------------------------------------------------------------- 规则提取

def extract_pre_signals(pre: str):
    """前提条件 → [(msg_id, sig_name, cycle_ms), ...]（兼容 DM1解析(SPN/FMI) 写法）"""
    return [(m.group(1).upper(), m.group(2), int(m.group(3)))
            for m in re.finditer(r"(0x[0-9A-Fa-f]{8})，([\w][\w()/.]*[\w)]|[\\w]+)，周期(\d+)ms", pre)]


def extract_triggers(steps):
    """从N类步骤提取 (信号, 触发值, 弹窗文字, 时长ms) 列表

    覆盖写法:
      1.CCU_VehFltLvl = 0x4                → 值触发
      1.DM1_ABS_ESC = 非零故障码            → 非零触发(取1)
      1.CCU_LimpSts = 0x1 + 提示"跛行模式"持续 → 持续显示(duration=0)
    """
    out = []
    for st in steps:
        m = re.match(r"\d+\.([\w]+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)", st["action"])
        if m:
            val = int(m.group(2), 0)
        else:
            m2 = re.match(r"\d+\.([\w]+)\s*=\s*非零", st["action"])
            if not m2:
                continue
            m, val = m2, 1                 # 非零故障码 → 用1代表
        # 期望文字: 提示"xxx"3s / 提示“xxx”持续（兼容全角引号）
        Q = r'["“](.+?)["”]'
        e = re.search(r'提示' + Q + r'(\d+)s', st["expect"])
        if e:
            text, dur = e.group(1), int(e.group(2)) * 1000
        else:
            e2 = re.search(r'提示' + Q + r'(持续|一直)', st["expect"])
            if e2:
                text, dur = e2.group(1), 0          # 持续显示
            else:
                e3 = re.search(r'提示' + Q, st["expect"])
                if e3:
                    text, dur = e3.group(1), 3000   # 未标时长→默认3s
                else:
                    continue
        out.append({"signal": m.group(1), "value": val, "text": text, "duration_ms": dur})
    return out


def case_type_of(name: str) -> str:
    if "--信号丢失" in name:
        return "A"
    if "--IGN" in name:
        return "P"
    if "--配置字" in name:
        return "C"
    return "N"


# ---------------------------------------------------------------- 生成 popup_db.py

def ensure_alias_msgs(msgs, matrix) -> None:
    """为别名重定向的目标报文注册兜底定义（矩阵布局优先, 否则默认布局）"""
    for logic, (real, mid) in ALIAS.items():
        if mid.startswith("0x") or mid.startswith("0X"):
            mn = f"MSG_{mid[2:].upper()}"
        else:
            continue
        mname = matrix["signal_index"].get(real)
        layout = None
        if mname:
            m = matrix["messages"][mname]
            if m["msg_id"].upper() == mid.upper():
                layout = m["signals"][real]
        if layout is None:
            layout = {"start_bit": 0, "length": 2, "scale": 1.0, "offset": 0.0, "init": 0}
        msgs.setdefault(mn, {"msg_id": mid.upper(), "cycle_ms": 100, "signals": {}})
        msgs[mn]["signals"].setdefault(real, dict(layout))


def build_db(cases, matrix) -> tuple:
    msgs: dict = {}        # msg_name -> {msg_id, cycle, signals}
    rules: dict = {}       # "Msg.Sig(@val)" -> rule
    coverage = {"matrix_exact": [], "alias": [], "fallback": []}

    # 收集全部前提条件声明的信号（全局合法信号白名单）
    declared = set()
    for c in cases:
        for _mid, s, _cyc in extract_pre_signals(c["pre"]):
            declared.add(s)
    declared |= set(ALIAS.keys())

    # 1) 全部用例收集触发规则（N类为基准, A/P/C类同信号步骤共用规则;
    #    各自触发步骤同样可解析出 触发值/文字/时长）
    for c in cases:
        pre_sigs = extract_pre_signals(c["pre"])
        sig2msg = {s: (mid, cyc) for mid, s, cyc in pre_sigs}
        for t in extract_triggers(c["steps"]):
            sig = t["signal"]
            if sig not in declared and sig not in sig2msg:
                continue          # 步骤文本噪声(如"先发送CCU_xxx"), 不是信号置值
            real, alias_src = ALIAS.get(sig, (sig, None))
            if alias_src:         # 别名重定向: 报文ID以矩阵真实位置为准
                mid = alias_src
            else:
                mid = sig2msg.get(sig, ("", 100))[0]
            cyc = sig2msg.get(sig, ("", 100))[1] or 100
            if not mid:
                continue          # 无法定位报文（如Ant工作台的残留文本）
            # 矩阵布局
            layout = None
            mname = matrix["signal_index"].get(real)
            if mname and matrix["messages"][mname]["msg_id"].upper() == mid.upper():
                layout = matrix["messages"][mname]["signals"][real]
                coverage["matrix_exact"].append(f"{sig}→{real}@{mid}")
            elif ALIAS.get(sig):
                coverage["alias"].append(f"{sig}→{real}@{mid}")
                if mname:
                    layout = matrix["messages"][mname]["signals"][real]
            if layout is None:
                layout = default_layout(t["value"])
                coverage["fallback"].append(f"{sig}@{mid} (用例默认布局)")
            msg_name = f"MSG_{mid[2:]}"                      # MSG_18F345D0
            if msg_name not in msgs:
                msgs[msg_name] = {"msg_id": mid, "cycle_ms": cyc, "signals": {}}
            if real not in msgs[msg_name]["signals"]:
                msgs[msg_name]["signals"][real] = dict(layout)
            # 规则键: 多值枚举信号(同信号多规则)带@val
            rule_key = f"{msg_name}.{real}"
            exists = [k for k in rules if k.split("@")[0] == rule_key]
            rk = f"{rule_key}@{t['value']}" if exists else rule_key
            if rk in rules and rules[rk]["text"] != t["text"]:
                # 数据冲突: 同信号同值在xlsx中对应不同弹窗文字 →
                # 保留首条, 记录冲突（真实IC对同一触发只能有一种响应）
                coverage.setdefault("conflict", []).append(
                    f"{rk}: '{rules[rk]['text']}' vs '{t['text']}' ({c['name']})")
                continue
            rules[rk] = {
                "msg": msg_name, "signal": real, "trigger": t["value"],
                "text": t["text"], "duration_ms": t["duration_ms"],
                # 持续显示类(跛行等): CAN超时后仍一直显示(规范:跛行例外)
                "persist_on_timeout": t["duration_ms"] == 0,
                "cycle_ms": cyc, "logic_name": sig,
            }
    ensure_alias_msgs(msgs, matrix)

    # 3) 全量兜底: 前提条件声明过的所有报文必须注册（防YAML引用未注册报文崩溃）
    for c in cases:
        for mid, s, cyc in extract_pre_signals(c["pre"]):
            mn = f"MSG_{mid[2:].upper()}"
            msgs.setdefault(mn, {"msg_id": mid.upper(), "cycle_ms": cyc,
                                 "signals": {}})
    # 2) DM1类兜底: 前提条件声明过但无规则归属的报文（"DM1解析"信号）
    #    注册默认信号 DM1_FAULT（触发规则由对应N类用例的"非零故障码"步骤给出）
    for c in cases:
        for mid, s, cyc in extract_pre_signals(c["pre"]):
            if s.startswith("DM1解析"):     # 含 DM1解析 / DM1解析(SPN/FMI) 写法
                mn = f"MSG_{mid[2:].upper()}"
                msgs.setdefault(mn, {"msg_id": mid.upper(), "cycle_ms": cyc,
                                     "signals": {}})
                if "DM1_FAULT" not in msgs[mn]["signals"]:
                    # 矩阵同ID报文的MalfunctionIndcrLamp位布局优先
                    lay = {"start_bit": 6, "length": 2, "scale": 1.0,
                           "offset": 0.0, "init": 0}
                    for mname, md in matrix["messages"].items():
                        if md["msg_id"].upper() == mid.upper():
                            cand = [v for k, v in md["signals"].items()
                                    if "Malfunction" in k or "MIL" in k.upper()]
                            if cand:
                                lay = cand[0]
                            break
                    msgs[mn]["signals"]["DM1_FAULT"] = dict(lay)
    return msgs, rules, coverage


PY_HDR = '''# -*- coding: utf-8 -*-
"""
IC_AUTOTEST - 弹窗/信号数据库 (自动生成, 勿手改)
====================================================
由 generate_from_xlsx.py 从《徐工IC报警弹窗测试用例_新.xlsx》+ E20 CAN矩阵生成。
信号布局: 优先CAN矩阵(can_matrix.json)位定义; 未覆盖项用默认布局(见signal_coverage.md)。
重新生成: python generate_from_xlsx.py
"""
from can_interface import MessageDef, SignalDef

'''

PY_RULES_HDR = '''
# key: "报文名.信号名" 或 "报文名.信号名@触发值"（多值枚举展开）
# trigger: 触发值; text: 弹窗文字; duration_ms: 0=持续显示
POPUP_RULES = {
'''


def emit_db_py(msgs, rules, alias_rev) -> str:
    out = [PY_HDR, "MESSAGES = {"]
    for mn, d in sorted(msgs.items()):
        out.append(f'    "{mn}": MessageDef(')
        out.append(f'        name="{mn}", msg_id=int("{d["msg_id"]}", 16),')
        out.append(f'        cycle_ms={d["cycle_ms"]}, extended=True,')
        out.append('        signals={')
        for sn, sd in sorted(d["signals"].items()):
            out.append(f'            "{sn}": SignalDef(start_bit={sd["start_bit"]}, '
                       f'length={sd["length"]}, scale={sd.get("scale", 1.0)}, '
                       f'offset={sd.get("offset", 0.0)}, init={sd.get("init", 0)}),')
        out.append('        },')
        out.append('    ),')
    out.append("}")
    out.append(PY_RULES_HDR)
    for rk, r in sorted(rules.items()):
        out.append(f'    "{rk}": {{')
        out.append(f'        "trigger": {r["trigger"]}, "text": "{r["text"]}",')
        out.append(f'        "duration_ms": {r["duration_ms"]}, "priority": 0,'
                   f' "fault_list": False,')
        out.append(f'        "logic_name": "{r["logic_name"]}",')
        out.append('    },')
    out.append("}")
    out.append('''

ALIAS = {
    # 逻辑信号名 → 矩阵真实信号名（生成时核对）
''')
    for k, v in sorted(alias_rev.items()):
        out.append(f'    "{k}": "{v}",')
    out.append("}")
    out.append('''

def rules_for_simulator() -> dict:
    """生成模拟器策略表（含多值枚举展开与CAN周期）"""
    out = {}
    for key, r in POPUP_RULES.items():
        msg_name, sig = key.split("@", 1)[0].split(".", 1)
        cycle = MESSAGES[msg_name].cycle_ms
        out[key] = {
            "msg": msg_name, "signal": sig,
            "trigger": r["trigger"], "text": r["text"],
            "duration_ms": r["duration_ms"], "cycle_ms": cycle,
        }
    return out
''')
    return "\n".join(out)


# ---------------------------------------------------------------- 用例YAML生成

def yaml_step(op, action, **kw) -> dict:
    st = {"op": op, "action": action}
    st.update({k: v for k, v in kw.items() if v is not None})
    return st


DUR_MAP = {"3s": 3000, "15s": 15000}


def build_case_yaml(c, msgs, rules, seq_no: int) -> dict:
    """单条xlsx用例 → 自动化YAML结构"""
    name = c["name"]
    ctype = case_type_of(name)
    pre_sigs = extract_pre_signals(c["pre"])
    sig2msg = {}
    for mid, s, cyc in pre_sigs:
        real = ALIAS.get(s, (s, mid))[0]
        sig2msg[s] = (f"MSG_{mid[2:]}", real)

    def msg_of(sig):
        """逻辑信号 → (矩阵报文名, 真实信号名); 别名重定向报文ID"""
        if sig in ALIAS:
            real, mid = ALIAS[sig]
            return f"MSG_{mid[2:]}", real
        return sig2msg.get(sig, (None, None))

    steps = []
    case_meta = {
        "case_id": f"IC报警弹窗-{seq_no:03d}",
        "name": name, "type": ctype, "level": c["level"] or "P1",
        "strategy": c["strategy"],
    }
    ev_n = 0
    for st in c["steps"]:
        act, exp = st["action"], st["expect"]
        # -- 解析各类步骤文本 → 原语 --
        m = re.match(r"\d+\.([\w]+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)", act)
        if not m:      # 范围写法 0x1~0x7 / 1~7 → 取首值
            m = re.match(r"\d+\.([\w]+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)~", act)
        if not m:      # 非零故障码写法（DM1类）→ value视作"1"
            m = re.match(r"\d+\.([\w]+)\s*=\s*非零", act)
            if m:
                m = re.match(r"\d+\.([\w]+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)",
                             m.group(0).replace("非零", "0x1"))
        m_cancel = re.match(r"\d+\.([\w]+)\s*=\s*[=≠]", act) or \
                   re.match(r"\d+\.([\w]+)\s*=\s*≠", act)
        m_timeout = re.search(r"报文(0x[0-9A-Fa-f]+)(?:/0x[0-9A-Fa-f]+)?超时\s*[＜<]\s*(\d+)ms", act)
        m_timeout_over = re.search(r"报文(0x[0-9A-Fa-f]+)(?:/0x[0-9A-Fa-f]+)?超时\s*[≥>]\s*(\d+)ms", act)
        m_ign_on = re.match(r"\d+\.IGN ON", act)
        m_ign_off = re.match(r"\d+\.IGN OFF", act) or "IGN OFF" in act
        m_text = re.search(r'提示"(.+?)"(\d+)s', exp)
        is_cancel_exp = "取消弹窗" in exp
        is_keep_exp = "保持弹窗显示" in exp
        is_off_exp = "消失" in exp and "3s" not in exp
        no_popup_exp = "不显示" in exp or "不响应" in exp
        dur = int(m_text.group(2)) * 1000 if m_text else (3000 if m_text else None)

        if m_ign_off and "模式" not in act:
            steps.append(yaml_step("ign_off", act))
            continue
        if m_ign_on:
            steps.append(yaml_step("ign_on", act))
            continue
        if m_timeout or m_timeout_over:
            mid_found = (m_timeout or m_timeout_over).group(1).upper()
            mn = f"MSG_{mid_found[2:]}"
            # 步骤文本报文ID可能与N类基础弹窗实际报文不一致(用例笔误/旧矩阵)
            # → 优先本用例前提条件声明的报文（触发信号真实所在）
            if mn not in msgs and pre_sigs:
                base_mid = pre_sigs[0][0].upper()
                mn = f"MSG_{base_mid[2:]}"
            wait = int((m_timeout or m_timeout_over).group(2))
            if m_timeout:      # <阈值: 停发窗口取 min(阈值60%, 3s自然到时前) 内
                hold_ms = max(200, min(int(wait * 0.6), 2400))
                steps.append(yaml_step("stop_tx", act, msg=mn, duration_ms=hold_ms))
                if is_keep_exp:
                    steps.append(yaml_step("verify_disappear", act,
                                           event_ref="ev1" if ev_n else "last",
                                           timeout_ms=hold_ms - 100,
                                           expect_still=True))
            else:              # ≥阈值: 停发超过阈值 → 消失/不显示
                mn_target = mn  # 已在上方做前提条件兜底
                steps.append(yaml_step("stop_tx", act, msg=mn_target,
                                       duration_ms=wait + 200))
                if no_popup_exp:
                    steps.append(yaml_step("verify_no_popup", act, observe_ms=1200))
                else:
                    steps.append(yaml_step("verify_disappear", act,
                                           event_ref="ev1" if ev_n else "last",
                                           timeout_ms=wait + 1500))
                steps.append(yaml_step("resume_tx", act, msg=mn_target))
            continue
        if m:      # 信号置值
            mn, real = msg_of(m.group(1))
            if mn is None:
                continue
            val = int(m.group(2), 0)
            steps.append(yaml_step("tx", act, msg=mn, signal=real, value=val))
            if m_text:            # 触发+期望弹窗
                ev_n += 1
                if ctype == "A":
                    # A类首验证: 只验证出现+文字(不等消失——后续停发步骤
                    # 依赖弹窗在显)。duration留空→持续观察模式
                    steps.append(yaml_step("verify_popup", act, text=m_text.group(1),
                                           duration_ms=None, save_as=f"ev{ev_n}"))
                else:
                    steps.append(yaml_step("verify_popup", act, text=m_text.group(1),
                                           duration_ms=int(m_text.group(2)) * 1000,
                                           save_as=f"ev{ev_n}"))
            elif is_cancel_exp:
                steps.append(yaml_step("verify_disappear", act, event_ref="last",
                                       timeout_ms=1500))
            elif no_popup_exp:
                steps.append(yaml_step("verify_no_popup", act, observe_ms=1200))
            continue
        if m_cancel and not m:     # ≠触发值 → 取消
            mn, real = msg_of(m_cancel.group(1))
            if mn is None:
                continue
            steps.append(yaml_step("tx", act, msg=mn, signal=real, value=0))
            steps.append(yaml_step("verify_disappear", act, event_ref="last",
                                   timeout_ms=1500))
            continue
        # 无法映射的步骤(故障列表/OK键/蜂鸣等UI交互) → 记为skip说明步骤
        if "故障列表" in act or "OK键" in act or "蜂鸣" in act or "静音" in act:
            steps.append(yaml_step("wait", act + " [人工/UI验证点-自动跳过]",
                                   duration_ms=10))
            continue
        steps.append(yaml_step("wait", act, duration_ms=10))
    case_meta["steps"] = steps
    return case_meta


# ---------------------------------------------------------------- main

def main() -> int:
    xlsx = sys.argv[1] if len(sys.argv) > 1 else os.path.normpath(os.path.join(
        ROOT, "..", "..", "用例设计", "徐工IC报警弹窗测试用例_新.xlsx"))
    matrix = json.load(open(CAN_MATRIX, encoding="utf-8"))
    cases = parse_cases(xlsx)
    print(f"用例xlsx解析: {len(cases)} 条")

    msgs, rules, coverage = build_db(cases, matrix)
    alias_rev = {k: v for k, (v, _m) in ALIAS.items()}

    # 1) popup_db.py
    db_py = emit_db_py(msgs, rules, alias_rev)
    with open(os.path.join(SRC, "popup_db.py"), "w", encoding="utf-8") as f:
        f.write(db_py)
    print(f"popup_db.py: {len(msgs)} 报文, {len(rules)} 规则")

    # 2) 用例YAML: 按章节分组输出
    by_chapter = defaultdict(list)
    for i, c in enumerate(cases, 1):
        ch = c["req"].rsplit("_", 1)[-1] if "_" in c["req"] else "misc"
        by_chapter[ch].append((i, c))
    total = 0
    for ch, items in sorted(by_chapter.items()):
        y = {"cases": []}
        for seq, c in items:
            y["cases"].append(build_case_yaml(c, msgs, rules, seq))
            total += 1
        fn = f"auto_{ch.replace('.', '_')}.yaml"
        with open(os.path.join(ROOT, "cases", fn), "w", encoding="utf-8") as f:
            yaml.dump(y, f, allow_unicode=True, sort_keys=False, width=200)
    print(f"用例YAML: {total} 条 → cases/auto_*.yaml")

    # 3) 覆盖报告
    cov_md = ["# 信号覆盖报告（CAN矩阵核对）", "",
              f"- 用例总数: {len(cases)}",
              f"- 矩阵命中(含别名解析): {len(coverage['matrix_exact'])}",
              f"- 别名映射(矩阵信号名不同): {len(coverage['alias'])}",
              f"- 默认布局(矩阵无此信号, 按用例定义): {len(coverage['fallback'])}",
              "", "## 矩阵精确命中", ""]
    cov_md += [f"- {x}" for x in coverage["matrix_exact"]]
    cov_md += ["", "## 别名映射（用例名→矩阵名）", ""]
    cov_md += [f"- {x}" for x in sorted(set(coverage["alias"]))]
    cov_md += ["", "## 默认布局（真机前需按实际DBC核对）", ""]
    cov_md += [f"- {x}" for x in sorted(set(coverage["fallback"]))]
    if coverage.get("conflict"):
        cov_md += ["", "## ⚠️ 用例数据冲突（同信号同值→不同弹窗文字, 保留首条）", ""]
        cov_md += [f"- {x}" for x in coverage["conflict"]]
    rep_dir = os.path.join(ROOT, "projects", "xcmg_e20", "reports")
    os.makedirs(rep_dir, exist_ok=True)
    with open(os.path.join(rep_dir, "signal_coverage.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(cov_md))
    print("覆盖报告: projects/xcmg_e20/reports/signal_coverage.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())

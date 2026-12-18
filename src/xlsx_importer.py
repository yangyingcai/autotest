# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - xlsx用例导入模块（多sheet/多模板支持）
=========================================================
支持两类xlsx布局, 自动识别sheet并按sheet=模块分组:

布局A（分层式, 如《徐工IC报警弹窗测试用例_新.xlsx》, sheet"IC报警弹窗"）:
  行8表头, 行9起; C列="用例"/"步骤" 分层;
  D=用例名称 F=前提 G=级别 H=步骤文本(用例行=策略) I=期望结果

布局B（单行式, 如《徐工IC报警音测试用例_整改版V2.7.xlsx》, sheet"IC报警音"等）:
  行1表头, 行2起, 每行一条用例;
  A=用例ID  B=需求编号  C=类型  D=用例名称  F=前提条件  G=级别
  H=测试步骤(编号步骤合在单元格)  I=期望结果(编号期望合在单元格)
  sheet名即模块名（IC报警音 / IC报警音_性能测试 / IC报警音_压力测试...）

sheet自动识别: 跳过封面/相关说明/测试清单等非用例sheet;
判断依据 = 表头含"测试步骤"+"期望结果"+"用例名称"三要素。

步骤文本→op映射与ALIAS复用generate_from_xlsx。
步骤"可模拟"判定: 信号置值/取消/报文超时/IGN; 其余(OK键/故障列表/蜂鸣等)→人工点。
"""
from __future__ import annotations

import os
import re
import time
from typing import Dict, List, Tuple

import openpyxl

from generate_from_xlsx import ALIAS, case_type_of

# 可模拟步骤判定
_SIM_PATTERNS = (
    # 信号置值: "1.CCU_x = 0x4" / "发送CCU_x=3" / "CCU_AirCdnSts ==0x0"(双等号) /
    # "配置字X ==0X0"(大写0X) / 无编号"硬按键信号SW4_HomeSwt == 0x1"
    re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|\d+)"),
    # 取消置值: "1.CCU_x = ≠0x2"
    re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*≠"),
    # 报文超时/丢失: "报文0x18FF0F19超时<200ms" / "空调报文18FF0F19丢失或超时"(无0x前缀)
    re.compile(r"报文\s*(?:0[xX])?[0-9A-Fa-f]{8}.*(?:超时|丢失)"),
    # 电源: IGN ON/OFF 及简写 IG ON/OFF (允许中文字符相邻, 不能用\b左界)
    re.compile(r"(?<![A-Za-z0-9])IGN?\s*(?:ON|OFF)(?![A-Za-z0-9])", re.I),
    re.compile(r"断电|上电|下电"),                       # 断上电→ign_off/ign_on
)

_NONCASE_SHEET = re.compile(r"封面|说明|清单|目录|cover|readme", re.I)


# ---------------------------------------------------------------- sheet识别

def _is_case_sheet(ws) -> bool:
    """表头三要素(扫描前12行——布局A表头在第7~8行, 布局B在第1行):
    测试步骤 + 期望结果 + 用例名称"""
    heads = []
    for row in ws.iter_rows(min_row=1, max_row=12, values_only=True):
        heads += [str(c).strip() if c is not None else "" for c in row]
    joined = "|".join(heads)
    return ("测试步骤" in joined or "步骤" in joined) and \
           "期望结果" in joined and "用例名称" in joined


def _sheet_layout(ws) -> str:
    """A=分层式(有'用例'/'步骤'标记列)  B=单行式(每行一条用例)"""
    for row in ws.iter_rows(min_row=1, max_row=10, max_col=3, values_only=True):
        for c in row[:3]:
            if str(c).strip() in ("用例", "步骤"):
                return "A"
    return "B"


def _split_numbered(text: str) -> List[Tuple[int, str]]:
    """'1.xxx\\n2.yyy' / '1.xxx 2.yyy' → [(1,'xxx'),(2,'yyy')]"""
    if not text:
        return []
    t = str(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    parts = re.split(r"\n\s*(?=\d+[.、])|\s{2,}(?=\d+[.、])|(?<=[。;；])\s*(?=\d+[.、])", t)
    if len(parts) <= 1:                        # 无编号 → 整段一条
        return [(1, t)]
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        m = re.match(r"(\d+)[.、]\s*(.*)", p, re.S)
        if m:
            out.append((int(m.group(1)), m.group(2).strip()))
        else:
            if out:                            # 续行归并到上一条
                out[-1] = (out[-1][0], out[-1][1] + " " + p)
    return out


# ---------------------------------------------------------------- 解析

def _parse_sheet_A(ws, sheet_name: str) -> List[dict]:
    """布局A: 用例/步骤分层（弹窗xlsx）—— 逻辑同generate_from_xlsx.parse_cases"""
    cases, cur = [], None
    for row in ws.iter_rows(min_row=9, max_col=13, values_only=True):
        a, b, c, d, e, f, g, h, i = row[:9]
        if str(c).strip() == "用例":
            cur = {
                "req": str(b or "").strip(), "name": str(d or "").strip(),
                "method": str(e or "").strip(), "pre": str(f or ""),
                "level": str(g or "").strip(), "strategy": str(h or ""),
                "steps": [], "sheet": sheet_name,
            }
            cases.append(cur)
        elif str(c).strip() == "步骤" and cur is not None:
            cur["steps"].append({"action": str(h or ""), "expect": str(i or "")})
    return cases


def _parse_sheet_B(ws, sheet_name: str) -> List[dict]:
    """布局B: 单行式（报警音xlsx）—— H列多行步骤拆开, I列期望按编号对齐"""
    cases, seen = [], set()
    for row in ws.iter_rows(min_row=2, max_col=13, values_only=True):
        a, b, c, d, e, f, g, h, i = row[:9]
        name = str(d or "").strip()
        if not name:
            continue
        fp = name + "|" + str(h or "")[:40]   # 名称+步骤指纹去重(合并单元格重复行)
        if fp in seen:
            continue
        seen.add(fp)
        steps_raw = _split_numbered(h)
        exps_raw = _split_numbered(i)
        exp_map = dict(exps_raw)
        cur = {
            "req": str(b or "").strip(), "name": name,
            "method": str(e or "").strip(), "pre": str(f or ""),
            "level": str(g or "").strip(), "strategy": str(a or sheet_name),
            "steps": [], "sheet": sheet_name,
        }
        for no, act in steps_raw:
            # 原文已带"数字."编号时不再重复加前缀(避免"1.1.发送"双前缀)
            act_final = act if re.match(r"^\d+[.、]", act) else f"{no}.{act}"
            cur["steps"].append({"action": act_final,
                                 "expect": exp_map.get(no, "")})
        if cur["steps"]:
            cases.append(cur)
    return cases


def parse_xlsx(xlsx_path: str) -> Dict[str, List[dict]]:
    """xlsx → {sheet名(模块名): [用例列表]}（自动识别用例sheet与布局）"""
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    out: Dict[str, List[dict]] = {}
    for sn in wb.sheetnames:
        if _NONCASE_SHEET.search(sn):
            continue
        ws = wb[sn]
        if not _is_case_sheet(ws):
            continue
        layout = _sheet_layout(ws)
        cases = _parse_sheet_A(ws, sn) if layout == "A" else _parse_sheet_B(ws, sn)
        if cases:
            out[sn] = cases
    return out


# ---------------------------------------------------------------- 步骤转换

def step_simulatable(action: str) -> bool:
    return any(p.search(action) for p in _SIM_PATTERNS)


def _msg_of(sig: str, pre_sigs, dbc=None, dbc_out: dict = None) -> Tuple[str, str]:
    if sig in ALIAS:
        real, mid = ALIAS[sig]
        return f"MSG_{mid[2:]}", real
    for mid, s, _cyc in pre_sigs:
        if s == sig or s.endswith("_" + sig) or s.endswith(sig):
            # 前提供的是全名(CCU_CruGear), 步骤写短名(CruGear) → 用全名
            name = f"MSG_{mid[2:]}"
            if dbc_out is not None and dbc is not None and name not in dbc_out:
                try:                              # 登记报文定义供归一/yaml messages段
                    fid = int(mid, 16)
                    dm = dbc.by_id.get(fid)
                    if dm:
                        dbc_out[name] = dm
                except ValueError:
                    pass
            return name, s
    # DBC兜底: 信号→报文 (已上传DBC时); 同步登记报文定义供yaml messages:段
    if dbc is not None:
        try:
            hits = dbc.find_by_signal(sig)
        except Exception:                     # noqa: BLE001
            hits = []
        if hits:
            dm, ds = hits[0]
            name = f"MSG_{dm.frame_id:08X}"
            if dbc_out is not None and name not in dbc_out:
                dbc_out[name] = dm
            return name, sig
    # 前提条件里"信号名，0xID"写法兜底
    return "", sig


def _pre_sigs_of(pre: str):
    from generate_from_xlsx import extract_pre_signals
    sigs = extract_pre_signals(pre)
    # 布局B前提写法: "信号定义：CCU_VehFltLvl，0x18F345D0；周期100ms"
    for m in re.finditer(r"([\w][\w()/.]*)，\s*(0x[0-9A-Fa-f]{8})[;；,，]?[^\d]*(\d+)?ms?", pre):
        try:
            cyc = int(m.group(3) or 100)
        except ValueError:
            cyc = 100
        sigs.append((m.group(2).upper(), m.group(1), cyc))
    return sigs


def _normalize_signal(sig: str, msg_name: str, dbc_out: dict) -> str:
    """信号名归一: 用例写旧名/短名(CCU_EgyrecoveryLvl) → 报文内真实信号
    (CCU_EgyrecoveryLvl2)。仅在唯一候选时替换, 无候选/多候选返回''转人工。"""
    if dbc_out is None or msg_name not in dbc_out:
        return sig                                    # 无定义来源, 保持原名
    names = list(dbc_out[msg_name].signals.keys())
    if sig in names:
        return sig
    # 前缀匹配: 用例名是真实信号名的前缀(旧版本命名)
    cands = [n for n in names if n.startswith(sig)]
    # 真实信号是用例名的前缀(短名写法)
    cands += [n for n in names if sig.startswith(n) and n not in cands]
    # 后缀匹配(前缀写法, 如 CruGear → CCU_CruGear)
    cands += [n for n in names if n.endswith(sig) and n not in cands]
    return cands[0] if len(cands) == 1 else ""


def convert_case(c: dict, module: str, seq_no: int,
                 dbc=None, dbc_out: dict = None) -> dict:
    steps_out: List[dict] = []
    manual_points: List[str] = []
    pre_sigs = _pre_sigs_of(c["pre"])
    ctype = case_type_of(c["name"])

    for st in c["steps"]:
        act = st["action"].strip()
        exp = st["expect"].strip()
        sim = step_simulatable(act)
        act_norm = act
        # "设置信号 = 值"写法 → 归一成"信号 = 值"; 双等号归一成单等号
        m_set = re.match(r"\d+\.设置([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|\d+)", act)
        if m_set:
            act_norm = re.sub(r"设置", "", act, count=1)
        act_norm = act_norm.replace("＝", "=")
        m = re.match(r"\d+\.([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|\d+)", act_norm)
        if not m:
            # 动词前缀剥离: "1.发送CCU_x = 0x4" → 信号=CCU_x
            m_v = re.match(r"\d+\.(?:发送|设置|写入)\s*([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|\d+)", act_norm)
            if m_v:
                m = m_v
        if not m:
            # 宽松: 长句中的 "信号 = 值" / "信号 == 值"(取首个, 值大写0X亦兼容)
            m_loose = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|\d+)", act_norm)
            if m_loose:
                m = m_loose
        m_cancel = re.match(r"\d+\.([\w]+)\s*=\s*≠", act_norm)
        if not m_cancel:
            m_cancel = re.search(r"设置?\s*([A-Za-z][\w]{2,})\s*=\s*≠", act) or                        (re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*≠\s*(0x[0-9A-Fa-f]+|\d+)?", act) or None)
        # 报文超时: 0x前缀或裸8位hex("空调报文18FF0F19丢失或超时")
        m_t_less = re.search(r"报文\s*(0[xX][0-9A-Fa-f]{8}).*超时\s*[＜<]\s*(\d+)ms", act) or \
                   re.search(r"报文\s*([0-9A-Fa-f]{8}).*超时\s*[＜<]\s*(\d+)ms", act)
        m_t_over = re.search(r"报文\s*(0[xX][0-9A-Fa-f]{8}).*超时\s*[≥>]\s*(\d+)ms", act) or \
                   re.search(r"报文\s*([0-9A-Fa-f]{8}).*超时\s*[≥>]\s*(\d+)ms", act)
        m_ign_on = re.search(r"(?<![A-Za-z0-9])IGN?\s*ON(?![A-Za-z0-9])", act, re.I) or \
                   bool(re.search(r"上电", act) and not re.search(r"断电", act))
        m_ign_off = re.search(r"(?<![A-Za-z0-9])IGN?\s*OFF(?![A-Za-z0-9])", act, re.I) or \
                    bool(re.search(r"断电|下电", act))

        if not sim:
            manual_points.append(f"{act} （期望: {exp or '—'}）")
            steps_out.append({"op": "wait", "action": f"{act} [人工验证点]",
                              "duration_ms": 10, "expect": exp or "人工确认"})
            continue

        if m_ign_off:
            steps_out.append({"op": "ign_off", "action": act, "expect": exp})
        elif m_ign_on:
            steps_out.append({"op": "ign_on", "action": act, "expect": exp})
        elif m_t_less or m_t_over:
            mid = (m_t_less or m_t_over).group(1).upper()
            # 裸8位hex(无0x前缀)时不能再切前2字符
            mn = f"MSG_{mid[2:]}" if mid.startswith("0X") else f"MSG_{mid}"
            wait = int((m_t_less or m_t_over).group(2))
            if m_t_less:
                steps_out.append({"op": "stop_tx", "action": act, "msg": mn,
                                  "duration_ms": max(200, min(int(wait * 0.6), 2400)),
                                  "expect": exp})
            else:
                steps_out.append({"op": "stop_tx", "action": act, "msg": mn,
                                  "duration_ms": wait + 200, "expect": exp})
                steps_out.append({"op": "resume_tx", "action": act + " 恢复",
                                  "msg": mn})
        elif m:
            mn, real = _msg_of(m.group(1), pre_sigs, dbc, dbc_out)
            if not mn:
                # 报文可从前置兜底, 或标记人工
                if pre_sigs:
                    mn = f"MSG_{pre_sigs[0][0][2:]}"
                    real = m.group(1)
                    # 前提全名后缀匹配兜底(CruGear → CCU_CruGear)
                    _pm = pre_sigs[0][1]
                    if _pm.endswith(m.group(1)):
                        real = _pm
                    # 兜底报文登记定义(供归一校验与yaml messages段)
                    if dbc_out is not None and dbc is not None and mn not in dbc_out:
                        try:
                            dm = dbc.by_id.get(int(pre_sigs[0][0], 16))
                            if dm:
                                dbc_out[mn] = dm
                        except ValueError:
                            pass
                else:
                    manual_points.append(f"{act} （信号未注册, 期望: {exp or '—'}）")
                    steps_out.append({"op": "wait",
                                      "action": f"{act} [信号未注册-人工]",
                                      "duration_ms": 10, "expect": exp or "人工确认"})
                    continue
            # 信号名归一: 用例旧名/短名 → 报文内真实信号名(唯一候选才替换)
            real = _normalize_signal(real, mn, dbc_out) if dbc_out is not None else real
            if not real:
                manual_points.append(f"{act} （信号无法定位, 期望: {exp or '—'}）")
                steps_out.append({"op": "wait",
                                  "action": f"{act} [信号未定位-人工]",
                                  "duration_ms": 10, "expect": exp or "人工确认"})
                continue
            steps_out.append({"op": "tx", "action": act, "msg": mn, "signal": real,
                              "value": int(m.group(2).replace("X", "x"), 0), "expect": exp})
        elif m_cancel:
            mn, real = _msg_of(m_cancel.group(1), pre_sigs, dbc, dbc_out)
            if not mn and pre_sigs:
                mn = f"MSG_{pre_sigs[0][0][2:]}"
                real = m_cancel.group(1)
                _pm = pre_sigs[0][1]
                if _pm.endswith(m_cancel.group(1)):
                    real = _pm
            if mn:
                real = _normalize_signal(real, mn, dbc_out) if dbc_out is not None else real
            if mn and real:
                steps_out.append({"op": "tx", "action": act, "msg": mn,
                                  "signal": real, "value": 0,
                                  "expect": exp or "取消弹窗/报警音"})
            else:
                manual_points.append(f"{act} （信号未注册, 期望: {exp or '—'}）")
                steps_out.append({"op": "wait", "action": f"{act} [信号未注册-人工]",
                                  "duration_ms": 10, "expect": exp or "人工确认"})
        else:
            steps_out.append({"op": "wait", "action": act, "duration_ms": 10,
                              "expect": exp or ""})

    n_auto = sum(1 for s in steps_out if s["op"] in ("tx", "stop_tx", "resume_tx",
                                                     "ign_on", "ign_off"))
    return {
        "case_id": f"{module}-{seq_no:03d}",
        "name": c["name"],
        "type": ctype,
        "level": c["level"] or "P2",
        "strategy": c.get("strategy", ""),
        "source": "xlsx",
        "module": module,
        "steps": steps_out,
        "_stats": {"auto_ops": n_auto, "manual_points": len(manual_points),
                   "total": len(steps_out), "simulatable": n_auto > 0},
        "_manual_points": manual_points,
    }


# ---------------------------------------------------------------- 导入入口

def import_xlsx(xlsx_path: str, out_dir: str = None,
                only_simulatable: bool = True, dbc_path: str = None) -> dict:
    """导入xlsx(多sheet) → 每sheet一个模块; 产出合并yaml; 返回统计
    dbc_path: 已上传的DBC路径(可选) — 信号→报文兜底, 提升可模拟率"""
    import yaml
    sheet_cases = parse_xlsx(xlsx_path)
    dbc = None
    if dbc_path:
        try:
            from dbc_importer import parse_dbc
            dbc = parse_dbc(dbc_path)
        except Exception as e:                    # noqa: BLE001
            print(f"[warn] DBC兜底解析失败(忽略): {e}")
    out, skipped = [], []
    modules: Dict[str, int] = {}
    dbc_msgs: Dict[str, dict] = {}                # DBC兜底命中的报文定义
    seq = 0
    for module, cases in sheet_cases.items():
        for c in cases:
            seq += 1
            try:
                cc = convert_case(c, module, seq, dbc, dbc_msgs)
            except Exception as e:                # noqa: BLE001
                skipped.append((c.get("name", f"用例{seq}"), str(e)))
                continue
            if only_simulatable and not cc["_stats"]["simulatable"]:
                skipped.append((cc["name"], "无可模拟操作步骤"))
                continue
            out.append(cc)
            modules[module] = modules.get(module, 0) + 1

    # ---- 最终校验: tx步骤的报文/信号必须有可执行定义, 否则降级为人工步骤 ----
    # (内置popup_db.MESSAGES + yaml messages段(ALIAS前提/DBC兜底); 防runner KeyError崩溃)
    try:
        from popup_db import MESSAGES as _BUILTIN
        msg_defs = {name: set(m.signals) for name, m in _BUILTIN.items()}
        for name, dm in dbc_msgs.items():
            msg_defs.setdefault(name, set(dm.signals))
        n_degraded = 0
        for cc in out:
            for st in cc["steps"]:
                if st["op"] not in ("tx", "stop_tx", "resume_tx"):
                    continue
                sigs = msg_defs.get(st.get("msg", ""))
                if sigs is None or (st["op"] == "tx" and
                                    st.get("signal", "") not in sigs):
                    n_degraded += 1
                    st.pop("msg", None), st.pop("signal", None), \
                        st.pop("value", None)
                    st["op"] = "wait"
                    st["action"] = st["action"] + " [报文/信号未定义-人工]"
                    st["duration_ms"] = 10
            cc["_stats"]["auto_ops"] = sum(
                1 for s in cc["steps"] if s["op"] in
                ("tx", "stop_tx", "resume_tx", "ign_on", "ign_off"))
            cc["_stats"]["simulatable"] = cc["_stats"]["auto_ops"] > 0
        if n_degraded:
            print(f"[warn] {n_degraded}个tx步骤报文/信号无定义, 已降级为人工步骤")
    except Exception as e:                        # noqa: BLE001
        print(f"[warn] tx最终校验失败(跳过): {e}")

    out_dir = out_dir or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cases")
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    yaml_path = os.path.join(out_dir, f"imported_{stamp}.yaml")
    # DBC兜底命中的报文 → yaml messages:段 (runner自动注册, 见main.py load_cases)
    msgs_yaml = []
    for name, dm in dbc_msgs.items():
        msgs_yaml.append({
            "name": name,
            "msg_id": f"0x{dm.frame_id:08X}",
            "cycle_ms": int(dm.cycle_ms or 100),
            "dlc": dm.dlc,
            "signals": [{"name": s.name, "start_bit": s.start_bit,
                         "length": s.length, "scale": s.scale,
                         "offset": s.offset, "init": 0}
                        for s in dm.signals.values()],
        })
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write(f"# 由xlsx导入生成: {os.path.basename(xlsx_path)}\n"
                f"# 导入时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"# 模块(sheet): {', '.join(sheet_cases)}\n"
                f"# 用例数: {len(out)} (跳过{len(skipped)}条无可模拟步骤)\n"
                f"# DBC兜底报文: {len(msgs_yaml)}个 ← "
                f"{os.path.basename(dbc_path) if dbc_path else '-'}\n")
        payload = {"cases": out}
        if msgs_yaml:
            payload["messages"] = msgs_yaml
        yaml.safe_dump(payload, f, allow_unicode=True,
                       sort_keys=False, default_flow_style=False)

    total_auto = sum(c["_stats"]["auto_ops"] for c in out)
    total_manual = sum(c["_stats"]["manual_points"] for c in out)
    module_counts = {k: v for k, v in modules.items()}
    return {
        "yaml": yaml_path,
        "imported": len(out),
        "skipped": skipped,
        "total_auto_ops": total_auto,
        "total_manual_points": total_manual,
        "modules": module_counts,
        "sheets": list(sheet_cases),
        "cases": [{"case_id": c["case_id"], "name": c["name"],
                   "type": c["type"], "level": c["level"],
                   "module": c["module"],
                   "auto_ops": c["_stats"]["auto_ops"],
                   "manual_points": c["_stats"]["manual_points"]}
                  for c in out],
    }


if __name__ == "__main__":
    import sys
    import json
    xlsx = sys.argv[1] if len(sys.argv) > 1 else os.path.normpath(
        r"f:\AI\xg-AI\输出物\用例设计\徐工IC报警音测试用例_整改版V2.7.xlsx")
    r = import_xlsx(xlsx)
    info = {k: v for k, v in r.items() if k not in ("cases", "skipped")}
    print(json.dumps(info, ensure_ascii=False, indent=2))
    for c in r["cases"][:8]:
        print(f"  {c['case_id']} [{c['module']}] {c['name'][:24]} "
              f"自动{c['auto_ops']} 人工{c['manual_points']}")

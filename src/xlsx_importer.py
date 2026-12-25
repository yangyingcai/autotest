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
自动化列: 表头区识别"自动化/是否自动化"列(如v3.7模板M列 是/否);
         不再按该列过滤 —— 全部用例都转换(自动化=否 的也转换,
         不可模拟的步骤自动转人工验证点)。
"""
from __future__ import annotations

import os
import re
import time
from typing import Dict, List, Tuple

import openpyxl

from generate_from_xlsx import case_type_of
from conversion import ConversionContext, resolve_threshold

# 可模拟步骤判定
_SIM_PATTERNS = (
    # 信号置值: "1.CCU_x = 0x4" / "发送CCU_x=3" / "CCU_AirCdnSts ==0x0"(双等号) /
    # "配置字X ==0X0"(大写0X) / 无编号"硬按键信号SW4_HomeSwt == 0x1"
    re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?)"),
    # 阈值/范围置值: "模拟发送CCU_ExtAmbT ＞ 85℃" / "CCU_x >= 0" / "CCU_x < 5"
    re.compile(r"[A-Za-z_][A-Za-z0-9_]*\s*(?:＞|≥|≧|＜|≤|≦|>=|<=|>|<)\s*-?\d+(?:\.\d+)?"),
    # 取消置值: "1.CCU_x = ≠0x2" / "2.BMS_PackFireAlarm≠ 0x1"(≠ 直接接在信号名后)
    re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=?\s*≠"),
    # 报文超时/丢失: "报文0x18FF0F19超时<200ms" / "空调报文18FF0F19丢失或超时"(无0x前缀)
    re.compile(r"报文\s*(?:0[xX])?[0-9A-Fa-f]{8}.*(?:超时|丢失)"),
    # 报文超时(无报文ID写法): "2.报文超时＜TMsg_Cyclex10（1000ms）" / "3.报文超时≥ 1000ms" / "18F34ED0报文超时＜5000ms"
    re.compile(r"报文\s*超时\s*(?:＜|≤|<|≥|＞|>|≧|≦)"),
    # 待定值: "1.RCDM_TCUMFltCode =（故障码待定）" → 可模拟(范围内随机取值)
    re.compile(r"[A-Za-z_][A-Za-z0-9_]*\s*==?\s*[（(]?\s*"
               r"(?:故障码?\s*待定|待定)"),
    # 电源: IGN ON/OFF 及简写 IG ON/OFF (允许中文字符相邻, 不能用\b左界)
    re.compile(r"(?<![A-Za-z0-9])IGN?\s*(?:ON|OFF)(?![A-Za-z0-9])", re.I),
    re.compile(r"断电|上电|下电"),                       # 断上电→ign_off/ign_on
)

# 阈值写法: 信号 (＞|≥|＜|≤|>=|<=|>|<) 数值 [单位]
_THRESH_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*(＞|≥|≧|＜|≤|≦|>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)"
    r"\s*([^\s，,;；。\]\[（()]*)")

# 报文超时写法(无报文ID / TMsg_Cycle 占位符):
#   "报文超时＜TMsg_Cyclex10（1000ms）" / "报文超时≥ 1000ms" / "车速报文超时<5000ms"
_MSG_TIMEOUT_RE = re.compile(
    r"报文\s*超时\s*(?P<op>[＜<≤≥>＞≧≦])\s*"
    r"(?:(?:TMsg_?Cycle|Msg_?Cycle)\s*[×xX*]\s*(?P<n>\d+)"
    r"(?:\s*[（(]\s*(?P<nms>\d+)\s*ms\s*[)）])?"
    r"|(?P<ms>\d+)\s*ms)", re.I)

# 超时判定"报文缺失需超过的周期数": 停发 >15 个周期确保被测件判定超时(避免停发时间不够)
TIMEOUT_OVER_CYCLES = 15

_NONCASE_SHEET = re.compile(r"封面|说明|清单|目录|cover|readme|测试结果明细", re.I)

# 硬线触发用例: 涉及硬线引脚/电平/悬空等物理硬线输入(无法通过CAN模拟)
# → 不做自动测试用例转换(导入时跳过并记录到 skipped)
# 例外: 涉及配置字的用例不再屏蔽转换(配置字由 UDS 下发, 见 uds_config)
_HARDWIRE_RE = re.compile(r"硬线|引脚|电平|悬空")
_CONFIG_WORD_RE = re.compile(r"配置字|[A-Za-z_][A-Za-z0-9_]*Cfg(?![A-Za-z0-9])")


def _case_text(c: dict) -> str:
    pre = str(c.get("pre", "") or "")
    steps = "\n".join(str(st.get("action", "") or "") + " "
                      + str(st.get("expect", "") or "")
                      for st in (c.get("steps") or []))
    return pre + "\n" + steps


def is_config_word_case(c: dict) -> bool:
    """用例是否涉及配置字(前提/步骤含'配置字'或 xxxCfg 配置字信号)"""
    return bool(_CONFIG_WORD_RE.search(_case_text(c)))


def is_hardwire_case(c: dict) -> bool:
    """用例是否涉及硬线触发(硬线引脚/电平/悬空等非CAN触发) → 跳过自动转换
    涉及配置字的用例不再屏蔽转换(仍按自动用例转换)"""
    if is_config_word_case(c):
        return False
    return bool(_HARDWIRE_RE.search(_case_text(c)))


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


# ---------------------------------------------------------------- 自动化列

_AUTO_HEADERS = ("自动化", "是否自动化", "自动化测试", "是否可自动化",
                 "是否自动化测试", "自动化(是/否)", "是否自动化(是/否)",
                 "可否自动化", "自动化与否")
_AUTO_YES = {"是", "y", "yes", "true", "1", "√", "✓", "支持", "可自动化",
             "自动化", "是自动化"}
_AUTO_NO = {"否", "n", "no", "false", "0", "×", "✗", "不支持", "不可自动化",
            "非自动化", "手动", "人工", "否自动化"}


def _find_automation_col(ws):
    """在表头区(前12行)定位'自动化/是否自动化'列, 返回0基列号; 无则None"""
    for row in ws.iter_rows(min_row=1, max_row=12, values_only=True):
        for j, v in enumerate(row):
            if v is None:
                continue
            t = str(v).strip().replace(" ", "")
            if t in _AUTO_HEADERS or ("自动化" in t and len(t) <= 10
                                       and "说明" not in t):
                return j
    return None


def automation_flag(val) -> str:
    """自动化列取值 → 'yes' / 'no' / ''(空或无法识别)"""
    if val is None:
        return ""
    t = str(val).strip().lower()
    if not t:
        return ""
    if t in _AUTO_YES:
        return "yes"
    if t in _AUTO_NO:
        return "no"
    return ""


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

def _header_row_of(ws, default: int = 1) -> int:
    """定位表头行(前12行内含'期望结果'/'测试步骤'的行)"""
    for r_idx, row in enumerate(ws.iter_rows(min_row=1, max_row=12,
                                             values_only=True), start=1):
        for v in row:
            if v is None:
                continue
            t = str(v).strip()
            if "期望结果" in t or "测试步骤" in t:
                return r_idx
    return default


_UID_RE = re.compile(r"^(?=.*[0-9\-])[A-Za-z0-9_\-一-鿿]{3,40}$")


def valid_uid(uid: str) -> str:
    """校验Excel'用例唯一标识符': 需至少3字符且含数字或'-'(过滤误填的单个字母如'd')。
    有效返回原值, 否则返回'' (由调用方回退 module-序号)"""
    u = str(uid or "").strip()
    return u if u and _UID_RE.match(u) else ""


def _parse_sheet_A(ws, sheet_name: str, auto_col=None,
                   header_row: int = 8) -> List[dict]:
    """布局A: 用例/步骤分层（弹窗xlsx）—— 逻辑同generate_from_xlsx.parse_cases
    auto_col: '自动化'列(0基), 在"用例"行读取 是/否
    记录 _row(用例行)/_step_rows(步骤行)/_header_row 供结果回填xlsx定位"""
    cases, cur = [], None
    max_col = max(13, (auto_col or 0) + 1)
    for r_idx, row in enumerate(ws.iter_rows(min_row=9, max_col=max_col,
                                             values_only=True), start=9):
        a, b, c, d, e, f, g, h, i = row[:9]
        if str(c).strip() == "用例":
            auto_val = (row[auto_col] if auto_col is not None
                        and auto_col < len(row) else None)
            cur = {
                "uid": str(a or "").strip(),
                "req": str(b or "").strip(), "name": str(d or "").strip(),
                "method": str(e or "").strip(), "pre": str(f or ""),
                "level": str(g or "").strip(), "strategy": str(h or ""),
                "automated": automation_flag(auto_val),
                "steps": [], "sheet": sheet_name,
                "_row": r_idx, "_step_rows": [], "_header_row": header_row,
            }
            cases.append(cur)
        elif str(c).strip() == "步骤" and cur is not None:
            cur["steps"].append({"action": str(h or ""), "expect": str(i or "")})
            cur["_step_rows"].append(r_idx)
    return cases


def _parse_sheet_B(ws, sheet_name: str, auto_col=None,
                   header_row: int = 1) -> List[dict]:
    """布局B: 单行式（报警音xlsx）—— H列多行步骤拆开, I列期望按编号对齐"""
    cases, seen = [], set()
    max_col = max(13, (auto_col or 0) + 1)
    for r_idx, row in enumerate(ws.iter_rows(min_row=2, max_col=max_col,
                                             values_only=True), start=2):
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
        auto_val = (row[auto_col] if auto_col is not None
                    and auto_col < len(row) else None)
        cur = {
            "uid": str(a or "").strip(),
            "req": str(b or "").strip(), "name": name,
            "method": str(e or "").strip(), "pre": str(f or ""),
            "level": str(g or "").strip(), "strategy": str(a or sheet_name),
            "automated": automation_flag(auto_val),
            "steps": [], "sheet": sheet_name,
            "_row": r_idx, "_header_row": header_row,
        }
        for no, act in steps_raw:
            # 原文已带"数字."编号时不再重复加前缀(避免"1.1.发送"双前缀)
            act_final = act if re.match(r"^\d+[.、]", act) else f"{no}.{act}"
            cur["steps"].append({"action": act_final,
                                 "expect": exp_map.get(no, "")})
        if cur["steps"]:
            cases.append(cur)
    return cases


def validate_excel_file(path: str) -> None:
    """校验 xlsx 文件真实格式并给出可操作的中文错误提示。
    常见错误: 旧版 .xls 改扩展名 / 加密的 xlsx / HTML-XML 伪装 / 文件损坏或为空。"""
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise ValueError(f"无法读取文件: {e}")
    if size == 0:
        raise ValueError("文件为空(0字节)，请确认文件已完整复制/下载后再导入")
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError as e:
        raise ValueError(f"无法读取文件: {e}")
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return                                    # 正常 xlsx(zip)
    if head == b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1":
        raise ValueError(
            "该文件实际是旧版 Excel(.xls) 或加密的 xlsx 格式（扩展名虽是 .xlsx）。"
            "请用 Excel/WPS 打开（如提示密码先解除加密），"
            "另存为『Excel 工作簿(*.xlsx)』后再导入")
    h2 = head[3:] if head[:3] == b"\xef\xbb\xbf" else head
    if h2[:1] == b"<":
        raise ValueError(
            "该文件实际是 XML/HTML 文本(常见于系统导出的报表)，不是真正的 .xlsx。"
            "请用 Excel 打开确认内容后另存为 .xlsx 再导入")
    raise ValueError(
        "文件不是有效的 .xlsx（不是 zip 压缩包格式：可能文件损坏、未下载完整或格式不符）。"
        "请用 Excel 打开确认能正常显示后另存为 .xlsx 再导入")


def parse_xlsx(xlsx_path: str) -> Dict[str, List[dict]]:
    """xlsx → {sheet名(模块名): [用例列表]}（自动识别用例sheet与布局）"""
    validate_excel_file(xlsx_path)
    try:
        wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    except Exception as e:                        # noqa: BLE001
        raise ValueError(
            f"xlsx 打开失败({type(e).__name__}: {e})；"
            "请用 Excel 打开后另存为 .xlsx 再导入")
    out: Dict[str, List[dict]] = {}
    try:
        for sn in wb.sheetnames:
            if _NONCASE_SHEET.search(sn):
                continue
            ws = wb[sn]
            if not _is_case_sheet(ws):
                continue
            layout = _sheet_layout(ws)
            auto_col = _find_automation_col(ws)
            hrow = _header_row_of(ws, 8 if layout == "A" else 1)
            cases = (_parse_sheet_A(ws, sn, auto_col, hrow) if layout == "A"
                     else _parse_sheet_B(ws, sn, auto_col, hrow))
            if cases:
                out[sn] = cases
    finally:
        try:
            wb.close()                            # read_only模式必须关闭, 否则Windows下文件被占用
        except Exception:                         # noqa: BLE001
            pass
    return out


# ---------------------------------------------------------------- 步骤转换

def step_simulatable(action: str) -> bool:
    return any(p.search(action) for p in _SIM_PATTERNS)


_UNIT_RE = re.compile(
    r"^\s*(℃|°C|°|km/h|kmh|%|V|mV|A|mA|rpm|bar|kPa|MPa|Nm|N·m|m|km|L|s|ms)")


def _signal_scale_offset(msg_name: str, sig_name: str, ctx, dbc_out):
    """信号 scale/offset: 已登记报文定义(导入产物) → 项目信号元信息(DBC/矩阵/内置)"""
    dm = (dbc_out or {}).get(msg_name)
    if dm is not None and sig_name in dm.signals:
        ds = dm.signals[sig_name]
        return (float(getattr(ds, "scale", 1.0) or 1.0),
                float(getattr(ds, "offset", 0.0) or 0.0))
    if ctx is not None:
        meta = ctx.signal_meta(msg_name, sig_name)
        if meta:
            return (float(meta.get("scale", 1.0) or 1.0),
                    float(meta.get("offset", 0.0) or 0.0))
    return 1.0, 0.0


def _to_physical_value(tok: str, tail: str, sig_name: str, msg_name: str,
                       ctx, dbc_out):
    """用例值 → 信号物理值。
    runner.tx_signal/pack_signals 接收的是物理值(由pack_signals按
    scale/offset换算raw打包), 所以:
      0x..   → 视为raw原始值, 换算成物理值 raw*scale+offset;
      其余    → 用例直接写的物理值(如 "-40℃" / "60 km/h" / "4")。"""
    scale, offset = _signal_scale_offset(msg_name, sig_name, ctx, dbc_out)
    if tok.lower().startswith("0x"):
        raw = int(tok, 16)
        phys = raw * scale + offset
    else:
        phys = float(tok)
    return int(phys) if float(phys).is_integer() else round(phys, 6)


def _msg_of(sig: str, pre_sigs, ctx, dbc_out: dict = None) -> Tuple[str, str]:
    if ctx is None:
        ctx = ConversionContext.from_builtin()
    # 1. 项目信号别名(项目档案 aliases.yaml; legacy 项目=内置 ALIAS)
    alias = ctx.aliases.get(sig)
    if alias:
        real, mid = alias
        if mid:
            name = f"MSG_{mid[2:]}" if mid.lower().startswith("0x") else f"MSG_{mid}"
            ctx.register_msg_def(mid, name, dbc_out)
            return name, real
        sig = real                                # 仅改名, 报文继续按后续规则解析
    # 2. 前提条件里声明的信号
    for mid, s, _cyc in pre_sigs:
        parts = [x.strip() for x in str(s).split("/") if x.strip()]
        hit = (s == sig or s.endswith("_" + sig) or s.endswith(sig)
               or any(p == sig or p.endswith("_" + sig) or p.endswith(sig)
                      for p in parts))
        if hit:
            # 前提供的是全名(CCU_CruGear), 步骤写短名(CruGear) → 用全名;
            # 组合写法"IDCU_OTA_TimeConfig1/TimeConfig2" → 保留步骤原名待归一
            name = f"MSG_{mid[2:]}"
            real = s if len(parts) <= 1 else sig
            sigs_in = ctx.signals_of(name)
            if not sigs_in or (real not in sigs_in and sig not in sigs_in):
                # 前提里的报文ID在DBC/矩阵中不存在(如旧版ID), 或报文存在但
                # 并不含该信号(原文把报文ID写错: 如 CCU_ReFogLampSt 实际在
                # 0x18F349D0, 前提误写 0x18F348D0) → 按信号名在DBC/矩阵兜底
                mn2, real2 = ctx.find_msg_for_signal(real)
                if not mn2:
                    mm = ctx.matrix_msg_by_signal(real)
                    if mm:
                        mn2, real2 = mm[0], real
                if mn2:
                    ctx.register_msg_def("0x" + mn2[4:], mn2, dbc_out)
                    return mn2, real2
            ctx.register_msg_def(mid, name, dbc_out)
            return name, real
    # 3. 项目DBC → 项目矩阵 → 报文定义扫描
    mn, real = ctx.find_msg_for_signal(sig)
    if mn:
        ctx.register_msg_def("0x" + mn[4:], mn, dbc_out)
        return mn, real
    return "", sig


def _pre_msg_remap(pre_sigs, ctx) -> dict:
    """前提条件里旧报文ID(矩阵/DBC中不存在)或写错ID(报文存在但不含该信号)
    → 按信号名在矩阵/DBC中的报文名"""
    if ctx is None:
        return {}
    mtx = ctx.matrix
    ids = set()
    for d in (mtx.get("messages") or {}).values():
        try:
            ids.add(int(str(d.get("msg_id", "0x0")), 16))
        except ValueError:
            pass
    if ctx.dbc is not None:
        try:
            ids |= set(ctx.dbc.by_id.keys())
        except Exception:                         # noqa: BLE001
            pass
    remap = {}
    for mid, s, _cyc in pre_sigs:
        try:
            fid = int(mid, 16)
        except (ValueError, TypeError):
            continue
        parts = [x.strip() for x in str(s).split("/") if x.strip()]
        name = f"MSG_{mid[2:]}"
        if fid in ids:
            # ID存在: 只有报文里确实找不到该信号时才重映射(原文写错报文ID)
            sigs_in = ctx.signals_of(name)
            if not sigs_in or any(p in sigs_in for p in parts):
                continue
        for p in parts:
            mm = ctx.find_msg_for_signal(p)
            if not mm[0]:
                mm = ctx.matrix_msg_by_signal(p)
            if mm:
                remap[name] = mm[0]
                break
    return remap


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
    # 布局A前提变体: "0x18FF0D52；TMS_LowLiquidLevelWarn；周期100ms"(ID在前)
    for m in re.finditer(
            r"(0x[0-9A-Fa-f]{8})\s*[;；,，]\s*([A-Za-z_][\w/]*)"
            r"(?:\s*[;；,，]\s*周期\s*(\d+)\s*ms)?", pre):
        try:
            cyc = int(m.group(3) or 100)
        except ValueError:
            cyc = 100
        sigs.append((m.group(1).upper(), m.group(2), cyc))
    return sigs


def _normalize_signal(sig: str, msg_name: str, ctx, dbc_out: dict) -> str:
    """信号名归一: 用例写旧名/短名(CCU_EgyrecoveryLvl) → 报文内真实信号
    (CCU_EgyrecoveryLvl2)。仅在唯一候选时替换, 无候选/多候选返回''转人工。"""
    names = None
    dm = (dbc_out or {}).get(msg_name)
    if dm is not None:
        names = list(dm.signals.keys())
    elif ctx is not None:
        names = ctx.signals_of(msg_name) or None
    if not names:
        return sig                                    # 无定义来源, 保持原名
    if sig in names:
        return sig
    # 前缀匹配: 用例名是真实信号名的前缀(旧版本命名)
    cands = [n for n in names if n.startswith(sig)]
    # 真实信号是用例名的前缀(短名写法)
    cands += [n for n in names if sig.startswith(n) and n not in cands]
    # 后缀匹配(前缀写法, 如 CruGear → CCU_CruGear)
    cands += [n for n in names if n.endswith(sig) and n not in cands]
    return cands[0] if len(cands) == 1 else ""


_ASSIGN_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?)")

# 待定值: "信号 =（故障码待定）" / "信号=（待定）" / "信号 = 待定"
_RANDOM_ASSIGN_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*[（(]?\s*"
    r"(?:故障码?\s*待定|待定)\s*[)）]?")

# 取反赋值: "信号 ≠ 1" / "信号 = ≠0x2" / "信号≠1/02"(可跟多个排除值)
_NEQ_ASSIGN_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=?\s*≠\s*"
    r"((?:0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?)"
    r"(?:\s*(?:[/、,，]|或者?|或|和)\s*(?:0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?))*)")

# 步骤里的"或"关系分隔: "或者" / "或" / "||"
_OR_SPLIT_RE = re.compile(r"\s*(?:\|\||或者|或)\s*")

# 报文ID用"或"连接的列表: "0x18FE4F0B或者18F0010B" / "0x18FF21F1或者0x18FF23F1"
_ID_OR_LIST_RE = re.compile(
    r"((?:0[xX])?[0-9A-Fa-f]{8}(?![0-9A-Fa-f])"
    r"(?:\s*(?:\|\||或者|或)\s*(?:0[xX])?(?:[0-9A-Fa-f]{8})(?![0-9A-Fa-f]))+)")


def _branch_actionable(text: str, pre_sigs, ctx) -> bool:
    """分支文本是否含可自动执行的动作(信号置值/取反/阈值/报文超时/IGN)"""
    act = str(text or "")
    if not act.strip():
        return False
    if re.search(r"报文\s*(?:0[xX])?[0-9A-Fa-f]{8}.*(?:超时|丢失)", act) \
            or _MSG_TIMEOUT_RE.search(act) \
            or re.search(r"报文\s*超时\s*(?:＜|≤|<|≥|＞|>|≧|≦)", act):
        return True
    if re.search(r"(?<![A-Za-z0-9])IGN?\s*(?:ON|OFF)(?![A-Za-z0-9])", act, re.I) \
            or re.search(r"断电|上电|下电", act):
        return True
    if ctx is None:
        return False
    m_thr = _THRESH_RE.search(act)
    if m_thr:
        mn, real = _msg_of(m_thr.group(1), pre_sigs, ctx, None)
        if mn and _normalize_signal(real, mn, ctx, None):
            return True
    for rx in (_ASSIGN_RE, _NEQ_ASSIGN_RE):
        for mm in rx.finditer(act):
            mn, real = _msg_of(mm.group(1), pre_sigs, ctx, None)
            if not mn:
                continue
            real2 = _normalize_signal(real, mn, ctx, None)
            if not real2:
                continue
            sigs = ctx.signals_of(mn)
            if not sigs or real2 in sigs:
                return True
    return False


def _split_or_branches(act: str, pre_sigs, ctx, step_no: int) -> List[str]:
    """步骤含"或"关系时拆成多个分支(每个分支单独执行一次):
      · "报文0x18FE4F0B或者18F0010B超时＜1000ms" → 每个报文各一个超时分支
      · "A=1 或 B=1" / "A≠1 或者 B≠1" → 按 或/或者/|| 拆开
    仅当拆分后每个分支都含可执行动作时才拆开, 否则原样返回 [act]
    (配置字备选等不可模拟的"或"不拆)。"""
    a = str(act or "")
    if not re.search(r"或|\|\|", a):
        return [a]
    if re.search(r"超时|丢失", a):
        if "同时" in a:
            return [a]                            # "同时超时" = 两个报文一起停发, 不拆
        m_list = _ID_OR_LIST_RE.search(a)
        if m_list:
            ids = re.findall(r"(?:0[xX])?[0-9A-Fa-f]{8}", m_list.group(1))
            if len(ids) >= 2:
                out = []
                for one in ids:
                    b = (a[:m_list.start()] + one + a[m_list.end():]).strip()
                    if _branch_actionable(b, pre_sigs, ctx):
                        out.append(b)
                if len(out) >= 2:
                    return out
    m_num = re.match(r"\s*(\d+[.、])", a)
    prefix = m_num.group(1) if m_num else f"{step_no}."
    parts = []
    for p in _OR_SPLIT_RE.split(a):
        p = p.strip().strip("，,；;。：:").strip()
        if p:
            parts.append(p)
    if len(parts) < 2:
        return [a]
    if not all(_branch_actionable(p, pre_sigs, ctx) for p in parts):
        return [a]
    out = []
    for p in parts:
        if not re.match(r"^\d+[.、]", p):
            p = prefix + p
        out.append(p)
    return out


def _random_signal_value(real: str, mn: str, ctx, dbc_out) -> int:
    """故障码待定: 在信号可表示范围内随机取一个值(物理值, 尽量避开 0/1 等初值)"""
    import random
    meta = None
    if ctx is not None:
        meta = ctx.signal_meta(mn, real)
    if not meta:
        dm = (dbc_out or {}).get(mn)
        ds = dm.signals.get(real) if dm is not None else None
        if ds is not None:
            meta = {"scale": getattr(ds, "scale", 1.0),
                    "offset": getattr(ds, "offset", 0.0),
                    "length": getattr(ds, "length", 8),
                    "signed": getattr(ds, "signed", False)}
    scale = float((meta or {}).get("scale", 1.0) or 1.0)
    offset = float((meta or {}).get("offset", 0.0) or 0.0)
    length = int((meta or {}).get("length", 8) or 8)
    signed = bool((meta or {}).get("signed", False))
    if length > 0:
        if signed:
            raw_lo, raw_hi = -(1 << (length - 1)), (1 << (length - 1)) - 1
        else:
            raw_lo, raw_hi = 0, (1 << length) - 1
        phys_lo = raw_lo * scale + offset
        phys_hi = raw_hi * scale + offset
    else:
        phys_lo = float((meta or {}).get("min", 0) or 0)
        phys_hi = float((meta or {}).get("max", 255) or 255)
    lo, hi = int(round(phys_lo)), int(round(phys_hi))
    if hi <= lo:
        return lo
    # 避开初值 0/1 与边界: 取 [lo, hi] 内随机值(若范围够大, 限定在 1..hi 且避开 lo)
    cand = [v for v in range(lo, hi + 1) if v not in (0, 1, lo, hi)]
    if not cand:
        cand = list(range(lo, hi + 1))
    return random.choice(cand)


def _build_tx_steps(act: str, act_norm: str, exp: str, pre_sigs,
                    ctx, dbc_out) -> List[dict]:
    """解析一步中所有可定位的"信号=值/信号≠值"并生成tx步骤:
    · 同一步多个信号(如 && 连接、配置字+模拟发送) → 每个信号各生成一个tx步骤
    · 无法定位的信号(如配置字 EgyTypCfg 等)自动跳过
    · 同一信号重复赋值(如闪烁 ON/OFF)只取首次"""
    out: List[dict] = []
    seen = set()
    cand = []
    for mm in _RANDOM_ASSIGN_RE.finditer(act_norm):
        cand.append((mm.start(), "random", mm))
    for mm in _ASSIGN_RE.finditer(act_norm):
        # 待定写法(信号 =（故障码待定）)不参与普通赋值解析
        if any(a <= mm.start() < b for a, b, _m in [
                (x.start(), x.end(), x) for x in _RANDOM_ASSIGN_RE.finditer(act_norm)]):
            continue
        cand.append((mm.start(), "assign", mm))
    for mm in _NEQ_ASSIGN_RE.finditer(act_norm):
        cand.append((mm.start(), "neq", mm))
    cand.sort(key=lambda x: x[0])
    for _pos, kind, mm in cand:
        sig_tok = mm.group(1)
        if sig_tok in seen:
            continue
        mn, real = _msg_of(sig_tok, pre_sigs, ctx, dbc_out)
        if not mn:
            continue
        real = _normalize_signal(real, mn, ctx, dbc_out)
        if not real:
            continue
        dm = (dbc_out or {}).get(mn)
        if dm is not None and real not in dm.signals:
            continue
        seen.add(sig_tok)
        if kind == "random":
            # "信号 =（故障码待定）" → 范围内随机取一个值
            val = _random_signal_value(real, mn, ctx, dbc_out)
        elif kind == "neq":
            # "信号 ≠ N" → 发一个不在排除集合内的值(同 _neq_send_value)
            val = _neq_send_value("≠" + (mm.group(2) or ""), None)
        else:
            val = _to_physical_value(mm.group(2), act_norm[mm.end():],
                                     real, mn, ctx, dbc_out)
        out.append({"op": "tx", "action": act, "msg": mn, "signal": real,
                    "value": val, "expect": exp})
    return out


def _pc_add(precheck, case_id, case_name, module, step_no, action,
            reason, detail="", expect=""):
    """记录一条转换预检项(未命中/降级/纯人工), 供导入后排查"""
    if precheck is None:
        return
    precheck.append({"case_id": case_id, "case_name": case_name,
                     "module": module, "step": step_no, "action": action,
                     "expect": expect, "reason": reason, "detail": detail})


def _step_fingerprint(st: dict) -> tuple:
    """步骤内容指纹(忽略 action/expect 的序号前缀, 空白折叠)"""
    act = re.sub(r"^\s*\d+[.、]\s*", "", str(st.get("action", "") or ""))
    exp = re.sub(r"^\s*\d+[.、]\s*", "", str(st.get("expect", "") or ""))
    norm = lambda x: re.sub(r"\s+", " ", x).strip()
    return (st.get("op", ""), norm(act), norm(exp),
            st.get("msg", ""), st.get("signal", ""), str(st.get("value", "")))


def _dedupe_steps(steps: List[dict]) -> List[dict]:
    """用例步骤去重: 同一步骤拆分/重复采集可能生成完全相同(忽略编号)的多条 → 保留首次。
    去重后按原 Excel 步骤(同 action+expect 视为同一逻辑步骤)重排 'N.' 序号前缀。"""
    out: List[dict] = []
    seen = set()
    logical: Dict[tuple, int] = {}       # (action, expect) → 分配的步骤序号
    for st in steps:
        fp = _step_fingerprint(st)
        if fp in seen:
            continue
        seen.add(fp)
        # 同一逻辑步骤(同原文 action/expect)的多个信号 tx 共享序号
        lk = _step_fingerprint_no_detail(st)
        if lk not in logical:
            logical[lk] = len(logical) + 1
        num = logical[lk]
        for field in ("action", "expect"):
            v = st.get(field)
            if v:
                st[field] = re.sub(r"^\d+[.、]\s*", f"{num}.",
                                   str(v), count=1)
        out.append(st)
    return out


def _step_fingerprint_no_detail(st: dict) -> tuple:
    """逻辑步骤指纹: 只看 op/action/expect(同一步拆出的多个信号 tx 归为同一步)"""
    act = re.sub(r"^\s*\d+[.、]\s*", "", str(st.get("action", "") or ""))
    exp = re.sub(r"^\s*\d+[.、]\s*", "", str(st.get("expect", "") or ""))
    norm = lambda x: re.sub(r"\s+", " ", x).strip()
    return (st.get("op", ""), norm(act), norm(exp))


def _neq_send_value(act: str, m_cancel) -> int:
    """'信号 ≠ N' / '信号 ≠ N1/N2/N3' 取一个"不在排除集合内"的值:
    解析 ≠ 后的所有数值(支持 0x 和 / 、 或 空格分隔); 取 0 起第一个不在集合内的值;
    集合为空(如 ≠?)默认 0。例: ≠1→0; ≠0→1; ≠0x1/0x2/0x3→0; ≠3/4/98/163→0"""
    # 取 "≠" 之后紧跟的连续数值/分隔符片段
    seg = ""
    m_seg = re.search(r"≠\s*((?:0[xX][0-9A-Fa-f]+|\d+)(?:\s*(?:[/、,，]|或者?|或|和|\s)\s*(?:0[xX][0-9A-Fa-f]+|\d+))*)", act)
    if m_seg:
        seg = m_seg.group(1)
    nums = set()
    for t in re.findall(r"0[xX][0-9A-Fa-f]+|\d+", seg or ""):
        try:
            nums.add(int(t, 0))
        except ValueError:
            pass
    if not nums and m_cancel is not None:
        tok = None
        if m_cancel.lastindex and m_cancel.lastindex >= 2:
            tok = m_cancel.group(2)
        if tok:
            try:
                nums.add(int(tok, 0))
            except ValueError:
                pass
    v = 0
    while v in nums:
        v += 1
    return v


def convert_case(c: dict, module: str, seq_no: int,
                 dbc=None, dbc_out: dict = None,
                 ctx: ConversionContext = None,
                 precheck: list = None) -> dict:
    if ctx is None:
        ctx = ConversionContext.from_builtin()
        if dbc is not None:
            ctx.dbc = dbc
    # 用例唯一标识符: 优先使用上传Excel的"用例唯一标识符"列(uid), 保持与原始用例一致
    uid = valid_uid(c.get("uid", ""))
    case_id = uid or f"{module}-{seq_no:03d}"
    case_name = c["name"]
    steps_out: List[dict] = []
    manual_points: List[str] = []
    pre_sigs = _pre_sigs_of(c["pre"])
    pre_remap = _pre_msg_remap(pre_sigs, ctx)
    ctype = case_type_of(c["name"])
    last_tx_msg = ""                              # 本用例最近一次tx的报文(超时步骤兜底定位)

    def _convert_step(act: str, exp: str, step_no: int) -> None:
        """转换单个步骤(或拆分后的一个 OR 分支) → steps_out/manual_points"""
        nonlocal steps_out, last_tx_msg, manual_points
        sim = step_simulatable(act)
        act_norm = act
        # "设置信号 = 值"写法 → 归一成"信号 = 值"; 双等号归一成单等号
        m_set = re.match(r"\d+\.设置([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?)", act)
        if m_set:
            act_norm = re.sub(r"设置", "", act, count=1)
        act_norm = act_norm.replace("＝", "=")
        m = re.match(r"\d+\.([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?)", act_norm)
        if not m:
            # 动词前缀剥离: "1.发送CCU_x = 0x4" → 信号=CCU_x
            m_v = re.match(r"\d+\.(?:模拟发送|发送|设置|写入)\s*([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?)", act_norm)
            if m_v:
                m = m_v
        if not m:
            # 宽松: 长句中的 "信号 = 值" / "信号 == 值"(取首个, 值大写0X亦兼容)
            m_loose = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*==?\s*(0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?)", act_norm)
            if m_loose:
                m = m_loose
        m_cancel = re.match(r"\d+\.([\w]+)\s*=?\s*≠\s*(0x[0-9A-Fa-f]+|\d+)?",
                            act_norm)
        if not m_cancel:
            m_cancel = re.search(
                r"设置?\s*([A-Za-z][\w]{2,})\s*=\s*≠\s*(0x[0-9A-Fa-f]+|\d+)?",
                act) or re.search(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*≠\s*(0x[0-9A-Fa-f]+|\d+)?",
                act)
        if not m_cancel:
            # 写法: "2.BMS_PackFireAlarm≠ 0x1" / "CCU_VehFltLvl ≠0x4" (≠ 前无 =)
            m_cancel = re.search(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*≠\s*(0x[0-9A-Fa-f]+|\d+)?",
                act_norm)
        # 阈值写法: "模拟发送CCU_ExtAmbT ＞ 85℃" / "CCU_x >= 5"
        m_thr = None if m else _THRESH_RE.search(act_norm)
        # 报文超时: 0x前缀或裸8位hex("空调报文18FF0F19丢失或超时")
        m_t_less = re.search(r"报文\s*(0[xX][0-9A-Fa-f]{8}).*超时\s*[＜<]\s*(\d+)ms", act) or \
                   re.search(r"报文\s*([0-9A-Fa-f]{8}).*超时\s*[＜<]\s*(\d+)ms", act)
        m_t_over = re.search(r"报文\s*(0[xX][0-9A-Fa-f]{8}).*超时\s*[≥>]\s*(\d+)ms", act) or \
                   re.search(r"报文\s*([0-9A-Fa-f]{8}).*超时\s*[≥>]\s*(\d+)ms", act)
        # 无报文ID/占位符写法: "报文超时＜TMsg_Cyclex10（1000ms）" / "报文超时≥ 1000ms"
        m_to = _MSG_TIMEOUT_RE.search(act_norm)
        m_ign_on = re.search(r"(?<![A-Za-z0-9])IGN?\s*ON(?![A-Za-z0-9])", act, re.I) or \
                   bool(re.search(r"上电", act) and not re.search(r"断电", act))
        m_ign_off = re.search(r"(?<![A-Za-z0-9])IGN?\s*OFF(?![A-Za-z0-9])", act, re.I) or \
                    bool(re.search(r"断电|下电", act))

        if not sim:
            # 待定值写法(信号 =（故障码待定）)已被 _SIM_PATTERNS 命中;
            # 但若 m 未取到(如带空格/括号), 在此兜底解析为随机值 tx
            m_rnd = _RANDOM_ASSIGN_RE.search(act_norm)
            if m_rnd:
                tx_steps = _build_tx_steps(act, act_norm, exp, pre_sigs,
                                           ctx, dbc_out)
                if tx_steps:
                    steps_out.extend(tx_steps)
                    last_tx_msg = tx_steps[-1].get("msg") or last_tx_msg
                    return
            manual_points.append(f"{act} （期望: {exp or '—'}）")
            steps_out.append({"op": "wait", "action": f"{act} [人工验证点]",
                              "duration_ms": 10, "expect": exp or "人工确认",
                              "manual": True})
            _pc_add(precheck, case_id, case_name, module, step_no, act,
                    "manual_point", "无自动可模拟操作, 转人工验证", exp)
            return

        if m_ign_off or m_ign_on:
            # 同一步里还带信号置值(如 "IG OFF && BDM_VehLockSt ==1:Locked"、
            # "配置字：ABSCtrlrCfg ==01:科密，整车上电") → 先发信号, 再切 IGN
            extra = _build_tx_steps(act, act_norm, exp, pre_sigs, ctx, dbc_out)
            if extra:
                steps_out.extend(extra)
                last_tx_msg = extra[-1].get("msg") or last_tx_msg
            if m_ign_off:
                steps_out.append({"op": "ign_off", "action": act, "expect": exp})
            else:
                steps_out.append({"op": "ign_on", "action": act, "expect": exp})
        elif m_t_less or m_t_over or m_to:
            # 报文超时/丢失: 停发报文模拟
            #   ＜/≤ 阈值: 停发时长 = 阈值×0.6(不触发被测件超时判定, 保持原显示)
            #   ≥/＞ 阈值: 停发时长 = max(阈值, 周期×15) + 200ms
            #     —— 超时判定要求报文缺失超过 15 个周期(见 TIMEOUT_OVER_CYCLES),
            #        避免停发时间不够导致步骤不通过
            if m_to:
                op = m_to.group("op")
                thr_ms = int(m_to.group("nms")) if m_to.group("nms") else None
                n_cyc = int(m_to.group("n")) if m_to.group("n") else None
                if m_to.group("ms"):
                    thr_ms = int(m_to.group("ms"))
            else:
                op = "＜" if m_t_less else "≥"
                thr_ms = int((m_t_less or m_t_over).group(2))
                n_cyc = None
            # 报文来源: 步骤内显式ID → 前提信号定义 → 本用例上一条tx的报文
            mid_hex = None
            if m_t_less or m_t_over:
                mid_raw = (m_t_less or m_t_over).group(1).upper()
                mid_hex = mid_raw[2:] if mid_raw.startswith("0X") else mid_raw
            else:
                m_id = re.search(r"(?:0[xX])?([0-9A-Fa-f]{8})(?![0-9A-Fa-f])", act)
                if m_id:
                    mid_hex = m_id.group(1).upper()
            cyc_hint = 0
            if not mid_hex and pre_sigs:
                mid_raw = str(pre_sigs[0][0]).upper()
                mid_hex = mid_raw[2:] if mid_raw.startswith("0X") else mid_raw
                try:
                    cyc_hint = int(pre_sigs[0][2] or 0)
                except (TypeError, ValueError):
                    cyc_hint = 0
            if not mid_hex:
                # 前提里其它写法: "I_EHPS_DM1（0x18FECA9B），周期100ms" / "18FFD02A;"
                pre_txt = c.get("pre", "") or ""
                m_pre = re.search(r"0[xX]([0-9A-Fa-f]{8})", pre_txt)
                if not m_pre:
                    m_pre = re.search(
                        r"(?<![0-9A-Fa-f])([0-9A-Fa-f]{8})(?![0-9A-Fa-f])", pre_txt)
                    if m_pre and not re.search(r"[A-Fa-f]", m_pre.group(1)):
                        m_pre = None              # 纯数字(日期/编号)不当作报文ID
                if m_pre:
                    mid_hex = m_pre.group(1).upper()
            mn = ""
            if mid_hex and re.fullmatch(r"[0-9A-F]{8}", mid_hex):
                mn = f"MSG_{mid_hex}"
            elif last_tx_msg:
                mn = last_tx_msg
            mn = pre_remap.get(mn, mn)
            if not mn:
                manual_points.append(f"{act} （未找到超时报文, 期望: {exp or '—'}）")
                steps_out.append({"op": "wait",
                                  "action": f"{act} [报文未定位-人工]",
                                  "duration_ms": 10, "expect": exp or "人工确认",
                                  "manual": True})
                _pc_add(precheck, case_id, case_name, module, step_no, act,
                        "message_not_found", "报文超时步骤无法定位报文", exp)
                return
            ctx.register_msg_def("0x" + mn[4:], mn, dbc_out)
            md = ctx.msg_def(mn) or {}
            try:
                cycle_ms = int(md.get("cycle_ms") or cyc_hint or 100)
            except (TypeError, ValueError):
                cycle_ms = 100
            if thr_ms is None:
                thr_ms = (n_cyc or 10) * cycle_ms
            is_ge = op in ("≥", "≧", "＞", ">")
            if is_ge:
                dur = max(int(thr_ms), cycle_ms * TIMEOUT_OVER_CYCLES) + 200
            else:
                dur = max(50, min(int(thr_ms * 0.6), int(thr_ms) - 50))
            steps_out.append({"op": "stop_tx", "action": act, "msg": mn,
                              "duration_ms": dur, "expect": exp})
            if is_ge:
                steps_out.append({"op": "resume_tx", "action": act + " 恢复",
                                  "msg": mn})
        elif _RANDOM_ASSIGN_RE.search(act_norm):
            # "信号 =（故障码待定）" → 在信号范围内随机取值发送
            tx_steps = _build_tx_steps(act, act_norm, exp, pre_sigs,
                                       ctx, dbc_out)
            if tx_steps:
                steps_out.extend(tx_steps)
                last_tx_msg = tx_steps[-1].get("msg") or last_tx_msg
                return
            manual_points.append(f"{act} （信号未注册, 期望: {exp or '—'}）")
            steps_out.append({"op": "wait",
                              "action": f"{act} [信号未注册-人工]",
                              "duration_ms": 10, "expect": exp or "人工确认",
                              "manual": True})
            return
        elif m:
            tx_steps = _build_tx_steps(act, act_norm, exp, pre_sigs,
                                       ctx, dbc_out)
            if tx_steps:
                steps_out.extend(tx_steps)
                last_tx_msg = tx_steps[-1].get("msg") or last_tx_msg
                return
            mn, real = _msg_of(m.group(1), pre_sigs, ctx, dbc_out)
            if not mn:
                # 报文可从前置兜底, 或标记人工
                if pre_sigs:
                    mn = f"MSG_{pre_sigs[0][0][2:]}"
                    real = m.group(1)
                    # 前提全名后缀匹配兜底(CruGear → CCU_CruGear)
                    _pm = pre_sigs[0][1]
                    if "/" not in _pm and _pm.endswith(m.group(1)):
                        real = _pm
                    # 兜底报文登记定义(供归一校验与yaml messages段)
                    ctx.register_msg_def(pre_sigs[0][0], mn, dbc_out)
                else:
                    manual_points.append(f"{act} （信号未注册, 期望: {exp or '—'}）")
                    steps_out.append({"op": "wait",
                                      "action": f"{act} [信号未注册-人工]",
                                      "duration_ms": 10, "expect": exp or "人工确认",
                                      "manual": True})
                    _pc_add(precheck, case_id, case_name, module, step_no, act,
                            "signal_not_found", f"信号 {m.group(1)} 未注册", exp)
                    return
            # 信号名归一: 用例旧名/短名 → 报文内真实信号名(唯一候选才替换)
            real = _normalize_signal(real, mn, ctx, dbc_out)
            if not real:
                manual_points.append(f"{act} （信号无法定位, 期望: {exp or '—'}）")
                steps_out.append({"op": "wait",
                                  "action": f"{act} [信号未定位-人工]",
                                  "duration_ms": 10, "expect": exp or "人工确认",
                                  "manual": True})
                _pc_add(precheck, case_id, case_name, module, step_no, act,
                        "signal_ambiguous",
                        f"信号 {m.group(1)} 在报文 {mn} 中无法唯一匹配", exp)
                return
            phys_val = _to_physical_value(m.group(2), act_norm[m.end():],
                                          real, mn, ctx, dbc_out)
            steps_out.append({"op": "tx", "action": act, "msg": mn, "signal": real,
                              "value": phys_val, "expect": exp})
            last_tx_msg = mn
        elif m_cancel:
            mn, real = _msg_of(m_cancel.group(1), pre_sigs, ctx, dbc_out)
            if not mn and pre_sigs:
                mn = f"MSG_{pre_sigs[0][0][2:]}"
                real = m_cancel.group(1)
                _pm = pre_sigs[0][1]
                if _pm.endswith(m_cancel.group(1)):
                    real = _pm
            if mn:
                real = _normalize_signal(real, mn, ctx, dbc_out)
            if mn and real:
                # "信号 ≠ N" → 发送与原值不同的具体值: N>0 时取 N-1(如 ≠1→0, ≠0x3→2);
                # N=0(如 ≠0) 时取 1。不能一律发0(否则 "≠1" 会被误写成"发送0")
                send_val = _neq_send_value(act, m_cancel)
                steps_out.append({"op": "tx", "action": act, "msg": mn,
                                  "signal": real, "value": send_val,
                                  "expect": exp or "取消弹窗/报警音"})
                last_tx_msg = mn
            else:
                manual_points.append(f"{act} （信号未注册, 期望: {exp or '—'}）")
                steps_out.append({"op": "wait", "action": f"{act} [信号未注册-人工]",
                                  "duration_ms": 10, "expect": exp or "人工确认",
                                  "manual": True})
                _pc_add(precheck, case_id, case_name, module, step_no, act,
                        "signal_not_found", f"取消值信号 {m_cancel.group(1)} 未注册", exp)
        elif m_thr:
            sig_tok, op_raw, thr_tok = (m_thr.group(1), m_thr.group(2),
                                        m_thr.group(3))
            unit_tok = (m_thr.group(4) or "").strip()
            unit = re.split(r"[\s\[（(]", unit_tok)[0] if unit_tok else ""
            mn, real = _msg_of(sig_tok, pre_sigs, ctx, dbc_out)
            real = _normalize_signal(real, mn, ctx, dbc_out) if mn else ""
            if not mn or not real:
                reason = "signal_ambiguous" if (mn and not real) else "signal_not_found"
                detail = f"信号 {sig_tok} 未定位到报文/信号"
                val = None
            else:
                meta = ctx.signal_meta(mn, real)
                val, r = resolve_threshold(meta, op_raw, float(thr_tok),
                                           unit, ctx.rules)
                reason = "" if r == "ok" else r
                detail = f"{mn}.{real} {op_raw} {thr_tok}{unit}"
            if val is not None:
                steps_out.append({"op": "tx", "action": act, "msg": mn,
                                  "signal": real, "value": val, "expect": exp})
                last_tx_msg = mn
            else:
                tag = {"unit_mismatch": "单位不匹配",
                       "threshold_unrepresentable": "阈值不可表示",
                       "no_signal_meta": "信号未定义",
                       "signal_ambiguous": "信号不唯一",
                       "signal_not_found": "信号未注册"}.get(reason, "阈值无法换算")
                manual_points.append(f"{act} （{tag}, 期望: {exp or '—'}）")
                steps_out.append({"op": "wait",
                                  "action": f"{act} [阈值不可表示-人工:{tag}]",
                                  "duration_ms": 10, "expect": exp or "人工确认",
                                  "manual": True})
                _pc_add(precheck, case_id, case_name, module, step_no, act,
                        reason or "threshold_unrepresentable", detail, exp)
        else:
            steps_out.append({"op": "wait", "action": act, "duration_ms": 10,
                              "expect": exp or ""})


    for step_no, st in enumerate(c["steps"], 1):
        act = st["action"].strip()
        exp = st["expect"].strip()
        # 原文笔误归一: "信号= =0" / "信号 = = 0" 这类中间多一个空格的等号 → "信号 =0"
        # (否则会被误判成非可模拟/人工步骤, 导致取消步骤只等待不发信号)
        act = re.sub(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*=\s*(?=0[xX]|\-?\d)",
                     lambda m: m.group(1) + " =", act)
        # "或"关系步骤 → 拆成多个分支分别执行(每个分支各执行一次)
        branches = _split_or_branches(act, pre_sigs, ctx, step_no)
        for br in branches:
            _convert_step(br, exp, step_no)
    # ---- 步骤去重: 同一步骤拆分后可能生成完全相同的多条(如多信号 tx) → 只保留首个 ----
    steps_out = _dedupe_steps(steps_out)
    n_auto = sum(1 for s in steps_out if s["op"] in ("tx", "stop_tx", "resume_tx",
                                                     "ign_on", "ign_off"))
    case_doc = {
        "case_id": case_id,
        "name": case_name,
        "type": ctype,
        "level": c["level"] or "P2",
        "strategy": c.get("strategy", ""),
        "pre": str(c.get("pre", "") or ""),
        "source": "xlsx",
        "module": module,
        "steps": steps_out,
        "_stats": {"auto_ops": n_auto, "manual_points": len(manual_points),
                   "total": len(steps_out), "simulatable": n_auto > 0},
        "_manual_points": manual_points,
    }
    # 源xlsx定位信息(供运行后把结果回填到上传用例的拷贝/测试用例报告)
    if c.get("_row") is not None:
        case_doc["_src"] = {"sheet": module, "row": c.get("_row"),
                            "step_rows": list(c.get("_step_rows") or []),
                            "header_row": c.get("_header_row")}
    # 伴随持续发送报文(项目档案 background_tx 规则): 如 IC常显"充电界面"用例
    # 需全程同时发送网关 NM 报文 0x18FFA0D0(MSG_18FFA0D0)
    bg = ctx.background_msgs(module, case_name, case_id) if ctx is not None else []
    if bg:
        case_doc["bg_msgs"] = bg
        for mn in bg:
            if str(mn).startswith("MSG_"):
                ctx.register_msg_def("0x" + str(mn)[4:], str(mn), dbc_out)
    return case_doc


# ---------------------------------------------------------------- 导入入口

def _archive_old_imports(out_dir: str, archive_dir: str,
                         keep_snapshots: int, keep_path: str) -> list:
    """只保留最新 keep_snapshots 份 imported_*.yaml, 其余移入 archive_dir"""
    import glob
    import shutil
    moved = []
    if not keep_snapshots or keep_snapshots <= 0:
        return moved
    files = sorted(glob.glob(os.path.join(out_dir, "imported_*.yaml")))
    keep_set = {os.path.abspath(p) for p in files[-keep_snapshots:]}
    keep_set.add(os.path.abspath(keep_path))
    for p in files:
        if os.path.abspath(p) in keep_set:
            continue
        os.makedirs(archive_dir, exist_ok=True)
        dst = os.path.join(archive_dir, os.path.basename(p))
        if os.path.exists(dst):
            stem, ext = os.path.splitext(os.path.basename(p))
            dst = os.path.join(archive_dir,
                               f"{stem}_{int(time.time() * 1000)}{ext}")
        try:
            shutil.move(p, dst)
            moved.append(os.path.basename(p))
        except OSError:
            pass
    return moved


def import_xlsx(xlsx_path: str, out_dir: str = None,
                only_simulatable: bool = False, dbc_path: str = None,
                ctx: ConversionContext = None,
                archive_dir: str = None, keep_snapshots: int = 0,
                precheck_dir: str = None) -> dict:
    """导入xlsx(多sheet) → 每sheet一个模块; 产出合并yaml; 返回统计
    ctx: 项目档案转换上下文(ConversionContext); 缺省用内置徐工数据兜底
    dbc_path: 兼容旧调用 — ctx 无 DBC 时解析该 DBC 作为兜底
    archive_dir/keep_snapshots: 成功后把旧 imported_*.yaml 归档, 只留最新 N 份
    precheck_dir: 转换预检报告(precheck_*.json)输出目录"""
    import glob
    import yaml
    import runtime as _rt
    sheet_cases = parse_xlsx(xlsx_path)
    if ctx is None:
        ctx = ConversionContext.from_builtin(dbc_path)
    elif dbc_path and ctx.dbc is None:
        try:
            from dbc_importer import parse_dbc
            ctx.dbc = parse_dbc(dbc_path)
        except Exception as e:                    # noqa: BLE001
            print(f"[warn] DBC兜底解析失败(忽略): {e}")
    dbc = ctx.dbc
    out, skipped, precheck = [], [], []
    skipped_auto = 0
    auto_no_converted = 0          # 自动化=否 但仍被转换的用例数(不再过滤)
    modules: Dict[str, int] = {}
    dbc_msgs: Dict[str, dict] = {}                # 导入产物需要的报文定义
    seq = 0
    used_ids: Dict[str, int] = {}                  # 用例ID去重: uid重复时追加序号
    for module, cases in sheet_cases.items():
        # 不再按"自动化"列过滤: 全部用例都转换(自动化=否 的也转换;
        # 无法模拟的步骤在 convert_case 里自动转人工验证点)
        for c in cases:
            seq += 1
            if is_hardwire_case(c):
                # 硬线触发用例: 不做自动测试用例转换
                skipped.append((c.get("name", f"用例{seq}"), "硬线触发用例(不转自动用例)"))
                continue
            if c.get("automated") == "no":
                auto_no_converted += 1
            try:
                cc = convert_case(c, module, seq, dbc, dbc_msgs,
                                  ctx=ctx, precheck=precheck)
                base_cid = cc["case_id"]
                n_dup = used_ids.get(base_cid, 0)
                if n_dup:
                    cc["case_id"] = f"{base_cid}-{n_dup + 1}"
                used_ids[base_cid] = n_dup + 1
            except Exception as e:                # noqa: BLE001
                skipped.append((c.get("name", f"用例{seq}"), str(e)))
                continue
            if only_simulatable and not cc["_stats"]["simulatable"]:
                skipped.append((cc["name"], "无可模拟操作步骤"))
                continue
            out.append(cc)
            modules[module] = modules.get(module, 0) + 1

    # ---- 最终校验: tx步骤的报文/信号必须有可执行定义, 否则降级为人工步骤 ----
    # (项目报文定义: builtin popup_db/矩阵/DBC + 导入产物 dbc_msgs; 防runner KeyError)
    n_degraded = 0
    try:
        msg_defs = {name: set((d.get("signals") or {}).keys())
                    for name, d in (ctx.msg_defs or {}).items()}
        for name, dm in dbc_msgs.items():
            # 并集: 某来源可能只有部分信号, 矩阵/DBC定义更完整, 不能setdefault跳过
            msg_defs[name] = msg_defs.get(name, set()) | set(dm.signals)
        for cc in out:
            for step_no, st in enumerate(cc["steps"], 1):
                if st["op"] not in ("tx", "stop_tx", "resume_tx"):
                    continue
                sigs = msg_defs.get(st.get("msg", ""))
                if sigs is None or (st["op"] == "tx" and
                                    st.get("signal", "") not in sigs):
                    n_degraded += 1
                    _pc_add(precheck, cc["case_id"], cc["name"], cc["module"],
                            step_no, st.get("action", ""), "degraded_tx",
                            f"{st.get('msg', '')}.{st.get('signal', '')} 无报文/信号定义",
                            st.get("expect", ""))
                    st.pop("msg", None), st.pop("signal", None), \
                        st.pop("value", None)
                    st["op"] = "wait"
                    st["action"] = st["action"] + " [报文/信号未定义-人工]"
                    st["duration_ms"] = 10
                    st["manual"] = True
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
    n_dup = 1
    while os.path.exists(yaml_path):
        yaml_path = os.path.join(out_dir, f"imported_{stamp}_{n_dup}.yaml")
        n_dup += 1
    # 导入产物命中的报文 → yaml messages:段 (runner自动注册, 见main.py load_cases)
    msgs_yaml = []
    for name, dm in dbc_msgs.items():
        sig_list = [{"name": s.name, "start_bit": s.start_bit,
                     "length": s.length, "scale": s.scale,
                     "offset": s.offset, "init": 0}
                    for s in dm.signals.values()]
        # 合并项目报文定义里同名报文的其它信号(避免运行时定义被覆盖后丢失)
        extra = (ctx.msg_defs or {}).get(name)
        if extra:
            have = {x["name"] for x in sig_list}
            for sn, sd in (extra.get("signals") or {}).items():
                if sn not in have:
                    sig_list.append({"name": sn, "start_bit": sd["start_bit"],
                                     "length": sd["length"], "scale": sd["scale"],
                                     "offset": sd["offset"], "init": sd.get("init", 0)})
        msgs_yaml.append({
            "name": name,
            "msg_id": f"0x{dm.frame_id:08X}",
            "cycle_ms": int(dm.cycle_ms or 100),
            "dlc": dm.dlc,
            "signals": sig_list,
        })
    header = (f"# 由xlsx导入生成: {os.path.basename(xlsx_path)}\n"
              f"# 导入时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
              f"# 模块(sheet): {', '.join(sheet_cases)}\n"
              f"# 用例数: {len(out)} (跳过{len(skipped)}条; "
              f"自动化=否 {auto_no_converted}条也已转换)\n"
              f"# DBC兜底报文: {len(msgs_yaml)}个 ← "
              f"{os.path.basename(dbc_path) if dbc_path else '-'}\n")
    payload = {"cases": out,
               "source_xlsx": os.path.basename(xlsx_path)}
    if msgs_yaml:
        payload["messages"] = msgs_yaml
    _rt.atomic_write_text(
        yaml_path,
        header + yaml.safe_dump(payload, allow_unicode=True,
                                sort_keys=False, default_flow_style=False))

    # ---- 转换预检报告(未命中信号/不可表示阈值/降级步骤) ----
    by_reason: Dict[str, int] = {}
    for it in precheck:
        by_reason[it["reason"]] = by_reason.get(it["reason"], 0) + 1
    precheck_report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "xlsx": os.path.basename(xlsx_path),
        "yaml": os.path.basename(yaml_path),
        "imported": len(out),
        "skipped": len(skipped),
        "skipped_auto": skipped_auto,
        "auto_no_converted": auto_no_converted,
        "degraded": n_degraded,
        "by_reason": by_reason,
        "total_items": len(precheck),
        "items": precheck[:500],
    }
    precheck_path = ""
    if precheck_dir:
        try:
            os.makedirs(precheck_dir, exist_ok=True)
            precheck_path = os.path.join(precheck_dir, f"precheck_{stamp}.json")
            _rt.atomic_write_json(precheck_path, precheck_report)
            olds = sorted(glob.glob(os.path.join(precheck_dir, "precheck_*.json")))
            for p in olds[:-20]:
                try:
                    os.remove(p)
                except OSError:
                    pass
        except Exception as e:                    # noqa: BLE001
            print(f"[warn] 写转换预检报告失败: {e}")
    archived = []
    if archive_dir and keep_snapshots and keep_snapshots > 0:
        archived = _archive_old_imports(out_dir, archive_dir,
                                        keep_snapshots, yaml_path)

    total_auto = sum(c["_stats"]["auto_ops"] for c in out)
    total_manual = sum(c["_stats"]["manual_points"] for c in out)
    module_counts = {k: v for k, v in modules.items()}
    return {
        "yaml": yaml_path,
        "imported": len(out),
        "skipped": skipped,
        "skipped_auto": skipped_auto,
        "auto_no_converted": auto_no_converted,
        "total_auto_ops": total_auto,
        "total_manual_points": total_manual,
        "modules": module_counts,
        "sheets": list(sheet_cases),
        "precheck": precheck_report,
        "precheck_path": precheck_path,
        "archived": archived,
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

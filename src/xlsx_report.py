# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 测试结果回填 & 结果报告xlsx
================================================
测试运行结束后:
  1. 把每条用例的结果(通过/失败, 含人工点击通过/失败)写回**上传的测试用例xlsx**:
     回填到原表已有的 P/F 结果列(如 J 列 'P/F'), 通过=P / 失败=F(绿/红底色);
     历史版本新增的"测试结果"文本列会被删除; 未测试行保持原有 NT/NA/P/F 不动
  2. 另存一份《测试用例结果报告》xlsx 到 reports/ (report_<stamp>_cases.xlsx):
     - 原测试用例sheet + P/F 结果列回填(与上传文件一致)
     - 追加"测试结果明细"sheet: 每条用例的每个步骤/期望/步骤结果/备注(逐行罗列)
  用例行定位: 通过 xlsx_importer.parse_xlsx 重新解析源xlsx, 按导入顺序
  (module-序号)还原 case_id → (sheet, 用例行, 步骤行, 表头行), 新旧导入yaml均适用。
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import time
from copy import copy
from typing import Dict, List, Optional, Tuple

import runtime as _rt

RESULT_HEADER = "测试结果"
RESULT_HEADER_ALIASES = ("测试结果", "执行结果", "用例结果", "结果")
PASS_TXT, FAIL_TXT = "通过", "失败"
DETAIL_SHEET = "测试结果明细"

_PASS_FILL = "C6EFCE"
_PASS_FONT = "006100"
_FAIL_FILL = "FFC7CE"
_FAIL_FONT = "9C0006"


def _case_map_from_xlsx(xlsx_path: str) -> Dict[str, dict]:
    """重新解析源xlsx, 按导入顺序还原 case_id → 定位信息
    (case_id 规则与 xlsx_importer 一致: 优先 Excel 用例唯一标识符 uid,
     uid 重复时追加 -2/-3...)"""
    from xlsx_importer import parse_xlsx, valid_uid
    sheets = parse_xlsx(xlsx_path)
    out: Dict[str, dict] = {}
    seq = 0
    used: Dict[str, int] = {}
    for module, cases in sheets.items():
        for c in cases:
            seq += 1
            base = valid_uid(c.get("uid", "")) or f"{module}-{seq:03d}"
            n = used.get(base, 0)
            cid = base if n == 0 else f"{base}-{n + 1}"
            used[base] = n + 1
            out[cid] = {"sheet": module, "row": c.get("_row"),
                        "step_rows": list(c.get("_step_rows") or []),
                        "header_row": c.get("_header_row", 1)}
    return out


def _candidate_xlsx(profile) -> List[str]:
    dirs = []
    try:
        dirs += [profile.paths.uploads_cases_dir, profile.paths.uploads_dir,
                 os.path.join(profile.data_root, "uploads"),
                 os.path.join(profile.data_root, "reports", "uploads")]
    except Exception:                             # noqa: BLE001
        pass
    seen, out = set(), []
    for d in dirs:
        if not d or d in seen:
            continue
        seen.add(d)
        for p in glob.glob(os.path.join(d, "*.xlsx")):
            if os.path.basename(p).startswith(("~$", "report_")):
                continue
            out.append(p)
    out.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return out


def find_source_xlsx(profile, case_ids, hint: str = "") -> Tuple[str, Dict[str, dict]]:
    """定位当前用例对应的上传xlsx及 case_id→行号映射"""
    case_ids = set(case_ids or ())
    cands: List[str] = []
    if hint:
        if os.path.isabs(hint) and os.path.isfile(hint):
            cands.append(hint)
        else:
            try:
                for d in (profile.paths.uploads_cases_dir, profile.paths.uploads_dir,
                          os.path.join(profile.data_root, "reports", "uploads")):
                    p = os.path.join(d, hint)
                    if os.path.isfile(p):
                        cands.append(p)
            except Exception:                     # noqa: BLE001
                pass
    cands += [p for p in _candidate_xlsx(profile) if p not in cands]
    for p in cands:
        try:
            cmap = _case_map_from_xlsx(p)
        except Exception:                         # noqa: BLE001
            continue
        if not case_ids or any(cid in cmap for cid in case_ids):
            return p, cmap
    return "", {}


def _is_result_header(v) -> bool:
    """是否"测试结果"列(避免误匹配'期望结果'等含'结果'的列)"""
    t = re.sub(r"\s+", "", str(v or ""))
    if not t:
        return False
    if t in ("测试结果", "执行结果", "用例结果", "结果"):
        return True
    return any(k in t for k in ("测试结果", "执行结果", "用例结果"))


def _is_pf_header(v) -> bool:
    """是否原有 P/F 结果列(如 'P/F'、'P/F/NA/NT')"""
    t = re.sub(r"\s+", "", str(v or "")).upper()
    return bool(t) and ("P/F" in t or t == "PF")


def _locate_pf_col(ws, header_row: int) -> int:
    """定位原表 P/F 结果列(如 J 列 'P/F'); 同时删除历史版本新增的
    '测试结果/执行结果/用例结果' 文本列(按原表只回填 P/F 列)"""
    maxc = ws.max_column or 1
    pf_col, text_cols = 0, []
    for c in range(1, maxc + 1):
        v = ws.cell(row=header_row, column=c).value
        if not pf_col and _is_pf_header(v):
            pf_col = c
        elif _is_result_header(v):
            text_cols.append(c)
    # 删除多余的"测试结果"文本列(倒序删, 避免列号偏移);
    # 若原表没有 P/F 列, 则把其中一列改名为 P/F 继续使用
    if text_cols:
        keep = 0 if pf_col else text_cols[0]
        for c in reversed(text_cols):
            if c == keep:
                continue
            ws.delete_cols(c)
            if pf_col and c < pf_col:
                pf_col -= 1
        if keep:
            ws.cell(row=header_row, column=keep, value="P/F")
            pf_col = keep
    if pf_col:
        return pf_col
    col = (ws.max_column or 1) + 1
    cell = ws.cell(row=header_row, column=col, value="P/F")
    try:                                          # 沿用相邻表头样式
        ref = ws.cell(row=header_row, column=col - 1)
        if ref.has_style:
            cell.font = copy(ref.font)
            cell.fill = copy(ref.fill)
            cell.border = copy(ref.border)
            cell.alignment = copy(ref.alignment)
    except Exception:                             # noqa: BLE001
        pass
    try:
        from openpyxl.utils import get_column_letter
        ws.column_dimensions[get_column_letter(col)].width = 10
    except Exception:                             # noqa: BLE001
        pass
    return col


def _style_result_cell(cell, passed: bool):
    try:
        from openpyxl.styles import Font, PatternFill, Alignment
        cell.fill = PatternFill("solid", fgColor=_PASS_FILL if passed else _FAIL_FILL)
        cell.font = Font(bold=True, color=_PASS_FONT if passed else _FAIL_FONT)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    except Exception:                             # noqa: BLE001
        pass


def _add_detail_sheet(wb, results, cmap: Dict[str, dict]):
    from openpyxl.styles import Font, PatternFill, Alignment
    if DETAIL_SHEET in wb.sheetnames:
        del wb[DETAIL_SHEET]
    ws = wb.create_sheet(DETAIL_SHEET)
    headers = ["用例ID", "模块", "用例名称", "结果", "步骤序号",
               "测试步骤", "期望结果", "步骤结果", "实际/备注"]
    ws.append(headers)
    for c in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=c)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4472C4")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r in results:
        passed = bool(getattr(r, "passed", False))
        cid = getattr(r, "case_id", "")
        sheet = (cmap.get(cid) or {}).get("sheet", "")
        steps = getattr(r, "steps", []) or []
        if not steps:
            ws.append([cid, sheet, getattr(r, "name", ""),
                       PASS_TXT if passed else FAIL_TXT, "", "", "", "", ""])
            continue
        for s in steps:
            ws.append([
                cid, sheet, getattr(r, "name", ""),
                PASS_TXT if passed else FAIL_TXT,
                getattr(s, "index", ""),
                str(getattr(s, "action", "") or ""),
                str(getattr(s, "expect", "") or ""),
                "通过" if getattr(s, "passed", False) else "失败",
                str(getattr(s, "detail", "") or ""),
            ])
            row = ws.max_row
            ws.cell(row=row, column=8).font = Font(
                color=_PASS_FONT if getattr(s, "passed", False) else _FAIL_FONT)
    widths = [16, 14, 26, 8, 8, 42, 34, 9, 36]
    from openpyxl.utils import get_column_letter
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"


def _save_wb_atomic(wb, dst: str) -> None:
    d = os.path.dirname(os.path.abspath(dst))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".tmp_{os.getpid()}_{int(time.time() * 1000)}.xlsx")
    wb.save(tmp)
    _rt._replace_with_retry(tmp, dst)


def write_xlsx_result_report(results, out_dir: str, profile,
                             stamp: str = "", source_xlsx: str = "",
                             case_src: Optional[dict] = None
                             ) -> Tuple[str, str]:
    """回填结果到上传的测试用例xlsx, 并输出结果报告xlsx。
    返回 (report_xlsx路径, 已回填的上传xlsx路径); 失败抛异常由调用方记录。"""
    import openpyxl
    results = list(results or [])
    case_ids = [getattr(r, "case_id", "") for r in results]
    src_path, cmap = find_source_xlsx(profile, case_ids, source_xlsx)
    if case_src:                                  # 导入yaml自带的定位优先覆盖
        for cid, s in case_src.items():
            if s and s.get("row") is not None:
                cmap[cid] = dict(s)
    wb = openpyxl.load_workbook(src_path) if src_path else openpyxl.Workbook()
    if not src_path:
        try:
            wb.remove(wb.active)
        except Exception:                         # noqa: BLE001
            pass
    # 1) 原测试用例sheet: 按用例行写入 通过/失败
    by_sheet: Dict[str, list] = {}
    for r in results:
        cid = getattr(r, "case_id", "")
        loc = cmap.get(cid)
        if not loc or loc.get("row") is None:
            continue
        by_sheet.setdefault(loc.get("sheet", ""), []).append((r, loc))
    for sheet, items in by_sheet.items():
        if sheet not in wb.sheetnames:
            continue
        ws = wb[sheet]
        header_row = int(items[0][1].get("header_row") or 1)
        pf_col = _locate_pf_col(ws, header_row)   # 只回填原表 P/F 列(如 J 列)
        for r, loc in items:
            passed = bool(getattr(r, "passed", False))
            row = int(loc["row"])
            cell = ws.cell(row=row, column=pf_col,
                           value="P" if passed else "F")
            _style_result_cell(cell, passed)
    # 2) 追加"测试结果明细" sheet (逐条步骤/期望/结果, 与界面展示一致)
    try:
        _add_detail_sheet(wb, results, cmap)
    except Exception:                             # noqa: BLE001
        pass
    # 3) 保存结果报告xlsx + 回填到上传的测试用例
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    os.makedirs(out_dir, exist_ok=True)
    report_path = os.path.join(out_dir, f"report_{stamp}_cases.xlsx")
    _save_wb_atomic(wb, report_path)
    updated_src = ""
    if src_path:
        try:
            _save_wb_atomic(wb, src_path)
            updated_src = src_path
        except Exception:                         # noqa: BLE001
            # 上传的xlsx可能正被Excel打开占用 → 报告已生成, 跳过回填原文件
            try:
                with open(report_path, "rb") as f:
                    _rt.atomic_write_bytes(src_path, f.read())
                updated_src = src_path
            except Exception:                     # noqa: BLE001
                updated_src = ""
    return report_path, updated_src

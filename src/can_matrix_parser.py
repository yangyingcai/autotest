# -*- coding: utf-8 -*-
"""
CAN矩阵解析器(表头自动识别, 兼容不同项目模板)
==============================================
读取 CAN 矩阵 xlsx → 信号位级布局 JSON:
{
  "messages": {
     "<矩阵报文名>": {
        "msg_id": "0x18F345D0", "cycle_ms": 100, "dlc": 8,
        "signals": {"CCU_VehFltLvl": {"start_bit": 0, "length": 4,
                                        "scale": 1.0, "offset": 0.0, "init": 0,
                                        "min": 0, "max": 7, "unit": "", "signed": false}}
     }
  },
  "signal_index": {"CCU_VehFltLvl": "<矩阵报文名>"}
}

表头按中英文别名自动识别(如 Msg Name/报文名称, Start Bit/起始位, Resolution/分辨率),
不再依赖固定列号; 也可显式传 column_map(1-based)覆盖。

用法:
    python can_matrix_parser.py <矩阵xlsx> [--sheet IDCU_InfoCAN1] [--out matrix.json]
"""
from __future__ import annotations

import json
import os
import re
import sys

import openpyxl


class MatrixParseError(ValueError):
    pass


# 表头别名(归一化后比较: 小写、去空白/点)
_HEADER_ALIASES = {
    "msg_name": ["msg name", "message name", "报文名称", "报文名", "消息名称"],
    "msg_id": ["msg id", "message id", "报文id", "报文标识符", "帧id", "can id",
               "标识符", "id"],
    "cycle_ms": ["msg cycle time (ms)", "cycle time (ms)", "msg cycle time",
                 "cycle time", "cycle", "cycle_ms", "周期(ms)", "发送周期", "周期"],
    "dlc": ["msg length (byte)", "msg length", "data length", "dlc",
            "报文长度", "数据长度"],
    "sig_name": ["signal name", "信号名称", "信号名"],
    "byte_order": ["byte order", "排列格式", "字节序", "byteorder"],
    "start_bit": ["start bit", "起始位", "startbit", "start_bit"],
    "start_byte": ["start byte", "起始字节"],
    "sig_len": ["signal length (bit)", "signal length", "信号长度(bit)",
                "信号位长度", "信号长度", "位长度", "length(bit)"],
    "scale": ["resolution", "分辨率", "精度", "因子", "scale", "factor"],
    "offset": ["offset", "偏移量", "偏移"],
    "init": ["initial value (hex)", "initial value", "初始值", "init"],
    "min": ["signal min. value (physical)", "signal min. value (p)",
            "signal min. value", "物理最小值", "最小值"],
    "max": ["signal max. value (physical)", "signal max. value (p)",
            "signal max. value", "物理最大值", "最大值"],
    "unit": ["unit", "单位"],
    "signed": ["date type", "data type", "数据类型", "类型"],
}

_REQUIRED = ("msg_name", "msg_id", "sig_name", "start_bit", "sig_len")

# 旧版固定列映射(1-based, 仅当表头无法识别且用户强制 legacy 时使用)
_LEGACY_COLS = {"msg_name": 1, "msg_id": 3, "cycle_ms": 6, "dlc": 7,
                "sig_name": 8, "byte_order": 10, "start_bit": 12,
                "sig_len": 15, "scale": 17, "offset": 18, "init": 23}


def _norm(s) -> str:
    return re.sub(r"[\s\.　]+", "", str(s or "").lower())


def _cell_tokens(v) -> list:
    """单元格文本按换行拆成候选(矩阵表头常为 'Msg Name\\n报文名称')"""
    if v is None:
        return []
    parts = re.split(r"[\r\n]+", str(v))
    out = []
    for p in parts:
        n = _norm(p)
        if n:
            out.append(n)
    full = _norm(v)
    if full and full not in out:
        out.append(full)
    return out


_ALIAS_NORM = {k: sorted({_norm(a) for a in v}, key=len, reverse=True)
               for k, v in _HEADER_ALIASES.items()}


def _match_field(tokens: list) -> str:
    for field, aliases in _ALIAS_NORM.items():
        for a in aliases:
            if a in tokens:
                return field
    # 前缀匹配(如 'msgcycl etime(ms)' 带单位后缀)
    for field, aliases in _ALIAS_NORM.items():
        for a in aliases:
            if len(a) >= 4 and any(t.startswith(a) for t in tokens):
                return field
    return ""


def _detect_header(ws, max_scan_rows: int = 15):
    """扫描前若干行, 返回 (header_row(1-based), {field: col(1-based)}) 最佳匹配"""
    best = (0, {}, 0)
    for r, row in enumerate(ws.iter_rows(min_row=1, max_row=max_scan_rows,
                                         values_only=True), 1):
        cols = {}
        for c, v in enumerate(row, 1):
            toks = _cell_tokens(v)
            if not toks:
                continue
            field = _match_field(toks)
            if field and field not in cols:
                cols[field] = c
        score = sum(1 for f in _REQUIRED if f in cols)
        if score > best[2]:
            best = (r, cols, score)
    return best[0], best[1]


def _num(v, default=0.0):
    if v is None or v == "":
        return default
    try:
        s = str(v).strip()
        if s.lower().startswith("0x"):
            return int(s, 16)
        return float(s) if "." in s else int(s)
    except ValueError:
        return default


def _opt_num(v):
    if v is None or str(v).strip() == "":
        return None
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def _pick_sheet(wb, sheet=None):
    if sheet:
        if sheet not in wb.sheetnames:
            raise MatrixParseError(f"矩阵文件无 sheet: {sheet} (现有: {wb.sheetnames})")
        return wb[sheet], sheet
    for sn in wb.sheetnames:
        if re.search(r"封面|说明|目录|cover|legend|history|readme", sn, re.I):
            continue
        ws = wb[sn]
        r, cols = _detect_header(ws)
        if r and all(f in cols for f in _REQUIRED):
            return ws, sn
    # 兜底: 任一 sheet
    for sn in wb.sheetnames:
        ws = wb[sn]
        r, cols = _detect_header(ws)
        if r and all(f in cols for f in _REQUIRED):
            return ws, sn
    raise MatrixParseError(
        "未识别到CAN矩阵表头(需包含 报文名称/报文ID/信号名称/起始位/信号长度 等列)")


def parse_matrix(xlsx_path: str, sheet: str = None, header_row: int = None,
                 column_map: dict = None, legacy: bool = False) -> dict:
    """解析CAN矩阵xlsx → {"messages":..., "signal_index":...}
    sheet/header_row/column_map 可显式指定; 默认自动识别表头。"""
    try:
        from xlsx_importer import validate_excel_file
        validate_excel_file(xlsx_path)            # 旧版xls/加密/损坏给出明确中文提示
    except ImportError:
        pass
    try:
        wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    except Exception as e:                        # noqa: BLE001
        raise MatrixParseError(
            f"矩阵xlsx打开失败({type(e).__name__}: {e})；请用Excel另存为.xlsx再导入")
    try:
        return _parse_matrix_wb(wb, sheet, header_row, column_map, legacy)
    finally:
        try:
            wb.close()                            # read_only模式必须关闭, 否则Windows下文件被占用
        except Exception:                         # noqa: BLE001
            pass


def _parse_matrix_wb(wb, sheet=None, header_row=None, column_map=None,
                     legacy=False) -> dict:
    ws, sn = _pick_sheet(wb, sheet)
    if column_map:
        cols = dict(column_map)
        hrow = int(header_row or 1)
    elif legacy:
        cols, hrow = dict(_LEGACY_COLS), int(header_row or 2)
    else:
        hrow, cols = _detect_header(ws)
        if not hrow:
            raise MatrixParseError("未识别到CAN矩阵表头")
        if header_row:
            hrow = int(header_row)
    missing = [f for f in _REQUIRED if f not in cols]
    if missing:
        raise MatrixParseError(
            f"矩阵表头缺少必要列 {missing} (sheet={sn}, 识别到: {sorted(cols)})")

    def _get(vals, field):
        c = cols.get(field)
        if not c:
            return None
        i = c - 1
        return vals[i] if i < len(vals) else None

    messages: dict = {}
    cur_msg = None
    for row in ws.iter_rows(min_row=hrow + 1, values_only=True):
        vals = list(row)
        msg_name = _get(vals, "msg_name")
        msg_id = _get(vals, "msg_id")
        sig_name = _get(vals, "sig_name")
        mid_txt = str(msg_id).strip() if msg_id is not None else ""
        if msg_name and mid_txt and re.match(r"^0[xX][0-9A-Fa-f]+$", mid_txt):
            cur_msg = str(msg_name).strip()
            messages[cur_msg] = {
                "msg_id": "0x" + mid_txt[2:].upper(),
                "cycle_ms": int(_num(_get(vals, "cycle_ms"), 100)),
                "dlc": int(_num(_get(vals, "dlc"), 8)),
                "signals": {},
            }
        if sig_name and cur_msg:
            sig = str(sig_name).strip().replace(" ", "")
            sb = _get(vals, "start_bit")
            if sb is None or str(sb).strip() == "":
                sbyte = _get(vals, "start_byte")
                sb = int(_num(sbyte, 0)) * 8 if sbyte is not None else 0
            dtype = str(_get(vals, "signed") or "").lower()
            ent = {
                "start_bit": int(_num(sb)),
                "length": int(_num(_get(vals, "sig_len"), 1)),
                "scale": _num(_get(vals, "scale"), 1.0) or 1.0,
                "offset": _num(_get(vals, "offset"), 0.0),
                "init": int(_num(_get(vals, "init"), 0)),
                "byte_order": str(_get(vals, "byte_order") or "Intel Standard"),
            }
            mn, mx = _opt_num(_get(vals, "min")), _opt_num(_get(vals, "max"))
            if mn is not None:
                ent["min"] = mn
            if mx is not None:
                ent["max"] = mx
            unit = str(_get(vals, "unit") or "").strip()
            if unit:
                ent["unit"] = unit
            dt = dtype.strip()
            if dt.startswith("signed") or dt in ("有符号", "有符号数", "有符号整数"):
                ent["signed"] = True
            messages[cur_msg]["signals"][sig] = ent
    signal_index = {s: m for m, d in messages.items() for s in d["signals"]}
    return {"messages": messages, "signal_index": signal_index}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="CAN矩阵xlsx → matrix.json")
    ap.add_argument("xlsx")
    ap.add_argument("--sheet", default=None)
    ap.add_argument("--header-row", type=int, default=None)
    ap.add_argument("--legacy", action="store_true",
                    help="按旧版E20固定列号解析")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    data = parse_matrix(args.xlsx, sheet=args.sheet,
                        header_row=args.header_row, legacy=args.legacy)
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "can_matrix.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    n_msg = len(data["messages"])
    n_sig = len(data["signal_index"])
    print(f"矩阵解析完成: {n_msg} 报文, {n_sig} 信号 → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

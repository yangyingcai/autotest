# -*- coding: utf-8 -*-
"""
CAN矩阵解析器
==============
解析 E20_VP1_2.0.35_VP1_InfoCAN1_IDCU_20260820.xlsx → 信号位级布局JSON。

输出 src/can_matrix.json:
{
  "messages": {
     "<矩阵报文名>": {
        "msg_id": "0x18F345D0", "cycle_ms": 100, "dlc": 8,
        "signals": {"CCU_VehFltLvl": {"start_bit": 0, "length": 4,
                                        "scale": 1.0, "offset": 0.0, "init": 0}}
     }
  },
  "signal_index": {"CCU_VehFltLvl": "<矩阵报文名>"}
}

用法: python can_matrix_parser.py [xlsx路径]
"""
from __future__ import annotations

import json
import os
import re
import sys

import openpyxl

# 列映射（1-indexed, 见矩阵表头）
COL_MSG_NAME = 1
COL_MSG_ID = 3
COL_CYCLE = 6
COL_DLC = 7
COL_SIG_NAME = 8
COL_BYTE_ORDER = 10
COL_START_BIT = 12
COL_SIG_LEN = 15
COL_RESOLUTION = 17
COL_OFFSET = 18
COL_INIT = 23

DEF_XLSX = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "..", "..", "原始需求", "E20_VP1_2.0.35_VP1_InfoCAN1_IDCU_20260820.xlsx")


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


def parse_matrix(xlsx_path: str) -> dict:
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    ws = wb["IDCU_InfoCAN1"]
    messages: dict = {}
    cur_msg = None
    for row in ws.iter_rows(min_row=3, values_only=True):
        vals = list(row) + [None] * 40
        msg_name = vals[COL_MSG_NAME - 1]
        msg_id = vals[COL_MSG_ID - 1]
        sig_name = vals[COL_SIG_NAME - 1]
        if msg_name and msg_id and re.match(r"^0x[0-9A-Fa-f]+$", str(msg_id).strip()):
            cur_msg = str(msg_name).strip()
            messages[cur_msg] = {
                "msg_id": str(msg_id).strip(),
                "cycle_ms": int(_num(vals[COL_CYCLE - 1], 100)),
                "dlc": int(_num(vals[COL_DLC - 1], 8)),
                "signals": {},
            }
        if sig_name and cur_msg:
            sig = str(sig_name).strip()
            messages[cur_msg]["signals"][sig] = {
                "start_bit": int(_num(vals[COL_START_BIT - 1])),
                "length": int(_num(vals[COL_SIG_LEN - 1], 1)),
                "scale": _num(vals[COL_RESOLUTION - 1], 1.0) or 1.0,
                "offset": _num(vals[COL_OFFSET - 1], 0.0),
                "init": int(_num(vals[COL_INIT - 1], 0)),
                "byte_order": str(vals[COL_BYTE_ORDER - 1] or "Intel Standard"),
            }
    signal_index = {s: m for m, d in messages.items() for s in d["signals"]}
    return {"messages": messages, "signal_index": signal_index}


def main() -> int:
    xlsx = sys.argv[1] if len(sys.argv) > 1 else os.path.normpath(DEF_XLSX)
    data = parse_matrix(xlsx)
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "can_matrix.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    n_msg = len(data["messages"])
    n_sig = len(data["signal_index"])
    print(f"矩阵解析完成: {n_msg} 报文, {n_sig} 信号 → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

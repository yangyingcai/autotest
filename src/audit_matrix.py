# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 信号与CAN矩阵一致性审计
==========================================
排查导入用例/运行定义与 CAN 矩阵(can_matrix.json) 是否一致:

  A. 运行定义(yaml messages + popup_db.MESSAGES) vs 矩阵:
     报文ID、信号 start_bit/length/scale/offset 是否一致
  B. 用例 tx/stop_tx/resume_tx 步骤: 报文/信号是否在矩阵中定义
  C. 用例 tx 值: 物理值换算 raw 后是否超位宽(会被钳位)/超DBC物理范围
     (如 0xFFF 无效值测试属正常, 结合期望文本人工确认)
  D. popup_db 中矩阵不存在的自定义报文/信号(提示性)
  E. 导入时被降级为人工的步骤统计([报文/信号未定义]/[信号未注册]/[信号未定位])

用法:
    python src/audit_matrix.py                 # 审计最新 imported_*.yaml
    python src/audit_matrix.py cases/xxx.yaml  # 指定用例文件
退出码: 0=定义无不一致; 1=存在定义不一致/缺失
"""
from __future__ import annotations

import glob
import json
import os
import sys
from collections import Counter

import yaml

SRC = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(SRC)
sys.path.insert(0, SRC)


def _load_matrix() -> dict:
    with open(os.path.join(SRC, "can_matrix.json"), encoding="utf-8") as f:
        return json.load(f)


def _load_dbc():
    cands = (glob.glob(os.path.join(BASE, "*.dbc")) +
             glob.glob(os.path.join(BASE, "reports", "uploads", "*.dbc")) +
             glob.glob(os.path.join(BASE, "projects", "*", "reports",
                                    "uploads", "*.dbc")))
    if not cands:
        return None
    try:
        from dbc_importer import parse_dbc
        return parse_dbc(max(cands, key=os.path.getmtime))   # 取最新DBC
    except Exception:                             # noqa: BLE001
        return None


def audit(yaml_path: str) -> int:
    from popup_db import MESSAGES
    mtx = _load_matrix()
    mtx_by_id = {}
    for n, d in mtx.get("messages", {}).items():
        try:
            mtx_by_id[int(str(d.get("msg_id", "0x0")), 16)] = (n, d)
        except ValueError:
            pass
    dbc = _load_dbc()
    data = yaml.safe_load(open(yaml_path, encoding="utf-8")) or {}
    cases = data.get("cases") or []

    print(f"审计用例文件: {yaml_path}")
    print(f"  用例数: {len(cases)}  矩阵报文: {len(mtx_by_id)}  "
          f"DBC: {dbc.message_count if dbc else '未找到'}")

    # ---------- 运行定义 ----------
    defs = {}
    for m in data.get("messages") or []:
        defs[m["name"]] = {
            "msg_id": int(m["msg_id"], 16),
            "signals": {s["name"]: s for s in (m.get("signals") or [])}}
    for name, md in MESSAGES.items():
        defs.setdefault(name, {
            "msg_id": md.msg_id,
            "signals": {sn: {"start_bit": sd.start_bit, "length": sd.length,
                             "scale": sd.scale, "offset": sd.offset}
                        for sn, sd in md.signals.items()}})

    hard_issues = []
    layout_diffs = []
    custom_msgs, custom_sigs = [], []
    for name, d in defs.items():
        fid = d["msg_id"]
        if fid not in mtx_by_id:
            custom_msgs.append(name)
            continue
        _, mdef = mtx_by_id[fid]
        for sn, sd in d["signals"].items():
            ms = mdef["signals"].get(sn)
            if ms is None:
                custom_sigs.append((name, sn))
                continue
            for k in ("start_bit", "length"):
                if int(sd[k]) != int(ms[k]):
                    layout_diffs.append((name, sn, k, sd[k], ms[k]))
            if (abs(float(sd.get("scale", 1)) - float(ms.get("scale", 1))) > 1e-9
                    or abs(float(sd.get("offset", 0))
                           - float(ms.get("offset", 0))) > 1e-9):
                layout_diffs.append((name, sn, "scale/offset",
                                     (sd.get("scale"), sd.get("offset")),
                                     (ms.get("scale"), ms.get("offset"))))
    print(f"\n[A] 运行定义 vs 矩阵: 布局/scale不一致 {len(layout_diffs)} 处")
    for x in layout_diffs[:20]:
        print("   ", x)
    if layout_diffs:
        hard_issues.extend(layout_diffs)
    if custom_msgs:
        print(f"    矩阵中不存在的自定义报文({len(custom_msgs)}): "
              + ", ".join(custom_msgs[:12]))
    if custom_sigs:
        print(f"    矩阵中不存在的自定义信号({len(custom_sigs)}): "
              + ", ".join(f"{m}.{s}" for m, s in custom_sigs[:12]))

    # ---------- 用例步骤 ----------
    no_def, missing_sig, matrix_missing_sig = [], [], []
    clamp, phys_out = [], []
    degraded = Counter()
    total_tx = 0
    for c in cases:
        cid = c.get("case_id", "")
        for i, st in enumerate(c.get("steps") or [], 1):
            act = st.get("action", "") or ""
            if "[报文/信号未定义" in act:
                degraded["未定义"] += 1
            elif "[信号未注册" in act:
                degraded["未注册"] += 1
            elif "[信号未定位" in act or "信号无法定位" in act:
                degraded["未定位"] += 1
            if st.get("op") not in ("tx", "stop_tx", "resume_tx"):
                continue
            if st.get("op") == "tx":
                total_tx += 1
            mn, sn = st.get("msg"), st.get("signal")
            d = defs.get(mn)
            if d is None:
                no_def.append((cid, i, mn, sn))
                continue
            fid = d["msg_id"]
            if fid in mtx_by_id and sn and sn not in mtx_by_id[fid][1]["signals"]:
                matrix_missing_sig.append((cid, i, mn, sn))
            if st.get("op") != "tx":
                continue
            sd = d["signals"].get(sn)
            if sd is None:
                missing_sig.append((cid, i, mn, sn))
                continue
            scale = float(sd.get("scale", 1) or 1)
            offset = float(sd.get("offset", 0) or 0)
            length = int(sd.get("length", 1))
            raw = round((float(st.get("value", 0)) - offset) / scale)
            maxraw = (1 << length) - 1
            if raw < 0 or raw > maxraw:
                clamp.append((cid, i, mn, sn, st.get("value"),
                              f"raw={raw} 范围0..{maxraw}",
                              (st.get("expect") or "")[:24]))
            dm = dbc.by_id.get(fid) if dbc else None
            if dm and sn in dm.signals:
                ds = dm.signals[sn]
                if (ds.minimum is not None and ds.maximum is not None
                        and not (ds.minimum - 1e-9 <= float(st.get("value", 0))
                                 <= ds.maximum + 1e-9)):
                    phys_out.append((cid, i, mn, sn, st.get("value"),
                                     f"范围{ds.minimum}..{ds.maximum}",
                                     (st.get("expect") or "")[:24]))
    print(f"\n[B] tx步骤: 共 {total_tx} 步")
    print(f"    报文无定义 {len(no_def)}  信号不在报文定义 {len(missing_sig)}"
          f"  信号不在矩阵报文 {len(matrix_missing_sig)}")
    for x in (no_def + missing_sig + matrix_missing_sig)[:20]:
        print("   ", x)
    hard_issues.extend(no_def + missing_sig + matrix_missing_sig)

    print(f"\n[C] tx数值: raw超位宽(会被钳位) {len(clamp)}  "
          f"物理值超DBC范围 {len(phys_out)}")
    for x in clamp[:30]:
        print("   钳位:", x)
    for x in phys_out[:30]:
        print("   超范围:", x)

    print(f"\n[E] 导入降级为人工的步骤: {dict(degraded)}")

    print("\n===== 审计结论 =====")
    if hard_issues:
        print(f"❌ 发现 {len(hard_issues)} 处定义不一致/缺失 (见上 A/B)")
        return 1
    print("✅ 运行定义与用例信号均与CAN矩阵一致"
          f" (数值越界/钳位 {len(clamp) + len(phys_out)} 处请结合期望确认是否为无效值测试)")
    return 0


def main() -> int:
    if len(sys.argv) > 1:
        yp = sys.argv[1]
    else:
        ys = sorted(glob.glob(os.path.join(BASE, "cases", "imported_*.yaml")))
        if not ys:
            print("未找到 cases/imported_*.yaml")
            return 2
        yp = ys[-1]
    return audit(yp)


if __name__ == "__main__":
    sys.exit(main())

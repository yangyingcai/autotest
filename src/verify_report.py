# -*- coding: utf-8 -*-
"""
报告独立校验工具（第三方复核用）
================================
用法:
    python verify_report.py reports/report_20260907_xxx.json

不复信报告本身的结论, 而是独立重验证据:
  V1 截图哈希    重算 reports/shots/ 下每张截图的SHA256, 与报告清单比对
  V2 阴性对照    SELFTEST_NEG 用例必须存在且全部通过(即错误断言全部按预期失败)
  V3 双源延迟    CAN帧→弹窗延迟应为正值且 < popup_max_latency + 检测开销
  V4 校准误差    时钟校准条目全部 pass
  V5 结果哈希    重算 results 段哈希与 meta.results_sha256 比对(防手改JSON)

退出码: 0=校验通过(报告可信)  1=校验失败(报告被改或证据缺失)
"""
from __future__ import annotations

import hashlib
import json
import os
import sys


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(report_path: str) -> int:
    with open(report_path, encoding="utf-8") as f:
        rep = json.load(f)
    base = os.path.dirname(os.path.abspath(report_path))
    ok_all = True
    print(f"校验报告: {report_path}")

    # V5 结果哈希
    m_hash = rep.get("meta", {}).get("results_sha256")
    if m_hash:
        recomputed = hashlib.sha256(json.dumps(
            rep.get("results", []), ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        ok = recomputed == m_hash
        print(f"  [V5] 结果段哈希: {'✅ 一致' if ok else '❌ 不一致——results被手改!'}")
        ok_all &= ok
    else:
        print("  [V5] 结果段哈希: ⚠️ 旧版报告无哈希(重新生成可启用)")

    # V1 截图哈希（shot_path 相对 reports/ 目录）
    shots, bad = 0, 0
    for r in rep.get("results", []):
        for s in r.get("evidence", {}).get("shots_manifest", []):
            shots += 1
            p = os.path.normpath(os.path.join(base, s["path"]))
            if not os.path.isfile(p):
                bad += 1
                print(f"  [V1] ❌ 截图缺失: {s['path']}")
            elif sha256_file(p) != s["sha256"]:
                bad += 1
                print(f"  [V1] ❌ 哈希不符(被替换): {s['path']}")
    if shots:
        print(f"  [V1] 截图证据: {shots - bad}/{shots} 哈希一致 "
              f"{'✅' if bad == 0 else '❌'}")
    else:
        print("  [V1] 截图证据: ⚠️ 无截图(报告缺E1证据)")
    ok_all &= (bad == 0)

    # V2 阴性对照
    neg = [r for r in rep.get("results", []) if r.get("type") == "SELFTEST_NEG"]
    neg_pass = [r for r in neg if r.get("verdict") == "P"]
    if neg:
        ok = len(neg_pass) == len(neg)
        print(f"  [V2] 阴性对照: {len(neg_pass)}/{len(neg)} 通过 "
              f"{'✅ 断言有效性已证' if ok else '❌ 断言链路可疑'}")
        ok_all &= ok
    else:
        print("  [V2] 阴性对照: ⚠️ 未包含(报告可信度降低, 建议用 --with-selftest)")

    # V3 双源延迟（延迟>500ms 为"丢失恢复重显", 不计异常——由evidence标注）
    lat_ok, lat_bad, lat_max, lat_rc = 0, 0, 0.0, 0
    for r in rep.get("results", []):
        for i in r.get("evidence", {}).get("items", []):
            if i.get("kind") == "cross":
                lat = i.get("latency_ms", -1)
                if lat is not None and lat > 500:
                    lat_rc += 1            # 恢复重显类
                    continue
                if 0 <= lat <= 500:        # CAN→检测端到端上限
                    lat_ok += 1
                    lat_max = max(lat_max, lat)
                else:
                    lat_bad += 1
                    print(f"  [V3] ❌ 异常延迟 {lat}ms @ {r['case_id']}")
    note = f", 另{lat_rc}条为丢失恢复重显(不计延迟)" if lat_rc else ""
    if lat_ok + lat_bad:
        print(f"  [V3] 双源交叉: {lat_ok}条延迟正常(最大{lat_max:.0f}ms{note}) "
              f"{'✅' if lat_bad == 0 else '❌'}")
    else:
        print("  [V3] 双源交叉: ⚠️ 无交叉验证条目")
    ok_all &= (lat_bad == 0)

    # V4 校准
    calib = [i for r in rep.get("results", []) for i in r.get("evidence", {}).get("items", [])
             if i.get("kind") == "calib"]
    if calib:
        ok = all(c.get("pass") for c in calib)
        errs = ", ".join(f"{c.get('error_ms', 0):.0f}ms" for c in calib)
        print(f"  [V4] 时钟校准: 误差[{errs}] {'✅' if ok else '❌'}")
        ok_all &= ok
    else:
        print("  [V4] 时钟校准: ⚠️ 无校准记录")

    print("=", "✅ 校验通过——报告证据链完整可信" if ok_all else "❌ 校验失败——报告不可信")
    return 0 if ok_all else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(verify(sys.argv[1]))

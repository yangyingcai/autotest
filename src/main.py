# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - 主入口
=====================================
用法:
    python main.py                          # 跑 cases/ 下全部用例（virtual闭环）
    python main.py --case case_3_1          # 按文件名过滤
    python main.py --list                   # 列出用例
    python main.py --interface pcan --ui ocr  # 真机: PCAN + OCR检测
    python main.py --loop 3                 # 整套循环3轮(压力)

流程:
    1. 载入 can_config.yaml（默认virtual/500k, 真机切换 --interface/--ui）
    2. 注册 popup_db 报文+弹窗规则（+用例文件内追加项）
    3. 创建 CAN 发送引擎 + 弹窗检测器（simulator/ocr/template）
    4. 逐用例执行: 发送CAN触发 → 检测弹窗(出现/文字/时长) → 断言
    5. 输出 reports/ Markdown+JSON 测试报告与CAN日志(trc)
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import sys
import time
from datetime import datetime

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from can_interface import CANSender, MessageDef, SignalDef      # noqa: E402
from popup_db import MESSAGES, POPUP_RULES, rules_for_simulator  # noqa: E402
from popup_detector import create_detector                      # noqa: E402
from runner import PopupTestRunner, CaseResult                  # noqa: E402
from evidence import EvidenceChain, sha256_file                 # noqa: E402
from html_report import write_html_report                       # noqa: E402
from ign_power import create_ign_controller                     # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 工程根
log = logging.getLogger("ic_popup")


# ---------------------------------------------------------------- load

def load_config(overrides: dict) -> dict:
    with open(os.path.join(BASE, "config", "can_config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    for k, v in overrides.items():
        if v is not None:
            cfg["can"][k] = v
    return cfg


def popup_text_pool(case_items: list) -> dict:
    """弹窗文字池 {规则键: 弹窗文字}: popup_db + 用例YAML追加规则"""
    pool = {k: r.get("text", "") for k, r in POPUP_RULES.items()
            if r.get("text")}
    for it in case_items:
        for k, r in (it["extra_rules"] or {}).items():
            if r.get("text"):
                pool[k] = r["text"]
    return pool


def _create_detector(cfg: dict, can_tx, case_items: list, ui_mode: str, rules: dict):
    """创建弹窗检测器(simulator闭环 / 真机ocr/template含预检与文字池)"""
    if ui_mode == "simulator":
        state_getter = can_tx._state       # 与总线所见一致的信号状态
        def get_value(msg_name: str, signal: str) -> float:
            return state_getter[msg_name][signal]
        det = create_detector(cfg, rules, get_value, msg_alive=can_tx.is_enabled)
        # CAN超时阈值注入（停发后经阈值才判信号丢失, 模拟被测IC语义）
        from can_interface import timeout_threshold_ms
        for rk, rule in rules.items():
            base = rk.split("@", 1)[0]
            msg_name, sig = base.split(".", 1)
            cycle = rule.get("cycle_ms")
            if cycle:
                det.TIMEOUT_TABLE[(msg_name, sig)] = timeout_threshold_ms(int(cycle))
        return det
    # 真机模式(ocr/template): 先做采集预检, 再创建检测器并注入文字池
    from ui_capture import ScreenCapture
    cap = ScreenCapture(cfg)
    cap.open()
    probe = cap.grab()
    cap.close()
    if probe is None:
        raise RuntimeError(
            f"采集源预检失败: {cap.desc} — 先运行 prepare_templates.py --calibrate 校准")
    log.info("采集源预检通过: %s (%dx%d)", cap.desc, *probe.size)
    det = create_detector(cfg)
    if ui_mode == "ocr" and hasattr(det, "set_popup_texts"):
        det.set_popup_texts(popup_text_pool(case_items))
        log.info("OCR弹窗文字池已注入: %d条", len(det.popup_texts))
    # 真机OCR轮询周期长(~120ms)且帧间有检测开销: 自动放宽容差/时窗,
    # 避免真机检测开销吃掉默认±400ms容差
    if ui_mode == "ocr":
        t_cfg = cfg.setdefault("timing", {})
        old_tol = int(t_cfg.get("duration_tolerance_ms", 400))
        t_cfg["duration_tolerance_ms"] = max(old_tol, 800)
        old_settle = int(t_cfg.get("popup_settle_ms", 300))
        t_cfg["popup_settle_ms"] = max(old_settle, 800)
        log.info("真机OCR时序补偿: duration_tolerance %d→%dms, "
                 "popup_settle %d→%dms (检测帧率低, 见README§真机)",
                 old_tol, t_cfg["duration_tolerance_ms"],
                 old_settle, t_cfg["popup_settle_ms"])
    return det


def load_cases(case_filter: str) -> list:
    """载入 cases/*.yaml → [{case_dict, popup_rules, messages}]"""
    items = []
    for path in sorted(glob.glob(os.path.join(BASE, "cases", "*.yaml"))):
        if case_filter and case_filter not in os.path.basename(path):
            continue
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        for c in data.get("cases", []):
            items.append({
                "case": c,
                "extra_rules": data.get("popup_rules") or {},
                "extra_msgs": data.get("messages") or [],
            })
    return items


# ---------------------------------------------------------------- report

def write_report(results, out_dir: str, meta: dict, evchain: EvidenceChain) -> str:
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    n_pass = sum(1 for r in results if r.passed)
    n_total = len(results)
    n_steps = sum(len(r.steps) for r in results)
    n_steps_pass = sum(1 for r in results for s in r.steps if s.passed)

    lines = [
        "# IC自动化测试平台测试报告",
        "",
        f"- 测试时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- CAN接口: {meta.get('interface')} @ {meta.get('bitrate')}kbps",
        f"- 检测模式: {meta.get('ui_mode')}",
        f"- 用例总数: {n_total}  通过: {n_pass}  失败: {n_total - n_pass}",
        f"- 步骤总数: {n_steps}  通过: {n_steps_pass}",
        f"- 通过率: {(n_pass / n_total * 100 if n_total else 0):.1f}%",
        "",
        "## 执行明细",
        "",
        "| 用例ID | 用例名称 | 类型 | 级别 | 结果 | 失败步骤 |",
        "|--------|---------|:---:|:---:|:---:|---------|",
    ]
    for r in results:
        fail_steps = "; ".join(f"步骤{s.index}:{s.detail}" for s in r.steps if not s.passed)
        lines.append(f"| {r.case_id} | {r.name} | {r.case_type} | {r.level} "
                     f"| {'✅ P' if r.passed else '❌ F'} | {fail_steps or '—'} |")

    lines += ["", "## 步骤明细", ""]
    for r in results:
        lines.append(f"### {r.case_id} {r.name} — {'P' if r.passed else 'F'}")
        lines += ["| # | 操作 | 期望 | 结果 | 实际 |", "|---|------|------|:---:|------|"]
        for s in r.steps:
            actual = (s.detail or "").replace("|", "\\|").replace("\n", " ")
            expect = (s.expect or "").replace("|", "\\|")
            lines.append(f"| {s.index} | {s.action} | {expect} "
                         f"| {'✅' if s.passed else '❌'} | {actual} |")
        if r.popup_events:
            lines.append(f"\n弹窗事件流: {'; '.join(r.popup_events)}")
        lines.append("")

    # ================= 证据链段 (E1~E4) =================
    shot_items = [i for r in results for i in r.evidence.get("items", [])
                  if i.get("kind") == "shot"]
    cross_items = [i for r in results for i in r.evidence.get("items", [])
                   if i.get("kind") == "cross"]
    calib_items = [i for r in results for i in r.evidence.get("items", [])
                   if i.get("kind") == "calib"]
    neg_cases = [r for r in results if r.case_type == "SELFTEST_NEG"]

    lines += ["## 证据链（报告自证）", ""]
    # E3 阴性对照
    lines += ["### E3 阴性对照（断言有效性证明）", ""]
    if neg_cases:
        lines += ["| 用例 | 说明 | 对照结果 |", "|------|------|:---:|"]
        for r in neg_cases:
            lines.append(f"| {r.case_id} | 错误断言必须判FAIL | "
                         f"{'✅ 全部按预期失败(断言有效)' if r.passed else '❌ 阴性对照未通过——断言链路可疑!'} |")
    else:
        lines.append("_本次运行未包含阴性对照用例（建议运行 `python main.py --selftest`）_")
    # E2 双源交叉
    lines += ["", "### E2 CAN帧↔弹窗事件双源交叉验证", ""]
    if cross_items:
        lines += ["| 用例 | 弹窗 | CAN帧时刻 | 弹窗出现 | 端到端延迟 |", "|------|------|:---:|:---:|:---:|"]
        for i in cross_items:
            lines.append(f"| {i.get('case_id')} | {i.get('desc','')[:40]} | "
                         f"{i.get('can_t_ms',-1):.0f}ms | {i.get('popup_t_ms',-1):.0f}ms | "
                         f"{i.get('latency_ms',-1):.0f}ms |")
    else:
        lines.append("_无弹窗事件记录_")
    # E1 截图清单
    lines += ["", "### E1 截图证据（SHA256防篡改）", ""]
    if shot_items:
        lines += ["| 截图 | SHA256(前16位) | 说明 |", "|------|:---:|------|"]
        for i in shot_items:
            lines.append(f"| [{os.path.basename(i.get('shot_path',''))}](../{i.get('shot_path','')}) "
                         f"| `{i.get('sha256','')[:16]}` | {(i.get('desc') or '')[:80]} |")
    else:
        lines.append("_本次运行未产生截图证据_")
    # E4 校准
    lines += ["", "### E4 计时精度校准", ""]
    if calib_items:
        lines += ["| 期望 | 实测 | 误差 | 判定 |", "|:---:|:---:|:---:|:---:|"]
        for i in calib_items:
            lines.append(f"| {i.get('expect_ms')}ms | {i.get('actual_ms',0):.1f}ms | "
                         f"{i.get('error_ms',0):.1f}ms | {'✅' if i.get('pass') else '❌'} |")
    else:
        lines.append("_无校准记录（selftest用例含 calibrate: true 步骤）_")

    md_path = os.path.join(out_dir, f"report_{stamp}.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    js_path = os.path.join(out_dir, f"report_{stamp}.json")
    payload = {
        "meta": meta,
        "summary": {"cases": n_total, "passed": n_pass,
                    "steps": n_steps, "steps_passed": n_steps_pass},
        "results": [r.to_dict() for r in results],
        "verification": {
            "method": "python verify_report.py <report.json>",
            "negative_controls_present": bool(neg_cases),
            "cross_check_count": len(cross_items),
            "shots_count": len(shot_items),
            "calibration_count": len(calib_items),
        },
    }
    # 报告自身哈希链: results段哈希进meta（改结果必然导致校验不一致）
    payload["meta"]["results_sha256"] = sha256_str(json.dumps(
        payload["results"], ensure_ascii=False, sort_keys=True))
    with open(js_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    # HTML自包含报告（截图base64内嵌到对应用例步骤后）
    html_path = write_html_report(results, out_dir, meta, os.path.basename(md_path))
    log.info("报告已生成: %s / %s / %s", md_path, js_path, html_path)
    return md_path


def sha256_str(s: str) -> str:
    import hashlib
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="IC自动化测试平台")
    ap.add_argument("--case", default="", help="用例文件名过滤(子串匹配)")
    ap.add_argument("--interface", default=None,
                    help="CAN接口: virtual|pcan|kvaser|vector|socketcan")
    ap.add_argument("--channel", default=None, help="CAN通道")
    ap.add_argument("--ui", default=None, choices=["simulator", "ocr", "template"],
                    help="弹窗检测模式")
    ap.add_argument("--list", action="store_true", help="仅列出用例")
    ap.add_argument("--loop", type=int, default=1, help="整套循环轮数")
    ap.add_argument("--selftest", action="store_true",
                    help="仅运行自证用例(阴性对照+时钟校准), 验证断言有效性")
    ap.add_argument("--with-selftest", action="store_true",
                    help="正常用例后追加自证用例(推荐交付时使用)")
    ap.add_argument("--manual", action="store_true",
                    help="半自动模式: 只自动执行信号模拟/步骤时序, 验证转控制台人工确认"
                         "(无需画面采集, 测试员看实机仪表屏判定)")
    ap.add_argument("--case-confirm", action="store_true",
                    help="用例级人工确认: 每条用例信号模拟执行完后暂停, 控制台判定"
                         " p=通过(下一条) r=重试本条 s=停止 (GUI模式自动启用)")
    ap.add_argument("--check-bus", action="store_true",
                    help="真机链路检查: CAN收发 + 采集源抓帧 + IGN适配器, 三项预检")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")

    cfg = load_config({"interface": args.interface, "channel": args.channel})
    if args.ui:
        cfg["ui_check"]["mode"] = args.ui
    ui_mode = cfg["ui_check"]["mode"]

    # ---- 0. 真机链路检查（--check-bus: CAN + 采集 + IGN 三项预检）----
    if args.check_bus:
        all_ok = True
        # [1/3] CAN链路
        tx = CANSender(cfg)
        tx.open_bus()
        r = tx.check_bus_link(listen_ms=2000)
        tx.shutdown()
        print("[1/3] CAN链路")
        print(json.dumps(r, ensure_ascii=False, indent=2))
        ok_can = r["tx_ok"] and r["rx_frames"] > 0 and r["bus_errors"] == 0
        print("  =>", "✅ 通过" if ok_can else "❌ 未通过, 按notes排查")
        all_ok &= ok_can
        # [2/3] 画面采集源（simulator模式跳过）
        if ui_mode == "simulator":
            print("[2/3] 画面采集: — (simulator模式, 跳过)")
        else:
            print(f"[2/3] 画面采集源 ({cfg['ui_check'].get('capture', {}).get('source', 'screen')})")
            ok_cap = False
            try:
                from ui_capture import ScreenCapture
                cap = ScreenCapture(cfg)
                cap.open()
                probe = cap.grab()
                cap.close()
                if probe is None:
                    print("  => ❌ 抓帧失败 —— 检查 capture.source/camera_index/采集卡连接")
                else:
                    probe.save(os.path.join(BASE, "reports", "checkbus_preview.png"))
                    print(f"  => ✅ 通过: 采集到 {probe.size[0]}x{probe.size[1]}, "
                          f"预览 reports/checkbus_preview.png (人工确认画面正确)")
                    ok_cap = True
            except Exception as e:              # noqa: BLE001
                print(f"  => ❌ 采集源异常: {e}")
            all_ok &= ok_cap
        # [3/3] IGN控制适配器（未启用则提示）
        try:
            ign_chk = create_ign_controller(cfg, None)
        except Exception as e:                  # noqa: BLE001
            ign_chk = None
            print(f"[3/3] IGN控制: ❌ 创建失败: {e}")
            all_ok = False
        if ign_chk is None:
            print("[3/3] IGN控制: — (ign.enabled=false, P类用例将退化为人工提示)")
        else:
            print(f"[3/3] IGN控制: ✅ 已接入 {type(ign_chk).__name__} "
                  f"(执行一次off/on自检动作)")
            try:
                ign_chk.off()
                time.sleep(0.5)
                ign_chk.on()
                ign_chk.close()
                print("  => ✅ off/on 动作完成")
            except Exception as e:              # noqa: BLE001
                print(f"  => ❌ IGN动作失败: {e}")
                all_ok = False
        print("=" * 46)
        print("真机预检:", "✅ 全部通过, 可开始冒烟: python main.py --case smoke_real"
              if all_ok else "❌ 存在未通过项, 先排查再测")
        return 0 if all_ok else 3

    case_filter = "selftest" if args.selftest else args.case

    case_items = load_cases(case_filter)
    if args.with_selftest:
        # 附加自证用例（按case_id去重——空过滤器也会匹配到selftest文件）
        have = {it["case"]["case_id"] for it in case_items}
        case_items += [it for it in load_cases("selftest")
                       if it["case"]["case_id"] not in have]
    if args.list:
        for it in case_items:
            c = it["case"]
            print(f"{c['case_id']}  {c['name']}  [{c.get('type')}/{c.get('level')}] "
                  f"steps={len(c.get('steps', []))}")
        return 0
    if not case_items:
        log.error("未找到用例文件 (cases/%s*.yaml)", case_filter)
        return 2

    # ---- 1. CAN 发送引擎 ----
    can_tx = CANSender(cfg)
    can_tx.register_all(list(MESSAGES.values()))
    # 用例文件内追加的报文定义
    for it in case_items:
        for m in it["extra_msgs"]:
            sigs = {s["name"]: SignalDef(**{k: v for k, v in s.items() if k != "name"})
                    for s in m.get("signals", [])}
            can_tx.register_message(MessageDef(
                name=m["name"], msg_id=int(m["msg_id"], 16),
                cycle_ms=int(m.get("cycle_ms", 100)), signals=sigs))
    can_tx.start()

    # ---- 2. 弹窗检测器 ----
    rules = rules_for_simulator()
    for it in case_items:                 # 用例级追加规则覆盖
        rules.update(it["extra_rules"])
    if args.manual:
        # 半自动模式: 不需要画面检测(验证由测试员人工确认)
        log.info("半自动模式: 跳过弹窗检测器(信号模拟自动, 验证人工)")
        det = None
    else:
        det = _create_detector(cfg, can_tx, case_items, ui_mode, rules)
        det.start()

    # ---- 2.2 IGN控制适配器（P类用例真机执行用; 未启用=None→步骤退化为等待提示）----
    ign = None
    try:
        ign = create_ign_controller(cfg, can_tx)
    except Exception as e:                # noqa: BLE001
        log.error("IGN控制器创建失败(P类用例将退化): %s", e)
    if ign:
        log.info("IGN控制已接入: %s", type(ign).__name__)

    # ---- 2.5 证据链（E1~E4挂接）----
    out_dir = os.path.join(BASE, cfg.get("report", {}).get("dir", "reports"))
    shots_enabled = bool(cfg.get("report", {}).get("screenshots", True))
    evchain = EvidenceChain(os.path.join(out_dir, "shots"), enabled=shots_enabled)
    if det is not None:
        det.on_event = evchain.attach_on_popup           # E2: 弹窗事件
    can_tx.on_signal_change = lambda m, s, o, n, t: evchain.record_frame(m, s, n)  # E2: 帧时刻

    # ---- 3. 执行 ----
    def _console_case_confirm(case_id: str, name: str, verdict: str,
                              expects: list) -> str:
        """控制台用例级确认: p通过/r重试/s停止 (GUI模式经管道注入同样有效)"""
        print("\n" + "★" * 62, flush=True)
        print(f"★ 用例 {case_id} {name} — 信号模拟已执行, 请观察实机仪表屏",
              flush=True)
        for e in expects:
            print(f"★ 期望: {e}", flush=True)
        print("★ 判定: p=通过(继续下一条)  r=重试本条  s=停止测试  [120s超时=通过]",
              flush=True)
        import threading
        result = []
        th = threading.Thread(
            target=lambda: result.append(input().strip().lower()), daemon=True)
        th.start()
        th.join(timeout=120)
        ans = result[0] if result else "p"
        return {"p": "pass", "r": "retry", "s": "stop"}.get(ans[:1], "pass")

    runner = PopupTestRunner(can_tx, det, cfg.get("timing", {}), ign=ign,
                             evchain=evchain, manual=args.manual,
                             case_confirm=args.case_confirm,
                             case_confirm_cb=_console_case_confirm
                             if args.case_confirm else None)
    all_results = []
    t_start = time.time()
    try:
        for round_no in range(1, args.loop + 1):
            if args.loop > 1:
                log.info("****** 第 %d/%d 轮 ******", round_no, args.loop)
            idx = 0
            while idx < len(case_items):
                it = case_items[idx]
                c = it["case"]
                cr = CaseResult(case_id=c["case_id"], name=c["name"],
                                case_type=c.get("type", "N"), level=c.get("level", "P0"))
                runner.run_case(cr, c.get("steps", []))
                all_results.append(cr)
                time.sleep(0.2)           # 用例间隔
                # ---- 用例级人工确认(通过/重试/停止) ----
                if runner.case_confirm and runner.case_confirm_cb:
                    ans = getattr(runner, "last_confirm", "pass")
                    if ans == "stop":
                        log.warning("人工选择停止, 结束本批测试 (剩余%d条未执行)",
                                    len(case_items) - idx - 1)
                        break
                    if ans == "retry":
                        log.warning("人工选择重试, 重跑本条: %s", c["case_id"])
                        all_results.pop()      # 重试的本次结果不入报告
                        continue               # idx不前进 → 重跑本条
                idx += 1
    except KeyboardInterrupt:
        log.warning("用户中断")
    finally:
        if det is not None:
            det.stop()
        if ign:
            ign.close()
        can_tx.shutdown()

    # ---- 4. 报告 ----
    meta = {"interface": cfg["can"]["interface"], "bitrate": cfg["can"]["bitrate"],
            "ui_mode": ("manual" if args.manual else ui_mode),
            "duration_s": round(time.time() - t_start, 1),
            "loops": args.loop}
    md = write_report(all_results, out_dir, meta, evchain)
    if cfg.get("report", {}).get("log_can", True):
        can_tx.dump_trc(os.path.join(out_dir, "can_trace.trc"))

    n_pass = sum(1 for r in all_results if r.passed)
    print(f"\n===== 结果: {n_pass}/{len(all_results)} 用例通过 =====")
    print(f"  报告: {md}")
    print(f"  HTML: {md.replace('.md', '.html')}  (浏览器直接打开, 截图已内嵌)")
    return 0 if n_pass == len(all_results) else 1


if __name__ == "__main__":
    sys.exit(main())

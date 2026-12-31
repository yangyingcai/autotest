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
from runner import PopupTestRunner, CaseResult, STOP_REQUESTED  # noqa: E402
from evidence import EvidenceChain, sha256_file                 # noqa: E402
from html_report import write_html_report                       # noqa: E402
from ign_power import create_ign_controller, probe_ign    # noqa: E402
import runtime as rt                                            # noqa: E402
import project_profile as pp                                    # noqa: E402
import uds_config                                               # noqa: E402

BASE = rt.CODE_ROOT   # 工程根(源码运行=仓库根; 打包运行=exe所在目录)
log = logging.getLogger("ic_popup")


# ---------------------------------------------------------------- load

def load_config(overrides: dict, profile=None) -> dict:
    cfg_path = os.path.join(BASE, "config", "can_config.yaml")
    if profile is not None:
        cand = os.path.join(profile.data_root, "config", "can_config.yaml")
        if os.path.isfile(cand):
            cfg_path = cand
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if profile is not None and profile.can:
        cfg = rt.deep_merge(cfg, profile.can)
    for k, v in overrides.items():
        if v is not None:
            cfg["can"][k] = v
    return cfg


def popup_text_pool(case_items: list, rules: dict = None) -> dict:
    """弹窗文字池 {规则键: 弹窗文字}: 项目弹窗规则 + 用例YAML追加规则"""
    src = POPUP_RULES if rules is None else rules
    pool = {k: r.get("text", "") for k, r in src.items()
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
        det.set_popup_texts(popup_text_pool(case_items, rules))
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


def load_cases(case_filter: str, profile=None, cases_file: str = None) -> list:
    """载入用例 → [{case_dict, popup_rules, extra_msgs}]
    优先用 --cases-file(精确文件, GUI生成的临时用例集); 否则按项目 cases 目录过滤"""
    from signal_overrides import (apply_to_case, load_overrides,
                                  matrix_message_yaml)
    overrides = load_overrides(profile.overrides_path if profile is not None
                               else None)          # GUI手动修正的信号(按case_id)
    paths = []
    if cases_file:
        p = cases_file
        if not os.path.isabs(p):
            cand = (os.path.join(profile.data_root, p)
                    if profile is not None else os.path.abspath(p))
            p = cand if os.path.exists(cand) else os.path.abspath(cases_file)
        if os.path.isfile(p):
            paths = [p]
    else:
        cases_dir = (profile.cases_dir if profile is not None
                     else os.path.join(BASE, "cases"))
        paths = sorted(glob.glob(os.path.join(cases_dir, "*.yaml")))
        # 临时用例集 selected_* 仅在显式指定时使用, 避免全量运行混入残留临时集
        if "selected_" not in case_filter:
            paths = [p for p in paths
                     if not os.path.basename(p).startswith("selected_")]
        if case_filter:
            paths = [p for p in paths if case_filter in os.path.basename(p)]
            # 多份 imported_* 历史快照只取最新一份, 避免重复执行
            if paths and all(os.path.basename(p).startswith("imported_")
                             for p in paths):
                paths = [paths[-1]]
    profile_defs = {}
    if profile is not None:
        try:
            profile_defs = pp._raw_msgdefs(profile)
        except Exception:                         # noqa: BLE001
            profile_defs = {}
    items = []
    for path in paths:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        base_msgs = list(data.get("messages") or [])
        for c in data.get("cases", []):
            if not c.get("steps"):
                log.warning("跳过无步骤占位用例: %s %s",
                            c.get("case_id", ""), c.get("name", ""))
                continue
            extra_msgs = list(base_msgs)
            if apply_to_case(c, overrides):
                log.info("应用信号手动修正: %s", c.get("case_id", ""))
            # 报文/信号在项目定义或yaml定义中缺失时 → 用项目矩阵/DBC补登记完整报文定义
            have = {m.get("name"): {s2["name"] for s2 in (m.get("signals") or [])}
                    for m in extra_msgs}
            if profile is not None:
                for mn, md0 in profile_defs.items():
                    have.setdefault(mn, set((md0.get("signals") or {}).keys()))
            else:
                for mn, md0 in MESSAGES.items():
                    have.setdefault(mn, set(md0.signals))
            for st in c.get("steps", []):
                if st.get("op") not in ("tx", "stop_tx", "resume_tx"):
                    continue
                mn = st.get("msg")
                if not mn:
                    continue
                sigs = have.get(mn)
                if sigs is None or (st.get("op") == "tx"
                                    and st.get("signal") not in sigs):
                    md = matrix_message_yaml(mn, profile=profile)
                    if md:
                        extra_msgs = [m for m in extra_msgs
                                      if m.get("name") != mn]
                        extra_msgs.append(md)
                        have[mn] = {s2["name"] for s2 in md["signals"]}
            items.append({
                "case": c,
                "extra_rules": data.get("popup_rules") or {},
                "extra_msgs": extra_msgs,
                "source_xlsx": data.get("source_xlsx", ""),
            })
    return items


# ---------------------------------------------------------------- report

def write_report(results, out_dir: str, meta: dict, evchain: EvidenceChain) -> str:
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    n_dup = 1
    while os.path.exists(os.path.join(out_dir, f"report_{stamp}.md")):
        n_dup += 1
        stamp = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{n_dup}"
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

def _on_console_break(signum, frame):
    # 信号处理器内只置位(不要直接抛异常), 由各等待循环检测后抛KeyboardInterrupt
    STOP_REQUESTED.set()
    try:
        import zlg_interface
        zlg_interface.request_cancel()            # 打断ZLG通道打开重试/冷却等待
    except Exception:                             # noqa: BLE001
        pass


def _ask_send_config_words(c: dict, uds_cfg: dict, can_tx, pause_tx=None,
                           resume_tx=None, sent_state: list = None,
                           log_fn=None, read_line=None, auto_yes: bool = False) -> bool:
    """用例前提涉及配置字时: 弹窗提示测试员选择下发, 选择下发则先发 UDS 配置字.
    返回 False 表示测试员选择停止测试(结束本批).
    · 弹窗确认期间(从提示到收到判定)暂停自动测试(CAN周期发送静默), 判定后恢复
    · sent_state=[(did,raw) 元组或 None]: 本轮此前已下发相同配置字时跳过重复下发
    · auto_yes=True(自动确认/取消人工验证弹窗): 不弹窗直接下发配置字
    """
    log_fn = log_fn or log.info
    if not uds_cfg or not uds_cfg.get("enabled") or not uds_cfg.get("words"):
        return True
    pre = str(c.get("pre", "") or "")
    steps_txt = "\n".join(str(st.get("action", ""))
                          for st in (c.get("steps") or []))
    reqs = uds_config.match_preconditions(pre, steps_txt, uds_cfg)
    if not reqs:
        return True
    sig = tuple((int(r["did"]), int(r["raw"])) for r in reqs)
    desc = ", ".join(f"{r['name']}=0x{int(r['raw']):X}" for r in reqs)
    if sent_state is not None and sent_state[0] == sig:
        log_fn("配置字已满足当前前提(本轮此前已下发相同值), 跳过下发: %s", desc)
        return True
    if auto_yes:
        log_fn("自动确认: 跳过配置字确认弹窗, 直接下发配置字: %s", desc)
    else:
        import console_input
        reader = read_line or console_input.read_line
        console_input.drain()
        # 弹窗确认期间: 暂停自动测试(CAN周期发送静默), 判定后恢复
        if pause_tx:
            pause_tx()
        try:
            print("\n" + "★" * 62, flush=True)
            print(f"★ 配置字: 用例 {c.get('case_id', '')} {c.get('name', '')}"
                  " — 前提涉及配置字, 需要先下发配置字", flush=True)
            for r in reqs:
                sz = int(r.get("size", 1) or 1)
                lb = f" ({r['label']})" if r.get("label") else ""
                print(f"★ 配置字: {r['name']} DID=0x{int(r['did']):04X} "
                      f"值=0x{int(r['raw']):0{sz * 2}X}{lb}", flush=True)
            print("★ 配置字判定: y=下发配置字并继续  n=跳过不下发  s=停止测试"
                  "  [120s超时=下发]", flush=True)
            ans = reader(120, STOP_REQUESTED)
        finally:
            if resume_tx:
                resume_tx()
        if STOP_REQUESTED.is_set():
            raise KeyboardInterrupt
        ans = (ans or "y").strip().lower()
        if ans[:1] == "s":
            log.warning("人工选择停止(配置字下发)")
            return False
        if ans[:1] == "n":
            log.info("人工选择跳过后继续(未下发配置字)")
            return True
    entries = uds_config.build_entries_for_requirements(reqs, uds_cfg)
    res = uds_config.send_entries(can_tx, entries,
                                  uds_cfg.get("can") or {},
                                  log_fn=log_fn,
                                  security=uds_cfg.get("security"))
    if res.get("ok"):
        if sent_state is not None:
            sent_state[0] = sig
        log_fn("配置字下发完成: %s", desc)
    else:
        if sent_state is not None:
            sent_state[0] = None
        log.warning("配置字下发失败(继续执行用例): %s", res.get("error"))
    return True


def main() -> int:
    # Windows下GUI停止测试会发送CTRL_BREAK_EVENT: 注册SIGBREAK置位停止标志,
    # 让下面的 except KeyboardInterrupt/finally 正常执行 —— 关闭CAN设备(释放ZLG通道),
    # 避免进程被直接终止后设备残留在异常状态(ZCAN_StartCAN失败)
    STOP_REQUESTED.clear()
    try:
        import zlg_interface
        zlg_interface.clear_cancel()
    except Exception:                             # noqa: BLE001
        pass
    try:
        import signal
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _on_console_break)
    except Exception:                             # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="IC自动化测试平台")
    ap.add_argument("--case", default="", help="用例文件名过滤(子串匹配)")
    ap.add_argument("--interface", default=None,
                    help="CAN接口: zlg(USBCANFD-200U)|zlg_2eu(USBCAN-2E-U)|"
                         "zlg_usbcan2(USBCAN2)|virtual|pcan|kvaser|vector|socketcan")
    ap.add_argument("--channel", default=None, help="CAN通道")
    ap.add_argument("--device-index", type=int, default=None,
                    help="ZLG同型号设备序号(0=第1台, 1=第2台, 默认0; "
                         "用于选择另一台空闲USBCANFD)")
    ap.add_argument("--bitrate", type=int, default=None,
                    help="CAN波特率(bps): 10000/20000/50000/100000/125000/"
                         "250000/500000/800000/1000000, 默认500000")
    ap.add_argument("--dbitrate", type=int, default=None,
                    help="CANFD数据段波特率(bps): 1000000/2000000/4000000/"
                         "5000000; 不传=经典CAN模式")
    ap.add_argument("--protocol", default=None, choices=["can", "canfd"],
                    help="协议: can(经典CAN) / canfd; 缺省按是否传dbitrate推导")
    ap.add_argument("--canfd-standard", default=None,
                    choices=["iso", "noniso"],
                    help="CANFD标准: iso(默认) / noniso")
    _brs = ap.add_mutually_exclusive_group()
    _brs.add_argument("--brs", dest="brs", action="store_true", default=None,
                      help="CANFD加速开启: 数据域使用单独波特率(BRS)")
    _brs.add_argument("--no-brs", dest="brs", action="store_false",
                      default=None, help="CANFD加速关闭: 数据域=仲裁域")
    ap.add_argument("--abit-sample", type=int, default=None,
                    help="仲裁域采样点百分比(1~100); 缺省=设备默认")
    ap.add_argument("--dbit-sample", type=int, default=None,
                    help="数据域采样点百分比(1~100); 缺省=设备默认")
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
    ap.add_argument("--auto-confirm", action="store_true",
                    help="自动确认: 取消'是否符合'人工验证弹窗(步骤级/用例级/配置字确认"
                         "均自动通过, 不弹窗等待人工判定; 适合无人值守连续执行)")
    ap.add_argument("--check-bus", action="store_true",
                    help="真机链路检查: CAN收发 + 采集源抓帧 + IGN适配器, 三项预检")
    ap.add_argument("--project", default=None,
                    help="项目ID(projects/<id>); 缺省用 registry 的 active 项目")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录(多实例部署用; 缺省=代码仓库根)")
    ap.add_argument("--run-id", default="", help="本次运行ID(报告/日志标记)")
    ap.add_argument("--cases-file", default="",
                    help="直接指定用例yaml文件(GUI生成的临时用例集)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    for _s in (sys.stdout, sys.stderr):           # Windows GBK控制台/重定向防编码异常
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                         # noqa: BLE001
            pass

    profile = None
    try:
        profile = pp.load_project(args.project, args.data_dir)
    except Exception as e:                        # noqa: BLE001
        log.warning("加载项目档案失败(%s), 回退默认配置", e)
        profile = None

    # CAN/CANFD 参数校验(非法采样点/波特率在此拦截, 提示更友好)
    try:
        rt.normalize_can_opts(
            protocol=args.protocol or "",
            bitrate=args.bitrate or 500000,
            dbitrate=args.dbitrate or "",
            canfd_standard=args.canfd_standard or "",
            brs=args.brs, abit_sample=args.abit_sample,
            dbit_sample=args.dbit_sample)
    except ValueError as e:
        ap.error(str(e))
    overrides = {"interface": args.interface, "channel": args.channel,
                 "bitrate": args.bitrate}
    if args.protocol:
        overrides["fd"] = (args.protocol == "canfd")
    elif args.dbitrate:
        overrides["fd"] = True                 # 未显式指定协议时, 传数据段波特率即启用CANFD
    if args.dbitrate:
        overrides["dbitrate"] = args.dbitrate
    if args.canfd_standard:
        overrides["canfd_standard"] = 0 if args.canfd_standard == "iso" else 1
    if args.brs is not None:
        overrides["brs"] = args.brs
    if args.abit_sample is not None:
        overrides["abit_sample"] = args.abit_sample
    if args.dbit_sample is not None:
        overrides["dbit_sample"] = args.dbit_sample
    cfg = load_config(overrides, profile)
    if args.device_index is not None:
        if args.device_index < 0 or args.device_index > 15:
            ap.error("ZLG设备序号须为 0~15")
        zcfg = cfg["can"].get("zlg") or {}
        cfg["can"]["zlg"] = zcfg
        zcfg["device_index"] = args.device_index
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
                    # 报告目录统一在项目目录下(projects/<id>/reports)
                    _preview_dir = (profile.reports_dir if profile is not None
                                    else os.path.join(BASE, "projects",
                                                      pp.LEGACY_PROJECT_ID,
                                                      "reports"))
                    os.makedirs(_preview_dir, exist_ok=True)
                    _preview_p = os.path.join(_preview_dir,
                                              "checkbus_preview.png")
                    probe.save(_preview_p)
                    print(f"  => ✅ 通过: 采集到 {probe.size[0]}x{probe.size[1]}, "
                          f"预览 {_preview_p} (人工确认画面正确)")
                    ok_cap = True
            except Exception as e:              # noqa: BLE001
                print(f"  => ❌ 采集源异常: {e}")
            all_ok &= ok_cap
        # [3/3] IGN控制适配器（未启用则提示）
        ign_cfg = cfg.get("ign", {}) or {}
        if not ign_cfg.get("enabled", False):
            print("[3/3] IGN控制: — (ign.enabled=false, P类用例将退化为人工提示)")
        elif str(ign_cfg.get("type", "")).lower() == "relay":
            print("[3/3] IGN控制 (串口继电器检测)")
            try:
                pr = probe_ign(cfg)
                print("  " + json.dumps(pr, ensure_ascii=False))
                if pr.get("ok"):
                    print(f"  => ✅ 检测通过: {pr.get('port')} 通道{pr.get('channel')} "
                          f"开={pr.get('on_cmd')} 关={pr.get('off_cmd')} "
                          f"应答={pr.get('reply_on')}/{pr.get('reply_off')} "
                          f"耗时{pr.get('elapsed_ms')}ms")
                else:
                    print(f"  => ❌ 检测失败: {pr.get('error')}")
                    all_ok = False
            except Exception as e:              # noqa: BLE001
                print(f"  => ❌ 检测异常: {e}")
                all_ok = False
        else:
            try:
                ign_chk = create_ign_controller(cfg, None)
            except Exception as e:              # noqa: BLE001
                ign_chk = None
                print(f"[3/3] IGN控制: ❌ 创建失败: {e}")
                all_ok = False
            if ign_chk is not None:
                print(f"[3/3] IGN控制: ✅ 已接入 {type(ign_chk).__name__} "
                      f"(执行一次off/on自检动作)")
                try:
                    ok1, d1 = ign_chk.off()
                    time.sleep(0.5)
                    ok2, d2 = ign_chk.on()
                    ign_chk.close()
                    print(f"  => {'✅' if (ok1 and ok2) else '❌'} off/on: "
                          f"{d1} / {d2}")
                    all_ok &= bool(ok1 and ok2)
                except Exception as e:          # noqa: BLE001
                    print(f"  => ❌ IGN动作失败: {e}")
                    all_ok = False
        print("=" * 46)
        print("真机预检:", "✅ 全部通过, 可开始冒烟: python main.py --case smoke_real"
              if all_ok else "❌ 存在未通过项, 先排查再测")
        return 0 if all_ok else 3

    case_filter = "selftest" if args.selftest else args.case

    case_items = load_cases(case_filter, profile, args.cases_file or None)
    if args.with_selftest:
        # 附加自证用例（按case_id去重——空过滤器也会匹配到selftest文件）
        have = {it["case"]["case_id"] for it in case_items}
        case_items += [it for it in load_cases("selftest", profile)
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
    if profile is not None:
        prof_msgs = pp.load_message_defs(profile)
    else:
        prof_msgs = MESSAGES
    can_tx.register_all(list(prof_msgs.values()))
    # 用例文件内追加的报文定义
    for it in case_items:
        for m in it["extra_msgs"]:
            sigs = {s["name"]: SignalDef(**{k: v for k, v in s.items() if k != "name"})
                    for s in m.get("signals", [])}
            can_tx.register_message(MessageDef(
                name=m["name"], msg_id=int(m["msg_id"], 16),
                cycle_ms=int(m.get("cycle_ms", 100)), signals=sigs))
    # 初始不发送任何报文: 每条用例开始时只启用该用例相关的报文(runner.run_case)
    can_tx.enable_only(set())
    try:
        can_tx.start()
    except KeyboardInterrupt:
        log.warning("用户中断(CAN通道打开阶段)")
        try:
            can_tx.shutdown()
        except Exception:                         # noqa: BLE001
            pass
        return 130
    except Exception as e:                        # noqa: BLE001
        log.error("CAN通道打开失败: %s", e)
        try:
            can_tx.shutdown()
        except Exception:                         # noqa: BLE001
            pass
        print(f"\n[错误] CAN通道打开失败: {e}", flush=True)
        return 2                                  # 2=CAN通道未打开(上层可识别并自动重跑)

    # ---- 2. 弹窗检测器 ----
    if profile is not None:
        rules = pp.load_sim_rules(profile)
    else:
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
        log.error("IGN控制器创建失败(ign_on/ign_off 步骤将判失败): %s", e)
        from ign_power import UnavailableIgnController
        ign = UnavailableIgnController(str(e))
    if ign:
        log.info("IGN控制已接入: %s", type(ign).__name__)

    # ---- 2.5 证据链（E1~E4挂接）----
    # 测试报告统一存放在对应项目目录下: projects/<id>/reports/
    if profile is not None:
        out_dir = profile.reports_dir
    else:
        out_dir = os.path.join(BASE, "projects", pp.LEGACY_PROJECT_ID, "reports")
    shots_enabled = bool(cfg.get("report", {}).get("screenshots", True))
    evchain = EvidenceChain(os.path.join(out_dir, "shots"), enabled=shots_enabled)
    if det is not None:
        det.on_event = evchain.attach_on_popup           # E2: 弹窗事件
    can_tx.on_signal_change = lambda m, s, o, n, t: evchain.record_frame(m, s, n)  # E2: 帧时刻

    # ---- 3. 执行 ----
    def _console_case_confirm(case_id: str, name: str, verdict: str,
                              expects: list) -> str:
        """控制台用例级确认: p通过/f失败/r重试/s停止 (GUI模式经管道注入同样有效)
        统一经 console_input 单读线程读取, 避免与步骤级确认残留线程抢读 stdin"""
        if args.auto_confirm:
            print(f"\n【自动确认】用例 {case_id} {name} — 跳过用例级判定弹窗, 自动通过",
                  flush=True)
            return "pass"
        import console_input
        console_input.drain()
        print("\n" + "★" * 62, flush=True)
        print(f"★ 用例 {case_id} {name} — 信号模拟已执行, 请观察实机仪表屏",
              flush=True)
        for e in expects:
            print(f"★ 期望: {e}", flush=True)
        print("★ 判定: p=通过(下一条)  f=失败(下一条)  r=重试本条  s=停止测试"
              "  [120s超时=通过]", flush=True)
        ans = console_input.read_line(120, STOP_REQUESTED)
        if STOP_REQUESTED.is_set():
            raise KeyboardInterrupt
        ans = ans or "p"
        return {"p": "pass", "f": "fail", "r": "retry",
                "s": "stop"}.get(ans[:1], "pass")

    # ---- 3.1 UDS 配置字: 用例前提涉及配置字时, 先提示测试员选择下发 ----
    uds_cfg = {}
    try:
        uds_cfg = uds_config.load_config(profile) if profile is not None else {}
    except Exception as e:                        # noqa: BLE001
        log.warning("加载UDS配置字失败(忽略): %s", e)
    _uds_sent_sig = [None]                        # 上一次成功下发的 (did, raw) 集合

    def _ask_send_config_words_in_run(c: dict) -> bool:
        return _ask_send_config_words(
            c, uds_cfg, can_tx,
            pause_tx=runner._pause_auto_tx,
            resume_tx=runner._resume_auto_tx,
            sent_state=_uds_sent_sig, log_fn=log.info,
            auto_yes=args.auto_confirm)

    def _step_send_config_words(step_no: int, st: dict) -> None:
        """步骤级配置字下发: 手动步骤文本里出现的配置字(如
        '1.配置TPMS胎压监测：TireMonTypeCfg =02 && DrvTypCfg =0x0000:4×2')
        在执行该步骤前通过 UDS 0x2E 下发(含 0x27 解锁); 与上一步相同则跳过。"""
        if not uds_cfg or not uds_cfg.get("enabled") or not uds_cfg.get("words"):
            return
        act = str(st.get("action") or "")
        if not act:
            return
        reqs = uds_config.match_step_requirements(act, uds_cfg)
        if not reqs:
            return
        sig = tuple((int(r["did"]), int(r["raw"])) for r in reqs)
        if _uds_sent_sig[0] == sig:
            log.info("步骤%d 配置字未变化, 跳过重复下发", step_no)
            return
        desc = ", ".join(f"{r['name']}=0x{int(r['raw']):X}" for r in reqs)
        entries = uds_config.build_entries_for_requirements(reqs, uds_cfg)
        res = uds_config.send_entries(can_tx, entries,
                                      uds_cfg.get("can") or {},
                                      log_fn=log.info,
                                      security=uds_cfg.get("security"))
        if res.get("ok"):
            _uds_sent_sig[0] = sig
            log.info("步骤%d 配置字下发完成: %s", step_no, desc)
        else:
            _uds_sent_sig[0] = None
            log.warning("步骤%d 配置字下发失败(继续执行): %s", step_no,
                        res.get("error"))

    runner = PopupTestRunner(can_tx, det, cfg.get("timing", {}), ign=ign,
                             evchain=evchain, manual=args.manual,
                             case_confirm=args.case_confirm,
                             case_confirm_cb=_console_case_confirm
                             if args.case_confirm else None,
                             auto_confirm=args.auto_confirm,
                             step_config_cb=_step_send_config_words)

    all_results = []
    t_start = time.time()
    try:
        for round_no in range(1, args.loop + 1):
            if args.loop > 1:
                log.info("****** 第 %d/%d 轮 ******", round_no, args.loop)
            idx = 0
            while idx < len(case_items):
                if STOP_REQUESTED.is_set():
                    raise KeyboardInterrupt
                it = case_items[idx]
                c = it["case"]
                if len(case_items) > 1:
                    log.info("── 用例进度 %d/%d: %s %s ──", idx + 1,
                             len(case_items), c.get("case_id", ""),
                             c.get("name", ""))
                cr = CaseResult(case_id=c["case_id"], name=c["name"],
                                case_type=c.get("type", "N"), level=c.get("level", "P0"))
                # 前提涉及配置字 → 提示测试员选择下发配置字, 再继续自动执行用例
                if not _ask_send_config_words_in_run(c):
                    break
                runner.run_case(cr, c.get("steps", []),
                                extra_msgs=c.get("bg_msgs") or [])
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
            "device_index": (cfg["can"].get("zlg") or {}).get("device_index", 0),
            "fd": bool(cfg["can"].get("fd")),
            "dbitrate": cfg["can"].get("dbitrate", 0),
            "canfd_standard": "noniso" if cfg["can"].get("canfd_standard") else "iso",
            "brs": bool(cfg["can"].get("brs", True)),
            "abit_sample": cfg["can"].get("abit_sample"),
            "dbit_sample": cfg["can"].get("dbit_sample"),
            "ui_mode": ("manual" if args.manual else ui_mode),
            "duration_s": round(time.time() - t_start, 1),
            "loops": args.loop,
            "project_id": profile.id if profile is not None else "",
            "run_id": args.run_id}
    md = write_report(all_results, out_dir, meta, evchain)
    if cfg.get("report", {}).get("log_can", True):
        can_tx.dump_trc(os.path.join(out_dir, "can_trace.trc"))
    # ---- 4.1 拷贝上传的测试用例并回填结果, 输出《测试用例结果报告》xlsx(不改原文件) ----
    xlsx_report_path = ""
    try:
        from xlsx_report import write_xlsx_result_report
        src_xlsx, case_src = "", {}
        for it in case_items:
            c = it.get("case") or {}
            if not src_xlsx and it.get("source_xlsx"):
                src_xlsx = it["source_xlsx"]
            if c.get("_src"):
                case_src[c.get("case_id", "")] = c["_src"]
        if profile is not None:
            stamp = os.path.splitext(os.path.basename(md))[0].replace("report_", "")
            xlsx_report_path, updated = write_xlsx_result_report(
                all_results, out_dir, profile, stamp=stamp,
                source_xlsx=src_xlsx, case_src=case_src)
            if xlsx_report_path:
                log.info("用例结果报告(xlsx): %s", xlsx_report_path)
            if updated:
                log.info("测试用例结果报告(上传用例的拷贝+结果回填, 原文件未改): %s",
                         updated)
    except Exception as e:                        # noqa: BLE001
        log.warning("生成xlsx结果报告失败(忽略): %s", e)
    # 报告保留策略(项目档案 report.retention; 0=不清理)
    if profile is not None:
        try:
            ret = profile.retention
            if ret["keep_last"] or ret["max_total_mb"]:
                rt.prune_reports(out_dir, ret["keep_last"], ret["max_total_mb"])
        except Exception as e:                    # noqa: BLE001
            log.warning("报告清理失败(忽略): %s", e)

    n_pass = sum(1 for r in all_results if r.passed)
    print(f"\n===== 结果: {n_pass}/{len(all_results)} 用例通过 =====")
    print(f"  报告: {md}")
    print(f"  HTML: {md.replace('.md', '.html')}  (浏览器直接打开, 截图已内嵌)")
    if xlsx_report_path:
        print(f"  测试用例报告XLSX: {xlsx_report_path}  (上传用例拷贝+结果回填, 原文件未改)")
    return 0 if n_pass == len(all_results) else 1


if __name__ == "__main__":
    sys.exit(main())

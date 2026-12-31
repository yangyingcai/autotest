# -*- coding: utf-8 -*-
"""
真机测试准备工具 - 采集校准 + 模板图截取
=========================================
上真机前的一次性准备工作（也可反复校准）:

  1. --calibrate   采集源校准: 连续抓帧显示分辨率/保存预览图,
                   人工确认 capture ROI / camera_index 是否正确,
                   输出建议配置写回 can_config.yaml。
  2. --templates   模板图截取: 配合CAN触发弹窗（复用popup_db规则）,
                   每个弹窗弹出时抓帧, 人工框选弹窗区域保存为模板。
                   模板文件名 = 弹窗文字.png（template模式的匹配标识）。
  3. --verify      模板验证: 对 templates/ 下每个模板回放匹配一次,
                   报告置信度（应≥threshold, 低分模板需重截）。

用法:
    python prepare_templates.py --calibrate                    # 步骤1: 采集校准
    python prepare_templates.py --templates --triggers 车辆即将断电,跛行   # 歪2
    python prepare_templates.py --templates --all              # 遍历全部弹窗规则
    python prepare_templates.py --verify                       # 步骤3: 模板自检

依赖: 与真机检测模式一致（mss 或 opencv-python）+ pillow
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import sys
import time

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("prepare")

from ui_capture import ScreenCapture          # noqa: E402
from popup_db import POPUP_RULES, MESSAGES     # noqa: E402


def load_cfg() -> dict:
    with open(os.path.join(BASE, "config", "can_config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def _reports_dir() -> str:
    """报告目录统一在项目目录下: projects/<id>/reports/ (校准/预览图等)"""
    try:
        import project_profile as pp
        prof = pp.load_project()
        return prof.reports_dir
    except Exception:                             # noqa: BLE001
        return os.path.join(BASE, "projects", "xcmg_e20", "reports")


# ---------------------------------------------------------------- 1. calibrate

def cmd_calibrate(cfg: dict, frames: int = 10) -> int:
    """采集源校准: 抓N帧 → 分辨率/帧率/预览图 → 检查项输出"""
    cap = ScreenCapture(cfg)
    print(f"采集源: {cap.desc}")
    print("开始抓帧校准（请确保仪表画面已在采集源中可见）...")
    ok_frames = 0
    t0 = time.perf_counter()
    last_size = None
    preview = os.path.join(_reports_dir(), "calibrate_preview.png")
    os.makedirs(os.path.dirname(preview), exist_ok=True)
    for i in range(frames):
        img = cap.grab()
        if img is None:
            log.warning("第%d帧抓取失败", i + 1)
            time.sleep(0.3)
            continue
        ok_frames += 1
        last_size = img.size
        img.save(preview)
        time.sleep(0.2)
    cap.close()
    dt = time.perf_counter() - t0
    print()
    print("=" * 56)
    checks = []
    if ok_frames == 0:
        checks.append(("❌", "采集失败——检查 capture.source/camera_index/接线"))
    else:
        checks.append(("✅", f"采集正常: {ok_frames}/{frames}帧, {last_size}px"))
        fps = ok_frames / dt
        checks.append(("✅" if fps >= 3 else "⚠️", f"采集帧率≈{fps:.1f}fps "
                        f"({'够用' if fps >= 3 else '偏低: 检查采集卡带宽/降低分辨率'})"))
        if last_size and last_size[0] < 400:
            checks.append(("⚠️", "画面宽度<400px, OCR/模板识别精度会差, "
                            "建议换1080p采集或放大ROI"))
    for mark, msg in checks:
        print(f"  {mark} {msg}")
    print(f"  预览图已保存: {preview}  （打开人工确认弹窗区域清晰可见）")
    print("=" * 56)
    print("下一步: 若预览正确 → --templates 截取模板; 不正确 → 调整 "
          "can_config.yaml 的 ui_check.capture 段后重试")
    return 0 if ok_frames else 1


# ---------------------------------------------------------------- 2. templates

def _rule_texts(triggers: list, all_rules: bool) -> dict:
    """{弹窗文字: 规则键} —— 待截模板的弹窗清单"""
    out = {}
    for key, rule in POPUP_RULES.items():
        if "@" in key:                    # 多值枚举展开键与基础键文字相同, 跳过
            continue
        text = rule.get("text", "")
        if not text or text in out:
            continue
        if all_rules or any(t in text or t in key for t in triggers):
            out[text] = key
    return out


def cmd_templates(cfg: dict, triggers: list, all_rules: bool,
                  duration_ms: int = 4000) -> int:
    """逐弹窗: CAN触发 → 抓帧 → 人工框选 → 存模板"""
    from can_interface import CANSender
    cap = ScreenCapture(cfg)
    tpl_dir = cfg.get("ui_check", {}).get("template", {}).get("dir", "templates/")
    if not os.path.isabs(tpl_dir):
        tpl_dir = os.path.join(BASE, tpl_dir)
    os.makedirs(tpl_dir, exist_ok=True)

    can_cfg = dict(cfg)
    tx = CANSender(can_cfg)
    tx.register_all(list(MESSAGES.values()))
    # register_message 默认停发(面板/曲线运行态只启用被写过的报文):
    # 模板截取需要全部内置报文处于启用状态
    for _n in list(getattr(tx, "_enabled", {}) or {}):
        tx._enabled[_n] = True
    targets = _rule_texts(triggers, all_rules)
    if not targets:
        print("未匹配到弹窗规则。--triggers 用弹窗文字或规则键的子串, "
              "或用 --all 遍历全部。")
        return 2
    print(f"待截取模板: {len(targets)} 个")
    print("流程: 每个弹窗自动发CAN触发 → 抓帧保存全图 → 弹出框选窗口"
          "（鼠标拖拽选弹窗区域, 回车确认, ESC跳过）\n")
    tx.start()
    cap.open()
    done, skipped = 0, 0
    try:
        for idx, (text, key) in enumerate(targets.items(), 1):
            msg_name, signal = key.split(".", 1)
            rule = POPUP_RULES[key]
            print(f"[{idx}/{len(targets)}] {text}  ({msg_name}.{signal}={rule['trigger']})")
            # 触发
            try:
                tx.tx_signal(msg_name, signal, float(rule["trigger"]))
            except KeyError as e:
                print(f"  ⚠️ 跳过: {e}")
                skipped += 1
                continue
            time.sleep(1.2)                       # 等弹窗显示
            frames = [cap.grab() for _ in range(3)]
            frames = [f for f in frames if f is not None]
            # 取消触发
            tx.clear_signals(msg_name)
            time.sleep(0.3)
            if not frames:
                print("  ⚠️ 抓帧失败, 跳过")
                skipped += 1
                continue
            full = frames[-1]
            raw_path = os.path.join(tpl_dir, "_raw", f"{_safe(text)}_raw.png")
            os.makedirs(os.path.dirname(raw_path), exist_ok=True)
            full.save(raw_path)
            sel = _roi_select(full, text)
            if sel is None:
                print(f"  跳过（未框选）: 原图已存 {raw_path}")
                skipped += 1
                continue
            tpl_path = os.path.join(tpl_dir, f"{_safe(text)}.png")
            full.crop(sel).save(tpl_path)
            print(f"  ✅ 模板已存: {tpl_path}  (区域{sel})")
            done += 1
            time.sleep(0.5)
    finally:
        cap.close()
        tx.shutdown()
    print(f"\n完成: 截取{done} 跳过{skipped} → {tpl_dir}")
    print("下一步: python prepare_templates.py --verify 验证模板匹配置信度")
    return 0


def _safe(name: str) -> str:
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "_")
    return name.strip()


def _roi_select(img, title: str):
    """Tkinter框选 (x0,y0,x1,y1); ESC/直接关窗返回None。无Tk环境退化为整图。"""
    try:
        import tkinter as tk
        from PIL import Image, ImageTk
    except ImportError:
        log.warning("无Tkinter环境, 直接整图保存为模板")
        return (0, 0, img.size[0], img.size[1])
    root = tk.Tk()
    root.title(f"框选弹窗区域: {title}  (拖拽选择→回车确认, ESC跳过)")
    W, H = img.size
    scale = min(1.0, 1400 / W, 800 / H)
    disp = img.resize((int(W * scale), int(H * scale))) if scale < 1.0 else img
    tk_img = ImageTk.PhotoImage(disp)
    canvas = tk.Canvas(root, width=disp.size[0], height=disp.size[1])
    canvas.pack()
    canvas.create_image(0, 0, anchor="nw", image=tk_img)
    state = {"x0": None, "y0": None, "box": None, "skip": False}

    def down(e):
        state.update(x0=e.x, y0=e.y)

    def move(e):
        if state["x0"] is not None:
            canvas.delete("sel")
            canvas.create_rectangle(state["x0"], state["y0"], e.x, e.y,
                                    outline="red", width=2, tags="sel")

    def up(e):
        if state["x0"] is not None:
            state["box"] = (state["x0"], state["y0"], e.x, e.y)
            state.update(x0=None)

    def confirm(_e=None):
        root.destroy()

    def skip(_e=None):
        state["skip"] = True
        root.destroy()

    canvas.bind("<ButtonPress-1>", down)
    canvas.bind("<B1-Motion>", move)
    canvas.bind("<ButtonRelease-1>", up)
    root.bind("<Return>", confirm)
    root.bind("<Escape>", skip)
    root.mainloop()
    if state["skip"] or not state["box"]:
        return None
    x0, y0, x1, y1 = state["box"]
    return (int(min(x0, x1) / scale), int(min(y0, y1) / scale),
            int(max(x0, x1) / scale), int(max(y0, y1) / scale))


# ---------------------------------------------------------------- 3. verify

def cmd_verify(cfg: dict) -> int:
    """逐模板: 静态回放匹配 → 置信度报告（不触发CAN, 用模板自身对全屏图验证）"""
    import cv2
    import numpy as np
    from popup_detector import TemplateDetector
    tpl_dir = cfg.get("ui_check", {}).get("template", {}).get("dir", "templates/")
    if not os.path.isabs(tpl_dir):
        tpl_dir = os.path.join(BASE, tpl_dir)
    files = sorted(glob.glob(os.path.join(tpl_dir, "*.png")))
    if not files:
        print(f"无模板: {tpl_dir} (先 --templates)")
        return 2
    th = float(cfg.get("ui_check", {}).get("template", {}).get("threshold", 0.80))
    print(f"模板自检（对 _raw 原图回放, 阈值{th}）: {len(files)}个")
    bad = 0
    for f in files:
        raw = os.path.join(tpl_dir, "_raw",
                           os.path.basename(f).replace(".png", "_raw.png"))
        note = ""
        if os.path.isfile(raw):                     # 有对应原图: 真回放
            g1 = TemplateDetector._imread_gray(f)
            g2 = TemplateDetector._imread_gray(raw)
            if g1 is None or g2 is None or g2.shape[0] < g1.shape[0] or g2.shape[1] < g1.shape[1]:
                score = -1.0
            else:
                score = float(cv2.matchTemplate(g2, g1, cv2.TM_CCOEFF_NORMED).max())
        else:                                       # 无原图: 模板自匹配=1.0, 仅检查可读
            note = "(无_raw原图, 仅检查可读性)"
            score = 1.0 if TemplateDetector._imread_gray(f) is not None else -1.0
        ok = score >= th
        bad += (not ok)
        print(f"  {'✅' if ok else '❌'} {os.path.basename(f)}: "
              f"{'' if score < 0 else f'{score:.3f}'} {note}")
    if bad:
        print(f"\n{bad}个模板置信度不足 → 重新 --templates 截取（框选更紧致/避免反光）")
        return 1
    print("\n全部模板通过, 可执行真机: python main.py --interface pcan --ui template --case auto_3_1")
    return 0


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="真机测试准备: 采集校准/模板截取/模板验证")
    ap.add_argument("--calibrate", action="store_true", help="采集源校准(抓帧+预览图)")
    ap.add_argument("--templates", action="store_true", help="截取弹窗模板图")
    ap.add_argument("--triggers", default="", help="逗号分隔: 弹窗文字或规则键子串")
    ap.add_argument("--all", action="store_true", help="遍历全部弹窗规则截模板")
    ap.add_argument("--verify", action="store_true", help="验证已有模板匹配置信度")
    args = ap.parse_args()
    cfg = load_cfg()
    rc = 0
    if args.calibrate:
        rc |= cmd_calibrate(cfg)
    if args.templates:
        triggers = [t.strip() for t in args.triggers.split(",") if t.strip()]
        rc |= cmd_templates(cfg, triggers, args.all)
    if args.verify:
        rc |= cmd_verify(cfg)
    if not (args.calibrate or args.templates or args.verify):
        print(__doc__)
        return 2
    return rc


if __name__ == "__main__":
    sys.exit(main())

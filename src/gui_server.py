# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - Web GUI
==================================
零依赖(标准库http.server)的本地控制界面, 测试员浏览器点按钮即可跑测试:

    python src/gui_server.py            # 打开 http://localhost:8600

功能:
  · 用例浏览(内置222条 + 导入的xlsx用例)
  · **xlsx用例导入**: 上传《IC报警弹窗测试用例》xlsx → 自动解析各模块 →
    过滤可模拟用例 → 生成cases/imported_*.yaml → 直接执行
  · 一键启动测试: 全量/按文件过滤/单用例, 三种模式(半自动manual/全自动simulator/真机ocr)
  · 实时日志流(执行进度、人工确认提示同步显示)
  · 步骤级人工确认: 页面点 符合/不符合/跳过
  · **用例级确认(通过/重试/停止)**: 每条用例CAN信号模拟执行完后暂停,
    通过→下一条 / 重试→重跑本条 / 停止→结束
  · 报告列表: 每次运行的MD/HTML/JSON链接
"""
from __future__ import annotations

import glob
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8600
log = logging.getLogger("ic_popup.gui")

# ---------------------------------------------------------------- 全局状态

STATE = {
    "running": False,
    "case_filter": "",
    "mode": "manual",
    "interface": "zlg",
    "channel": "0",
    "proc": None,          # 测试子进程
    "proc_pipe": None,     # stdin管道(喂人工确认y/n)
    "started_at": "",
    "last_report": "",
    "result_line": "",
    "confirm_prompt": "",  # 当前人工确认提示(空=无等待中的确认)
    "confirm_kind": "",    # confirm类型: step(步骤级y/n) / case(用例级p/r/s)
    "last_import": {},     # 最近一次xlsx导入结果
}
LOCK = threading.Lock()
LOG_LINES: list = []       # 日志环形缓冲
LOG_MAX = 3000


def push_log(line: str) -> None:
    with LOCK:
        LOG_LINES.append(line)
        if len(LOG_LINES) > LOG_MAX:
            del LOG_LINES[:len(LOG_LINES) - LOG_MAX]


def set_confirm(prompt: str) -> None:
    with LOCK:
        STATE["confirm_prompt"] = prompt
        STATE["confirm_kind"] = "step"
    if prompt:
        push_log("\n=== 【人工确认】" + prompt + " → 请在页面上点击判定 ===")


def set_case_confirm(case_id: str, name: str, verdict: str, expects: list) -> None:
    with LOCK:
        STATE["confirm_prompt"] = (
            f"用例 {case_id} {name} — 信号模拟已执行, 请观察实机仪表屏。"
            + (" | ".join(f"期望: {e}" for e in expects[:4])))
        STATE["confirm_kind"] = "case"
    push_log("\n=== 【用例级确认】等待判定: 通过/重试/停止 ===")


def answer_case_confirm(ans: str) -> None:
    """用例级确认: GUI向子进程stdin注入 p/r/s (控制台_case_confirm的input读取)"""
    with LOCK:
        pipe = STATE.get("proc_pipe")
        STATE["confirm_prompt"] = ""
        STATE["confirm_kind"] = ""
    if pipe is not None:
        try:
            pipe.write((ans + "\n").encode())
            pipe.flush()
            push_log(f"(用例级判定已提交: {ans})")
        except Exception as e:                    # noqa: BLE001
            push_log(f"(判定提交失败: {e})")


def import_xlsx_file(filename: str) -> dict:
    """导入上传的xlsx(已在reports/uploads/) → cases/imported_*.yaml
    若已上传DBC, 同步做用例-DBC交叉验证"""
    from xlsx_importer import import_xlsx
    up = os.path.join(BASE, "reports", "uploads", filename)
    r = import_xlsx(up, dbc_path=STATE.get("dbc_path"))
    # DBC交叉验证(已上传DBC时)
    dbc_path = STATE.get("dbc_path")
    if dbc_path:
        try:
            from dbc_importer import parse_dbc, verify_cases
            dbc = parse_dbc(dbc_path)
            import yaml as _yaml
            data = _yaml.safe_load(open(r["yaml"], encoding="utf-8")) or {}
            vrs = verify_cases(dbc, data.get("cases", []))
            n_ok = sum(1 for v in vrs if v.status == "OK")
            n_w = sum(1 for v in vrs if v.status == "WARN")
            n_f = sum(1 for v in vrs if v.status == "FAIL")
            r["dbc_verify"] = {"dbc": os.path.basename(dbc_path),
                               "ok": n_ok, "warn": n_w, "fail": n_f,
                               "fails": [{"case_id": v.case_id,
                                          "details": [d["detail"] for d in v.details[:2]]}
                                         for v in vrs if v.status == "FAIL"][:20]}
            push_log(f"=== DBC交叉验证: OK {n_ok} / WARN {n_w} / FAIL {n_f} "
                     f"(FAIL=报文或信号不在DBC, 详见导入结果) ===")
        except Exception as e:                    # noqa: BLE001
            push_log(f"DBC交叉验证失败: {e}")
    with LOCK:
        STATE["last_import"] = r
    mods = r.get("modules", {})
    push_log(f"\n=== xlsx导入完成: {os.path.basename(filename)} → "
             f"{r['imported']}条用例 (跳过{len(r['skipped'])}), "
             f"自动操作{r['total_auto_ops']}个, 人工点{r['total_manual_points']}个 ===")
    push_log("模块分布: " + ", ".join(f"{k}({v})" for k, v in mods.items()))
    push_log(f"导入文件: {os.path.basename(r['yaml'])} — 过滤框输入 imported 即可执行")
    return r


def upload_dbc_file(filename: str) -> dict:
    """解析上传的DBC, 存STATE供用例交叉验证; 返回统计"""
    from dbc_importer import parse_dbc
    p = os.path.join(BASE, "reports", "uploads", filename)
    dbc = parse_dbc(p)
    with LOCK:
        STATE["dbc_path"] = p
        STATE["dbc_stats"] = {"messages": dbc.message_count,
                              "signals": dbc.signal_count,
                              "name": filename}
    push_log(f"\n=== DBC导入解析完成: {filename} → "
             f"{dbc.message_count}报文 / {dbc.signal_count}信号 ===")
    return {"messages": dbc.message_count, "signals": dbc.signal_count}


def _latest_case_paths() -> list:
    """当前有效用例来源: 最新一份导入xlsx; 未导入时回退全部cases/*.yaml"""
    yamls = sorted(glob.glob(os.path.join(BASE, "cases", "imported_*.yaml")))
    if yamls:
        return yamls[-1:]
    return sorted(glob.glob(os.path.join(BASE, "cases", "*.yaml")))


# 仪表模块白名单(只保留这些模块, 其余不展示)
INSTRUMENT_MODULES = [
    "IC指示灯及报警灯", "IC报警弹窗", "IC报警音", "IC菜单设置", "IC常显",
    "电源管理", "IC智能驾驶", "IC自检和开机动画", "IC量表", "IC多屏互动",
]


def _instrument_order(module: str) -> int:
    for i, m in enumerate(INSTRUMENT_MODULES):
        if module == m or module.startswith(m):
            return i
    return len(INSTRUMENT_MODULES)


def list_modules() -> list:
    """从最新一份导入的xlsx用例统计仪表模块列表(含各模块功能数, 仅白名单模块)"""
    mods = {}
    funcs = {}
    for path in _latest_case_paths():
        try:
            import yaml
            data = yaml.safe_load(open(path, encoding="utf-8")) or {}
            for c in data.get("cases", []):
                m = c.get("module", "其他/通用")
                if _instrument_order(m) >= len(INSTRUMENT_MODULES):
                    continue
                mods[m] = mods.get(m, 0) + 1
                base = (c.get("name", "") or "").split("--")[0].strip()
                funcs.setdefault(m, set()).add(base)
        except Exception:                         # noqa: BLE001
            pass
    return [{"module": k, "count": v, "funcs": len(funcs.get(k, ()))}
            for k, v in sorted(mods.items(),
                               key=lambda kv: (_instrument_order(kv[0]), -kv[1]))]


def _popup_texts_for_case(c: dict) -> list:
    """从popup_db规则反查该用例步骤触发的弹窗文案(仅展示用)"""
    try:
        from popup_db import POPUP_RULES
    except Exception:                             # noqa: BLE001
        return []
    out = []
    for st in c.get("steps", []):
        msg, sig = st.get("msg"), st.get("signal")
        if not msg or not sig:
            continue
        val = st.get("value")
        rule = POPUP_RULES.get(f"{msg}.{sig}@{val}") if val is not None else None
        if rule is None:
            rule = POPUP_RULES.get(f"{msg}.{sig}")
        if rule and (rule.get("trigger") is None or val is None
                     or rule.get("trigger") == val):
            text = rule.get("text")
            if text and text not in out:
                out.append(text)
    return out


def list_module_detail(module: str) -> dict:
    """某模块下按"指示灯/弹窗功能"分组列出全部用例
    用例名形如 "安全带未系指示灯--IGN", 以 -- 前的名称作为分组名"""
    import yaml as _yaml
    groups = {}
    order = []
    total = 0
    for path in _latest_case_paths():
        try:
            data = _yaml.safe_load(open(path, encoding="utf-8")) or {}
        except Exception:                         # noqa: BLE001
            continue
        for c in data.get("cases", []):
            if c.get("module") != module:
                continue
            name = c.get("name", "")
            base, _, variant = name.partition("--")
            base = base.strip() or name
            variant = variant.strip()
            if base not in groups:
                groups[base] = {"name": base, "cases": []}
                order.append(base)
            stats = c.get("_stats", {})
            sigs = []
            for st in c.get("steps", []):
                s = st.get("signal")
                if s and s not in sigs:
                    sigs.append(s)
            groups[base]["cases"].append({
                "case_id": c.get("case_id", ""),
                "name": name,
                "variant": variant,
                "type": c.get("type", "N"),
                "level": c.get("level", "P0"),
                "steps": len(c.get("steps", [])),
                "auto_ops": stats.get("auto_ops", 0),
                "manual_points": stats.get("manual_points", 0),
                "signals": sigs,
                "popups": _popup_texts_for_case(c),
                "file": os.path.basename(path),
            })
            total += 1
    out = [groups[k] for k in order]
    for g in out:
        g["count"] = len(g["cases"])
    return {"module": module, "total": total, "groups": out}


def _write_selected_cases(picked: list) -> str:
    """把选中的用例写成 cases/selected_<时间>.yaml(清理旧selected), 返回文件名"""
    import yaml as _yaml
    from datetime import datetime
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    sel_path = os.path.join(BASE, "cases", f"selected_{stamp}.yaml")
    with open(sel_path, "w", encoding="utf-8") as f:
        _yaml.safe_dump({"cases": picked}, f, allow_unicode=True, sort_keys=False)
    for old in glob.glob(os.path.join(BASE, "cases", "selected_*.yaml")):
        if os.path.abspath(old) != os.path.abspath(sel_path):
            try:
                os.remove(old)
            except OSError:
                pass
    return os.path.basename(sel_path).replace(".yaml", "")


def start_test_by_modules(selected_modules: list, mode: str,
                          interface: str, channel: str) -> bool:
    """按勾选模块生成临时用例集并启动"""
    import yaml as _yaml
    picked = []
    for path in _latest_case_paths():
        try:
            data = _yaml.safe_load(open(path, encoding="utf-8")) or {}
        except Exception:                         # noqa: BLE001
            continue
        for c in data.get("cases", []):
            if c.get("module") in selected_modules:
                picked.append(c)
    if not picked:
        return False
    note = f"按模块生成用例集: {len(picked)}条 ← 模块: {', '.join(selected_modules)}"
    return start_test("", mode, interface, channel, picked=picked, note=note)


def start_test_by_case_ids(case_ids: list, mode: str,
                           interface: str, channel: str) -> bool:
    """按用例ID(可来自多个指示灯/弹窗分组)生成临时用例集并启动"""
    import yaml as _yaml
    idset = set(case_ids)
    picked = []
    for path in _latest_case_paths():
        try:
            data = _yaml.safe_load(open(path, encoding="utf-8")) or {}
        except Exception:                         # noqa: BLE001
            continue
        for c in data.get("cases", []):
            if c.get("case_id") in idset:
                picked.append(c)
    if not picked:
        return False
    note = (f"按分组生成用例集: {len(picked)}条 ← 用例ID: {', '.join(case_ids[:6])}"
            + (" ..." if len(case_ids) > 6 else ""))
    return start_test("", mode, interface, channel, picked=picked, note=note)


def answer_confirm(ans: str) -> None:
    # 先清提示再写管道: 写可能阻塞(stdin缓冲), 不能持锁做IO
    with LOCK:
        pipe = STATE.get("proc_pipe")
        STATE["confirm_prompt"] = ""
    if pipe is not None:
        try:
            pipe.write((ans + "\n").encode())
            pipe.flush()
            push_log(f"(已提交判定: {ans})")
        except Exception as e:                    # noqa: BLE001
            push_log(f"(判定提交失败: {e})")
    with LOCK:
        STATE["confirm_prompt"] = ""


# ---------------------------------------------------------------- 用例清单

def list_cases() -> list:
    items = []
    for path in sorted(glob.glob(os.path.join(BASE, "cases", "*.yaml"))):
        try:
            import yaml
            data = yaml.safe_load(open(path, encoding="utf-8")) or {}
            for c in data.get("cases", []):
                items.append({
                    "file": os.path.basename(path),
                    "case_id": c.get("case_id", ""),
                    "name": c.get("name", ""),
                    "type": c.get("type", "N"),
                    "level": c.get("level", "P0"),
                    "steps": len(c.get("steps", [])),
                })
        except Exception:                         # noqa: BLE001
            pass
    return items


def list_reports() -> list:
    out = []
    for p in sorted(glob.glob(os.path.join(BASE, "reports", "report_*.json")),
                    reverse=True)[:30]:
        try:
            rep = json.load(open(p, encoding="utf-8"))
            s = rep.get("summary", {})
            meta = rep.get("meta", {})
            out.append({
                "file": os.path.basename(p),
                "time": os.path.basename(p).replace("report_", "").replace(".json", ""),
                "cases": s.get("cases", 0), "passed": s.get("passed", 0),
                "mode": meta.get("ui_mode", ""), "iface": meta.get("interface", ""),
            })
        except Exception:                         # noqa: BLE001
            pass
    return out


# ---------------------------------------------------------------- 测试执行

def run_test(case_filter: str, mode: str, interface: str, channel: str) -> None:
    """后台线程: 拉起main.py子进程, 流式读日志, 解析人工确认提示"""
    cmd = [sys.executable, "-X", "utf8", os.path.join(BASE, "src", "main.py")]
    if case_filter:
        cmd += ["--case", case_filter]
    if interface:
        cmd += ["--interface", interface, "--channel", channel or "0"]
    if mode == "manual":
        # 半自动模式GUI下自动启用用例级确认(通过/重试/停止三按钮)
        cmd += ["--manual", "--case-confirm"]
    elif mode == "ocr":
        cmd += ["--ui", "ocr"]
    # simulator模式不加参数(默认virtual+simulator闭环)

    push_log(f"$ {' '.join(cmd)}")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                stdin=subprocess.PIPE,
                                cwd=BASE, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    except Exception as e:                        # noqa: BLE001
        push_log(f"启动失败: {e}")
        with LOCK:
            STATE["running"] = False
        return
    with LOCK:
        STATE["proc"] = proc
        STATE["proc_pipe"] = proc.stdin

    confirm_re = re.compile(
        r"【人工确认】.*|符合=y / 不符合=n.*|期望结果:.*|请观察实机仪表屏.*")
    result_re = re.compile(r"===== 结果.*|报告:.*")
    expect_re = re.compile(r"★\s+期望: (.+)")
    banner_re = re.compile(r"★ 用例 (\S+) (.+?) — 信号模拟已执行")
    pending_expects: list = []
    for raw in iter(proc.stdout.readline, b""):
        try:
            line = raw.decode("utf-8", errors="replace").rstrip()
        except Exception:                         # noqa: BLE001
            continue
        push_log(line)
        if "符合=y" in line:
            # 上一条【人工确认】行即提示——重找
            with LOCK:
                prompt = ""
                for l in reversed(LOG_LINES[:-1]):
                    if "【人工确认】" in l:
                        prompt = l.split("【人工确认】", 1)[1].strip()
                        break
            set_confirm(prompt or "请判定")
        m_banner = banner_re.search(line)
        if m_banner:
            pending_expects = []
        m_expect = expect_re.search(line)
        if m_expect:
            pending_expects.append(m_expect.group(1))
        if "判定: p=通过" in line:
            # 用例级确认(GUI注入 p/r/s 到子进程stdin)
            m_case = None
            with LOCK:
                for l in reversed(LOG_LINES[:-1]):
                    m2 = banner_re.search(l)
                    if m2:
                        m_case = m2
                        break
            if m_case:
                set_case_confirm(m_case.group(1), m_case.group(2),
                                 "", pending_expects)
        m = result_re.match(line)
        if m:
            with LOCK:
                if line.startswith("====="):
                    STATE["result_line"] = line
                else:
                    STATE["last_report"] = line.replace("报告: ", "").strip()
    proc.wait()
    with LOCK:
        if STATE.get("proc") is proc:             # 防止旧线程清掉新启动的运行状态
            STATE["running"] = False
            STATE["confirm_prompt"] = ""
            STATE["proc"] = None
            STATE["proc_pipe"] = None
    push_log(f"(进程结束, 退出码 {proc.returncode})")


def start_test(case_filter: str, mode: str, interface: str, channel: str,
               picked: list | None = None, note: str = "") -> bool:
    with LOCK:
        if STATE["running"]:
            return False
        STATE["running"] = True
        STATE["case_filter"] = case_filter
        STATE["mode"] = mode
        STATE["result_line"] = ""
        STATE["last_report"] = ""
        STATE["started_at"] = time.strftime("%H:%M:%S")
    if picked is not None:
        try:
            case_filter = _write_selected_cases(picked)
            if note:
                push_log(note)
        except Exception as e:                    # noqa: BLE001
            push_log(f"生成用例集失败: {e}")
            with LOCK:
                STATE["running"] = False
            return False
    threading.Thread(target=run_test,
                     args=(case_filter, mode, interface, channel),
                     daemon=True).start()
    return True


def stop_test() -> None:
    with LOCK:
        proc = STATE.get("proc")
    if proc is not None:
        try:
            proc.kill()
            push_log("(已强制停止)")
            try:
                proc.wait(timeout=5)
            except Exception:                     # noqa: BLE001
                pass
        except Exception:                         # noqa: BLE001
            pass
        # 立即释放运行状态, 保证停止后可马上重新启动
        with LOCK:
            if STATE.get("proc") is proc:
                STATE["running"] = False
                STATE["proc"] = None
                STATE["proc_pipe"] = None
                STATE["confirm_prompt"] = ""
                STATE["confirm_kind"] = ""


# ---------------------------------------------------------------- http

PAGE = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<title>IC_AUTOTEST 自动化测试平台</title>
<style>
 body{font-family:"Microsoft YaHei",sans-serif;margin:0;background:#14161c;color:#e6e8ee}
 header{background:#1b1f2a;padding:14px 24px;font-size:18px;font-weight:bold;
        border-bottom:2px solid #f5a623;display:flex;justify-content:space-between}
 header small{color:#8a8fa3;font-weight:normal;font-size:12px}
 main{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:14px;
      padding:14px 24px;max-width:1280px;margin:0 auto;align-items:start}
 .panel{background:#1b1f2a;border-radius:10px;padding:16px}
 .panel h3{margin:0 0 12px;font-size:14px;color:#f5a623}
 select,input{width:100%;padding:7px;background:#0f1117;color:#e6e8ee;
              border:1px solid #333a4d;border-radius:6px;box-sizing:border-box;font-size:13px}
 .row{display:flex;gap:8px;margin-bottom:10px}
 button{padding:9px 16px;border:0;border-radius:7px;cursor:pointer;font-size:14px;font-weight:bold}
 .btn-run{background:#2ecc71;color:#fff;width:100%}
 .btn-stop{background:#e74c3c;color:#fff;width:100%}
 .btn-c{background:#2b3245;color:#fff;flex:1}
 .btn-c.y{background:#2ecc71}.btn-c.n{background:#e74c3c}.btn-c.s{background:#7f8c9b}
 .btn-c.r{background:#f5a623;color:#14161c}
 button:disabled{opacity:.4;cursor:not-allowed}
 #confirm{background:#2d2416;border:1px solid #f5a623;border-radius:8px;padding:12px;margin-bottom:10px;display:none}
 #confirm .q{font-size:14px;margin-bottom:10px;line-height:1.5}
 #confirm .tag{font-size:11px;color:#f5a623;margin-bottom:6px}
 #log{background:#0d0f14;border-radius:8px;padding:10px;height:56vh;overflow-y:auto;
      font-family:Consolas,monospace;font-size:12px;white-space:pre-wrap;word-break:break-all}
 .ok{color:#2ecc71}.bad{color:#e74c3c}.warn{color:#f5a623}
 table{width:100%;border-collapse:collapse;font-size:12px}
 td,th{padding:4px 6px;border-bottom:1px solid #262c3d;text-align:left}
 th{color:#8a8fa3}tr:hover{background:#20263a}
 .cases{max-height:22vh;overflow-y:auto}
 .badge{display:inline-block;padding:1px 7px;border-radius:8px;font-size:11px;background:#2b3245;margin-left:6px}
 #state{font-size:12px;color:#8a8fa3}
 #impmsg{font-size:12px;line-height:1.6;margin-top:8px;color:#9fd49f;max-height:80px;overflow-y:auto}
 header nav{display:flex;gap:8px;align-items:center}
 .nav-btn{background:#2b3245;color:#e6e8ee;padding:6px 12px;border-radius:7px;font-size:13px;
          font-weight:normal;text-decoration:none;cursor:pointer}
 .nav-btn:hover{background:#f5a623;color:#14161c}
 .modlink{color:#e6e8ee;text-decoration:none;border-bottom:1px dashed #4a5370;cursor:pointer}
 .modlink:hover{color:#f5a623;border-bottom-color:#f5a623}
 #modview{display:none;position:fixed;inset:0;background:#14161c;z-index:100;overflow-y:auto;
          padding:0 24px 30px}
 .mv-head{position:sticky;top:0;background:#14161c;padding:14px 0;display:flex;gap:12px;
          align-items:center;border-bottom:2px solid #f5a623;z-index:2}
 .mv-head .mv-title{flex:1;font-size:16px;font-weight:bold}
 .mv-head input{width:260px}
 .mv-head .btn-run{width:auto}
 .cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(430px,1fr));gap:12px;margin-top:14px}
 .card{background:#1b1f2a;border-radius:10px;padding:12px 14px}
 .card h4{margin:0 0 8px;font-size:14px;color:#f5a623;display:flex;justify-content:space-between;
          align-items:center;gap:8px}
 .card h4 button{padding:3px 10px;font-size:12px}
 .case-row{font-size:12px;padding:4px 0;border-bottom:1px solid #262c3d;display:flex;
           gap:6px;align-items:flex-start}
 .case-row:last-child{border-bottom:0}
 .case-row .cid{color:#e6e8ee}
 .case-row .var{color:#8a8fa3}
 .case-row .meta{color:#8a8fa3;font-size:11px;margin-top:2px;word-break:break-all}
 .case-row button{padding:2px 8px;font-size:11px;background:#2ecc71;color:#fff;flex:none}
 .mv-empty{padding:30px;text-align:center;color:#8a8fa3}
 #logview{display:none;position:fixed;inset:0;background:#14161c;z-index:100;overflow-y:auto;
          padding:0 24px 30px}
 #logview h3{margin:18px 0 10px;font-size:14px;color:#f5a623}
 #logview .cases{max-height:30vh;overflow-y:auto}
 .mlist{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px;margin-top:14px}
 .mlink-card{background:#1b1f2a;border-radius:9px;padding:12px 14px;color:#e6e8ee;text-decoration:none;
             display:flex;justify-content:space-between;align-items:center;font-size:13px;cursor:pointer}
 .mlink-card:hover{background:#2b3245;color:#f5a623}
 .funcnav{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:8px 24px;
          background:#161922;border-bottom:1px solid #262c3d}
 .funcnav .lbl{color:#8a8fa3;font-size:12px;padding:2px 6px}
 .funcnav .nav-btn{padding:4px 10px;font-size:12px}
</style></head><body>
<header>IC_AUTOTEST 自动化测试平台 <span id="state">-</span>
 <nav>
  <a class="nav-btn" href="javascript:void(0)" onclick="openMod('IC指示灯及报警灯')">🔆 指示灯</a>
  <a class="nav-btn" href="javascript:void(0)" onclick="openMod('IC报警弹窗')">🔔 报警弹窗</a>
  <a class="nav-btn" href="javascript:void(0)" onclick="openMod('IC报警音')">🔊 报警音</a>
  <a class="nav-btn" href="javascript:void(0)" onclick="openModList()">📋 全部功能 <span id="nmod"></span></a>
  <a class="nav-btn" href="javascript:void(0)" onclick="openLog()">📜 运行日志</a>
 </nav>
 <small>徐工座舱IC · ZLG CAN · 信号模拟 + 人工判定</small></header>
<div class="funcnav" id="funcnav"><span class="lbl">仪表功能:</span>
 <span class="lbl" id="funcnav-tip">加载中...</span></div>
<main>
 <div class="panel">
  <h3>DBC / xlsx 导入</h3>
  <div class="row"><input type="file" id="dbc" accept=".dbc"></div>
  <div class="row"><button class="btn-c" style="width:100%" onclick="doDbc()">📄 上传DBC(信号比对基准)</button></div>
  <div id="dbcmsg" style="font-size:12px;color:#9fd49f;margin:4px 0 10px">未上传DBC — 导入xlsx后自动做信号交叉验证</div>
  <div class="row"><input type="file" id="xlsx" accept=".xlsx"></div>
  <div class="row"><button class="btn-c r" id="impbtn" style="width:100%" onclick="doImport()">📂 导入xlsx用例</button></div>
  <div id="impmsg">导入后自动解析模块并生成 cases/imported_*.yaml</div>
 </div>
 <div class="panel">
  <h3>运行配置</h3>
  <div class="row"><div style="flex:1">CAN接口
    <select id="iface"><option value="zlg">zlg (USBCANFD-200U)</option>
    <option value="virtual">virtual (无硬件)</option></select></div>
   <div style="width:80px">通道<input id="ch" value="0"></div></div>
  <div class="row"><div style="flex:1">模式
   <select id="mode"><option value="manual">半自动(信号模拟+人工判定)</option>
    <option value="simulator">全自动-模拟闭环</option>
    <option value="ocr">全自动-OCR真机</option></select></div></div>
  <div class="row"><div style="flex:1">用例过滤(文件名/子串, 空=全部)
    <input id="filter" placeholder="如 imported / auto_3_1 / smoke_real"></div></div>
  <div class="row"><button class="btn-run" id="run" onclick="doRun()">▶ 开始测试</button>
   <button class="btn-stop" id="stop" onclick="doStop()">■ 停止</button></div>
  <div id="confirm">
    <div class="tag" id="ctag"></div>
    <div class="q" id="q">?</div>
    <div class="row" id="btns-step"><button class="btn-c y" onclick="doAns('y')">✓ 符合</button>
     <button class="btn-c n" onclick="doAns('n')">✗ 不符合</button>
     <button class="btn-c s" onclick="doAns('s')">→ 跳过</button></div>
    <div class="row" id="btns-case" style="display:none">
     <button class="btn-c y" onclick="doAns('p')">✓ 通过(下一条)</button>
     <button class="btn-c r" onclick="doAns('r')">↻ 重试本条</button>
     <button class="btn-c n" onclick="doAns('s')">■ 停止测试</button></div>
  </div>
 </div>
</main>
<div id="modview">
 <div class="mv-head">
  <button class="btn-c" style="flex:none" onclick="closeMod()">← 返回</button>
  <div class="mv-title" id="mvtitle">-</div>
  <input id="mvsearch" placeholder="搜索指示灯/弹窗名称、信号、文案..." oninput="renderMod()">
  <button class="btn-run" id="mvrunall" onclick="runModAll()">▶ 运行该模块全部</button>
 </div>
 <div id="mvbody"></div>
</div>
<div id="logview">
 <div class="mv-head">
  <button class="btn-c" style="flex:none" onclick="closeLog()">← 返回</button>
  <div class="mv-title">📜 运行日志与历史报告</div>
 </div>
 <h3>实时日志</h3>
 <div id="log">等待启动...</div>
 <h3>历史报告</h3>
 <div class="cases"><table id="reports"><thead><tr>
  <th>时间</th><th>通过</th><th>模式</th><th>接口</th></tr></thead><tbody></tbody></table></div>
</div>
<script>
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
let curMod=null, curModData=null, shownGroups=[];
async function openMod(name){
 curMod=name;
 document.getElementById('modview').style.display='block';
 document.body.style.overflow='hidden';
 document.getElementById('mvsearch').style.display='';
 document.getElementById('mvrunall').style.display='';
 document.getElementById('mvtitle').textContent=name+' 加载中...';
 document.getElementById('mvbody').innerHTML='<div class="mv-empty">加载中...</div>';
 document.getElementById('mvsearch').value='';
 try{
  const j=await(await fetch('/api/module-detail?module='+encodeURIComponent(name))).json();
  if(!j.ok){document.getElementById('mvbody').innerHTML='<div class="mv-empty bad">'+esc(j.error||'加载失败')+'</div>';return;}
  curModData=j; renderMod();
 }catch(e){
  document.getElementById('mvbody').innerHTML='<div class="mv-empty bad">加载失败: '+esc(e)+'</div>';
 }
}
function closeMod(){
 document.getElementById('modview').style.display='none';
 document.body.style.overflow='';
}
async function openModList(){
 curMod=null; curModData=null;
 document.getElementById('modview').style.display='block';
 document.body.style.overflow='hidden';
 document.getElementById('mvsearch').style.display='none';
 document.getElementById('mvrunall').style.display='none';
 document.getElementById('mvtitle').textContent='📋 全部模块 / 仪表功能';
 const el=document.getElementById('mvbody');
 el.innerHTML='<div class="mv-empty">加载中...</div>';
 try{
  const j=await(await fetch('/api/modules')).json();
  if(!j.length){el.innerHTML='<div class="mv-empty">暂无用例, 请先在首页导入xlsx用例</div>';return;}
  el.innerHTML='<div class="mlist">'+j.map(m=>
   `<a class="mlink-card" href="javascript:void(0)" onclick="openMod(this.dataset.mod)" data-mod="${esc(m.module)}">
     <span>${esc(m.module)}</span><span class="badge">${m.funcs||m.count}个功能 / ${m.count}条</span></a>`).join('')+'</div>';
 }catch(e){el.innerHTML='<div class="mv-empty bad">加载失败: '+esc(e)+'</div>';}
}
function openLog(){
 document.getElementById('logview').style.display='block';
 document.body.style.overflow='hidden';
 loadReports();
}
function closeLog(){
 document.getElementById('logview').style.display='none';
 document.body.style.overflow='';
}
function renderMod(){
 if(!curModData) return;
 const j=curModData;
 const kw=(document.getElementById('mvsearch').value||'').trim().toLowerCase();
 shownGroups=j.groups.filter(g=>{
  if(!kw) return true;
  const hay=(g.name+' '+g.cases.map(c=>c.case_id+' '+c.name+' '+c.signals.join(' ')+' '+c.popups.join(' ')).join(' ')).toLowerCase();
  return hay.includes(kw);
 });
 document.getElementById('mvtitle').innerHTML=esc(j.module)+' — <span class="ok">'+shownGroups.length+
  '</span> 个功能 / '+j.total+' 条用例';
 const el=document.getElementById('mvbody');
 if(!shownGroups.length){el.innerHTML='<div class="mv-empty">'+(kw?'无匹配结果':'该模块下暂无用例, 请先导入xlsx')+'</div>';return;}
 el.innerHTML='<div class="cards">'+shownGroups.map((g,gi)=>{
  const rows=g.cases.map(c=>{
   let meta='';
   if(c.signals.length) meta+='<div class="meta">信号: '+esc(c.signals.join(', '))+'</div>';
   if(c.popups.length) meta+='<div class="meta">弹窗: “'+esc(c.popups.join('”、“'))+'”</div>';
   if(c.manual_points) meta+='<div class="meta warn">含 '+c.manual_points+' 个人工验证点</div>';
   return `<div class="case-row">
    <span style="flex:1"><span class="cid">${esc(c.case_id)}</span>
     ${c.variant?'<span class="var">['+esc(c.variant)+']</span>':''}
     <span class="badge">${esc(c.level)}</span><span class="badge">${esc(c.type)}</span>
     <span class="badge">${c.steps}步</span>${meta}</span>
    <button onclick="runCaseIds(['${esc(c.case_id).replace(/'/g,"\\'")}'])">▶</button></div>`;
  }).join('');
  return `<div class="card">
   <h4><span>${esc(g.name)} <span class="badge">${g.count}</span></span>
    <button class="btn-c y" onclick="runGroup(${gi})">▶ 运行</button></h4>${rows}</div>`;
 }).join('')+'</div>';
}
function runGroup(gi){
 const g=shownGroups[gi]; if(!g) return;
 runCaseIds(g.cases.map(c=>c.case_id));
}
function runModAll(){
 if(!curModData||!curModData.groups.length){alert('该模块下无用例');return;}
 runCaseIds(curModData.groups.flatMap(g=>g.cases.map(c=>c.case_id)));
}
async function runCaseIds(ids){
 if(!ids||!ids.length){alert('没有可运行的用例');return;}
 const r=await fetch('/api/run-cases',{method:'POST',body:JSON.stringify({
  case_ids:ids, mode:document.getElementById('mode').value,
  iface:document.getElementById('iface').value,
  ch:document.getElementById('ch').value})});
 const j=await r.json();
 if(!j.ok){alert('启动失败: 可能正在运行中, 请先停止当前测试');return;}
 closeMod();
 document.getElementById('log').innerHTML=''; off=0;
}
let off=0, curCases=[];
async function poll(){
 try{
  const r=await fetch('/api/state?off='+off);
  const j=await r.json();
  document.getElementById('state').textContent =
    (j.running? '● 运行中 '+j.started_at : '○ 空闲') +
    (j.result_line? ' | '+j.result_line : '');
  if(j.log_new.length){
    const el=document.getElementById('log');
    for(const l of j.log_new){
      const cls=/失败|ERROR|❌/.test(l)?'bad':/通过|✅|PASS/.test(l)?'ok':/警告|人工|确认|导入/.test(l)?'warn':'';
      el.innerHTML+=`<div class="${cls}">${l.replace(/</g,'&lt;')}</div>`;
    }
    off+=j.log_new.length; el.scrollTop=el.scrollHeight;
  }
  const c=document.getElementById('confirm');
  c.style.display=j.confirm_prompt?'block':'none';
  if(j.confirm_prompt)document.getElementById('q').textContent=j.confirm_prompt;
  const isCase=j.confirm_kind==='case';
  document.getElementById('ctag').textContent=isCase?'【用例级判定】':'【步骤级判定】';
  document.getElementById('btns-step').style.display=isCase?'none':'flex';
  document.getElementById('btns-case').style.display=isCase?'flex':'none';
  document.getElementById('run').disabled=j.running;
  document.getElementById('stop').disabled=!j.running;
 }catch(e){}
}
async function loadReports(){
 try{
  const jr=await(await fetch('/api/reports')).json();
  document.querySelector('#reports tbody').innerHTML=jr.map(r=>{
   const md=r.file.replace('.json','.html');
   return `<tr onclick="window.open('/reports/${md}')">
    <td>${r.time.slice(9)}</td><td>${r.passed}/${r.cases}</td>
    <td>${r.mode}</td><td>${r.iface}</td></tr>`}).join('');
 }catch(e){}
}
function pick(f){document.getElementById('filter').value=f.replace('.yaml','');}
function doRun(){
 fetch('/api/run',{method:'POST',body:JSON.stringify({
  filter:document.getElementById('filter').value,
  mode:document.getElementById('mode').value,
  iface:document.getElementById('iface').value,
  ch:document.getElementById('ch').value})});
 document.getElementById('log').innerHTML='';
 off=0;
}
function doStop(){fetch('/api/stop',{method:'POST'});}
function doAns(a){fetch('/api/answer',{method:'POST',body:JSON.stringify({ans:a})});}
async function doDbc(){
 const f=document.getElementById('dbc').files[0];
 if(!f){alert('请先选择DBC文件');return;}
 const msg=document.getElementById('dbcmsg');
 msg.textContent='解析中...';
 const fd=new FormData(); fd.append('file',f);
 try{
  const r=await fetch('/api/import-dbc',{method:'POST',body:fd});
  const j=await r.json();
  msg.textContent = j.ok ?
   `✅ DBC解析成功: ${j.messages}报文 / ${j.signals}信号 — 导入xlsx时自动做信号比对` :
   '❌ '+j.error;
 }catch(e){msg.textContent='❌ '+e;}
}
async function doImport(){
 const f=document.getElementById('xlsx').files[0];
 if(!f){alert('请先选择xlsx文件');return;}
 const msg=document.getElementById('impmsg');
 msg.textContent='导入中... 大文件约需10-30秒, 请勿重复点击或关闭页面';
 const btn=document.getElementById('impbtn');
 if(btn) btn.disabled=true;
 const fd=new FormData(); fd.append('file',f);
 try{
  const r=await fetch('/api/import',{method:'POST',body:fd});
  const j=await r.json();
  if(j.ok){
   let v='';
   if(j.dbc_verify) v=`<br>DBC比对: <span class="ok">OK ${j.dbc_verify.ok}</span> /`+
    ` <span class="warn">WARN ${j.dbc_verify.warn}</span> /`+
    ` <span class="bad">FAIL ${j.dbc_verify.fail}</span>`;
   const mods=await(await fetch('/api/modules')).json();
   const modList=mods.slice(0,6).map(m=>`${m.module}(${m.count})`).join('、');
   msg.innerHTML=`✅ 导入${j.imported}条 (跳过${j.skipped.length}) |`+
    ` 自动操作<b>${j.total_auto_ops}</b>${v}<br>`+
    ` 已解析<b>${mods.length}</b>个模块: ${modList} ...→ 点击顶部"指示灯/报警弹窗/全部模块"查看并运行`;
   document.getElementById('filter').value='imported';
   loadReports(); loadModules();
  }else{
   msg.innerHTML='❌ '+j.error;
  }
 }catch(e){
  msg.innerHTML='❌ 导入请求失败: '+e+
   '<br>若提示Failed to fetch: GUI服务可能已停止, 请重新运行 <b>python src/gui_server.py</b> 并刷新页面';
 }finally{
  if(btn) btn.disabled=false;
 }
}
let modSig='';
async function loadModules(){
 try{
  const j=await(await fetch('/api/modules')).json();
  const el=document.getElementById('nmod');
  if(el) el.textContent=j.length?('('+j.length+')'):'';
  const fn=document.getElementById('funcnav');
  if(!fn) return;
  const sig=j.map(m=>m.module+':'+m.count+':'+m.funcs).join('|');
  if(sig===modSig) return;
  modSig=sig;
  if(!j.length){fn.innerHTML='<span class="lbl">仪表功能: 暂无用例, 请先在首页导入xlsx用例</span>';return;}
  fn.innerHTML='<span class="lbl">仪表功能:</span>'+j.map(m=>
   `<a class="nav-btn" href="javascript:void(0)" title="${esc(m.module)} — ${m.funcs}个功能 / ${m.count}条用例"
      onclick="openMod(this.dataset.mod)" data-mod="${esc(m.module)}">${esc(m.module)} <span style="color:#8a8fa3">(${m.funcs})</span></a>`).join('');
 }catch(e){}
}
setInterval(poll,1000);setInterval(loadReports,15000);
setInterval(loadModules,10000);poll();loadReports();loadModules();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):            # 静默http访问日志
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/api/state"):
            t_wait = time.time()
            acquired = LOCK.acquire(timeout=5)
            t_lock = time.time() - t_wait
            if not acquired:
                self._json({"error": "LOCK_TIMEOUT", "wait_s": round(t_lock, 1)})
                return
            try:
                off = int(self.path.split("off=")[-1]) if "off=" in self.path else 0
                new_lines = LOG_LINES[off:]
                body = {**{k: STATE[k] for k in
                           ("running", "confirm_prompt", "confirm_kind",
                            "result_line", "started_at", "last_report",
                            "last_import")},
                        "log_new": new_lines}
            finally:
                LOCK.release()
            self._json(body)
        elif self.path.startswith("/api/cases"):
            self._json(list_cases())
        elif self.path.startswith("/api/reports"):
            self._json(list_reports())
        elif self.path.startswith("/api/modules"):
            self._json(list_modules())
        elif self.path.startswith("/api/module-detail"):
            from urllib.parse import parse_qs, urlsplit
            q = parse_qs(urlsplit(self.path).query)
            module = (q.get("module") or [""])[0]
            if not module:
                self._json({"ok": False, "error": "缺少module参数"})
            else:
                self._json({"ok": True, **list_module_detail(module)})
        elif self.path.startswith("/api/dbc"):
            with LOCK:
                st = STATE.get("dbc_stats") or {}
            self._json(st)
        elif self.path.startswith("/reports/"):
            name = os.path.basename(self.path.split("?")[0])
            p = os.path.join(BASE, "reports", name)
            if os.path.isfile(p) and name.startswith("report_"):
                b = open(p, "rb").read()
                ctype = ("text/html" if name.endswith((".html", ".md"))
                         else "application/json")
                self.send_response(200)
                self.send_header("Content-Type",
                                 ctype + "; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            else:
                self.send_error(404)
        else:
            b = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    def do_POST(self):
        path_only = self.path.split("?")[0]
        if path_only == "/api/import-dbc":
            try:
                fname, payload = self._read_upload()
                if not fname.lower().endswith(".dbc"):
                    self._json({"ok": False, "error": "仅支持.dbc"})
                    return
                r = upload_dbc_file(fname)
                self._json({"ok": True, **r})
            except Exception as e:                    # noqa: BLE001
                self._json({"ok": False, "error": str(e)})
            return
        if path_only == "/api/import":
            # xlsx上传: multipart/form-data 或裸二进制(?name=)
            try:
                fname, _payload = self._read_upload()
                if not fname.lower().endswith(".xlsx"):
                    self._json({"ok": False, "error": "仅支持.xlsx"})
                    return
                r = import_xlsx_file(fname)
                self._json({"ok": True, **{k: v for k, v in r.items()
                                           if k != "cases"},
                            "cases": r["cases"][:50]})
            except Exception as e:                    # noqa: BLE001
                self._json({"ok": False, "error": str(e)})
            return
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/run":
            ok = start_test(body.get("filter", ""), body.get("mode", "manual"),
                            body.get("iface", "zlg"), body.get("ch", "0"))
            self._json({"ok": ok})
        elif self.path == "/api/stop":
            stop_test()
            self._json({"ok": True})
        elif self.path == "/api/answer":
            if STATE.get("confirm_kind") == "case":
                answer_case_confirm(str(body.get("ans", "p")))
            else:
                answer_confirm(str(body.get("ans", "n")))
            self._json({"ok": True})
        elif self.path == "/api/run-modules":
            ok = start_test_by_modules(body.get("modules", []),
                                       body.get("mode", "manual"),
                                       body.get("iface", "zlg"),
                                       body.get("ch", "0"))
            self._json({"ok": ok})
        elif self.path == "/api/run-cases":
            ok = start_test_by_case_ids(body.get("case_ids", []),
                                        body.get("mode", "manual"),
                                        body.get("iface", "zlg"),
                                        body.get("ch", "0"))
            self._json({"ok": ok})

    def _read_upload(self):
        """读取上传的裸二进制或multipart → (文件名, payload bytes)"""
        ctype = self.headers.get("Content-Type", "")
        cl = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(cl)
        if "multipart/form-data" in ctype:
            m = re.search(rb'filename="([^"]+)"', raw)
            fname = m.group(1).decode(errors="replace") if m else "upload.bin"
            bstart = raw.find(b"\r\n\r\n")
            payload = raw[bstart+4:]
            payload = payload[:payload.rfind(b"\r\n--")] if b"\r\n--" in payload else payload
        else:
            m = re.search(r"name=([^&]+)", self.path)
            from urllib.parse import unquote
            fname = unquote(m.group(1)) if m else "upload.bin"
            payload = raw
        fname = os.path.basename(fname)
        updir = os.path.join(BASE, "reports", "uploads")
        os.makedirs(updir, exist_ok=True)
        dst = os.path.join(updir, fname)
        with open(dst, "wb") as f:
            f.write(payload)
        return fname, payload


def main() -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print("=" * 52)
    print(f"  IC_AUTOTEST 自动化测试 GUI 已启动")
    print(f"  浏览器打开: {url}")
    print(f"  停止: Ctrl+C")
    print("=" * 52)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nGUI已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())

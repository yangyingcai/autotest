# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - Web GUI 服务
==================================
零依赖(标准库http.server)的本地控制界面, 支持多项目档案与多人共享台架:

    python src/gui_server.py [--host 0.0.0.0] [--port 8600] [--data-dir D]
                             [--project ID] [--admin-token T] [--no-browser]

配置优先级: CLI > 环境变量(IC_AUTOTEST_HOST/PORT/DATA_DIR/PROJECT/ADMIN_TOKEN)
            > <data_root>/config/server.yaml > 仓库 config/server.yaml

模块划分:
  project_profile.py  项目档案(多项目: DBC/矩阵/别名/弹窗规则/用例/报告)
  case_store.py       用例索引内存缓存(接口热调用 <50ms)
  run_manager.py      运行归属/排队/日志序号/优雅停止
  xlsx_importer.py    灵活转换(阈值换算/预检报告/归档)
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import runtime as rt                                             # noqa: E402
import project_profile as pp                                     # noqa: E402
from case_store import ProjectStore                              # noqa: E402
from conversion import ConversionContext                         # noqa: E402
from can_session import CanSession                               # noqa: E402
from run_manager import RunManager, RunRequest                   # noqa: E402
from signal_overrides import OverridesStore, normalize_value    # noqa: E402
from xlsx_importer import import_xlsx                            # noqa: E402

BASE = rt.CODE_ROOT
WEB_DIR = rt.resource_path("src", "web")
log = logging.getLogger("ic_popup.gui")

APP: "AppState" = None


# ---------------------------------------------------------------- app state

class AppState:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.data_root = cfg["data_root"]
        self.lock = threading.RLock()
        self.pinned_project = cfg.get("project") or ""
        self.runs = RunManager(rt.CODE_ROOT, self.data_root,
                               queue_enabled=cfg["queue"]["enabled"],
                               queue_max=cfg["queue"]["max_len"])
        self.can = CanSession(self.data_root)
        self.ign_lock = threading.RLock()
        self.ign_ctl = None                       # 服务端持有的IGN继电器控制器(串口保持打开)
        self.ign_sig = ""
        self.stop_event = threading.Event()       # 设置后服务优雅退出(Ctrl+C / --stop / /api/shutdown)
        self.runs.on_before_run = self._before_run
        self.runs.on_run_idle = self._on_run_idle
        self.can.on_connected = self.runs.clear_can_error
        try:
            import zlg_interface
            # 打开失败时探测其它ZLG设备序号: 别处有可用设备则停止盲目重连并提示切换
            self.runs.zlg_alt_hint = zlg_interface.alt_device_hint
            self.can.device_hint_fn = zlg_interface.alt_device_hint
        except Exception:                         # noqa: BLE001
            pass
        self.profile = None
        self.store = None
        self.last_precheck: dict = {}
        # 面板设计运行态(图形面板运行模式)
        from panel_runtime import PanelRuntime
        self.panel_rt = PanelRuntime()
        self.load_project(self.pinned_project or None)

    def _before_run(self):
        """测试子进程启动前: 释放服务端持有的 CAN 连接 与 IGN 继电器串口"""
        try:
            self.panel_rt.pause()                 # 测试占用设备: 暂停面板运行态
        except Exception:                         # noqa: BLE001
            pass
        try:
            self.can.release_for_run()
        except Exception:                         # noqa: BLE001
            pass
        self.ign_release()

    def _on_run_idle(self):
        """测试结束且无排队: 恢复面板运行态 + 自动重连CAN(若之前已连接)"""
        try:
            self.panel_rt.resume()
        except Exception:                         # noqa: BLE001
            pass
        try:
            self.can.reconnect_after_run()
        except Exception:                         # noqa: BLE001
            pass

    def ign_release(self) -> None:
        """关闭服务端持有的 IGN 继电器串口"""
        with self.ign_lock:
            ctl = self.ign_ctl
            self.ign_ctl = None
            self.ign_sig = ""
        if ctl is not None:
            try:
                ctl.close()
            except Exception:                     # noqa: BLE001
                pass

    def ign_ensure(self, cfg: dict):
        """取服务端持有的 IGN 继电器控制器(没有/参数变了就新建)。
        串口保持打开: 关闭串口(DTR/RTS 变化)可能复位继电器板, 导致刚吸合的继电器释放。"""
        from ign_power import create_ign_controller
        rc = (cfg.get("ign", {}) or {}).get("relay", {}) or {}
        sig = json.dumps({k: rc.get(k) for k in
                          ("port", "baudrate", "protocol",
                           "on_is_closed")}, sort_keys=True, ensure_ascii=False)
        with self.ign_lock:
            if self.ign_ctl is not None and self.ign_sig == sig:
                return self.ign_ctl
            if self.ign_ctl is not None:
                try:
                    self.ign_ctl.close()
                except Exception:                 # noqa: BLE001
                    pass
                self.ign_ctl = None
            ctl = create_ign_controller(cfg)
            if ctl is None:
                raise RuntimeError("IGN 未启用(ign.enabled=false)")
            self.ign_ctl = ctl
            self.ign_sig = sig
            return ctl

    def load_project(self, project_id=None):
        prof = pp.load_project(project_id or None, self.data_root, refresh=True)
        store = ProjectStore(prof, OverridesStore(prof.overrides_path))
        with self.lock:
            self.profile = prof
            self.store = store
        # 启动时按项目保留策略清理一次旧报告
        try:
            ret = prof.retention
            if ret["keep_last"] or ret["max_total_mb"]:
                rt.prune_reports(prof.reports_dir, ret["keep_last"],
                                 ret["max_total_mb"])
        except Exception as e:                    # noqa: BLE001
            log.warning("报告清理失败(忽略): %s", e)
        return prof

    def current(self):
        with self.lock:
            return self.profile, self.store

    def switch_project(self, project_id: str):
        with self.lock:
            if self.pinned_project:
                return False, "PROJECT_PINNED", "该实例已固定项目(--project), 不可切换"
            if self.runs.busy():
                return False, "BUSY", "运行/排队中不可切换项目"
            try:
                pp.set_active_project(self.data_root, project_id)
            except Exception as e:                # noqa: BLE001
                return False, "NOT_FOUND", str(e)
            # 切换项目: 先结束面板运行态(停发/释放租约), 避免旧项目面板继续写CAN
            try:
                self.panel_rt.stop(self)
            except Exception:                     # noqa: BLE001
                pass
            prof = self.load_project(project_id)
        self.runs.log.push(f"(已切换当前项目: {prof.name})")
        return True, "", ""

    def create_project(self, project_id: str, name: str):
        with self.lock:
            if self.pinned_project:
                return False, "PROJECT_PINNED", "该实例已固定项目(--project), 不可新建"
            if self.runs.busy():
                return False, "BUSY", "运行/排队中不可新建项目"
            try:
                prof = pp.create_project(self.data_root, project_id, name)
            except Exception as e:                # noqa: BLE001
                return False, "BAD_REQUEST", str(e)
        return True, "", prof


# ---------------------------------------------------------------- helpers

_REPORTS_CACHE = {"sig": None, "data": []}


def list_reports(reports_dir: str) -> list:
    try:
        names = sorted(os.listdir(reports_dir), reverse=True)
    except OSError:
        return []
    jsons = [n for n in names if n.startswith("report_") and n.endswith(".json")][:30]
    sig = (reports_dir, tuple(
        (n, (os.stat(os.path.join(reports_dir, n)).st_mtime_ns
             if os.path.isfile(os.path.join(reports_dir, n)) else 0))
        for n in jsons))
    if _REPORTS_CACHE["sig"] == sig:
        return _REPORTS_CACHE["data"]
    out = []
    for n in jsons:
        try:
            with open(os.path.join(reports_dir, n), encoding="utf-8") as f:
                rep = json.load(f)
            s = rep.get("summary", {})
            meta = rep.get("meta", {})
            stamp = n.replace("report_", "").replace(".json", "")
            xlsx = f"report_{stamp}_cases.xlsx"
            out.append({
                "file": n,
                "time": stamp,
                "cases": s.get("cases", 0), "passed": s.get("passed", 0),
                "mode": meta.get("ui_mode", ""), "iface": meta.get("interface", ""),
                "xlsx": xlsx if os.path.isfile(os.path.join(reports_dir, xlsx)) else "",
            })
        except Exception:                         # noqa: BLE001
            pass
    _REPORTS_CACHE["sig"] = sig
    _REPORTS_CACHE["data"] = out
    return out


def _latest_precheck(prof) -> dict:
    pc = APP.last_precheck.get(prof.id)
    if pc:
        return pc
    try:
        import glob
        files = sorted(glob.glob(os.path.join(prof.precheck_dir, "precheck_*.json")))
        if files:
            return json.load(open(files[-1], encoding="utf-8"))
    except Exception:                             # noqa: BLE001
        pass
    return {}


# ---------------------------------------------------------------- IGN 继电器配置

def _ign_cfg_path() -> str:
    """IGN 配置所在文件: 数据目录的 config/can_config.yaml(可写)"""
    return os.path.join(APP.data_root, "config", "can_config.yaml")


def _load_ign_yaml() -> dict:
    """读取 can_config.yaml 全文(数据目录没有则回退到内置资源)"""
    import yaml
    p = _ign_cfg_path()
    if not os.path.isfile(p):
        p = rt.resource_path("config", "can_config.yaml")
    try:
        with open(p, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:                             # noqa: BLE001
        return {}


def _ign_body_to_cfg(body: dict) -> dict:
    """把前端提交的 IGN 参数(port/baudrate/channel/指令等)合并进完整配置"""
    cfg = _load_ign_yaml()
    ign = cfg.setdefault("ign", {})
    if body.get("enabled") is not None:
        ign["enabled"] = bool(body.get("enabled"))
    if body.get("type"):
        ign["type"] = str(body.get("type"))
    rc = ign.setdefault("relay", {})
    if body.get("port"):
        rc["port"] = str(body.get("port"))
    if body.get("baudrate") not in (None, ""):
        rc["baudrate"] = int(body.get("baudrate"))
    if body.get("protocol"):
        rc["protocol"] = str(body.get("protocol"))
    if body.get("channel") not in (None, ""):
        rc["channel"] = int(body.get("channel"))
    if body.get("on_is_closed") is not None:
        rc["on_is_closed"] = bool(body.get("on_is_closed"))
    asc = rc.setdefault("ascii", {})
    for k in ("on_cmd", "off_cmd"):
        if k in body:
            asc[k] = str(body.get(k) or "")
    if body.get("expect_reply") is not None:
        asc["expect_reply"] = bool(body.get("expect_reply"))
    chs = body.get("ch_cmds")
    if isinstance(chs, dict):                     # 各通道指令: {"1": {on_cmd,off_cmd}, "2": {...}}
        cur = dict(asc.get("channels") or {})
        for ch, v in chs.items():
            if isinstance(v, dict):
                cur[str(ch)] = {"on_cmd": str(v.get("on_cmd", "") or ""),
                                "off_cmd": str(v.get("off_cmd", "") or "")}
        asc["channels"] = cur
    return cfg


def _save_ign_to_yaml(ign: dict) -> None:
    """把 ign 段写回 can_config.yaml: 只替换顶层 ign: 块, 保留其余内容/注释"""
    import yaml
    p = _ign_cfg_path()
    if not os.path.isfile(p):                     # 数据目录还没有配置文件 → 先拷内置的
        os.makedirs(os.path.dirname(p), exist_ok=True)
        try:
            with open(rt.resource_path("config", "can_config.yaml"), "rb") as f:
                with open(p, "wb") as g:
                    g.write(f.read())
        except Exception:                         # noqa: BLE001
            pass
    text = ""
    if os.path.isfile(p):
        try:
            text = open(p, encoding="utf-8").read()
        except Exception:                         # noqa: BLE001
            text = ""
    block = yaml.safe_dump({"ign": ign}, allow_unicode=True, sort_keys=False)
    lines = text.splitlines(keepends=True)
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("ign:"):
            start = i
            break
    if start is None:
        new_text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + block
    else:
        end = len(lines)
        for j in range(start + 1, len(lines)):
            ln = lines[j]
            if ln and not ln[0].isspace() and not ln.startswith("#") and ":" in ln:
                end = j
                break
        new_text = "".join(lines[:start]) + block + "".join(lines[end:])
    rt.atomic_write_text(p, new_text)


_STATIC_CACHE: dict = {}


def _read_static(name: str):
    p = os.path.join(WEB_DIR, name)
    try:
        st = os.stat(p)
    except OSError:
        return None, ""
    key = (p, st.st_mtime_ns, st.st_size)
    hit = _STATIC_CACHE.get(p)
    if hit and hit[0] == key:
        return hit[1], hit[2]
    with open(p, "rb") as f:
        data = f.read()
    ctype = {".html": "text/html; charset=utf-8",
             ".js": "application/javascript; charset=utf-8",
             ".css": "text/css; charset=utf-8"}.get(os.path.splitext(name)[1],
                                                   "application/octet-stream")
    _STATIC_CACHE[p] = (key, data, ctype)
    return data, ctype


# ---------------------------------------------------------------- handler

class Handler(BaseHTTPRequestHandler):
    server_version = "IC_AUTOTEST/2.0"

    def log_message(self, fmt, *args):            # 静默http访问日志
        pass

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, X-Client-Id, X-Client-Name, X-Admin-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- request helpers ----
    def _client_id(self) -> str:
        v = (self.headers.get("X-Client-Id") or "").strip()
        return v[:80] or "anon"

    def _client_label(self) -> str:
        v = unquote(self.headers.get("X-Client-Name") or "").strip()
        return (v or "访客")[:40]

    def _is_admin(self) -> bool:
        tok = APP.cfg.get("admin_token") or ""
        return bool(tok) and (self.headers.get("X-Admin-Token") or "") == tok

    def _json(self, obj, code: int = 200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        except (ConnectionAbortedError, ConnectionResetError,
                BrokenPipeError, ConnectionError):
            # 浏览器刷新/关闭页面: 连接已断, 静默忽略(不再抛到 socketserver 打堆栈)
            pass

    def _err(self, code: int, err_code: str, msg: str, **extra):
        self._json({"ok": False, "code": err_code, "error": msg, **extra}, code)

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:                         # noqa: BLE001
            return {}

    def _read_upload(self):
        """读取上传(multipart 或裸二进制) → (文件名, payload bytes)
        有大小上限; 文件名做清洗"""
        max_mb = float(APP.cfg.get("upload_max_mb", 50) or 50)
        max_bytes = int(max_mb * 1024 * 1024)
        try:
            cl = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            cl = 0
        if cl > max_bytes:
            raise ValueError(f"文件过大({cl / 1048576:.1f}MB > {max_mb:g}MB上限)")
        raw = self.rfile.read(cl) if cl > 0 else b""
        ctype = self.headers.get("Content-Type", "")
        fname, payload = "", raw
        if "multipart/form-data" in ctype:
            m_b = re.search(r'boundary=("?)([^";]+)\1', ctype)
            if not m_b:
                raise ValueError("multipart 缺少 boundary")
            delim = b"--" + m_b.group(2).encode()
            for part in raw.split(delim)[1:]:
                if part.startswith(b"--"):
                    break
                part = part.lstrip(b"\r\n")
                if b"\r\n\r\n" not in part:
                    continue
                head, body = part.split(b"\r\n\r\n", 1)
                m_f = re.search(rb'filename="([^"]*)"', head)
                if not m_f:
                    continue
                fname = m_f.group(1).decode("utf-8", errors="replace")
                if body.endswith(b"\r\n"):
                    body = body[:-2]
                payload = body
                break
            if not fname:
                raise ValueError("上传内容缺少文件")
        else:
            q = parse_qs(urlsplit(self.path).query)
            fname = (q.get("name") or [""])[0] or self.headers.get("X-Filename", "")
        fname = rt.sanitize_upload_name(fname)
        return fname, payload

    # ---- GET ----
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/ping":
            self._json({"ok": True, "pid": os.getpid(),
                        "project": APP.profile.id if APP and APP.profile else ""})
            return
        if path == "/api/shutdown":
            # 本机调用即可(停止测试/CAN设备并优雅退出服务)
            self._json({"ok": True, "stopping": True})
            ev = getattr(APP, "stop_event", None)
            if ev is not None:
                ev.set()
            return
        prof, store = APP.current()
        if path == "/":
            data, ctype = _read_static("index.html")
            if data is None:
                self._err(500, "NO_UI", "缺少 src/web/index.html")
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path in ("/app.js", "/app.css", "/panel.js", "/panel.css"):
            data, ctype = _read_static(path.lstrip("/"))
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        # ---- 面板设计: 读取类 API ----
        if path == "/api/panel/list":
            import panel_store as ps
            self._json({"ok": True, "panels": ps.list_panels(prof)})
            return
        if path == "/api/panel/get":
            import panel_store as ps
            q = parse_qs(urlsplit(self.path).query)
            pid = (q.get("id") or [""])[0]
            try:
                doc = ps.load_panel(prof, pid)
            except FileNotFoundError:
                self._err(404, "NOT_FOUND", f"面板不存在: {pid}")
                return
            except ValueError as e:
                self._err(400, "BAD_PANEL", str(e))
                return
            self._json({"ok": True, "panel": doc})
            return
        if path == "/api/panel/catalog":
            import signal_catalog as sc
            cat = sc.catalog(prof)
            q = parse_qs(urlsplit(self.path).query)
            kw = (q.get("q") or [""])[0].strip().lower()
            msgs = cat.get("messages", [])
            if kw:
                msgs = [m for m in msgs if kw in m["msg"].lower()
                        or any(kw in s["name"].lower() for s in m["signals"])]
            self._json({"ok": True, "messages": msgs,
                        "signal_index": cat.get("signal_index", {}),
                        "source": cat.get("source", ""),
                        "dbc_name": cat.get("dbc_name", ""),
                        "project_id": cat.get("project_id", prof.id),
                        "project_name": cat.get("project_name", prof.name),
                        "total": len(cat.get("messages", []))})
            return
        if path == "/api/panel/fs":
            # 本机目录浏览(供「另存为」选保存路径): 无 path → 返回磁盘列表;
            # path=目录 → 返回子目录列表 + 上级目录。
            self._handle_panel_fs(prof)
            return
        if path == "/api/panel/run/state":
            q = parse_qs(urlsplit(self.path).query)
            try:
                since = int((q.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            try:
                APP.panel_rt.poll_rx(APP, prof)
            except Exception:                     # noqa: BLE001
                pass
            st = APP.panel_rt.state(APP, prof, since)
            st["is_owner"] = APP.panel_rt.is_owner(self._client_id(), self._is_admin())
            st["busy"] = APP.runs.busy()
            self._json(st)
            return
        if path.startswith("/api/panel/asset/"):
            import panel_store as ps
            name = unquote(path[len("/api/panel/asset/"):])
            p = ps.asset_path(prof, name)
            if not p:
                self.send_error(404)
                return
            with open(p, "rb") as f:
                b = f.read()
            ext = os.path.splitext(name)[1].lower()
            ctype = {".png": "image/png", ".jpg": "image/jpeg",
                     ".jpeg": "image/jpeg", ".gif": "image/gif",
                     ".svg": "image/svg+xml", ".webp": "image/webp"}.get(
                ext, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if path == "/api/state":
            q = parse_qs(urlsplit(self.path).query)
            try:
                off = int((q.get("off") or ["0"])[0])
            except ValueError:
                off = 0
            body = APP.runs.snapshot(self._client_id(), off)
            body["project"] = prof.to_dict()
            body["projects"] = pp.list_projects(APP.data_root)
            body["pinned"] = bool(APP.pinned_project)
            body["admin"] = self._is_admin()
            body["can"] = APP.can.status()
            _ic = APP.ign_ctl
            body["ign"] = {"connected": _ic is not None,
                           "port": getattr(_ic, "port", "") if _ic is not None else ""}
            self._json(body)
            return
        if path == "/api/projects":
            self._json({"projects": pp.list_projects(APP.data_root),
                        "active": prof.id, "pinned": bool(APP.pinned_project)})
            return
        if path == "/api/cases":
            self._json(store.cases())
            return
        if path == "/api/modules":
            self._json(store.modules())
            return
        if path == "/api/module-detail":
            q = parse_qs(urlsplit(self.path).query)
            module = (q.get("module") or [""])[0]
            if not module:
                self._json({"ok": False, "error": "缺少module参数"})
            else:
                detail = dict(store.module_detail(module))
                # 用例最近一次运行结果(通过P/失败F) → 模块视图卡片边框上色
                detail["case_verdicts"] = self._case_verdicts(prof)
                self._json({"ok": True, **detail})
            return
        if path == "/api/ign/ports":
            from ign_power import list_serial_ports
            self._json({"ok": True, "ports": list_serial_ports()})
            return
        if path == "/api/ign/status":
            cfg = _load_ign_yaml()
            ctl = APP.ign_ctl
            self._json({"ok": True, "ign": cfg.get("ign", {}) or {},
                        "busy": APP.runs.busy(),
                        "connected": ctl is not None,
                        "port": getattr(ctl, "port", "") if ctl is not None else ""})
            return
        if path == "/api/reports":
            self._json(list_reports(prof.reports_dir))
            return
        if path == "/api/dbc":
            self._json({"dbc": prof.sources.get("dbc", ""),
                        "dbc_info": prof.raw.get("dbc_info") or {},
                        "matrix_info": prof.raw.get("matrix_info") or {}})
            return
        if path == "/api/import-precheck":
            self._json({"ok": True, "precheck": _latest_precheck(prof)})
            return
        if path == "/api/uds":
            self._json(self._uds_state(prof))
            return
        if path == "/api/uds/export":
            import uds_config
            cfg = uds_config.load_config(prof)
            body = uds_config.export_zuds_text(cfg).encode("utf-8")
            fname = "徐工UDS配置字.zuds"
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header(
                "Content-Disposition",
                "attachment; filename=\"uds_words.zuds\"; "
                "filename*=UTF-8''" + quote(fname))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/reports/"):
            name = os.path.basename(path)
            p = os.path.join(prof.reports_dir, name)
            if os.path.isfile(p) and name.startswith("report_"):
                with open(p, "rb") as f:
                    b = f.read()
                if name.endswith(".xlsx"):
                    ctype = ("application/vnd.openxmlformats-officedocument"
                             ".spreadsheetml.sheet")
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Disposition",
                                     f'attachment; filename="{name}"')
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)
                    return
                ctype = ("text/html" if name.endswith((".html", ".md"))
                         else "application/json")
                self.send_response(200)
                self.send_header("Content-Type", ctype + "; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            else:
                self.send_error(404)
            return
        self.send_error(404)

    # ---- POST ----
    def do_POST(self):
        """全局异常兜底: 任何 POST handler 抛异常都返回 JSON 错误(而不是断开连接
        导致前端 fetch 报 'TypeError: Failed to fetch')"""
        try:
            self._do_POST_impl()
        except (ConnectionAbortedError, ConnectionResetError,
                BrokenPipeError, ConnectionError):
            return                                # 浏览器刷新/关闭导致的中断: 正常
        except Exception as e:                    # noqa: BLE001
            log.exception("POST %s 处理异常: %s", self.path, e)
            try:
                self._json({"ok": False, "code": "SERVER_ERROR",
                            "error": f"服务端异常: {e}"}, 500)
            except Exception:                     # noqa: BLE001
                pass

    def _do_POST_impl(self):
        path = urlsplit(self.path).path
        prof, store = APP.current()
        cid = self._client_id()
        admin = self._is_admin()
        try:
            if path == "/api/import":
                self._handle_import(prof, store)
                return
            if path == "/api/import-dbc":
                self._handle_import_dbc(prof, store)
                return
            if path == "/api/import-matrix":
                self._handle_import_matrix(prof, store)
                return
            if path in ("/api/uds/survey", "/api/uds/import"):
                self._handle_uds_upload(path, prof, store)
                return
            if path in ("/api/panel/asset", "/api/panel/import"):
                self._handle_panel_upload(path, prof)
                return
        except ValueError as e:
            self._err(400, "BAD_UPLOAD", str(e))
            return
        except Exception as e:                    # noqa: BLE001
            self._err(500, "ERROR", str(e))
            return

        body = self._read_json()
        if path in ("/api/run", "/api/run-modules", "/api/run-cases"):
            self._handle_run(path, body, prof, store)
        elif path == "/api/stop":
            res = APP.runs.stop(cid, admin)
            if res.get("ok") and not APP.runs.running:
                APP.can.disconnect()              # 空闲停止 = 断开CAN设备
            self._json(res, 200 if res.get("ok") else 409)
        elif path == "/api/can/connect":
            if APP.runs.busy():
                self._err(409, "BUSY", "测试运行中，CAN设备正被测试进程占用，请等待测试结束")
                return
            try:
                res = APP.can.connect(
                    str(body.get("iface", "zlg") or "zlg"),
                    str(body.get("ch", "0") or "0"),
                    str(body.get("bitrate", "500000") or "500000"),
                    str(body.get("dbitrate", "") or ""),
                    device_index=body.get("device_index", body.get("dev_index")),
                    protocol=str(body.get("protocol", "") or ""),
                    canfd_standard=str(body.get("canfd_standard", "") or ""),
                    brs=body.get("brs"),
                    abit_sample=body.get("abit_sample"),
                    dbit_sample=body.get("dbit_sample"))
            except ValueError as e:               # 非法采样点/波特率
                self._err(400, "BAD_CAN_CFG", str(e))
                return
            self._json(res, 200 if res.get("ok") else 400)
        elif path == "/api/can/disconnect":
            if APP.runs.busy():
                self._err(409, "BUSY", "测试运行中，请先停止测试后再断开CAN设备")
                return
            # 工作台断开CAN时: 面板运行态(写值/回读)一并停止(运行态依赖同一条连接)
            try:
                if APP.panel_rt.active and not APP.panel_rt.paused:
                    APP.panel_rt.stop(APP)
            except Exception:                     # noqa: BLE001
                pass
            res = APP.can.disconnect()
            self._json(res)
        elif path == "/api/ign/probe":
            if APP.runs.busy():
                self._err(409, "BUSY", "测试运行中，串口由测试进程占用，请等待测试结束")
                return
            from ign_power import probe_ign
            cfg = _ign_body_to_cfg(body)
            try:
                # 复用服务端已打开的串口(串口保持打开时直接用它, 不再重复打开)
                ctl = APP.ign_ensure(cfg)
                try:
                    ch = int(body.get("channel") or 0)
                except (TypeError, ValueError):
                    ch = 0
                if ch <= 0:
                    ch = int((cfg.get("ign", {}).get("relay", {}) or {}).get("channel", 2) or 2)
                if hasattr(ctl, "channel"):
                    ctl.channel = ch
                res = probe_ign(cfg, ctl=ctl)
            except Exception as e:                # noqa: BLE001
                res = {"ok": False, "error": str(e)}
            APP.runs.log.push(
                f"(IGN继电器检测: {'✅ 通过' if res.get('ok') else '❌ 失败'} "
                f"{res.get('port')} 通道{res.get('channel')} "
                f"开={res.get('on_cmd')} 关={res.get('off_cmd')} "
                f"应答={res.get('reply_on')}/{res.get('reply_off')}"
                + (f" 错误={res.get('error')}" if res.get("error") else "") + ")")
            self._json(res)
        elif path in ("/api/ign/on", "/api/ign/off", "/api/ign/relay"):
            if APP.runs.busy():
                self._err(409, "BUSY", "测试运行中，串口由测试进程占用，请等待测试结束")
                return
            cfg = _ign_body_to_cfg(body)
            if path == "/api/ign/relay":          # 指定继电器通道 开/关
                want_on = bool(body.get("on"))
            else:                                 # IG ON / IG OFF (KL15 通道)
                want_on = path.endswith("/on")
            try:
                ch = int(body.get("channel") or 0)
            except (TypeError, ValueError):
                ch = 0
            if ch <= 0:
                ch = int((cfg.get("ign", {}).get("relay", {}) or {}).get("channel", 2) or 2)
            try:
                # 串口保持打开(不关闭), 避免关闭串口复位继电器板导致刚吸合的继电器释放
                ctl = APP.ign_ensure(cfg)
                if hasattr(ctl, "set_channel_state"):
                    ok, detail = ctl.set_channel_state(ch, want_on)
                else:                             # 非继电器适配器(manual/psu/can)
                    ok, detail = ctl.on() if want_on else ctl.off()
                if path == "/api/ign/relay":
                    APP.runs.log.push(
                        f"(继电器{ch} {'开' if want_on else '关'}: "
                        f"{'✅ ' if ok else '❌ '}{detail})")
                else:
                    APP.runs.log.push(
                        f"(IGN {'ON' if want_on else 'OFF'}: "
                        f"{'✅ ' if ok else '❌ '}{detail})")
                self._json({"ok": bool(ok), "detail": detail, "channel": ch})
            except Exception as e:                # noqa: BLE001
                self._json({"ok": False, "error": str(e)})
        elif path == "/api/ign/connect":
            if APP.runs.busy():
                self._err(409, "BUSY", "测试运行中，串口由测试进程占用，请等待测试结束")
                return
            cfg = _ign_body_to_cfg(body)
            try:
                ctl = APP.ign_ensure(cfg)
                port = getattr(ctl, "port", "")
                detail = ""
                check = getattr(ctl, "auto_check", None)
                if check:
                    detail = (f" · IG OFF→1s→IG ON 上电检测"
                              f"{'通过' if check.get('ok') else '失败'}"
                              f" 应答={check.get('reply_off')}/{check.get('reply_on')}"
                              + (f" 错误={check['error']}" if check.get("error") else ""))
                APP.runs.log.push(f"(IGN继电器已连接: {port}{detail})")
                self._json({"ok": True, "connected": True, "port": port, "detail": detail})
            except Exception as e:                # noqa: BLE001
                self._json({"ok": False, "connected": False, "error": str(e)})
        elif path == "/api/ign/disconnect":
            APP.ign_release()
            APP.runs.log.push("(IGN继电器已断开)")
            self._json({"ok": True})
        elif path == "/api/ign/config":
            if APP.runs.busy():
                self._err(409, "BUSY", "测试运行中不可修改 IGN 配置")
                return
            cfg = _ign_body_to_cfg(body)
            try:
                _save_ign_to_yaml(cfg.get("ign", {}))
            except Exception as e:                # noqa: BLE001
                self._json({"ok": False, "error": f"保存失败: {e}"})
                return
            self._json({"ok": True, "ign": cfg.get("ign", {})})
        elif path == "/api/answer":
            res = APP.runs.answer(cid, str(body.get("ans", "n")), admin)
            self._json(res, 200 if res.get("ok") else 409)
        elif path == "/api/queue/cancel":
            res = APP.runs.cancel_queued(cid, str(body.get("run_id", "")), admin)
            self._json(res, 200 if res.get("ok") else 404)
        elif path == "/api/retry-last":
            res = APP.runs.retry_last(cid, self._client_label())
            res.setdefault("ok", res.get("status") in ("started", "queued"))
            self._json(res, 200 if res.get("ok") else 409)
        elif path == "/api/uds/save":
            self._handle_uds_save(body, prof)
        elif path == "/api/uds/send":
            self._handle_uds_send(prof)
        elif path == "/api/override":
            self._handle_override(body, prof, store)
        elif path == "/api/project/switch":
            if APP.runs.busy():
                self._err(409, "BUSY", "运行/排队中不可切换项目")
                return
            ok, code, msg = APP.switch_project(str(body.get("id", "")).strip())
            if not ok:
                self._err(403 if code == "PROJECT_PINNED" else 400, code, msg)
            else:
                p2, _s = APP.current()
                self._json({"ok": True, "project": p2.to_dict()})
        elif path == "/api/project/create":
            ok, code, res = APP.create_project(str(body.get("id", "")).strip(),
                                               str(body.get("name", "")).strip())
            if not ok:
                self._err(409 if code == "BUSY" else 400, code, res)
            else:
                self._json({"ok": True, "project": res.to_dict()})
        elif path == "/api/panel/save":
            self._handle_panel_save(body, prof)
        elif path == "/api/panel/export":
            self._handle_panel_export(body, prof)
        elif path == "/api/panel/import-path":
            self._handle_panel_import_path(body, prof)
        elif path == "/api/panel/open-dir":
            self._handle_panel_open_dir(body, prof)
        elif path == "/api/panel/delete":
            self._handle_panel_delete(body, prof)
        elif path == "/api/panel/duplicate":
            self._handle_panel_duplicate(body, prof)
        elif path == "/api/panel/run/start":
            self._handle_panel_run_start(body, prof)
        elif path == "/api/panel/run/stop":
            res = APP.panel_rt.stop(APP)
            self._json(res)
        elif path == "/api/panel/run/write":
            self._handle_panel_run_write(body, prof)
        elif path == "/api/panel/run/stop_tx":
            msg = str(body.get("msg", "") or "")
            res = APP.panel_rt.stop_sending(
                APP, msg, owner_id=cid, admin=admin)
            self._json(res, 200 if res.get("ok", True) else 409)
        else:
            self._err(404, "NOT_FOUND", "未知接口")

    # ---- handlers ----
    def _handle_run(self, path: str, body: dict, prof, store):
        mode = body.get("mode", "manual")
        auto_confirm = bool(body.get("auto_confirm"))
        iface = body.get("iface", "zlg")
        ch = str(body.get("ch", "0"))
        dev_index = body.get("device_index", body.get("dev_index", ""))
        bitrate = str(body.get("bitrate", "500000"))
        dbitrate = str(body.get("dbitrate", "") or "")
        try:
            o = rt.normalize_can_opts(
                protocol=str(body.get("protocol", "") or ""),
                bitrate=bitrate, dbitrate=dbitrate,
                canfd_standard=str(body.get("canfd_standard", "") or ""),
                brs=body.get("brs"),
                abit_sample=body.get("abit_sample"),
                dbit_sample=body.get("dbit_sample"))
        except ValueError as e:
            self._json({"ok": False, "code": "BAD_CAN_CFG",
                        "error": str(e)}, 400)
            return
        cases_file, note, label, flt = "", "", "", ""
        if path == "/api/run":
            flt = body.get("filter", "")
            note = (f"开始测试: filter={flt or '全部'} mode={mode} iface={iface}"
                    + (f" dev_index={dev_index}" if dev_index not in (None, "", "0") else ""))
            label = ("filter=" + flt) if flt else "全部用例"
        elif path == "/api/run-modules":
            modules = body.get("modules", []) or []
            cases_file, n = store.build_selected_yaml(modules=modules)
            if not n:
                self._json({"ok": False, "code": "NO_CASES",
                            "error": "没有可运行的用例"})
                return
            note = f"按模块生成用例集: {n}条 ← 模块: {', '.join(modules)}"
            label = "模块: " + ",".join(modules)[:40]
        else:
            ids = body.get("case_ids", []) or []
            auto_next = bool(body.get("auto_next"))
            if auto_next and ids:
                # 通过后自动运行下一条: 从所选用例开始, 按模块显示顺序
                # 把后续用例一并放入本次运行(用例级确认点"通过"后 main.py 自然续跑)
                rest = store.remaining_from(str(ids[0]))
                if rest:
                    ids = rest
            cases_file, n = store.build_selected_yaml(case_ids=ids)
            if not n:
                self._json({"ok": False, "code": "NO_CASES",
                            "error": "没有可运行的用例"})
                return
            note = (f"按分组生成用例集: {n}条 ← 用例ID: {', '.join(ids[:6])}"
                    + (" ..." if len(ids) > 6 else "")
                    + (" [连续运行: 通过后自动下一条]" if auto_next else ""))
            label = (f"连续运行 {n}条(通过→下一条)" if auto_next
                     else f"{n}条用例")
        req = RunRequest(
            run_id=APP.runs.new_run_id(), project_id=prof.id,
            owner_id=self._client_id(), owner_label=self._client_label(),
            mode=mode, interface=iface, channel=ch,
            device_index=("" if dev_index is None else str(dev_index)),
            bitrate=str(o["bitrate"]),
            dbitrate=(str(o["dbitrate"]) if o["dbitrate"] else ""),
            protocol=o["protocol"],
            canfd_standard=("noniso" if o["canfd_standard"] else "iso"),
            brs=o["brs"], abit_sample=o["abit_sample"],
            dbit_sample=o["dbit_sample"],
            case_filter=flt, cases_file=cases_file,
            auto_confirm=auto_confirm,
            note=note, label=label)
        res = APP.runs.submit(req)
        res.setdefault("ok", res.get("status") in ("started", "queued"))
        self._json(res, 200 if res.get("ok") else 409)

    # ---- 用例最近一次运行结果(卡片边框上色) ----
    def _case_verdicts(self, prof) -> dict:
        """合并: 本轮内存中的最近结果 + 项目最新报告JSON(服务重启后仍保留)"""
        out = {}
        try:
            with APP.runs.lock:
                out.update(APP.runs.case_verdicts)
        except Exception:                         # noqa: BLE001
            pass
        try:
            names = [n for n in os.listdir(prof.reports_dir)
                     if n.startswith("report_") and n.endswith(".json")]
            # 新→旧遍历最近10份报告: 每个用例取最近一次出现的结果
            for n in sorted(names, reverse=True)[:10]:
                with open(os.path.join(prof.reports_dir, n),
                          encoding="utf-8") as f:
                    rep = json.load(f)
                for r in rep.get("results", []) or []:
                    cid = str(r.get("case_id", ""))
                    v = str(r.get("verdict", ""))
                    if cid and v in ("P", "F"):
                        out.setdefault(cid, v)
        except Exception:                         # noqa: BLE001
            pass
        return out

    # ---- UDS 配置字 ----
    def _uds_state(self, prof) -> dict:
        import uds_config
        cfg = uds_config.load_config(prof)
        return {"ok": True, **cfg}

    def _handle_uds_upload(self, path: str, prof, store) -> None:
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可修改UDS配置字")
            return
        import uds_config
        dest = os.path.join(prof.uploads_dir, "uds")
        if path == "/api/uds/survey":
            src = self._save_upload(prof, allowed_exts=(".xlsx",),
                                    dest_dir=dest)
            cfg = uds_config.load_config(prof)
            cfg = uds_config.generate_from_survey(prof, src, cfg)
            uds_config.save_config(prof, cfg)
            APP.runs.log.push(
                f"(诊断调查表已解析: {os.path.basename(src)} → "
                f"自动生成 {len(cfg.get('words') or [])} 个配置字DID)")
        else:
            src = self._save_upload(prof, allowed_exts=(".zuds", ".json"),
                                    dest_dir=dest)
            cfg = uds_config.load_config(prof)
            cfg = uds_config.import_zuds(src, cfg)
            n = cfg.pop("_imported_count", 0)
            uds_config.save_config(prof, cfg)
            APP.runs.log.push(
                f"(已导入配置字文件: {os.path.basename(src)} → "
                f"匹配配置字 {n} 个)")
        self._json(self._uds_state(prof))

    def _handle_uds_save(self, body: dict, prof) -> None:
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可修改UDS配置字")
            return
        import uds_config
        cfg = uds_config.load_config(prof)
        upd = {}
        for w in body.get("words") or []:
            if not isinstance(w, dict):
                continue
            try:
                upd[int(str(w.get("did")).strip(), 0)] = w
            except (TypeError, ValueError):
                continue
        for w in cfg.get("words") or []:
            u = upd.get(int(w["did"]))
            if not u:
                continue
            try:
                w["selected"] = int(str(u.get("selected")).strip(), 0)
            except (TypeError, ValueError):
                pass
            w["enabled"] = bool(u.get("enabled", w.get("enabled", True)))
        uds_config.save_config(prof, cfg)
        self._json(self._uds_state(prof))

    def _handle_uds_send(self, prof) -> None:
        if APP.runs.busy():
            self._err(409, "BUSY", "测试运行中，CAN设备正被测试进程占用，请等待测试结束")
            return
        import uds_config
        cfg = uds_config.load_config(prof)
        enabled = [w for w in (cfg.get("words") or [])
                   if w.get("enabled", True)]
        if not enabled:
            self._json({"ok": False, "results": [],
                        "error": "没有启用的配置字(请先上传诊断调查表/导入.zuds并勾选)"})
            return
        entries = uds_config.build_entries_for_words(cfg, only_enabled=True)
        res = APP.can.uds_send(entries, cfg.get("can") or {},
                               security=cfg.get("security"))
        if res.get("ok"):
            APP.runs.log.push(
                f"(UDS配置字下发成功: {len(enabled)} 个配置字)")
        else:
            APP.runs.log.push(
                f"(UDS配置字下发失败: {res.get('error', '未知错误')})")
        self._json(res)

    def _handle_override(self, body: dict, prof, store):
        if APP.runs.busy():
            self._err(409, "READ_ONLY_DURING_RUN", "运行/排队中不可修改信号修正")
            return
        try:
            cid = str(body.get("case_id", "") or "").strip()
            if not cid:
                self._json({"ok": False, "error": "缺少case_id"})
                return
            if body.get("clear"):
                store.overrides.clear(cid)
                APP.runs.log.push(f"(已恢复默认步骤/信号: {cid})")
                store.invalidate()
                self._json({"ok": True, "cleared": True})
                return
            # 与已有修改合并(只更新本次提交的字段, 不丢失其它步骤的修改)
            existing = store.overrides.load().get(cid, {}).get("steps", {})
            merged = {int(k): dict(v) for k, v in existing.items()}
            for st in (body.get("steps", []) or []):
                idx = st.get("index")
                try:
                    idx = int(idx)
                except (TypeError, ValueError):
                    continue
                entry = merged.setdefault(idx, {})
                if "action" in st and st.get("action") is not None:
                    entry["action"] = str(st.get("action"))
                if "expect" in st and st.get("expect") is not None:
                    entry["expect"] = str(st.get("expect"))
                msg = str(st.get("msg", "") or "").strip()
                sig = str(st.get("signal", "") or "").strip()
                raw = str(st.get("value", "") if st.get("value") is not None
                          else "").strip()
                if msg or sig or raw:
                    if sig or raw:
                        # 改了信号/值 → 报文/信号/值 必须齐全
                        if not (msg and sig and raw):
                            self._json({"ok": False,
                                        "error": f"步骤{idx} 信号覆盖需同时填写 报文/信号/值"})
                            return
                        try:
                            val = normalize_value(msg, sig, raw, profile=prof)
                        except ValueError:
                            self._json({"ok": False,
                                        "error": f"步骤{idx} 值必须是数字(如 -40 / 0.5 / 0x190)"})
                            return
                        entry.update({"msg": msg, "signal": sig, "value": val})
                    elif msg:
                        # 仅改报文(如 stop_tx 步骤改停发报文): 允许单独覆盖 msg
                        entry["msg"] = msg
                if not entry:
                    merged.pop(idx, None)
            steps = [{"index": i, **e} for i, e in sorted(merged.items())]
            store.overrides.set(cid, steps)
            APP.runs.log.push(f"(已保存用例修改: {cid} {len(steps)}个步骤)")
            store.invalidate()
            self._json({"ok": True, "count": len(steps)})
        except Exception as e:                    # noqa: BLE001
            self._json({"ok": False, "error": str(e)})

    def _save_upload(self, prof, allowed_exts=None, dest_dir=None) -> str:
        fname, payload = self._read_upload()
        if allowed_exts:
            low = fname.lower()
            if not any(low.endswith(e) for e in allowed_exts):
                raise ValueError("仅支持 " + "/".join(allowed_exts) + " 文件")
        dest = dest_dir or prof.uploads_dir
        os.makedirs(dest, exist_ok=True)
        dst = os.path.join(dest, fname)
        rt.atomic_write_bytes(dst, payload)
        return dst

    def _handle_import(self, prof, store):
        if APP.runs.busy():
            self._err(409, "READ_ONLY_DURING_RUN", "运行/排队中不可导入用例")
            return
        # 上传的用例xlsx原文件按类型存放到 uploads/cases/
        path = self._save_upload(prof, allowed_exts=(".xlsx",),
                                 dest_dir=prof.uploads_cases_dir)
        fname = os.path.basename(path)
        ctx = ConversionContext.from_profile(prof)
        ic = prof.import_cfg
        r = import_xlsx(path, out_dir=prof.cases_dir,
                        only_simulatable=ic["only_simulatable"],
                        dbc_path=prof.paths.dbc_dir + os.sep + "active.dbc"
                        if os.path.isfile(os.path.join(prof.paths.dbc_dir, "active.dbc"))
                        else None,
                        ctx=ctx, archive_dir=prof.archive_dir,
                        keep_snapshots=ic["keep_snapshots"],
                        precheck_dir=prof.precheck_dir)
        store.invalidate()
        pc = r.get("precheck") or {}
        APP.last_precheck[prof.id] = pc
        APP.runs.last_import = {"project": prof.id, "imported": r["imported"],
                                "yaml": os.path.basename(r["yaml"])}
        APP.runs.log.push(
            f"\n=== xlsx导入完成: {fname} → {r['imported']}条用例 "
            f"(跳过{len(r['skipped'])}, 其中自动化=否 {r.get('skipped_auto', 0)}条), "
            f"自动操作{r['total_auto_ops']}个, 人工点{r['total_manual_points']}个 ===")
        mods = r.get("modules", {})
        APP.runs.log.push("模块分布: " + ", ".join(f"{k}({v})" for k, v in mods.items()))
        # 白名单过滤: 导入的模块在当前项目不可见(非 IC/IPC/仪表 且不在白名单)
        hidden = [m for m in mods if not store.module_visible(m)]
        if hidden:
            APP.runs.log.push(
                "⚠ 以下模块不在当前项目白名单(已隐藏, 顶部不显示): "
                + ", ".join(hidden)
                + " — 如为其它项目用例, 请点顶部『＋』新建对应项目, "
                  "先上传该项目的DBC/矩阵再导入")
        if pc.get("by_reason"):
            APP.runs.log.push("转换预检: " + ", ".join(
                f"{k}={v}" for k, v in pc["by_reason"].items()))
        self._json({
            "ok": True,
            "yaml": os.path.basename(r["yaml"]),
            "imported": r["imported"],
            "skipped": r["skipped"][:50],
            "skipped_total": len(r["skipped"]),
            "skipped_auto": r["skipped_auto"],
            "total_auto_ops": r["total_auto_ops"],
            "total_manual_points": r["total_manual_points"],
            "modules": mods,
            "hidden_modules": hidden,
            "project": prof.to_dict(),
            "sheets": r["sheets"],
            "archived": r["archived"],
            "precheck": {"total_items": pc.get("total_items", 0),
                         "by_reason": pc.get("by_reason", {}),
                         "items": (pc.get("items") or [])[:150],
                         "degraded": pc.get("degraded", 0)},
            "cases": r["cases"][:50],
        })

    def _handle_import_dbc(self, prof, store):
        if APP.runs.busy():
            self._err(409, "READ_ONLY_DURING_RUN", "运行/排队中不可上传DBC")
            return
        fname, payload = self._read_upload()
        stats = pp.register_dbc(prof, fname, payload)
        store.invalidate()
        APP.load_project(prof.id)                 # 刷新内存档案(dbc_info 等)
        APP.runs.log.push(
            f"\n=== DBC导入解析完成: {stats['name']} → {stats['messages']}报文 / "
            f"{stats['signals']}信号 (已保存到项目 {prof.id}) ===")
        self._json({"ok": True, **stats})

    def _handle_import_matrix(self, prof, store):
        if APP.runs.busy():
            self._err(409, "READ_ONLY_DURING_RUN", "运行/排队中不可上传矩阵")
            return
        fname, payload = self._read_upload()
        stats = pp.register_matrix(prof, fname, payload)
        store.invalidate()
        APP.load_project(prof.id)                 # 刷新内存档案(matrix_info 等)
        APP.runs.log.push(
            f"\n=== CAN矩阵导入完成: {stats['name']} → {stats['messages']}报文 / "
            f"{stats['signals']}信号 (已保存到项目 {prof.id}) ===")
        self._json({"ok": True, **stats})

    # ---- 面板设计: 保存/删除/复制/资源上传/运行态 ----
    def _handle_panel_save(self, body: dict, prof):
        import panel_store as ps
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可修改面板")
            return
        try:
            # 保存面板前: 若该面板正处于运行态且有别的客户端占用 → 拒绝
            pid = str((body.get("panel") or {}).get("id") or "").strip()
            if pid and APP.panel_rt.active and APP.panel_rt.panel_id == pid:
                if not APP.panel_rt.is_owner(self._client_id(), self._is_admin()):
                    self._err(409, "BENCH_LEASED",
                              f"面板运行态由 {APP.panel_rt.owner_label} 占用")
                    return
            saved = ps.save_panel(prof, body.get("panel") or {})
        except ValueError as e:
            self._err(400, "BAD_PANEL", str(e))
            return
        except Exception as e:                    # noqa: BLE001
            self._err(500, "ERROR", str(e))
            return
        self._json({"ok": True, "id": saved["id"], "panel": saved,
                    "updated_at": saved.get("updated_at", "")})

    def _handle_panel_delete(self, body: dict, prof):
        import panel_store as ps
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可删除面板")
            return
        pid = str(body.get("id") or "").strip()
        if pid and APP.panel_rt.active and APP.panel_rt.panel_id == pid:
            if not APP.panel_rt.is_owner(self._client_id(), self._is_admin()):
                self._err(409, "BENCH_LEASED", "面板运行态被占用, 不可删除")
                return
            APP.panel_rt.stop(APP)
        try:
            ok = ps.delete_panel(prof, pid)
        except ValueError as e:
            self._err(400, "BAD_PANEL", str(e))
            return
        self._json({"ok": ok})

    def _handle_panel_duplicate(self, body: dict, prof):
        import panel_store as ps
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可复制面板")
            return
        pid = str(body.get("id") or "").strip()
        try:
            doc = ps.duplicate_panel(prof, pid, str(body.get("name") or ""))
        except FileNotFoundError:
            self._err(404, "NOT_FOUND", f"面板不存在: {pid}")
            return
        except ValueError as e:
            self._err(400, "BAD_PANEL", str(e))
            return
        self._json({"ok": True, "panel": doc})

    def _handle_panel_upload(self, path: str, prof):
        import panel_store as ps
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可上传面板资源")
            return
        if path == "/api/panel/asset":
            fname, payload = self._read_upload()
            try:
                name = ps.save_asset(prof, fname, payload)
            except ValueError as e:
                self._err(400, "BAD_ASSET", str(e))
                return
            self._json({"ok": True, "name": name,
                        "url": "/api/panel/asset/" + quote(name)})
            return
        # /api/panel/import: 打开工程文件(.zcp/.zpo/.json) → 作为新面板导入
        fname, payload = self._read_upload()
        low = fname.lower()
        if not (low.endswith(".zcp") or low.endswith(".zpo") or low.endswith(".json")):
            self._err(400, "BAD_UPLOAD", "仅支持 .zcp / .zpo / .json 工程文件")
            return
        try:
            doc = ps.import_panel_text(prof, payload)
        except ValueError as e:
            self._err(400, "BAD_PANEL", str(e))
            return
        except Exception as e:                    # noqa: BLE001
            self._err(500, "ERROR", str(e))
            return
        APP.runs.log.push(
            f"(已打开面板工程: {fname} → 面板「{doc.get('name', '')}」)")
        self._json({"ok": True, "panel": doc, "filename": fname})

    def _handle_panel_import_path(self, body: dict, prof):
        """打开工程: 按本机路径读取 .zcp/.zpo/.json 工程文件 → 作为新面板导入。
        {path: 文件路径(绝对或相对数据根)}"""
        import panel_store as ps
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可打开工程文件")
            return
        raw = str(body.get("path") or "").strip().strip('"')
        if not raw:
            self._err(400, "BAD_PATH", "缺少文件路径")
            return
        p = raw if os.path.isabs(raw) else os.path.join(prof.data_root, raw)
        if not os.path.isfile(p):
            self._err(404, "NOT_FOUND", f"文件不存在: {p}")
            return
        if not p.lower().endswith((".zcp", ".zpo", ".json")):
            self._err(400, "BAD_UPLOAD", "仅支持 .zcp / .zpo / .json 工程文件")
            return
        try:
            with open(p, "rb") as f:
                payload = f.read()
            doc = ps.import_panel_text(prof, payload)
        except ValueError as e:
            self._err(400, "BAD_PANEL", str(e))
            return
        except Exception as e:                    # noqa: BLE001
            self._err(500, "ERROR", f"打开工程失败: {e}")
            return
        APP.runs.log.push(
            f"(已打开面板工程: {os.path.basename(p)} → 面板「{doc.get('name', '')}」)")
        self._json({"ok": True, "panel": doc, "filename": os.path.basename(p)})

    def _handle_panel_open_dir(self, body: dict, prof):
        """在系统文件管理器中打开另存为的目录(仅本机)。{path: 文件或目录}"""
        raw = str(body.get("path") or "").strip().strip('"')
        if not raw:
            self._err(400, "BAD_PATH", "缺少路径")
            return
        p = raw if os.path.isabs(raw) else os.path.join(prof.data_root, raw)
        d = p if os.path.isdir(p) else os.path.dirname(os.path.abspath(p))
        if not os.path.isdir(d):
            self._err(404, "NOT_FOUND", f"目录不存在: {d}")
            return
        try:
            if os.name == "nt":
                # 资源管理器打开目录; 若是文件则选中它
                if os.path.isfile(p):
                    subprocess.Popen(["explorer", "/select,", os.path.abspath(p)])
                else:
                    subprocess.Popen(["explorer", os.path.abspath(d)])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as e:                    # noqa: BLE001
            self._err(500, "ERROR", f"无法打开文件夹: {e}")
            return
        self._json({"ok": True, "dir": d})

    def _handle_panel_export(self, body: dict, prof):
        """另存为: 把当前面板按 .zcp/.zpo 格式写到指定路径(本机绝对路径或相对数据目录)。
        {panel: 文档, path: 目标路径(文件或目录), format: 'zcp'|'zpo'}"""
        import panel_store as ps
        if APP.runs.busy():
            self._err(409, "BUSY", "运行/排队中不可保存工程文件")
            return
        panel = body.get("panel")
        if not isinstance(panel, dict):
            self._err(400, "BAD_PANEL", "缺少 panel")
            return
        fmt = str(body.get("format") or "").strip().lower().lstrip(".")
        raw_path = str(body.get("path") or "").strip().strip('"')
        if not raw_path:
            self._err(400, "BAD_PATH", "缺少保存路径")
            return
        if not fmt:
            ext = os.path.splitext(raw_path)[1].lower().lstrip(".")
            fmt = ext if ext in ("zcp", "zpo") else "zcp"
        if fmt not in ("zcp", "zpo"):
            self._err(400, "BAD_FORMAT", "仅支持 .zcp / .zpo 格式")
            return
        p = raw_path
        if not os.path.isabs(p):
            # 相对路径: 相对数据根目录
            p = os.path.join(prof.data_root, p)
        # 路径是目录 → 自动补文件名 <面板名>.<fmt>
        if os.path.isdir(p) or raw_path.endswith(("/", "\\")):
            nm = re.sub(r'[\\/:*?"<>|]+', "_", str(panel.get("name") or "panel"))
            p = os.path.join(p, f"{nm}.{fmt}")
        if not p.lower().endswith((".zcp", ".zpo")):
            p = p + "." + fmt
        try:
            doc = ps.normalize_panel(prof, panel)
            text = ps.export_panel_text(doc, fmt)
            d = os.path.dirname(os.path.abspath(p))
            os.makedirs(d, exist_ok=True)
            # 导出到用户任意路径: 不用同目录 mkstemp(某些 Windows 受限目录/杀软
            # 下 mkstemp 会卡住), 直接写目标文件。
            try:
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            except OSError as e:
                self._err(403, "NO_PERMISSION",
                          f"无法写入该路径(权限不足或文件被占用): {p} — {e}")
                return
        except ValueError as e:
            self._err(400, "BAD_PANEL", str(e))
            return
        except Exception as e:                    # noqa: BLE001
            self._err(500, "ERROR", f"保存工程文件失败: {e}")
            return
        APP.runs.log.push(f"(面板工程已另存为: {p})")
        self._json({"ok": True, "path": os.path.abspath(p), "format": fmt,
                    "bytes": len(text.encode("utf-8"))})

    def _handle_panel_fs(self, prof):
        """本机文件系统浏览(另存为选择路径):
        无 path 参数 → 返回磁盘/根目录列表;
        path=目录 → 返回该目录的子目录列表 + 当前路径 + 上级路径。
        仅返回目录(便于选保存位置), 不返回文件。"""
        q = parse_qs(urlsplit(self.path).query)
        raw = (q.get("path") or [""])[0].strip().strip('"')
        out = {"ok": True, "path": "", "parent": "", "dirs": [], "drives": []}
        # 磁盘/根
        if not raw or raw in ("/", "\\"):
            if os.name == "nt":
                import string
                drives = []
                for ch in string.ascii_uppercase:
                    r = f"{ch}:\\"
                    try:
                        if os.path.exists(r):
                            drives.append(r)
                    except OSError:
                        pass
                out["drives"] = drives
                out["dirs"] = [{"name": r, "path": r} for r in drives]
            else:
                out["dirs"] = [{"name": "/", "path": "/"}]
            return self._json(out)
        p = raw
        try:
            p = os.path.abspath(p)
        except Exception:                         # noqa: BLE001
            self._err(400, "BAD_PATH", "路径无效")
            return
        if not os.path.isdir(p):
            self._err(404, "NOT_FOUND", f"目录不存在: {p}")
            return
        out["path"] = p
        parent = os.path.dirname(p)
        # 根目录的上级(如 C:\ 的上层)置空
        if os.path.normcase(p) == os.path.normcase(os.path.dirname(p)):
            parent = ""
        out["parent"] = parent
        try:
            names = sorted(os.listdir(p), key=lambda s: s.lower())
        except OSError as e:
            self._err(403, "NO_ACCESS", f"无法读取目录: {e}")
            return
        dirs = []
        files = []
        want_files = (q.get("files") or [""])[0] in ("1", "true", "yes")
        for n in names:
            fp = os.path.join(p, n)
            try:
                if os.path.isdir(fp):
                    dirs.append({"name": n, "path": fp})
                elif want_files and n.lower().endswith((".zcp", ".zpo", ".json")):
                    try:
                        st = os.stat(fp)
                        files.append({"name": n, "path": fp,
                                      "size": st.st_size,
                                      "mtime": int(st.st_mtime)})
                    except OSError:
                        pass
            except OSError:
                continue
        # 只列前 500 个子目录, 避免大目录卡顿
        out["dirs"] = dirs[:500]
        out["truncated"] = len(dirs) > 500
        if want_files:
            files.sort(key=lambda x: x["mtime"], reverse=True)
            out["files"] = files[:500]
        self._json(out)

    def _handle_panel_run_start(self, body: dict, prof):
        if APP.runs.busy():
            self._err(409, "BUSY", "测试运行中，CAN设备正被测试进程占用, 请等待测试结束")
            return
        st = APP.can.status()
        if not st.get("connected"):
            self._err(409, "CAN_NOT_CONNECTED",
                      "CAN 未连接: 请先在「工作台」点击『🔌 连接』打开CAN设备")
            return
        pid = str(body.get("panel_id") or "").strip()
        if not pid:
            self._err(400, "BAD_PANEL", "缺少panel_id")
            return
        res = APP.panel_rt.start(APP, prof, pid, self._client_id(),
                                 self._client_label())
        if not res.get("ok"):
            code = res.get("code") or "ERROR"
            self._err(409 if code in ("BENCH_LEASED",) else 400, code,
                      res.get("error") or "启动失败")
            return
        self._json(res)

    def _handle_panel_run_write(self, body: dict, prof):
        """面板运行态写值:
        单信号: {msg, signal, value} (兼容旧调用)
        多信号(一个控件绑定多个DBC信号, 同时发送): {items:[{msg,signal,value},...]}"""
        if APP.runs.busy():
            self._err(409, "BUSY", "测试运行中，面板写值已暂停")
            return
        items = body.get("items")
        if isinstance(items, list) and items:
            res = APP.panel_rt.write_many(APP, prof, items,
                                          owner_id=self._client_id(),
                                          admin=self._is_admin())
        else:
            msg = str(body.get("msg") or "").strip()
            sig = str(body.get("signal") or "").strip()
            if not (msg and sig):
                self._err(400, "BAD_BINDING", "缺少 msg/signal 或 items")
                return
            res = APP.panel_rt.write(APP, prof, msg, sig, body.get("value"),
                                     owner_id=self._client_id(),
                                     admin=self._is_admin())
        if not res.get("ok"):
            code = res.get("code") or "ERROR"
            http = 409 if code in ("BENCH_LEASED", "PAUSED", "NOT_RUNNING") else 400
            self._err(http, code, res.get("error") or "写值失败",
                      written=res.get("written"), failed=res.get("failed"))
            return
        self._json(res)


# ---------------------------------------------------------------- config

def _yaml_load(path: str) -> dict:
    try:
        import yaml
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:                             # noqa: BLE001
        return {}


def load_server_config(args) -> dict:
    cfg = {
        "host": "0.0.0.0", "port": 8600, "data_dir": "", "project": "",
        "admin_token": "",
        "queue": {"enabled": True, "max_len": 20},
        "allow_shared_data": False, "upload_max_mb": 50,
        "report_retention": {"keep_last": 0, "max_total_mb": 0},
    }
    repo_cfg = _yaml_load(os.path.join(rt.CODE_ROOT, "config", "server.yaml"))
    cfg = rt.deep_merge(cfg, repo_cfg)
    # 数据根: CLI > env > 配置
    data_dir = (getattr(args, "data_dir", None)
                or os.environ.get("IC_AUTOTEST_DATA_DIR")
                or cfg.get("data_dir") or "")
    data_root = os.path.abspath(data_dir) if data_dir else rt.CODE_ROOT
    dr_cfg_path = os.path.join(data_root, "config", "server.yaml")
    if os.path.isfile(dr_cfg_path):
        cfg = rt.deep_merge(cfg, _yaml_load(dr_cfg_path))
    # 环境变量
    for env, key, cast in (("IC_AUTOTEST_HOST", "host", str),
                           ("IC_AUTOTEST_PORT", "port", int),
                           ("IC_AUTOTEST_PROJECT", "project", str),
                           ("IC_AUTOTEST_ADMIN_TOKEN", "admin_token", str)):
        v = os.environ.get(env)
        if v:
            try:
                cfg[key] = cast(v)
            except ValueError:
                pass
    # CLI
    if getattr(args, "host", None):
        cfg["host"] = args.host
    if getattr(args, "port", None):
        cfg["port"] = int(args.port)
    if getattr(args, "project", None):
        cfg["project"] = args.project
    if getattr(args, "admin_token", None):
        cfg["admin_token"] = args.admin_token
    if getattr(args, "allow_shared_data", False):
        cfg["allow_shared_data"] = True
    cfg["queue"] = cfg.get("queue") or {}
    cfg["queue"].setdefault("enabled", True)
    cfg["queue"].setdefault("max_len", 20)
    cfg["data_root"] = data_root
    return cfg


# ---------------------------------------------------------------- main

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    if os.name == "nt":
        allow_reuse_address = False               # Windows: 不允许重复绑定同一端口

    def server_bind(self):
        # Windows 上 SO_REUSEADDR 会让两个进程同时绑定 8600(旧实例+新实例互相抢请求,
        # 出现"连上后又报设备占用/连接失败")——禁止: 新实例检测到端口被占用直接报错
        import socket as _socket
        if os.name == "nt" and hasattr(_socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(_socket.SOL_SOCKET,
                                       _socket.SO_EXCLUSIVEADDRUSE, 1)
            except Exception:                     # noqa: BLE001
                pass
        super().server_bind()

    def handle_error(self, request, client_address):
        """浏览器刷新/关闭页面时, 在途的 /api/* 响应会因连接中断抛
        ConnectionAbortedError / ConnectionResetError / BrokenPipeError。
        这类是正常现象, 不要往控制台打整段 traceback(用户会以为平台出错)。"""
        import sys as _sys
        exc = _sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError,
                            BrokenPipeError, ConnectionError)):
            return
        super().handle_error(request, client_address)


def _lan_ips() -> list:
    """本机局域网IPv4地址(用于提示同事访问地址)"""
    ips = set()
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))      # 不发包, 仅取出口网卡地址
            ips.add(s.getsockname()[0])
        except Exception:                         # noqa: BLE001
            pass
        finally:
            s.close()
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception:                             # noqa: BLE001
        pass
    return sorted(ips)


def main(argv=None) -> int:
    global APP
    ap = argparse.ArgumentParser(description="IC_AUTOTEST Web GUI 服务")
    ap.add_argument("--host", default=None, help="监听地址(默认0.0.0.0)")
    ap.add_argument("--port", type=int, default=None, help="端口(默认8600)")
    ap.add_argument("--data-dir", default=None, help="数据根目录(多实例部署)")
    ap.add_argument("--project", default=None, help="固定当前项目ID(多实例部署)")
    ap.add_argument("--admin-token", default=None, help="管理员令牌(强制停止等)")
    ap.add_argument("--allow-shared-data", action="store_true",
                    help="允许同一数据目录运行多个服务实例(默认互斥)")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    ap.add_argument("--stop", action="store_true",
                    help="停止正在运行的服务(通知对应端口的服务优雅退出后返回)")
    ap.add_argument("--stop-wait", type=int, default=30,
                    help="--stop 时最长等待服务退出的秒数(默认30)")
    args = ap.parse_args(argv)

    # --stop: 找到相应端口的服务并通知其优雅退出(不阻塞, 不依赖 Ctrl+C)
    if args.stop:
        return _stop_running(args)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    for _s in (sys.stdout, sys.stderr):           # Windows GBK控制台/重定向防编码异常
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                         # noqa: BLE001
            pass
    # 安全输出: stdout 被关闭/管道断开时不再抛错(避免退出时卡死)
    try:
        sys.stdout = _SafeStream(sys.stdout)
        sys.stderr = _SafeStream(sys.stderr)
    except Exception:                             # noqa: BLE001
        pass
    cfg = load_server_config(args)
    data_root = cfg["data_root"]
    host, port = cfg["host"], int(cfg["port"])

    # 首次启动自动登记默认项目档案(非破坏性: 只创建 projects/ 下配置文件)
    try:
        pp.ensure_registry(data_root)
    except Exception as e:                        # noqa: BLE001
        log.warning("初始化项目注册表失败: %s", e)

    # 同一数据目录默认只允许一个服务实例
    inst_lock = None
    if not cfg.get("allow_shared_data"):
        inst_lock = rt.InstanceLock(data_root)
        if not inst_lock.acquire():
            print(f"[错误] 数据目录 {data_root} 已有另一个服务实例在运行。\n"
                  f"   多实例部署请使用不同 --data-dir 或不同端口/数据目录;"
                  f" 确需共享请加 --allow-shared-data")
            return 1

    try:
        APP = AppState(cfg)
        srv = Server((host, port), Handler)
    except OSError as e:                          # noqa: PERF203
        st, info = _http_get(f"http://127.0.0.1:{port}/api/ping", timeout=2.0)
        if st == 200 and info:
            print(f"[错误] 端口 {port} 已有测试平台服务在运行 (PID {info.get('pid')})。",
                  flush=True)
            print("   请先停止它: 双击『停止测试平台.bat』, 或关闭其黑色控制台窗口;",
                  flush=True)
            print(f"   或将本实例换端口启动: --port {port + 1}", flush=True)
        else:
            print(f"[错误] 服务启动失败(端口 {port} 被占用): {e}", flush=True)
        if inst_lock is not None:
            inst_lock.release()
        return 1
    except Exception as e:                        # noqa: BLE001
        print(f"[错误] 服务启动失败: {e}")
        if inst_lock is not None:
            inst_lock.release()
        return 1
    # 启动时清理上次异常退出残留的测试进程/占用标记(释放CAN连接接口)
    try:
        killed = APP.runs.cleanup_orphans()
        if killed:
            print(f"  已清理残留测试进程: {killed} (释放CAN连接)")
    except Exception:                             # noqa: BLE001
        pass
    url = f"http://127.0.0.1:{port}"
    prof = APP.profile
    print("=" * 56, flush=True)
    print("  IC_AUTOTEST 自动化测试平台 GUI 已启动", flush=True)
    print(f"  浏览器打开: {url}   (本机)", flush=True)
    if host in ("0.0.0.0", "::", ""):
        lan = _lan_ips()
        for ip in lan:
            print(f"  局域网访问: http://{ip}:{port}   (发给同事, 对方浏览器直接打开)",
                  flush=True)
        if lan:
            print(f"  同事首次访问需在本机放行防火墙 TCP {port}:", flush=True)
            print(f"    netsh advfirewall firewall add rule name=\"IC_AUTOTEST {port}\" "
                  f"dir=in action=allow protocol=TCP localport={port}", flush=True)
        else:
            print("  未检测到局域网IP(仅本机可访问)", flush=True)
    else:
        print(f"  仅监听 {host}: 只有该地址可访问(反向代理/固定网卡场景)", flush=True)
    print(f"  数据目录  : {data_root}", flush=True)
    print(f"  当前项目  : {prof.id} ({prof.name}) [{prof.storage_mode}]", flush=True)
    print(f"  多人共享  : 运行归属+排队  {'(队列开)' if cfg['queue']['enabled'] else '(队列关)'}",
          flush=True)
    print("  停止: 关闭本窗口 / Ctrl+Break / 运行『停止测试平台.bat』", flush=True)
    print("        (Ctrl+C 仅会打印提示, 不会直接退出服务)", flush=True)
    print("=" * 56, flush=True)
    if not args.no_browser:
        threading.Timer(1.0, lambda: _open_browser(url)).start()
    # 信号: 忽略 Ctrl+C(避免退出时卡在阻塞调用里), 由 Ctrl+Break / SIGTERM /
    # 停止脚本 / 关闭控制台触发优雅退出(stop_event → 主循环退出)
    def _on_stop(signum=None, frame=None):
        try:
            if APP is not None and APP.stop_event is not None:
                APP.stop_event.set()
        except Exception:                         # noqa: BLE001
            pass
    try:
        import signal as _sig
        _sig.signal(_sig.SIGINT, _sig.SIG_IGN)    # Ctrl+C 不再直接中断进程
        for _name in ("SIGBREAK", "SIGTERM"):
            if hasattr(_sig, _name):
                try:
                    _sig.signal(getattr(_sig, _name), _on_stop)
                except Exception:                 # noqa: BLE001
                    pass
    except Exception:                             # noqa: BLE001
        pass
    # Windows: 点控制台窗口关闭(X)发的是 CTRL_CLOSE_EVENT, Python 的 signal
    # 收不到(默认由系统直接终止进程 → CAN设备没关闭, 下次打开易 StartCAN失败)。
    # 用 SetConsoleCtrlHandler 接管, 置 stop_event 走优雅收尾(停测试/断CAN/释放锁)。
    _install_console_close_handler()

    def _watch_stop():
        # 监听 stop_event(--stop / /api/shutdown / SIGBREAK / SIGTERM) → 让 serve_forever 返回
        while True:
            try:
                if APP.stop_event.wait(0.5):
                    try:
                        srv.shutdown()
                    except Exception:             # noqa: BLE001
                        pass
                    return
            except Exception:                     # noqa: BLE001
                return
    threading.Thread(target=_watch_stop, daemon=True, name="stop-watch").start()
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        _shutdown_all(srv, inst_lock)
    return 0


class _SafeStream:
    """包裹 stdout/stderr: 控制台被关闭/管道断开时写入不再抛异常(防止卡死)"""

    def __init__(self, inner):
        self._inner = inner

    def write(self, s):
        try:
            return self._inner.write(s)
        except Exception:                         # noqa: BLE001
            return 0

    def flush(self):
        try:
            self._inner.flush()
        except Exception:                         # noqa: BLE001
            pass

    def __getattr__(self, item):
        return getattr(self._inner, item)


def _edge_exe() -> str:
    """Windows 系统自带 Microsoft Edge 可执行文件路径(找不到返回空)"""
    if os.name != "nt":
        return ""
    roots = (os.environ.get("ProgramFiles(x86)", ""),
             os.environ.get("ProgramFiles", ""),
             os.environ.get("LOCALAPPDATA", ""))
    for root in roots:
        if not root:
            continue
        p = os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe")
        if os.path.isfile(p):
            return p
    return shutil.which("msedge.exe") or shutil.which("msedge") or ""


def _open_browser(url: str) -> None:
    """后台线程用 Windows 自带 Edge 打开平台页面, 失败回退系统默认浏览器"""
    edge = _edge_exe()
    if edge:
        try:
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            subprocess.Popen([edge, "--new-window", url],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
            return
        except Exception:                         # noqa: BLE001
            pass
    try:
        webbrowser.open(url)
    except Exception:                             # noqa: BLE001
        pass


_CONSOLE_CTRL_CB = None          # SetConsoleCtrlHandler 回调引用(必须保活, 否则被GC回收)
_SHUTDOWN_DONE = threading.Event()   # 优雅收尾完成(控制台关闭处理函数在此等待)


def _install_console_close_handler() -> bool:
    """Windows: 控制台窗口关闭(X)/注销/关机 → 置 stop_event 走优雅退出。

    Python 的 signal 只映射 Ctrl+C/Ctrl+Break; 点窗口关闭发的 CTRL_CLOSE_EVENT
    不会进 Python 信号, 默认由系统直接终止进程(finally 不执行) → CAN设备没关闭,
    下次打开容易 ZCAN_StartCAN失败。这里用 SetConsoleCtrlHandler 接管:
    置 stop_event(停测试子进程/断CAN/释放实例锁), 并等优雅收尾完成再返回
    (CTRL_CLOSE_EVENT 下处理函数返回后系统就会终止进程, 不能立刻返回)。
    """
    global _CONSOLE_CTRL_CB
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        HANDLER = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def _handler(ctrl_type: int) -> bool:
            # 0=CTRL_C_EVENT 1=CTRL_BREAK_EVENT 2=CTRL_CLOSE_EVENT
            # 5=CTRL_LOGOFF_EVENT 6=CTRL_SHUTDOWN_EVENT
            if ctrl_type in (2, 5, 6):
                try:
                    if APP is not None and APP.stop_event is not None:
                        APP.stop_event.set()
                except Exception:                 # noqa: BLE001
                    pass
                try:
                    import zlg_interface
                    zlg_interface.request_cancel()   # 打断正在进行的ZLG打开重试/冷却
                except Exception:                 # noqa: BLE001
                    pass
                try:
                    _SHUTDOWN_DONE.wait(4.0)       # 等优雅收尾完成(系统限时约5秒)
                except Exception:                 # noqa: BLE001
                    pass
                return True                      # 已接管: 由系统回收
            return False                         # Ctrl+C/Ctrl+Break 交给 Python 信号处理

        cb = HANDLER(_handler)
        if ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True):
            _CONSOLE_CTRL_CB = cb
            return True
    except Exception:                             # noqa: BLE001
        pass
    return False


def _shutdown_all(srv, inst_lock) -> None:
    """优雅收尾: 停止测试子进程(限时) → 断开CAN → 关闭HTTP服务 → 释放实例锁"""
    global APP
    def _do():
        try:
            if APP is not None:
                try:
                    APP.panel_rt.stop(APP)    # 结束面板运行态(停发报文)
                except Exception:             # noqa: BLE001
                    pass
                APP.runs.shutdown()          # 限时终止测试子进程
        except Exception:                     # noqa: BLE001
            pass
        try:
            if APP is not None:
                APP.can.disconnect()
        except Exception:                     # noqa: BLE001
            pass
        try:
            if APP is not None:
                APP.ign_release()             # 释放IGN继电器串口
        except Exception:                     # noqa: BLE001
            pass
        try:
            srv.server_close()
        except Exception:                     # noqa: BLE001
            pass
        try:
            if inst_lock is not None:
                inst_lock.release()
        except Exception:                     # noqa: BLE001
            pass
        print("\nGUI已停止", flush=True)
        _SHUTDOWN_DONE.set()                  # 通知控制台关闭处理函数: 收尾完成
    th = threading.Thread(target=_do, daemon=True, name="shutdown")
    th.start()
    th.join(timeout=12)
    try:                                      # 若子进程仍卡住: 强制结束
        if APP is not None and APP.runs.proc is not None:
            APP.runs.proc.kill()
    except Exception:                         # noqa: BLE001
        pass


def _http_get(url: str, timeout: float = 3.0):
    """简单HTTP GET(仅本机) → (status, dict|None)"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            try:
                return resp.status, json.loads(resp.read().decode("utf-8"))
            except Exception:                     # noqa: BLE001
                return resp.status, None
    except Exception:                             # noqa: BLE001
        return 0, None


def _stop_running(args) -> int:
    """--stop: 通过 HTTP 通知正在运行的服务优雅退出(停止测试/断开CAN/退出)"""
    try:
        cfg = load_server_config(args)
        port = int(cfg["port"])
    except Exception:                             # noqa: BLE001
        port = 8600
    url = f"http://127.0.0.1:{port}"
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                             # noqa: BLE001
        pass
    st, _ = _http_get(url + "/api/shutdown")
    if st != 200:
        print(f"[停止] 未发现运行中的测试平台服务 ({url})")
        return 0
    print(f"[停止] 已通知服务 {url} 停止(停止测试/CAN设备由服务自动清理)...")
    pid = None
    _, info = _http_get(url + "/api/ping")
    if info:
        pid = info.get("pid")
    deadline = time.time() + max(3, int(args.stop_wait or 30))
    while time.time() < deadline:
        if _http_get(url + "/api/ping", timeout=1.0)[0] == 0:
            print("[停止] 服务已退出, CAN设备已释放")
            return 0
        time.sleep(0.5)
    if pid:                                       # 服务未在限时内退出 → 结束该进程
        try:
            os.kill(int(pid), 9 if os.name != "nt" else 15)
        except Exception:                         # noqa: BLE001
            try:
                os.kill(int(pid), 9)
            except Exception:                     # noqa: BLE001
                pass
        time.sleep(1.0)
        if _http_get(url + "/api/ping", timeout=1.0)[0] == 0:
            print(f"[停止] 服务已停止 (PID {pid})")
            return 0
    print(f"[停止] 等待超时, 请手动关闭控制台窗口 (端口 {port})")
    return 1


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 面板设计存储 (Panel Store)
==============================================
项目级图形面板文档:
    projects/<id>/panels/<panel_id>.json      面板文档(页签/控件/绑定/属性)
    projects/<id>/panels/assets/<file>        面板用图片资源

数据模型与 ZXDoc「面板仿真」(zcp Panel Window.panelControls) 语义一致:
    控件: {id, type, name, x, y, w, h, z, locked, visible,
           bindings: [{msg, signal, mode: r|w|rw}, ...],
           props: {...控件特有属性...}}
    说明: bindings 可含多个 DBC 信号(一个控件同时关联/发送多个信号);
          旧文档的 binding:{...} 在规范化时自动转为 bindings:[{...}]。

文档结构:
    {schema:1, id, name, project_id, canvas:{w,h,bg,grid,showGrid,snap},
     pages:[{id, name, controls:[...]}], updated_at}

本模块负责: 默认文档、列表/读取/保存/删除/复制、资源文件保存、路径安全校验。
不依赖硬件/网络，便于单元测试。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import time
import uuid
from typing import Dict, List, Optional

import runtime as _rt

log = logging.getLogger("ic_popup.panel_store")

PANEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$")
ASSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
ASSET_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")

# 与前端 panel.js 的 CONTROLS 保持一致
CONTROL_TYPES = {
    # 显示(只读)
    "label", "numeric", "led", "gauge", "progress", "image",
    # 输入(读写)
    "switch", "slider", "numinput", "combo",
    # 按钮(写)
    "button", "trigger", "statebtn", "radiogroup", "checkbox",
    # 容器
    "group", "tabs",
}
BINDING_MODES = {"r", "w", "rw"}
DEFAULT_CANVAS = {"w": 1200, "h": 720, "bg": "", "grid": 8, "showGrid": True,
                  "snap": True}
MIN_CANVAS = 320
MAX_CANVAS = 4000
MAX_PAGES = 32
MAX_CONTROLS = 400
MAX_BINDINGS = 32            # 单个控件最多关联的信号数

CONTROL_DEFAULTS = {
    "label": {"w": 120, "h": 28, "props": {"text": "文本", "format": "", "fontSize": 14,
                                            "color": "", "align": "left"}},
    "numeric": {"w": 120, "h": 30, "props": {"decimals": 1, "unit": "", "suffix": "",
                                               "fontSize": 18, "color": ""}},
    "led": {"w": 26, "h": 26, "props": {"valueMap": [], "onColor": "", "offColor": "",
                                         "shape": "circle"}},
    "gauge": {"w": 160, "h": 160, "props": {"min": 0, "max": 100, "ticks": 6,
                                             "unit": "", "color": "",
                                             "maxticks": 10}},
    "progress": {"w": 200, "h": 22, "props": {"min": 0, "max": 100, "color": "",
                                               "showValue": True, "vertical": False}},
    "image": {"w": 120, "h": 80, "props": {"src": "", "valueMap": [], "fit": "contain"}},
    "switch": {"w": 64, "h": 30, "props": {"onValue": 1, "offValue": 0,
                                            "onLabel": "ON", "offLabel": "OFF",
                                            "color": ""}},
    "slider": {"w": 240, "h": 34, "props": {"min": 0, "max": 100, "step": 1,
                                             "unit": "", "decimals": 0, "color": ""}},
    "numinput": {"w": 110, "h": 30, "props": {"min": None, "max": None, "step": 1,
                                               "decimals": 1, "intOnly": False,
                                               "unit": ""}},
    "combo": {"w": 140, "h": 30, "props": {"choices": []}},
    "button": {"w": 100, "h": 36, "props": {"text": "按钮", "pressValue": 1,
                                             "releaseValue": 0, "color": ""}},
    "trigger": {"w": 100, "h": 36, "props": {"text": "触发", "triggerValue": 1,
                                              "color": ""}},
    "statebtn": {"w": 100, "h": 36, "props": {"text": "状态", "choices": [],
                                               "color": "", "value": None}},
    "radiogroup": {"w": 220, "h": 34, "props": {"choices": [], "columns": 1,
                                                 "vertical": False, "color": ""}},
    "checkbox": {"w": 130, "h": 28, "props": {"text": "复选", "onValue": 1,
                                               "offValue": 0}},
    "group": {"w": 320, "h": 200, "props": {"title": "分组", "scrollable": False,
                                             "children": []}},
    "tabs": {"w": 420, "h": 260, "props": {"tabs": [{"id": "t1", "name": "页签1"}],
                                            "children": []}},
}


def new_id(prefix: str = "c") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- paths

def panels_dir(profile) -> str:
    if profile is None:
        return ""
    d = getattr(profile, "panels_dir", "") or os.path.join(
        getattr(profile, "project_dir", ""), "panels")
    return d


def assets_dir(profile) -> str:
    return os.path.join(panels_dir(profile), "assets")


def panel_path(profile, panel_id: str) -> str:
    if not panel_id or not PANEL_ID_RE.match(panel_id):
        raise ValueError(f"非法的面板ID: {panel_id!r}")
    return os.path.join(panels_dir(profile), panel_id + ".json")


# ---------------------------------------------------------------- document build/normalize

def default_panel(profile, name: str = "", panel_id: str = "") -> dict:
    pid = panel_id or new_id("p")
    return {
        "schema": 1,
        "id": pid,
        "name": str(name or "新面板"),
        "project_id": getattr(profile, "id", ""),
        "canvas": dict(DEFAULT_CANVAS),
        "pages": [{"id": "pg1", "name": "页面1", "controls": []}],
        "updated_at": now_str(),
    }


def _num(v, default, lo=None, hi=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    if lo is not None and x < lo:
        x = lo
    if hi is not None and x > hi:
        x = hi
    return int(x) if float(x).is_integer() else round(x, 3)


def _bool(v, default=False):
    if v is None:
        return default
    return bool(v)


def _str(v, default="", maxlen=200):
    s = "" if v is None else str(v)
    return s[:maxlen]


def normalize_binding(b) -> Optional[dict]:
    if not isinstance(b, dict):
        return None
    msg = _str(b.get("msg"), "", 64).strip()
    sig = _str(b.get("signal"), "", 128).strip()
    if not msg and not sig:
        return None
    mode = str(b.get("mode") or "rw").strip().lower()
    if mode not in BINDING_MODES:
        mode = "rw"
    out = {"msg": msg, "signal": sig, "mode": mode}
    # 备注(中文/英文的信号名称说明), 可为空; 最长 60 字
    label = _str(b.get("label"), "", 60).strip()
    if label:
        out["label"] = label
    return out


def normalize_bindings(c: dict) -> List[dict]:
    """控件的信号绑定列表(支持一个控件绑定多个 DBC 信号, 同时发送):
    新格式 bindings:[{msg,signal,mode}, ...]；兼容旧格式 binding:{...}。
    去重(同 msg+signal 只保留首个)；空列表 = 未绑定。"""
    out: List[dict] = []
    seen = set()
    raw = c.get("bindings")
    if not isinstance(raw, list):
        # 兼容旧文档: binding 单对象 → bindings[1]
        b0 = normalize_binding(c.get("binding"))
        raw = [b0] if b0 else []
    for b in raw:
        nb = normalize_binding(b)
        if not nb:
            continue
        key = (nb["msg"], nb["signal"])
        if key in seen:
            continue
        seen.add(key)
        out.append(nb)
        if len(out) >= MAX_BINDINGS:
            break
    return out


def _vm_num_list(x) -> List[float]:
    """value/values 字段 → 数值列表(支持 "2,3" / "2-4" 写法)"""
    out: List[float] = []
    def push(v):
        if v is None or v == "":
            return
        if isinstance(v, str):
            for part in re.split(r"[,，;；]", v.strip()):
                m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*[-~～]\s*(-?\d+(?:\.\d+)?)\s*$", part)
                if m:
                    a, b = float(m.group(1)), float(m.group(2))
                    lo, hi = min(a, b), max(a, b)
                    if hi - lo <= 1000:
                        i = int(lo)
                        while i <= hi:
                            out.append(float(i))
                            i += 1
                else:
                    try:
                        out.append(float(part))
                    except ValueError:
                        pass
        else:
            try:
                out.append(float(v))
            except (TypeError, ValueError):
                pass
    push(x.get("value") if isinstance(x, dict) else None)
    if isinstance(x, dict):
        vv = x.get("values")
        if isinstance(vv, list):
            for e in vv:
                push(e)
        elif vv is not None:
            push(vv)
    return out


def normalize_value_map(vm) -> List[dict]:
    """规范化值表(valueMap): 保留 value/values/label/on/color/blink/src/msg/signal 字段。
    多值: value 单值 + 可选 values:[...]; 支持字符串 "2,3" / "2-4"。
    msg/signal: 该行匹配的信号(可选, 空=主绑定信号)。"""
    if not isinstance(vm, list):
        return []
    out: List[dict] = []
    for e in vm:
        if not isinstance(e, dict):
            continue
        vs = _vm_num_list(e)
        if not vs:
            continue
        ent = {"value": vs[0]}
        if len(vs) > 1:
            ent["values"] = vs[1:]
        if e.get("msg") and e.get("signal"):
            ent["msg"] = _str(e.get("msg"), "", 64)
            ent["signal"] = _str(e.get("signal"), "", 128)
        if e.get("label") is not None:
            ent["label"] = _str(e.get("label"), "", 60)
        if "on" in e:
            ent["on"] = _bool(e.get("on"), False)
        if e.get("color"):
            ent["color"] = _str(e.get("color"), "", 32)
        if e.get("blink"):
            ent["blink"] = True
        if e.get("src"):
            ent["src"] = _str(e.get("src"), "", 256)
        out.append(ent)
        if len(out) >= 200:
            break
    return out


def normalize_control(c: dict) -> dict:
    """规范化单个控件: 补齐默认属性, 校验类型/坐标/尺寸/绑定。"""
    if not isinstance(c, dict):
        raise ValueError("控件必须是对象")
    ctype = str(c.get("type") or "").strip()
    if ctype not in CONTROL_TYPES:
        raise ValueError(f"不支持的控件类型: {ctype!r}")
    d = CONTROL_DEFAULTS[ctype]
    props = dict(d.get("props") or {})
    raw_props = c.get("props")
    if isinstance(raw_props, dict):
        props.update(raw_props)
    # 值表(多值/闪烁/多状态图): 统一规范化
    if "valueMap" in props:
        props["valueMap"] = normalize_value_map(props.get("valueMap"))
    out = {
        "id": _str(c.get("id"), "", 64) or new_id("c"),
        "type": ctype,
        "name": _str(c.get("name"), ctype, 80) or ctype,
        "x": _num(c.get("x"), 0, 0, MAX_CANVAS),
        "y": _num(c.get("y"), 0, 0, MAX_CANVAS),
        "w": _num(c.get("w"), d["w"], 8, MAX_CANVAS),
        "h": _num(c.get("h"), d["h"], 8, MAX_CANVAS),
        "z": _num(c.get("z"), 0, 0, 100000),
        "locked": _bool(c.get("locked"), False),
        "visible": _bool(c.get("visible"), True),
        "bindings": normalize_bindings(c),
        "props": props,
    }
    return out


def normalize_panel(profile, doc: dict, *, panel_id: str = "") -> dict:
    """规范化面板文档(校验后), 返回新的 dict。非法输入抛 ValueError。"""
    if not isinstance(doc, dict):
        raise ValueError("面板文档必须是对象")
    pid = str(doc.get("id") or panel_id or "").strip()
    if pid and not PANEL_ID_RE.match(pid):
        raise ValueError(f"非法的面板ID: {pid!r}")
    if not pid:
        pid = new_id("p")
    name = _str(doc.get("name"), "未命名面板", 80).strip() or "未命名面板"
    canvas_in = doc.get("canvas") if isinstance(doc.get("canvas"), dict) else {}
    canvas = {
        "w": _num(canvas_in.get("w"), DEFAULT_CANVAS["w"], MIN_CANVAS, MAX_CANVAS),
        "h": _num(canvas_in.get("h"), DEFAULT_CANVAS["h"], MIN_CANVAS, MAX_CANVAS),
        "bg": _str(canvas_in.get("bg"), "", 64),
        "grid": _num(canvas_in.get("grid"), 8, 2, 100),
        "showGrid": _bool(canvas_in.get("showGrid"), True),
        "snap": _bool(canvas_in.get("snap"), True),
    }
    pages_in = doc.get("pages")
    if not isinstance(pages_in, list) or not pages_in:
        pages_in = [{"id": "pg1", "name": "页面1", "controls": []}]
    pages = []
    used_ids = set()
    for i, pg in enumerate(pages_in[:MAX_PAGES]):
        if not isinstance(pg, dict):
            continue
        pgid = _str(pg.get("id"), "", 64) or new_id("pg")
        pgname = _str(pg.get("name"), f"页面{i + 1}", 60).strip() or f"页面{i + 1}"
        controls_in = pg.get("controls") if isinstance(pg.get("controls"), list) else []
        controls = []
        for ci, c in enumerate(controls_in[:MAX_CONTROLS]):
            nc = normalize_control(c)
            # 控件ID去重
            base = nc["id"]
            n = 1
            while nc["id"] in used_ids:
                n += 1
                nc["id"] = f"{base}_{n}"
            used_ids.add(nc["id"])
            controls.append(nc)
        pages.append({"id": pgid, "name": pgname, "controls": controls})
    if not pages:
        pages = [{"id": "pg1", "name": "页面1", "controls": []}]
    return {
        "schema": 1,
        "id": pid,
        "name": name,
        "project_id": getattr(profile, "id", ""),
        "canvas": canvas,
        "pages": pages,
        "updated_at": now_str(),
    }


# ---------------------------------------------------------------- CRUD

def list_panels(profile) -> List[dict]:
    """面板列表(轻量摘要): id/name/updated_at/页数/控件数"""
    d = panels_dir(profile)
    out = []
    if not d or not os.path.isdir(d):
        return out
    for n in sorted(os.listdir(d)):
        if not n.endswith(".json") or not PANEL_ID_RE.match(n[:-5]):
            continue
        p = os.path.join(d, n)
        try:
            with open(p, encoding="utf-8") as f:
                doc = json.load(f)
            pages = doc.get("pages") or []
            nctl = sum(len((pg.get("controls") or [])) for pg in pages
                       if isinstance(pg, dict))
            out.append({
                "id": doc.get("id") or n[:-5],
                "name": str(doc.get("name") or n[:-5]),
                "updated_at": str(doc.get("updated_at") or ""),
                "pages": len(pages), "controls": nctl,
            })
        except Exception as e:                    # noqa: BLE001
            log.warning("读取面板失败(%s): %s", p, e)
    out.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return out


def load_panel(profile, panel_id: str) -> dict:
    p = panel_path(profile, panel_id)
    if not os.path.isfile(p):
        raise FileNotFoundError(f"面板不存在: {panel_id}")
    with open(p, encoding="utf-8") as f:
        doc = json.load(f)
    return normalize_panel(profile, doc, panel_id=panel_id)


def save_panel(profile, doc: dict) -> dict:
    """保存(新建/覆盖): 规范化 → 原子写盘 → 返回完整文档。"""
    norm = normalize_panel(profile, doc)
    d = panels_dir(profile)
    os.makedirs(d, exist_ok=True)
    p = panel_path(profile, norm["id"])
    _rt.atomic_write_json(p, norm, indent=1)
    # 同步 id/name
    exists = os.path.isfile(p)
    if exists and norm.get("name"):
        pass
    return norm


def delete_panel(profile, panel_id: str) -> bool:
    p = panel_path(profile, panel_id)
    try:
        os.remove(p)
        return True
    except FileNotFoundError:
        return False


def duplicate_panel(profile, panel_id: str, name: str = "") -> dict:
    src = load_panel(profile, panel_id)
    doc = copy.deepcopy(src)
    doc["id"] = new_id("p")
    doc["name"] = (name or "").strip() or (src.get("name", "面板") + " 副本")
    doc["updated_at"] = now_str()
    # 重新生成控件ID(避免跨面板冲突)
    for pg in doc.get("pages", []):
        pg["id"] = new_id("pg")
        for c in pg.get("controls", []):
            c["id"] = new_id("c")
    return save_panel(profile, doc)


def save_asset(profile, filename: str, payload: bytes) -> str:
    """保存面板图片资源 → 返回相对路径 panels/assets/<name> 的资源名"""
    if not payload:
        raise ValueError("空文件")
    if len(payload) > 2 * 1024 * 1024:
        raise ValueError("图片过大(>2MB)")
    fname = _rt.sanitize_upload_name(filename, "image.png")
    ext = os.path.splitext(fname)[1].lower()
    if ext not in ASSET_EXTS:
        raise ValueError("仅支持图片: " + "/".join(ASSET_EXTS))
    stem = re.sub(r"[^A-Za-z0-9_\-]+", "_", os.path.splitext(fname)[0])[:48] or "image"
    name = f"{stem}_{uuid.uuid4().hex[:8]}{ext}"
    if not ASSET_RE.match(name):
        name = f"image_{uuid.uuid4().hex[:8]}{ext}"
    d = assets_dir(profile)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name), "wb") as f:
        f.write(payload)
    return name


def asset_path(profile, name: str) -> Optional[str]:
    if not name or not ASSET_RE.match(name):
        return None
    p = os.path.join(assets_dir(profile), name)
    return p if os.path.isfile(p) else None


# ---------------------------------------------------------------- 工程文件(.zcp/.zpo)

PROJECT_FORMATS = (".zcp", ".zpo")
EXPORT_MAGIC = "ic_autotest_panel_project"


def export_envelope(panel: dict, fmt: str = "zcp") -> dict:
    """面板文档 → 工程文件内容(JSON 结构, 兼容 ZXDoc .zcp/.zpo 都是 JSON 文本)。"""
    fmt = (fmt or "zcp").lower().lstrip(".")
    if fmt not in ("zcp", "zpo"):
        fmt = "zcp"
    return {
        "magic": EXPORT_MAGIC,
        "format": fmt,
        "version": 1,
        "exported_at": now_str(),
        "panel": panel,
    }


def export_panel_text(panel: dict, fmt: str = "zcp", indent: int = 1) -> str:
    """导出为 .zcp/.zpo 文本: 外层工程信封 + 面板文档(同 ZXDoc .zcp 是 JSON 文本)。"""
    return json.dumps(export_envelope(panel, fmt), ensure_ascii=False,
                      indent=indent)


def parse_panel_file(text: str) -> dict:
    """解析工程文件(.zcp/.zpo/.json) → 返回原始 panel dict(未规范化)。
    兼容: ① 本平台导出信封 {magic, format, panel}{...};
          ② 裸面板文档 {schema, pages:[...]};
          ③ ZXDoc .zcp: {subWindows:[{windowType:"Panel Window", details:{panelControls:[...]}}]}
             — 仅提取 Panel Window 控件结构(信号 sgl 无法直接映射为项目信号, 保留未绑定)。"""
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8", errors="replace")
    try:
        data = json.loads(text.lstrip("﻿"))
    except Exception as e:                        # noqa: BLE001
        raise ValueError(f"工程文件不是有效的 JSON: {e}")
    if not isinstance(data, dict):
        raise ValueError("工程文件内容必须是 JSON 对象")
    # ① 本平台信封
    if data.get("magic") == EXPORT_MAGIC and isinstance(data.get("panel"), dict):
        return data["panel"]
    # ② 裸面板文档
    if isinstance(data.get("pages"), list):
        return data
    # ③ ZXDoc .zcp: 从 subWindows 里提取 Panel Window
    sw = data.get("subWindows")
    if isinstance(sw, list):
        pages = []
        for w in sw:
            if not isinstance(w, dict):
                continue
            if str(w.get("windowType") or "") != "Panel Window":
                continue
            det = w.get("details") or {}
            ctrls = det.get("panelControls") if isinstance(det, dict) else None
            if not isinstance(ctrls, list):
                continue
            page_ctrls = []
            for pc in ctrls:
                if not isinstance(pc, dict):
                    continue
                t = _zcp_type_to_panel_type(pc.get("typeName") or pc.get("type"))
                if not t:
                    continue
                page_ctrls.append({
                    "id": new_id("c"),
                    "type": t,
                    "name": _str(pc.get("name"), t, 80),
                    "x": _num(pc.get("x"), 0, 0, MAX_CANVAS),
                    "y": _num(pc.get("y"), 0, 0, MAX_CANVAS),
                    "w": _num(pc.get("width"), CONTROL_DEFAULTS[t]["w"], 8, MAX_CANVAS),
                    "h": _num(pc.get("height"), CONTROL_DEFAULTS[t]["h"], 8, MAX_CANVAS),
                    "props": {k: pc[k] for k in ("text", "pressedValue", "releasedValue")
                              if k in pc},
                })
            pages.append({"id": f"pg{len(pages) + 1}",
                          "name": _str(w.get("name"), f"页面{len(pages) + 1}", 60),
                          "controls": page_ctrls})
        if pages:
            name = ""
            for w in sw:
                if isinstance(w, dict) and str(w.get("windowType") or "") == "Panel Window":
                    name = _str(w.get("name"), "", 80)
                    break
            doc = {"schema": 1, "name": name or "zcp 导入面板", "pages": pages}
            return doc
    raise ValueError("无法识别的工程文件格式(需为本平台导出的 .zcp/.zpo 或 ZXDoc .zcp)")


# ZXDoc 控件 typeName → 本平台控件 type(简化映射)
_ZCP_TYPENAME_MAP = {
    "BUTTON": "button", "TRIGGERBUTTON": "trigger",
    "STATEBUTTON": "statebtn", "SWITCH": "switch", "SLIDER": "slider",
    "EDIT": "numinput", "NUMINPUT": "numinput", "FLOATINPUT": "numinput",
    "INTINPUT": "numinput", "COMBO": "combo", "CHECKBOX": "checkbox",
    "RADIOBUTTON": "radiogroup", "RADIOGROUP": "radiogroup",
    "PROGRESS": "progress", "PROGRESSBAR": "progress",
    "GAUGE": "gauge", "LED": "led", "IMAGE": "image", "LABEL": "label",
    "STATICTEXT": "label", "TEXT": "label", "CLOCK": "label",
    "GROUPBOX": "group", "GROUP": "group", "TAB": "tabs", "TABS": "tabs",
}


def _zcp_type_to_panel_type(t) -> str:
    s = str(t or "").strip().upper().replace(" ", "").replace("_", "")
    if s in _ZCP_TYPENAME_MAP:
        return _ZCP_TYPENAME_MAP[s]
    if s.isdigit():                               # ZXDoc 数字 type(6=BUTTON 等)
        num_map = {"6": "button", "1": "label", "2": "gauge"}
        return num_map.get(s, "")
    return ""


def import_panel_text(profile, text, *, name: str = "",
                      as_new_id: bool = True) -> dict:
    """导入工程文件文本 → 保存为新面板 → 返回规范化文档。
    as_new_id=True: 总是分配新的面板 id(避免与已有工程冲突)。"""
    raw = parse_panel_file(text)
    doc = dict(raw) if isinstance(raw, dict) else {}
    if name:
        doc["name"] = name
    if as_new_id or not doc.get("id"):
        doc["id"] = new_id("p")
        # 名称重复时追加序号
        base = str(doc.get("name") or "导入面板").strip() or "导入面板"
        existing = {p.get("name", "") for p in list_panels(profile)}
        nm = base
        i = 2
        while nm in existing:
            nm = f"{base} ({i})"
            i += 1
        doc["name"] = nm
    saved = save_panel(profile, doc)
    return saved



def find_control_ids(doc: dict) -> Dict[str, tuple]:
    """({control_id: (page_id, control)}, ...)"""
    out = {}
    for pg in doc.get("pages", []):
        for c in pg.get("controls", []):
            out[c.get("id", "")] = (pg.get("id", ""), c)
    return out

# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 项目档案 (Project Profile)
==============================================
把原先散落在代码里的"徐工 E20 项目数据"(信号别名 ALIAS / CAN矩阵 can_matrix.json /
弹窗库 popup_db.py / 模块白名单) 抽象为"项目档案":

    projects/registry.yaml          # 项目列表 + active
    projects/<id>/project.yaml      # 项目配置(数据源开关/模块清单/can覆盖/保留策略)
    projects/<id>/aliases.yaml      # 信号别名
    projects/<id>/matrix.json       # CAN矩阵(上传/解析产物)
    projects/<id>/dbc/active.dbc    # 当前DBC(持久化, 重启不丢)
    projects/<id>/popup_rules.yaml  # 弹窗规则
    projects/<id>/conversion.yaml   # 转换规则(阈值/单位/步骤规则)
    projects/<id>/{cases,reports,uploads,runtime,overrides.yaml}

现有徐工数据以 storage_mode=legacy 的档案(xcmg_e20)引用根目录既有文件,
不搬动历史数据; 若 projects/ 不存在, load_project 会合成内存态 legacy 档案,
保证服务在未迁移时也能照常启动。

所有加载函数按文件 mtime 缓存, 修改文件/上传后自动失效。
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import yaml

import runtime as _rt

log = logging.getLogger("ic_popup.profile")

LEGACY_PROJECT_ID = "xcmg_e20"
LEGACY_PROJECT_NAME = "徐工新能源 E20 座舱域"
LEGACY_MODULE_WHITELIST = [
    "IC指示灯及报警灯", "IC报警弹窗", "IC报警音", "IC菜单设置", "IC常显",
    "电源管理", "IC智能驾驶", "IC自检和开机动画", "IC量表", "IC多屏互动",
]

# 伴随持续发送报文(background_tx)默认规则: 测试 IC常显 模块"充电界面"时,
# 需同时持续发送网关 NM 报文 0x18FFA0D0(CCU_NM, 500ms周期)
DEFAULT_BACKGROUND_TX = [
    {"match": {"module": "IC常显", "name_contains": "充电界面"},
     "msgs": ["MSG_18FFA0D0"]},
]

PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,39}$")


# ---------------------------------------------------------------- profile

@dataclass
class ProjectProfile:
    id: str
    name: str
    storage_mode: str                 # legacy | project
    data_root: str
    paths: _rt.RuntimePaths
    raw: dict = field(default_factory=dict)   # project.yaml 原文

    # ---- 配置快捷访问 ----
    @property
    def sources(self) -> dict:
        return self.raw.get("sources") or {}

    @property
    def modules_cfg(self) -> dict:
        return self.raw.get("modules") or {}

    @property
    def can(self) -> dict:
        return self.raw.get("can") or {}

    @property
    def retention(self) -> dict:
        r = ((self.raw.get("report") or {}).get("retention") or {})
        return {"keep_last": int(r.get("keep_last", 0) or 0),
                "max_total_mb": float(r.get("max_total_mb", 0) or 0)}

    @property
    def import_cfg(self) -> dict:
        im = self.raw.get("import") or {}
        try:
            ks = int(im.get("keep_snapshots", 1))
        except (TypeError, ValueError):
            ks = 1
        # 默认不丢弃纯人工步骤用例(如"车外温度": 车辆冷启动/稳定显示范围/分辨率),
        # 这类用例在平台中按原始步骤/期望展示并可由测试员逐步骤人工判定
        return {"only_simulatable": bool(im.get("only_simulatable", False)),
                "keep_snapshots": max(0, ks)}

    @property
    def module_whitelist(self) -> list:
        """空列表 = 不限制(显示全部模块)"""
        return list(self.modules_cfg.get("whitelist") or [])

    @property
    def module_order(self) -> list:
        return list(self.modules_cfg.get("order") or [])

    # ---- 路径快捷访问 ----
    def __getattr__(self, item):
        paths = self.__dict__.get("paths")
        if paths is not None and hasattr(paths, item):
            return getattr(paths, item)
        raise AttributeError(item)

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name,
                "storage_mode": self.storage_mode,
                "module_whitelist": self.module_whitelist,
                "dbc": self.sources.get("dbc", ""),
                "dbc_info": self.raw.get("dbc_info") or {},
                "matrix_info": self.raw.get("matrix_info") or {}}

    # 源文件解析(相对项目目录/数据根)
    def resolve_source(self, rel: str) -> Optional[str]:
        if not rel:
            return None
        if rel.startswith("builtin:"):
            return _rt.resource_path("src", rel.split(":", 1)[1])
        if os.path.isabs(rel):
            return rel
        base = (self.data_root if self.storage_mode == "legacy"
                else self.project_dir)
        cand = os.path.join(base, rel)
        if os.path.exists(cand):
            return cand
        alt = os.path.join(self.project_dir, rel)
        return alt if os.path.exists(alt) else cand


# ---------------------------------------------------------------- registry

def _projects_root(data_root: str) -> str:
    return os.path.join(os.path.abspath(data_root), "projects")


def registry_path(data_root: str) -> str:
    return os.path.join(_projects_root(data_root), "registry.yaml")


def _default_legacy_project_yaml() -> dict:
    return {
        "schema_version": 1,
        "id": LEGACY_PROJECT_ID,
        "name": LEGACY_PROJECT_NAME,
        "storage_mode": "legacy",
        "legacy": {
            "cases_dir": "cases",
            "overrides": "config/signal_overrides.yaml",
            "uploads_dir": "uploads",
        },
        "sources": {
            "use_builtin_aliases": True,
            "use_builtin_matrix": True,
            "use_builtin_popup_db": True,
        },
        "modules": {
            "whitelist": list(LEGACY_MODULE_WHITELIST),
            "order": list(LEGACY_MODULE_WHITELIST),
        },
        "background_tx": [dict(r) for r in DEFAULT_BACKGROUND_TX],
        "report": {"retention": {"keep_last": 0, "max_total_mb": 0}},
        "import": {"only_simulatable": False, "keep_snapshots": 0},
    }


def _default_registry() -> dict:
    return {
        "schema_version": 1,
        "active": LEGACY_PROJECT_ID,
        "default": LEGACY_PROJECT_ID,
        "projects": {
            LEGACY_PROJECT_ID: {"name": LEGACY_PROJECT_NAME, "dir": LEGACY_PROJECT_ID},
        },
    }


def _discover_projects(data_root: str, reg: dict) -> list:
    """自动发现 projects/<dir>/project.yaml 存在但未在 registry 登记的档案
    (手动拷入项目目录时无需手工改 registry)"""
    added = []
    root = _projects_root(data_root)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return added
    projs = reg.setdefault("projects", {})
    for d in names:
        if d.startswith(".") or d == "_tmp":
            continue
        pyaml = os.path.join(root, d, "project.yaml")
        if not os.path.isfile(pyaml):
            continue
        if d in projs:
            continue
        if any(isinstance(v, dict) and (v.get("dir") or k) == d
               for k, v in projs.items()):
            continue
        name = d
        try:
            with open(pyaml, encoding="utf-8") as f:
                doc = yaml.safe_load(f) or {}
            name = doc.get("name") or d
        except Exception:                         # noqa: BLE001
            pass
        projs[d] = {"name": name, "dir": d}
        added.append(d)
    return added


def read_registry(data_root: str) -> dict:
    """读取 registry; 不存在时返回内存态默认 registry(不落盘);
    自动补入 projects/*/project.yaml 存在但未登记的档案目录"""
    p = registry_path(data_root)
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if isinstance(data, dict) and isinstance(data.get("projects"), dict) \
                    and data["projects"]:
                data.setdefault("default", next(iter(data["projects"])))
                data.setdefault("active", data["default"])
                _discover_projects(data_root, data)
                return data
        except Exception as e:                    # noqa: BLE001
            log.warning("读取项目注册表失败(%s): %s", p, e)
    reg = _default_registry()
    _discover_projects(data_root, reg)
    return reg


def ensure_registry(data_root: str) -> dict:
    """幂等: 确保 registry.yaml 与 legacy 项目档案存在(首次启动/迁移时落盘)"""
    data_root = os.path.abspath(data_root)
    p = registry_path(data_root)
    reg = read_registry(data_root)                # 含自动发现的项目
    # 始终以最新(含自动发现的项目)原子写回注册表
    _rt.atomic_write_yaml(p, reg,
                          header="# IC_AUTOTEST 项目注册表(active=当前项目)\n")
    # legacy 项目档案
    lp = os.path.join(_projects_root(data_root), LEGACY_PROJECT_ID, "project.yaml")
    if not os.path.isfile(lp):
        _rt.atomic_write_yaml(lp, _default_legacy_project_yaml(),
                              header="# 徐工 E20(默认项目) - 引用既有根目录数据\n")
    return reg


def list_projects(data_root: str) -> List[dict]:
    reg = read_registry(data_root)
    out = []
    for pid, ent in reg.get("projects", {}).items():
        ent = ent if isinstance(ent, dict) else {}
        out.append({"id": pid, "name": ent.get("name", pid),
                    "active": pid == reg.get("active")})
    return out


def get_active_project_id(data_root: str) -> str:
    return read_registry(data_root).get("active") or LEGACY_PROJECT_ID


def set_active_project(data_root: str, project_id: str) -> dict:
    data_root = os.path.abspath(data_root)
    reg = read_registry(data_root)
    if project_id not in reg.get("projects", {}):
        raise ValueError(f"项目不存在: {project_id}")
    with _rt.file_lock(registry_path(data_root)):
        reg = read_registry(data_root)
        if project_id not in reg.get("projects", {}):
            raise ValueError(f"项目不存在: {project_id}")
        reg["active"] = project_id
        _rt.atomic_write_yaml(registry_path(data_root), reg,
                              header="# IC_AUTOTEST 项目注册表(active=当前项目)\n")
    invalidate_profile_cache()
    return reg


def create_project(data_root: str, project_id: str, name: str = "") -> ProjectProfile:
    data_root = os.path.abspath(data_root)
    project_id = (project_id or "").strip()
    if not PROJECT_ID_RE.match(project_id):
        raise ValueError("项目ID只能包含字母/数字/下划线/短横线, 且不超过40字符")
    ensure_registry(data_root)
    reg = read_registry(data_root)
    if project_id in reg.get("projects", {}):
        raise ValueError(f"项目已存在: {project_id}")
    pdir = os.path.join(_projects_root(data_root), project_id)
    for sub in ("cases/archive", "reports/shots", "uploads",
                "runtime/precheck", "dbc"):
        os.makedirs(os.path.join(pdir, sub), exist_ok=True)
    doc = {
        "schema_version": 1,
        "id": project_id,
        "name": name or project_id,
        "storage_mode": "project",
        "sources": {
            "aliases": "aliases.yaml",
            "matrix": "matrix.json",
            "dbc": "dbc/active.dbc",
            "popup_rules": "popup_rules.yaml",
            "conversion_rules": "conversion.yaml",
            "use_builtin_aliases": False,
            "use_builtin_matrix": False,
            "use_builtin_popup_db": False,
        },
        "modules": {"whitelist": [], "order": []},
        "background_tx": [],
        "report": {"retention": {"keep_last": 200, "max_total_mb": 2048}},
        "import": {"only_simulatable": False, "keep_snapshots": 1},
    }
    _rt.atomic_write_yaml(os.path.join(pdir, "project.yaml"), doc,
                          header=f"# 项目档案: {name or project_id}\n")
    with _rt.file_lock(registry_path(data_root)):
        reg = read_registry(data_root)
        reg.setdefault("projects", {})[project_id] = {
            "name": name or project_id, "dir": project_id}
        _rt.atomic_write_yaml(registry_path(data_root), reg,
                              header="# IC_AUTOTEST 项目注册表(active=当前项目)\n")
    invalidate_profile_cache()
    return load_project(project_id, data_root, refresh=True)


# ---------------------------------------------------------------- load project

_PROFILE_CACHE: Dict[Tuple[str, str], Tuple[tuple, ProjectProfile]] = {}
_PROFILE_LOCK = threading.RLock()


def _profile_sig(data_root: str, project_id: str) -> tuple:
    """缓存签名: registry + project.yaml 的 mtime/size"""
    sig = []
    for p in (registry_path(data_root),
              os.path.join(_projects_root(data_root), project_id, "project.yaml")):
        try:
            st = os.stat(p)
            sig.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((p, None, None))
    return tuple(sig)


def invalidate_profile_cache(project_dir: Optional[str] = None) -> None:
    with _PROFILE_LOCK:
        if project_dir is None:
            _PROFILE_CACHE.clear()
        else:
            d = os.path.abspath(project_dir).lower()
            for k in list(_PROFILE_CACHE.keys()):
                if _PROFILE_CACHE[k][1].project_dir.lower() == d:
                    _PROFILE_CACHE.pop(k, None)
    # 派生缓存
    for cache in (_ALIAS_CACHE, _MATRIX_CACHE, _DBC_CACHE, _RULES_CACHE,
                  _MSGDEF_CACHE, _SIMRULES_CACHE):
        cache.clear()


def load_project(project_id: Optional[str] = None,
                 data_root: Optional[str] = None,
                 refresh: bool = False) -> ProjectProfile:
    data_root = os.path.abspath(data_root or _rt.DEFAULT_DATA_ROOT)
    reg = read_registry(data_root)
    pid = project_id or reg.get("active") or LEGACY_PROJECT_ID
    key = (data_root.lower(), pid)
    sig = _profile_sig(data_root, pid)
    with _PROFILE_LOCK:
        hit = _PROFILE_CACHE.get(key)
        if hit and not refresh and hit[0] == sig:
            return hit[1]
    ent = reg.get("projects", {}).get(pid)
    if ent is None:
        if pid == LEGACY_PROJECT_ID:
            ent = {"name": LEGACY_PROJECT_NAME, "dir": pid}
        else:
            raise ValueError(f"项目不存在: {pid}")
    pdir = os.path.join(_projects_root(data_root),
                        (ent or {}).get("dir") or pid)
    pyaml = os.path.join(pdir, "project.yaml")
    raw = None
    if os.path.isfile(pyaml):
        try:
            raw = yaml.safe_load(open(pyaml, encoding="utf-8")) or {}
        except Exception as e:                    # noqa: BLE001
            log.warning("读取项目档案失败(%s): %s", pyaml, e)
    if raw is None:
        raw = _default_legacy_project_yaml() if pid == LEGACY_PROJECT_ID \
            else {"schema_version": 1, "id": pid,
                  "name": (ent or {}).get("name", pid), "storage_mode": "project"}
    mode = raw.get("storage_mode") or ("legacy" if pid == LEGACY_PROJECT_ID
                                       else "project")
    paths = _rt.build_paths(data_root, pid, mode,
                            base=pdir if mode != "legacy" else None,
                            legacy=raw.get("legacy"))
    prof = ProjectProfile(id=pid, name=raw.get("name") or pid,
                          storage_mode=mode, data_root=data_root,
                          paths=paths, raw=raw)
    with _PROFILE_LOCK:
        _PROFILE_CACHE[key] = (sig, prof)
    return prof


# ---------------------------------------------------------------- source loaders

def _builtin_aliases() -> dict:
    try:
        from generate_from_xlsx import ALIAS
        return dict(ALIAS)
    except Exception:                             # noqa: BLE001
        return {}


def _builtin_matrix() -> dict:
    p = _rt.resource_path("src", "can_matrix.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:                             # noqa: BLE001
        return {"messages": {}, "signal_index": {}}


def _builtin_popup_db():
    try:
        import popup_db
        return popup_db
    except Exception:                             # noqa: BLE001
        return None


def _norm_mid(mid: str) -> str:
    """'0x18f345d0' / '18F345D0' / 'MSG_18F345D0' → '0x18F345D0'"""
    t = str(mid or "").strip()
    if t.upper().startswith("MSG_"):
        t = t[4:]
    t = t[2:] if t.lower().startswith("0x") else t
    return "0x" + t.upper()


_ALIAS_CACHE: Dict[tuple, dict] = {}


def load_aliases(profile: ProjectProfile) -> Dict[str, Tuple[str, str]]:
    """信号别名 {用例写法: (真实信号名, '0x报文ID')}"""
    use_builtin = bool(profile.sources.get("use_builtin_aliases"))
    path = profile.resolve_source(profile.sources.get("aliases") or "aliases.yaml")
    sig = (profile.id, use_builtin,
           (os.stat(path).st_mtime_ns, os.stat(path).st_size)
           if path and os.path.isfile(path) else None)
    hit = _ALIAS_CACHE.get(sig)
    if hit is not None:
        return dict(hit)
    out: Dict[str, Tuple[str, str]] = {}
    if use_builtin:
        out.update(_builtin_aliases())
    if path and os.path.isfile(path):
        try:
            data = yaml.safe_load(open(path, encoding="utf-8")) or {}
            raw = data.get("aliases") if isinstance(data, dict) else None
            raw = raw if isinstance(raw, dict) else (data if isinstance(data, dict) else {})
            for k, v in raw.items():
                if not isinstance(k, str):
                    continue
                if isinstance(v, dict):
                    real = v.get("signal") or v.get("real") or k
                    mid = v.get("msg_id") or v.get("msg") or v.get("id") or ""
                    if mid:
                        out[k] = (str(real), _norm_mid(mid))
                    else:
                        out[k] = (str(real), "")
                elif isinstance(v, (list, tuple)) and len(v) >= 2:
                    out[k] = (str(v[0]), _norm_mid(v[1]) if v[1] else "")
                elif isinstance(v, str):
                    out[k] = (v, "")
        except Exception as e:                    # noqa: BLE001
            log.warning("读取信号别名失败(%s): %s", path, e)
    _ALIAS_CACHE[sig] = out
    return dict(out)


_MATRIX_CACHE: Dict[tuple, dict] = {}


def load_matrix(profile: ProjectProfile) -> dict:
    """项目CAN矩阵 {"messages": {...}, "signal_index": {...}}"""
    src = profile.sources.get("matrix")
    use_builtin = bool(profile.sources.get("use_builtin_matrix"))
    path = None
    if src:
        cand = profile.resolve_source(src)
        if cand and os.path.isfile(cand):
            path = cand
    if path is None and use_builtin:
        path = _rt.resource_path("src", "can_matrix.json")
    if path is None and os.path.isfile(profile.matrix_path):
        path = profile.matrix_path
    sig = (path, os.stat(path).st_mtime_ns if path else None)
    hit = _MATRIX_CACHE.get(sig)
    if hit is not None:
        return hit
    if not path:
        data = {"messages": {}, "signal_index": {}}
    else:
        try:
            data = json.load(open(path, encoding="utf-8")) or {}
        except Exception as e:                    # noqa: BLE001
            log.warning("读取CAN矩阵失败(%s): %s", path, e)
            data = {"messages": {}, "signal_index": {}}
    data.setdefault("messages", {})
    data.setdefault("signal_index", {})
    if not data["signal_index"]:
        idx = {}
        for mn, md in data["messages"].items():
            for sn in (md.get("signals") or {}):
                idx.setdefault(sn, mn)
        data["signal_index"] = idx
    _MATRIX_CACHE[sig] = data
    return data


_DBC_CACHE: Dict[tuple, object] = {}


def load_dbc(profile: ProjectProfile):
    """项目当前DBC(DbcDatabase) — 未上传/解析失败返回 None"""
    src = profile.sources.get("dbc") or "dbc/active.dbc"
    path = profile.resolve_source(src)
    if not path or not os.path.isfile(path):
        path = profile.paths.dbc_dir + os.sep + "active.dbc"
        if not os.path.isfile(path):
            return None
    st = os.stat(path)
    sig = (path, st.st_mtime_ns, st.st_size)
    if sig in _DBC_CACHE:
        return _DBC_CACHE[sig]
    try:
        from dbc_importer import parse_dbc
        db = parse_dbc(path)
    except Exception as e:                        # noqa: BLE001
        log.warning("DBC解析失败(%s): %s", path, e)
        db = None
    _DBC_CACHE[sig] = db
    return db


_RULES_CACHE: Dict[tuple, dict] = {}


def load_popup_rules(profile: ProjectProfile) -> dict:
    """弹窗规则 {key: {trigger,text,duration_ms,...}} (builtin可选 + 项目文件)"""
    use_builtin = bool(profile.sources.get("use_builtin_popup_db"))
    path = profile.resolve_source(profile.sources.get("popup_rules")
                                  or "popup_rules.yaml")
    sig = (profile.id, use_builtin,
           (os.stat(path).st_mtime_ns, os.stat(path).st_size)
           if path and os.path.isfile(path) else None)
    hit = _RULES_CACHE.get(sig)
    if hit is not None:
        return hit
    out: dict = {}
    if use_builtin:
        db = _builtin_popup_db()
        if db is not None:
            out.update(getattr(db, "POPUP_RULES", {}) or {})
    if path and os.path.isfile(path):
        try:
            data = yaml.safe_load(open(path, encoding="utf-8")) or {}
            raw = data.get("rules") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                for k, r in raw.items():
                    if isinstance(r, dict):
                        out[str(k)] = r
        except Exception as e:                    # noqa: BLE001
            log.warning("读取弹窗规则失败(%s): %s", path, e)
    _RULES_CACHE[sig] = out
    return out


_MSGDEF_CACHE: Dict[tuple, dict] = {}


def _raw_msgdefs(profile: ProjectProfile) -> Dict[str, dict]:
    """合并报文定义(纯dict, 便于缓存/合并):
    优先级: builtin popup_db 基底 → 项目矩阵 覆盖/新增 → 项目DBC 覆盖/新增
    报文名统一为 MSG_<8位hex大写>"""
    use_builtin = bool(profile.sources.get("use_builtin_popup_db"))
    matrix = load_matrix(profile)
    dbc = load_dbc(profile)
    mtx_path = profile.resolve_source(profile.sources.get("matrix") or "")
    sig = (profile.id, use_builtin,
           (os.stat(mtx_path).st_mtime_ns, os.stat(mtx_path).st_size)
           if mtx_path and os.path.isfile(mtx_path) else None,
           id(dbc))
    hit = _MSGDEF_CACHE.get(sig)
    if hit is not None:
        return hit
    out: Dict[str, dict] = {}

    def _put(name: str, msg_id: int, cycle_ms, dlc, sigs: Dict[str, dict]):
        ent = out.setdefault(name, {"name": name, "msg_id": msg_id,
                                    "cycle_ms": cycle_ms or 100,
                                    "dlc": dlc or 8, "signals": {}})
        if cycle_ms:
            ent["cycle_ms"] = int(cycle_ms)
        if dlc:
            ent["dlc"] = int(dlc)
        ent["signals"].update(sigs)

    if use_builtin:
        db = _builtin_popup_db()
        if db is not None:
            for name, m in (getattr(db, "MESSAGES", {}) or {}).items():
                sigs = {sn: {"start_bit": sd.start_bit, "length": sd.length,
                             "scale": sd.scale, "offset": sd.offset,
                             "init": sd.init} for sn, sd in m.signals.items()}
                _put(name, m.msg_id, m.cycle_ms, m.dlc, sigs)
    # 矩阵
    for mn, md in (matrix.get("messages") or {}).items():
        try:
            fid = int(str(md.get("msg_id", "0x0")), 16)
        except ValueError:
            continue
        name = f"MSG_{fid:08X}"
        sigs = {}
        for sn, sd in (md.get("signals") or {}).items():
            ent = {"start_bit": int(sd.get("start_bit", 0)),
                   "length": int(sd.get("length", 1)),
                   "scale": float(sd.get("scale", 1.0) or 1.0),
                   "offset": float(sd.get("offset", 0.0) or 0.0),
                   "init": sd.get("init", 0)}
            # 展示元信息(矩阵 json 原样保留; xlsx 解析器产出时同样可用)
            if sd.get("unit"):
                ent["unit"] = str(sd["unit"])
            if sd.get("min") is not None:
                ent["min"] = sd["min"]
            if sd.get("max") is not None:
                ent["max"] = sd["max"]
            if sd.get("choices"):
                ent["choices"] = dict(sd["choices"])
            if sd.get("is_signed"):
                ent["is_signed"] = True
            if sd.get("byte_order"):
                ent["byte_order"] = str(sd["byte_order"])
            sigs[sn] = ent
        _put(name, fid, md.get("cycle_ms"), md.get("dlc"), sigs)
    # DBC
    if dbc is not None:
        for m in dbc.messages.values():
            name = f"MSG_{m.frame_id:08X}"
            sigs = {}
            for sn, sd in m.signals.items():
                ent = {"start_bit": sd.start_bit, "length": sd.length,
                       "scale": float(sd.scale or 1.0),
                       "offset": float(sd.offset or 0.0),
                       "init": 0}
                # 面板/曲线用的展示元信息(单位/范围/值表/有符号/位序)
                if getattr(sd, "unit", ""):
                    ent["unit"] = sd.unit
                if getattr(sd, "minimum", None) is not None:
                    ent["min"] = sd.minimum
                if getattr(sd, "maximum", None) is not None:
                    ent["max"] = sd.maximum
                if getattr(sd, "choices", None):
                    ent["choices"] = dict(sd.choices)
                if getattr(sd, "is_signed", False):
                    ent["is_signed"] = True
                bo = getattr(sd, "byte_order", "")
                if bo and bo != "little_endian":
                    ent["byte_order"] = bo
                sigs[sn] = ent
            _put(name, m.frame_id, m.cycle_ms, m.dlc, sigs)
    _MSGDEF_CACHE[sig] = out
    return out


def load_message_defs(profile: ProjectProfile) -> dict:
    """报文定义 dict[str, MessageDef] (main.py 启动注册用)"""
    from can_interface import MessageDef, SignalDef
    raw = _raw_msgdefs(profile)
    out = {}
    for name, d in raw.items():
        sigs = {sn: SignalDef(start_bit=int(sd["start_bit"]),
                              length=int(sd["length"]),
                              scale=float(sd["scale"]),
                              offset=float(sd["offset"]),
                              init=sd.get("init", 0))
                for sn, sd in d["signals"].items()}
        out[name] = MessageDef(name=name, msg_id=int(d["msg_id"]),
                               cycle_ms=int(d.get("cycle_ms") or 100),
                               signals=sigs, dlc=int(d.get("dlc") or 8))
    return out


def resolve_message_yaml(profile: ProjectProfile, msg_name: str) -> Optional[dict]:
    """按报文名(MSG_XXXXXXXX)从项目 矩阵/DBC 生成 yaml messages 段定义"""
    if not msg_name or not str(msg_name).startswith("MSG_"):
        return None
    d = _raw_msgdefs(profile).get(msg_name)
    if not d:
        return None
    return {
        "name": msg_name,
        "msg_id": f"0x{int(d['msg_id']):08X}",
        "cycle_ms": int(d.get("cycle_ms") or 100),
        "dlc": int(d.get("dlc") or 8),
        "signals": [{"name": sn, "start_bit": sd["start_bit"],
                     "length": sd["length"], "scale": sd["scale"],
                     "offset": sd["offset"], "init": sd.get("init", 0)}
                    for sn, sd in d["signals"].items()],
    }


def signal_meta(profile: ProjectProfile, msg_name: str, sig_name: str) -> Optional[dict]:
    """信号元信息(start_bit/length/scale/offset), 无则 None"""
    d = _raw_msgdefs(profile).get(msg_name or "")
    if not d:
        return None
    sd = d["signals"].get(sig_name)
    return dict(sd) if sd else None


_SIMRULES_CACHE: Dict[tuple, dict] = {}


def load_sim_rules(profile: ProjectProfile) -> dict:
    """simulator 策略表: 同 popup_db.rules_for_simulator 结构, 周期取项目报文定义"""
    rules = load_popup_rules(profile)
    defs = _raw_msgdefs(profile)
    sig = (profile.id, id(rules), tuple(sorted((k, v.get("cycle_ms", 0))
                                              for k, v in defs.items())))
    hit = _SIMRULES_CACHE.get(sig)
    if hit is not None:
        return hit
    out = {}
    for key, r in rules.items():
        base = key.split("@", 1)[0]
        if "." not in base:
            continue
        msg_name, sig_name = base.split(".", 1)
        cycle = r.get("cycle_ms")
        if cycle is None:
            md = defs.get(msg_name)
            cycle = md.get("cycle_ms", 100) if md else 100
        ent = dict(r)
        ent.update({"msg": msg_name, "signal": sig_name,
                    "cycle_ms": int(cycle or 100)})
        ent.setdefault("trigger", None)
        ent.setdefault("text", "")
        ent.setdefault("duration_ms", 3000)
        out[key] = ent
    _SIMRULES_CACHE[sig] = out
    return out


def load_conversion_rules(profile: ProjectProfile) -> dict:
    """项目转换规则(conversion.yaml), 缺省返回空 dict"""
    path = profile.resolve_source(profile.sources.get("conversion_rules")
                                  or "conversion.yaml")
    if not path or not os.path.isfile(path):
        return {}
    try:
        data = yaml.safe_load(open(path, encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception as e:                        # noqa: BLE001
        log.warning("读取转换规则失败(%s): %s", path, e)
        return {}


def load_background_rules(profile: ProjectProfile) -> list:
    """伴随持续发送报文规则(project.yaml: background_tx)
    [{match: {module, name_contains, name_prefix, case_id_contains}, msgs: [MSG_xxx]}]"""
    raw = profile.raw.get("background_tx")
    if raw is None:
        return [] if profile.id != LEGACY_PROJECT_ID else [
            dict(r) for r in DEFAULT_BACKGROUND_TX]
    return [r for r in raw if isinstance(r, dict)]


def match_background_msgs(rules: list, module: str, case_name: str,
                          case_id: str = "") -> List[str]:
    """按规则匹配用例 → 需伴随持续发送的报文名列表(去重保序)"""
    out: List[str] = []
    for rule in rules or []:
        m = rule.get("match") or {}
        if not isinstance(m, dict):
            continue
        mod = m.get("module")
        if mod:
            mods = mod if isinstance(mod, list) else [mod]
            if not any(_rt.module_name_match(module, x) for x in mods):
                continue
        nc = m.get("name_contains")
        if nc:
            ncs = nc if isinstance(nc, list) else [nc]
            if not any(x in (case_name or "") for x in ncs):
                continue
        np = m.get("name_prefix")
        if np:
            nps = np if isinstance(np, list) else [np]
            if not any((case_name or "").startswith(x) for x in nps):
                continue
        cc = m.get("case_id_contains")
        if cc:
            ccs = cc if isinstance(cc, list) else [cc]
            if not any(x in (case_id or "") for x in ccs):
                continue
        for mn in (rule.get("msgs") or []):
            if mn and mn not in out:
                out.append(str(mn))
    return out


# ---------------------------------------------------------------- register uploads

def _update_project_yaml(profile: ProjectProfile, mutate) -> None:
    """读 project.yaml → mutate(doc) → 原子写回, 刷新档案缓存"""
    pdir = profile.project_dir
    os.makedirs(pdir, exist_ok=True)
    with _rt.file_lock(profile.project_yaml_path):
        if os.path.isfile(profile.project_yaml_path):
            try:
                doc = yaml.safe_load(open(profile.project_yaml_path,
                                          encoding="utf-8")) or {}
            except Exception:                     # noqa: BLE001
                doc = dict(profile.raw)
        else:
            doc = dict(profile.raw)
        mutate(doc)
        _rt.atomic_write_yaml(profile.project_yaml_path, doc,
                              header=f"# 项目档案: {doc.get('name', profile.name)}\n")
    invalidate_profile_cache(project_dir=pdir)


def register_dbc(profile: ProjectProfile, filename: str, payload: bytes) -> dict:
    """保存并校验DBC(持久化到项目 dbc/active.dbc); 解析失败保留旧DBC"""
    fname = _rt.sanitize_upload_name(filename, "active.dbc")
    if not fname.lower().endswith(".dbc"):
        raise ValueError("仅支持 .dbc 文件")
    os.makedirs(profile.paths.dbc_dir, exist_ok=True)
    dst = os.path.join(profile.paths.dbc_dir, "active.dbc")
    tmp = dst + f".uploading.{os.getpid()}.dbc"   # 保留.dbc后缀(cantools按后缀识别格式)
    _rt.atomic_write_bytes(tmp, payload)
    try:
        from dbc_importer import parse_dbc
        db = parse_dbc(tmp)
    except Exception as e:                        # noqa: BLE001
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise ValueError(f"DBC解析失败: {e}")
    _rt._replace_with_retry(tmp, dst)
    # 原始DBC文件另存到 uploads/dbc/ (按类型分文件夹, 保留原文件名)
    try:
        _rt.atomic_write_bytes(
            os.path.join(profile.paths.uploads_dbc_dir, fname), payload)
    except Exception as e:                        # noqa: BLE001
        log.warning("保存DBC原文件失败(忽略): %s", e)
    stats = {"name": fname, "messages": db.message_count,
             "signals": db.signal_count,
             "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S")}

    def _mut(doc):
        doc.setdefault("sources", {})["dbc"] = "dbc/active.dbc"
        doc["dbc_info"] = stats
    _update_project_yaml(profile, _mut)
    return stats


def register_matrix(profile: ProjectProfile, filename: str,
                    payload: bytes) -> dict:
    """保存CAN矩阵(.json 直接导入 / .xlsx 自动识别表头解析) → matrix.json"""
    fname = _rt.sanitize_upload_name(filename, "matrix.json")
    low = fname.lower()
    if not (low.endswith(".json") or low.endswith(".xlsx")):
        raise ValueError("仅支持 .json / .xlsx 矩阵文件")
    os.makedirs(profile.paths.project_dir, exist_ok=True)
    if low.endswith(".json"):
        try:
            data = json.loads(payload.decode("utf-8-sig"))
        except Exception as e:                    # noqa: BLE001
            raise ValueError(f"矩阵JSON解析失败: {e}")
        if not isinstance(data, dict) or not isinstance(data.get("messages"), dict):
            raise ValueError("矩阵JSON缺少 messages 字段")
    else:
        import tempfile
        fd, tmp_x = tempfile.mkstemp(suffix=".xlsx", prefix="matrix_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            from can_matrix_parser import parse_matrix
            data = parse_matrix(tmp_x)
        except Exception as e:                    # noqa: BLE001
            raise ValueError(f"矩阵xlsx解析失败: {e}")
        finally:
            try:
                os.remove(tmp_x)
            except OSError:
                pass
    # 归一 signal_index
    idx = data.get("signal_index") or {}
    for mn, md in data.get("messages", {}).items():
        for sn in (md.get("signals") or {}):
            idx.setdefault(sn, mn)
    data["signal_index"] = idx
    _rt.atomic_write_json(profile.matrix_path, data)
    # 原始矩阵文件另存到 uploads/matrix/ (按类型分文件夹, 保留原文件名)
    try:
        _rt.atomic_write_bytes(
            os.path.join(profile.paths.uploads_matrix_dir, fname), payload)
    except Exception as e:                        # noqa: BLE001
        log.warning("保存矩阵原文件失败(忽略): %s", e)
    n_msg = len(data.get("messages", {}))
    n_sig = sum(len(m.get("signals") or {})
                for m in data.get("messages", {}).values())
    stats = {"name": fname, "messages": n_msg, "signals": n_sig,
             "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S")}

    def _mut(doc):
        doc.setdefault("sources", {})["matrix"] = "matrix.json"
        doc["matrix_info"] = stats
    _update_project_yaml(profile, _mut)
    return stats

# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 运行时路径与文件健壮性工具
==============================================
· RuntimePaths: 统一解析 代码根/数据根/项目目录 下的各类路径
· 原子写: 同目录临时文件 + fsync + os.replace(Windows 重试)
· 文件锁: 进程内 RLock + 跨进程锁文件(msvcrt / fcntl)
· 上传文件名清洗、深合并、报告保留清理、实例互斥锁
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

def is_frozen() -> bool:
    """是否 PyInstaller 打包运行(exe)"""
    return bool(getattr(sys, "frozen", False))


def app_dir() -> str:
    """应用目录: 源码运行=仓库根; 打包运行=exe所在目录(便携数据目录)"""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_dir() -> str:
    """只读资源目录(PyInstaller解包目录; 源码运行=应用目录)"""
    return getattr(sys, "_MEIPASS", app_dir())


def resource_path(*parts) -> str:
    """定位打包/源码资源(如 src/can_matrix.json, src/web): 先资源目录后应用目录"""
    cand = os.path.join(resource_dir(), *parts)
    if os.path.exists(cand):
        return cand
    return os.path.join(app_dir(), *parts)


CODE_ROOT = app_dir()
DEFAULT_DATA_ROOT = CODE_ROOT

# ---------------------------------------------------------------- paths


@dataclass
class RuntimePaths:
    """一个项目的数据路径集合(全部为绝对路径)"""
    code_root: str
    data_root: str
    project_id: str
    project_dir: str
    cases_dir: str
    archive_dir: str
    reports_dir: str
    shots_dir: str
    uploads_dir: str
    runtime_dir: str
    precheck_dir: str
    overrides_path: str
    dbc_dir: str
    matrix_path: str
    aliases_path: str
    popup_rules_path: str
    conversion_path: str
    project_yaml_path: str
    config_path: str = ""
    uploads_dbc_dir: str = ""       # 上传的DBC原文件: uploads/dbc/
    uploads_matrix_dir: str = ""    # 上传的CAN矩阵原文件: uploads/matrix/
    uploads_cases_dir: str = ""     # 上传的用例xlsx原文件: uploads/cases/
    panels_dir: str = ""            # 面板设计(图形面板) JSON + assets/
    curves_dir: str = ""            # 曲线分析记录文件


def build_paths(data_root: str, project_id: str, storage_mode: str,
                base: Optional[str] = None, legacy: Optional[dict] = None) -> RuntimePaths:
    """按 storage_mode 生成路径:
    legacy  - cases/uploads/config 引用数据根下既有目录;
              测试报告统一存到项目目录 projects/<id>/reports/ (不再放数据根 reports/)
    project - 全部落在 projects/<id>/ 下
    """
    data_root = os.path.abspath(data_root)
    code_root = CODE_ROOT
    if storage_mode == "legacy":
        lg = legacy or {}
        base_dir = os.path.abspath(os.path.join(data_root, "projects", project_id))
        cases_dir = os.path.join(data_root, lg.get("cases_dir", "cases"))
        # 测试报告统一移到对应项目目录下(projects/<id>/reports/), 忽略 legacy.reports_dir
        reports_dir = os.path.join(base_dir, "reports")
        overrides = os.path.join(data_root, lg.get("overrides", "config/signal_overrides.yaml"))
        uploads = os.path.join(data_root, lg.get("uploads_dir", "uploads"))
        runtime_dir = os.path.join(data_root, "runtime", project_id)
        return RuntimePaths(
            code_root=code_root, data_root=data_root, project_id=project_id,
            project_dir=base_dir,
            cases_dir=cases_dir,
            archive_dir=os.path.join(cases_dir, "archive"),
            reports_dir=reports_dir,
            shots_dir=os.path.join(reports_dir, "shots"),
            uploads_dir=uploads,
            runtime_dir=runtime_dir,
            precheck_dir=os.path.join(runtime_dir, "precheck"),
            overrides_path=overrides,
            dbc_dir=os.path.join(base_dir, "dbc"),
            matrix_path=os.path.join(base_dir, "matrix.json"),
            aliases_path=os.path.join(base_dir, "aliases.yaml"),
            popup_rules_path=os.path.join(base_dir, "popup_rules.yaml"),
            conversion_path=os.path.join(base_dir, "conversion.yaml"),
            project_yaml_path=os.path.join(base_dir, "project.yaml"),
            config_path=os.path.join(data_root, "config"),
            uploads_dbc_dir=os.path.join(uploads, "dbc"),
            uploads_matrix_dir=os.path.join(uploads, "matrix"),
            uploads_cases_dir=os.path.join(uploads, "cases"),
            panels_dir=os.path.join(base_dir, "panels"),
            curves_dir=os.path.join(base_dir, "curves"),
        )
    base_dir = os.path.abspath(base or os.path.join(data_root, "projects", project_id))
    cases_dir = os.path.join(base_dir, "cases")
    reports_dir = os.path.join(base_dir, "reports")
    runtime_dir = os.path.join(base_dir, "runtime")
    uploads = os.path.join(base_dir, "uploads")
    return RuntimePaths(
        code_root=code_root, data_root=data_root, project_id=project_id,
        project_dir=base_dir,
        cases_dir=cases_dir,
        archive_dir=os.path.join(cases_dir, "archive"),
        reports_dir=reports_dir,
        shots_dir=os.path.join(reports_dir, "shots"),
        uploads_dir=uploads,
        runtime_dir=runtime_dir,
        precheck_dir=os.path.join(runtime_dir, "precheck"),
        overrides_path=os.path.join(base_dir, "overrides.yaml"),
        dbc_dir=os.path.join(base_dir, "dbc"),
        matrix_path=os.path.join(base_dir, "matrix.json"),
        aliases_path=os.path.join(base_dir, "aliases.yaml"),
        popup_rules_path=os.path.join(base_dir, "popup_rules.yaml"),
        conversion_path=os.path.join(base_dir, "conversion.yaml"),
        project_yaml_path=os.path.join(base_dir, "project.yaml"),
        config_path=os.path.join(data_root, "config"),
        uploads_dbc_dir=os.path.join(uploads, "dbc"),
        uploads_matrix_dir=os.path.join(uploads, "matrix"),
        uploads_cases_dir=os.path.join(uploads, "cases"),
        panels_dir=os.path.join(base_dir, "panels"),
        curves_dir=os.path.join(base_dir, "curves"),
    )


# ---------------------------------------------------------------- module names

_MODULE_PREFIX_RE = re.compile(r"^(?:IPC|IC|仪表)[\s_\-]*", re.I)
_INSTRUMENT_RE = re.compile(r"^(?:IPC|IC|仪表)(?![A-Za-z])", re.I)


def normalize_module_name(name: str) -> str:
    """模块名归一: 去掉 IC / IPC / 仪表 前缀与分隔符(跨项目命名兼容)"""
    s = _MODULE_PREFIX_RE.sub("", str(name or "").strip())
    s = re.sub(r"[\s_\-]+", "", s)
    return s.lower()


def is_instrument_module(name: str) -> bool:
    """是否仪表功能模块(以 IC / IPC / 仪表 开头, 兼容不同项目叫法)"""
    return bool(_INSTRUMENT_RE.match(str(name or "").strip()))


def module_name_match(module: str, pattern: str) -> bool:
    """模块名匹配: 原样相等/前缀, 或去掉 IC/IPC/仪表 前缀后相等/互为前缀
    例如 'IPC常显'↔'IC常显', 'IPC指示灯'↔'IC指示灯及报警灯', '仪表_常显'↔'IC常显'"""
    a, b = str(module or "").strip(), str(pattern or "").strip()
    if not a or not b:
        return False
    if a == b or a.startswith(b):
        return True
    na, nb = normalize_module_name(a), normalize_module_name(b)
    if len(na) >= 2 and len(nb) >= 2:
        return na == nb or na.startswith(nb) or nb.startswith(na)
    return False


# ---------------------------------------------------------------- atomic write

def _replace_with_retry(src: str, dst: str, tries: int = 6) -> None:
    last = None
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError as e:              # Windows: 文件被短暂占用
            last = e
            time.sleep(0.05 * (i + 1))
    raise last


def atomic_write_bytes(path: str, data: bytes) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".part", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        _replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: str, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path: str, obj, indent: int = 2) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=indent))


def atomic_write_yaml(path: str, obj, header: str = "") -> None:
    import yaml
    text = header + yaml.safe_dump(obj, allow_unicode=True, sort_keys=False)
    atomic_write_text(path, text)


# ---------------------------------------------------------------- file lock

_THREAD_LOCKS: Dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(path: str) -> threading.RLock:
    key = os.path.abspath(path).lower()
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _THREAD_LOCKS[key] = lk
        return lk


@contextlib.contextmanager
def file_lock(path: str, timeout: float = 10.0):
    """跨线程+跨进程互斥(锁文件 path+'.lock')"""
    lock_path = os.path.abspath(path) + ".lock"
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    tlk = _thread_lock_for(lock_path)
    if not tlk.acquire(timeout=timeout):
        raise TimeoutError(f"获取文件锁超时: {lock_path}")
    fd = None
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o666)
        deadline = time.time() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= deadline:
                    raise TimeoutError(f"获取文件锁超时: {lock_path}")
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, 0)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        tlk.release()


# ---------------------------------------------------------------- instance lock

class InstanceLock:
    """数据根实例互斥: 同一 data_root 默认只允许一个服务进程"""

    def __init__(self, data_root: str):
        self.path = os.path.join(os.path.abspath(data_root), "runtime", "server.lock")
        self._fd = None

    def acquire(self) -> bool:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o666)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"pid={os.getpid()}\n".encode())
        except OSError:
            pass
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(self._fd, 0, 0)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = None


# ---------------------------------------------------------------- misc helpers

_BAD_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def sanitize_upload_name(name: str, default: str = "upload.bin") -> str:
    """上传文件名清洗: 去路径/控制字符, 保留中文与常见字符"""
    base = os.path.basename(str(name or "").replace("\\", "/"))
    base = _BAD_NAME_RE.sub("_", base).strip(" .")
    if not base:
        base = default
    if len(base) > 120:
        stem, ext = os.path.splitext(base)
        base = stem[:120 - len(ext)] + ext
    return base


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并 dict(base 为底, override 覆盖), 返回新 dict"""
    out = dict(base or {})
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


_CAN_PROTOCOLS = ("can", "canfd")


def _as_int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _as_sample(v, label: str):
    """采样点: None/空 → None(不下发); 否则为 1~100 的百分比(支持 87.5 小数)"""
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{label}采样点必须是 1~100 的数值(%): {v!r}")
    if not 1 <= f <= 100:
        raise ValueError(f"{label}采样点必须在 1~100 之间: {f:g}")
    return int(f) if float(f).is_integer() else f


def normalize_can_opts(*, protocol: str = "", bitrate=500000, dbitrate="",
                       canfd_standard="", brs=None,
                       abit_sample=None, dbit_sample=None) -> dict:
    """CAN/CANFD 运行参数归一化(GUI 与 CLI 共用)。

    protocol: "can" / "canfd"; 缺省("")沿用旧行为(给了 dbitrate 即 CANFD)
    canfd_standard: "iso"/"noniso"/0/1 → 0(ISO)/1(非ISO)
    brs: CANFD 加速(数据域是否使用更快波特率); 缺省 True
    abit_sample/dbit_sample: 采样点百分比(1~100)或 None(不下发)

    返回 {fd, protocol, bitrate, dbitrate, canfd_standard, brs,
          abit_sample, dbit_sample}; dbitrate 为 int 或 ""(不启用数据域)。
    非法输入抛 ValueError(供 GUI 返回 400)。
    """
    bit = _as_int(bitrate, 500000)
    if bit <= 0:
        raise ValueError(f"仲裁域波特率必须为正整数(bps): {bitrate!r}")
    dbit = _as_int(dbitrate, 0)
    fd_flag = dbit > 0

    proto = str(protocol or "").strip().lower()
    if proto not in _CAN_PROTOCOLS:
        proto = ""
    if proto == "can":
        fd = False
    elif proto == "canfd":
        fd = True
    else:
        fd = fd_flag

    std = str(canfd_standard).strip().lower()
    if std in ("", "iso", "0", "false", "no"):
        std_val = 0
    elif std in ("noniso", "non-iso", "non_iso", "1", "true", "yes"):
        std_val = 1
    else:
        raise ValueError(f"CANFD标准只支持 iso/noniso: {canfd_standard!r}")

    a_s = _as_sample(abit_sample, "仲裁域")
    d_s = _as_sample(dbit_sample, "数据域")

    if not fd:
        return {"fd": False,
                "protocol": "can",
                "bitrate": bit,
                "dbitrate": "",
                "canfd_standard": 0,
                "brs": False,
                "abit_sample": a_s,
                "dbit_sample": None}

    use_brs = True if brs is None else bool(brs)
    if not use_brs:
        # 加速=否: 数据域使用仲裁域波特率(ZCANPRO 语义)
        dbit = bit
        d_s = a_s
    else:
        if dbit <= 0:
            raise ValueError("CANFD加速开启时必须选择数据域波特率")
    return {"fd": True,
            "protocol": "canfd",
            "bitrate": bit,
            "dbitrate": dbit,
            "canfd_standard": std_val,
            "brs": use_brs,
            "abit_sample": a_s,
            "dbit_sample": d_s}


# ---------------------------------------------------------------- report retention

_REPORT_RE = re.compile(r"^report_(\d{8}_\d{6})(?:_.*)?\.(json|md|html)$")


def _report_stamp(fname: str) -> str:
    m = _REPORT_RE.match(fname)
    return m.group(1) if m else ""


def prune_reports(reports_dir: str, keep_last: int = 0,
                  max_total_mb: float = 0) -> list:
    """按保留策略清理最旧的 report_<stamp>.{json,md,html} 三元组及其截图。
    只删除能确认属于旧报告的截图(被保留报告引用的一律不动)。返回被删文件名列表。"""
    if not reports_dir or not os.path.isdir(reports_dir):
        return []
    if not keep_last and not max_total_mb:
        return []
    stamps = {}
    for fn in os.listdir(reports_dir):
        st = _report_stamp(fn)
        if st:
            stamps.setdefault(st, []).append(fn)
    order = sorted(stamps.keys(), reverse=True)          # 新 → 旧
    # 保留报告引用的截图集合
    kept_refs = set()

    def _refs(stamp):
        out = set()
        jp = os.path.join(reports_dir, f"report_{stamp}.json")
        if os.path.isfile(jp):
            try:
                with open(jp, encoding="utf-8") as f:
                    rep = json.load(f)
                for r in rep.get("results", []):
                    for it in (r.get("evidence") or {}).get("shots_manifest", []):
                        p = it.get("path") or ""
                        if p:
                            out.add(os.path.basename(p))
            except Exception:                         # noqa: BLE001
                pass
        return out

    def _size(stamp):
        total = 0
        for fn in stamps.get(stamp, []):
            try:
                total += os.path.getsize(os.path.join(reports_dir, fn))
            except OSError:
                pass
        return total

    keep = []
    if keep_last and keep_last > 0:
        keep = order[:keep_last]
        drop = order[keep_last:]
    else:
        keep = list(order)
        drop = []
    if max_total_mb and max_total_mb > 0:
        budget = max_total_mb * 1024 * 1024
        total = sum(_size(s) for s in keep)
        while keep and total > budget:
            s = keep.pop()
            total -= _size(s)
            drop.append(s)
    for s in keep:
        kept_refs |= _refs(s)
    removed = []
    shots_dir = os.path.join(reports_dir, "shots")
    for s in drop:
        refs = _refs(s)
        for fn in stamps.get(s, []):
            try:
                os.remove(os.path.join(reports_dir, fn))
                removed.append(fn)
            except OSError:
                pass
        # 同步清理该次运行的回填结果xlsx(report_<stamp>_cases.xlsx)
        xf = os.path.join(reports_dir, f"report_{s}_cases.xlsx")
        try:
            if os.path.isfile(xf):
                os.remove(xf)
                removed.append(os.path.basename(xf))
        except OSError:
            pass
        for ref in refs - kept_refs:
            p = os.path.join(shots_dir, ref)
            try:
                if os.path.isfile(p):
                    os.remove(p)
                    removed.append("shots/" + ref)
            except OSError:
                pass
    return removed

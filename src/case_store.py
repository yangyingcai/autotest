# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 用例索引缓存 (ProjectStore)
==============================================
把"读 YAML + 应用信号修正 + 按模块分组 + 组装步骤明细"的结果缓存到内存,
按 (源文件 mtime/size, overrides mtime/size, 项目配置) 失效:

    · modules()         → 模块列表(白名单为空=全部模块)
    · module_detail(m)  → 某模块下分组/用例/步骤/期望/弹窗文案
    · cases()           → 当前项目用例清单(只扫当前项目有效用例源)
    · build_selected_yaml(...) → 生成运行用临时用例集(写到项目 runtime/)

首次构建解析一次YAML(约1s), 之后所有请求 O(1) 直接返回缓存对象。
"""
from __future__ import annotations

import copy
import glob
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import yaml

import runtime as _rt
from signal_overrides import OverridesStore, apply_to_case

_AUX_TAG_RE = re.compile(r"\s*\[(?:人工验证点|[^\]]*-人工[^\]]*)\]$")


def _display_step_action(op: str, action: str):
    """步骤展示文本(与上传Excel原始步骤一致):
    · 隐藏内部自动恢复步骤(resume_tx '... 恢复'), 使展示步数与Excel步骤行一一对应
    · 去掉导入器追加的 [人工验证点]/[xxx-人工] 标记"""
    a = str(action or "")
    if op == "resume_tx" and a.endswith(" 恢复"):
        return None
    return _AUX_TAG_RE.sub("", a)


def _source_paths(profile) -> List[str]:
    """当前项目的有效用例源: 最新 imported_*.yaml; 无导入则全部 cases/*.yaml"""
    cases_dir = profile.cases_dir
    imported = sorted(glob.glob(os.path.join(cases_dir, "imported_*.yaml")))
    if imported:
        return imported[-1:]
    return sorted(p for p in glob.glob(os.path.join(cases_dir, "*.yaml"))
                  if not os.path.basename(p).startswith("selected_"))


def _popup_texts_for_case(c: dict, rules: dict) -> list:
    out = []
    for st in c.get("steps", []):
        msg, sig = st.get("msg"), st.get("signal")
        if not msg or not sig:
            continue
        val = st.get("value")
        rule = rules.get(f"{msg}.{sig}@{val}") if val is not None else None
        if rule is None:
            rule = rules.get(f"{msg}.{sig}")
        if rule and (rule.get("trigger") is None or val is None
                     or rule.get("trigger") == val):
            text = rule.get("text")
            if text and text not in out:
                out.append(text)
    return out


@dataclass
class CaseIndex:
    source_paths: List[str]
    modules: List[dict]
    module_details: Dict[str, dict]
    cases_list: List[dict]
    cases_by_id: Dict[str, dict]           # 有效用例(已应用 override, 深拷贝)
    messages: List[dict]                   # 源 yaml 的 messages 段
    popup_rules: dict                      # 源 yaml 的 popup_rules 段
    built_at: float = field(default_factory=time.time)


class ProjectStore:
    def __init__(self, profile, overrides: Optional[OverridesStore] = None):
        self.profile = profile
        self.overrides = overrides or OverridesStore(profile.overrides_path)
        self._lock = threading.RLock()
        self._sig = None
        self._index: Optional[CaseIndex] = None

    # ---- 缓存签名/失效 ----
    def _signature(self) -> tuple:
        prof = self.profile
        srcs = []
        for p in _source_paths(prof):
            try:
                st = os.stat(p)
                srcs.append((os.path.abspath(p), st.st_mtime_ns, st.st_size))
            except OSError:
                srcs.append((os.path.abspath(p), None, None))
        try:
            st = os.stat(prof.overrides_path)
            ov = (st.st_mtime_ns, st.st_size)
        except OSError:
            ov = None
        return (prof.id, tuple(srcs), ov,
                tuple(prof.module_whitelist), tuple(prof.module_order),
                id(self.profile))

    def invalidate(self) -> None:
        with self._lock:
            self._sig = None
            self._index = None

    def snapshot(self) -> CaseIndex:
        sig = self._signature()
        with self._lock:
            if self._index is not None and sig == self._sig:
                return self._index
            idx = self._build(sig)
            self._index, self._sig = idx, sig
            return idx

    # ---- 构建索引 ----
    def _module_visible(self, module: str) -> bool:
        wl = self.profile.module_whitelist
        if not wl:
            return True
        if any(_rt.module_name_match(module, m) for m in wl):
            return True
        # 以 IC / IPC / 仪表 开头的模块一律视为仪表功能(兼容不同项目命名)
        return _rt.is_instrument_module(module)

    def module_visible(self, module: str) -> bool:
        """对外: 该模块在当前项目是否可见(白名单 + IC/IPC/仪表 兼容)"""
        return self._module_visible(module)

    def _module_order(self, module: str) -> int:
        order = self.profile.module_order
        if not order:
            return 0
        for i, m in enumerate(order):
            if _rt.module_name_match(module, m):
                return i
        return len(order)

    def _build(self, sig: tuple) -> CaseIndex:
        import project_profile as pp
        prof = self.profile
        overrides = self.overrides.load()
        popup_rules = pp.load_popup_rules(prof)
        paths = _source_paths(prof)
        messages: List[dict] = []
        extra_rules: dict = {}
        cases_by_id: Dict[str, dict] = {}
        cases_list: List[dict] = []
        groups_by_mod: Dict[str, Dict[str, dict]] = {}
        group_order: Dict[str, List[str]] = {}
        mod_counts: Dict[str, int] = {}
        mod_funcs: Dict[str, set] = {}

        for path in paths:
            try:
                data = yaml.safe_load(open(path, encoding="utf-8")) or {}
            except Exception:                     # noqa: BLE001
                continue
            if not messages and data.get("messages"):
                messages = list(data.get("messages") or [])
            if not extra_rules and data.get("popup_rules"):
                extra_rules = data.get("popup_rules") or {}
            fname = os.path.basename(path)
            for raw_c in data.get("cases", []):
                if not isinstance(raw_c, dict):
                    continue
                c = copy.deepcopy(raw_c)
                cid = str(c.get("case_id", ""))
                module = c.get("module", "其他/通用") or "其他/通用"
                cases_list.append({
                    "file": fname, "case_id": cid, "name": c.get("name", ""),
                    "type": c.get("type", "N"), "level": c.get("level", "P0"),
                    "steps": len(c.get("steps", [])), "module": module,
                })
                if not self._module_visible(module):
                    continue
                overridden = apply_to_case(c, overrides)
                if cid:
                    cases_by_id[cid] = c
                mod_counts[module] = mod_counts.get(module, 0) + 1
                name = c.get("name", "") or ""
                base, _, variant = name.partition("--")
                base = base.strip() or name
                variant = variant.strip()
                mod_funcs.setdefault(module, set()).add(base)
                gmap = groups_by_mod.setdefault(module, {})
                if base not in gmap:
                    gmap[base] = {"name": base, "cases": []}
                    group_order.setdefault(module, []).append(base)
                stats = c.get("_stats", {}) or {}
                sigs, steps_info = [], []
                seen_step = set()                 # 展示去重: (op, action, expect) 相同只显一条
                for st in c.get("steps", []):
                    op = st.get("op", "")
                    act_disp = _display_step_action(op, st.get("action", ""))
                    if act_disp is None:
                        continue
                    s = st.get("signal")
                    if s and s not in sigs:
                        sigs.append(s)
                    # 同一 Excel 步骤拆出的多个信号 tx 在界面合并为一行展示
                    # (msg/signal/value 取首个; 中文序号前缀保留原编号)
                    dkey = (op, re.sub(r"\s+", " ", act_disp).strip(),
                            re.sub(r"\s+", " ", str(st.get("expect", "") or "")).strip())
                    if dkey in seen_step:
                        continue
                    seen_step.add(dkey)
                    disp_idx = len(steps_info) + 1
                    # 展示序号连续(隐藏内部恢复步后不留断号)
                    act_disp = re.sub(r"^\s*\d+[.、]\s*", f"{disp_idx}.",
                                      str(act_disp), count=1)
                    exp_disp = re.sub(r"^\s*\d+[.、]\s*", f"{disp_idx}.",
                                      str(st.get("expect", "") or ""), count=1)
                    steps_info.append({
                        "index": disp_idx, "op": op,
                        "action": act_disp,
                        "msg": st.get("msg", ""), "signal": s or "",
                        "value": st.get("value", ""),
                        "expect": exp_disp,
                    })
                auto_ops = sum(1 for st in steps_info if st["op"] in
                               ("tx", "stop_tx", "resume_tx", "ign_on", "ign_off"))
                gmap[base]["cases"].append({
                    "case_id": cid, "name": name, "variant": variant,
                    "type": c.get("type", "N"), "level": c.get("level", "P0"),
                    "pre": str(c.get("pre", "") or ""),
                    "step_count": len(steps_info), "steps": steps_info,
                    "overridden": overridden,
                    "auto_ops": auto_ops if overridden else stats.get("auto_ops", auto_ops),
                    "manual_points": stats.get("manual_points", 0),
                    "signals": sigs,
                    "popups": _popup_texts_for_case(c, popup_rules),
                    "bg_msgs": list(c.get("bg_msgs") or []),
                    "file": fname,
                })

        modules = [{"module": k, "count": v, "funcs": len(mod_funcs.get(k, ()))}
                   for k, v in mod_counts.items()]
        if prof.module_order:
            modules.sort(key=lambda m: (self._module_order(m["module"]), -m["count"]))
        else:
            modules.sort(key=lambda m: -m["count"])
        details = {}
        for m, gmap in groups_by_mod.items():
            groups = [gmap[k] for k in group_order.get(m, [])]
            for g in groups:
                g["count"] = len(g["cases"])
            details[m] = {"module": m, "total": mod_counts.get(m, 0),
                          "groups": groups}
        # 合并源 yaml 的追加弹窗规则(展示用与运行用一致)
        merged_rules = dict(popup_rules)
        merged_rules.update(extra_rules)
        if merged_rules is not popup_rules:
            # 弹窗文案按合并规则重算
            for det in details.values():
                for g in det["groups"]:
                    for c in g["cases"]:
                        if c["case_id"] in cases_by_id:
                            c["popups"] = _popup_texts_for_case(
                                cases_by_id[c["case_id"]], merged_rules)
        return CaseIndex(source_paths=paths, modules=modules,
                         module_details=details, cases_list=cases_list,
                         cases_by_id=cases_by_id, messages=messages,
                         popup_rules=extra_rules)

    # ---- 对外接口 ----
    def modules(self) -> list:
        return self.snapshot().modules

    def module_detail(self, module: str) -> dict:
        d = self.snapshot().module_details.get(module)
        if d is None:
            return {"module": module, "total": 0, "groups": []}
        return d

    def cases(self) -> list:
        return self.snapshot().cases_list

    def pick_cases(self, modules: Optional[list] = None,
                   case_ids: Optional[list] = None) -> List[dict]:
        idx = self.snapshot()
        if case_ids:
            idset = set(case_ids)
            return [copy.deepcopy(idx.cases_by_id[cid])
                    for cid in case_ids if cid in idset]
        if modules:
            mset = set(modules)
            out = []
            for cid, c in idx.cases_by_id.items():
                if c.get("module") in mset:
                    out.append(copy.deepcopy(c))
            return out
        return [copy.deepcopy(c) for c in idx.cases_by_id.values()]

    def module_case_ids(self, case_id: str) -> List[str]:
        """case_id 所在模块的全部用例ID(按模块视图显示顺序: 分组顺序→组内顺序)"""
        idx = self.snapshot()
        for det in idx.module_details.values():
            ids = [c["case_id"] for g in det["groups"] for c in g["cases"]]
            if case_id in ids:
                return ids
        return []

    def remaining_from(self, case_id: str) -> List[str]:
        """从 case_id 开始到该模块末尾的用例ID列表(通过后自动运行下一条)"""
        ids = self.module_case_ids(case_id)
        if case_id not in ids:
            return [case_id] if case_id else []
        return ids[ids.index(case_id):]

    def build_selected_yaml(self, modules: Optional[list] = None,
                            case_ids: Optional[list] = None,
                            out_path: Optional[str] = None) -> Tuple[str, int]:
        """把选中用例写成临时用例集 yaml(项目 runtime/ 下), 返回 (路径, 用例数)"""
        picked = self.pick_cases(modules=modules, case_ids=case_ids)
        if not picked:
            return "", 0
        idx = self.snapshot()
        payload = {"cases": picked}
        if idx.messages:
            payload["messages"] = idx.messages
        if idx.popup_rules:
            payload["popup_rules"] = idx.popup_rules
        if not out_path:
            os.makedirs(self.profile.runtime_dir, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            out_path = os.path.join(self.profile.runtime_dir,
                                    f"selected_{stamp}_{os.getpid()}.yaml")
            n = 1
            while os.path.exists(out_path):
                out_path = os.path.join(
                    self.profile.runtime_dir,
                    f"selected_{stamp}_{os.getpid()}_{n}.yaml")
                n += 1
        _rt.atomic_write_yaml(out_path, payload)
        return out_path, len(picked)

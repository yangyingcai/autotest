# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - UDS 配置字下发模块
====================================
参考 ZCANPRO 上位机"UDS 诊断"功能, 支持配置字文件(.zuds)导入/导出与下发:

  1. `.zuds` 为 ZCANPRO UDS 诊断序列文件(JSON 数组), 每条:
       {code: 服务ID(0x10/0x27/0x2E/0x22/0x31...), request data: hex(服务ID之后的数据),
        response data: 期望的正响应首字节, remark, ...}
     配置字写入 = 服务 0x2E WriteDataByIdentifier: 2E <DID_HI> <DID_LO> <值(大端)>
  2. 诊断调查表(.xlsx): 从 GeneralInfo 解析诊断 CAN ID / 超时;
     从 DIDData 解析所有 R/W 配置字 DID(F0xx/F1xx, 排除 VIN/指纹), 及其可选值/含义,
     自动生成需要下发的配置字 DID 配置字列表。
  3. 下发: 通过当前 CAN 通道发送 ISO-TP(ISO 15765-2) 封装的 UDS 请求并校验正响应/否定响应。
  4. 测试用例前提中涉及"配置字"(如 "配置字 ABSESCCtrlrCfg==01:科密" /
     "配置字：EgyTypCfg ≠0或2"), 解析为具体 DID+值, 在用例执行前先下发。

配置保存在项目目录项目档案的 `uds_config.yaml`。
"""
from __future__ import annotations

import difflib
import json
import os
import re
import time
from collections import deque
from typing import Dict, List, Optional, Tuple

DEFAULT_REQUEST_ID = 0x18DA17FA
DEFAULT_RESPONSE_ID = 0x18DAFA17
DEFAULT_FUNCTIONAL_ID = 0x18DBFFFA
DEFAULT_CAN = {
    "request_id": DEFAULT_REQUEST_ID,
    "response_id": DEFAULT_RESPONSE_ID,
    "functional_id": DEFAULT_FUNCTIONAL_ID,
    "extended": True,
    "p2_ms": 150,
    "p2s_ms": 5100,
    "timeout_ms": 1000,
    "inter_delay_ms": 30,
}
DEFAULT_PRELUDE = [{"sid": "10", "request": "03", "remark": "扩展诊断会话"}]
# 默认安全访问级别: 0x27 01/02 = Level1 (2E 写配置字需 Level1; 见诊断调查表 Services 页)
DEFAULT_SECURITY_LEVEL = 1
DEFAULT_SEEDKEY_DLL = "lib/XG_GenerateKeyEx.dll"

#: 诊断调查表未覆盖的别名(用例写法 → 调查表英文名)
_EXTRA_ALIASES = {
    "ecas": "ECASCfg",
    "cdcconfigure": "CDCCfg",
}

#: UDS 否定响应码说明(用于日志提示)
NRC_TEXT = {
    0x11: "服务不支持",
    0x12: "子功能不支持",
    0x13: "报文长度错误",
    0x22: "条件不满足",
    0x24: "请求顺序错误",
    0x31: "请求超出范围",
    0x33: "安全访问被拒绝(需先解锁)",
    0x35: "无效密钥",
    0x36: "尝试次数超限",
    0x37: "延时未到",
    0x7E: "当前会话不支持该子功能",
    0x7F: "当前会话不支持该服务",
    0x78: "响应挂起",
}


# ---------------------------------------------------------------- 工具函数

def _sid_int(v) -> int:
    """UDS 服务ID: 整数直接用; 字符串按十六进制("10"=0x10)"""
    if isinstance(v, int):
        return v
    s = str(v if v is not None else "").strip().lower()
    if s.startswith("0x"):
        s = s[2:]
    try:
        return int(s, 16)
    except ValueError:
        return _to_int(v)


def _to_int(v, default: int = 0) -> int:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v if v is not None else "").strip()
    if not s:
        return default
    try:
        return int(s, 0)
    except ValueError:
        try:
            return int(s, 16)
        except ValueError:
            try:
                return int(float(s))
            except (TypeError, ValueError):
                return default


def _hex_int(v) -> int:
    s = str(v or "").strip().replace(" ", "")
    if s.lower().startswith("0x"):
        s = s[2:]
    return int(s, 16)


def _hex_to_bytes(v) -> bytes:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    if isinstance(v, (list, tuple)):
        return bytes(int(x) & 0xFF for x in v)
    s = str(v if v is not None else "").strip()
    if s.lower().startswith("0x"):
        s = s[2:]
    s = re.sub(r"[^0-9A-Fa-f]", "", s)
    if len(s) % 2:
        s = "0" + s
    return bytes.fromhex(s) if s else b""


def _hex(b: bytes) -> str:
    return bytes(b).hex(" ").upper()


def _is_config_did(did: int, rw: str = "R/W") -> bool:
    """是否为配置字 DID: F0xx/F1xx 且可读写(R/W), 排除标准系统 DID"""
    if str(rw or "").upper() != "R/W":
        return False
    if not (0xF000 <= did <= 0xF1FF):
        return False
    return did not in (0xF190, 0xF1A0)            # VIN / 指纹


# ---------------------------------------------------------------- 配置路径/读写

def config_path(profile) -> str:
    if profile is None:
        return ""
    pdir = getattr(profile, "project_dir", "") or ""
    return os.path.join(pdir, "uds_config.yaml") if pdir else ""


def default_config() -> dict:
    return {
        "enabled": False,
        "source": "",
        "zuds_file": "",
        "can": dict(DEFAULT_CAN),
        "security": {"enabled": True,
                     "level": DEFAULT_SECURITY_LEVEL,
                     "dll_path": DEFAULT_SEEDKEY_DLL,
                     "variant": ""},
        "prelude": [dict(x) for x in DEFAULT_PRELUDE],
        "words": [],
    }


def _norm_security(sec) -> dict:
    c = {"enabled": True, "level": DEFAULT_SECURITY_LEVEL,
         "dll_path": DEFAULT_SEEDKEY_DLL, "variant": ""}
    if not isinstance(sec, dict):
        return c
    if "enabled" in sec:
        c["enabled"] = bool(sec.get("enabled"))
    if sec.get("level") is not None:
        try:
            c["level"] = max(1, int(str(sec.get("level")).strip(), 0))
        except (TypeError, ValueError):
            pass
    if sec.get("dll_path"):
        c["dll_path"] = str(sec.get("dll_path"))
    if sec.get("variant") is not None:
        c["variant"] = str(sec.get("variant") or "")
    return c


def _norm_can(can) -> dict:
    c = dict(DEFAULT_CAN)
    if not isinstance(can, dict):
        return c
    for k in ("request_id", "response_id", "functional_id", "p2_ms",
              "p2s_ms", "timeout_ms", "inter_delay_ms"):
        if k in can and can[k] is not None:
            try:
                c[k] = int(can[k]) if isinstance(can[k], int) \
                    else int(str(can[k]).strip(), 0)
            except (TypeError, ValueError):
                pass
    if "extended" in can:
        c["extended"] = bool(can.get("extended"))
    return c


def load_config(profile) -> dict:
    p = config_path(profile)
    if not p or not os.path.isfile(p):
        return default_config()
    try:
        import yaml
        with open(p, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception:                             # noqa: BLE001
        return default_config()
    cfg = default_config()
    cfg["enabled"] = bool(data.get("enabled", False))
    cfg["source"] = str(data.get("source") or "")
    cfg["zuds_file"] = str(data.get("zuds_file") or "")
    cfg["can"] = _norm_can(data.get("can"))
    cfg["security"] = _norm_security(data.get("security"))
    if isinstance(data.get("prelude"), list) and data.get("prelude"):
        cfg["prelude"] = [dict(x) for x in data["prelude"] if isinstance(x, dict)]
    words = []
    for w in data.get("words") or []:
        if not isinstance(w, dict):
            continue
        try:
            did = int(str(w.get("did")).strip(), 0)
        except (TypeError, ValueError):
            continue
        opts = []
        for o in w.get("options") or []:
            if not isinstance(o, dict):
                continue
            try:
                raw = int(str(o.get("raw")).strip(), 0)
            except (TypeError, ValueError):
                continue
            opts.append({"raw": raw, "label": str(o.get("label") or "")})
        try:
            selected = int(str(w.get("selected")).strip(), 0)
        except (TypeError, ValueError):
            selected = opts[0]["raw"] if opts else 0
        try:
            size = int(w.get("size", 1) or 1)
        except (TypeError, ValueError):
            size = 1
        words.append({
            "did": did, "did_hex": str(w.get("did_hex") or f"0x{did:04X}"),
            "name": str(w.get("name") or f"0x{did:04X}"),
            "desc": str(w.get("desc") or ""), "size": max(1, size),
            "rw": "R/W", "aliases": list(w.get("aliases") or []),
            "options": opts, "selected": selected,
            "enabled": bool(w.get("enabled", True)),
        })
    cfg["words"] = words
    return cfg


def save_config(profile, cfg: dict) -> None:
    p = config_path(profile)
    if not p:
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    import runtime as _rt
    data = {
        "enabled": bool(cfg.get("enabled", False)),
        "source": cfg.get("source", ""),
        "zuds_file": cfg.get("zuds_file", ""),
        "can": _norm_can(cfg.get("can")),
        "security": _norm_security(cfg.get("security")),
        "prelude": list(cfg.get("prelude") or DEFAULT_PRELUDE),
        "words": [
            {k: w.get(k) for k in ("did", "did_hex", "name", "desc", "size",
                                   "rw", "aliases", "options", "selected",
                                   "enabled")}
            for w in (cfg.get("words") or [])
        ],
    }
    _rt.atomic_write_yaml(
        p, data,
        header="# UDS 配置字配置(诊断调查表自动生成 / .zuds 导入导出)\n")


# ---------------------------------------------------------------- 诊断调查表解析

def _parse_discrete(text) -> List[dict]:
    """'0x00: 无;|0x01:自动远近光切换;...' → [{raw, label}, ...]"""
    t = str(text or "").strip()
    if not t:
        return []
    out = []
    for part in re.split(r"[;|;\n]+", t):
        part = part.strip().strip(";|")
        if not part:
            continue
        m = re.match(
            r"^(0[xX][0-9A-Fa-f]+)\s*(?:[~～-]\s*0[xX][0-9A-Fa-f]+)?"
            r"\s*[:：]\s*(.*)$", part)
        if not m:
            continue
        try:
            raw = int(m.group(1), 16)
        except ValueError:
            continue
        label = m.group(2).strip().strip(";|")
        if any(o["raw"] == raw for o in out):
            continue
        out.append({"raw": raw, "label": label})
    return out


def _parse_general_info(ws) -> dict:
    kv = {}
    for row in ws.iter_rows(values_only=True):
        if not row:
            continue
        r = list(row)
        if len(r) < 2:
            continue
        k = re.sub(r"\s+", " ", str(r[0] or "")).strip().lower()
        if k and r[1] is not None and k not in kv:
            kv[k] = r[1]
    out = {}
    for key, ck in (("can physical request id", "request_id"),
                    ("can response id", "response_id"),
                    ("can functional request id", "functional_id")):
        v = kv.get(key)
        if v is not None:
            try:
                out[ck] = _hex_int(v)
            except ValueError:
                pass
    fmt = str(kv.get("can id format", "") or "")
    if fmt:
        out["extended"] = "ext" in fmt.lower()
    for key, ck in (("p2(client)", "p2_ms"), ("p2*(client)", "p2s_ms")):
        v = kv.get(key)
        if v is not None:
            m = re.search(r"-?\d+(?:\.\d+)?", str(v))
            if m:
                out[ck] = int(float(m.group(0)))
    return out


def _parse_did_data(ws) -> List[dict]:
    blocks: List[dict] = []
    cur = None
    for row in ws.iter_rows(values_only=True):
        r = list(row) if row else []
        if len(r) < 16:
            r = r + [None] * (16 - len(r))
        did_raw = str(r[1] or "").strip()
        m = re.match(r"^0[xX]([0-9A-Fa-f]+)$", did_raw)
        if m:
            cur = {"did": int(m.group(1), 16), "desc_raw": str(r[2] or ""),
                   "size": r[3], "rw": str(r[15] or "").strip(),
                   "sub_rows": []}
            blocks.append(cur)
            continue
        if cur is not None and any(
                x not in (None, "") for x in (r[4], r[6], r[7], r[12])):
            cur["sub_rows"].append(r)
    out = []
    for w in blocks:
        did = int(w["did"])
        if not _is_config_did(did, w.get("rw", "")):
            continue
        lines = [ln.strip() for ln in w["desc_raw"].splitlines() if ln.strip()]
        name = lines[0] if lines else f"0x{did:04X}"
        desc = " ".join(lines[1:]).strip()
        try:
            size = int(float(str(w.get("size")).strip()))
        except (TypeError, ValueError):
            size = 1
        options: List[dict] = []
        aliases = set()
        for sr in w["sub_rows"]:
            subname = str(sr[6] or "").strip()
            if subname:
                sname = subname.splitlines()[0].strip()
                if sname and sname.lower() != name.lower():
                    aliases.add(sname)
            for opt in _parse_discrete(sr[12]):
                if not any(o["raw"] == opt["raw"] for o in options):
                    options.append(opt)
        out.append({
            "did": did, "did_hex": f"0x{did:04X}", "name": name, "desc": desc,
            "size": max(1, size), "rw": "R/W", "aliases": sorted(aliases),
            "options": options,
            "selected": options[0]["raw"] if options else 0,
            "enabled": True,
        })
    return out


def parse_survey(xlsx_path: str) -> dict:
    """解析诊断调查表 xlsx → {can: {...}, words: [...]}"""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        can = _parse_general_info(wb["GeneralInfo"]) \
            if "GeneralInfo" in wb.sheetnames else {}
        words = _parse_did_data(wb["DIDData"]) \
            if "DIDData" in wb.sheetnames else []
    finally:
        try:
            wb.close()
        except Exception:                         # noqa: BLE001
            pass
    return {"can": can, "words": words}


def generate_from_survey(profile, xlsx_path: str, existing: dict = None) -> dict:
    """根据诊断调查表自动生成配置字 DID 列表(保留已选值/启用状态)"""
    info = parse_survey(xlsx_path)
    cfg = existing if existing is not None else load_config(profile)
    can = _norm_can(cfg.get("can"))
    for k, v in (info.get("can") or {}).items():
        if k == "extended":
            can["extended"] = bool(v)
        elif isinstance(v, int):
            can[k] = v
    cfg["can"] = can
    old = {int(w["did"]): w for w in (cfg.get("words") or [])}
    words = []
    for w in info.get("words") or []:
        o = old.get(int(w["did"]))
        if o is not None:
            opts = w.get("options") or o.get("options") or []
            sel = o.get("selected")
            if opts and not any(int(op.get("raw", -1)) == sel for op in opts):
                sel = opts[0]["raw"]
            w2 = dict(w)
            if opts:
                w2["options"] = opts
            w2["selected"] = sel if sel is not None else w["selected"]
            w2["enabled"] = bool(o.get("enabled", True))
            words.append(w2)
        else:
            words.append(w)
    cfg["words"] = words
    cfg["source"] = os.path.basename(xlsx_path)
    cfg["enabled"] = True
    if not cfg.get("prelude"):
        cfg["prelude"] = [dict(x) for x in DEFAULT_PRELUDE]
    return cfg


# ---------------------------------------------------------------- .zuds 导入/导出

_ZUDS_KEYS = ("check response", "checked", "code", "delay time",
              "is physical address", "is time delay", "remark",
              "request data", "response data", "sub index",
              "suppress response")


def _zuds_entry(sid: int, req: bytes, resp_sid: int, remark: str = "",
                physical: bool = True) -> dict:
    return {
        "check response": False, "checked": False, "code": int(sid),
        "delay time": 0, "is physical address": bool(physical),
        "is time delay": False, "remark": remark,
        "request data": _hex(req), "response data": f"{resp_sid:02X}",
        "sub index": -1, "suppress response": False,
    }


def parse_zuds_file(path: str) -> List[dict]:
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    if isinstance(data, dict) and isinstance(data.get("entries"), list):
        data = data["entries"]
    if not isinstance(data, list):
        raise ValueError("不是有效的 .zuds 配置字文件(应为 JSON 数组)")
    return [x for x in data if isinstance(x, dict)]


def import_zuds(path: str, cfg: Optional[dict] = None) -> dict:
    """导入 ZCANPRO .zuds: 更新配置字当前值(以及可用的会话/安全访问前置步骤)"""
    raw = parse_zuds_file(path)
    cfg = cfg if cfg is not None else default_config()
    words = list(cfg.get("words") or [])
    by_did = {int(w["did"]): w for w in words}
    session_ext = None
    seed_req = None
    key_req = None
    n_hit = 0
    for it in raw:
        code = _to_int(it.get("code"))
        req = _hex_to_bytes(it.get("request data"))
        if code == 0x2E and len(req) >= 3:
            did = (req[0] << 8) | req[1]
            data = req[2:]
            rawv = int.from_bytes(data, "big") if data else 0
            w = by_did.get(did)
            if w is not None:
                w["selected"] = rawv
                w["enabled"] = True
                n_hit += 1
            elif _is_config_did(did):
                remark = str(it.get("remark") or "")
                lines = [ln.strip() for ln in remark.splitlines() if ln.strip()]
                nm = lines[0] if lines else f"0x{did:04X}"
                ds = " ".join(lines[1:]).strip()
                w = {"did": did, "did_hex": f"0x{did:04X}", "name": nm,
                     "desc": ds, "size": max(1, len(data)), "rw": "R/W",
                     "aliases": [], "options": [{"raw": rawv, "label": ""}],
                     "selected": rawv, "enabled": True}
                words.append(w)
                by_did[did] = w
                n_hit += 1
        elif code == 0x10 and req and req[0] == 0x03:
            session_ext = {"sid": "10", "request": "03",
                           "remark": str(it.get("remark") or "扩展诊断会话")}
        elif code == 0x27 and req:
            sub = req[0]
            if sub in (0x01, 0x09):
                seed_req = {"sid": "27", "request": _hex(req),
                            "remark": str(it.get("remark") or "请求Seed")}
            elif sub in (0x02, 0x0A) and len(req) > 1:
                key_req = {"sid": "27", "request": _hex(req),
                           "remark": str(it.get("remark") or "发送Key")}
    pre = []
    if session_ext:
        pre.append(session_ext)
    if seed_req and key_req:
        pre += [seed_req, key_req]
    if pre:
        cfg["prelude"] = pre
    elif not cfg.get("prelude"):
        cfg["prelude"] = [dict(x) for x in DEFAULT_PRELUDE]
    cfg["words"] = words
    cfg["zuds_file"] = os.path.basename(path)
    cfg["enabled"] = True
    cfg["_imported_count"] = n_hit
    return cfg


def build_zuds_entries(cfg: dict) -> List[dict]:
    """当前配置 → ZCANPRO .zuds 条目列表(前置步骤 + 已启用配置字 0x2E 写入)"""
    entries = []
    for p in (cfg.get("prelude") or DEFAULT_PRELUDE):
        sid = _sid_int(p.get("sid") if p.get("sid") is not None else p.get("code"))
        data = _hex_to_bytes(p.get("request") if p.get("request") is not None
                             else p.get("data"))
        entries.append(_zuds_entry(sid, data, (sid + 0x40) & 0xFF,
                                   str(p.get("remark") or "")))
    for w in cfg.get("words") or []:
        if not w.get("enabled", True):
            continue
        did = int(w["did"])
        size = max(1, int(w.get("size", 1) or 1))
        raw = int(w.get("selected", 0) or 0)
        try:
            vb = raw.to_bytes(size, "big")
        except OverflowError:
            vb = raw.to_bytes(max(1, (raw.bit_length() + 7) // 8), "big")
        remark = str(w.get("name") or "")
        if w.get("desc"):
            remark += "\n" + str(w["desc"])
        entries.append(_zuds_entry(
            0x2E, bytes([(did >> 8) & 0xFF, did & 0xFF]) + vb, 0x6E, remark))
    return entries


def export_zuds_text(cfg: dict) -> str:
    return json.dumps(build_zuds_entries(cfg), ensure_ascii=False, indent=4)


def export_zuds_file(cfg: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(export_zuds_text(cfg))


# ---------------------------------------------------------------- 前提条件里的配置字

def _word_label(w: dict, raw) -> str:
    for o in w.get("options") or []:
        if int(o.get("raw", -1)) == raw:
            return str(o.get("label") or "")
    return ""


def _coerce_val(tok: str, options: Dict[int, str], max_raw: int,
                allow_hex_any: bool = False):
    """取值文本 → raw。选项键(如 02/03 十进制)优先按选项匹配;
    裸数字(无 0x 前缀)若命中选项值/十六进制均可: 先选项十进制, 再选项十六进制,
    再按十进制。allow_hex_any=True 时裸数字优先按十六进制(如 '02'→2, '10'→16)。"""
    t = str(tok or "").strip()
    if not t:
        return None
    try:
        if t.lower().startswith("0x"):
            raw = int(t, 16)
        else:
            dec = int(t, 10) if t.isdigit() else None
            try:
                hexv = int(t, 16)
            except ValueError:
                hexv = None
            if dec is not None and dec in options:
                raw = dec
            elif hexv is not None and hexv in options:
                raw = hexv
            elif dec is not None and hexv is not None and allow_hex_any \
                    and hexv <= max_raw:
                raw = hexv
            elif dec is not None:
                raw = dec
            else:
                raw = hexv
    except (TypeError, ValueError):
        return None
    if raw is None or raw < 0 or raw > max_raw:
        return None
    return raw


def _first_number(tail: str) -> Optional[str]:
    """紧随配置字/运算符之后的第一个数值(锚定开头, 不扫描后续信号, 否则
    'TireMonTypeCfg =02 && DrvTypCfg =0x0000' 会把 02 误取成下一个的 0x0000)"""
    m = re.match(r"\s*(0[xX][0-9A-Fa-f]+|\d+)", tail or "")
    if m:
        return m.group(1)
    return None


def _parse_value_after(rest: str, w: dict) -> Tuple[Optional[int], str, str]:
    """解析配置字名之后的运算符/取值 → (raw, label, op)"""
    m_op = re.match(r"\s*(==|!=|≠|>=|≥|<=|≤|>|<|=)\s*", rest or "")
    if not m_op:
        return None, "", ""
    op = m_op.group(1)
    tail = (rest or "")[m_op.end():]
    size = max(1, int(w.get("size", 1) or 1))
    options = {int(o.get("raw", -1)): str(o.get("label") or "")
               for o in (w.get("options") or [])}
    max_raw = (1 << (8 * size)) - 1
    if op in ("==", "="):
        tok = _first_number(tail)
        if tok is None:
            return None, "", op
        raw = _coerce_val(tok, options, max_raw)
        return raw, (options.get(raw, "") if raw is not None else ""), op
    if op in (">=", "≥", "<=", "≤", ">", "<"):
        tok = _first_number(tail)
        if tok is None:
            return None, "", op
        try:
            thr = float(tok) if not tok.lower().startswith("0x") else int(tok, 16)
        except ValueError:
            return None, "", op
        if options:
            lo, hi = min(options), max(options)
            if op in (">=", "≥"):
                vs = sorted(v for v in options if v >= thr)
            elif op in ("<=", "≤"):
                vs = sorted(v for v in options if v <= thr)
            elif op == ">":
                vs = sorted(v for v in options if v > thr)
            else:
                vs = sorted(v for v in options if v < thr)
            if vs:
                v = vs[0]
                return v, options.get(v, ""), op
            if op in (">=", "≥"):          # 超出枚举范围(如 ≥4 而枚举最大 3)
                v = min(max_raw, int(thr))
            else:
                v = max(0, int(thr))
            return v, options.get(v, ""), op
        raw = _coerce_val(tok, options, max_raw)
        return raw, (options.get(raw, "") if raw is not None else ""), op
    # 取反: 排除集合内任取一个不在集合里的可用值
    excl = set()
    for t in re.findall(r"0[xX][0-9A-Fa-f]+|\d+", tail):
        v = _coerce_val(t, options, max_raw)
        if v is not None:
            excl.add(v)
    if options:
        for v in options:
            if v not in excl and 0 <= v <= max_raw:
                return v, options.get(v, ""), op
    v = 0
    while v in excl and v <= max_raw:
        v += 1
    return (v if v <= max_raw else 0), options.get(v, ""), op


def _name_index(words: List[dict]) -> Dict[str, dict]:
    idx: Dict[str, dict] = {}
    for w in words:
        cand = [str(w.get("name") or "")]
        cand += [str(a) for a in (w.get("aliases") or [])]
        nm = str(w.get("name") or "")
        if nm.lower().endswith("x"):
            cand.append(nm[:-1])
        for a in cand:
            a = a.strip().lower()
            if a:
                idx.setdefault(a, w)
    for alias, target in _EXTRA_ALIASES.items():
        if alias in idx:
            continue
        for w in words:
            if str(w.get("name") or "").lower() == target.lower():
                idx[alias] = w
                break
    return idx


def _extract_requirements(text: str, words: List[dict]) -> List[dict]:
    if not text or not words:
        return []
    idx = _name_index(words)
    keys = list(idx.keys())
    out: List[dict] = []
    by_did: Dict[int, dict] = {}
    for m in re.finditer(r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*", text):
        tok = m.group(0)
        tl = tok.lower()
        w = idx.get(tl)
        if w is None and len(tl) >= 4:
            cand = difflib.get_close_matches(tl, keys, n=1, cutoff=0.84)
            if cand:
                w = idx[cand[0]]
        if w is None:
            continue
        did = int(w["did"])
        raw, label, _op = _parse_value_after(text[m.end():], w)
        if did not in by_did:
            req = {
                "name": str(w.get("name") or ""), "did": did,
                "did_hex": f"0x{did:04X}",
                "size": max(1, int(w.get("size", 1) or 1)),
                "raw": raw if raw is not None
                else int(w.get("selected", 0) or 0),
                "label": label or _word_label(
                    w, raw if raw is not None else w.get("selected", 0)),
                "_parsed": raw is not None,
            }
            by_did[did] = req
            out.append(req)
        else:
            req = by_did[did]
            if not req.get("_parsed") and raw is not None:
                req["raw"] = raw
                req["label"] = label or _word_label(w, raw)
                req["_parsed"] = True
    for r in out:
        r.pop("_parsed", None)
    return out


def match_preconditions(pre_text: str, steps_text: str, cfg: dict) -> List[dict]:
    """解析用例前提(优先)中的配置字需求 → [{name, did, raw, label, ...}]"""
    words = cfg.get("words") or []
    # 把前提拆行: 只保留与配置字相关的行, 避免信号定义行里的名字误匹配
    lines = [ln for ln in str(pre_text or "").splitlines()
             if "配置字" in ln or re.search(r"[A-Za-z]Cfg", ln)]
    reqs = _extract_requirements("\n".join(lines), words)
    if not reqs and steps_text:
        # 前提未写配置字, 步骤动作中"配置字：..."(可能换行写名字) → 兜底解析
        reqs = _extract_requirements(str(steps_text), words)
    return reqs


def match_step_requirements(step_text: str, cfg: dict) -> List[dict]:
    """解析单个步骤文本中的配置字需求(步骤级配置字, 如
    '1.配置TPMS胎压监测：TireMonTypeCfg =02 && DrvTypCfg =0x0000:4×2').
    只识别步骤中真正出现的配置字名(不做前提/步骤兜底), 无则返回 []。"""
    words = cfg.get("words") or []
    if not words or not step_text:
        return []
    return _extract_requirements(str(step_text), words)


# ---------------------------------------------------------------- 安全访问(0x27 Seed/Key)

def resolve_seedkey_dll(dll_path: str = "", profile=None) -> str:
    """定位 Seed/Key 算法 DLL: 绝对路径 > 数据目录/项目目录 > 资源目录 > 代码根"""
    p = str(dll_path or "").strip() or DEFAULT_SEEDKEY_DLL
    if os.path.isabs(p):
        return p if os.path.isfile(p) else ""
    cands = []
    try:
        import runtime as _rt
        cands.append(_rt.resource_path(p))
        cands.append(os.path.join(_rt.CODE_ROOT, p))
    except Exception:                             # noqa: BLE001
        pass
    if profile is not None:
        for attr in ("data_root", "project_dir"):
            d = getattr(profile, attr, "") or ""
            if d:
                cands.append(os.path.join(d, p))
    try:
        cands.append(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), p))
    except Exception:                             # noqa: BLE001
        pass
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def compute_key(seed: bytes, level: int = DEFAULT_SECURITY_LEVEL,
                dll_path: str = "", variant: str = "") -> bytes:
    """调用 Seed/Key 算法 DLL(GenerateKeyEx) 由 seed 计算 key。

    ZLG/车厂提供的 XG_GenerateKeyEx.dll 为 32 位 DLL, 64 位 Python 不能直接
    ctypes.LoadLibrary → 回退到 32 位 PowerShell(SysWOW64) P/Invoke 计算。
    若 DLL 与当前 Python 位数一致则直接 ctypes 调用。
    """
    dll = resolve_seedkey_dll(dll_path)
    if not dll:
        raise UdsError(f"Seed/Key 算法DLL不存在: {dll_path or DEFAULT_SEEDKEY_DLL}")
    seed = bytes(seed or b"")
    if not seed:
        raise UdsError("seed 为空, 无法计算 key")
    key = _compute_key_ctypes(dll, seed, int(level), variant)
    if key is None:
        key = _compute_key_ps32(dll, seed, int(level), variant)
    return key


def _compute_key_ctypes(dll: str, seed: bytes, level: int,
                        variant: str) -> Optional[bytes]:
    """同位数 DLL: ctypes 直接调用 GenerateKeyEx; 位数不匹配(193)返回 None"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        lib = ctypes.WinDLL(dll)
        fn = getattr(lib, "GenerateKeyEx", None)
        if fn is None:
            return None
        fn.argtypes = [ctypes.c_char_p, ctypes.c_ushort, ctypes.c_uint,
                       ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint,
                       ctypes.POINTER(ctypes.c_uint)]
        fn.restype = ctypes.c_int
        keybuf = ctypes.create_string_buffer(64)
        outsz = ctypes.c_uint(0)
        rc = fn(seed, len(seed), level, str(variant or "").encode(),
                keybuf, 64, ctypes.byref(outsz))
        if rc != 0 or outsz.value <= 0:
            raise UdsError(f"GenerateKeyEx 返回 {rc}")
        return keybuf.raw[:outsz.value]
    except OSError:                               # 193=位数不匹配 → 走 32 位桥
        return None


def _compute_key_ps32(dll: str, seed: bytes, level: int,
                      variant: str) -> bytes:
    """32 位 PowerShell(SysWOW64) P/Invoke 调用 GenerateKeyEx(64位Python兼容)"""
    import base64
    import subprocess
    ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                      "SysWOW64", "WindowsPowerShell", "v1.0", "powershell.exe")
    if not os.path.isfile(ps):
        raise UdsError("未找到32位PowerShell(SysWOW64), 无法调用32位Seed/Key DLL")
    dll_esc = dll.replace("\\", "/").replace('"', '\\"')
    seed_hex = bytes(seed).hex().upper()
    script = f"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$sig = @"
using System;
using System.Runtime.InteropServices;
public class UdsKeyGen {{
  [DllImport("{dll_esc}", EntryPoint = "GenerateKeyEx",
             CallingConvention = CallingConvention.StdCall)]
  public static extern int GenerateKeyEx(byte[] seed, ushort seedLen,
      uint level, string variant, byte[] key, uint keySize, out uint outSize);
}}
"@
Add-Type -TypeDefinition $sig
$seed = [byte[]]({', '.join('0x' + seed_hex[i:i + 2] for i in range(0, len(seed_hex), 2))})
$key = New-Object byte[] 64
$o = [uint32]0
$r = [UdsKeyGen]::GenerateKeyEx($seed, [uint16]{len(seed)}, [uint32]{int(level)}, "{variant or ''}", $key, [uint32]64, [ref]$o)
if ($r -ne 0) {{ Write-Output ("ERR:" + $r); exit 1 }}
Write-Output (-join ($key[0..([int]$o - 1)] | ForEach-Object {{ $_.ToString('X2') }}))
"""
    enc = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    try:
        r = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", enc],
            capture_output=True, timeout=20)
    except Exception as e:                        # noqa: BLE001
        raise UdsError(f"调用32位PowerShell计算key失败: {e}")
    out = (r.stdout or b"").decode("utf-8", "replace").strip()
    if r.returncode != 0 or not out or out.startswith("ERR:"):
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        raise UdsError(f"计算key失败: {out[:80] or err[:240]}")
    try:
        return bytes.fromhex(re.sub(r"\s+", "", out))
    except ValueError:
        raise UdsError(f"计算key返回格式错误: {out[:80]}")


def security_unlock_entries(client: "IsoTpClient", sec: dict,
                            log_fn=None) -> dict:
    """执行 UDS 0x27 安全访问解锁(请求Seed → GenerateKeyEx → 发送Key)。

    level=1 → 0x27 01/02; level=2 → 0x27 09/0A (sendKey 子功能 = request+1)
    """
    level = int((sec or {}).get("level", DEFAULT_SECURITY_LEVEL) or 1)
    req_sub = 0x01 if level == 1 else 0x09
    key_sub = req_sub + 1
    dll_path = str((sec or {}).get("dll_path") or "")
    variant = str((sec or {}).get("variant") or "")
    r = client._parse(0x27, bytes([req_sub]))
    if not r.get("ok"):
        return {"ok": False, "error": f"请求Seed(27 {req_sub:02X})失败: {r.get('error')}",
                "request": r.get("request", ""), "response": r.get("response", "")}
    resp = bytes.fromhex(re.sub(r"\s+", "", str(r.get("response") or "")))
    if len(resp) < 2 or resp[0] != 0x67 or resp[1] != req_sub:
        return {"ok": False, "error": f"请求Seed响应异常: {r.get('response')}"}
    seed = resp[2:]
    remark = f"安全访问 Level{level} Seed→Key"
    if not seed or all(b == 0 for b in seed):
        # 全0 seed 表示已解锁
        if log_fn:
            log_fn("配置字安全访问: 已处于解锁状态(seed全0), 跳过发送Key")
        return {"ok": True, "skipped": True, "request": r.get("request", ""),
                "response": r.get("response", ""), "remark": remark}
    try:
        key = compute_key(seed, level, dll_path, variant)
    except UdsError as e:
        return {"ok": False, "error": str(e), "response": r.get("response", "")}
    if log_fn:
        log_fn("配置字安全访问: %s seed=%s → key=%s", remark, seed.hex().upper(),
               key.hex().upper())
    r2 = client._parse(0x27, bytes([key_sub]) + key)
    if not r2.get("ok"):
        return {"ok": False, "error": f"发送Key(27 {key_sub:02X})失败: {r2.get('error')}",
                "request": r2.get("request", ""), "response": r2.get("response", "")}
    if log_fn:
        log_fn("配置字安全访问: 解锁成功 → %s", r2.get("response", ""))
    return {"ok": True, "request": r2.get("request", ""),
            "response": r2.get("response", ""), "remark": remark}


# ---------------------------------------------------------------- UDS ISO-TP 传输

class UdsError(RuntimeError):
    pass


class _RawBus:
    """CANSender / python-can Bus / ZlgCanBus 统一原始帧收发适配"""

    PAD = 0xAA

    def __init__(self, can_tx):
        self._buf = deque()
        self.zlg = None
        self.bus = None
        zlg = getattr(can_tx, "_zlg", None)
        if zlg is None and hasattr(can_tx, "receive") and not hasattr(can_tx, "recv"):
            zlg = can_tx
        if zlg is not None:
            self.zlg = zlg
            return
        bus = getattr(can_tx, "bus", None)
        self.bus = bus if bus is not None else can_tx

    def send(self, arb_id: int, data: bytes) -> None:
        data = bytes(data)
        if len(data) < 8:
            data = data + bytes([self.PAD]) * (8 - len(data))
        data = data[:8]
        if self.zlg is not None:
            try:
                ok = self.zlg.send(arb_id, data, extended=True)
            except TypeError:
                ok = self.zlg.send(arb_id, data, True)
            if ok is False:
                raise UdsError("CAN帧发送失败")
        else:
            import can
            self.bus.send(can.Message(arbitration_id=arb_id, data=data,
                                      is_extended_id=True, is_fd=False))

    def recv(self, arb_id: int, timeout_s: float) -> Optional[bytes]:
        deadline = time.perf_counter() + max(0.001, float(timeout_s))
        while True:
            while self._buf:
                aid, dat = self._buf.popleft()
                if aid == arb_id:
                    return dat
            remain = deadline - time.perf_counter()
            if remain <= 0:
                return None
            if self.zlg is not None:
                frames = self.zlg.receive(timeout_ms=max(1, int(remain * 1000)))
                if frames:
                    for f in frames:
                        self._buf.append((int(f[0]), bytes(f[1])))
                    continue
            else:
                msg = self.bus.recv(timeout=min(remain, 0.05))
                if msg is not None:
                    self._buf.append((int(msg.arbitration_id),
                                      bytes(msg.data)))


class IsoTpClient:
    """ISO 15765-2 经典CAN(8字节)单帧/多帧 + UDS 请求/响应"""

    def __init__(self, can_tx, uds_can: Optional[dict] = None):
        c = uds_can or {}
        self.tx_id = _to_int(c.get("request_id", DEFAULT_REQUEST_ID),
                             DEFAULT_REQUEST_ID)
        self.rx_id = _to_int(c.get("response_id", DEFAULT_RESPONSE_ID),
                             DEFAULT_RESPONSE_ID)
        self.extended = bool(c.get("extended", True))
        self.p2_s = max(0.05, _to_int(c.get("p2_ms", 150), 150) / 1000.0)
        self.p2s_s = max(0.1, _to_int(c.get("p2s_ms", 5100), 5100) / 1000.0)
        self.timeout_s = max(0.1, _to_int(c.get("timeout_ms", 1000), 1000) / 1000.0)
        self.inter_delay_s = max(
            0.0, _to_int(c.get("inter_delay_ms", 30), 30) / 1000.0)
        self.raw = _RawBus(can_tx)

    def _parse(self, sid: int, data: bytes) -> dict:
        payload = bytes([sid & 0xFF]) + bytes(data)
        try:
            self._send_isotp(payload)
        except Exception as e:                    # noqa: BLE001
            return {"ok": False, "sid": sid, "request": _hex(payload),
                    "response": "", "error": f"发送失败: {e}"}
        deadline = time.perf_counter() + self.timeout_s
        while True:
            remain = deadline - time.perf_counter()
            if remain <= 0:
                return {"ok": False, "sid": sid, "request": _hex(payload),
                        "response": "", "error": "响应超时(无应答)"}
            resp = self._recv_isotp(remain)
            if resp is None:
                return {"ok": False, "sid": sid, "request": _hex(payload),
                        "response": "", "error": "响应超时(无应答)"}
            if not resp:
                continue
            if resp[0] == 0x7F and len(resp) >= 3:
                nrc = resp[2]
                if nrc == 0x78:                   # response pending
                    deadline = time.perf_counter() + self.p2s_s
                    continue
                txt = NRC_TEXT.get(nrc, "")
                return {"ok": False, "sid": sid, "request": _hex(payload),
                        "response": _hex(resp), "nrc": nrc,
                        "error": f"否定响应 NRC=0x{nrc:02X}"
                                 + (f"({txt})" if txt else "")}
            expect = (sid + 0x40) & 0xFF
            if resp[0] == expect:
                return {"ok": True, "sid": sid, "request": _hex(payload),
                        "response": _hex(resp)}
            return {"ok": False, "sid": sid, "request": _hex(payload),
                    "response": _hex(resp),
                    "error": f"响应服务不是 0x{expect:02X}"}

    def _wait_fc(self, timeout_s: float):
        deadline = time.perf_counter() + timeout_s
        while True:
            remain = deadline - time.perf_counter()
            if remain <= 0:
                return None
            fr = self.raw.recv(self.rx_id, remain)
            if fr is None:
                return None
            if fr and (fr[0] & 0xF0) == 0x30:
                return fr
            if fr and fr[0] == 0x7F:
                return fr                          # 负响应(交给调用方处理)
            if fr and (fr[0] & 0xF0) == 0x00:
                # 对端直接回单帧响应(无需继续发多帧)
                return fr

    def _send_isotp(self, payload: bytes) -> None:
        L = len(payload)
        if L <= 7:
            self.raw.send(self.tx_id, bytes([L & 0x0F]) + payload)
            return
        self.raw.send(self.tx_id,
                      bytes([0x10 | ((L >> 8) & 0x0F), L & 0xFF]) + payload[:6])
        fc = self._wait_fc(1.0)
        if fc is None or not fc or (fc[0] & 0xF0) != 0x30:
            raise UdsError("等待流控帧超时/异常")
        bs = fc[1] if len(fc) > 1 else 0
        stmin = fc[2] if len(fc) > 2 else 0
        delay = stmin / 1000.0 if stmin <= 0x7F else (stmin - 0xF0) * 0.0001
        off = 6
        seq = 1
        block = 0
        while off < L:
            chunk = payload[off:off + 7]
            off += len(chunk)
            self.raw.send(self.tx_id,
                          bytes([0x20 | (seq & 0x0F)]) + chunk)
            seq += 1
            block += 1
            if delay > 0:
                time.sleep(delay)
            if bs and block >= bs and off < L:
                fc2 = self._wait_fc(1.0)
                if fc2 is None or not fc2 or (fc2[0] & 0xF0) != 0x30:
                    raise UdsError("等待流控帧超时/异常")
                stmin = fc2[2] if len(fc2) > 2 else stmin
                delay = (stmin / 1000.0 if stmin <= 0x7F
                         else (stmin - 0xF0) * 0.0001)
                block = 0

    def _recv_isotp(self, timeout_s: float) -> Optional[bytes]:
        deadline = time.perf_counter() + timeout_s

        def remain():
            return deadline - time.perf_counter()

        while True:
            r = remain()
            if r <= 0:
                return None
            fr = self.raw.recv(self.rx_id, r)
            if fr is None:
                return None
            if not fr:
                continue
            pci = fr[0] & 0xF0
            if pci == 0x00:
                length = fr[0] & 0x0F
                return bytes(fr[1:1 + length])
            if pci == 0x10:
                total = ((fr[0] & 0x0F) << 8) | (fr[1] if len(fr) > 1 else 0)
                buf = bytearray(fr[2:8])
                self.raw.send(self.tx_id, bytes([0x30, 0x00, 0x00]))
                seq = 1
                while len(buf) < total:
                    r2 = remain()
                    if r2 <= 0:
                        return None
                    cf = self.raw.recv(self.rx_id, r2)
                    if cf is None:
                        return None
                    if not cf:
                        continue
                    if (cf[0] & 0xF0) == 0x20:
                        if (cf[0] & 0x0F) != (seq & 0x0F):
                            return None
                        buf.extend(cf[1:])
                        seq += 1
                return bytes(buf[:total])
            if pci == 0x30:
                continue
            if fr[0] == 0x7F:
                return bytes(fr[:3])


def send_entries(can_tx, entries: List[dict],
                 uds_can: Optional[dict] = None, log_fn=None,
                 security: Optional[dict] = None) -> dict:
    """依次发送 UDS 请求(entries: [{sid, data/request, remark}]) → 结果dict

    security: {enabled, level, dll_path, variant} — 在首个 0x2E 写入前执行
              UDS 0x27 Seed/Key 安全访问解锁(ECU 要求 2E 前必须解锁 Level1)
    """
    entries = list(entries or [])
    if not entries:
        return {"ok": False, "error": "没有需要下发的配置字", "results": []}
    client = IsoTpClient(can_tx, uds_can or {})
    sec = security if isinstance(security, dict) else None
    sec_enabled = bool(sec and sec.get("enabled", True))
    unlocked = not sec_enabled
    results = []
    overall = True
    err = ""
    paused = False
    try:
        if hasattr(can_tx, "pause") and hasattr(can_tx, "_paused"):
            if getattr(can_tx, "_paused", None) is None:
                can_tx.pause()
                paused = True
                time.sleep(0.03)                  # 等周期发送线程停稳
    except Exception:                             # noqa: BLE001
        paused = False
    try:
        seq = 0
        for i, e in enumerate(entries):
            sid = _sid_int(e.get("sid") if e.get("sid") is not None
                           else e.get("code"))
            data = _hex_to_bytes(e.get("data") if e.get("data") is not None
                                 else e.get("request"))
            remark = str(e.get("remark") or "")
            # 首个 0x2E 写入前: 0x27 安全访问解锁(请求Seed→计算Key→发送Key)
            if sid == 0x2E and not unlocked:
                unlocked = True
                u = security_unlock_entries(client, sec or {}, log_fn=log_fn)
                if not u.get("ok"):
                    overall = False
                    err = f"安全访问解锁失败: {u.get('error')}"
                    if log_fn:
                        log_fn("配置字下发安全访问失败: %s", u.get("error"))
                    break
                if not u.get("skipped"):
                    seq += 1
                    results.append({
                        "index": seq - 1, "sid": 0x27,
                        "request": u.get("request", ""),
                        "response": u.get("response", ""),
                        "remark": u.get("remark", "安全访问解锁"),
                        "ok": True})
            r = client._parse(sid, data)
            seq += 1
            r.update({"index": seq - 1, "sid": sid,
                      "request": f"{sid:02X} {_hex(data)}".strip(),
                      "remark": remark})
            results.append(r)
            if log_fn:
                try:
                    state = "成功" if r.get("ok") else f"失败({r.get('error')})"
                    log_fn("配置字下发[%d/%d] %s: %s → %s",
                           i + 1, len(entries),
                           remark or f"{sid:02X} {_hex(data)}".strip(),
                           state, r.get("response") or "无响应")
                except Exception:                 # noqa: BLE001
                    pass
            if not r.get("ok"):
                overall = False
                err = (f"{remark or f'{sid:02X} {_hex(data)}'.strip()}: "
                       f"{r.get('error')}")
                break
            if client.inter_delay_s > 0:
                time.sleep(client.inter_delay_s)
    finally:
        if paused:
            try:
                can_tx.resume()
            except Exception:                     # noqa: BLE001
                pass
    return {"ok": overall, "results": results, "error": err}


def _write_entry(sid: int, req: bytes, remark: str) -> dict:
    return {"sid": sid, "data": req, "remark": remark}


def _prelude_entries(cfg: dict) -> List[dict]:
    pre = cfg.get("prelude") or DEFAULT_PRELUDE
    out = []
    for p in pre:
        sid = _sid_int(p.get("sid") if p.get("sid") is not None
                       else p.get("code"))
        data = _hex_to_bytes(p.get("request") if p.get("request") is not None
                             else p.get("data"))
        out.append(_write_entry(sid, data, str(p.get("remark") or "")))
    return out


def build_entries_for_words(cfg: dict, only_enabled: bool = True) -> List[dict]:
    entries = _prelude_entries(cfg)
    for w in cfg.get("words") or []:
        if only_enabled and not w.get("enabled", True):
            continue
        entries.append(_entry_for_word(w, int(w.get("selected", 0) or 0)))
    return entries


def _entry_for_word(w: dict, raw: int, label: str = "") -> dict:
    did = int(w["did"])
    size = max(1, int(w.get("size", 1) or 1))
    try:
        vb = raw.to_bytes(size, "big")
    except OverflowError:
        vb = raw.to_bytes(max(1, (raw.bit_length() + 7) // 8), "big")
    remark = str(w.get("name") or f"0x{did:04X}")
    lb = label or _word_label(w, raw)
    remark += f" = 0x{raw:0{size * 2}X}" + (f" {lb}" if lb else "")
    return _write_entry(0x2E,
                        bytes([(did >> 8) & 0xFF, did & 0xFF]) + vb, remark)


def build_entries_for_requirements(reqs: List[dict], cfg: dict) -> List[dict]:
    entries = _prelude_entries(cfg)
    by_did = {int(w["did"]): w for w in (cfg.get("words") or [])}
    for r in reqs:
        did = int(r.get("did", 0) or 0)
        w = by_did.get(did)
        if w is None:
            w = {"did": did, "name": r.get("name") or f"0x{did:04X}",
                 "size": int(r.get("size", 1) or 1), "options": []}
        entries.append(_entry_for_word(w, int(r.get("raw", 0) or 0),
                                       str(r.get("label") or "")))
    return entries

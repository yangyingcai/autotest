# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 面板运行态 (Panel Runtime)
==============================================
把「图形面板运行模式」接到服务端的 CAN 连接上:
  · start(panel_id, owner, label)   申请运行租约(同一时刻一个客户端占用)
  · write(msg, signal, value)       面板控件写值 → 按报文周期发送
  · stop_sending(msg)               停发某报文/全部
  · state(seq)                      运行态快照: 值(来自回读帧+写入记忆) + 发送中的报文
  · pause()/resume()                测试运行占用 CAN 设备时自动暂停/恢复
  · stop()                          结束运行态(停发全部报文)

值回读: 从总线帧(LiveBridge.read_frames)解码订阅到的信号 → 物理值 + 相对时间ms;
另保留写入记忆(前端刚写、回读尚未到时的显示)。
"""
from __future__ import annotations

import logging
import threading
import time

import signal_catalog as _sc

log = logging.getLogger("ic_popup.panel_runtime")


class PanelRuntime:
    def __init__(self):
        self.lock = threading.RLock()
        self.panel_id = ""
        self.owner_id = ""
        self.owner_label = ""
        self.active = False
        self.paused = False
        self.t0 = 0.0
        self.seq = 0
        self.values = {}        # "MSG|SIG" -> {"v": float, "t_ms": float, "src": "rx"|"tx"}
        self.sending = set()    # 正在发送的报文
        self.error = ""
        self._profile = None
        self._defs_synced = False
        self._lock_file = getattr(self, "lock", None)

    # ---------------------------------------------------------------- helpers
    def _key(self, msg: str, sig: str) -> str:
        return f"{msg}|{sig}"

    def _now_ms(self) -> float:
        return round((time.perf_counter() - self.t0) * 1000.0, 1)

    def _panel_bindings(self, profile, panel_id: str) -> list:
        """面板内所有控件的绑定 [(msg, signal, mode), ...]（一个控件可多绑定）"""
        import panel_store as ps
        out = []
        try:
            doc = ps.load_panel(profile, panel_id)
        except Exception as e:                    # noqa: BLE001
            log.warning("加载面板失败(%s): %s", panel_id, e)
            return out
        for pg in doc.get("pages", []):
            for c in pg.get("controls", []):
                for b in (c.get("bindings") or []):
                    if isinstance(b, dict) and b.get("msg") and b.get("signal"):
                        out.append((str(b["msg"]), str(b["signal"]),
                                    str(b.get("mode") or "rw")))
        return out

    def _sync_defs(self, profile, enable_msgs: list) -> dict:
        """把项目报文定义同步给当前连接(注册)+启用集合。"""
        import project_profile as pp
        try:
            defs = pp.load_message_defs(profile)
        except Exception as e:                    # noqa: BLE001
            return {"ok": False, "error": f"加载报文定义失败: {e}"}
        # 面板绑定的报文必须存在且已注册(否则写入会报 KeyError)
        missing = [m for m in enable_msgs if m not in defs]
        if missing:
            return {"ok": False,
                    "error": "面板绑定的报文未在项目DBC/矩阵中定义: " + ", ".join(missing[:5])}
        # Session.live_sync 负责注册+启用(持有进程/进程内均由它处理)
        return defs

    # ---------------------------------------------------------------- lease
    def is_owner(self, client_id: str, admin: bool = False) -> bool:
        with self.lock:
            if not self.active:
                return True
            return bool(admin or (client_id and client_id == self.owner_id))

    def lease_info(self) -> dict:
        with self.lock:
            return {"active": self.active, "owner_id": self.owner_id,
                    "owner_label": self.owner_label, "panel_id": self.panel_id,
                    "paused": self.paused, "seq": self.seq,
                    "error": self.error}

    # ---------------------------------------------------------------- lifecycle
    def start(self, app, profile, panel_id: str,
              owner_id: str, owner_label: str) -> dict:
        """进入运行态: 申请租约, 同步报文定义, 记录绑定信号, 开始回读。"""
        with self.lock:
            if self.active:
                if self.owner_id != owner_id:
                    return {"ok": False, "code": "BENCH_LEASED",
                            "error": f"面板运行态已被 {self.owner_label or self.owner_id} 占用",
                            "owner": self.owner_label or self.owner_id}
                # 同一客户端重入: 换面板则重新绑定
                if self.panel_id != panel_id:
                    self.panel_id = panel_id
            else:
                self.active = True
                self.paused = False
                self.owner_id = owner_id
                self.owner_label = owner_label
                self.panel_id = panel_id
                self.error = ""
            self.t0 = time.perf_counter()
            self.seq = 0
            self.values = {}
            self.sending = set()
            self._profile = profile
            self._defs_synced = False
        # 从当前面板提取绑定(校验存在性)
        binds = self._panel_bindings(profile, panel_id)
        msgs = sorted({b[0] for b in binds})
        defs = self._sync_defs(profile, msgs)
        if isinstance(defs, dict) and defs.get("ok") is False:
            with self.lock:
                self.active = False
                self.error = defs.get("error", "")
            return defs
        # 同步到连接(注册+启用当前集合; 初始无启用报文 → 首次写值时逐个启用)
        res = app.can.live_sync(defs, enable=[])
        if isinstance(res, dict) and res.get("ok") is False:
            with self.lock:
                self.active = False
                self.error = res.get("error", "")
            return res
        with self.lock:
            self._defs_synced = True
        return {"ok": True, "panel_id": panel_id, "owner": owner_label,
                "signals": len(binds), "messages": len(msgs)}

    def stop(self, app=None) -> dict:
        with self.lock:
            was_active = self.active
            self.active = False
            self.paused = False
            self.panel_id = ""
            self.owner_id = ""
            self.owner_label = ""
            self.sending = set()
            self.values = {}
            self._profile = None
            self._defs_synced = False
        if app is not None and was_active:
            try:
                app.can.live_stop("")
            except Exception as e:                # noqa: BLE001
                self.error = str(e)
        return {"ok": True}

    def pause(self) -> None:
        """测试运行前: 暂停面板写值与回读(保留现场, 测试结束后恢复)。"""
        with self.lock:
            if self.active and not self.paused:
                self.paused = True

    def resume(self) -> None:
        with self.lock:
            if self.active and self.paused:
                self.paused = False
                self._defs_synced = False         # 连接重建后需要重新同步报文定义

    # ---------------------------------------------------------------- write
    def _check_lease(self, owner_id: str, admin: bool) -> dict:
        with self.lock:
            if not self.active:
                return {"ok": False, "code": "NOT_RUNNING",
                        "error": "面板未处于运行态"}
            if not self.is_owner(owner_id, admin):
                return {"ok": False, "code": "BENCH_LEASED",
                        "error": f"面板运行态由 {self.owner_label} 占用"}
            if self.paused:
                return {"ok": False, "code": "PAUSED",
                        "error": "测试运行中，面板已暂停"}
            self.error = ""
        return {"ok": True}

    @staticmethod
    def _normalize_value(value, meta: dict) -> float:
        """物理值规范化: 优先按 DBC/矩阵 min/max 钳位; 无范围时按位宽可表示范围。"""
        v = _sc.clamp_phys(value, meta)
        if meta.get("min") is None and meta.get("max") is None:
            try:
                v = _sc.decode_signal(_sc.encode_signal(v, meta), meta)
            except Exception:                     # noqa: BLE001
                pass
        return v

    def _ensure_defs(self, app, profile) -> dict:
        """首次写入前(或测试结束恢复后): 把项目报文定义同步给当前连接。"""
        with self.lock:
            need_sync = not self._defs_synced
            prof = self._profile or profile
            enable = set(self.sending)
        if not need_sync:
            return {"ok": True}
        import project_profile as pp
        try:
            defs = pp.load_message_defs(prof)
        except Exception as e:                    # noqa: BLE001
            return {"ok": False, "error": f"加载报文定义失败: {e}"}
        res = app.can.live_sync(defs, enable=enable)
        if isinstance(res, dict) and res.get("ok") is False:
            return res
        with self.lock:
            self._defs_synced = True
        return {"ok": True}

    def write(self, app, profile, msg: str, signal: str, value, *,
              owner_id: str = "", admin: bool = False) -> dict:
        """写单个信号(单控件单绑定)。"""
        res = self.write_many(app, profile,
                              [{"msg": msg, "signal": signal, "value": value}],
                              owner_id=owner_id, admin=admin)
        if not res.get("ok"):
            return res
        w0 = (res.get("written") or [{}])[0]
        return {"ok": True, "msg": msg, "signal": signal,
                "value": w0.get("value", value), "written": res["written"]}

    def write_many(self, app, profile, items: list, *,
                   owner_id: str = "", admin: bool = False) -> dict:
        """同时写多个信号(一个控件绑定多个 DBC 信号时一次全部下发)。
        items: [{"msg","signal","value"}, ...]
        先整体校验(租约/暂停/信号存在) → 再逐个写入; 任一失败返回 ok=False
        并带 written(已写入项) / failed(失败项)。"""
        lease = self._check_lease(owner_id, admin)
        if not lease.get("ok"):
            return lease
        if not isinstance(items, list) or not items:
            return {"ok": False, "code": "BAD_BINDING",
                    "error": "没有要写入的信号"}
        # 1) 整体校验(任一信号未定义 → 整体拒绝, 不写一半)
        norm = []
        invalid = []
        for it in items:
            if not isinstance(it, dict):
                invalid.append({"error": "条目必须是对象"})
                continue
            msg = str(it.get("msg") or "").strip()
            sig = str(it.get("signal") or "").strip()
            meta = _sc.find_signal(profile, msg, sig)
            if not meta:
                invalid.append({"msg": msg, "signal": sig,
                                "error": f"信号未在项目DBC/矩阵中定义: {msg}.{sig}"})
                continue
            norm.append({"msg": msg, "signal": sig,
                         "value": self._normalize_value(it.get("value"), meta)})
        if invalid:
            return {"ok": False, "code": "BAD_BINDING",
                    "error": invalid[0].get("error") or "信号绑定无效",
                    "failed": invalid}
        # 2) 报文定义同步(首次写入/恢复后)
        sync = self._ensure_defs(app, profile)
        if not sync.get("ok"):
            return sync
        # 3) 写入: 走 live_write_many(holder 一条命令同时写全部; 进程内逐个)
        res = app.can.live_write_many(
            [{"msg": it["msg"], "signal": it["signal"], "value": it["value"]}
             for it in norm])
        written = res.get("written") if isinstance(res.get("written"), list) else []
        failed = res.get("failed") if isinstance(res.get("failed"), list) else []
        if not written and not failed and not res.get("ok"):
            # 连接/持有进程错误: 整体失败
            return {"ok": False,
                    "code": res.get("code") or "ERROR",
                    "error": res.get("error") or "写入失败"}
        # 统一数值(与写入前的钳位值一致; 以请求值记录, 回读会校正)
        by_key = {(it["msg"], it["signal"]): it for it in norm}
        w_rec = []
        for w in written:
            k = (w.get("msg"), w.get("signal"))
            v = by_key[k]["value"] if k in by_key else w.get("value")
            w_rec.append({"msg": w.get("msg"), "signal": w.get("signal"),
                          "value": v})
        with self.lock:
            for it in w_rec:
                self.sending.add(it["msg"])
                self.values[self._key(it["msg"], it["signal"])] = {
                    "v": it["value"], "t_ms": self._now_ms(), "src": "tx"}
            if w_rec:
                self.seq += 1
        if failed or not res.get("ok"):
            return {"ok": False, "code": "WRITE_FAILED",
                    "error": (failed[0].get("error") if failed
                              else res.get("error")) or "部分信号写入失败",
                    "written": w_rec, "failed": failed}
        return {"ok": True, "written": w_rec}

    def stop_sending(self, app, msg: str = "", *, owner_id: str = "",
                     admin: bool = False) -> dict:
        with self.lock:
            if not self.active:
                return {"ok": True, "stopped": False}
            if not self.is_owner(owner_id, admin):
                return {"ok": False, "code": "BENCH_LEASED",
                        "error": f"面板运行态由 {self.owner_label} 占用"}
        res = app.can.live_stop(msg or "")
        if res.get("ok", True):
            with self.lock:
                if msg:
                    self.sending.discard(msg)
                else:
                    self.sending.clear()
                self.seq += 1
        return res

    # ---------------------------------------------------------------- state
    def poll_rx(self, app, profile) -> None:
        """读回总线帧 → 解码面板绑定信号 → 更新值缓存。"""
        import live_bridge as lb
        with self.lock:
            if not self.active or self.paused:
                return
            panel_id = self.panel_id
            sending = set(self.sending)
            prof = self._profile or profile
        if not panel_id:
            return
        try:
            bounds = self._panel_bindings(prof, panel_id)
        except Exception:                         # noqa: BLE001
            return
        want = {f"{m}|{s}" for m, s, _ in bounds}
        want_msgs = {m for m, _s, _ in bounds} | sending
        if not want:
            return
        res = app.can.live_read(2000)
        if not res.get("ok"):
            return
        frames = res.get("frames") or []
        if not frames:
            return
        idx = lb.msg_id_index(prof, want_msgs)
        if not idx:
            return
        decoded = lb.decode_frames(prof, frames, want=want, idx=idx)
        if not decoded:
            return
        changed = False
        with self.lock:
            for d in decoded:
                key, v = d["key"], d["v"]
                old = self.values.get(key)
                if old is not None and abs(float(old.get("v", 0)) - v) < 1e-9:
                    if old.get("src") == "tx":
                        # 写入值在总线上回读到 → 标记为 rx(仍保留写入时刻)
                        self.values[key] = {"v": v, "t_ms": old.get("t_ms"),
                                            "src": "rx"}
                        changed = True
                    continue
                self.values[key] = {"v": v, "t_ms": self._now_ms(), "src": "rx"}
                changed = True
        if changed:
            with self.lock:
                self.seq += 1

    def state(self, app, profile, since: int = 0) -> dict:
        with self.lock:
            cur = dict(self.values)
            return {
                "ok": True,
                "active": self.active,
                "paused": self.paused,
                "panel_id": self.panel_id,
                "owner": self.owner_label,
                "owner_id": self.owner_id,
                "seq": self.seq,
                "since": since,
                "values": cur,
                "sending": sorted(self.sending),
                "can": app.can.status() if app is not None else {},
                "error": self.error,
                "t_ms": self._now_ms() if self.active else 0,
            }

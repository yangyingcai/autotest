# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - CAN设备连接会话(服务端持有)
================================================
运行配置面板的"连接/断开"控制 CAN 设备连接状态(不再对应"开始测试"):
  · 连接: 服务端按当前配置(接口/通道/波特率/FD)打开CAN设备并保持连接 → 状态"已连接"
  · 断开: 关闭CAN设备释放接口 → 状态"未连接"
  · 测试运行协同: 测试由 main.py 子进程执行并自行打开CAN设备, 所以运行开始前
    先释放服务端持有的连接, 测试结束且无排队时若之前处于已连接状态则后台自动重连。
"""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Optional

import yaml

import runtime as _rt

log = logging.getLogger("ic_popup.can_session")


class CanSession:
    def __init__(self, data_root: str):
        self.data_root = os.path.abspath(data_root)
        self.lock = threading.RLock()
        # 已连接句柄: 非ZLG为进程内 CANSender; ZLG为独立持有子进程 Popen
        # (见 can_holder.py: 避免长驻服务进程的ZLG DLL失败后被污染而一直连不上)
        self._tx = None
        self.ZLG_OPEN_TIMEOUT_S = 90.0             # 等持有子进程打开ZLG设备的最长时间
        # ZLG设备号探测回调(由GUI装配; 未装配则不探测硬件): 打开失败时提示其它可用设备号
        self.device_hint_fn = None
        self.connecting = False
        self.error = ""
        self.params = {"iface": "zlg", "ch": "0", "device_index": "0",
                       "bitrate": "500000", "dbitrate": "",
                       "protocol": "", "canfd_standard": "",
                       "brs": None, "abit_sample": None,
                       "dbit_sample": None}
        self.want_connected = False                # 用户期望处于"已连接"状态
        self._resume_after_run = False
        self._last_conn_ts = 0.0                   # 最近一次成功连接时间
        self._release_ts = 0.0                     # 最近一次因测试运行临时释放的时间
        self._run_ended_ts = 0.0                   # 最近一次测试结束(空闲)时间
        self.reconnect_delay_s = 5.0               # 测试结束后自动重连的宽限期(秒)
        self._pending_cancel = threading.Event()   # 置位=取消尚未执行的后台重连
        self.on_connected = None                   # 连接成功后回调(用于清除过期的错误横幅)
        self._holder_q = None                      # 持有子进程 stdout 行队列(全部行)
        self._holder_lock = threading.RLock()
        self._holder_shared_q = None               # 持有进程: 两个消费者共享的队列(uds/同步)
        self._holder_disp_lock = threading.RLock()
        self._holder_uds_q = queue.Queue()         # 持有进程: @@UDS_RESULT@@ 结果
        self._holder_sync_q = queue.Queue()        # 持有进程: @@SYNC_RESULT@@ 结果
        self._holder_rx_q = queue.Queue()          # 持有进程: @@RX_RESULT@@ 结果
        self._holder_raw_q = queue.Queue()         # 持有进程: 其它未识别行(诊断)

    # ---- 配置 ----
    def _load_cfg(self, iface, ch, bitrate, dbitrate, *,
                  device_index=None, protocol="", canfd_standard="", brs=None,
                  abit_sample=None, dbit_sample=None) -> dict:
        cfg_path = os.path.join(self.data_root, "config", "can_config.yaml")
        if not os.path.isfile(cfg_path):
            cfg_path = _rt.resource_path("config", "can_config.yaml")
        with open(cfg_path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        can = cfg.setdefault("can", {})
        # 同型号多ZLG设备: 用设备序号选择(0=第1台, 1=第2台...);
        # 与 CANSender → ZlgCanBus(device_index=...) 链路一致
        zcfg = can.get("zlg") or {}
        can["zlg"] = zcfg
        if device_index not in (None, ""):
            try:
                di = int(device_index)
            except (TypeError, ValueError):
                raise ValueError(f"ZLG设备序号非法: {device_index!r}")
            if di < 0 or di > 15:
                raise ValueError("ZLG设备序号须为 0~15")
            zcfg["device_index"] = di
        else:
            zcfg.setdefault("device_index", 0)
        # CAN/CANFD 参数归一化(非法输入抛 ValueError, 由 GUI 返回 400)
        o = _rt.normalize_can_opts(
            protocol=protocol,
            bitrate=bitrate or can.get("bitrate", 500000),
            dbitrate=dbitrate,
            canfd_standard=canfd_standard,
            brs=brs,
            abit_sample=abit_sample,
            dbit_sample=dbit_sample)
        can["interface"] = str(iface or can.get("interface", "virtual"))
        can["channel"] = str(ch if ch not in (None, "") else can.get("channel", "0"))
        can["bitrate"] = o["bitrate"]
        can["fd"] = o["fd"]
        can["dbitrate"] = o["dbitrate"] if o["dbitrate"] else 0
        can["canfd_standard"] = o["canfd_standard"]
        can["brs"] = o["brs"]
        can["abit_sample"] = o["abit_sample"]
        can["dbit_sample"] = o["dbit_sample"]
        return cfg

    # ---- ZLG持有子进程(can_holder.py) ----
    @staticmethod
    def _is_zlg(iface: str) -> bool:
        return str(iface or "").startswith("zlg")

    def _holder_cmd(self) -> list:
        if getattr(sys, "frozen", False):
            # 便携版单exe: 自身以 --can-hold 启动持有进程(launcher.py 分发)
            exe = sys.executable or os.path.join(_rt.CODE_ROOT, "IC_AUTOTEST.exe")
            return [exe, "--can-hold"]
        return [sys.executable, "-X", "utf8",
                os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "can_holder.py")]

    def _spawn_holder(self, cfg: dict):
        """启动独立进程打开并持有ZLG设备; 失败抛 RuntimeError(带子进程错误原因)。"""
        flags = 0
        if os.name == "nt":
            flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        proc = subprocess.Popen(
            self._holder_cmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=_rt.CODE_ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            creationflags=flags)
        try:
            payload = json.dumps({"cfg": cfg}, ensure_ascii=False) + "\n"
            proc.stdin.write(payload.encode("utf-8"))
            proc.stdin.flush()
            self._holder_q = None
            q = queue.Queue()
            # 先读第一行(OK/ERR), 带超时; 期间不启动命令分发线程
            q0 = queue.Queue()

            def _first_reader() -> None:
                try:
                    raw = proc.stdout.readline()
                    q0.put(raw.decode("utf-8", errors="replace").strip()
                           if raw else None)
                except Exception:                  # noqa: BLE001
                    q0.put(None)

            threading.Thread(target=_first_reader, daemon=True,
                             name="can-holder-init").start()
            try:
                line = q0.get(timeout=self.ZLG_OPEN_TIMEOUT_S)
            except queue.Empty:
                raise RuntimeError(
                    f"CAN设备打开超时({self.ZLG_OPEN_TIMEOUT_S:.0f}s)") from None
            if line is None:
                raise RuntimeError("CAN持有进程异常退出(无返回信息)")
            if line.startswith("OK"):
                self._holder_q = q
                # 清空旧的分类队列(防止上一条连接残留结果串到新连接)
                for _q in (self._holder_uds_q, self._holder_sync_q,
                           self._holder_rx_q, self._holder_raw_q):
                    while True:
                        try:
                            _q.get_nowait()
                        except queue.Empty:
                            break

                def _reader() -> None:
                    """读持有进程所有 stdout 行并分发到分类队列(按 @@...@@ 前缀):
                    @@UDS_RESULT@@ / @@SYNC_RESULT@@ / @@RX_RESULT@@ / 其它。
                    (原实现单队列消费, 一旦面板命令与UDS并存会互相吞掉结果)"""
                    try:
                        while True:
                            raw = proc.stdout.readline()
                            if not raw:
                                break
                            ln = raw.decode("utf-8", errors="replace").strip()
                            if ln.startswith("@@UDS_RESULT@@"):
                                self._holder_uds_q.put(
                                    json.loads(ln[len("@@UDS_RESULT@@"):]))
                            elif ln.startswith("@@SYNC_RESULT@@"):
                                self._holder_sync_q.put(
                                    json.loads(ln[len("@@SYNC_RESULT@@"):]))
                            elif ln.startswith("@@RX_RESULT@@"):
                                self._holder_rx_q.put(
                                    json.loads(ln[len("@@RX_RESULT@@"):]))
                            else:
                                self._holder_raw_q.put(ln)
                    except Exception:              # noqa: BLE001
                        pass
                    finally:
                        for _q in (self._holder_uds_q, self._holder_sync_q,
                                   self._holder_rx_q, self._holder_raw_q):
                            try:
                                _q.put(None)       # 通知等待方: 进程已退出
                            except Exception:      # noqa: BLE001
                                pass

                threading.Thread(target=_reader, daemon=True,
                                 name="can-holder-read").start()
                return proc
            if line.startswith("ERR:"):
                raise RuntimeError(line[4:].strip() or "CAN设备打开失败")
            raise RuntimeError(
                line or "CAN持有进程异常退出(无返回信息)")
        except Exception:
            self._stop_proc(proc)
            raise

    @staticmethod
    def _stop_proc(proc) -> None:
        """停止持有子进程: 先关stdin让其优雅关闭CAN(记录冷却时间戳), 超时再终止。"""
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except Exception:                  # noqa: BLE001
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:                  # noqa: BLE001
                    pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:                  # noqa: BLE001
                    pass
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:                  # noqa: BLE001
                    pass
        finally:
            for stream in (getattr(proc, "stdin", None),
                           getattr(proc, "stdout", None)):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:                  # noqa: BLE001
                    pass

    @staticmethod
    def _stop_tx(tx) -> None:
        """统一关闭连接句柄: CANSender(非ZLG) 或 持有子进程Popen(ZLG)。"""
        if tx is None:
            return
        if hasattr(tx, "shutdown"):
            try:
                tx.shutdown()
            except Exception:                      # noqa: BLE001
                pass
        else:
            CanSession._stop_proc(tx)

    def _tx_alive(self) -> bool:
        tx = self._tx
        if tx is None:
            return False
        if hasattr(tx, "poll"):                    # 持有子进程
            return tx.poll() is None
        return True

    # ---- 连接 / 断开 ----
    def connect(self, iface: str = "zlg", ch: str = "0",
                bitrate: str = "500000", dbitrate: str = "",
                device_index=None, protocol: str = "",
                canfd_standard: str = "", brs=None,
                abit_sample=None, dbit_sample=None,
                _auto: bool = False) -> dict:
        with self.lock:
            if self._tx is not None:
                if self._tx_alive():
                    return {"ok": True, "connected": True, **self.status()}
                self._tx = None                    # 持有进程已退出: 清理后可重连
            if _auto and self._pending_cancel.is_set():
                return {"ok": False, "connected": False,
                        **{**self.status(), "error": "cancelled"}}
            self.connecting = True
            self.error = ""
        try:
            cfg = self._load_cfg(iface, ch, bitrate, dbitrate,
                                 device_index=device_index,
                                 protocol=protocol,
                                 canfd_standard=canfd_standard, brs=brs,
                                 abit_sample=abit_sample,
                                 dbit_sample=dbit_sample)
        except ValueError as e:
            with self.lock:
                self.connecting = False
                self.error = str(e)
            raise                               # 参数错误 → GUI 返回 400
        tx = None
        try:
            if self._is_zlg(cfg["can"].get("interface")):
                # ZLG: 独立持有进程打开设备(失败不污染GUI服务进程DLL状态,
                # 下次连接仍是全新进程, 不会出现"一次失败后一直失败")
                tx = self._spawn_holder(cfg)
            else:
                from can_interface import CANSender
                tx = CANSender(cfg)
                tx.open_bus()                      # 只打开设备, 不发周期帧(内部自带退避重试)
        except Exception as e:                     # noqa: BLE001
            self._stop_tx(tx)
            msg = str(e)
            # ZLG打开失败: 探测另一台同型号设备是否可用(有空闲设备时提示切换设备号)
            try:
                fn = getattr(self, "device_hint_fn", None)
                if fn is not None and self._is_zlg(cfg["can"].get("interface")):
                    can = cfg["can"]
                    z = can.get("zlg") or {}
                    def _int(v, default):
                        try:
                            return int(str(v).strip())
                        except (TypeError, ValueError):
                            return default
                    cur = _int(z.get("device_index", 0) or 0, 0)
                    payload = {
                        "channel": _int(can.get("channel", 0) or 0, 0),
                        "bitrate": _int(can.get("bitrate", 500000) or 500000, 500000),
                        "data_bitrate": _int(
                            can.get("dbitrate") or 2000000, 2000000),
                        "fd": bool(can.get("fd")),
                        "canfd_standard": 1 if can.get("canfd_standard") else 0,
                        "brs": bool(can.get("brs", True)),
                        "abit_sample": can.get("abit_sample"),
                        "dbit_sample": can.get("dbit_sample"),
                    }
                    hint = str(fn(cur, payload) or "")
                    if hint:
                        msg = msg + " | " + hint
            except Exception:                      # noqa: BLE001
                pass
            with self.lock:
                self.connecting = False
                self.error = msg
                if not _auto:                      # 自动重连失败不覆盖用户的"已连接"期望
                    self.want_connected = False
            log.warning("CAN设备连接失败: %s", msg)
            return {"ok": False, "connected": False, "error": msg,
                    **self.status()}
        with self.lock:
            if _auto and self._pending_cancel.is_set():
                # 打开设备期间用户已发起新运行(要接管设备) → 本次自动重连作废
                self.connecting = False
                cancelled = True
            else:
                cancelled = False
                self._tx = tx
                self.connecting = False
                self.error = ""
                self.want_connected = True
                if not _auto:
                    self._pending_cancel.clear()   # 手动连接成功: 清旧取消信号
                self._last_conn_ts = time.time()
                can = cfg["can"]
                self.params = {"iface": can.get("interface", iface),
                               "ch": str(can.get("channel", ch)),
                               "device_index": str(
                                   (can.get("zlg") or {}).get("device_index", 0)),
                               "bitrate": str(can.get("bitrate", bitrate)),
                               "dbitrate": str(can.get("dbitrate") or ""),
                               "protocol": "canfd" if can.get("fd") else "can",
                               "canfd_standard": ("noniso" if can.get("canfd_standard")
                                                  else "iso"),
                               "brs": bool(can.get("brs")),
                               "abit_sample": can.get("abit_sample"),
                               "dbit_sample": can.get("dbit_sample")}
        if cancelled:
            self._stop_tx(tx)                      # 立即释放, 把设备留给测试子进程
            log.info("CAN自动重连作废(新运行已接管设备)")
            return {"ok": False, "connected": False,
                    **{**self.status(), "error": "cancelled"}}
        log.info("CAN设备已连接: %s", self.params)
        if self.on_connected:
            try:
                self.on_connected()
            except Exception:                      # noqa: BLE001
                pass
        return {"ok": True, "connected": True, **self.status()}

    def disconnect(self) -> dict:
        with self.lock:
            tx = self._tx
            self._tx = None
            self.want_connected = False
            self._resume_after_run = False
            self._pending_cancel.set()            # 同时取消待执行的后台重连
            self.error = ""
            self.connecting = False
        if tx is not None:
            self._stop_tx(tx)
            log.info("CAN设备已断开")
        return {"ok": True, "connected": False, **self.status()}

    # ---- 与测试运行协同 ----
    def release_for_run(self) -> None:
        """测试子进程启动前: 释放服务端持有的CAN连接(设备交给测试进程)。
        同时置位取消事件: 若上一次运行结束时排上的"后台自动重连"线程还没打开设备,
        让它直接放弃 —— 否则它会和测试子进程抢同一个ZLG通道, 造成
        "打开→关闭→打开"的设备反复操作, 触发固件 StartCAN=0 坏状态。"""
        with self.lock:
            self._pending_cancel.set()            # 取消尚未执行的后台重连
            if self.want_connected:
                # 保持"运行后自动重连"意图: 即使上一轮 reconnect_after_run 已
                # 把 _resume_after_run 消费掉(处于宽限期), 新运行结束后仍要恢复
                self._resume_after_run = True
            tx = self._tx
            if tx is not None:
                self._tx = None
                self._release_ts = time.time()
        if tx is not None:
            self._stop_tx(tx)
            log.info("测试运行: 临时释放CAN连接(结束后自动重连)")

    def reconnect_after_run(self) -> None:
        """测试结束且无排队: 若之前为已连接状态, 后台自动重连。

        宽限期(reconnect_delay_s): 用户很可能在停止后立刻再运行(手动重试/换用例)。
        若一结束就自动打开ZLG设备, 下一次运行的 release_for_run 会立刻把它关掉,
        形成"打开→关闭→打开"—— 正是 ZLG 固件 StartCAN=0 坏状态的触发条件。
        因此先等一个宽限期, 期间若被 release_for_run 取消(置位 _pending_cancel)
        就不重连, 把设备留给即将启动的测试子进程。"""
        with self.lock:
            if not (self._resume_after_run and self.want_connected) \
                    or self._tx_alive():
                return
            self._pending_cancel.clear()           # 新一轮重连: 清掉旧取消信号
            params = dict(self.params)
        self._run_ended_ts = time.time()
        wait = float(self.reconnect_delay_s or 0)

        def _worker():
            if wait > 0 and self._pending_cancel.wait(wait):
                log.info("CAN自动重连已取消(有新的测试运行要接管设备)")
                return
            with self.lock:
                if self._pending_cancel.is_set() or self._tx_alive():
                    return
                if not self.want_connected:
                    return
                self._resume_after_run = False     # 真正执行重连才消费恢复意图
            self.connect(_auto=True, **params)

        threading.Thread(target=_worker, daemon=True,
                         name="can-reconnect").start()

    # ---- UDS 配置字下发(复用当前连接) ----
    def uds_send(self, entries: list, uds_can: dict = None,
                 security: dict = None) -> dict:
        """通过当前已打开的 CAN 连接下发 UDS 请求序列(ISO-TP).
        ZLG 经持有子进程执行(设备句柄在子进程内); 其它接口在进程内用 CANSender.
        security: {enabled, level, dll_path, variant} — 2E 前 0x27 安全访问解锁"""
        with self.lock:
            tx = self._tx
            if tx is None or not self._tx_alive():
                return {"ok": False, "results": [],
                        "error": "CAN 未连接: 请先点击『🔌 连接』打开CAN设备"}
            is_holder = hasattr(tx, "poll")
            q = self._holder_q
        if is_holder:
            def _jentry(e):
                d = e.get("data")
                if isinstance(d, (bytes, bytearray)):
                    d = bytes(d).hex(" ").upper()
                sid = e.get("sid") if e.get("sid") is not None else e.get("code")
                if isinstance(sid, int):
                    sid = f"{sid:02X}"
                return {"sid": sid, "data": d or "",
                        "remark": str(e.get("remark") or "")}
            payload = {
                "cmd": "uds_send",
                "entries": [_jentry(e) for e in (entries or [])],
                "can": dict(uds_can or {}),
                "security": dict(security or {}),
            }
            with self._holder_lock:
                if tx.poll() is not None or q is None:
                    return {"ok": False, "results": [],
                            "error": "CAN设备持有进程已退出, 请重新连接"}
                try:
                    tx.stdin.write(
                        (json.dumps(payload, ensure_ascii=False) + "\n")
                        .encode("utf-8"))
                    tx.stdin.flush()
                except Exception as e:            # noqa: BLE001
                    return {"ok": False, "results": [],
                            "error": f"发送UDS命令失败: {e}"}
                deadline = time.time() + 30.0
                while time.time() < deadline:
                    try:
                        res = self._holder_uds_q.get(
                            timeout=max(0.05, deadline - time.time()))
                    except queue.Empty:
                        break
                    if res is None:
                        return {"ok": False, "results": [],
                                "error": "CAN设备持有进程已退出"}
                    return res if isinstance(res, dict) else {
                        "ok": False, "results": [],
                        "error": "UDS结果解析失败"}
                return {"ok": False, "results": [],
                        "error": "UDS下发超时(无结果返回)"}
        try:
            import uds_config
            return uds_config.send_entries(tx, entries or [], uds_can or {},
                                           security=security)
        except Exception as e:                    # noqa: BLE001
            return {"ok": False, "results": [], "error": str(e)}

    def status(self) -> dict:
        with self.lock:
            if self._tx is not None and not self._tx_alive():
                self._tx = None                    # 持有进程已退出
                if not self.error:
                    self.error = "CAN设备持有进程已退出"
            return {
                "connected": self._tx is not None,
                "connecting": bool(self.connecting),
                "want_connected": bool(self.want_connected),
                "interface": self.params.get("iface", ""),
                "channel": self.params.get("ch", ""),
                "device_index": self.params.get("device_index", "0"),
                "bitrate": self.params.get("bitrate", ""),
                "dbitrate": self.params.get("dbitrate", ""),
                "protocol": self.params.get("protocol", ""),
                "canfd_standard": self.params.get("canfd_standard", ""),
                "brs": self.params.get("brs"),
                "abit_sample": self.params.get("abit_sample"),
                "dbit_sample": self.params.get("dbit_sample"),
                "error": self.error,
            }

    # ---- 面板/曲线: 运行态读写(复用当前连接) ----
    def _holder_cmd_sync(self, payload: dict, q, parse=None,
                         timeout: float = 5.0) -> dict:
        """向持有子进程发一条命令并等分类队列结果(uds_send 之外的同步命令)。"""
        with self.lock:
            tx = self._tx
            if tx is None or not self._tx_alive() or not hasattr(tx, "poll"):
                return {"ok": False, "error": "CAN 未连接"}
            q_ = self._holder_q
            with self._holder_lock:
                if tx.poll() is not None or q_ is None:
                    return {"ok": False, "error": "CAN设备持有进程已退出"}
                try:
                    tx.stdin.write(
                        (json.dumps(payload, ensure_ascii=False) + "\n")
                        .encode("utf-8"))
                    tx.stdin.flush()
                except Exception as e:            # noqa: BLE001
                    return {"ok": False, "error": f"发送命令失败: {e}"}
                deadline = time.time() + max(0.2, float(timeout))
                while time.time() < deadline:
                    try:
                        res = q.get(timeout=max(0.05, deadline - time.time()))
                    except queue.Empty:
                        break
                    if res is None:
                        return {"ok": False, "error": "CAN设备持有进程已退出"}
                    if parse is None:
                        return res
                    try:
                        return parse(res)
                    except Exception as e:        # noqa: BLE001
                        return {"ok": False, "error": f"结果解析失败: {e}"}
                return {"ok": False, "error": "命令超时(无结果返回)"}

    @staticmethod
    def _msg_specs_for_holder(defs: dict) -> list:
        """profile 的 MessageDef dict → 持有进程可序列化报文规格(JSON 版)"""
        out = []
        for name, m in (defs or {}).items():
            out.append({
                "name": name,
                "msg_id": int(getattr(m, "msg_id", 0)),
                "cycle_ms": int(getattr(m, "cycle_ms", 100) or 100),
                "dlc": int(getattr(m, "dlc", 8) or 8),
                "signals": {sn: {"start_bit": int(sd.start_bit),
                                 "length": int(sd.length),
                                 "scale": float(sd.scale or 1.0),
                                 "offset": float(sd.offset or 0.0),
                                 "init": sd.init}
                            for sn, sd in (m.signals or {}).items()},
            })
        return out

    def live_sync(self, defs: dict, enable=None) -> dict:
        """同步报文定义/启用集合到当前连接(面板运行态首次使用; 幂等注册覆盖)。"""
        specs = self._msg_specs_for_holder(defs)
        with self.lock:
            tx = self._tx
            if tx is None or not self._tx_alive():
                return {"ok": False, "error": "CAN 未连接"}
            is_holder = hasattr(tx, "poll")
        if is_holder:
            return self._holder_cmd_sync(
                {"cmd": "tx_sync", "msgs": specs,
                 "enable": list(enable) if enable is not None else []},
                self._holder_sync_q)
        # 进程内 CANSender
        try:
            tx.register_all(defs.values())
            # register_message 默认停发(避免面板运行态误发全量报文);
            # 这里显式启用请求的报文, 不重置信号值
            tx.enable_only(list(enable or []), reset=False)
            return {"ok": True,
                    "enabled": list(enable or [])}
        except Exception as e:                    # noqa: BLE001
            return {"ok": False, "error": str(e)}

    def live_write(self, msg_name: str, signal: str, value: float) -> dict:
        """面板运行态写单信号(按报文周期发送)。"""
        res = self.live_write_many([{"msg": msg_name, "signal": signal,
                                     "value": value}])
        if not res.get("ok"):
            return res
        return {"ok": True}

    def live_write_many(self, items: list) -> dict:
        """同时写多个信号(一个控件绑定多个DBC信号):
        ZLG 持有进程走一条 tx_set_many 命令(同一时刻全部生效);
        进程内 CANSender 逐个 external_tx(同一任务节拍内发出)。"""
        with self.lock:
            tx = self._tx
            if tx is None or not self._tx_alive():
                return {"ok": False, "error": "CAN 未连接: 请先在工作台连接CAN设备",
                        "written": [], "failed": []}
            is_holder = hasattr(tx, "poll")
        clean = [{"msg": str(it.get("msg") or ""),
                  "signal": str(it.get("signal") or ""),
                  "value": it.get("value")}
                 for it in (items or []) if isinstance(it, dict)]
        if not clean:
            return {"ok": False, "error": "没有要写入的信号",
                    "written": [], "failed": []}
        if is_holder:
            return self._holder_cmd_sync(
                {"cmd": "tx_set_many", "items": clean}, self._holder_sync_q)
        written, failed = [], []
        for it in clean:
            try:
                tx.external_tx(it["msg"], it["signal"], it["value"])
                written.append(it)
            except Exception as e:                # noqa: BLE001
                failed.append({"msg": it["msg"], "signal": it["signal"],
                               "error": str(e)})
        return {"ok": not failed, "written": written, "failed": failed,
                "error": (failed[0]["error"] if failed else "")}

    def live_stop(self, msg_name: str = "") -> dict:
        """面板运行态停发报文(空=全部停发)。"""
        with self.lock:
            tx = self._tx
            if tx is None or not self._tx_alive():
                return {"ok": True, "stopped": False}
            is_holder = hasattr(tx, "poll")
        if is_holder:
            return self._holder_cmd_sync(
                {"cmd": "tx_stop", "msg": msg_name or ""}, self._holder_sync_q)
        try:
            tx.external_stop(msg_name or "")
            return {"ok": True}
        except Exception as e:                    # noqa: BLE001
            return {"ok": False, "error": str(e)}

    def live_read(self, max_frames: int = 2000) -> dict:
        """读回总线帧(面板/曲线订阅用) → {"ok":true,"frames":[[id,"hex",ts_us],...]}"""
        with self.lock:
            tx = self._tx
            if tx is None or not self._tx_alive():
                return {"ok": False, "error": "CAN 未连接", "frames": []}
            is_holder = hasattr(tx, "poll")
        if is_holder:
            return self._holder_cmd_sync(
                {"cmd": "rx_poll", "max": int(max_frames or 2000)},
                self._holder_rx_q,
                parse=lambda r: {"ok": bool(r.get("ok", True)),
                                 "frames": r.get("frames") or [],
                                 "error": r.get("error", "")},
                timeout=3.0)
        # 进程内 CANSender: 直接读回
        try:
            frames = tx.external_rx_poll()
            if max_frames and len(frames) > max_frames:
                frames = frames[:int(max_frames)]
            out = [[int(f[0]), bytes(f[1]).hex(), int(f[2] or 0)] for f in frames]
            return {"ok": True, "frames": out}
        except Exception as e:                    # noqa: BLE001
            return {"ok": False, "error": str(e), "frames": []}

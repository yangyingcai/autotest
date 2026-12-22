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

import logging
import os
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
        self._tx = None                            # CANSender 实例(仅打开, 不发帧)
        self.connecting = False
        self.error = ""
        self.params = {"iface": "zlg", "ch": "0",
                       "bitrate": "500000", "dbitrate": ""}
        self.want_connected = False                # 用户期望处于"已连接"状态
        self._resume_after_run = False
        self._last_conn_ts = 0.0                   # 最近一次成功连接时间
        self._release_ts = 0.0                     # 最近一次因测试运行临时释放的时间
        self.on_connected = None                   # 连接成功后回调(用于清除过期的错误横幅)

    # ---- 配置 ----
    def _load_cfg(self, iface, ch, bitrate, dbitrate) -> dict:
        cfg_path = os.path.join(self.data_root, "config", "can_config.yaml")
        if not os.path.isfile(cfg_path):
            cfg_path = _rt.resource_path("config", "can_config.yaml")
        with open(cfg_path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        can = cfg.setdefault("can", {})
        can["interface"] = str(iface or can.get("interface", "virtual"))
        can["channel"] = str(ch if ch not in (None, "") else can.get("channel", "0"))
        try:
            can["bitrate"] = int(bitrate or can.get("bitrate", 500000))
        except (TypeError, ValueError):
            pass
        if dbitrate:
            try:
                can["dbitrate"] = int(dbitrate)
                can["fd"] = True
            except (TypeError, ValueError):
                pass
        else:
            can["fd"] = False
        return cfg

    # ---- 连接 / 断开 ----
    def connect(self, iface: str = "zlg", ch: str = "0",
                bitrate: str = "500000", dbitrate: str = "") -> dict:
        with self.lock:
            if self._tx is not None:
                return {"ok": True, "connected": True, **self.status()}
            self.connecting = True
            self.error = ""
        cfg = self._load_cfg(iface, ch, bitrate, dbitrate)
        tx = None
        try:
            from can_interface import CANSender
            tx = CANSender(cfg)
            tx.open_bus()                          # 只打开设备, 不发周期帧(内部自带退避重试)
        except Exception as e:                     # noqa: BLE001
            if tx is not None:
                try:
                    tx.shutdown()
                except Exception:                  # noqa: BLE001
                    pass
            with self.lock:
                self.connecting = False
                self.error = str(e)
                self.want_connected = False
            log.warning("CAN设备连接失败: %s", e)
            return {"ok": False, "connected": False, "error": str(e),
                    **self.status()}
        with self.lock:
            self._tx = tx
            self.connecting = False
            self.error = ""
            self.want_connected = True
            self._last_conn_ts = time.time()
            self.params = {"iface": cfg["can"].get("interface", iface),
                           "ch": str(cfg["can"].get("channel", ch)),
                           "bitrate": str(cfg["can"].get("bitrate", bitrate)),
                           "dbitrate": str(dbitrate or "")}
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
            self.error = ""
            self.connecting = False
        if tx is not None:
            try:
                tx.shutdown()
            except Exception:                      # noqa: BLE001
                pass
            log.info("CAN设备已断开")
        return {"ok": True, "connected": False, **self.status()}

    # ---- 与测试运行协同 ----
    def release_for_run(self) -> None:
        """测试子进程启动前: 释放服务端持有的CAN连接(设备交给测试进程)"""
        with self.lock:
            tx = self._tx
            if tx is None:
                return
            self._tx = None
            self._resume_after_run = bool(self.want_connected)
            self._release_ts = time.time()
        try:
            tx.shutdown()
        except Exception:                          # noqa: BLE001
            pass
        log.info("测试运行: 临时释放CAN连接(结束后自动重连)")

    def reconnect_after_run(self) -> None:
        """测试结束且无排队: 若之前为已连接状态, 后台自动重连"""
        with self.lock:
            if not (self._resume_after_run and self.want_connected) \
                    or self._tx is not None:
                return
            self._resume_after_run = False
            params = dict(self.params)
        threading.Thread(target=lambda: self.connect(**params),
                         daemon=True, name="can-reconnect").start()

    def status(self) -> dict:
        with self.lock:
            return {
                "connected": self._tx is not None,
                "connecting": bool(self.connecting),
                "want_connected": bool(self.want_connected),
                "interface": self.params.get("iface", ""),
                "channel": self.params.get("ch", ""),
                "bitrate": self.params.get("bitrate", ""),
                "dbitrate": self.params.get("dbitrate", ""),
                "error": self.error,
            }

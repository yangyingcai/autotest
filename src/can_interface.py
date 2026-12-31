# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - CAN发送层
=========================================
基于 python-can 的多硬件适配发送层，负责:
  1. 总线初始化（virtual / PCAN / Kvaser / Vector / SocketCAN），统一 500kbps
  2. 周期报文引擎（10ms节拍），信号级置值: tx_signal(msg_name, signal, value)
  3. 事件帧发送 / 全部报文停发(模拟CAN超时/信号丢失) / 恢复
  4. 报文日志(TRC格式)与发送记录

被测仪表(IC)通过同一总线接收这些报文 —— 本脚本即"仿真CCU/BMS/TPMS等节点"。

Author : AI Test Automation
Spec   : 《徐工座舱IC仪表事件报警弹窗规范 V2.6》
         AI-CG-001-SPEC-AI测试用例生成规范Spec-徐工IC报警弹窗-V1.0
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import can

log = logging.getLogger("ic_popup.can")


def _opt_num(v):
    """可空数值(采样点): None/空串 → None(设备默认), 支持 87.5 这类小数"""
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f


# ---------------------------------------------------------------- data model

@dataclass
class SignalDef:
    """信号定义（Intel/小端布局，用于打包报文数据）"""
    start_bit: int          # 起始位（LSB first）
    length: int             # 位长
    scale: float = 1.0      # 因子
    offset: float = 0.0     # 偏移
    init: int = 0           # 初始/默认物理值


@dataclass
class MessageDef:
    """报文定义: ID + 周期 + 信号布局"""
    name: str
    msg_id: int                       # 11位或29位CAN ID
    cycle_ms: int                     # 周期(ms); 0=事件触发型
    signals: Dict[str, SignalDef] = field(default_factory=dict)
    extended: bool = True             # 0x18xxxxxx 均为29位扩展帧
    dlc: int = 8

    def build_state(self) -> Dict[str, float]:
        """信号名 -> 当前物理值"""
        return {s: d.init for s, d in self.signals.items()}


# ---------------------------------------------------------------- pack/unpack

def timeout_threshold_ms(cycle_ms: int) -> int:
    """CAN超时阈值（模板B规则）: <50ms→500 | 50~499→×10 | 500~1999→5000 | ≥2000→×5"""
    if cycle_ms < 50:
        return 500
    if cycle_ms < 500:
        return cycle_ms * 10
    if cycle_ms < 2000:
        return 5000
    return cycle_ms * 5


def pack_signals(msg: MessageDef, values: Dict[str, float]) -> bytes:
    """按Intel格式将信号物理值打包进8字节数据（raw = (phys - offset)/scale）"""
    data = bytearray(msg.dlc)
    for name, val in values.items():
        sig = msg.signals.get(name)
        if sig is None:
            raise KeyError(f"信号 {name} 未定义在报文 {msg.name}")
        raw = int(round((float(val) - sig.offset) / sig.scale))
        raw = max(0, min(raw, (1 << sig.length) - 1))   # 钳位到无符号范围
        _insert_bits(data, sig.start_bit, sig.length, raw)
    return bytes(data)


def _insert_bits(data: bytearray, start: int, length: int, raw: int) -> None:
    """Intel格式位插入: start_bit = byte*8 + bit(LSB=0..7), 与E20矩阵编址一致"""
    for i in range(length):
        bit_pos = start + i
        byte_idx, bit_in_byte = divmod(bit_pos, 8)
        mask = 1 << bit_in_byte                # LSB-first (Intel)
        if raw & (1 << i):
            data[byte_idx] |= mask
        else:
            data[byte_idx] &= ~mask & 0xFF


# ---------------------------------------------------------------- interface

class CANSender:
    """
    CAN发送器（仿真源节点）

    用法:
        bus = CANSender(cfg)
        bus.start()                          # 启动周期发送引擎
        bus.tx_signal("CCU_VehFltLvl_Msg", "CCU_VehFltLvl", 0x4)   # 置触发值
        bus.stop_tx("CCU_VehFltLvl_Msg")     # 模拟报文停发(CAN超时)
        bus.resume_tx("CCU_VehFltLvl_Msg")   # 恢复发送
        bus.shutdown()
    """

    EXTERNAL_RX_MAX = 2000                 # 面板/曲线单次读回最多帧数

    def __init__(self, cfg: dict):
        self._cfg = cfg                     # zlg段等硬件特定配置用
        can_cfg = cfg["can"]
        self.interface: str = can_cfg.get("interface", "virtual")
        self.channel: str = str(can_cfg.get("channel", "PCAN_USBBUS1"))
        self.bitrate: int = int(can_cfg.get("bitrate", 500000))
        self.fd: bool = bool(can_cfg.get("fd", False))
        self.dbitrate: int = int(can_cfg.get("dbitrate", 2000000) or 2000000)
        # CANFD 参数: 标准(0=ISO 1=非ISO) / 加速(BRS) / 仲裁·数据域采样点(%)
        self.canfd_standard: int = int(can_cfg.get("canfd_standard", 0) or 0)
        self.brs: bool = bool(can_cfg.get("brs", True))
        self.abit_sample = _opt_num(can_cfg.get("abit_sample"))
        self.dbit_sample = _opt_num(can_cfg.get("dbit_sample"))
        self.task_period_ms: int = int(can_cfg.get("tx", {}).get("task_period_ms", 10))
        self.padding: bool = bool(can_cfg.get("padding", True))

        self._messages: Dict[str, MessageDef] = {}
        self._state: Dict[str, Dict[str, float]] = {}
        self._enabled: Dict[str, bool] = {}          # 报文是否在发（False=模拟超时）
        self._dirty: Dict[str, bool] = {}            # 数据是否变化需重打包
        self._paused: Optional[Dict[str, bool]] = None   # pause() 时的启用快照(None=未暂停)
        self._lock = threading.RLock()
        # E2证据链: 信号值变化回调 fn(msg, signal, old, new, rel_ms)
        self.on_signal_change = None
        self._monotonic_t0 = time.perf_counter()

        self._stop_evt = threading.Event()
        self._tx_thread: Optional[threading.Thread] = None
        self.bus: Optional[can.BusABC] = None
        self._zlg = None                     # zlg模式: ZlgCanBus实例
        self._rx_bus = None                  # virtual: 第二端点(读回本进程自发帧)
        self._rx_lock = threading.Lock()
        self._rx_read_lock = threading.Lock()

        self.tx_log: List[dict] = []                 # 用例级发送记录（时间戳/动作）
        self._trc_lines: List[str] = []              # TRC日志行

    # ------------------------------------------------ bus lifecycle

    def open_bus(self) -> None:
        """按配置打开CAN总线，统一500kbps"""
        if self.interface == "zlg" or str(self.interface).startswith("zlg_"):
            # 周立功ZLG设备（python-can无官方后端, 走ctypes适配层）
            # 兼容多种型号: zlg=USBCANFD-200U / zlg_2eu=USBCAN-2E-U / zlg_usbcan2=USBCAN2 ...
            from zlg_interface import ZlgCanBus, DEVICE_TYPES, zlg_model_of
            model, is_fd_dev = zlg_model_of(self.interface)
            dev_type = DEVICE_TYPES.get(model, 41)
            use_fd = bool(self.fd) and is_fd_dev       # 经典CAN设备不支持CANFD
            if self.fd and not is_fd_dev:
                log.warning("设备 %s 不支持CANFD, 已按经典CAN打开(忽略数据域参数)", model)
            # 加速=否时数据域=仲裁域
            data_bit = self.dbitrate if self.brs else self.bitrate
            # 配置里 zlg 段在 can: 下(can.zlg); 兼容顶层 zlg
            zcfg = (self._cfg.get("zlg")
                    or (self._cfg.get("can") or {}).get("zlg") or {})
            try:
                dev_index = max(0, int(zcfg.get("device_index", 0) or 0))
            except (TypeError, ValueError):
                dev_index = 0
            self._zlg = ZlgCanBus(
                dll_path=zcfg.get("dll_path", ""),
                device_type=dev_type,
                device_index=dev_index,
                channel=int(self.channel),
                bitrate=self.bitrate,
                data_bitrate=data_bit,
                fd=use_fd,
                canfd_standard=self.canfd_standard,
                brs=self.brs,
                abit_sample=self.abit_sample,
                dbit_sample=self.dbit_sample,
                cooldown_s=float(zcfg.get("cooldown_s", 3.0) or 0),
                retry_delays=zcfg.get("retry_delays"))
            self._zlg.open()
            self.bus = self._zlg          # send()签名兼容: (arb_id, data, extended)
            dev_tag = f" dev_index={dev_index}" if dev_index else ""
            if use_fd:
                std = "非ISO" if self.canfd_standard else "ISO"
                log.info("CAN总线已打开: interface=%s(%s)%s channel=%s "
                         "abit=%d%s dbit=%d standard=%s brs=%s",
                         self.interface, model, dev_tag, self.channel, self.bitrate,
                         f"@{self.abit_sample}%" if self.abit_sample else "",
                         data_bit, std, "on" if self.brs else "off")
            else:
                log.info("CAN总线已打开: interface=%s(%s)%s channel=%s "
                         "abit=%d (经典CAN)",
                         self.interface, model, dev_tag, self.channel, self.bitrate)
            return
        kwargs = dict(bitrate=self.bitrate)
        if self.interface == "virtual":
            self.bus = can.Bus(interface="virtual", channel=self.channel, **kwargs)
        elif self.interface == "pcan":
            kwargs.pop("bitrate", None)   # PCAN波特率由通道参数指定
            self.bus = can.Bus(interface="pcan", channel=self.channel, **kwargs)
        elif self.interface == "kvaser":
            self.bus = can.Bus(interface="kvaser", channel=int(self.channel), **kwargs)
        elif self.interface == "vector":
            self.bus = can.Bus(interface="vector", channel=int(self.channel), **kwargs)
        elif self.interface == "socketcan":
            self.bus = can.Bus(interface="socketcan", channel=self.channel, **kwargs)
        else:
            raise ValueError(f"不支持的CAN接口类型: {self.interface}")
        log.info("CAN总线已打开: interface=%s channel=%s bitrate=%d",
                 self.interface, self.channel, self.bitrate)

    def start(self) -> None:
        """启动周期发送线程（10ms节拍）"""
        if self.bus is None:
            self.open_bus()
        self._tx_thread = threading.Thread(target=self._tx_loop, name="TxEngine", daemon=True)
        self._tx_thread.start()

    def shutdown(self) -> None:
        self._stop_evt.set()
        if self._tx_thread:
            self._tx_thread.join(timeout=1.0)
        if self._zlg is not None:
            self._zlg.close()
            self._zlg = None
            self.bus = None
        elif self.bus:
            try:
                self.bus.shutdown()
            except Exception:      # noqa: BLE001
                pass
        if self._rx_bus is not None:
            try:
                self._rx_bus.shutdown()
            except Exception:      # noqa: BLE001
                pass
            self._rx_bus = None
        log.info("CAN总线已关闭")

    # ------------------------------------------------ message registry

    def register_message(self, msg: MessageDef) -> None:
        with self._lock:
            self._messages[msg.name] = msg
            self._state[msg.name] = msg.build_state()
            # 默认停发: 必须显式 start()/enable_only()/external_tx() 才发送。
            # (面板/曲线运行态只启用被写过的报文; 测试执行器 main.py 会 enable_only)
            self._enabled[msg.name] = False
            self._dirty[msg.name] = True

    def register_all(self, msgs: List[MessageDef]) -> None:
        for m in msgs:
            self.register_message(m)

    # ------------------------------------------------ tx operations

    def tx_signal(self, msg_name: str, signal: str, value: float) -> None:
        """设置信号物理值（下一发送周期生效，≤10ms）"""
        old = None
        with self._lock:
            msg = self._require(msg_name)
            if signal not in msg.signals:
                raise KeyError(f"信号 {signal} 未定义在 {msg_name}")
            old = self._state[msg_name].get(signal)
            self._state[msg_name][signal] = value
            self._dirty[msg_name] = True
        self._record("TX_SET", msg_name, f"{signal}={value}")
        if self.on_signal_change and old != value:
            self.on_signal_change(msg_name, signal, old, value,
                                  (time.perf_counter() - self._monotonic_t0) * 1000.0)

    # ------------------------------------------------ E2证据: 当前值查询

    def get_signal(self, msg_name: str, signal: str) -> float:
        """当前信号物理值（模拟器与链路检查共用）"""
        with self._lock:
            self._require(msg_name)
            return self._state[msg_name][signal]

    def is_enabled(self, msg_name: str) -> bool:
        """报文是否在周期发送（False=stop_tx停发中, 模拟CAN超时丢失）"""
        with self._lock:
            self._require(msg_name)
            return self._enabled.get(msg_name, True)

    def sync_evidence_clock(self) -> None:
        """证据链 begin_case 时调用: 对齐CAN层相对时钟零点"""
        self._monotonic_t0 = time.perf_counter()

    def tx_raw(self, msg_name: str, data: bytes) -> None:
        """直接发送一帧原始数据（事件帧）"""
        with self._lock:
            msg = self._require(msg_name)
        self._send_frame(msg, data)
        self._record("TX_RAW", msg_name, data.hex(" "))

    def stop_tx(self, msg_name: str) -> None:
        """停止某报文周期发送 → 模拟CAN超时/信号丢失"""
        with self._lock:
            self._require(msg_name)
            self._enabled[msg_name] = False
        self._record("TX_STOP", msg_name, "停发(模拟超时)")

    def resume_tx(self, msg_name: str) -> None:
        """恢复某报文周期发送 → 信号恢复"""
        with self._lock:
            self._require(msg_name)
            self._enabled[msg_name] = True
            self._dirty[msg_name] = True
        self._record("TX_RESUME", msg_name, "恢复发送")

    def stop_all(self) -> None:
        with self._lock:
            for name in self._messages:
                self._enabled[name] = False
        self._record("TX_STOP_ALL", "*", "全部停发")

    def resume_all(self) -> None:
        with self._lock:
            for name in self._messages:
                self._enabled[name] = True
                self._dirty[name] = True
        self._record("TX_RESUME_ALL", "*", "全部恢复")

    def enable_only(self, names, reset: bool = True) -> None:
        """只启用指定报文发送(其余停发) —— 每条用例只发送该用例相关的信号。
        reset=True: 同时把所有信号复位为初值(用例干净起点);
        reset=False: 保留当前信号值(用例结束后保持末态供人工确认)。"""
        keep = set(names or ())
        with self._lock:
            self._paused = None                   # 新用例范围: 清掉暂停快照
            for name, msg in self._messages.items():
                self._enabled[name] = name in keep
                if reset:
                    self._state[name] = msg.build_state()
                    self._dirty[name] = True
        self._record("TX_SCOPE", ",".join(sorted(keep)) or "-",
                     "仅启用用例相关报文")

    def pause(self) -> None:
        """暂停周期发送(人工判定弹窗出现时: 停止自动测试, 总线静默)。
        记住暂停前的启用状态, resume() 时原样恢复; 可重入(已暂停则忽略)。"""
        with self._lock:
            if self._paused is not None:
                return
            self._paused = dict(self._enabled)
            for name in self._enabled:
                self._enabled[name] = False
        self._record("TX_PAUSE", "*", "人工判定弹窗: 暂停自动发送")

    def resume(self) -> None:
        """恢复 pause() 之前的发送状态(人工判定提交后继续自动测试)"""
        with self._lock:
            snap = self._paused
            self._paused = None
            if snap is None:
                return
            for name, en in snap.items():
                if name in self._enabled:
                    self._enabled[name] = en
                    if en:
                        self._dirty[name] = True
        self._record("TX_RESUME", "*", "人工判定后恢复发送")

    def clear_signals(self, msg_name: str) -> None:
        """将报文所有信号恢复为初始值（取消触发条件）"""
        with self._lock:
            msg = self._require(msg_name)
            self._state[msg_name] = msg.build_state()
            self._dirty[msg_name] = True
        self._record("TX_CLEAR", msg_name, "信号恢复初值")

    # ------------------------------------------------ 面板/曲线: 订阅式收发

    def external_tx(self, msg_name: str, signal: str, value: float) -> None:
        """面板设计运行时写单个信号: 启用该报文并启动发送引擎(幂等)。
        与 tx_signal 的差别: 不触发 on_signal_change(避免被当成用例帧记录)。"""
        need_open = False
        with self._lock:
            msg = self._require(msg_name)
            if signal not in msg.signals:
                raise KeyError(f"信号 {signal} 未定义在 {msg_name}")
            self._enabled[msg_name] = True     # 仅启用被写过的报文(其余保持停发)
            self._state[msg_name][signal] = value
            self._dirty[msg_name] = True
            need_open = self.bus is None and self._zlg is None
        if need_open:
            self.open_bus()
        with self._lock:
            if self._tx_thread is None or not self._tx_thread.is_alive():
                self._tx_thread = threading.Thread(target=self._tx_loop,
                                                   name="TxEngine", daemon=True)
                self._tx_thread.start()
        self._record("TX_EXT", msg_name, f"{signal}={value}")

    def external_stop(self, msg_name: str = "") -> None:
        """停止面板运行: 停发指定报文(空=全部停发但不删除注册)"""
        with self._lock:
            if msg_name:
                if msg_name in self._enabled:
                    self._enabled[msg_name] = False
            else:
                for name in self._enabled:
                    self._enabled[name] = False
        self._record("TX_EXT_STOP", msg_name or "*", "面板运行停发")

    def external_rx_poll(self) -> List[Tuple[int, bytes, int]]:
        """读回总线上的帧 [(arb_id, data, hw_ts_us), ...]; 无数据返回 []。
        ZLG: ZCAN_GetReceiveNum + ZCAN_Receive; virtual: 第二端点 recv。"""
        if self._zlg is not None:
            return list(self._zlg.receive(timeout_ms=0))
        if self._rx_bus is None:
            if self.interface != "virtual":
                return []
            # 第二端点: 独立接收本进程和外部节点发出的帧(python-can virtual 会广播给所有同channel端点)
            self._rx_bus = can.Bus(interface="virtual", channel=self.channel)
        with self._rx_read_lock:
            frames = []
            deadline = time.perf_counter() + 0.05
            while time.perf_counter() < deadline:
                try:
                    m = self._rx_bus.recv(timeout=0.01)
                except Exception:              # noqa: BLE001
                    break
                if m is None:
                    break
                frames.append((m.arbitration_id, bytes(m.data),
                               int(getattr(m, "timestamp", time.time()) * 1e6)))
                if len(frames) >= self.EXTERNAL_RX_MAX:
                    break
            return frames

    # ------------------------------------------------ background engine

    def _tx_loop(self) -> None:
        period = self.task_period_ms / 1000.0
        next_due: Dict[str, float] = {}
        while not self._stop_evt.is_set():
            now = time.perf_counter()
            with self._lock:
                for name, msg in self._messages.items():
                    if not self._enabled.get(name, False):
                        continue
                    if name not in next_due:
                        next_due[name] = now
                    if now >= next_due[name]:
                        if msg.cycle_ms <= 0 or now >= next_due[name]:
                            data = self._pack_current(name)
                            self._send_frame(msg, data)
                            next_due[name] = now + msg.cycle_ms / 1000.0
            self._stop_evt.wait(max(0.001, period - (time.perf_counter() - now)))

    def _pack_current(self, name: str) -> bytes:
        with self._lock:
            msg = self._messages[name]
            return pack_signals(msg, self._state[name])

    def _send_frame(self, msg: MessageDef, data: bytes) -> None:
        try:
            if self._zlg is not None:               # zlg: 原始API收发
                ok = self._zlg.send(msg.msg_id, data, extended=msg.extended)
                if not ok:
                    log.error("发送失败 %s(0x%X): ZCAN_Transmit返回0",
                              msg.name, msg.msg_id)
            else:                                    # python-can后端
                frame = can.Message(
                    arbitration_id=msg.msg_id,
                    data=data,
                    is_extended_id=msg.extended,
                    is_fd=False,
                )
                self.bus.send(frame)
            self._trc(f"{time.perf_counter():.6f} TX {msg.msg_id:08X}  "
                      f"{len(data)}  {data.hex(' ')}")
        except can.CanError as e:
            log.error("发送失败 %s(0x%X): %s", msg.name, msg.msg_id, e)

    # ------------------------------------------------ helpers

    def _require(self, name: str) -> MessageDef:
        msg = self._messages.get(name)
        if msg is None:
            raise KeyError(f"报文 {name} 未注册。已注册: {list(self._messages)}")
        return msg

    def _record(self, action: str, target: str, detail: str) -> None:
        self.tx_log.append({
            "t": time.perf_counter(),
            "action": action,
            "target": target,
            "detail": detail,
        })

    def _trc(self, line: str) -> None:
        self._trc_lines.append(line)

    def dump_trc(self, path: str) -> None:
        with open(path, "w", encoding="ascii") as f:
            f.write("\n".join(self._trc_lines))

    @property
    def registered(self) -> List[str]:
        return list(self._messages)

    # ------------------------------------------------ 真机链路检查

    def check_bus_link(self, listen_ms: int = 2000) -> dict:
        """
        真机接线后的物理链路自检（--check-bus）:
          1. 打开总线 → 发送心跳帧(0x7E0) → 读自身回环(virtual)或
             总线上其他节点应答/任意流量(真机)
          2. 报告: 发送成功? 总线有流量? 收到帧数? 错误帧?
        判定:
          tx_ok=True  → CAN卡驱动与通道正常
          rx_frames>0 → 总线物理连接正常(至少有节点在发)
          bus_error   → 需检查终端电阻/波特率/接线
        """
        import can as _can
        result = {"tx_ok": False, "rx_frames": 0, "bus_errors": 0,
                  "bitrate": self.bitrate, "interface": self.interface,
                  "channel": self.channel, "notes": []}
        if self.bus is None:
            self.open_bus()
        # zlg模式: 原始API收发自检
        if self._zlg is not None:
            try:
                for _ in range(5):
                    self._zlg.send(0x7E0, b"\x00" * 8, extended=False)
                    time.sleep(0.02)
                result["tx_ok"] = True
                result["notes"].append("心跳帧发送成功 (0x7E0 ×5)")
            except Exception as e:                   # noqa: BLE001
                result["notes"].append(f"发送失败: {e}")
                return result
            seen_ids = set()
            for arb, _data, _ts in self._zlg.receive(timeout_ms=listen_ms):
                result["rx_frames"] += 1
                seen_ids.add(arb)
            result["rx_ids"] = sorted(f"0x{i:X}" for i in seen_ids)
            if result["rx_frames"] > 0:
                result["notes"].append(f"总线流量正常, 收到{result['rx_frames']}帧")
            else:
                result["notes"].append(
                    "未收到任何帧——检查: 终端电阻(120Ω×2)/CAN_H,CAN_L接线/节点供电")
            return result
        # virtual总线: 自发帧不回环到自身 —— 开第二端点模拟"总线上其他节点收帧"
        echo_bus = None
        if self.interface == "virtual":
            echo_bus = can.Bus(interface="virtual", channel=self.channel,
                               receive_own_messages=False)
        # 发送侧
        try:
            hb = _can.Message(arbitration_id=0x7E0, data=[0x00] * 8, is_extended_id=False)
            for _ in range(5):
                self.bus.send(hb)
                time.sleep(0.02)
            result["tx_ok"] = True
            result["notes"].append("心跳帧发送成功 (0x7E0 ×5)")
        except _can.CanError as e:
            result["notes"].append(f"发送失败: {e}")
            if echo_bus:
                echo_bus.shutdown()
            return result
        # 接收侧: 监听 listen_ms（virtual: echo端点收 / 真机: 总线流量）
        recv_bus = echo_bus if echo_bus is not None else self.bus
        deadline = time.perf_counter() + listen_ms / 1000.0
        seen_ids = set()
        try:
            while time.perf_counter() < deadline:
                msg = recv_bus.recv(timeout=0.1)
                if msg is None:
                    continue
                result["rx_frames"] += 1
                seen_ids.add(msg.arbitration_id)
                if msg.is_error_frame:
                    result["bus_errors"] += 1
        except Exception as e:                       # noqa: BLE001
            result["notes"].append(f"接收异常: {e}")
        finally:
            if echo_bus:
                echo_bus.shutdown()
        result["rx_ids"] = sorted(f"0x{i:X}" for i in seen_ids)
        if result["rx_frames"] > 0 and result["bus_errors"] == 0:
            result["notes"].append(f"总线流量正常, 收到{result['rx_frames']}帧")
        elif result["rx_frames"] == 0:
            result["notes"].append("未收到任何帧——检查: 终端电阻(120Ω×2)/CAN_H,CAN_L接线/节点供电")
        return result

# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - 周立功USBCANFD ZLG后端
=====================================================
真机设备: USBCANFD-200U (ZLG, 双通道) —— 已在本机真机验证收发。

python-can 无ZLG官方后端, 本模块用 ctypes 直接加载 zlgcan.dll。
调用序列为真机实测可用序列（E:\\ZXDoc\\zlgcan.dll x64 + 驱动2.3.0.6）:

    Open(41,0,0)
    → SetValue('0/canfd_standard', '0')        # ISO模式（必须, 否则StartCAN=0）
    → SetValue('0/canfd_abit_baud_rate', '500000')
    → SetValue('0/canfd_abit_sample_position', '80')   # 可选: 部分固件不支持→告警忽略
    → SetValue('0/canfd_dbit_baud_rate', '2000000')    # 仅CANFD(加速=否时=仲裁波特率)
    → SetValue('0/canfd_dbit_sample_position', '80')   # 可选(仅加速开)
    → InitCAN(dev, 0, CfgFD{can_type=1(TYPE_CANFD)})   # CANFD系列设备用FD结构
    → StartCAN(chn) → 1
    → Transmit(ZCAN_Transmit_Data) / GetReceiveNum+Receive(ZCAN_Receive_Data)

用法:
    from zlg_interface import ZlgCanBus
    bus = ZlgCanBus(channel=0, bitrate=500000)
    bus.open()
    bus.send(0x18F345D0, b'\\x00'*8, extended=True)
    frames = bus.receive(timeout_ms=100)   # [(arb_id, data, hw_ts_us), ...]
    bus.close()

自检:  python zlg_interface.py [--channel 0] [--dll 路径]

经验教训（排障记录）:
  · InitCAN第三参必须传完整结构体指针, 传NULL会access violation;
  · USBCANFD系列 can_type 用 TYPE_CANFD=1（TYPE_CAN=0是老USBCAN-2E的）;
  · 波特率走 SetValue 属性而非时序寄存器, 且需先设 canfd_standard='0';
  · 若 ZCAN_OpenDevice 返回0且无进程占用: 固件锁死 → 重插USB;
  · StartCAN 失败后【本进程内】重试几乎总是继续失败(实测 8/8, >150秒不恢复),
    而全新进程常能立刻成功 —— DLL/驱动进程内状态被 StartCAN 失败污染;
    因此兜底是上层失败(rc=2)后换全新进程重跑(见 run_manager 自动重跑),
    此处进程内重试只吸收偶发抖动;
  · 测试期间勿同时开 ZCANPRO/ZXDoc 等上位机: 它们独占通道会让 OpenDevice 失败。

dll查找顺序: cfg指定 → E:\\ZXDoc\\zlgcan.dll(x64) → E:\\ZCANPRO\\zlgcan.dll
→ PATH/工作目录 zlgcan.dll。64位Python必须配64位dll。
"""
from __future__ import annotations

import ctypes as C
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from typing import List, Optional, Tuple

log = logging.getLogger("ic_popup.zlg")

# ---- 取消信号(主进程收到 Ctrl+Break/停止时置位, 打断打开重试/冷却等待) ----
_CANCEL = threading.Event()


def request_cancel() -> None:
    _CANCEL.set()


def clear_cancel() -> None:
    _CANCEL.clear()


class ZlgCancelled(RuntimeError):
    """通道打开过程被用户取消"""


# ---- 关闭/触碰时刻(用于关闭后冷却: 刚CloseDevice立刻重开易 StartCAN=0) ----
# 按设备序号分别记录(不同物理设备互不影响); 序号0沿用原文件名兼容旧逻辑
_CLOSE_TS = 0.0
_CLOSE_TS_FILE = os.path.join(tempfile.gettempdir(),
                              "ic_autotest_zlg_last_close.txt")


def _close_ts_path(device_index=None) -> str:
    try:
        idx = int(device_index or 0)
    except (TypeError, ValueError):
        idx = 0
    return _CLOSE_TS_FILE if idx <= 0 else f"{_CLOSE_TS_FILE}.dev{idx}"


def _read_last_close(device_index=None) -> float:
    try:
        idx = int(device_index or 0)
    except (TypeError, ValueError):
        idx = 0
    ts = _CLOSE_TS if idx <= 0 else 0.0
    try:
        with open(_close_ts_path(idx), "r") as f:
            ts = max(ts, float(f.read().strip() or 0))
    except Exception:                             # noqa: BLE001
        pass
    return ts


def _write_last_close(ts: float, device_index=None) -> None:
    global _CLOSE_TS
    try:
        idx = int(device_index or 0)
    except (TypeError, ValueError):
        idx = 0
    if idx <= 0:
        _CLOSE_TS = ts
    try:
        with open(_close_ts_path(idx), "w") as f:
            f.write(repr(ts))
    except Exception:                             # noqa: BLE001
        pass


def _sleep_cancellable(seconds: float) -> bool:
    """分片等待(可被 request_cancel 打断); 返回 True=被取消"""
    end = time.time() + max(0.0, float(seconds))
    while True:
        if _CANCEL.is_set():
            return True
        left = end - time.time()
        if left <= 0:
            return False
        time.sleep(min(0.2, left))


# ---- 当前持有通道的进程(排查"另一个测试进程仍占用设备") ----
_OWNER_FILE = os.path.join(tempfile.gettempdir(),
                           "ic_autotest_zlg_owner.txt")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import subprocess
        try:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}",
                                "/NH", "/FO", "CSV"],
                               capture_output=True, timeout=5)
            return f'"{pid}"' in r.stdout.decode("gbk", errors="replace")
        except Exception:                         # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _owner_path(device_index: int = 0) -> str:
    """占用标记按设备序号区分: index=0 沿用原文件名(兼容旧版), 其余加 .devN"""
    idx = max(0, int(device_index or 0))
    return _OWNER_FILE if idx == 0 else f"{_OWNER_FILE}.dev{idx}"


def _write_owner(device_index: int = 0) -> None:
    try:
        with open(_owner_path(device_index), "w") as f:
            f.write(f"{os.getpid()} {time.time():.0f}")
    except OSError:
        pass


def _clear_owner(device_index: int = 0) -> None:
    path = _owner_path(device_index)
    try:
        with open(path, "r") as f:
            parts = f.read().split()
        if parts and int(parts[0]) == os.getpid():
            os.remove(path)
    except Exception:                             # noqa: BLE001
        pass


def _other_owner(device_index: int = 0) -> str:
    """另一个仍在运行的测试进程(持有同序号ZLG通道) → 'PID xxx' 或 ''"""
    try:
        with open(_owner_path(device_index), "r") as f:
            parts = f.read().split()
        if parts:
            pid = int(parts[0])
            if pid != os.getpid() and _pid_alive(pid):
                return f"PID {pid}"
    except Exception:                             # noqa: BLE001
        pass
    return ""


def release_stale_owner() -> None:
    """若占用标记指向的进程已不存在 → 清除标记(视为已断开CAN连接)"""
    import glob
    base = os.path.basename(_OWNER_FILE)
    for path in glob.glob(os.path.join(tempfile.gettempdir(), base + "*")):
        try:
            with open(path, "r") as f:
                parts = f.read().split()
            if parts and not _pid_alive(int(parts[0])):
                os.remove(path)
        except Exception:                         # noqa: BLE001
            pass

# ---- 常量 ----
VCI_USBCANFD_200U = 41          # 设备类型: USBCANFD-200U
VCI_USBCANFD_100U = 40          # USBCANFD-100U
VCI_USBCANFD_MINI = 42          # USBCANFD-MINI
VCI_USBCAN_2E_U = 21            # USBCAN-2E-U (经典CAN)
VCI_USBCAN2 = 4                 # USBCAN-II / USBCAN2 (经典CAN, 老设备)
STATUS_OK = 1
TYPE_CAN = 0                    # 老USBCAN系列通道类型
TYPE_CANFD = 1                  # USBCANFD系列通道类型

DEVICE_TYPES = {
    "USBCANFD-200U": 41, "USBCANFD-100U": 40, "USBCANFD-MINI": 42,
    "USBCAN-2E-U": 21, "USBCAN-2E(U)": 21,
    "USBCAN2": 4, "USBCAN-II": 4, "USBCAN2A": 4,
}

#: CAN接口名 → (设备型号, 是否支持CANFD)
ZLG_INTERFACE_MODELS = {
    "zlg": ("USBCANFD-200U", True),
    "zlg_usbcanfd": ("USBCANFD-200U", True),
    "zlg_usbcanfd_100u": ("USBCANFD-100U", True),
    "zlg_usbcanfd_mini": ("USBCANFD-MINI", True),
    "zlg_2eu": ("USBCAN-2E-U", False),
    "zlg_usbcan2eu": ("USBCAN-2E-U", False),
    "zlg_usbcan2": ("USBCAN2", False),
}


def zlg_model_of(interface: str) -> Tuple[str, bool]:
    """CAN接口名 → (ZLG设备型号, 是否CANFD设备)"""
    key = str(interface or "").strip().lower()
    return ZLG_INTERFACE_MODELS.get(key, ("USBCANFD-200U", True))


#: 经典CAN设备(USBCAN-II)时序寄存器表: 波特率 → (timing0, timing1) (SJA1000, 16MHz)
CAN_TIMING_TABLE = {
    10000: (0x31, 0x1C), 20000: (0x18, 0x1C), 50000: (0x09, 0x1C),
    100000: (0x04, 0x1C), 125000: (0x03, 0x1C), 200000: (0x81, 0xFA),
    250000: (0x01, 0x1C), 400000: (0x80, 0xFA), 500000: (0x00, 0x1C),
    800000: (0x00, 0x16), 1000000: (0x00, 0x14),
}

#: CANFD 采样点属性名(百分比 1~100; 部分固件/DLL版本不支持, 设置失败仅告警不中断)
ABIT_SAMPLE_KEY = b"/canfd_abit_sample_position"
DBIT_SAMPLE_KEY = b"/canfd_dbit_sample_position"


def _num_or_none(v):
    """采样点数值: None/空 → None; 整数保持 int(如80), 小数保留(如87.5)"""
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f

_DLL_CANDIDATES = [
    r"E:\ZXDoc\zlgcan.dll",       # x64（本机实测）
    r"E:\ZCANPRO\zlgcan.dll",     # 32位兜底
    "zlgcan.dll",                 # PATH / 工作目录
]


# ---------------------------------------------------------------- 官方结构体

class _CanInitCfg(C.Structure):
    _fields_ = [("acc_code", C.c_uint), ("acc_mask", C.c_uint),
                ("reserved", C.c_uint), ("filter", C.c_ubyte),
                ("timing0", C.c_ubyte), ("timing1", C.c_ubyte),
                ("mode", C.c_ubyte)]


class _CanfdInitCfg(C.Structure):
    _fields_ = [("acc_code", C.c_uint), ("acc_mask", C.c_uint),
                ("abit_timing", C.c_uint), ("dbit_timing", C.c_uint),
                ("brp", C.c_uint), ("filter", C.c_ubyte),
                ("mode", C.c_ubyte), ("pad", C.c_ushort),
                ("reserved", C.c_uint)]


class _CfgUnion(C.Union):
    _fields_ = [("can", _CanInitCfg), ("canfd", _CanfdInitCfg)]


class ChannelInitConfig(C.Structure):
    """ZCAN_CHANNEL_INIT_CONFIG（对照官方例程）"""
    _fields_ = [("can_type", C.c_uint), ("config", _CfgUnion)]


class ZCAN_CAN_FRAME(C.Structure):
    """经典CAN帧（位域布局, 对照官方例程）"""
    _fields_ = [("can_id", C.c_uint, 29), ("err", C.c_uint, 1),
                ("rtr", C.c_uint, 1), ("eff", C.c_uint, 1),
                ("can_dlc", C.c_ubyte), ("__pad", C.c_ubyte),
                ("__res0", C.c_ubyte), ("__res1", C.c_ubyte),
                ("data", C.c_ubyte * 8)]


class TransmitData(C.Structure):
    _fields_ = [("frame", ZCAN_CAN_FRAME), ("transmit_type", C.c_uint)]


class ReceiveData(C.Structure):
    _fields_ = [("frame", ZCAN_CAN_FRAME), ("timestamp", C.c_ulonglong)]


# ---------------------------------------------------------------- bus

class ZlgCanBus:
    """周立功USBCANFD单通道经典CAN收发（默认500k, 真机已验证）"""

    MAX_RECV = 200
    #: CANFD 系列设备型号(USBCANFD-100U/200U/MINI); 其余(USBCAN-2E-U/USBCAN2)为经典CAN设备
    CANFD_DEVICE_TYPES = (40, 41, 42)
    #: 打开失败退避序列(约20秒快速失败, 不再让用户干等2分钟)
    RETRY_DELAYS = (1.5, 3.0, 6.0, 10.0)

    def __init__(self, dll_path: str = "", device_type: int = VCI_USBCANFD_200U,
                 device_index: int = 0, channel: int = 0,
                 bitrate: int = 500000, data_bitrate: int = 2000000,
                 fd: bool = False, cooldown_s: float = 3.0,
                 retry_delays: Optional[Tuple[float, ...]] = None,
                 canfd_standard: int = 0, brs: bool = True,
                 abit_sample: Optional[int] = None,
                 dbit_sample: Optional[int] = None):
        self.device_type = int(device_type)
        self.device_index = int(device_index)
        self.channel = int(channel)
        self.bitrate = int(bitrate)
        self.data_bitrate = int(data_bitrate)     # CANFD数据段(经典CAN不用, 初始化需要)
        self.fd = bool(fd)                        # True=CANFD(设置数据段波特率)
        self.canfd_standard = 1 if int(canfd_standard or 0) else 0   # 0=ISO 1=非ISO
        self.brs = bool(brs)                      # CANFD加速: 数据域是否使用更快波特率
        self.abit_sample = _num_or_none(abit_sample)
        self.dbit_sample = _num_or_none(dbit_sample)
        self.cooldown_s = float(cooldown_s or 0)  # 关闭后冷却秒数(0=不等待)
        self._poisoned = False                    # StartCAN失败后本进程实例不可信
        try:
            self.retry_delays = tuple(float(x) for x in (retry_delays or ())
                                      ) or tuple(self.RETRY_DELAYS)
        except (TypeError, ValueError):
            self.retry_delays = tuple(self.RETRY_DELAYS)
        self._dll_path = dll_path
        self._dev = None
        self._chn = None
        self._dll = None
        self._io_lock = threading.RLock()     # 收发互斥(TX线程与RX轮询线程共用一个通道)

    # ------------------------------------------------------------ dll

    def _load_dll(self):
        candidates = ([self._dll_path] if self._dll_path else []) + _DLL_CANDIDATES
        tried = []
        for path in candidates:
            if path != "zlgcan.dll" and not os.path.isfile(path):
                continue
            try:
                dll = C.WinDLL(path)
                self._dll_path = path
                log.info("zlgcan.dll 已加载: %s", path)
                return dll
            except OSError as e:
                tried.append(f"{path}: {e}")
        raise RuntimeError(
            "zlgcan.dll 加载失败(尝试: " + "; ".join(tried or candidates) +
            ")。请确认dll位数与Python一致(64位Python→64位dll), "
            "或 can_config.yaml → can.zlg.dll_path 指定路径")

    def _bind_api(self):
        d = self._dll
        V, U, P = C.c_void_p, C.c_ulong, C.c_void_p
        d.ZCAN_OpenDevice.argtypes = [U, U, U]
        d.ZCAN_OpenDevice.restype = V
        d.ZCAN_CloseDevice.argtypes = [V]
        d.ZCAN_CloseDevice.restype = U
        d.ZCAN_SetValue.argtypes = [V, C.c_char_p, C.c_char_p]
        d.ZCAN_SetValue.restype = U
        d.ZCAN_InitCAN.argtypes = [V, U, P]
        d.ZCAN_InitCAN.restype = V
        d.ZCAN_StartCAN.argtypes = [V]
        d.ZCAN_StartCAN.restype = U
        d.ZCAN_ResetCAN.argtypes = [V]
        d.ZCAN_ResetCAN.restype = U
        d.ZCAN_CloseDevice.argtypes = [V]
        d.ZCAN_Transmit.argtypes = [V, P, U]
        d.ZCAN_Transmit.restype = U
        d.ZCAN_GetReceiveNum.argtypes = [V, U]
        d.ZCAN_GetReceiveNum.restype = U
        d.ZCAN_Receive.argtypes = [V, P, U, C.c_long]
        d.ZCAN_Receive.restype = U
        d.ZCAN_GetValue.argtypes = [V, C.c_char_p, C.c_char_p, U]
        d.ZCAN_GetValue.restype = U

    # ------------------------------------------------------------ optional props

    def _set_optional(self, key: bytes, value, label: str) -> bool:
        """best-effort SetValue: 属性不被固件/DLL支持时仅告警, 不中断打开流程"""
        if value is None:
            return False
        try:
            r = self._dll.ZCAN_SetValue(
                self._dev, str(self.channel).encode() + key,
                str(value).encode())
        except Exception as e:                    # noqa: BLE001
            log.warning("%s设置异常(%s=%s): %s — 已忽略", label,
                        key.decode(errors="replace"), value, e)
            return False
        if r != STATUS_OK:
            log.warning("%s不被固件/DLL支持(%s=%s, ret=%s) — 已忽略, 使用设备默认值",
                        label, key.decode(errors="replace"), value, r)
            return False
        return True

    def _cfg_summary(self, is_fd_dev: bool) -> str:
        """参数摘要(日志/StartCAN失败信息)"""
        if not is_fd_dev:
            return f"abit={self.bitrate}bps(经典CAN设备)"
        std = "非ISO" if self.canfd_standard else "ISO"
        if not self.fd:
            # 经典CAN模式不设CANFD采样点(由时序表决定), 摘要不显示
            return f"abit={self.bitrate}bps standard={std}(CANFD设备/经典CAN模式)"
        abit = f"{self.bitrate}bps" + (
            f"@{self.abit_sample}%" if self.abit_sample is not None else "")
        dbit = self.data_bitrate if self.brs else self.bitrate
        d = f"dbit={dbit}bps"
        if self.brs and self.dbit_sample is not None:
            d += f"@{self.dbit_sample}%"
        if not self.brs:
            d += "(未加速/数据域=仲裁域)"
        return f"abit={abit} {d} standard={std} brs={'on' if self.brs else 'off'}"

    # ------------------------------------------------------------ lifecycle

    def open(self, retries: Optional[int] = None) -> None:
        """打开设备→ISO模式→波特率→InitCAN(TYPE_CANFD)→StartCAN（实测序列）

        真机实测: 设备固件存在间歇性坏状态(约1~2分钟自愈), 表现为 StartCAN=0。
        进一步实测发现: StartCAN 失败后【本进程内】后续重试往往持续失败
        (DLL/驱动进程内状态被污染), 而全新进程常能立刻成功 —— 所以原地退避
        重试只作为"偶发抖动"的快速吸收(约20秒), 真正的兜底是上层失败后
        重启测试进程重跑(覆盖固件自愈窗口), 见 run_manager 的自动重跑。
        等待全程可被 request_cancel()(GUI"停止")打断。
        """
        if self._chn is not None:
            return
        if _CANCEL.is_set():
            raise ZlgCancelled("ZLG通道打开已取消")
        # 关闭后冷却: 刚 CloseDevice 立刻重开易 StartCAN=0
        delays = list(self.retry_delays)
        if retries is not None:
            delays = delays[:max(1, int(retries))]
        if self._poisoned:
            # 本实例此前已因 StartCAN 失败进入坏状态: 原地重试无效, 直接单次尝试
            log.warning("本进程此前已出现 StartCAN 失败(进程内状态已污染) — "
                        "跳过退避重试, 直接单次尝试")
            delays = delays[:1]
        total = len(delays)
        last_err: Optional[Exception] = None
        for attempt, delay in enumerate(delays, 1):
            if _CANCEL.is_set():
                raise ZlgCancelled("ZLG通道打开已取消")
            # 每次尝试(含重试)前都确保设备已静置冷却: 刚关闭/刚失败后立刻重开
            # 易触发固件 StartCAN=0 坏状态(否则重试间隔过短会一直失败)
            if self.cooldown_s > 0:
                elapsed = time.time() - _read_last_close(self.device_index)
                if 0 <= elapsed < self.cooldown_s:
                    wait_s = self.cooldown_s - elapsed
                    log.info("ZLG通道冷却等待 %.1fs(index=%d, 上次关闭/失败后"
                             "间隔过短易打开失败)", wait_s, self.device_index)
                    if _sleep_cancellable(wait_s):
                        raise ZlgCancelled("ZLG通道打开已取消")
            try:
                self._open_once()
                self._poisoned = False            # 打开成功: 清除坏状态标记
                return
            except RuntimeError as e:
                last_err = e
                self.close(record_ts=False)
                # 失败同样算一次设备触碰: 下次(本进程重试/上层新进程/探测)
                # 必须先静置冷却, 避免几秒内反复重开把设备钉在 StartCAN=0
                _write_last_close(time.time(), self.device_index)
                if attempt < total:
                    log.warning("通道打开失败(第%d/%d次): %s — %.1fs后重试",
                                attempt, total, e, delay)
                    if _sleep_cancellable(delay):
                        raise ZlgCancelled("ZLG通道打开已取消")
        if _CANCEL.is_set():
            raise ZlgCancelled("ZLG通道打开已取消")
        if last_err is not None:
            # 本进程实例已因 StartCAN 失败进入坏状态(继续原地重试无效):
            # 标记为不可信, 提示上层换全新进程重跑
            self._poisoned = True
            holders = _device_holders()
            if holders:
                # 仅检测到上位机"进程在运行", 不能据此断定它占用了当前序号设备
                # (它可能占用的是另一台同型号设备), 故给出可操作的排查建议
                advice = ("检测到占用进程(" + "；".join(holders)
                          + ") — 若该程序已打开同型号设备会独占其一, 请关闭其设备连接"
                          "或改用另一台空闲设备(切换ZLG设备号); 若本设备刚被关闭, "
                          "也可能是固件坏状态(StartCAN=0), 请等待1~2分钟自愈或重插USB")
            else:
                advice = ("设备可能处于固件异常状态 — 请等待1~2分钟自愈, "
                          "或重新插拔USB; 如 ZCANPRO/ZXDoc 等上位机正在运行请先关闭")
            raise RuntimeError(
                f"{last_err} | 已重试{total}次(约{sum(delays):.0f}秒)仍失败: "
                f"{advice}; 仅验证用例流程可在运行配置中切换为 virtual 接口")
        raise RuntimeError("open失败")

    def _open_once(self) -> None:
        self._dll = self._load_dll()
        self._bind_api()
        d = self._dll
        dev = d.ZCAN_OpenDevice(self.device_type, self.device_index, 0)
        if not dev:
            holders = _device_holders()
            other = _other_owner(self.device_index)
            if other:
                hint = f"另一测试进程占用({other})"
            elif holders:
                hint = ("检测到上位机进程运行(" + "；".join(holders)
                        + "): 若其已打开同型号设备则独占比设备, 请关闭其设备连接"
                        "或切换ZLG设备号使用另一台空闲设备")
            else:
                hint = ("无可见占用进程(可能该设备序号不存在, 或固件坏状态: "
                        "请等待1~2分钟自愈或重插USB)")
            raise RuntimeError(
                f"ZCAN_OpenDevice失败 type={self.device_type} "
                f"index={self.device_index} | 当前占用: {hint}")
        self._dev = dev
        ch = str(self.channel).encode()
        is_fd_dev = self.device_type in self.CANFD_DEVICE_TYPES
        cfg = ChannelInitConfig()
        if is_fd_dev:
            # ① CANFD标准(0=ISO 1=非ISO; 必须最先设, 否则StartCAN=0)
            r = d.ZCAN_SetValue(dev, ch + b"/canfd_standard",
                                str(self.canfd_standard).encode())
            if r != STATUS_OK:
                self.close(record_ts=False)
                raise RuntimeError(
                    f"SetValue canfd_standard={self.canfd_standard} 失败({r})"
                    f" | {self._cfg_summary(is_fd_dev)}")
            # ② 仲裁段波特率 = 经典CAN波特率
            r = d.ZCAN_SetValue(dev, ch + b"/canfd_abit_baud_rate",
                                str(self.bitrate).encode())
            if r != STATUS_OK:
                self.close(record_ts=False)
                raise RuntimeError(f"设置仲裁段波特率({self.bitrate})失败: {r}")
            # ②b 数据域波特率: USBCANFD 无论协议是 CANFD 还是"经典CAN模式"均需
            #    设置 canfd_dbit_baud_rate —— 真机实测: 经典CAN模式跳过该属性时
            #    StartCAN 恒返回0; 补设(经典CAN模式=仲裁域=bitrate, 与ZCANPRO一致)
            #    后 StartCAN=1。CANFD 加速=否时数据域=仲裁域(bitrate)。
            #    真机实测: USBCANFD-200U 数据域支持 1M/2M/4M/5M, 8M时StartCAN=0
            #    注: 采样点属性仅 CANFD 加速模式设置(best-effort); 经典CAN模式/
            #        不加速时固件可能对采样点返回失败, 不设以免影响 StartCAN
            if self.fd:
                self._set_optional(ABIT_SAMPLE_KEY, self.abit_sample,
                                   "仲裁域采样点")
                dbit = self.data_bitrate if self.brs else self.bitrate
            else:
                dbit = self.bitrate           # 经典CAN模式: 数据域=仲裁域
            r = d.ZCAN_SetValue(dev, ch + b"/canfd_dbit_baud_rate",
                                str(dbit).encode())
            if r != STATUS_OK:
                self.close(record_ts=False)
                raise RuntimeError(
                    f"设置CANFD数据段波特率({dbit})失败: {r}"
                    f"(brs={'on' if (self.fd and self.brs) else 'off'})")
            if self.fd and self.brs:
                self._set_optional(DBIT_SAMPLE_KEY, self.dbit_sample,
                                   "数据域采样点")
            elif self.fd:
                log.info("CANFD加速关闭: 数据域=仲裁域(%d bps), "
                         "不设独立数据域采样点", dbit)
            # ③ InitCAN: USBCANFD系列用TYPE_CANFD结构
            cfg.can_type = TYPE_CANFD
            cfg.config.canfd.acc_code = 0
            cfg.config.canfd.acc_mask = 0xFFFFFFFF     # 接收所有ID
            cfg.config.canfd.filter = 0
            cfg.config.canfd.mode = 0                  # 正常模式
        else:
            # 经典CAN设备(USBCAN-2E-U / USBCAN2): 无CANFD, 用TYPE_CAN结构
            # 波特率: 优先属性 0/baud_rate(USBCAN-2E-U支持); 同时写入时序寄存器
            # (USBCAN-II 依赖 InitCAN 的 timing0/timing1)
            try:
                d.ZCAN_SetValue(dev, ch + b"/baud_rate",
                                str(self.bitrate).encode())
            except Exception:                     # noqa: BLE001
                pass
            timing = CAN_TIMING_TABLE.get(int(self.bitrate))
            if timing is None:
                self.close(record_ts=False)
                supported = ", ".join(str(b) for b in sorted(CAN_TIMING_TABLE))
                raise RuntimeError(
                    f"经典CAN设备不支持波特率 {self.bitrate}bps"
                    f"(支持: {supported} bps)。USBCAN-2E-U/USBCAN2 使用固定 "
                    "SJA1000 时序表; 如需其它波特率请改用 CANFD 设备")
            t0, t1 = timing
            cfg.can_type = TYPE_CAN
            cfg.config.can.acc_code = 0
            cfg.config.can.acc_mask = 0xFFFFFFFF
            cfg.config.can.filter = 0
            cfg.config.can.timing0 = t0
            cfg.config.can.timing1 = t1
            cfg.config.can.mode = 0
        chn = d.ZCAN_InitCAN(dev, self.channel, C.byref(cfg))
        if not chn:
            self.close(record_ts=False)
            raise RuntimeError(f"ZCAN_InitCAN失败 channel={self.channel} "
                               f"(type={self.device_type})")
        self._chn = chn
        # ④ 启动(失败时 ResetCAN 后重试一次, 兼容通道残留"已启动/异常"状态)
        if d.ZCAN_StartCAN(chn) != STATUS_OK:
            try:
                d.ZCAN_ResetCAN(chn)
                time.sleep(0.15)
                r2 = d.ZCAN_StartCAN(chn)
            except Exception:                     # noqa: BLE001
                r2 = 0
            if r2 != STATUS_OK:
                other = _other_owner(self.device_index)
                holders = _device_holders()
                hints = []
                if other:
                    hints.append(f"另一测试进程占用({other})")
                if holders:
                    hints.append("检测到占用进程: " + "；".join(holders)
                                 + "(若其占用本序号设备请关闭其连接; "
                                 "未确认时也可能是固件坏状态, 等1~2分钟自愈)")
                if hints:
                    hint_txt = " | " + " | ".join(hints)
                else:
                    hint_txt = (" | 未发现占用进程(固件坏状态: 请等待1~2分钟自愈"
                                "或重插USB)")
                self.close(record_ts=False)
                check = ("CANFD标准/加速/波特率/采样点是否被设备支持"
                         if (is_fd_dev and self.fd)
                         else "波特率值是否合法/通道是否被占用")
                raise RuntimeError(
                    f"ZCAN_StartCAN失败 channel={self.channel}"
                    f"(type={self.device_type}, index={self.device_index})"
                    f" | {self._cfg_summary(is_fd_dev)}"
                    f"（检查: {check}）" + hint_txt)
        _write_owner(self.device_index)
        if is_fd_dev and self.fd:
            log.info("ZLG通道已启动: USBCANFD index=%d dev=0x%X chn=0x%X channel=%d "
                     "abit=%d dbit=%d (CANFD)",
                     self.device_index, self._dev or 0, self._chn or 0, self.channel,
                     self.bitrate, self.data_bitrate)
        elif is_fd_dev:
            log.info("ZLG通道已启动: USBCANFD index=%d dev=0x%X chn=0x%X channel=%d "
                     "abit=%d (经典CAN收发)",
                     self.device_index, self._dev or 0, self._chn or 0, self.channel,
                     self.bitrate)
        else:
            log.info("ZLG通道已启动: 经典CAN设备(type=%d) index=%d dev=0x%X chn=0x%X "
                     "channel=%d abit=%d (经典CAN收发)",
                     self.device_type, self.device_index, self._dev or 0,
                     self._chn or 0, self.channel, self.bitrate)

    def close(self, record_ts: bool = True) -> None:
        d = self._dll
        closed = False
        with self._io_lock:
            if d is not None:
                if self._chn:
                    d.ZCAN_ResetCAN(self._chn)
                    self._chn = None
                    closed = True
                if self._dev:
                    d.ZCAN_CloseDevice(self._dev)
                    self._dev = None
                    closed = True
        if closed:
            if record_ts:
                _write_last_close(time.time(), self.device_index)
                _clear_owner(self.device_index)
            log.info("ZLG设备已关闭(index=%d)", self.device_index)

    # ------------------------------------------------------------ 收发

    def send(self, arb_id: int, data: bytes, extended: bool = True) -> bool:
        """发送一帧经典CAN（通道为CANFD类型, 帧本体为经典8字节）"""
        if not self._chn:
            raise RuntimeError("ZLG通道未打开")
        tx = TransmitData()
        tx.transmit_type = 0                    # 正常发送
        tx.frame.eff = 1 if extended else 0
        tx.frame.rtr = 0
        tx.frame.can_id = arb_id & 0x1FFFFFFF
        n = min(len(data), 8)
        tx.frame.can_dlc = n
        for i in range(n):
            tx.frame.data[i] = data[i] & 0xFF
        with self._io_lock:
            return self._dll.ZCAN_Transmit(self._chn, C.byref(tx), 1) == 1

    def receive(self, timeout_ms: int = 100) -> List[Tuple[int, bytes, int]]:
        """收帧 → [(arb_id, data, hw_ts_us), ...]（硬件us时间戳）。
        timeout_ms=0: 立即取当前已到达的帧(非阻塞, 面板/曲线轮询用)。"""
        if not self._chn:
            raise RuntimeError("ZLG通道未打开")
        d = self._dll
        frames: List[Tuple[int, bytes, int]] = []
        deadline = time.perf_counter() + timeout_ms / 1000.0
        while True:
            with self._io_lock:
                if not self._chn:
                    return frames
                n = d.ZCAN_GetReceiveNum(self._chn, TYPE_CAN)
                if n > 0:
                    n = min(n, self.MAX_RECV)
                    arr = (ReceiveData * n)()
                    got = d.ZCAN_Receive(self._chn, C.byref(arr), n, 0)
                    for i in range(got):
                        f = arr[i].frame
                        frames.append((f.can_id,
                                       bytes(f.data[:f.can_dlc]),
                                       arr[i].timestamp))
            if frames or time.perf_counter() >= deadline:
                return frames
            time.sleep(0.005)

    # ------------------------------------------------------------ 信息

    def read_device_info(self) -> dict:
        if not self._dev:
            return {}
        info = {}
        for key, maxlen in (("device_serial_number", 32),
                            ("hardware_version", 32),
                            ("firmware_version", 32)):
            buf = C.create_string_buffer(maxlen)
            if self._dll.ZCAN_GetValue(self._dev, key.encode(), buf, maxlen) == 1:
                info[key] = buf.value.decode(errors="replace")
        return info

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()


# ---------------------------------------------------------------- CLI自检

def _selfcheck(dll_path: str = "", channel: int = 0) -> int:
    print(f"== ZLG USBCANFD-200U 通道自检 (channel={channel}) ==")
    try:
        bus = ZlgCanBus(dll_path=dll_path, channel=channel)
        bus.open()
    except Exception as e:                       # noqa: BLE001
        print(f"❌ 打开失败: {e}")
        return 3
    print(f"✅ 通道启动成功 (dll={bus._dll_path})")
    info = bus.read_device_info()
    if info:
        print(f"设备信息: {info}")
    ok = bus.send(0x7E0, b"\x00" * 8, extended=False)
    print(f"标准帧发送(0x7E0): {'✅ 成功' if ok else '❌ 失败'}")
    ok2 = bus.send(0x18F345D0, b"\x01\x02\x03\x04\x05\x06\x07\x08", extended=True)
    print(f"扩展帧发送(0x18F345D0): {'✅ 成功' if ok2 else '❌ 失败'}")
    frames = bus.receive(timeout_ms=2000)
    ids = sorted({hex(a) for a, _d, _t in frames})
    print(f"监听2s: 收到{len(frames)}帧, ID: {ids[:12]}")
    bus.close()
    if frames:
        print("✅ 通道连通, 总线有流量 —— 可执行真机测试")
        return 0
    print("⚠️ 发送成功但未收到帧——被测件未上电/总线静默时属正常;\n"
          "   若总线上应有节点: 查CAN_H/L接线、120Ω×2终端电阻、波特率500k")
    return 1


def _diag(dll_path: str = "", channel: int = 0, device_index: int = 0) -> int:
    """通道诊断: 占用进程 + 单次打开测试(不重试)"""
    print(f"== ZLG 通道诊断 (index={device_index}, channel={channel}) ==")
    holders = _device_holders()
    print("可能占用进程:", "；".join(holders) if holders else "无")
    other = _other_owner(device_index)
    print("另一测试进程占用:", other or "无")
    try:
        bus = ZlgCanBus(dll_path=dll_path, device_index=device_index,
                        channel=channel, cooldown_s=0)
        bus.open(retries=1)
    except Exception as e:                       # noqa: BLE001
        print(f"打开失败: {e}")
        return 3
    print(f"打开成功 (dll={bus._dll_path})")
    info = bus.read_device_info()
    if info:
        print("设备信息:", info)
    bus.close()
    return 0


def _device_holders() -> list:
    """检测可能持有CAN设备的进程(辅助定位'通道被占用')"""
    import subprocess
    suspects = ("zcanpro", "zxc", "ZXDoc", "CANFDCOM", "CANScope",
                "CANdb", "candump", "CANet")
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=10)
        names = set()
        for line in r.stdout.decode("gbk", errors="replace").splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if parts and parts[0]:
                base = parts[0].replace(".exe", "")
                for s in suspects:
                    if s.lower() in base.lower():
                        names.add(base)
        return sorted(names)
    except Exception:                               # noqa: BLE001
        return []


def _probe_once(payload: dict) -> dict:
    """在当前(全新)进程内尝试打开指定设备序号(单次, 不重试) → 结果dict"""
    idx = int(payload.get("device_index", 0) or 0)
    try:
        bus = ZlgCanBus(
            dll_path=str(payload.get("dll_path", "") or ""),
            device_type=int(payload.get("device_type", VCI_USBCANFD_200U)),
            device_index=idx,
            channel=int(payload.get("channel", 0) or 0),
            bitrate=int(payload.get("bitrate", 500000) or 500000),
            data_bitrate=int(payload.get("data_bitrate", 2000000) or 2000000),
            fd=bool(payload.get("fd", False)),
            cooldown_s=float(payload.get("cooldown_s", 10.0) or 0),
            canfd_standard=int(payload.get("canfd_standard", 0) or 0),
            brs=bool(payload.get("brs", True)),
            abit_sample=payload.get("abit_sample"),
            dbit_sample=payload.get("dbit_sample"))
        bus.open(retries=1)
        info = bus.read_device_info()
        bus.close()
        return {"index": idx, "ok": True,
                "serial": str(info.get("device_serial_number", "") or "")}
    except Exception as e:                        # noqa: BLE001
        return {"index": idx, "ok": False, "error": str(e)[:200]}


def _probe_cmd(payload: dict) -> list:
    """探测子进程命令: 每台设备独立短进程(避免DLL进程内坏状态互相影响)"""
    arg = json.dumps(payload, ensure_ascii=False)
    if getattr(sys, "frozen", False):
        exe = sys.executable or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "IC_AUTOTEST.exe")
        return [exe, "--zlg-probe", "--probe-json", arg]
    return [sys.executable, "-X", "utf8",
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "zlg_interface.py"),
            "--probe-json", arg]


def probe_device_indices(payload_base: Optional[dict] = None,
                         max_index: int = 3, skip: Optional[int] = None,
                         timeout_s: float = 20.0) -> list:
    """逐序号探测ZLG设备(每序号独立短进程), 返回 [{index, ok, serial/error}, ...]"""
    result = []
    base = dict(payload_base or {})
    for idx in range(0, max_index + 1):
        if skip is not None and idx == skip:
            continue
        payload = dict(base)
        payload["device_index"] = idx
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            r = subprocess.run(
                _probe_cmd(payload), capture_output=True, timeout=timeout_s,
                creationflags=flags,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            out = r.stdout.decode("utf-8", errors="replace").strip()
            data = None
            for line in reversed(out.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        data = json.loads(line)
                        break
                    except ValueError:
                        continue
            if not isinstance(data, dict):
                data = {"index": idx, "ok": False, "error": "探测子进程无返回"}
            data.setdefault("index", idx)
            result.append(data)
        except Exception as e:                    # noqa: BLE001
            result.append({"index": idx, "ok": False,
                           "error": f"探测异常: {e}"[:200]})
    return result


def alt_device_hint(current_index: int,
                    payload_base: Optional[dict] = None,
                    max_index: int = 3,
                    probe_fn=None) -> str:
    """当前所选ZLG设备打开失败时, 探测其它序号是否有可用设备。
    有 → 返回可直接展示给用户的操作提示(建议切换设备号); 无 → 空串。"""
    try:
        cur = int(current_index)
    except (TypeError, ValueError):
        cur = 0
    try:
        results = (probe_fn or probe_device_indices)(
            payload_base or {}, max_index=max_index, skip=cur)
    except Exception:                             # noqa: BLE001
        return ""
    usable = [r for r in results if isinstance(r, dict) and r.get("ok")]
    if not usable:
        return ""
    labels = []
    for r in usable:
        s = f"设备号{r.get('index')}"
        if r.get("serial"):
            s += f"(序列号{r['serial']})"
        labels.append(s)
    first = usable[0].get("index")
    return (f"当前ZLG设备号{cur}打开失败(可能固件异常或被其它上位机占用); "
            f"检测到可用 {'、'.join(labels)} — 请在运行配置把『ZLG设备号』"
            f"改为 {first} 后重新运行, 或重插当前设备USB等待自愈")


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    dll, ch, idx = "", 0, 0
    if "--dll" in args:
        dll = args[args.index("--dll") + 1]
    if "--channel" in args:
        ch = int(args[args.index("--channel") + 1])
    if "--device-index" in args:
        idx = int(args[args.index("--device-index") + 1])
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    if "--probe-json" in args:
        raw = args[args.index("--probe-json") + 1]
        payload = json.loads(raw)
        res = _probe_once(payload)
        print(json.dumps(res, ensure_ascii=False), flush=True)
        return 0 if res.get("ok") else 3
    if "--diag" in args:
        return _diag(dll, ch, idx)
    return _selfcheck(dll, ch)


if __name__ == "__main__":
    sys.exit(main())

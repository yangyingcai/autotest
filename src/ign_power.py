# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - IGN电源控制层（P类用例真机执行用）
=================================================================
P类用例需要真实切换被测仪表的 IGN 电源。提供三种适配器, 由
config/can_config.yaml → ign 段选择:

  manual  - 人工提示模式（默认, 零硬件）: 控制台提示测试员手动断/合
            IGN, 按回车确认后继续。适合P0样机阶段少量P类用例。
  relay   - USB继电器（CH340/CP2102串口继电器模块, 常见"USB继电器
            单路模块"）: 串口发指令吸合/释放, 串接在IGN供电回路。
            指令默认兼容常见的"继电器MODBUS RTU"与"A/B开闭"两种协议,
            按 ign.relay.protocol 配置。
  can     - CAN控制: 部分台架由CAN报文控制电源柜/IGN继电器
            （如程控电源带CAN接口）, 直接复用本框架CANSender发送。
  psu     - 程控电源SCPI（串口, 如IT6412/DP832串口模式）:
            输出ON/OFF直接驱动IGN回路, SCPI指令可配。

安全设计:
  · on()/off() 均带确认默认值: manual模式若测试员超时未确认, 按原状态
    处理并记警告（不会卡死整套自动化）;
  · 所有动作写入 tx_log 风格的操作日志, 报告可追溯;
  · 断电时长由用例步骤 wait 控制, 适配器只做状态切换。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import List, Optional

log = logging.getLogger("ic_popup.ign")


class IgnControllerBase:
    """IGN控制接口: on() / off() / state"""

    def __init__(self, cfg: dict):
        self.cfg = cfg.get("ign", {})
        self.state: Optional[bool] = None        # None=未知
        self.log: List[dict] = []

    def _record(self, action: str, detail: str) -> None:
        self.log.append({"t": time.time(), "action": action, "detail": detail})

    def on(self) -> None:
        raise NotImplementedError

    def off(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def summary(self) -> List[dict]:
        return self.log


# ---------------------------------------------------------------- manual

class ManualIgnController(IgnControllerBase):
    """人工切换: 控制台提示 → 等待回车确认。confirm_timeout_s 超时按原状态继续。"""

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.timeout_s = float(self.cfg.get("manual", {}).get("confirm_timeout_s", 120))

    def _confirm(self, prompt: str) -> bool:
        print(f"\n>>> [人工操作] {prompt}  完成后按回车继续 "
              f"({int(self.timeout_s)}s超时自动继续) <<<")
        result: List[str] = []

        def _input():
            try:
                input()                      # 测试员确认
                result.append("ok")
            except EOFError:                 # 非交互环境(CI): 不阻塞
                result.append("eof")

        th = threading.Thread(target=_input, daemon=True)
        th.start()
        th.join(timeout=self.timeout_s)
        confirmed = bool(result)
        if not confirmed:
            log.warning("人工确认超时(%.0fs), 按当前实际状态继续", self.timeout_s)
        return confirmed

    def on(self) -> None:
        if self._confirm("请闭合 IGN (上电)"):
            self.state = True
        self._record("IGN_ON", f"人工确认={self.state}")

    def off(self) -> None:
        if self._confirm("请断开 IGN (下电)"):
            self.state = False
        self._record("IGN_OFF", f"人工确认={self.state}")


# ---------------------------------------------------------------- relay (串口继电器)

class RelayIgnController(IgnControllerBase):
    """
    USB串口继电器模块。两种常见协议:
      protocol: ab     → 发送 b'A'(吸合) / b'B'(释放)          (单字节协议, 最常见)
      protocol: modbus → 01 05 00 00 FF 00 8C 3A / 01 05 00 00 00 00 CD CA
    配置:
      ign:
        type: relay
        relay:
          port: COM3            # Windows串口; Linux为 /dev/ttyUSB0
          baudrate: 9600
          protocol: ab          # ab | modbus
          on_is_closed: true    # true: 吸合=IGN上电; false: 反逻辑
    依赖: pip install pyserial
    """

    _MODBUS_ON = bytes.fromhex("010500 00FF 008C3A".replace(" ", ""))
    _MODBUS_OFF = bytes.fromhex("010500 0000 00CDC A".replace(" ", ""))

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        rc = self.cfg.get("relay", {})
        self.port: str = str(rc.get("port", "COM3"))
        self.baud: int = int(rc.get("baudrate", 9600))
        self.protocol: str = str(rc.get("protocol", "ab"))
        self.on_is_closed: bool = bool(rc.get("on_is_closed", True))
        self._ser = None
        self._open()

    def _open(self) -> None:
        try:
            import serial
        except ImportError as e:
            raise RuntimeError("relay模式需要: pip install pyserial") from e
        import serial.tools.list_ports
        ports = [p.device for p in serial.tools.list_ports.comports()]
        if self.port not in ports:
            log.warning("串口 %s 未枚举到(可用: %s), IGN控制将失败", self.port, ports)
        self._ser = serial.Serial(self.port, self.baud, timeout=1.0)
        log.info("IGN继电器已连接: %s @%d", self.port, self.baud)

    def _write(self, closed: bool) -> None:
        if self._ser is None:
            raise RuntimeError("IGN继电器串口未打开")
        if self.protocol == "modbus":
            data = self._MODBUS_ON if closed else self._MODBUS_OFF
        else:                                   # ab协议
            data = b"A" if closed else b"B"
        self._ser.write(data)
        time.sleep(0.15)                        # 继电器机械动作时间

    def on(self) -> None:
        self._write(closed=self.on_is_closed)
        self.state = True
        self._record("IGN_ON", f"继电器指令({self.protocol}) 已上电")

    def off(self) -> None:
        self._write(closed=not self.on_is_closed)
        self.state = False
        self._record("IGN_OFF", f"继电器指令({self.protocol}) 已下电")

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:                   # noqa: BLE001
                pass


# ---------------------------------------------------------------- psu (程控电源SCPI)

class PsuIgnController(IgnControllerBase):
    """
    程控电源SCPI串口控制（输出ON/OFF驱动IGN回路）。
    配置:
      ign:
        type: psu
        psu:
          port: COM4
          baudrate: 115200
          on_cmd: "OUTP ON\n"      # 默认SCPI; 非SCPI电源按手册改
          off_cmd: "OUTP OFF\n"
          settle_s: 2.0            # 上电稳定等待
    依赖: pip install pyserial
    """

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        pc = self.cfg.get("psu", {})
        self.port: str = str(pc.get("port", "COM4"))
        self.baud: int = int(pc.get("baudrate", 115200))
        self.on_cmd: str = str(pc.get("on_cmd", "OUTP ON\n"))
        self.off_cmd: str = str(pc.get("off_cmd", "OUTP OFF\n"))
        self.settle_s: float = float(pc.get("settle_s", 2.0))
        self._ser = None
        try:
            import serial
            self._ser = serial.Serial(self.port, self.baud, timeout=1.0)
            log.info("IGN程控电源已连接: %s @%d", self.port, self.baud)
        except ImportError as e:
            raise RuntimeError("psu模式需要: pip install pyserial") from e
        except Exception as e:                   # noqa: BLE001 串口打不开等
            log.error("程控电源串口打开失败 %s: %s", self.port, e)

    def _send(self, cmd: str) -> None:
        if self._ser is None:
            log.warning("程控电源未连接, 跳过: %r", cmd.strip())
            return
        self._ser.write(cmd.encode("ascii"))
        time.sleep(self.settle_s)

    def on(self) -> None:
        self._send(self.on_cmd)
        self.state = True
        self._record("IGN_ON", f"电源指令 {self.on_cmd.strip()}")

    def off(self) -> None:
        self._send(self.off_cmd)
        self.state = False
        self._record("IGN_OFF", f"电源指令 {self.off_cmd.strip()}")

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:                   # noqa: BLE001
                pass


# ---------------------------------------------------------------- can (CAN控电源)

class CanIgnController(IgnControllerBase):
    """
    台架电源柜/IGN由CAN报文控制: 复用框架CANSender, 直接按报文定义发送。
    配置:
      ign:
        type: can
        can:
          msg: IGN_Ctrl_Msg         # 需在popup_db或用例YAML messages段注册
          signal: IGN_Ctrl
          on_value: 1
          off_value: 0
    """

    def __init__(self, cfg: dict, can_sender):
        super().__init__(cfg)
        cc = self.cfg.get("can", {})
        self.can = can_sender
        self.msg: str = str(cc.get("msg", ""))
        self.signal: str = str(cc.get("signal", ""))
        self.on_value = float(cc.get("on_value", 1))
        self.off_value = float(cc.get("off_value", 0))

    def _tx(self, value: float, name: str) -> None:
        self.can.tx_signal(self.msg, self.signal, value)
        self.state = name == "on"
        self._record(f"IGN_{name.upper()}",
                     f"{self.msg}.{self.signal}={value}")

    def on(self) -> None:
        self._tx(self.on_value, "on")

    def off(self) -> None:
        self._tx(self.off_value, "off")


# ---------------------------------------------------------------- factory

def create_ign_controller(cfg: dict, can_sender=None) -> Optional[IgnControllerBase]:
    """按 ign.enabled / ign.type 创建; 未启用返回None（P类用例退化为提示跳过）"""
    ign_cfg = cfg.get("ign", {})
    if not ign_cfg.get("enabled", False):
        return None
    t = str(ign_cfg.get("type", "manual"))
    if t == "manual":
        return ManualIgnController(cfg)
    if t == "relay":
        return RelayIgnController(cfg)
    if t == "psu":
        return PsuIgnController(cfg)
    if t == "can":
        if can_sender is None:
            raise ValueError("ign.type=can 需要CAN发送引擎已创建")
        return CanIgnController(cfg, can_sender)
    raise ValueError(f"未知IGN控制类型: {t}")

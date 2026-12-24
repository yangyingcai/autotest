# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - IGN电源控制层（P类用例真机执行用）
=================================================================
P类用例需要真实切换被测仪表的 IGN 电源（KL15 上下电）。提供以下适配器,
由 config/can_config.yaml → ign 段选择:

  manual  - 人工提示模式（默认, 零硬件）: 控制台提示测试员手动断/合
            IGN, 按回车确认后继续。适合P0样机阶段少量P类用例。
  relay   - USB串口继电器（COM口）: 串口发指令吸合/释放, 串接在IGN(KL15)
            供电回路。支持三种协议 (ign.relay.protocol):
              ascii  - A<通道><动作>T 指令, 如 A11T=继电器1开 / A21T=继电器2开
                       (模块应答 OUT<通道> ON/OFF, 可校验)
              ab     - 单字节 A(吸合)/B(释放)
              modbus - 01 05 00 00 FF 00 8C 3A / 01 05 00 00 00 00 CD CA
  can     - CAN控制: 部分台架由CAN报文控制电源柜/IGN继电器
            （如程控电源带CAN接口）, 直接复用本框架CANSender发送。
  psu     - 程控电源SCPI（串口, 如IT6412/DP832串口模式）:
            输出ON/OFF直接驱动IGN回路, SCPI指令可配。

安全设计:
  · on()/off() 均带确认默认值: manual模式若测试员超时未确认, 按原状态
    处理并记警告（不会卡死整套自动化）;
  · on()/off() 返回 (ok, detail): 执行成功/失败 + 应答或错误原因,
    runner 的 ign_on/ign_off 步骤据此判定通过/失败;
  · 所有动作写入操作日志, 报告可追溯;
  · 断电时长由用例步骤 wait 控制, 适配器只做状态切换。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Dict, List, Optional, Tuple

log = logging.getLogger("ic_popup.ign")


class IgnControllerBase:
    """IGN控制接口: on() / off() → (ok, detail); state"""

    def __init__(self, cfg: dict):
        self.cfg = cfg.get("ign", {})
        self.state: Optional[bool] = None        # None=未知
        self.settle_s: float = 0.0               # 动作后稳定等待(秒), runner 使用
        self.log: List[dict] = []

    def _record(self, action: str, detail: str) -> None:
        self.log.append({"t": time.time(), "action": action, "detail": detail})

    def on(self) -> Tuple[bool, str]:
        raise NotImplementedError

    def off(self) -> Tuple[bool, str]:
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

    def on(self) -> Tuple[bool, str]:
        if self._confirm("请闭合 IGN (上电)"):
            self.state = True
        self._record("IGN_ON", f"人工确认={self.state}")
        return True, f"人工确认={self.state}"

    def off(self) -> Tuple[bool, str]:
        if self._confirm("请断开 IGN (下电)"):
            self.state = False
        self._record("IGN_OFF", f"人工确认={self.state}")
        return True, f"人工确认={self.state}"


# ---------------------------------------------------------------- relay (串口继电器)

def _decode_escape(s: str) -> bytes:
    """配置里的指令文本 → 字节: 支持 \\n \\r \\t \\xNN 转义"""
    out = bytearray()
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt == "n":
                out += b"\n"; i += 2; continue
            if nxt == "r":
                out += b"\r"; i += 2; continue
            if nxt == "t":
                out += b"\t"; i += 2; continue
            if nxt == "x" and i + 3 < n:
                try:
                    out.append(int(s[i + 2:i + 4], 16)); i += 4; continue
                except ValueError:
                    pass
            out += bytes([ord(nxt)]); i += 2; continue
        out += c.encode("ascii", errors="replace")
        i += 1
    return bytes(out)


class RelayIgnController(IgnControllerBase):
    """
    USB串口继电器模块 → 控制 IG ON/OFF (KL15 上下电)。

    protocol:
      ascii  → A<通道><动作>T + 换行: 开=A{ch}1T\\n, 关=A{ch}0T\\n
               (COM13 实测: A11T→OUT1 ON, A10T→OUT1 OFF,
                            A21T→OUT2 ON, A20T→OUT2 OFF)
               模块应答 OUT<通道> ON/OFF; expect_reply=true 时校验应答
      ab     → 单字节 b'A'(吸合) / b'B'(释放)
      modbus → 01 05 00 00 FF 00 8C 3A / 01 05 00 00 00 00 CD CA

    配置 (config/can_config.yaml → ign):
      ign:
        type: relay
        relay:
          port: COM13           # Windows串口; Linux为 /dev/ttyUSB0; auto=自动探测
          baudrate: 9600
          protocol: ascii       # ascii | ab | modbus
          channel: 2            # 继电器通道 1/2 (KL15 默认接继电器2)
          ascii:
            on_cmd: ""          # 留空=按 channel 生成 A{ch}1T\\n; 可覆盖
            off_cmd: ""         # 留空=A{ch}0T\\n
            expect_reply: true  # 校验模块应答 OUT<ch> ON/OFF
            reply_timeout_ms: 500
          on_is_closed: true    # true: 吸合=IGN上电; false: 反逻辑
          action_delay_s: 0.15  # 继电器机械动作延时
          settle_s: 0.5         # 上下电后稳定等待(给仪表响应)
    """

    _MODBUS_ON = bytes.fromhex("010500 00FF 008C3A".replace(" ", ""))
    _MODBUS_OFF = bytes.fromhex("010500 0000 00CDC A".replace(" ", ""))

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        rc = self.cfg.get("relay", {}) or {}
        self.port: str = str(rc.get("port", "COM3"))
        self.baud: int = int(rc.get("baudrate", 9600))
        self.bytesize: int = int(rc.get("bytesize", 8))
        self.parity: str = str(rc.get("parity", "N") or "N").upper()[:1]
        self.stopbits: float = float(rc.get("stopbits", 1))
        self.protocol: str = str(rc.get("protocol", "ab")).lower()
        self.channel: int = int(rc.get("channel", 2) or 2)
        asc = rc.get("ascii", {}) or {}
        self._on_cmd_b: bytes = _decode_escape(str(asc.get("on_cmd", "") or ""))
        self._off_cmd_b: bytes = _decode_escape(str(asc.get("off_cmd", "") or ""))
        # 各通道指令: ascii.channels["1"]={on_cmd,off_cmd} ... (空=按通道号自动 A{ch}1T/A{ch}0T)
        self._ch_cmds: Dict[int, Tuple[bytes, bytes]] = {}
        for k, v in (asc.get("channels") or {}).items():
            try:
                ch = int(k)
            except (TypeError, ValueError):
                continue
            if isinstance(v, dict):
                self._ch_cmds[ch] = (
                    _decode_escape(str(v.get("on_cmd", "") or "")),
                    _decode_escape(str(v.get("off_cmd", "") or "")))
        self.expect_reply: bool = bool(asc.get("expect_reply", True))
        self.reply_timeout_ms: int = int(asc.get("reply_timeout_ms", 500) or 500)
        self.on_is_closed: bool = bool(rc.get("on_is_closed", True))
        self.action_delay_s: float = float(rc.get("action_delay_s", 0.15) or 0.15)
        self.settle_s: float = float(rc.get("settle_s", 0.5) or 0)
        self._ser = None
        self.detect_log: List[dict] = []   # port=auto 时逐口探测记录
        self.auto_check: Optional[dict] = None  # port=auto 时 IG OFF→1s→IG ON 上电检测结果
        self._open()

    def _open(self) -> None:
        try:
            import serial
            import serial.tools.list_ports
        except ImportError as e:
            raise RuntimeError("relay模式需要: pip install pyserial") from e
        port = self.port
        auto = False
        if port.lower() in ("auto", ""):
            port = self._autodetect_port()
            auto = True
            if not port:
                tried = "; ".join(f"{d['device']}:{d['result']}"
                                  for d in self.detect_log)
                raise RuntimeError(
                    "未检测到串口继电器 — 请确认继电器已插上USB、串口未被占用"
                    "(如 SecureCRT 等串口软件), 或在页面手动选择串口"
                    + (f" | 探测记录: {tried}" if tried else " | 未枚举到串口"))
            self.port = port
        ports = [p.device for p in serial.tools.list_ports.comports()]
        if port not in ports:
            raise RuntimeError(
                f"串口 {port} 不存在(当前枚举到: {', '.join(ports) or '无'})")
        try:
            self._ser = serial.Serial(
                port, self.baud, bytesize=self.bytesize, parity=self.parity,
                stopbits=self.stopbits, timeout=0.05)
        except Exception as e:                   # noqa: BLE001
            msg = str(e)
            if ("PermissionError" in msg or "拒绝访问" in msg
                    or "Access is denied" in msg):
                raise RuntimeError(
                    f"串口 {port} 被其它程序占用(拒绝访问) — 请关闭占用该串口的程序"
                    f"(如 SecureCRT/ZCANPRO 等)后重试") from e
            raise RuntimeError(f"串口 {port} 打开失败: {msg}") from e
        time.sleep(0.05)                          # 端口打开后稍等设备就绪
        log.info("IGN继电器已连接: %s @%d %s", port, self.baud, self.protocol)
        if auto:
            ok0, d0, ok1, d1 = self.power_on_check()
            self.auto_check = {"ok": bool(ok0 and ok1),
                               "reply_off": d0, "reply_on": d1,
                               "error": (d0 if not ok0 else (d1 if not ok1 else ""))}
            log.info("IGN auto 上电检测: %s (IG OFF→1s→IG ON 应答=%s/%s)",
                     "通过" if self.auto_check["ok"] else "失败", d0, d1)

    def _autodetect_port(self) -> str:
        """port=auto: 逐个串口试发"关"指令(IG OFF), 收到 OUTn 应答即认定为继电器口。
        逐口尝试结果记在 self.detect_log 里(检测结果/错误信息用)。
        定位到串口后由 _open() 执行 IG OFF → 1s → IG ON 上电检测并保持上电。"""
        self.detect_log = []
        try:
            import serial.tools.list_ports
        except Exception:                         # noqa: BLE001
            return ""
        cands = list(serial.tools.list_ports.comports())
        # FTDI(VID 0403, 继电器常见) 优先探测; 其次其它 USB 串口
        cands.sort(key=lambda p: 0 if (getattr(p, "vid", None) == 0x0403) else 1)
        for p in cands:
            dev = p.device
            desc = p.description or ""
            if "Intel" in desc and "AMT" in desc.upper():
                self.detect_log.append({"device": dev, "result": "跳过(非继电器)"})
                continue
            try:
                s = serial.Serial(dev, self.baud, timeout=0.15)
            except PermissionError:
                self.detect_log.append({"device": dev, "result": "占用中"})
                continue
            except Exception as e:                # noqa: BLE001
                self.detect_log.append({"device": dev, "result": f"打不开: {e}"})
                continue
            try:
                s.reset_input_buffer()
                s.write(self._cmd_bytes(False))   # 关(IG OFF) — 探测继电器口
                s.flush()
                time.sleep(0.15)
                rep = s.read(128)
                text = rep.decode("ascii", errors="replace").strip()
                if rep and b"OUT" in rep.upper():
                    self.detect_log.append({"device": dev,
                                            "result": f"继电器: {text}"})
                    return dev
                self.detect_log.append({"device": dev,
                                        "result": f"无应答({text or '空'})"})
            except Exception as e:                # noqa: BLE001
                self.detect_log.append({"device": dev, "result": f"异常: {e}"})
            finally:
                try:
                    s.close()
                except Exception:                 # noqa: BLE001
                    pass
        return ""

    def _cmd_bytes(self, closed: bool) -> bytes:
        if self.protocol == "ascii":
            ch_on, ch_off = self._ch_cmds.get(self.channel, (b"", b""))
            if closed and ch_on:
                b = ch_on
            elif (not closed) and ch_off:
                b = ch_off
            elif closed and self._on_cmd_b:
                b = self._on_cmd_b
            elif (not closed) and self._off_cmd_b:
                b = self._off_cmd_b
            else:
                b = f"A{self.channel}{1 if closed else 0}T\n".encode("ascii")
            if not b.endswith((b"\n", b"\r")):
                b += b"\n"                    # 指令需以换行结尾(填了不带换行的指令自动补)
            return b
        if self.protocol == "modbus":
            return self._MODBUS_ON if closed else self._MODBUS_OFF
        return b"A" if closed else b"B"            # ab协议

    def describe_cmd(self, closed: bool) -> str:
        """指令的可读形式(日志/检测结果显示)"""
        b = self._cmd_bytes(closed)
        try:
            return b.decode("ascii").replace("\r", "\\r").replace("\n", "\\n")
        except Exception:                         # noqa: BLE001
            return b.hex(" ")

    def _send(self, closed: bool) -> Tuple[bool, str]:
        if self._ser is None:
            return False, "继电器串口未打开"
        cmd = self._cmd_bytes(closed)
        text = ""
        for attempt in range(2):                  # 首次无应答/应答不符时重发一次
            try:
                self._ser.reset_input_buffer()
                self._ser.write(cmd)
                self._ser.flush()
            except Exception as e:                # noqa: BLE001
                return False, f"串口写入失败: {e}"
            time.sleep(self.action_delay_s)
            reply = b""
            if self.expect_reply and self.protocol == "ascii":
                deadline = time.time() + self.reply_timeout_ms / 1000.0
                while time.time() < deadline:
                    try:
                        chunk = self._ser.read(64)
                    except Exception as e:        # noqa: BLE001
                        return False, f"串口读取失败: {e}"
                    if chunk:
                        reply += chunk
                        if b"\n" in reply:
                            break
            text = reply.decode("ascii", errors="replace").strip()
            if not (self.expect_reply and self.protocol == "ascii"):
                return True, (text or "已发送")
            want = f"OUT{self.channel} {'ON' if closed else 'OFF'}"
            if want.lower() in text.lower():
                return True, text
            if attempt == 0:
                time.sleep(0.05)
                continue
            if not text:
                return False, (f"无应答(超时{self.reply_timeout_ms}ms), "
                               f"期望 {want!r}")
            return False, f"应答不符: 期望 {want!r}, 实际 {text!r}"
        return True, (text or "已发送")

    def on(self) -> Tuple[bool, str]:
        ok, detail = self._send(closed=self.on_is_closed)
        if ok:
            self.state = True
        self._record("IGN_ON", f"{'成功' if ok else '失败'}: {detail}")
        return ok, detail

    def off(self) -> Tuple[bool, str]:
        ok, detail = self._send(closed=not self.on_is_closed)
        if ok:
            self.state = False
        self._record("IGN_OFF", f"{'成功' if ok else '失败'}: {detail}")
        return ok, detail

    def set_channel_state(self, channel: int, on: bool) -> Tuple[bool, str]:
        """按指定继电器通道执行 开/关(临时切通道, 不改 self.channel 的持久值)"""
        old = self.channel
        self.channel = int(channel)
        try:
            return self.on() if on else self.off()
        finally:
            self.channel = old

    def power_on_check(self, delay_s: float = 1.0) -> Tuple[bool, str, bool, str]:
        """先 IG OFF 下电 → 隔 delay_s 秒 → 再 IG ON 上电检测, 结束时保持 IG ON。
        返回 (off_ok, off_detail, on_ok, on_detail)。"""
        ok0, d0 = self.off()
        time.sleep(delay_s)
        ok1, d1 = self.on()
        self._record("IGN_AUTO_CHECK",
                     f"{'成功' if (ok0 and ok1) else '失败'}: "
                     f"IG OFF({d0}) → {delay_s:g}s → IG ON({d1})")
        return ok0, d0, ok1, d1

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:                     # noqa: BLE001
                pass
            self._ser = None


# ---------------------------------------------------------------- 串口枚举 / 检测

def list_serial_ports() -> List[dict]:
    """枚举本机串口: [{device, description, hwid, vid, pid, manufacturer, in_use}]"""
    out: List[dict] = []
    try:
        from serial.tools import list_ports
    except Exception:                             # noqa: BLE001
        return out
    import serial as _serial
    for p in list_ports.comports():
        in_use = False
        try:
            s = _serial.Serial(p.device, timeout=0.05)
            s.close()
        except PermissionError:
            in_use = True
        except Exception:                         # noqa: BLE001
            pass
        out.append({
            "device": p.device,
            "description": p.description or "",
            "hwid": p.hwid or "",
            "vid": p.vid, "pid": p.pid,
            "manufacturer": p.manufacturer or "",
            "in_use": in_use,
        })
    return out


def probe_ign(cfg: dict, ctl=None) -> dict:
    """串口继电器上电检测: 先 IG OFF 下电 → 隔 1s → 再 IG ON 上电并读应答。

    ctl: 已打开的 RelayIgnController(GUI 服务端持有串口时传入, 直接复用,
         不再重复打开串口); 为 None 时本次自行打开, 结束后关闭。
    返回 {ok, port, channel, protocol, on_cmd, off_cmd, reply_on, reply_off,
          elapsed_ms, error}; 检测结束后继电器停在 IG ON(上电)状态。
    """
    ign_cfg = cfg.get("ign", {}) or {}
    rc = ign_cfg.get("relay", {}) or {}
    t0 = time.time()
    res = {"ok": False, "port": str(rc.get("port", "")),
           "channel": rc.get("channel", ""), "protocol": str(rc.get("protocol", "")),
           "on_cmd": "", "off_cmd": "", "reply_on": "", "reply_off": "",
           "elapsed_ms": 0, "error": ""}
    res["detect_log"] = []
    created = False
    if ctl is None:
        try:
            ctl = RelayIgnController(cfg)
            created = True
        except Exception as e:                    # noqa: BLE001
            res["error"] = str(e)
            res["elapsed_ms"] = int((time.time() - t0) * 1000)
            return res
    try:
        res["port"] = ctl.port
        res["channel"] = ctl.channel
        res["detect_log"] = list(getattr(ctl, "detect_log", []) or [])
        res["on_cmd"] = ctl.describe_cmd(True)
        res["off_cmd"] = ctl.describe_cmd(False)
        if hasattr(ctl, "power_on_check"):
            ok0, d0, ok1, d1 = ctl.power_on_check()   # IG OFF → 1s → IG ON
        else:
            ok0, d0 = ctl.off()
            time.sleep(1.0)
            ok1, d1 = ctl.on()
        res["reply_off"] = d0
        res["reply_on"] = d1
        res["ok"] = bool(ok0 and ok1)
        if not res["ok"]:
            res["error"] = d0 if not ok0 else d1
    finally:
        if created:
            ctl.close()
    res["elapsed_ms"] = int((time.time() - t0) * 1000)
    return res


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

    def _send(self, cmd: str) -> Tuple[bool, str]:
        if self._ser is None:
            return False, "程控电源串口未连接"
        try:
            self._ser.write(cmd.encode("ascii"))
        except Exception as e:                    # noqa: BLE001
            return False, f"串口写入失败: {e}"
        time.sleep(self.settle_s)
        return True, f"电源指令 {cmd.strip()}"

    def on(self) -> Tuple[bool, str]:
        ok, detail = self._send(self.on_cmd)
        if ok:
            self.state = True
        self._record("IGN_ON", f"{'成功' if ok else '失败'}: {detail}")
        return ok, detail

    def off(self) -> Tuple[bool, str]:
        ok, detail = self._send(self.off_cmd)
        if ok:
            self.state = False
        self._record("IGN_OFF", f"{'成功' if ok else '失败'}: {detail}")
        return ok, detail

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

    def _tx(self, value: float, name: str) -> Tuple[bool, str]:
        try:
            self.can.tx_signal(self.msg, self.signal, value)
        except Exception as e:                    # noqa: BLE001
            self._record(f"IGN_{name.upper()}", f"失败: {e}")
            return False, str(e)
        self.state = name == "on"
        self._record(f"IGN_{name.upper()}",
                     f"{self.msg}.{self.signal}={value}")
        return True, f"{self.msg}.{self.signal}={value}"

    def on(self) -> Tuple[bool, str]:
        return self._tx(self.on_value, "on")

    def off(self) -> Tuple[bool, str]:
        return self._tx(self.off_value, "off")


# ---------------------------------------------------------------- 不可用占位

class UnavailableIgnController(IgnControllerBase):
    """ign.enabled=true 但控制器创建失败(串口被占用/不存在等): 动作一律返回失败,
    让 ign_on/ign_off 步骤判 FAIL 并在 detail 里带上原因(不再静默退化)。"""

    def __init__(self, error: str):
        super().__init__({})
        self.error = str(error or "IGN控制器不可用")

    def on(self) -> Tuple[bool, str]:
        self._record("IGN_ON", f"失败: {self.error}")
        return False, f"IGN控制不可用: {self.error}"

    def off(self) -> Tuple[bool, str]:
        self._record("IGN_OFF", f"失败: {self.error}")
        return False, f"IGN控制不可用: {self.error}"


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

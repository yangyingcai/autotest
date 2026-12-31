# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - CAN设备连接持有进程(独立子进程)
==================================================
为什么不直接在GUI服务进程里打开ZLG设备:
  ZLG zlgcan.dll / kerneldlls 存在"进程内状态污染" — 某个进程一旦出现过
  一次设备打开/StartCAN失败, 该进程后续所有打开尝试会持续失败; 而换一个
  全新进程往往立刻正常。GUI服务是长驻进程, 若直接打开设备, 用户点一次
  "连接"遇到设备被占用/固件坏状态后, 后续"连接"会一直失败(只能重启平台)。
  因此"连接"改为: CanSession 启动一个本程序([--can-hold])打开并持有设备;
  失败即退出, 下次连接总是全新进程的干净状态(与测试执行器换进程重跑一致)。

与父进程(CanSession)的协议(UTF-8 行):
  父 → 子: stdin 第一行是 JSON {"cfg": <完整配置dict>}
  子 → 父: stdout 第一行
            "OK"         设备已打开并启动成功, 进程驻留持有直至 stdin 关闭/终止
            "ERR: <原因>" 打开失败, 进程退出(退出码 2)
  父关闭 stdin(或终止进程) → 子进程 finally 中关闭CAN(记录关闭冷却时间戳)

设备打开成功后, 子进程持续读取 stdin 的 JSON 行命令(每条命令回一行结果):
  {"cmd":"uds_send","entries":[...],"can":{...},"security":{...}}
      → "@@UDS_RESULT@@<json>"                          (UDS 配置字下发)
  {"cmd":"tx_sync","msgs":[{name,msg_id,cycle_ms,dlc,signals:{..}},...],"enable":[..]}
      → "@@SYNC_RESULT@@<json>"                         (面板/曲线: 覆盖注册报文, enable=启用的报文)
  {"cmd":"tx_set","msg":..,"signal":..,"value":..}      → "@@SYNC_RESULT@@<json>"
  {"cmd":"tx_set_many","items":[{msg,signal,value},..]} → "@@SYNC_RESULT@@<json>" (多信号同时写)
  {"cmd":"tx_stop","msg":".."}                          → "@@SYNC_RESULT@@<json>"
  {"cmd":"rx_poll","max":2000}                          → "@@RX_RESULT@@<json>"
                                        (收帧: {"ok":true,"frames":[[id,"hex",ts_us],...]})
  {"cmd":"ping"}                                        → "@@PONG@@"
"""
from __future__ import annotations

import json
import sys
import threading


def _sync_result(ok: bool, **kw) -> str:
    return "@@SYNC_RESULT@@" + json.dumps({"ok": bool(ok), **kw},
                                          ensure_ascii=False)


def _rx_result(frames) -> str:
    # frames: [(arb_id, data(bytes), hw_ts_us), ...]
    out = [[int(f[0]), bytes(f[1]).hex(), int(f[2] or 0)] for f in frames or []]
    return "@@RX_RESULT@@" + json.dumps({"ok": True, "frames": out})


def _build_msgs(specs) -> list:
    """JSON 报文定义 → can_interface.MessageDef 列表(与 project_profile.load_message_defs 同构)"""
    from can_interface import MessageDef, SignalDef
    out = []
    for d in specs or []:
        if not isinstance(d, dict):
            continue
        name = str(d.get("name") or "")
        if not name:
            continue
        sigs = {}
        for sn, sd in (d.get("signals") or {}).items():
            if not isinstance(sd, dict):
                continue
            sigs[sn] = SignalDef(start_bit=int(sd.get("start_bit", 0)),
                                 length=int(sd.get("length", 1)),
                                 scale=float(sd.get("scale", 1.0) or 1.0),
                                 offset=float(sd.get("offset", 0.0) or 0.0),
                                 init=sd.get("init", 0))
        out.append(MessageDef(name=name, msg_id=int(d.get("msg_id") or 0),
                              cycle_ms=int(d.get("cycle_ms") or 100),
                              signals=sigs, dlc=int(d.get("dlc") or 8)))
    return out


def _run_holder_loop(tx, stdin, stdout) -> None:
    """持有设备后持续处理父进程命令(直到 stdin 关闭/异常)。"""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            cmd = json.loads(line)
        except Exception:                         # noqa: BLE001
            continue
        if not isinstance(cmd, dict):
            continue
        name = cmd.get("cmd")
        if name == "uds_send":
            try:
                import uds_config
                res = uds_config.send_entries(
                    tx, cmd.get("entries") or [], cmd.get("can") or {},
                    security=cmd.get("security") or None)
            except Exception as e:                # noqa: BLE001
                res = {"ok": False, "error": str(e), "results": []}
            stdout.write("@@UDS_RESULT@@" + json.dumps(res, ensure_ascii=False) + "\n")
            stdout.flush()
        elif name == "tx_sync":
            try:
                msgs = _build_msgs(cmd.get("msgs") or [])
                tx.register_all(msgs)
                # enable: 指定需要发送的报文(其余停发) — 不 reset 保留当前信号值
                enable = cmd.get("enable")
                if enable is not None:
                    tx.enable_only(enable, reset=False)
                else:
                    tx.enable_only([], reset=False)
                res = {"ok": True, "enabled": list(enable or [])}
            except Exception as e:                # noqa: BLE001
                res = {"ok": False, "error": str(e)}
            stdout.write(_sync_result(**res) + "\n")
            stdout.flush()
        elif name == "tx_set":
            try:
                tx.external_tx(str(cmd.get("msg") or ""),
                               str(cmd.get("signal") or ""),
                               cmd.get("value"))
                res = {"ok": True}
            except Exception as e:                # noqa: BLE001
                res = {"ok": False, "error": str(e)}
            stdout.write(_sync_result(**res) + "\n")
            stdout.flush()
        elif name == "tx_set_many":
            # 一个控件绑定多个 DBC 信号: 一条命令内同时写多个信号(同一时刻生效)
            written, failed = [], []
            for it in (cmd.get("items") or []):
                if not isinstance(it, dict):
                    continue
                try:
                    tx.external_tx(str(it.get("msg") or ""),
                                   str(it.get("signal") or ""),
                                   it.get("value"))
                    written.append({"msg": str(it.get("msg") or ""),
                                    "signal": str(it.get("signal") or ""),
                                    "value": it.get("value")})
                except Exception as e:            # noqa: BLE001
                    failed.append({"msg": str(it.get("msg") or ""),
                                   "signal": str(it.get("signal") or ""),
                                   "error": str(e)})
            res = {"ok": not failed, "written": written, "failed": failed,
                   "error": (failed[0]["error"] if failed else "")}
            stdout.write(_sync_result(**res) + "\n")
            stdout.flush()
        elif name == "tx_stop":
            try:
                tx.external_stop(str(cmd.get("msg") or ""))
                res = {"ok": True}
            except Exception as e:                # noqa: BLE001
                res = {"ok": False, "error": str(e)}
            stdout.write(_sync_result(**res) + "\n")
            stdout.flush()
        elif name == "rx_poll":
            try:
                frames = tx.external_rx_poll()
                if cmd.get("max"):
                    frames = frames[:int(cmd["max"])]
            except Exception as e:                # noqa: BLE001
                stdout.write("@@RX_RESULT@@" + json.dumps(
                    {"ok": False, "error": str(e), "frames": []},
                    ensure_ascii=False) + "\n")
                stdout.flush()
                continue
            stdout.write(_rx_result(frames) + "\n")
            stdout.flush()
        elif name == "ping":
            stdout.write("@@PONG@@\n")
            stdout.flush()
        # 其它未知命令: 忽略(保持向后兼容)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                         # noqa: BLE001
            pass
    import logging
    logging.basicConfig(level=logging.WARNING)
    tx = None
    try:
        line = sys.stdin.readline()
        if not line:
            print("ERR: 未收到配置", flush=True)
            return 2
        msg = json.loads(line)
        cfg = msg.get("cfg") or {}
        from can_interface import CANSender
        tx = CANSender(cfg)
        tx.open_bus()                              # 内部含冷却+退避重试
        print("OK", flush=True)
        # 持有设备直到父进程关闭 stdin(断开连接/测试运行接管/平台退出)
        try:
            _run_holder_loop(tx, sys.stdin, sys.stdout)
        except Exception:                         # noqa: BLE001
            pass
        return 0
    except Exception as e:                        # noqa: BLE001
        print(f"ERR: {e}", flush=True)
        return 2
    finally:
        if tx is not None:
            try:
                tx.shutdown()                      # 关闭ZLG设备并记录关闭时间戳
            except Exception:                     # noqa: BLE001
                pass


if __name__ == "__main__":
    sys.exit(main())

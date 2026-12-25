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
"""
from __future__ import annotations

import json
import sys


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
        # 期间接受 JSON 行命令: {"cmd":"uds_send","entries":[...],"can":{...}}
        # 执行 UDS(ISO-TP) 请求并把结果以 "@@UDS_RESULT@@<json>" 行返回
        try:
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                try:
                    cmd = json.loads(line)
                except Exception:                 # noqa: BLE001
                    continue
                if not isinstance(cmd, dict) or cmd.get("cmd") != "uds_send":
                    continue
                try:
                    import uds_config
                    res = uds_config.send_entries(
                        tx, cmd.get("entries") or [], cmd.get("can") or {})
                except Exception as e:            # noqa: BLE001
                    res = {"ok": False, "error": str(e), "results": []}
                print("@@UDS_RESULT@@" + json.dumps(res, ensure_ascii=False),
                      flush=True)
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

# -*- coding: utf-8 -*-
"""UDS 配置字下发: 调查表解析 / .zuds 导入导出 / ISO-TP 下发 / 前提解析 / 弹窗提示"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import uds_config as u


class _FakeZlg:
    """模拟 ZlgCanBus: 记录发送的帧; 可按 responder 自动应答"""

    def __init__(self, responder=None):
        self.sent = []
        self._responder = responder
        self.rx = []          # [(arb_id, data)] 待收帧

    def send(self, arb_id, data, extended=True):
        self.sent.append((arb_id, bytes(data)))
        if self._responder:
            self._responder(arb_id, bytes(data))
        return True

    def receive(self, timeout_ms=100):
        if self.rx:
            out = list(self.rx)
            self.rx.clear()          # 原地清空(responder 持有同一 list 引用)
            return [(a, d, 0) for a, d in out]
        time.sleep(min(0.005, timeout_ms / 1000.0))
        return []


class _FakeCan:
    def __init__(self, responder=None):
        self._zlg = _FakeZlg(responder)
        self.paused = 0
        self._paused = None

    def pause(self):
        self.paused += 1
        self._paused = True

    def resume(self):
        self.paused += 1
        self._paused = None


def _uds_responder(frames_out=None, nrc=None):
    """模拟 ECU: 收到 0x18DA17FA 请求 → 按 UDS 应答(正响应 = 服务+0x40)"""
    def fn(arb, data):
        if arb != 0x18DA17FA or not data:
            return
        pci = data[0] & 0xF0
        if pci != 0x00:
            return
        ln = data[0] & 0x0F
        req = data[1:1 + ln]
        if nrc is not None:
            resp = bytes([0x7F, req[0], nrc])
        else:
            resp = bytes([(req[0] + 0x40) & 0xFF]) + req[1:3]
        payload = bytes([len(resp)]) + resp
        # 写入发送方(测试里由 FakeCan 的 zlg.rx 接收)
        if _uds_responder.sink is not None:
            _uds_responder.sink.append((0x18DAFA17, payload))
    return fn


_uds_responder.sink = None


class TestSurveyAndZuds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_uds_")
        self.prof = type("P", (), {"project_dir": self.tmp})()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_generate_from_survey(self):
        xlsx = os.path.join(ROOT, "XCMG-E20-IDCU-诊断调查表-V2.6.7-20260922.xlsx")
        if not os.path.isfile(xlsx):
            self.skipTest("诊断调查表不存在")
        cfg = u.load_config(self.prof)
        cfg = u.generate_from_survey(self.prof, xlsx, cfg)
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["can"]["request_id"], 0x18DA17FA)
        self.assertEqual(cfg["can"]["response_id"], 0x18DAFA17)
        self.assertEqual(cfg["can"]["p2_ms"], 150)
        names = {w["name"]: w for w in cfg["words"]}
        self.assertIn("IHCTypeCfg", names)
        self.assertIn("EBSESCCtrlrCfg", names)
        self.assertEqual(names["IHCTypeCfg"]["did"], 0xF013)
        self.assertEqual([o["raw"] for o in names["IHCTypeCfg"]["options"]],
                         [0, 1, 2])
        self.assertEqual(names["DrvTypCfg"]["size"], 2)
        # 排除 VIN/指纹/只读系统 DID
        self.assertNotIn("0xF190", {w["did_hex"] for w in cfg["words"]})
        self.assertNotIn("FingerprintDataIdentifier", names)
        # 别名收录
        self.assertIn("CDCConfigure", names["CDCCfg"]["aliases"])

    def test_zuds_import_export_roundtrip(self):
        xlsx = os.path.join(ROOT, "XCMG-E20-IDCU-诊断调查表-V2.6.7-20260922.xlsx")
        zuds = os.path.join(ROOT, "徐工UDS配置字.zuds")
        if not (os.path.isfile(xlsx) and os.path.isfile(zuds)):
            self.skipTest("数据文件不存在")
        cfg = u.generate_from_survey(self.prof, xlsx, u.load_config(self.prof))
        cfg = u.import_zuds(zuds, cfg)
        self.assertEqual(cfg["prelude"][0]["sid"], "10")
        self.assertEqual(cfg["prelude"][0]["request"], "03")
        by = {w["name"]: w for w in cfg["words"]}
        self.assertEqual(by["IHCTypeCfg"]["selected"], 1)
        self.assertEqual(by["TireMonTypeCfg"]["selected"], 3)
        # 导出后再导入 → 选中值一致
        out = os.path.join(self.tmp, "out.zuds")
        u.export_zuds_file(cfg, out)
        raw = json.load(open(out, encoding="utf-8"))
        self.assertEqual(raw[0]["code"], 16)
        self.assertEqual(raw[0]["request data"], "03")
        e2e = [e for e in raw if e["code"] == 46
               and e["request data"].startswith("F0 13")]
        self.assertEqual(e2e[0]["request data"], "F0 13 01")
        cfg2 = u.import_zuds(out, u.load_config(self.prof))
        by2 = {w["name"]: w for w in cfg2["words"]}
        self.assertEqual(by2["IHCTypeCfg"]["selected"], 1)

    def test_save_load_config(self):
        cfg = u.load_config(self.prof)
        cfg["enabled"] = True
        cfg["words"] = [{"did": 0xF013, "did_hex": "0xF013",
                         "name": "IHCTypeCfg", "desc": "智能大灯", "size": 1,
                         "rw": "R/W", "aliases": [], "enabled": True,
                         "options": [{"raw": 0, "label": "无"},
                                     {"raw": 1, "label": "自动"}],
                         "selected": 1}]
        u.save_config(self.prof, cfg)
        c2 = u.load_config(self.prof)
        self.assertTrue(c2["enabled"])
        self.assertEqual(c2["words"][0]["selected"], 1)


class TestIsoTpAndUdsSend(unittest.TestCase):
    def test_send_single_frame_ok(self):
        out = []
        can = _FakeCan(None)
        _uds_responder.sink = can._zlg.rx
        can._zlg._responder = _uds_responder(None)
        res = u.send_entries(can, [
            {"sid": 0x10, "data": b"\x03", "remark": "扩展会话"},
            {"sid": 0x2E, "data": bytes([0xF0, 0x13, 0x01]), "remark": "IHC"},
        ], {})
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["results"]), 2)
        # 第一帧: 单帧 02 10 03 (UDS 10 03)
        self.assertEqual(can._zlg.sent[0][0], 0x18DA17FA)
        self.assertEqual(can._zlg.sent[0][1][:4], bytes([0x02, 0x10, 0x03, 0xAA]))
        # 第二帧: 单帧 04 2E F0 13 01
        self.assertEqual(can._zlg.sent[1][1][:5],
                         bytes([0x04, 0x2E, 0xF0, 0x13, 0x01]))
        self.assertEqual(can.paused, 2)            # pause + resume

    def test_nrc_reported(self):
        can = _FakeCan(None)
        _uds_responder.sink = can._zlg.rx
        can._zlg._responder = _uds_responder(None, nrc=0x22)
        res = u.send_entries(can, [{"sid": 0x2E,
                                    "data": bytes([0xF0, 0x13, 0x01])}], {})
        self.assertFalse(res["ok"])
        self.assertIn("NRC=0x22", res["error"])
        self.assertIn("条件不满足", res["error"])

    def test_requirements_parsing(self):
        cfg = {"words": [
            {"did": 0xF013, "name": "IHCTypeCfg", "size": 1,
             "options": [{"raw": 0, "label": "无"},
                         {"raw": 1, "label": "自动远近光切换"},
                         {"raw": 2, "label": "自适应远光灯"}],
             "aliases": [], "selected": 0},
            {"did": 0xF028, "name": "ABSESCCtrlrCfg", "size": 1,
             "options": [{"raw": 0, "label": "无"}, {"raw": 1, "label": "科密"}],
             "aliases": [], "selected": 0},
            {"did": 0xF029, "name": "EBSESCCtrlrCfg", "size": 1,
             "options": [{"raw": 0, "label": "无"}, {"raw": 1, "label": "科密"},
                         {"raw": 2, "label": "博世"}],
             "aliases": [], "selected": 0},
            {"did": 0xF144, "name": "EgyTypCfg", "size": 1,
             "options": [{"raw": 0, "label": "纯电动（换电）"},
                         {"raw": 1, "label": "纯电动（充电）"}],
             "aliases": [], "selected": 0},
            {"did": 0xF02C, "name": "DrvTypCfg", "size": 2,
             "options": [{"raw": 0, "label": "4×2"}, {"raw": 1, "label": "6×4"}],
             "aliases": [], "selected": 0},
        ]}
        r = u.match_preconditions(
            "1.电压24v\n2.IGN ON\n3.配置字：IHCTypeCfg == 01：自动远近光切换", "", cfg)
        self.assertEqual([(x["name"], x["raw"], x["label"]) for x in r],
                         [("IHCTypeCfg", 1, "自动远近光切换")])
        r = u.match_preconditions(
            "4.配置字：ABS+ESC控制器ABSESCCtrlrCfg==01:科密 或EBSESCCtrlrCfg==02:博世",
            "", cfg)
        self.assertEqual([(x["name"], x["raw"]) for x in r],
                         [("ABSESCCtrlrCfg", 1), ("EBSESCCtrlrCfg", 2)])
        # 取反 → 选不在排除集合内的值
        r = u.match_preconditions("4.配置字：EgyTypCfg ≠0或2", "", cfg)
        self.assertEqual(r[0]["raw"], 1)
        # 16位 DID
        r = u.match_preconditions("4.配置字DrvTypCfg==0x0001:6×4", "", cfg)
        self.assertEqual(r[0]["raw"], 1)
        self.assertEqual(r[0]["size"], 2)
        # 步骤兜底(前提无配置字)
        r = u.match_preconditions("1.电压24v", "1.配置字：\nDrvTypCfg==01：6×4", cfg)
        self.assertEqual(r[0]["raw"], 1)
        # 信号定义行不误匹配
        r = u.match_preconditions("3.信号定义：CCU_ReFogLampSt，0x18F349D0", "", cfg)
        self.assertEqual(r, [])

    def test_build_entries_for_requirements(self):
        cfg = {"prelude": [{"sid": "10", "request": "03"}],
               "words": [{"did": 0xF013, "name": "IHCTypeCfg", "size": 1,
                          "options": [{"raw": 1, "label": "自动"}],
                          "selected": 1}]}
        reqs = [{"name": "IHCTypeCfg", "did": 0xF013, "raw": 2,
                 "size": 1, "label": "自适应"}]
        entries = u.build_entries_for_requirements(reqs, cfg)
        self.assertEqual(entries[0]["sid"], 0x10)
        self.assertEqual(entries[1]["sid"], 0x2E)
        self.assertEqual(entries[1]["data"], bytes([0xF0, 0x13, 0x02]))


class TestConfirmPromptUds(unittest.TestCase):
    """run_manager: 子进程输出"配置字判定" → confirm_kind='uds' 弹窗"""

    def test_uds_prompt_parsed(self):
        from run_manager import RunManager, RunRequest
        import runtime as rt
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        try:
            from tests.test_core import FakeProc
        except Exception:                         # noqa: BLE001
            FakeProc = None
        if FakeProc is None:
            self.skipTest("FakeProc 不可用")

        def fake_spawn(req):
            p = FakeProc([
                "★★★★★★★★★★★★",
                "★ 配置字: 用例 X-1 名称 — 前提涉及配置字, 需要先下发配置字",
                "★ 配置字: IHCTypeCfg DID=0xF013 值=0x01 (自动远近光切换)",
                "★ 配置字判定: y=下发配置字并继续  n=跳过不下发  s=停止测试",
            ])
            return p

        rm._spawn = fake_spawn
        rm.submit(RunRequest(run_id=rm.new_run_id(), project_id="p",
                             owner_id="A", owner_label="Alice"))
        s = {}
        for _ in range(60):
            s = rm.snapshot("A", 0)
            if s["confirm_prompt"]:
                break
            time.sleep(0.05)
        self.assertEqual(s["confirm_kind"], "uds")
        self.assertIn("IHCTypeCfg", s["confirm_prompt"])
        self.assertIn("0xF013", s["confirm_prompt"])
        if rm.proc is not None:
            rm.proc.release.set()
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        rm.shutdown()


class TestCanSessionHolderUds(unittest.TestCase):
    """CanSession.uds_send: ZLG持有子进程协议(JSON行命令 → @@UDS_RESULT@@)"""

    def test_holder_uds_roundtrip(self):
        import sys as _sys
        import runtime as rt
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        fake = (
            "import sys, json\n"
            "sys.stdin.readline()\n"
            "print('OK', flush=True)\n"
            "for line in sys.stdin:\n"
            "    line = line.strip()\n"
            "    if not line: continue\n"
            "    cmd = json.loads(line)\n"
            "    if cmd.get('cmd') == 'uds_send':\n"
            "        n = len(cmd.get('entries') or [])\n"
            "        res = {'ok': True, 'results': [{'ok': True, 'sid': 46} for _ in range(n)], 'error': ''}\n"
            "        print('@@UDS_RESULT@@' + json.dumps(res), flush=True)\n"
        )
        cs._holder_cmd = lambda: [_sys.executable, "-c", fake]
        try:
            self.assertTrue(cs.connect(iface="zlg", ch="0", bitrate="500000",
                                       dbitrate="")["ok"])
            res = cs.uds_send([{"sid": 0x2E, "data": b"\xf0\x13\x01"}], {})
            self.assertTrue(res["ok"], res)
            self.assertEqual(len(res["results"]), 1)
        finally:
            cs.disconnect()

    def test_uds_send_when_disconnected(self):
        import runtime as rt
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        res = cs.uds_send([{"sid": 0x10, "data": b"\x03"}], {})
        self.assertFalse(res["ok"])
        self.assertIn("CAN 未连接", res["error"])


class TestAskSendConfigWords(unittest.TestCase):
    """main._ask_send_config_words: 前提配置字匹配 / 弹窗期间暂停 / 下发 / 跳过 / 停止"""

    def _cfg(self):
        return {"enabled": True, "prelude": [{"sid": "10", "request": "03"}],
                "can": {}, "words": [
                    {"did": 0xF013, "name": "IHCTypeCfg", "size": 1,
                     "options": [{"raw": 0, "label": "无"},
                                 {"raw": 1, "label": "自动"}],
                     "aliases": [], "selected": 0, "enabled": True}]}

    def test_confirm_pauses_tx_and_sends_on_y(self):
        import main as M
        calls = {"pause": 0, "resume": 0, "sent": []}
        def fake_send(can_tx, entries, can_cfg, log_fn=None, security=None):
            calls["sent"] = entries
            calls["security"] = security
            return {"ok": True, "results": [{"ok": True} for _ in entries]}
        orig = u.send_entries
        u.send_entries = fake_send
        try:
            c = {"case_id": "X-1", "name": "n",
                 "pre": "1.电压24v\n3.配置字：IHCTypeCfg == 01：自动",
                 "steps": []}
            st = [None]
            ok = M._ask_send_config_words(
                c, self._cfg(), object(),
                pause_tx=lambda: calls.__setitem__("pause", calls["pause"] + 1),
                resume_tx=lambda: calls.__setitem__("resume", calls["resume"] + 1),
                sent_state=st, log_fn=lambda *a: None,
                read_line=lambda timeout, stop: "y")
            self.assertTrue(ok)
            self.assertEqual(calls["pause"], 1)     # 弹窗确认期间暂停
            self.assertEqual(calls["resume"], 1)
            self.assertEqual(len(calls["sent"]), 2)  # 10 03 + 2E F0 13 01
            self.assertEqual(calls["sent"][1]["data"], bytes([0xF0, 0x13, 0x01]))
            self.assertIsNotNone(st[0])
            # 相同配置字再次出现 → 不弹窗不下发
            ok2 = M._ask_send_config_words(
                c, self._cfg(), object(),
                pause_tx=lambda: calls.__setitem__("pause", calls["pause"] + 1),
                resume_tx=lambda: calls.__setitem__("resume", calls["resume"] + 1),
                sent_state=st, log_fn=lambda *a: None,
                read_line=lambda timeout, stop: (_ for _ in ()).throw(
                    AssertionError("不应再次弹窗")))
            self.assertTrue(ok2)
            self.assertEqual(calls["pause"], 1)
        finally:
            u.send_entries = orig

    def test_skip_and_stop(self):
        import main as M
        c = {"case_id": "X-2", "name": "n",
             "pre": "3.配置字：IHCTypeCfg == 01", "steps": []}
        sent = []
        orig = u.send_entries
        u.send_entries = lambda *a, **k: sent.append(1) or {"ok": True}
        try:
            # n=跳过: 恢复发送但不下发
            ok = M._ask_send_config_words(c, self._cfg(), object(),
                                          pause_tx=lambda: None,
                                          resume_tx=lambda: None,
                                          sent_state=[None],
                                          log_fn=lambda *a: None,
                                          read_line=lambda t, s: "n")
            self.assertTrue(ok)
            self.assertEqual(sent, [])
            # s=停止: 返回 False
            ok2 = M._ask_send_config_words(c, self._cfg(), object(),
                                           pause_tx=lambda: None,
                                           resume_tx=lambda: None,
                                           sent_state=[None],
                                           log_fn=lambda *a: None,
                                           read_line=lambda t, s: "s")
            self.assertFalse(ok2)
        finally:
            u.send_entries = orig


class TestSecurityAccess(unittest.TestCase):
    """0x27 Seed/Key 安全访问解锁 + 步骤级配置字解析 + 自动确认"""

    def _cfg_with_drv(self):
        return {
            "enabled": True, "prelude": [{"sid": "10", "request": "03"}],
            "can": {}, "security": {"enabled": True, "level": 1,
                                    "dll_path": u.DEFAULT_SEEDKEY_DLL,
                                    "variant": ""},
            "words": [
                {"did": 0xF015, "name": "TireMonTypeCfg", "size": 1,
                 "options": [{"raw": 0, "label": "2个轮胎"},
                             {"raw": 1, "label": "4个轮胎"},
                             {"raw": 2, "label": "6个轮胎"},
                             {"raw": 3, "label": "10个轮胎"}],
                 "aliases": [], "selected": 3, "enabled": True},
                {"did": 0xF02C, "name": "DrvTypCfg", "size": 2,
                 "options": [{"raw": 0, "label": "4×2"},
                             {"raw": 1, "label": "6×4"}],
                 "aliases": [], "selected": 1, "enabled": True},
            ]}

    def test_step_requirements_parsing(self):
        """步骤文本中的 'TireMonTypeCfg =02 && DrvTypCfg =0x0000' 正确解析(不串值)"""
        cfg = self._cfg_with_drv()
        r = u.match_step_requirements(
            "1.配置TPMS胎压监测：TireMonTypeCfg =02 && DrvTypCfg =0x0000:4×2", cfg)
        self.assertEqual([(x["name"], x["raw"]) for x in r],
                         [("TireMonTypeCfg", 2), ("DrvTypCfg", 0)])
        r = u.match_step_requirements(
            "3.配置TPMS胎压监测：TireMonTypeCfg =03 && DrvTypCfg =0x0001:6×4", cfg)
        self.assertEqual([(x["name"], x["raw"]) for x in r],
                         [("TireMonTypeCfg", 3), ("DrvTypCfg", 1)])
        self.assertEqual(u.match_step_requirements("1.仪表上电", cfg), [])

    def test_security_unlock_and_2e(self):
        """首个 0x2E 前自动 0x27 请求Seed→计算Key→发送Key, 再写配置字"""
        can = _FakeCan(None)
        _uds_responder.sink = can._zlg.rx
        state = {"mf": None, "total": 0}

        def resp(arb, data):
            if arb != 0x18DA17FA or not data:
                return
            pci = data[0] & 0xF0
            if pci == 0x10:
                state["total"] = ((data[0] & 0x0F) << 8) | data[1]
                state["mf"] = bytearray(data[2:8])
                can._zlg.rx.append((0x18DAFA17,
                                    bytes([0x30, 0x00, 0x00]) + b"\xAA" * 5))
                return
            if pci == 0x20:
                state["mf"].extend(data[1:8])
                if len(state["mf"]) < state["total"]:
                    return
                req = bytes(state["mf"][:state["total"]])
                state["mf"] = None
            elif pci == 0x00:
                ln = data[0] & 0x0F
                req = bytes(data[1:1 + ln])
            else:
                return
            if req[0] == 0x27 and req[1] == 0x01:
                r = bytes([0x67, 0x01]) + bytes.fromhex("1122334455667788")
            elif req[0] == 0x27 and req[1] == 0x02:
                r = bytes([0x67, 0x02])
            elif req[0] == 0x2E:
                r = bytes([0x6E, req[1], req[2]])
            else:
                r = bytes([0x7F, req[0], 0x11])
            payload = bytes([len(r)]) + r
            payload = payload + b"\xAA" * (8 - len(payload))
            can._zlg.rx.append((0x18DAFA17, payload))

        can._zlg._responder = resp
        res = u.send_entries(
            can, [{"sid": 0x2E, "data": bytes([0xF0, 0x15, 0x02]),
                   "remark": "TireMonTypeCfg"}],
            {"request_id": 0x18DA17FA, "response_id": 0x18DAFA17,
             "timeout_ms": 2000},
            security=self._cfg_with_drv()["security"])
        self.assertTrue(res["ok"], res)
        reqs = [r.get("request") for r in res["results"]]
        self.assertTrue(any(r.startswith("27 02") for r in reqs), reqs)
        self.assertTrue(any(r.startswith("2E F0 15 02") for r in reqs), reqs)

    def test_security_missing_dll_reports_error(self):
        can = _FakeCan(None)
        _uds_responder.sink = can._zlg.rx
        can._zlg._responder = _uds_responder(None)   # 0x27 01 → 正响应(seed=
        # 构造: 0x27 01 响应需含 seed, 用自定义应答
        def resp(arb, data):
            if arb != 0x18DA17FA or not data or (data[0] & 0xF0) != 0x00:
                return
            ln = data[0] & 0x0F
            req = data[1:1 + ln]
            r = bytes([0x67, 0x01]) + bytes([1, 2, 3, 4, 5, 6, 7, 8]) \
                if req[0] == 0x27 else bytes([0x6E, req[1], req[2]])
            payload = bytes([len(r)]) + r
            payload = payload + b"\xAA" * (8 - len(payload))
            can._zlg.rx.append((0x18DAFA17, payload))
        # 注意: _FakeZlg 的 responder 收到 send 时决定 rx 写入; 这里替换 rx 逻辑
        class Zlg2(_FakeZlg):
            def send(self, arb_id, data, extended=True):
                self.sent.append((arb_id, bytes(data)))
                resp(arb_id, bytes(data))
                return True
        can._zlg = Zlg2(None)
        res = u.send_entries(
            can, [{"sid": 0x2E, "data": bytes([0xF0, 0x15, 0x02])}],
            {"request_id": 0x18DA17FA, "response_id": 0x18DAFA17,
             "timeout_ms": 300},
            security={"enabled": True, "level": 1,
                      "dll_path": "lib/not_exist_seedkey.dll"})
        self.assertFalse(res["ok"])
        self.assertIn("Seed/Key", res["error"])


class TestAutoConfirm(unittest.TestCase):
    """runner 自动确认: 取消'是否符合'人工验证弹窗"""

    def test_auto_confirm_skips_step_and_case_prompt(self):
        from runner import PopupTestRunner, CaseResult
        class FakeCan:
            def enable_only(self, names, reset=True):
                pass
            def pause(self):
                pass
            def resume(self):
                pass
            registered = []
        called = []
        runner = PopupTestRunner(
            FakeCan(), None, {"step_interval_ms": 0}, manual=True,
            case_confirm=True,
            case_confirm_cb=lambda *a: called.append("cb") or "pass",
            auto_confirm=True)
        runner._ask_yn = lambda: (_ for _ in ()).throw(
            AssertionError("自动确认不应弹出人工确认"))
        cr = CaseResult(case_id="X-1", name="n", case_type="N", level="P0")
        steps = [{"op": "wait", "action": "1.人工验证点", "duration_ms": 1,
                  "expect": "1.亮", "manual": True}]
        runner.run_case(cr, steps)
        self.assertEqual(called, [])              # 未调用用例级人工回调
        self.assertTrue(cr.passed)
        self.assertIn("自动确认", cr.steps[0].detail)
        self.assertEqual(cr.steps[-1].detail,
                         "自动确认: 跳过人工用例级判定弹窗(自动通过)")

    def test_auto_confirm_off_still_prompts(self):
        from runner import PopupTestRunner, CaseResult
        class FakeCan:
            def enable_only(self, names, reset=True):
                pass
            def pause(self):
                pass
            def resume(self):
                pass
            registered = []
        asked = []
        runner = PopupTestRunner(
            FakeCan(), None, {"step_interval_ms": 0}, manual=True,
            auto_confirm=False)
        runner._ask_yn = lambda: asked.append("yn") or "y"
        cr = CaseResult(case_id="X-2", name="n", case_type="N", level="P0")
        runner.run_case(cr, [{"op": "wait", "action": "1.人工验证点",
                              "duration_ms": 1, "expect": "1.亮",
                              "manual": True}])
        self.assertEqual(asked, ["yn"])
        self.assertTrue(cr.passed)


if __name__ == "__main__":
    unittest.main()

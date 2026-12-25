# -*- coding: utf-8 -*-
"""用例"或"关系拆开分别执行 / 步骤间隔0.5s / 判定后等待1~2s"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import project_profile as pp
import conversion as cv


class TestOrSplit(unittest.TestCase):
    """用例步骤中的"或"关系 → 拆开, 各分支分别执行一次"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_or_")
        self.prof = pp.create_project(self.tmp, "or", "OR")
        matrix = {"messages": {
            "M1": {"msg_id": "0x18F34ED0", "cycle_ms": 100, "dlc": 8,
                   "signals": {
                       "CCU_DrvrSeatBltRmn": {"start_bit": 0, "length": 2,
                                              "scale": 1, "offset": 0, "init": 0},
                       "CCU_PassSeatBltRmn": {"start_bit": 2, "length": 2,
                                              "scale": 1, "offset": 0, "init": 0}}},
            "M2": {"msg_id": "0x18FE4F0B", "cycle_ms": 100, "dlc": 8,
                   "signals": {"ABS_ESC_VDCInfoSig": {
                       "start_bit": 0, "length": 2, "scale": 1, "offset": 0,
                       "init": 0}}},
            "M3": {"msg_id": "0x18F0010B", "cycle_ms": 100, "dlc": 8,
                   "signals": {"ABS_AsrOffRoadSwt": {
                       "start_bit": 0, "length": 2, "scale": 1, "offset": 0,
                       "init": 0}}}},
            "signal_index": {"CCU_DrvrSeatBltRmn": "M1",
                             "CCU_PassSeatBltRmn": "M1",
                             "ABS_ESC_VDCInfoSig": "M2",
                             "ABS_AsrOffRoadSwt": "M3"}}
        pp.register_matrix(self.prof, "m.json", json.dumps(matrix).encode())
        self.prof = pp.load_project("or", self.tmp, refresh=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _import(self, rows):
        import openpyxl
        import yaml
        from xlsx_importer import import_xlsx
        xlsx = os.path.join(self.tmp, "or.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果"])
        for r in rows:
            ws.append(r)
        wb.save(xlsx)
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx)
        return yaml.safe_load(open(r["yaml"], encoding="utf-8"))["cases"]

    def test_signal_or_split_each_executed(self):
        pre = ("1.电压24v\n3.信号定义：CCU_DrvrSeatBltRmn，0x18F34ED0，"
               "周期100ms\nCCU_PassSeatBltRmn，0x18F34ED0，周期100ms")
        cases = self._import([
            ["T-1", "R1", "N", "安全带", "", pre, "P0",
             "1.当CCU_DrvrSeatBltRmn =0x1 或 CCU_PassSeatBltRmn=0x1",
             "1.点亮安全带未系指示灯"]])
        steps = cases[0]["steps"]
        self.assertEqual(len(steps), 2)
        self.assertEqual([(s["signal"], s["value"]) for s in steps],
                         [("CCU_DrvrSeatBltRmn", 1), ("CCU_PassSeatBltRmn", 1)])
        self.assertFalse(any("或" in s["action"] for s in steps))  # 已拆开

    def test_or_timeout_split_per_message_id(self):
        pre = ("1.电压24v\n3.信号定义：ABS_ESC_VDCInfoSig，0x18FE4F0B，"
               "周期100ms\nABS_AsrOffRoadSwt，0x18F0010B，周期100ms")
        cases = self._import([
            ["T-2", "R2", "A", "信号丢失", "", pre, "P0",
             "1.ABS_ESC_VDCInfoSig = 0x1 && ABS_AsrOffRoadSwt = 0x1\n"
             "2.报文0x18FE4F0B或者18F0010B超时≥ 1000ms",
             "1.点亮指示灯\n2.指示灯熄灭"]])
        steps = cases[0]["steps"]
        stop = [s for s in steps if s["op"] == "stop_tx"]
        self.assertEqual([s["msg"] for s in stop],
                         ["MSG_18FE4F0B", "MSG_18F0010B"])  # 两报文各停发一次
        self.assertIn("18F0010B", stop[1]["action"])

    def test_neq_or_split(self):
        pre = ("1.电压24v\n3.信号定义：ABS_ESC_VDCInfoSig，0x18FE4F0B，"
               "周期100ms\nABS_AsrOffRoadSwt，0x18F0010B，周期100ms")
        cases = self._import([
            ["T-3", "R3", "N", "取消", "", pre, "P0",
             "2.ABS_ESC_VDCInfoSig ≠1 或者ABS_AsrOffRoadSwt≠1",
             "2.指示灯熄灭"]])
        steps = cases[0]["steps"]
        self.assertEqual([(s["signal"], s["value"]) for s in steps],
                         [("ABS_ESC_VDCInfoSig", 0), ("ABS_AsrOffRoadSwt", 0)])

    def test_config_word_or_not_split(self):
        """配置字备选(不可模拟)不拆, 仍按单步处理"""
        pre = "1.电压24v\n3.信号定义：ABS_ESC_VDCInfoSig，0x18FE4F0B，周期100ms"
        cases = self._import([
            ["T-4", "R4", "N", "配置字", "", pre, "P0",
             "1.配置字ABSESCCtrlrCfg==01 或者EBSESCCtrlrCfg==01 时："
             "ABS_ESC_VDCInfoSig = 0x1",
             "1.点亮指示灯"]])
        steps = cases[0]["steps"]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["signal"], "ABS_ESC_VDCInfoSig")

    def test_simultaneous_timeout_not_split(self):
        """'同时超时' 不拆(两个报文一起停发)"""
        pre = "1.电压24v\n3.信号定义：ABS_ESC_VDCInfoSig，0x18FE4F0B，周期100ms"
        cases = self._import([
            ["T-5", "R5", "A", "同时超时", "", pre, "P0",
             "1.报文0x18FE4F0B或者0x18F0010B同时超时≥ 1000ms",
             "1.熄灭"]])
        steps = cases[0]["steps"]
        self.assertEqual(len([s for s in steps if s["op"] == "stop_tx"]), 1)


class TestStepIntervalAndConfirmDelay(unittest.TestCase):
    """步骤间等待默认0.5s; 判定提交后等待1~2s再执行下一个"""

    def test_defaults_from_config(self):
        from runner import PopupTestRunner
        can = type("C", (), {"enable_only": lambda self, n, reset=True: None,
                             "tx_signal": lambda self, *a: None,
                             "registered": []})()
        r = PopupTestRunner(can, None, {}, manual=True)
        self.assertEqual(r.step_interval_s, 0.5)
        self.assertEqual(r.confirm_after_s, 1.5)

    def test_confirm_after_wait_applied(self):
        from runner import PopupTestRunner, CaseResult
        waits = []
        can = type("C", (), {"enable_only": lambda self, n, reset=True: None,
                             "tx_signal": lambda self, *a: None,
                             "registered": []})()
        r = PopupTestRunner(can, None, {"step_interval_ms": 0,
                                        "confirm_after_ms": 1500},
                            manual=True, case_confirm=True,
                            case_confirm_cb=lambda *a: "pass")
        r._sleep_interruptible = lambda s: waits.append(s)
        cr = CaseResult(case_id="X-1", name="n", case_type="N", level="P0")
        r.run_case(cr, [{"op": "tx", "action": "1.发", "msg": "M",
                         "signal": "S", "value": 1, "expect": "1.亮"}])
        self.assertEqual(waits, [1.5])

    def test_confirm_after_wait_skipped_on_stop(self):
        from runner import PopupTestRunner, CaseResult
        waits = []
        can = type("C", (), {"enable_only": lambda self, n, reset=True: None,
                             "tx_signal": lambda self, *a: None,
                             "registered": []})()
        r = PopupTestRunner(can, None, {"step_interval_ms": 0,
                                        "confirm_after_ms": 1500},
                            manual=True, case_confirm=True,
                            case_confirm_cb=lambda *a: "stop")
        r._sleep_interruptible = lambda s: waits.append(s)
        cr = CaseResult(case_id="X-2", name="n", case_type="N", level="P0")
        r.run_case(cr, [{"op": "tx", "action": "1.发", "msg": "M",
                         "signal": "S", "value": 1, "expect": "1.亮"}])
        self.assertEqual(waits, [])


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""IC_AUTOTEST 核心模块单元测试(stdlib unittest, 不依赖硬件/真实项目数据)

运行: python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import runtime as rt                      # noqa: E402
import project_profile as pp              # noqa: E402
import conversion as cv                   # noqa: E402
from case_store import ProjectStore       # noqa: E402
from signal_overrides import OverridesStore, load_overrides  # noqa: E402
from run_manager import LogBuffer, RunManager, RunRequest    # noqa: E402


class TestRuntime(unittest.TestCase):
    def test_atomic_write_and_sanitize(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.txt")
            rt.atomic_write_text(p, "hello")
            self.assertEqual(open(p, encoding="utf-8").read(), "hello")
            self.assertEqual(rt.sanitize_upload_name("../../evil.xlsx"), "evil.xlsx")
            self.assertEqual(rt.sanitize_upload_name("..\\..\\evil\\x.xlsx"), "x.xlsx")
            self.assertEqual(rt.sanitize_upload_name(""), "upload.bin")
            self.assertEqual(rt.sanitize_upload_name("用例 v3.7.xlsx"), "用例 v3.7.xlsx")

    def test_deep_merge(self):
        a = {"x": 1, "n": {"a": 1, "b": 2}}
        b = {"n": {"b": 3, "c": 4}, "y": 5}
        m = rt.deep_merge(a, b)
        self.assertEqual(m, {"x": 1, "n": {"a": 1, "b": 3, "c": 4}, "y": 5})
        self.assertEqual(a["n"]["b"], 2)

    def test_prune_reports(self):
        with tempfile.TemporaryDirectory() as d:
            shots = os.path.join(d, "shots")
            os.makedirs(shots)
            for i, stamp in enumerate(["20260101_000001", "20260102_000002",
                                       "20260103_000003"]):
                for ext in ("md", "json", "html"):
                    with open(os.path.join(d, f"report_{stamp}.{ext}"), "w") as f:
                        f.write("x")
                shot = f"case{i}_s1_ok.png"
                with open(os.path.join(shots, shot), "w") as f:
                    f.write("img")
                with open(os.path.join(d, f"report_{stamp}.json"), "w") as f:
                    json.dump({"results": [{"evidence": {"shots_manifest": [
                        {"path": "shots/" + shot}]}}]}, f)
            removed = rt.prune_reports(d, keep_last=2, max_total_mb=0)
            self.assertTrue(os.path.exists(os.path.join(d, "report_20260103_000003.json")))
            self.assertFalse(os.path.exists(os.path.join(d, "report_20260101_000001.json")))
            self.assertFalse(os.path.exists(os.path.join(shots, "case0_s1_ok.png")))
            self.assertTrue(os.path.exists(os.path.join(shots, "case2_s1_ok.png")))
            self.assertTrue(removed)


class TestConversion(unittest.TestCase):
    META = {"scale": 0.1, "offset": -40.0, "length": 12, "signed": False,
            "unit": "℃", "min": -40.0, "max": 85.0}

    def test_threshold_ops(self):
        m = self.META
        self.assertEqual(cv.resolve_threshold(m, "＞", 85, "℃"), (85.1, "ok"))
        self.assertEqual(cv.resolve_threshold(m, ">", 85, "℃"), (85.1, "ok"))
        self.assertEqual(cv.resolve_threshold(m, "≥", 85, "℃"), (85.0, "ok"))
        self.assertEqual(cv.resolve_threshold(m, "<", 0, "℃"), (-0.1, "ok"))
        self.assertEqual(cv.resolve_threshold(m, "≤", -40, "℃"), (-40.0, "ok"))
        # 单位不匹配
        val, reason = cv.resolve_threshold(m, ">", 85, "V")
        self.assertIsNone(val)
        self.assertEqual(reason, "unit_mismatch")
        # 无符号0起始: <0 不可表示
        m2 = {"scale": 1, "offset": 0, "length": 8, "signed": False}
        val, reason = cv.resolve_threshold(m2, "<", 0)
        self.assertIsNone(val)
        self.assertEqual(reason, "threshold_unrepresentable")
        # 有符号: <0 可表示
        m3 = {"scale": 1, "offset": 0, "length": 8, "signed": True}
        self.assertEqual(cv.resolve_threshold(m3, "<", 0), (-1, "ok"))
        # 超位宽范围
        val, reason = cv.resolve_threshold(m2, ">", 300)
        self.assertIsNone(val)
        self.assertEqual(reason, "threshold_unrepresentable")

    def test_parse_quantity(self):
        self.assertEqual(cv.parse_quantity("85℃"), (85.0, "℃"))
        self.assertEqual(cv.parse_quantity("-40"), (-40.0, ""))


class TestProjectProfile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_registry_and_create_switch(self):
        reg = pp.ensure_registry(self.tmp)
        self.assertEqual(reg["active"], pp.LEGACY_PROJECT_ID)
        prof = pp.load_project(None, self.tmp)
        self.assertEqual(prof.storage_mode, "legacy")
        self.assertEqual(prof.id, pp.LEGACY_PROJECT_ID)
        p2 = pp.create_project(self.tmp, "proj_a", "项目A")
        self.assertEqual(p2.storage_mode, "project")
        self.assertEqual(p2.module_whitelist, [])
        pp.set_active_project(self.tmp, "proj_a")
        self.assertEqual(pp.get_active_project_id(self.tmp), "proj_a")
        ids = {p["id"] for p in pp.list_projects(self.tmp)}
        self.assertEqual(ids, {pp.LEGACY_PROJECT_ID, "proj_a"})
        with self.assertRaises(ValueError):
            pp.create_project(self.tmp, "proj_a")
        with self.assertRaises(ValueError):
            pp.create_project(self.tmp, "../bad")

    def test_matrix_json_and_message_defs(self):
        prof = pp.create_project(self.tmp, "proj_m", "M")
        matrix = {"messages": {"AC1": {
            "msg_id": "0x18FF0F19", "cycle_ms": 100, "dlc": 8,
            "signals": {"CCU_ExtAmbT": {"start_bit": 24, "length": 12,
                                        "scale": 0.1, "offset": -40,
                                        "init": 0}}}},
            "signal_index": {"CCU_ExtAmbT": "AC1"}}
        stats = pp.register_matrix(prof, "m.json",
                                   json.dumps(matrix).encode())
        self.assertEqual(stats["messages"], 1)
        prof = pp.load_project("proj_m", self.tmp, refresh=True)
        defs = pp._raw_msgdefs(prof)
        self.assertIn("MSG_18FF0F19", defs)
        self.assertIn("CCU_ExtAmbT", defs["MSG_18FF0F19"]["signals"])
        meta = pp.signal_meta(prof, "MSG_18FF0F19", "CCU_ExtAmbT")
        self.assertEqual(meta["length"], 12)
        my = pp.resolve_message_yaml(prof, "MSG_18FF0F19")
        self.assertEqual(my["msg_id"], "0x18FF0F19")

    def test_aliases(self):
        prof = pp.create_project(self.tmp, "proj_al", "AL")
        open(prof.aliases_path, "w", encoding="utf-8").write(
            "aliases:\n  MySig: {signal: RealSig, msg_id: '0x18F345D0'}\n"
            "  Short: {signal: LongName}\n")
        al = pp.load_aliases(prof)
        self.assertEqual(al["MySig"], ("RealSig", "0x18F345D0"))
        self.assertEqual(al["Short"], ("LongName", ""))


class TestCaseStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_store_")
        self.prof = pp.create_project(self.tmp, "p", "P")
        cases = {"cases": [
            {"case_id": "M-001", "name": "功能A", "module": "模块M", "type": "N",
             "level": "P0", "steps": [
                 {"op": "tx", "action": "1.发送X = 1", "msg": "MSG_18FF0F19",
                  "signal": "S1", "value": 1, "expect": "1.亮"}]},
            {"case_id": "M-002", "name": "功能A--变体", "module": "模块M", "type": "N",
             "level": "P1", "steps": [
                 {"op": "tx", "action": "1.发送X = 2", "msg": "MSG_18FF0F19",
                  "signal": "S1", "value": 2, "expect": "2.灭"}]},
            {"case_id": "N-001", "name": "功能B", "module": "模块N", "type": "N",
             "level": "P0", "steps": [
                 {"op": "wait", "action": "1.观察", "duration_ms": 10,
                  "expect": "1.正常"}]},
        ]}
        import yaml
        os.makedirs(self.prof.cases_dir, exist_ok=True)
        yaml.safe_dump(cases, open(os.path.join(self.prof.cases_dir,
                                                "imported_20260101_000000.yaml"),
                                   "w", encoding="utf-8"), allow_unicode=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_index_and_cache_invalidation(self):
        store = ProjectStore(self.prof, OverridesStore(self.prof.overrides_path))
        mods = store.modules()
        self.assertEqual({m["module"] for m in mods}, {"模块M", "模块N"})
        det = store.module_detail("模块M")
        self.assertEqual(det["total"], 2)
        self.assertEqual(len(det["groups"]), 1)        # "功能A" 与 "功能A--变体" 同组
        self.assertEqual(det["groups"][0]["cases"][1]["variant"], "变体")
        idx1 = store.snapshot()
        idx2 = store.snapshot()
        self.assertIs(idx1, idx2)                       # 命中缓存
        # override 后失效并生效
        store.overrides.set("M-001", [{"index": 1, "msg": "MSG_18FF0F19",
                                       "signal": "S1", "value": 99}])
        store.invalidate()
        det2 = store.module_detail("模块M")
        c = det2["groups"][0]["cases"][0]
        self.assertTrue(c["overridden"])
        self.assertEqual(c["steps"][0]["value"], 99)
        # 生成临时用例集
        path, n = store.build_selected_yaml(case_ids=["M-001", "M-002"])
        self.assertEqual(n, 2)
        self.assertTrue(os.path.isfile(path))
        self.assertIn("runtime", path)
        # 通过后自动运行下一条: 从所选用例起, 按模块显示顺序取到模块末尾
        self.assertEqual(store.remaining_from("M-001"), ["M-001", "M-002"])
        self.assertEqual(store.remaining_from("M-002"), ["M-002"])
        self.assertEqual(store.remaining_from("N-001"), ["N-001"])
        self.assertEqual(store.remaining_from("NO-SUCH"), ["NO-SUCH"])


class TestImportThreshold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_imp_")
        self.prof = pp.create_project(self.tmp, "pi", "PI")
        matrix = {"messages": {"AC1": {
            "msg_id": "0x18FF0F19", "cycle_ms": 100, "dlc": 8,
            "signals": {"CCU_ExtAmbT": {"start_bit": 24, "length": 12,
                                        "scale": 0.1, "offset": -40,
                                        "init": 0}}}},
            "signal_index": {"CCU_ExtAmbT": "AC1"}}
        pp.register_matrix(self.prof, "m.json", json.dumps(matrix).encode())
        self.prof = pp.load_project("pi", self.tmp, refresh=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_xlsx(self, path):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果"])
        ws.append(["T-001", "R1", "N", "温度阈值测试", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 0xFFF\n2.模拟发送CCU_ExtAmbT ＞ 85℃",
                   "1.显示--\n2.显示--"])
        ws.append(["T-002", "R2", "N", "人工用例", "", "", "P0",
                   "1.按OK键", "1.弹窗消失"])
        wb.save(path)

    def test_threshold_precheck_and_archive(self):
        from xlsx_importer import import_xlsx
        xlsx = os.path.join(self.tmp, "cases.xlsx")
        self._make_xlsx(xlsx)
        # 预置两份旧快照, keep_snapshots=1 → 归档
        for stamp in ("20250101_000001", "20250101_000002"):
            open(os.path.join(self.prof.cases_dir,
                              f"imported_{stamp}.yaml"), "w").write("cases: []\n")
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx,
                        archive_dir=self.prof.archive_dir, keep_snapshots=1,
                        precheck_dir=self.prof.precheck_dir)
        self.assertEqual(r["imported"], 2)
        self.assertTrue(os.path.isfile(r["precheck_path"]))
        self.assertTrue(r["archived"])
        import yaml
        data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
        c1 = [c for c in data["cases"] if c["name"] == "温度阈值测试"][0]
        vals = [(s["op"], s.get("value")) for s in c1["steps"]]
        self.assertEqual(vals[0], ("tx", 369.5))
        self.assertEqual(vals[1][0], "tx")
        self.assertAlmostEqual(vals[1][1], 85.1, places=6)
        c2 = [c for c in data["cases"] if c["name"] == "人工用例"][0]
        self.assertEqual(c2["steps"][0]["op"], "wait")
        reasons = {it["reason"] for it in r["precheck"]["items"]}
        self.assertIn("manual_point", reasons)
        # 历史快照被归档, 只剩最新一份
        left = [f for f in os.listdir(self.prof.cases_dir)
                if f.startswith("imported_")]
        self.assertEqual(len(left), 1)
        self.assertTrue(os.listdir(self.prof.archive_dir))


class FakeProc:
    """测试用假子进程: 输出完脚本行后阻塞, 直到测试调用 release() 才退出"""
    def __init__(self, lines):
        import threading
        self._lines = list(lines)
        self.stdin = FakePipe()
        self.stdout = self
        self.pid = 0
        self.returncode = 0
        self.release = threading.Event()

    def readline(self):
        if self._lines:
            return (self._lines.pop(0) + "\n").encode("utf-8")
        self.release.wait(timeout=5)
        return b""

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


class FakePipe:
    def __init__(self):
        self.written = []

    def write(self, b):
        self.written.append(b.decode())

    def flush(self):
        pass


class TestRunManager(unittest.TestCase):
    def test_log_buffer_seq_and_reset(self):
        lb = LogBuffer(maxlen=5)
        for i in range(3):
            lb.push(f"L{i}")
        lines, nxt, reset = lb.snapshot(0)
        self.assertEqual(lines, ["L0", "L1", "L2"])
        self.assertEqual(nxt, 3)
        self.assertFalse(reset)
        lb.push("L3")
        lines, nxt, reset = lb.snapshot(nxt)
        self.assertEqual(lines, ["L3"])
        self.assertEqual(nxt, 4)
        for i in range(10):
            lb.push(f"X{i}")
        lines, nxt, reset = lb.snapshot(4)        # 已落后于缓冲区
        self.assertTrue(reset)
        self.assertEqual(len(lines), 5)
        self.assertEqual(nxt, lb._seq)

    def test_ownership_queue_and_confirm(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        made = []

        def fake_spawn(req):
            p = FakeProc(["★ 用例 C-001 名称 — 信号模拟已执行",
                          "★ 期望: 1.亮",
                          "★ 判定: p=通过(下一条)  f=失败  r=重试  s=停止",
                          "===== 结果: 1/1 用例通过 ====="])
            made.append(p)
            return p

        rm._spawn = fake_spawn
        reqA = RunRequest(run_id=rm.new_run_id(), project_id="p", owner_id="A",
                          owner_label="Alice", label="t1")
        res = rm.submit(reqA)
        self.assertEqual(res["status"], "started")
        # 等待假进程输出到用例级确认(进程保持运行, 阻塞在 release 上)
        for _ in range(40):
            if rm.confirm_prompt:
                break
            time.sleep(0.05)
        self.assertEqual(rm.confirm_kind, "case")
        # 归属: B 不能判定/停止
        resB = rm.answer("B", "p")
        self.assertEqual(resB["code"], "NOT_OWNER")
        self.assertEqual(rm.stop("B")["code"], "NOT_OWNER")
        # A 可以判定
        self.assertTrue(rm.answer("A", "p")["ok"])
        # 排队: 当前仍在运行
        reqB = RunRequest(run_id=rm.new_run_id(), project_id="p", owner_id="B",
                          owner_label="Bob", label="t2")
        resB2 = rm.submit(reqB)
        self.assertEqual(resB2["status"], "queued")
        self.assertEqual(resB2["position"], 1)
        snap = rm.snapshot("B", 0)
        self.assertEqual(len(snap["queue"]), 1)
        self.assertTrue(snap["queue"][0]["mine"])
        self.assertFalse(rm.cancel_queued("A", reqB.run_id)["ok"])  # 非本人不可取消
        self.assertTrue(rm.cancel_queued("B", reqB.run_id)["ok"])
        # 放行假进程 → 运行结束
        made[0].release.set()
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        self.assertFalse(rm.running)
        rm.shutdown()

    def test_error_surfacing(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())

        def fake_spawn(req):
            p = FakeProc([
                "10:00:01 WARNING ic_popup.zlg: 通道打开失败(第1次): "
                "ZCAN_StartCAN失败 channel=0 — 2s后重试",
                "RuntimeError: ZCAN_StartCAN失败 channel=0 | 已重试6次仍失败",
            ])
            p.returncode = 1
            p.release.set()
            return p

        rm._spawn = fake_spawn
        req = RunRequest(run_id=rm.new_run_id(), project_id="p",
                         owner_id="A", owner_label="Alice")
        rm.submit(req)
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        snap = rm.snapshot("A", 0)
        self.assertIn("ZCAN_StartCAN失败", snap["last_error"])
        self.assertEqual(snap["exit_code"], 1)
        self.assertFalse(snap["running"])
        rm.shutdown()


class TestImportTimeout(unittest.TestCase):
    """报文超时/丢失步骤 → stop_tx 自动模拟:
    ＜ 阈值 → 停发 0.6×阈值(不触发超时); ≥ 阈值 → 停发 max(阈值, 周期×15)+200ms"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_to_")
        self.prof = pp.create_project(self.tmp, "pt", "PT")
        matrix = {"messages": {
            "AC1": {"msg_id": "0x18FF0F19", "cycle_ms": 100, "dlc": 8,
                    "signals": {"CCU_ExtAmbT": {"start_bit": 24, "length": 12,
                                                "scale": 0.1, "offset": -40, "init": 0}}},
            "BMS": {"msg_id": "0x18FF30F3", "cycle_ms": 100, "dlc": 8,
                    "signals": {"BMS_BatSOC": {"start_bit": 0, "length": 8,
                                               "scale": 1, "offset": 0, "init": 0}}}},
            "signal_index": {"CCU_ExtAmbT": "AC1", "BMS_BatSOC": "BMS"}}
        pp.register_matrix(self.prof, "m.json", json.dumps(matrix).encode())
        self.prof = pp.load_project("pt", self.tmp, refresh=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_xlsx(self, path, rows):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果"])
        for r in rows:
            ws.append(r)
        wb.save(path)

    def test_timeout_conversion(self):
        from xlsx_importer import import_xlsx
        xlsx = os.path.join(self.tmp, "to.xlsx")
        self._make_xlsx(xlsx, [
            ["T-1", "R1", "N", "温度信号丢失", "", "1.电压24v\n2.IGN ON\n3.信号定义：CCU_ExtAmbT，0x18FF0F19,周期100ms",
             "P0",
             "1.模拟发送CCU_ExtAmbT = 35℃\n2.报文超时＜TMsg_Cyclex10（1000ms）\n"
             "3.报文超时≥TMsg_Cyclex10（1000ms）\n4.重新发送CCU_ExtAmbT = 35℃",
             "1.35℃\n2.35℃\n3.--\n4.35℃"],
            ["T-2", "R2", "N", "SOC毫秒阈值", "", "1.电压24v\n3.信号定义：BMS_BatSOC，0x18FF30F3,周期100ms",
             "P0", "1.模拟发送BMS_BatSOC =10%\n2.报文超时＜5000ms\n3.报文超时≥ 5000ms",
             "1.10%\n2.10%\n3.--"],
            ["T-3", "R3", "N", "无前提ID", "", "1.电压24v", "P0",
             "1.模拟发送CCU_ExtAmbT = 35℃\n2.报文超时≥ 1000ms", "1.35℃\n2.--"],
        ])
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx,
                        precheck_dir=self.prof.precheck_dir)
        import yaml
        data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
        by_name = {c["name"]: c for c in data["cases"]}
        # T-1: ＜ → 600ms; ≥ → max(1000, 100*15)+200 = 1700ms
        s1 = by_name["温度信号丢失"]["steps"]
        self.assertEqual([s["op"] for s in s1],
                         ["tx", "stop_tx", "stop_tx", "resume_tx", "tx"])
        self.assertEqual(s1[1]["msg"], "MSG_18FF0F19")
        self.assertEqual(s1[1]["duration_ms"], 600)
        self.assertEqual(s1[2]["msg"], "MSG_18FF0F19")
        self.assertEqual(s1[2]["duration_ms"], 1700)
        self.assertEqual(s1[4]["msg"], "MSG_18FF0F19")
        # T-2: 5000ms 阈值: ＜ → 3000ms; ≥ → max(5000, 1500)+200 = 5200ms
        s2 = by_name["SOC毫秒阈值"]["steps"]
        self.assertEqual([s["op"] for s in s2],
                         ["tx", "stop_tx", "stop_tx", "resume_tx"])
        self.assertEqual(s2[1]["msg"], "MSG_18FF30F3")
        self.assertEqual(s2[1]["duration_ms"], 3000)
        self.assertEqual(s2[2]["duration_ms"], 5200)
        # T-3: 前提无ID → 用上一条tx的报文兜底
        s3 = by_name["无前提ID"]["steps"]
        self.assertEqual(s3[1]["op"], "stop_tx")
        self.assertEqual(s3[1]["msg"], "MSG_18FF0F19")
        self.assertEqual(s3[1]["duration_ms"], 1700)
        # 不再有"报文未定位"预检项
        reasons = {it["reason"] for it in r["precheck"]["items"]}
        self.assertNotIn("message_not_found", reasons)


class TestImportWrongPreMsgId(unittest.TestCase):
    """前提条件里报文ID写错(报文存在但不含该信号) → 按信号名兜底定位真实报文,
    不再把步骤降级为'信号未定位-人工' (如后雾灯 CCU_ReFogLampSt 前提误写
    0x18F348D0, 实际在 0x18F349D0)"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_wrongid_")
        self.prof = pp.create_project(self.tmp, "wid", "WID")
        matrix = {"messages": {
            # 0x18F348D0: 不含 CCU_ReFogLampSt(模拟原文写错的报文ID)
            "CCU_LiSt": {"msg_id": "0x18F348D0", "cycle_ms": 20, "dlc": 8,
                         "signals": {"CCU_WiprSpdCtrlSt": {
                             "start_bit": 0, "length": 2, "scale": 1,
                             "offset": 0, "init": 0}}},
            # 0x18F349D0: 信号真实所在报文
            "CCU_LampLiSt": {"msg_id": "0x18F349D0", "cycle_ms": 100, "dlc": 8,
                             "signals": {
                                 "CCU_ReFogLampSt": {
                                     "start_bit": 4, "length": 2, "scale": 1,
                                     "offset": 0, "init": 0},
                                 "CCU_HiBeamSt": {
                                     "start_bit": 8, "length": 2, "scale": 1,
                                     "offset": 0, "init": 0}}}},
            "signal_index": {"CCU_ReFogLampSt": "CCU_LampLiSt",
                             "CCU_HiBeamSt": "CCU_LampLiSt",
                             "CCU_WiprSpdCtrlSt": "CCU_LiSt"}}
        pp.register_matrix(self.prof, "m.json", json.dumps(matrix).encode())
        self.prof = pp.load_project("wid", self.tmp, refresh=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_xlsx(self, path, rows):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果"])
        for r in rows:
            ws.append(r)
        wb.save(path)

    def test_wrong_pre_msg_id_falls_back_to_signal(self):
        from xlsx_importer import import_xlsx
        xlsx = os.path.join(self.tmp, "wrongid.xlsx")
        self._make_xlsx(xlsx, [
            # 前提写错报文ID(0x18F348D0), 信号实际在 0x18F349D0
            ["T-1", "R1", "P", "后雾灯--IGN", "",
             "1.电压24v\n2.IGN ON\n3.信号定义：CCU_ReFogLampSt，0x18F348D0，周期100ms",
             "P0",
             "1.CCU_ReFogLampSt=0x1：ON\n2.IGN OFF\n3.IGN ON",
             "1.点亮后雾灯\n2.timer模式时显示\n3.自检结束后点亮后雾灯"],
            # 信号缺失场景: 超时步骤也应重映射到真实报文
            ["T-2", "R2", "A", "远光灯--信号丢失", "",
             "1.电压24v\n2.IGN ON\n3.信号定义：CCU_HiBeamSt，0x18F348D0，周期100ms",
             "P0",
             "1.CCU_HiBeamSt =0x1：ON\n2.报文超时≥ 1000ms",
             "1.点亮远光灯\n2.指示灯熄灭"],
            # 前提ID写对时不受影响
            ["T-3", "R3", "N", "远光灯", "",
             "1.电压24v\n2.IGN ON\n3.信号定义：CCU_HiBeamSt，0x18F349D0，周期100ms",
             "P0", "1.CCU_HiBeamSt =0x1：ON", "1.点亮远光灯"],
        ])
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx,
                        precheck_dir=self.prof.precheck_dir)
        import yaml
        data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
        by_name = {c["name"]: c for c in data["cases"]}
        # T-1: 步骤1 不再降级, tx 指向真实报文 0x18F349D0
        s1 = by_name["后雾灯--IGN"]["steps"]
        self.assertEqual(s1[0]["op"], "tx")
        self.assertEqual(s1[0]["msg"], "MSG_18F349D0")
        self.assertEqual(s1[0]["signal"], "CCU_ReFogLampSt")
        self.assertEqual(s1[0]["value"], 1)
        self.assertFalse(s1[0].get("manual"))
        self.assertEqual([s["op"] for s in s1], ["tx", "ign_off", "ign_on"])
        self.assertEqual(by_name["后雾灯--IGN"]["_stats"]["manual_points"], 0)
        # T-2: 超时步骤报文同样重映射到真实报文
        s2 = by_name["远光灯--信号丢失"]["steps"]
        self.assertEqual(s2[0]["op"], "tx")
        self.assertEqual(s2[0]["msg"], "MSG_18F349D0")
        self.assertEqual(s2[1]["op"], "stop_tx")
        self.assertEqual(s2[1]["msg"], "MSG_18F349D0")
        # T-3: ID写对 → 不受影响
        s3 = by_name["远光灯"]["steps"]
        self.assertEqual(s3[0]["msg"], "MSG_18F349D0")
        # 无"信号未定位"预检项
        reasons = {it["reason"] for it in r["precheck"]["items"]}
        self.assertNotIn("signal_ambiguous", reasons)


class TestZlgRetry(unittest.TestCase):
    """ZLG通道打开重试/取消/冷却(不碰硬件: monkeypatch _open_once)"""

    def setUp(self):
        import zlg_interface as z
        self.z = z
        z.clear_cancel()
        self._old_delays = z.ZlgCanBus.RETRY_DELAYS
        z.ZlgCanBus.RETRY_DELAYS = (0.01, 0.01, 0.01)

    def tearDown(self):
        self.z.ZlgCanBus.RETRY_DELAYS = self._old_delays
        self.z.clear_cancel()

    def test_retry_then_success(self):
        bus = self.z.ZlgCanBus(cooldown_s=0)
        calls = {"n": 0}

        def fake_open():
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("ZCAN_StartCAN失败")

        bus._open_once = fake_open
        bus.open(retries=3)
        self.assertEqual(calls["n"], 3)

    def test_retry_exhausted_message(self):
        bus = self.z.ZlgCanBus(cooldown_s=0)

        def fake_open():
            raise RuntimeError("ZCAN_StartCAN失败")

        bus._open_once = fake_open
        with self.assertRaises(RuntimeError) as cm:
            bus.open(retries=2)
        msg = str(cm.exception)
        self.assertIn("已重试2次", msg)
        self.assertIn("virtual", msg)

    def test_cancel_interrupts_retry(self):
        bus = self.z.ZlgCanBus(cooldown_s=0)

        def fake_open():
            raise RuntimeError("ZCAN_StartCAN失败")

        bus._open_once = fake_open
        self.z.ZlgCanBus.RETRY_DELAYS = (30.0, 30.0)
        self.z.request_cancel()
        t0 = time.time()
        with self.assertRaises(self.z.ZlgCancelled) as cm:
            bus.open(retries=2)
        self.assertLess(time.time() - t0, 2.0)
        self.assertIn("取消", str(cm.exception))

    def test_cooldown_wait_is_cancellable(self):
        self.z._write_last_close(time.time())
        bus = self.z.ZlgCanBus(cooldown_s=30.0)
        self.z.request_cancel()
        t0 = time.time()
        with self.assertRaises(self.z.ZlgCancelled):
            bus.open(retries=1)
        self.assertLess(time.time() - t0, 2.0)

    def test_custom_retry_delays(self):
        bus = self.z.ZlgCanBus(cooldown_s=0, retry_delays=(0.01, 0.01))
        self.assertEqual(bus.retry_delays, (0.01, 0.01))
        calls = {"n": 0}

        def fake_open():
            calls["n"] += 1
            if calls["n"] < 2:
                raise RuntimeError("ZCAN_StartCAN失败")

        bus._open_once = fake_open
        bus.open()
        self.assertEqual(calls["n"], 2)

    def test_failure_also_waits_cooldown_between_attempts(self):
        """每次尝试(含失败重试)前都需静置冷却, 防止几秒内反复重开钉死在StartCAN=0"""
        import zlg_interface as z
        z._write_last_close(0, 7)                 # 清掉该测试序号的历史时间戳
        try:
            os.remove(z._close_ts_path(7))
        except OSError:
            pass
        bus = self.z.ZlgCanBus(device_index=7, cooldown_s=0.18,
                               retry_delays=(0.01, 0.01))

        def fake_open():
            raise RuntimeError("ZCAN_StartCAN失败")

        bus._open_once = fake_open
        t0 = time.time()
        with self.assertRaises(RuntimeError):
            bus.open(retries=2)
        elapsed = time.time() - t0
        # 第1次失败后写触碰时间, 第2次尝试前必须等满冷却(约0.18s)
        self.assertGreaterEqual(elapsed, 0.15)
        self.assertLess(elapsed, 3.0)
        self.assertGreater(z._read_last_close(7), 0)
        try:
            os.remove(z._close_ts_path(7))
        except OSError:
            pass
        z._write_last_close(0, 7)

    def test_cooldown_timestamp_is_per_device_index(self):
        """冷却时间按设备序号隔离: 设备1刚关闭不影响设备0"""
        import zlg_interface as z
        now = time.time()
        z._write_last_close(now, 6)
        self.assertAlmostEqual(z._read_last_close(6), now, places=2)
        self.assertNotEqual(z._read_last_close(0), now)
        self.assertNotEqual(z._read_last_close(6), z._read_last_close(7))
        try:
            os.remove(z._close_ts_path(6))
        except OSError:
            pass
        z._write_last_close(0, 6)

    def test_owner_file(self):
        self.z._write_owner()
        try:
            with open(self.z._OWNER_FILE) as f:
                parts = f.read().split()
            self.assertEqual(int(parts[0]), os.getpid())
            self.assertEqual(self.z._other_owner(), "")   # 自己不算"其他进程"
        finally:
            self.z._clear_owner()
        self.assertFalse(os.path.exists(self.z._OWNER_FILE))

    def test_poisoned_flag_after_exhausted(self):
        """重试耗尽后标记 _poisoned(本进程DLL状态已污染, 上层应换新进程重跑)"""
        bus = self.z.ZlgCanBus(cooldown_s=0)
        self.assertFalse(bus._poisoned)

        def fake_open():
            raise RuntimeError("ZCAN_StartCAN失败")

        bus._open_once = fake_open
        with self.assertRaises(RuntimeError):
            bus.open(retries=2)
        self.assertTrue(bus._poisoned)

    def test_exhausted_message_no_zcanpro_advice(self):
        """无占用进程时不再建议"打开一次ZCANPRO"(会误导去找上位机)"""
        bus = self.z.ZlgCanBus(cooldown_s=0)
        orig = self.z._device_holders
        self.z._device_holders = lambda: []
        try:
            def fake_open():
                raise RuntimeError("ZCAN_StartCAN失败")

            bus._open_once = fake_open
            with self.assertRaises(RuntimeError) as cm:
                bus.open(retries=1)
            msg = str(cm.exception)
            self.assertIn("固件异常状态", msg)
            self.assertNotIn("打开一次ZCANPRO", msg)
            self.assertIn("重新插拔USB", msg)
        finally:
            self.z._device_holders = orig

    def test_exhausted_message_with_holder(self):
        """检测到占用进程时提示先关闭该程序"""
        bus = self.z.ZlgCanBus(cooldown_s=0)
        orig = self.z._device_holders
        self.z._device_holders = lambda: ["ZCANPRO"]
        try:
            def fake_open():
                raise RuntimeError("ZCAN_OpenDevice失败")

            bus._open_once = fake_open
            with self.assertRaises(RuntimeError) as cm:
                bus.open(retries=1)
            msg = str(cm.exception)
            self.assertIn("检测到占用进程", msg)
            self.assertIn("ZCANPRO", msg)
        finally:
            self.z._device_holders = orig

    def test_device_model_compat(self):
        z = self.z
        self.assertEqual(z.DEVICE_TYPES["USBCAN-2E-U"], 21)
        self.assertEqual(z.DEVICE_TYPES["USBCAN2"], 4)
        self.assertEqual(z.zlg_model_of("zlg"), ("USBCANFD-200U", True))
        self.assertEqual(z.zlg_model_of("zlg_2eu"), ("USBCAN-2E-U", False))
        self.assertEqual(z.zlg_model_of("zlg_usbcan2"), ("USBCAN2", False))
        self.assertEqual(z.CAN_TIMING_TABLE[500000], (0x00, 0x1C))
        self.assertIn(1000000, z.CAN_TIMING_TABLE)

    def test_classic_device_open_path(self):
        """USBCAN-2E-U / USBCAN2: TYPE_CAN + 波特率属性/时序寄存器, 不走CANFD配置"""
        import ctypes as C
        z = self.z

        class FakeDll:
            def __init__(self):
                self.calls = []
                self.init_cfg = None
            def ZCAN_OpenDevice(self, t, i, r):
                self.calls.append(("open", t)); return 0x111
            def ZCAN_SetValue(self, dev, k, v):
                self.calls.append(("set", k.decode(), v.decode())); return 1
            def ZCAN_InitCAN(self, dev, ch, ptr):
                c = C.cast(ptr, C.POINTER(z.ChannelInitConfig)).contents
                self.init_cfg = (c.can_type, c.config.can.timing0,
                                 c.config.can.timing1)
                self.calls.append(("init", ch)); return 0x222
            def ZCAN_StartCAN(self, chn):
                self.calls.append(("start",)); return 1
            def ZCAN_ResetCAN(self, chn):
                return 1
            def ZCAN_CloseDevice(self, dev):
                return 1

        for model, dev_type in (("USBCAN-2E-U", 21), ("USBCAN2", 4)):
            bus = z.ZlgCanBus(device_type=dev_type, cooldown_s=0,
                              bitrate=500000)
            fdll = FakeDll()
            bus._load_dll = lambda: fdll
            bus._bind_api = lambda: None
            try:
                bus._open_once()
                keys = [c[1] for c in fdll.calls if c[0] == "set"]
                self.assertIn("0/baud_rate", keys)
                self.assertNotIn("0/canfd_standard", keys)
                self.assertEqual(fdll.calls[0], ("open", dev_type))
                self.assertEqual(fdll.init_cfg, (z.TYPE_CAN, 0x00, 0x1C))
                self.assertIn(("start",), fdll.calls)
            finally:
                bus.close()


class TestCanParams(unittest.TestCase):
    """CAN/CANFD 参数归一化与端到端携带(不接硬件)"""

    def test_normalize_can_classic(self):
        o = rt.normalize_can_opts(protocol="can", bitrate=500000,
                                  dbitrate=2000000, canfd_standard="noniso",
                                  brs=True, abit_sample=80, dbit_sample=75)
        self.assertFalse(o["fd"])
        self.assertEqual(o["protocol"], "can")
        self.assertEqual(o["dbitrate"], "")
        self.assertEqual(o["canfd_standard"], 0)
        self.assertFalse(o["brs"])
        self.assertEqual(o["abit_sample"], 80)
        self.assertIsNone(o["dbit_sample"])

    def test_normalize_canfd_defaults(self):
        o = rt.normalize_can_opts(protocol="canfd", bitrate=500000,
                                  dbitrate=2000000, canfd_standard="iso",
                                  brs=None, abit_sample=80, dbit_sample=75)
        self.assertTrue(o["fd"])
        self.assertEqual(o["protocol"], "canfd")
        self.assertEqual(o["dbitrate"], 2000000)
        self.assertTrue(o["brs"])
        self.assertEqual(o["canfd_standard"], 0)
        self.assertEqual(o["dbit_sample"], 75)

    def test_normalize_no_brs_makes_data_eq_arb(self):
        o = rt.normalize_can_opts(protocol="canfd", bitrate=500000,
                                  dbitrate=4000000, brs=False,
                                  abit_sample=80, dbit_sample=60)
        self.assertFalse(o["brs"])
        self.assertEqual(o["dbitrate"], 500000)
        self.assertEqual(o["dbit_sample"], 80)

    def test_normalize_legacy_derives_fd(self):
        self.assertTrue(rt.normalize_can_opts(dbitrate=1000000)["fd"])
        self.assertFalse(rt.normalize_can_opts(dbitrate="")["fd"])

    def test_normalize_fractional_sample(self):
        o = rt.normalize_can_opts(protocol="canfd", dbitrate=2000000,
                                  abit_sample="87.5", dbit_sample=80)
        self.assertEqual(o["abit_sample"], 87.5)
        self.assertEqual(o["dbit_sample"], 80)
        self.assertIsInstance(o["dbit_sample"], int)

    def test_normalize_standard_noniso(self):
        o = rt.normalize_can_opts(protocol="canfd", dbitrate=2000000,
                                  canfd_standard="noniso")
        self.assertEqual(o["canfd_standard"], 1)

    def test_normalize_rejects_bad_input(self):
        for v in (0, 101, -5):
            with self.assertRaises(ValueError):
                rt.normalize_can_opts(protocol="canfd", dbitrate=2000000,
                                      abit_sample=v)
        with self.assertRaises(ValueError):
            rt.normalize_can_opts(protocol="canfd", dbitrate=2000000,
                                  canfd_standard="bogus")
        with self.assertRaises(ValueError):     # 加速开但无数据域波特率
            rt.normalize_can_opts(protocol="canfd", dbitrate="", brs=True)

    def test_session_load_cfg_and_status(self):
        import can_session as cs
        s = cs.CanSession(rt.CODE_ROOT)
        cfg = s._load_cfg("virtual", "0", "500000", "2000000",
                          protocol="canfd", canfd_standard="noniso",
                          brs=False, abit_sample=80, dbit_sample=60)
        c = cfg["can"]
        self.assertTrue(c["fd"])
        self.assertEqual(c["dbitrate"], 500000)      # 加速=否 → 数据域=仲裁域
        self.assertEqual(c["canfd_standard"], 1)
        self.assertFalse(c["brs"])
        self.assertEqual(c["abit_sample"], 80)
        self.assertEqual(c["dbit_sample"], 80)
        st = s.status()
        for k in ("protocol", "canfd_standard", "brs",
                  "abit_sample", "dbit_sample"):
            self.assertIn(k, st)

    def test_session_load_cfg_invalid_raises(self):
        import can_session as cs
        s = cs.CanSession(rt.CODE_ROOT)
        with self.assertRaises(ValueError):
            s._load_cfg("virtual", "0", "500000", "2000000",
                        protocol="canfd", abit_sample=999)

    def test_run_cmd_carries_canfd_params(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        req = RunRequest(run_id="x", project_id="p", owner_id="c",
                         owner_label="l", mode="manual", interface="zlg",
                         channel="0", bitrate="500000", dbitrate="2000000",
                         protocol="canfd", canfd_standard="noniso",
                         brs=False, abit_sample=80, dbit_sample=75)
        joined = " ".join(rm._build_cmd(req))
        self.assertIn("--protocol canfd", joined)
        self.assertIn("--canfd-standard noniso", joined)
        self.assertIn("--no-brs", joined)
        self.assertIn("--abit-sample 80", joined)
        self.assertIn("--dbit-sample 75", joined)

    def test_run_cmd_carries_device_index(self):
        """切换另一台空闲USBCANFD: 设备序号必须传给测试子进程"""
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        req = RunRequest(run_id="x", project_id="p", owner_id="c",
                         owner_label="l", mode="manual", interface="zlg",
                         channel="0", device_index="1", bitrate="500000")
        joined = " ".join(rm._build_cmd(req))
        self.assertIn("--device-index 1", joined)
        # 重试上次运行也要保留设备序号
        rm.last_request = req
        with mock.patch.object(rm, "submit", return_value={"ok": True}) as sub:
            rm.retry_last("c", "l")
        self.assertEqual(sub.call_args[0][0].device_index, "1")

    def test_build_cmd_frozen_single_exe(self):
        """便携版单exe: 冻结模式下用自身 exe + --executor 启动测试执行器"""
        import sys as _sys
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        old_frozen = getattr(_sys, "frozen", None)
        old_exe = _sys.executable
        try:
            _sys.frozen = True
            _sys.executable = r"C:\app\IC_AUTOTEST.exe"
            req = RunRequest(run_id="x", project_id="p", owner_id="c",
                             owner_label="l", mode="manual", interface="zlg")
            cmd = rm._build_cmd(req)
            self.assertEqual(cmd[0], r"C:\app\IC_AUTOTEST.exe")
            self.assertEqual(cmd[1], "--executor")
        finally:
            if old_frozen is None:
                try:
                    delattr(_sys, "frozen")
                except AttributeError:
                    pass
            else:
                _sys.frozen = old_frozen
            _sys.executable = old_exe

    def test_run_cmd_brs_on(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        req = RunRequest(run_id="x", project_id="p", owner_id="c",
                         owner_label="l", mode="ocr", interface="zlg",
                         protocol="canfd", bitrate="500000",
                         dbitrate="2000000", brs=True)
        joined = " ".join(rm._build_cmd(req))
        self.assertIn("--brs", joined)
        self.assertNotIn("--no-brs", joined)


class TestZlgCanfdParams(unittest.TestCase):
    """ZLG CANFD 参数: standard/采样点/加速/经典波特率校验(FakeDll, 不接硬件)"""

    def _fd_dll(self, z, sample_ok=True):
        class FakeDll:
            def __init__(self):
                self.calls = []

            def ZCAN_OpenDevice(self, t, i, r):
                self.calls.append(("open", t, i)); return 0x111

            def ZCAN_SetValue(self, dev, k, v):
                key, val = k.decode(), v.decode()
                self.calls.append(("set", key, val))
                return 1 if (sample_ok or "sample_position" not in key) else 0

            def ZCAN_InitCAN(self, dev, ch, ptr):
                self.calls.append(("init", ch)); return 0x222

            def ZCAN_StartCAN(self, chn):
                self.calls.append(("start",)); return 1

            def ZCAN_ResetCAN(self, chn):
                return 1

            def ZCAN_CloseDevice(self, dev):
                return 1

        return FakeDll()

    def test_open_device_uses_device_index(self):
        """选择另一台空闲USBCANFD: ZCAN_OpenDevice 必须收到 device_index"""
        import zlg_interface as z
        bus = z.ZlgCanBus(device_type=41, device_index=1, cooldown_s=0)
        fdll = self._fd_dll(z)
        bus._load_dll = lambda: fdll
        bus._bind_api = lambda: None
        try:
            bus._open_once()
            self.assertEqual(fdll.calls[0], ("open", 41, 1))
            self.assertEqual(z._owner_path(0), z._OWNER_FILE)
            self.assertTrue(z._owner_path(1).endswith(".dev1"))
        finally:
            bus.close()

    def test_fd_setvalue_sequence(self):
        import zlg_interface as z
        bus = z.ZlgCanBus(device_type=41, cooldown_s=0, bitrate=500000,
                          data_bitrate=2000000, fd=True, canfd_standard=1,
                          brs=True, abit_sample=80, dbit_sample=75)
        fdll = self._fd_dll(z)
        bus._load_dll = lambda: fdll
        bus._bind_api = lambda: None
        try:
            bus._open_once()
            sets = [(c[1], c[2]) for c in fdll.calls if c[0] == "set"]
            self.assertIn(("0/canfd_standard", "1"), sets)
            self.assertIn(("0/canfd_abit_baud_rate", "500000"), sets)
            self.assertIn(("0/canfd_abit_sample_position", "80"), sets)
            self.assertIn(("0/canfd_dbit_baud_rate", "2000000"), sets)
            self.assertIn(("0/canfd_dbit_sample_position", "75"), sets)
            idx_init = next(i for i, c in enumerate(fdll.calls) if c[0] == "init")
            idx_dsp = next(i for i, c in enumerate(fdll.calls)
                           if c[0] == "set" and "dbit_sample" in c[1])
            self.assertLess(idx_dsp, idx_init)
            self.assertIn(("start",), fdll.calls)
        finally:
            bus.close()

    def test_classic_mode_on_fd_device_skips_samples(self):
        """FD设备以经典CAN模式打开: 不设CANFD采样点, 但必须设数据域=仲裁域(否则StartCAN=0)"""
        import zlg_interface as z
        bus = z.ZlgCanBus(device_type=41, cooldown_s=0, bitrate=500000,
                          fd=False, abit_sample=80, dbit_sample=75)
        fdll = self._fd_dll(z)
        bus._load_dll = lambda: fdll
        bus._bind_api = lambda: None
        try:
            bus._open_once()
            sets = [(c[1], c[2]) for c in fdll.calls if c[0] == "set"]
            keys = [k for k, _v in sets]
            self.assertIn("0/canfd_standard", keys)
            self.assertIn("0/canfd_abit_baud_rate", keys)
            self.assertFalse(any("sample_position" in k for k in keys))
            # 真机实测: 经典CAN模式不设数据域波特率时 StartCAN 恒为0
            self.assertIn(("0/canfd_dbit_baud_rate", "500000"), sets)
            self.assertIn(("start",), fdll.calls)
        finally:
            bus.close()

    def test_sample_position_unsupported_degrades(self):
        import zlg_interface as z
        bus = z.ZlgCanBus(device_type=41, cooldown_s=0, bitrate=500000,
                          data_bitrate=2000000, fd=True,
                          abit_sample=80, dbit_sample=75)
        fdll = self._fd_dll(z, sample_ok=False)
        bus._load_dll = lambda: fdll
        bus._bind_api = lambda: None
        try:
            with self.assertLogs("ic_popup.zlg", level="WARNING") as cm:
                bus._open_once()
            self.assertTrue(any("采样点" in s for s in cm.output))
            self.assertIn(("start",), fdll.calls)
        finally:
            bus.close()

    def test_fractional_sample_setvalue(self):
        import zlg_interface as z
        bus = z.ZlgCanBus(device_type=41, cooldown_s=0, bitrate=500000,
                          data_bitrate=2000000, fd=True,
                          abit_sample=87.5, dbit_sample=80)
        fdll = self._fd_dll(z)
        bus._load_dll = lambda: fdll
        bus._bind_api = lambda: None
        try:
            bus._open_once()
            sets = {(c[1], c[2]) for c in fdll.calls if c[0] == "set"}
            self.assertIn(("0/canfd_abit_sample_position", "87.5"), sets)
            self.assertIn(("0/canfd_dbit_sample_position", "80"), sets)
        finally:
            bus.close()

    def test_no_brs_uses_arbitration_rate(self):
        import zlg_interface as z
        bus = z.ZlgCanBus(device_type=41, cooldown_s=0, bitrate=500000,
                          data_bitrate=2000000, fd=True, brs=False,
                          abit_sample=80, dbit_sample=60)
        fdll = self._fd_dll(z)
        bus._load_dll = lambda: fdll
        bus._bind_api = lambda: None
        try:
            bus._open_once()
            sets = {(c[1], c[2]) for c in fdll.calls if c[0] == "set"}
            self.assertIn(("0/canfd_dbit_baud_rate", "500000"), sets)
            self.assertNotIn(("0/canfd_dbit_baud_rate", "2000000"), sets)
            self.assertFalse(any("dbit_sample" in k for k, _ in sets))
        finally:
            bus.close()

    def test_classic_unknown_bitrate_rejected(self):
        import zlg_interface as z
        bus = z.ZlgCanBus(device_type=21, cooldown_s=0, bitrate=333333)
        fdll = self._fd_dll(z)
        bus._load_dll = lambda: fdll
        bus._bind_api = lambda: None
        with self.assertRaises(RuntimeError) as cm:
            bus._open_once()
        self.assertIn("333333", str(cm.exception))
        self.assertNotIn("init", [c[0] for c in fdll.calls])


class TestRunManagerRetry(unittest.TestCase):
    def test_retry_last(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())

        def fake_spawn(req):
            p = FakeProc(["===== 结果: 1/1 用例通过 ====="])
            p.release.set()
            return p

        rm._spawn = fake_spawn
        req = RunRequest(run_id=rm.new_run_id(), project_id="p",
                         owner_id="A", owner_label="Alice",
                         case_filter="imported", interface="virtual",
                         label="filter=imported")
        rm.submit(req)
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        self.assertTrue(rm.snapshot("B", 0)["can_retry"])
        res = rm.retry_last("B", "Bob")
        self.assertEqual(res["status"], "started")
        self.assertNotEqual(res["run_id"], req.run_id)
        self.assertEqual(res["owner"], "B")
        last = rm.last_request
        self.assertEqual(last.case_filter, "imported")
        self.assertEqual(last.interface, "virtual")
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        rm.shutdown()


class TestRunManagerRetrying(unittest.TestCase):
    def test_retrying_flag(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())

        def fake_spawn(req):
            return FakeProc([
                "10:00:01 WARNING ic_popup.zlg: 通道打开失败(第1/4次): "
                "ZCAN_StartCAN失败 — 1.5s后重试"])

        rm._spawn = fake_spawn
        req = RunRequest(run_id=rm.new_run_id(), project_id="p",
                         owner_id="A", owner_label="Alice")
        rm.submit(req)
        s = rm.snapshot("A", 0)
        for _ in range(40):
            s = rm.snapshot("A", 0)
            if s["last_error"]:
                break
            time.sleep(0.05)
        self.assertTrue(s["retrying"])
        self.assertIn("通道打开失败", s["last_error"])
        rm.proc.release.set()
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        s = rm.snapshot("A", 0)
        self.assertFalse(s["retrying"])
        rm.shutdown()

    def test_user_stop_rc1_not_abnormal(self):
        """用户主动停止时子进程以1退出(已有失败用例), 不应报异常退出横幅"""
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        proc = FakeProc([])
        proc.returncode = 1
        rm._spawn = lambda req: proc
        req = RunRequest(run_id=rm.new_run_id(), project_id="p",
                         owner_id="A", owner_label="Alice")
        rm.submit(req)
        rm.stopping = True
        proc.release.set()
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        s = rm.snapshot("A", 0)
        self.assertFalse(s["running"])
        self.assertEqual(s["exit_code"], 1)
        self.assertEqual(s["last_error"], "")
        rm.shutdown()


class TestBackgroundTx(unittest.TestCase):
    """伴随持续发送报文: IC常显 充电界面用例全程同时发送网关NM报文 0x18FFA0D0"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_bg_")
        self.prof = pp.create_project(self.tmp, "pbg", "PBG")
        matrix = {"messages": {
            "CCU_NM": {"msg_id": "0x18FFA0D0", "cycle_ms": 500, "dlc": 8,
                       "signals": {"CCU_SourceNID": {"start_bit": 0, "length": 8,
                                                     "scale": 1, "offset": 0, "init": 0}}},
            "BMS": {"msg_id": "0x18FF06F3", "cycle_ms": 100, "dlc": 8,
                    "signals": {"BMS_ChgSts": {"start_bit": 0, "length": 4,
                                               "scale": 1, "offset": 0, "init": 0}}}},
            "signal_index": {"CCU_SourceNID": "CCU_NM", "BMS_ChgSts": "BMS"}}
        pp.register_matrix(self.prof, "m.json", json.dumps(matrix).encode())
        # 写入 background_tx 规则
        p = self.prof.project_yaml_path
        import yaml
        d = yaml.safe_load(open(p, encoding="utf-8"))
        d["background_tx"] = [{"match": {"module": "IC常显",
                                         "name_contains": "充电界面"},
                               "msgs": ["MSG_18FFA0D0"]}]
        with open(p, "w", encoding="utf-8") as f:
            yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)
        self.prof = pp.load_project("pbg", self.tmp, refresh=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_match_rules(self):
        rules = pp.load_background_rules(self.prof)
        self.assertEqual(pp.match_background_msgs(rules, "IC常显", "充电界面--充电状态"),
                         ["MSG_18FFA0D0"])
        self.assertEqual(pp.match_background_msgs(rules, "IC常显", "车外温度信号丢失"), [])
        self.assertEqual(pp.match_background_msgs(rules, "IC量表", "充电界面--xx"), [])
        # legacy 默认档案自带该规则
        legacy_rules = [dict(r) for r in pp.DEFAULT_BACKGROUND_TX]
        self.assertEqual(pp.match_background_msgs(legacy_rules, "IC常显", "充电界面--电量SOC"),
                         ["MSG_18FFA0D0"])

    def test_import_attaches_bg_msgs(self):
        from xlsx_importer import import_xlsx
        import openpyxl
        import yaml
        xlsx = os.path.join(self.tmp, "bg.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC常显"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果"])
        ws.append(["A1", "R1", "N", "充电界面--充电状态", "", "", "P0",
                   "1.模拟发送BMS_ChgSts = 2", "1.显示充电中"])
        ws.append(["A2", "R2", "N", "车外温度信号丢失", "", "", "P0",
                   "1.模拟发送BMS_ChgSts = 1", "1.显示温度"])
        wb.save(xlsx)
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx)
        data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
        by_name = {c["name"]: c for c in data["cases"]}
        self.assertEqual(by_name["充电界面--充电状态"].get("bg_msgs"), ["MSG_18FFA0D0"])
        self.assertNotIn("bg_msgs", by_name["车外温度信号丢失"])
        # 伴随报文定义写入 yaml messages 段
        msg_names = {m["name"] for m in (data.get("messages") or [])}
        self.assertIn("MSG_18FFA0D0", msg_names)

    def test_runner_enables_bg_msgs(self):
        from runner import PopupTestRunner, CaseResult

        class FakeCan:
            def __init__(self):
                self.enabled = []
            def enable_only(self, names, reset=True):
                self.enabled = list(names)
            def tx_signal(self, msg, sig, val):
                pass
            def stop_tx(self, msg):
                pass
            def resume_tx(self, msg):
                pass
            def clear_signals(self, msg):
                pass
            def resume_all(self):
                pass
            registered = []

        can = FakeCan()
        runner = PopupTestRunner(can, None, {"step_interval_ms": 0}, manual=True)
        cr = CaseResult(case_id="IC常显-061", name="充电界面--充电状态",
                        case_type="N", level="P0")
        steps = [{"op": "tx", "action": "1.发送", "msg": "MSG_18FF06F3",
                  "signal": "BMS_ChgSts", "value": 2, "expect": "1.充电中"},
                 {"op": "wait", "action": "2.等待", "duration_ms": 1, "expect": ""}]
        runner.run_case(cr, steps, extra_msgs=["MSG_18FFA0D0"])
        self.assertIn("MSG_18FF06F3", runner._case_msgs)
        self.assertIn("MSG_18FFA0D0", runner._case_msgs)
        self.assertIn("MSG_18FFA0D0", can.enabled)   # 用例结束恢复时仍包含伴随报文
        self.assertTrue(cr.passed)


class TestStopRelease(unittest.TestCase):
    """停止测试 = 断开CAN连接/释放接口(含空闲时清理残留进程)"""

    def test_stop_when_idle_releases(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        res = rm.stop("A")
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("released"))
        self.assertIn("断开CAN连接", res.get("message", ""))
        rm.shutdown()

    def test_cleanup_orphan_process(self):
        import subprocess
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        p = subprocess.Popen([sys.executable, "-c",
                              "import time; time.sleep(60)"])
        try:
            rm._register_pid(p.pid, "orphan")
            res = rm.stop("A")            # 空闲点停止 → 清理残留进程, 释放接口
            self.assertTrue(res["ok"])
            self.assertIn(p.pid, res.get("killed") or [])
            p.wait(timeout=8)
            self.assertFalse(os.path.exists(rm._pid_file(p.pid)))
        finally:
            if p.poll() is None:
                p.kill()
        rm.shutdown()


class TestValidateExcel(unittest.TestCase):
    """xlsx 真实格式校验: 旧版xls/加密/HTML伪装/空文件给出明确中文提示"""

    def test_validate_excel_file(self):
        from xlsx_importer import validate_excel_file
        with tempfile.TemporaryDirectory() as d:
            ole = os.path.join(d, "a.xlsx")
            open(ole, "wb").write(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\0" * 100)
            with self.assertRaises(ValueError) as cm:
                validate_excel_file(ole)
            self.assertIn("旧版 Excel", str(cm.exception))
            html = os.path.join(d, "b.xlsx")
            open(html, "wb").write(b"<html><body>x</body></html>")
            with self.assertRaises(ValueError) as cm:
                validate_excel_file(html)
            self.assertIn("HTML", str(cm.exception))
            empty = os.path.join(d, "c.xlsx")
            open(empty, "wb").write(b"")
            with self.assertRaises(ValueError) as cm:
                validate_excel_file(empty)
            self.assertIn("为空", str(cm.exception))
            ok = os.path.join(d, "d.xlsx")
            open(ok, "wb").write(b"PK\x03\x04" + b"\0" * 100)
            validate_excel_file(ok)               # 正常 zip 头不报错


class TestModuleCompat(unittest.TestCase):
    """模块名兼容: IC / IPC / 仪表 前缀互认"""

    def test_normalize_and_match(self):
        from runtime import (normalize_module_name, is_instrument_module,
                             module_name_match)
        self.assertEqual(normalize_module_name("IPC常显"), "常显")
        self.assertEqual(normalize_module_name("IC常显"), "常显")
        self.assertEqual(normalize_module_name("仪表_常显"), "常显")
        self.assertTrue(is_instrument_module("IPC指示灯"))
        self.assertTrue(is_instrument_module("IC量表"))
        self.assertTrue(is_instrument_module("仪表弹窗"))
        self.assertFalse(is_instrument_module("空调"))
        self.assertFalse(is_instrument_module("USB音乐"))
        self.assertTrue(module_name_match("IPC常显", "IC常显"))
        self.assertTrue(module_name_match("IPC指示灯", "IC指示灯及报警灯"))
        self.assertTrue(module_name_match("仪表常显", "IC常显"))
        self.assertFalse(module_name_match("空调", "IC常显"))
        # background_tx 规则同样兼容 IPC/仪表 写法
        rules = [{"match": {"module": "IC常显", "name_contains": "充电界面"},
                  "msgs": ["MSG_18FFA0D0"]}]
        self.assertEqual(pp.match_background_msgs(rules, "IPC常显", "充电界面--充电状态"),
                         ["MSG_18FFA0D0"])
        self.assertEqual(pp.match_background_msgs(rules, "仪表常显", "充电界面--x"),
                         ["MSG_18FFA0D0"])
        self.assertEqual(pp.match_background_msgs(rules, "空调", "充电界面--x"), [])

    def test_whitelist_visibility(self):
        import tempfile, shutil, yaml
        tmp = tempfile.mkdtemp(prefix="ic_mod_")
        try:
            prof = pp.create_project(tmp, "pm", "PM")
            d = yaml.safe_load(open(prof.project_yaml_path, encoding="utf-8"))
            d["modules"] = {"whitelist": ["IC常显", "IC指示灯及报警灯"],
                            "order": ["IC常显", "IC指示灯及报警灯"]}
            with open(prof.project_yaml_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)
            prof = pp.load_project("pm", tmp, refresh=True)
            cases = {"cases": [
                {"case_id": "A-1", "name": "a", "module": "IPC常显", "type": "N",
                 "level": "P0", "steps": [{"op": "wait", "action": "x", "duration_ms": 1}]},
                {"case_id": "B-1", "name": "b", "module": "IPC指示灯", "type": "N",
                 "level": "P0", "steps": [{"op": "wait", "action": "x", "duration_ms": 1}]},
                {"case_id": "C-1", "name": "c", "module": "IPC弹窗通知", "type": "N",
                 "level": "P0", "steps": [{"op": "wait", "action": "x", "duration_ms": 1}]},
                {"case_id": "D-1", "name": "d", "module": "仪表量表", "type": "N",
                 "level": "P0", "steps": [{"op": "wait", "action": "x", "duration_ms": 1}]},
                {"case_id": "E-1", "name": "e", "module": "空调", "type": "N",
                 "level": "P0", "steps": [{"op": "wait", "action": "x", "duration_ms": 1}]},
            ]}
            os.makedirs(prof.cases_dir, exist_ok=True)
            yaml.safe_dump(cases, open(os.path.join(prof.cases_dir,
                                                    "imported_20260101_000000.yaml"),
                                       "w", encoding="utf-8"), allow_unicode=True)
            store = ProjectStore(prof, OverridesStore(prof.overrides_path))
            mods = {m["module"] for m in store.modules()}
            self.assertIn("IPC常显", mods)          # IC常显 ↔ IPC常显
            self.assertIn("IPC指示灯", mods)        # IC指示灯及报警灯 ↔ IPC指示灯
            self.assertIn("IPC弹窗通知", mods)      # IPC 开头=仪表功能
            self.assertIn("仪表量表", mods)          # 仪表 开头=仪表功能
            self.assertNotIn("空调", mods)          # 非仪表模块仍被白名单过滤
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestCanSession(unittest.TestCase):
    """运行配置面板: CAN设备连接/断开 + 测试运行协同(释放/自动重连)"""

    def test_connect_disconnect_virtual(self):
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        try:
            res = cs.connect(iface="virtual", ch="0", bitrate="500000", dbitrate="")
            self.assertTrue(res["ok"])
            self.assertTrue(res["connected"])
            st = cs.status()
            self.assertTrue(st["connected"])
            self.assertEqual(st["interface"], "virtual")
            res2 = cs.disconnect()
            self.assertTrue(res2["ok"])
            self.assertFalse(cs.status()["connected"])
        finally:
            cs.disconnect()

    def test_release_and_reconnect(self):
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        cs.reconnect_delay_s = 0.05          # 测试中缩短重连宽限期
        try:
            cs.connect(iface="virtual", ch="0", bitrate="500000", dbitrate="")
            cs.release_for_run()                  # 测试开始: 释放设备
            self.assertFalse(cs.status()["connected"])
            self.assertTrue(cs._resume_after_run)
            cs.reconnect_after_run()              # 测试结束: 自动重连
            for _ in range(60):
                if cs.status()["connected"]:
                    break
                time.sleep(0.05)
            self.assertTrue(cs.status()["connected"])
        finally:
            cs.disconnect()

    def test_reconnect_cancelled_by_new_run(self):
        """停止后立刻再运行: 宽限期内的自动重连应被取消, 不与测试子进程抢设备"""
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        cs.reconnect_delay_s = 30.0           # 宽限期很长, 确保不会真去连
        try:
            cs.connect(iface="virtual", ch="0", bitrate="500000", dbitrate="")
            cs.release_for_run()
            cs.reconnect_after_run()          # 排上后台自动重连(等30s)
            time.sleep(0.1)
            self.assertFalse(cs.status()["connected"])
            cs.release_for_run()              # 新运行接管: 取消待执行的重连
            self.assertTrue(cs._pending_cancel.is_set())
            time.sleep(0.2)
            self.assertFalse(cs.status()["connected"])
            self.assertEqual(cs.status()["error"], "")
        finally:
            cs.disconnect()

    def test_reconnect_delay_default_positive(self):
        """自动重连默认要有宽限期(避免停止后立刻再运行导致设备反复开关)"""
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        self.assertGreater(cs.reconnect_delay_s, 0)
        self.assertLessEqual(cs.reconnect_delay_s, 10)

    def test_auto_connect_refused_when_cancelled(self):
        """自动重连(_auto=True)在取消信号已置位时直接放弃, 不打开设备"""
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        try:
            cs._pending_cancel.set()
            res = cs.connect(iface="virtual", ch="0", bitrate="500000",
                             dbitrate="", _auto=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res.get("error"), "cancelled")
            self.assertFalse(cs.status()["connected"])
        finally:
            cs.disconnect()

    def test_disconnect_cancels_pending_reconnect(self):
        """手动断开应同时取消待执行的后台自动重连"""
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        cs.reconnect_delay_s = 30.0
        try:
            cs.connect(iface="virtual", ch="0", bitrate="500000", dbitrate="")
            cs.release_for_run()
            cs.reconnect_after_run()
            time.sleep(0.05)
            cs.disconnect()
            self.assertTrue(cs._pending_cancel.is_set())
            self.assertFalse(cs._resume_after_run)
            time.sleep(0.15)
            self.assertFalse(cs.status()["connected"])
        finally:
            cs.disconnect()

    def test_release_for_run_preserves_resume_intent(self):
        """宽限期内被新运行取消后, 新运行结束仍应自动重连(恢复意图不丢失)"""
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        cs.reconnect_delay_s = 30.0
        try:
            cs.connect(iface="virtual", ch="0", bitrate="500000", dbitrate="")
            cs.release_for_run()
            cs.reconnect_after_run()          # 进入宽限期
            cs.release_for_run()              # 新运行接管(取消本轮重连)
            self.assertTrue(cs._resume_after_run)   # 恢复意图保留
            self.assertTrue(cs.want_connected)
        finally:
            cs.disconnect()

    def test_load_cfg_device_index(self):
        """ZLG设备序号写入 can.zlg.device_index(供 CANSender 使用), 非法值拒绝"""
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        cfg = cs._load_cfg("zlg", "0", "500000", "", device_index="1")
        self.assertEqual(cfg["can"]["zlg"]["device_index"], 1)
        with self.assertRaises(ValueError):
            cs._load_cfg("zlg", "0", "500000", "", device_index="abc")
        with self.assertRaises(ValueError):
            cs._load_cfg("zlg", "0", "500000", "", device_index="99")

    def test_connect_status_device_index(self):
        """连接/自动重连参数中保存设备序号并在 status 暴露"""
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        try:
            res = cs.connect(iface="virtual", ch="0", bitrate="500000",
                             dbitrate="", device_index="1")
            self.assertTrue(res["ok"])
            self.assertEqual(cs.status()["device_index"], "1")
            self.assertEqual(cs.params["device_index"], "1")
        finally:
            cs.disconnect()

    def test_zlg_holder_connect_disconnect(self):
        """ZLG连接由独立持有进程打开设备(避免GUI进程DLL状态污染), 断开即退出"""
        import sys as _sys
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        fake = ("import sys; sys.stdin.readline(); print('OK', flush=True); "
                "sys.stdin.readline()")
        cs._holder_cmd = lambda: [_sys.executable, "-c", fake]
        try:
            res = cs.connect(iface="zlg", ch="0", bitrate="500000",
                             dbitrate="", device_index="1")
            self.assertTrue(res["ok"], res)
            self.assertTrue(cs.status()["connected"])
            self.assertEqual(cs.status()["device_index"], "1")
            res2 = cs.disconnect()
            self.assertTrue(res2["ok"])
            self.assertFalse(cs.status()["connected"])
        finally:
            cs.disconnect()

    def test_zlg_holder_open_failure(self):
        """持有进程打开失败: 返回子进程错误原因, 不残留连接状态"""
        import sys as _sys
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        fake = ("import sys; sys.stdin.readline(); "
                "print('ERR: 模拟打开失败', flush=True); sys.exit(2)")
        cs._holder_cmd = lambda: [_sys.executable, "-c", fake]
        try:
            res = cs.connect(iface="zlg", ch="0", bitrate="500000", dbitrate="")
            self.assertFalse(res["ok"])
            self.assertIn("模拟打开失败", res["error"])
            self.assertFalse(cs.status()["connected"])
        finally:
            cs.disconnect()

    def test_zlg_holder_release_and_reconnect(self):
        """运行前释放持有进程, 运行结束自动重连时重新拉起持有进程"""
        import sys as _sys
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        cs.reconnect_delay_s = 0.05
        fake = ("import sys; sys.stdin.readline(); print('OK', flush=True); "
                "sys.stdin.readline()")
        cs._holder_cmd = lambda: [_sys.executable, "-c", fake]
        try:
            self.assertTrue(cs.connect(iface="zlg", ch="0", bitrate="500000",
                                       dbitrate="")["ok"])
            old_tx = cs._tx
            cs.release_for_run()
            self.assertIsNone(cs._tx)
            self.assertIsNotNone(old_tx.poll())   # 持有进程已退出(设备已释放)
            cs.reconnect_after_run()
            for _ in range(80):
                if cs.status()["connected"]:
                    break
                time.sleep(0.05)
            self.assertTrue(cs.status()["connected"])
        finally:
            cs.disconnect()

    def test_zlg_connect_failure_hints_alt_device(self):
        """ZLG连接失败且另一设备序号可用 → 错误信息附带切换设备号提示"""
        import sys as _sys
        from can_session import CanSession
        cs = CanSession(rt.CODE_ROOT)
        cs.device_hint_fn = lambda cur, payload: (
            f"当前ZLG设备号{cur}打开失败; 检测到可用 设备号1 — 请改为 1")
        fake = ("import sys; sys.stdin.readline(); "
                "print('ERR: ZCAN_StartCAN失败 index=0', flush=True); sys.exit(2)")
        cs._holder_cmd = lambda: [_sys.executable, "-c", fake]
        try:
            res = cs.connect(iface="zlg", ch="0", bitrate="500000",
                             dbitrate="", device_index="0")
            self.assertFalse(res["ok"])
            self.assertIn("设备号1", res["error"])
            self.assertIn("请改为 1", res["error"])
            self.assertIn("设备号1", cs.status()["error"])
        finally:
            cs.disconnect()

    def test_alt_device_hint(self):
        """alt_device_hint: 有其它可用设备时给出切换提示, 无则返回空串"""
        import zlg_interface as z
        calls = {}

        def fake_probe(payload, max_index=3, skip=None):
            calls["skip"] = skip
            return [{"index": 1, "ok": True, "serial": "SN1"},
                    {"index": 2, "ok": False, "error": "x"}]

        hint = z.alt_device_hint(0, {"channel": 0}, probe_fn=fake_probe)
        self.assertEqual(calls["skip"], 0)
        self.assertIn("设备号1", hint)
        self.assertIn("改为 1", hint)
        self.assertIn("SN1", hint)

        hint_none = z.alt_device_hint(
            0, {}, probe_fn=lambda payload, max_index=3, skip=None: [
                {"index": 1, "ok": False}])
        self.assertEqual(hint_none, "")

    def test_probe_once_honors_device_index(self):
        """探测子进程按payload里的device_index打开设备"""
        import zlg_interface as z
        seen = {}

        class FakeBus:
            def __init__(self, **kw):
                seen.update(kw)

            def open(self, retries=None):
                pass

            def read_device_info(self):
                return {"device_serial_number": "SN9"}

            def close(self):
                pass

        orig = z.ZlgCanBus
        z.ZlgCanBus = FakeBus
        try:
            res = z._probe_once({"device_index": 1, "channel": 1,
                                 "bitrate": 250000})
            self.assertTrue(res["ok"])
            self.assertEqual(res["serial"], "SN9")
            self.assertEqual(seen["device_index"], 1)
            self.assertEqual(seen["channel"], 1)
            self.assertEqual(seen["bitrate"], 250000)
        finally:
            z.ZlgCanBus = orig

    def test_can_sender_forwards_device_index(self):
        """CANSender.open_bus 把 can.zlg.device_index 传给 ZlgCanBus"""
        from can_interface import CANSender
        cfg = {"can": {"interface": "zlg", "channel": 0, "bitrate": 500000,
                       "fd": False, "dbitrate": 0, "canfd_standard": 0,
                       "brs": True, "zlg": {"device_index": 1}}}
        tx = CANSender(cfg)
        with mock.patch("zlg_interface.ZlgCanBus") as bus_cls:
            tx.open_bus()
        self.assertEqual(bus_cls.call_args.kwargs["device_index"], 1)

    def test_run_manager_hooks(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        events = []
        rm.on_before_run = lambda: events.append("before")
        rm.on_run_idle = lambda: events.append("idle")

        def fake_spawn(req):
            p = FakeProc(["===== 结果: 1/1 用例通过 ====="])
            p.release.set()
            return p

        rm._spawn = fake_spawn
        rm.submit(RunRequest(run_id=rm.new_run_id(), project_id="p",
                             owner_id="A", owner_label="Alice"))
        for _ in range(80):
            if not rm.running and "idle" in events:
                break
            time.sleep(0.05)
        self.assertIn("before", events)
        self.assertIn("idle", events)
        rm.shutdown()


class TestUploadFolders(unittest.TestCase):
    """上传文件按类型分文件夹存放: uploads/dbc, uploads/matrix, uploads/cases"""

    def test_register_dbc_matrix_save_originals(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = pp.create_project(tmp, "pu", "PU")
            # 矩阵 json → uploads/matrix/ + matrix.json
            mj = {"messages": {"M1": {"msg_id": "0x18FF0F19", "cycle_ms": 100,
                                      "dlc": 8, "signals": {"S1": {
                                          "start_bit": 0, "length": 8,
                                          "scale": 1, "offset": 0, "init": 0}}}},
                  "signal_index": {"S1": "M1"}}
            pp.register_matrix(prof, "my_matrix.json", json.dumps(mj).encode())
            self.assertTrue(os.path.isfile(
                os.path.join(prof.paths.uploads_matrix_dir, "my_matrix.json")))
            self.assertTrue(os.path.isfile(prof.paths.matrix_path))
            # DBC → uploads/dbc/ + dbc/active.dbc
            dbc_txt = ('VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ECU\n\n'
                       'BO_ 256 TestMsg: 8 ECU\n'
                       ' SG_ TestSig : 0|8@1+ (1,0) [0|255] "" ECU\n')
            pp.register_dbc(prof, "my.dbc", dbc_txt.encode())
            self.assertTrue(os.path.isfile(
                os.path.join(prof.paths.uploads_dbc_dir, "my.dbc")))
            self.assertTrue(os.path.isfile(
                os.path.join(prof.paths.dbc_dir, "active.dbc")))
            # 路径分目录
            self.assertTrue(prof.paths.uploads_dbc_dir.endswith(
                os.path.join("uploads", "dbc")))
            self.assertTrue(prof.paths.uploads_matrix_dir.endswith(
                os.path.join("uploads", "matrix")))
            self.assertTrue(prof.paths.uploads_cases_dir.endswith(
                os.path.join("uploads", "cases")))


class TestXlsxReport(unittest.TestCase):
    """上传测试用例拷贝+结果回填 → 输出《测试用例结果报告.xlsx》(原上传xlsx不改)"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_xr_")
        self.prof = pp.create_project(self.tmp, "px", "PX")
        matrix = {"messages": {"AC1": {"msg_id": "0x18FF0F19", "cycle_ms": 100,
                                       "dlc": 8, "signals": {"CCU_ExtAmbT": {
                                           "start_bit": 24, "length": 12,
                                           "scale": 0.1, "offset": -40, "init": 0}}}},
                  "signal_index": {"CCU_ExtAmbT": "AC1"}}
        pp.register_matrix(self.prof, "m.json", json.dumps(matrix).encode())
        self.prof = pp.load_project("px", self.tmp, refresh=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_xlsx(self, path):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果"])
        ws.append(["T-1", "R1", "N", "温度测试一", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = -40℃\n2.模拟发送CCU_ExtAmbT = 85℃",
                   "1.显示-40\n2.显示85"])
        ws.append(["T-2", "R2", "N", "温度测试二", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 0℃", "1.显示0"])
        wb.save(path)

    def test_fill_results_and_report(self):
        import openpyxl
        import yaml
        from xlsx_importer import import_xlsx
        from xlsx_report import write_xlsx_result_report
        from runner import CaseResult, StepResult
        xlsx = os.path.join(self.tmp, "cases.xlsx")
        self._make_xlsx(xlsx)
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx)
        os.makedirs(self.prof.uploads_cases_dir, exist_ok=True)
        up = os.path.join(self.prof.uploads_cases_dir, "cases.xlsx")
        shutil.copy2(xlsx, up)
        data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
        self.assertEqual(data.get("source_xlsx"), "cases.xlsx")
        cids = [c["case_id"] for c in data["cases"]]
        self.assertTrue(all("_src" in c for c in data["cases"]))
        res1 = CaseResult(case_id=cids[0], name="温度测试一",
                          case_type="N", level="P0")
        res1.steps = [
            StepResult(1, "1.模拟发送CCU_ExtAmbT = -40℃", "1.显示-40", True, "ok"),
            StepResult(2, "2.模拟发送CCU_ExtAmbT = 85℃", "2.显示85", True, "ok")]
        res2 = CaseResult(case_id=cids[1], name="温度测试二",
                          case_type="N", level="P0")
        res2.steps = [StepResult(1, "1.模拟发送CCU_ExtAmbT = 0℃",
                                 "1.显示0", False, "不符合")]
        rep, updated = write_xlsx_result_report(
            [res1, res2], self.prof.reports_dir, self.prof,
            stamp="20260101_000000", source_xlsx="cases.xlsx")
        self.assertEqual(os.path.basename(rep), "report_20260101_000000_cases.xlsx")
        self.assertTrue(os.path.isfile(rep))
        # 报告 = 上传用例的拷贝 + 结果回填; 返回的报告拷贝路径就是报告本身
        self.assertEqual(os.path.abspath(updated), os.path.abspath(rep))
        wb = openpyxl.load_workbook(rep)
        ws = wb["IC测试"]
        hdr = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        self.assertNotIn("测试结果", hdr)        # 不再新增/保留"测试结果"文本列
        self.assertEqual(hdr[-1], "P/F")         # 原表没有P/F列时新增 P/F 列
        rc = hdr.index("P/F") + 1
        self.assertEqual(ws.cell(row=2, column=rc).value, "P")
        self.assertEqual(ws.cell(row=3, column=rc).value, "F")
        # 逐步骤明细sheet(图2式: 步骤/期望/步骤结果)
        self.assertIn("测试结果明细", wb.sheetnames)
        dws = wb["测试结果明细"]
        steps = [dws.cell(row=i, column=6).value
                 for i in range(2, dws.max_row + 1)]
        self.assertTrue(any("CCU_ExtAmbT = -40℃" in str(v) for v in steps))
        exps = [dws.cell(row=i, column=7).value
                for i in range(2, dws.max_row + 1)]
        self.assertTrue(any("显示-40" in str(v) for v in exps))
        # 上传的原始测试用例xlsx保持原样(不被回填/改写)
        wb2 = openpyxl.load_workbook(up)
        hdr2 = [wb2["IC测试"].cell(row=1, column=c).value
                for c in range(1, wb2["IC测试"].max_column + 1)]
        self.assertNotIn("P/F", hdr2)
        self.assertEqual(len(hdr2), 9)
        self.assertNotIn("测试结果明细", wb2.sheetnames)

    def test_fill_into_existing_pf_column(self):
        """原表已有 P/F 列时: 结果回填到该列(P/F), 不再新增'测试结果'列"""
        import openpyxl
        import shutil
        import yaml
        from xlsx_importer import import_xlsx
        from xlsx_report import write_xlsx_result_report
        from runner import CaseResult, StepResult
        xlsx = os.path.join(self.tmp, "pf_cases.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果", "P/F",
                   "实际结果及其他说明", "BUG ID", "自动化"])
        ws.append(["T-1", "R1", "N", "温度测试一", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = -40℃", "1.显示-40", "P", "", "", "是"])
        ws.append(["T-2", "R2", "N", "温度测试二", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 0℃", "1.显示0", "P", "", "", "是"])
        wb.save(xlsx)
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx)
        os.makedirs(self.prof.uploads_cases_dir, exist_ok=True)
        up = os.path.join(self.prof.uploads_cases_dir, "pf_cases.xlsx")
        shutil.copy2(xlsx, up)
        cids = [c["case_id"] for c in
                yaml.safe_load(open(r["yaml"], encoding="utf-8"))["cases"]]
        res1 = CaseResult(case_id=cids[0], name="温度测试一",
                          case_type="N", level="P0")
        res1.steps = [StepResult(1, "a", "b", True, "ok")]
        res2 = CaseResult(case_id=cids[1], name="温度测试二",
                          case_type="N", level="P0")
        res2.steps = [StepResult(1, "a", "b", False, "no")]
        rep, _updated = write_xlsx_result_report(
            [res1, res2], self.prof.reports_dir, self.prof,
            stamp="20260101_000001", source_xlsx="pf_cases.xlsx")
        wb2 = openpyxl.load_workbook(rep)
        ws2 = wb2["IC测试"]
        hdr = [ws2.cell(row=1, column=c).value
               for c in range(1, ws2.max_column + 1)]
        self.assertNotIn("测试结果", hdr)          # 不再新增列
        pf = hdr.index("P/F") + 1
        self.assertEqual(ws2.cell(row=2, column=pf).value, "P")
        self.assertEqual(ws2.cell(row=3, column=pf).value, "F")

    def test_untested_rows_keep_nt_na(self):
        """未测试的用例维持原有 NT/NA/P/F 填充不被覆盖"""
        import openpyxl
        import shutil
        import yaml
        from xlsx_importer import import_xlsx
        from xlsx_report import write_xlsx_result_report
        from runner import CaseResult, StepResult
        xlsx = os.path.join(self.tmp, "pf_nt.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果", "P/F",
                   "实际结果及其他说明", "BUG ID", "自动化"])
        ws.append(["T-1", "R1", "N", "用例一", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 0℃", "1.显示0", "NT", "", "", "是"])
        ws.append(["T-2", "R2", "N", "用例二", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 35℃", "1.显示35", "NA", "", "", "是"])
        ws.append(["T-3", "R3", "N", "用例三", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 85℃", "1.显示85", "F", "", "", "是"])
        wb.save(xlsx)
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx)
        os.makedirs(self.prof.uploads_cases_dir, exist_ok=True)
        up = os.path.join(self.prof.uploads_cases_dir, "pf_nt.xlsx")
        shutil.copy2(xlsx, up)
        cids = [c["case_id"] for c in
                yaml.safe_load(open(r["yaml"], encoding="utf-8"))["cases"]]
        # 只执行第1条(通过), 其余两条未测试
        res1 = CaseResult(case_id=cids[0], name="用例一",
                          case_type="N", level="P0")
        res1.steps = [StepResult(1, "a", "b", True, "ok")]
        rep, _ = write_xlsx_result_report(
            [res1], self.prof.reports_dir, self.prof,
            stamp="20260101_000002", source_xlsx="pf_nt.xlsx")
        wb2 = openpyxl.load_workbook(rep)
        ws2 = wb2["IC测试"]
        hdr = [ws2.cell(row=1, column=c).value
               for c in range(1, ws2.max_column + 1)]
        pf = hdr.index("P/F") + 1
        self.assertEqual(ws2.cell(row=2, column=pf).value, "P")   # 已执行 → P
        self.assertEqual(ws2.cell(row=3, column=pf).value, "NA")  # 未测试保持
        self.assertEqual(ws2.cell(row=4, column=pf).value, "F")   # 未测试保持

    def test_delete_leftover_result_column(self):
        """原表残留历史版本新增的『测试结果』列(N列): 删除该列, 只回填 P/F 列"""
        import openpyxl
        import shutil
        import yaml
        from xlsx_importer import import_xlsx
        from xlsx_report import write_xlsx_result_report
        from runner import CaseResult, StepResult
        xlsx = os.path.join(self.tmp, "pf_extra.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "IC测试"
        ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                   "前提条件", "级别", "测试步骤", "期望结果", "P/F",
                   "实际结果及其他说明", "BUG ID", "自动化", "测试结果"])
        ws.append(["T-1", "R1", "N", "用例一", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 0℃", "1.显示0", "F", "", "", "是",
                   "失败"])
        ws.append(["T-2", "R2", "N", "用例二", "", "", "P0",
                   "1.模拟发送CCU_ExtAmbT = 35℃", "1.显示35", "NT", "", "", "是",
                   "通过"])
        wb.save(xlsx)
        ctx = cv.ConversionContext.from_profile(self.prof)
        r = import_xlsx(xlsx, out_dir=self.prof.cases_dir,
                        only_simulatable=False, ctx=ctx)
        os.makedirs(self.prof.uploads_cases_dir, exist_ok=True)
        up = os.path.join(self.prof.uploads_cases_dir, "pf_extra.xlsx")
        shutil.copy2(xlsx, up)
        cids = [c["case_id"] for c in
                yaml.safe_load(open(r["yaml"], encoding="utf-8"))["cases"]]
        res1 = CaseResult(case_id=cids[0], name="用例一",
                          case_type="N", level="P0")
        res1.steps = [StepResult(1, "a", "b", True, "ok")]
        rep, _ = write_xlsx_result_report(
            [res1], self.prof.reports_dir, self.prof,
            stamp="20260101_000003", source_xlsx="pf_extra.xlsx")
        wb2 = openpyxl.load_workbook(rep)
        ws2 = wb2["IC测试"]
        hdr = [ws2.cell(row=1, column=c).value
               for c in range(1, ws2.max_column + 1)]
        self.assertNotIn("测试结果", hdr)          # N列被删除
        self.assertEqual(len(hdr), 13)
        pf = hdr.index("P/F") + 1
        self.assertEqual(ws2.cell(row=2, column=pf).value, "P")   # 已执行
        self.assertEqual(ws2.cell(row=3, column=pf).value, "NT")  # 未测试保持


class TestStepDisplay(unittest.TestCase):
    """按Excel原样展示步骤: 保留纯人工用例 + 隐藏内部恢复步 + 去人工标记 + 显示前提"""

    def test_import_manual_cases_and_display(self):
        import openpyxl
        import yaml
        from xlsx_importer import import_xlsx
        with tempfile.TemporaryDirectory() as tmp:
            prof = pp.create_project(tmp, "pd", "PD")
            self.assertFalse(prof.import_cfg["only_simulatable"])
            matrix = {"messages": {"AC1": {"msg_id": "0x18FF0F19", "cycle_ms": 100,
                                           "dlc": 8, "signals": {"CCU_ExtAmbT": {
                                               "start_bit": 24, "length": 12,
                                               "scale": 0.1, "offset": -40, "init": 0}}}},
                      "signal_index": {"CCU_ExtAmbT": "AC1"}}
            pp.register_matrix(prof, "m.json", json.dumps(matrix).encode())
            prof = pp.load_project("pd", tmp, refresh=True)
            xlsx = os.path.join(tmp, "c.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "IC常显"
            ws.append(["用例ID", "需求编号", "类型", "用例名称", "设计方法",
                       "前提条件", "级别", "测试步骤", "期望结果"])
            ws.append(["A", "R", "N", "车外温度", "需求分析",
                       "1.电压24v\n2.IGN ON", "P0",
                       "1.车辆冷启动\n2.车外稳定显示范围\n3.显示分辨率",
                       "1.3秒内显示车外温度为“--℃”\n2.显示范围：-40℃ - +85℃\n3.1℃"])
            ws.append(["B", "R", "N", "信号丢失", "", "", "P0",
                       "1.模拟发送CCU_ExtAmbT = 35℃\n2.报文超时≥TMsg_Cyclex10（1000ms）\n"
                       "3.重新发送CCU_ExtAmbT = 35℃",
                       "1.显示35\n2.显示--\n3.显示35"])
            wb.save(xlsx)
            ctx = cv.ConversionContext.from_profile(prof)
            r = import_xlsx(xlsx, out_dir=prof.cases_dir,
                            only_simulatable=False, ctx=ctx)
            self.assertEqual(r["imported"], 2)        # 纯人工用例也保留
            data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
            by_name = {c["name"]: c for c in data["cases"]}
            self.assertEqual(by_name["车外温度"].get("pre"), "1.电压24v\n2.IGN ON")
            # 纯人工步骤带 manual 标记(编辑文本后 runner 仍能识别为人工验证点)
            self.assertTrue(all(s.get("manual") for s in by_name["车外温度"]["steps"]))
            store = ProjectStore(prof, OverridesStore(prof.overrides_path))
            det = store.module_detail("IC常显")
            cases = {c["name"]: c for g in det["groups"] for c in g["cases"]}
            c1 = cases["车外温度"]
            self.assertEqual(c1["pre"], "1.电压24v\n2.IGN ON")
            self.assertEqual([s["action"] for s in c1["steps"]],
                             ["1.车辆冷启动", "2.车外稳定显示范围", "3.显示分辨率"])
            self.assertEqual(c1["steps"][0]["expect"], "3秒内显示车外温度为“--℃”")
            c2 = cases["信号丢失"]
            # 隐藏内部自动恢复步: 展示步数与Excel步骤行一致(3步), 序号连续
            self.assertEqual(len(c2["steps"]), 3)
            self.assertFalse(any("恢复" in s["action"] for s in c2["steps"]))
            self.assertEqual([s["index"] for s in c2["steps"]], [1, 2, 3])


class TestTextOverride(unittest.TestCase):
    """用例步骤/期望结果文本可编辑(与信号覆盖一起保存在overrides)"""

    def test_edit_action_expect_and_manual_flag(self):
        import yaml
        from signal_overrides import apply_to_case
        with tempfile.TemporaryDirectory() as tmp:
            prof = pp.create_project(tmp, "pt", "PT")
            cases = {"cases": [
                {"case_id": "M-001", "name": "车外温度", "module": "IC常显",
                 "type": "N", "level": "P0", "steps": [
                     {"op": "tx", "action": "1.模拟发送CCU_ExtAmbT = 35℃",
                      "msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT",
                      "value": 35, "expect": "1.车外温度显示 35 ℃"},
                     {"op": "wait", "action": "2.车辆冷启动 [人工验证点]",
                      "duration_ms": 10, "expect": "2.3秒内显示--℃"}]}]}
            os.makedirs(prof.cases_dir, exist_ok=True)
            with open(os.path.join(prof.cases_dir,
                                   "imported_20260101_000000.yaml"), "w",
                      encoding="utf-8") as f:
                yaml.safe_dump(cases, f, allow_unicode=True)
            store = ProjectStore(prof, OverridesStore(prof.overrides_path))
            store.overrides.set("M-001", [
                {"index": 1, "action": "1.自定义步骤文本",
                 "expect": "1.自定义期望结果"},
                {"index": 2, "action": "2.车辆冷启动(修改后)"}])
            store.invalidate()
            det = store.module_detail("IC常显")
            c = det["groups"][0]["cases"][0]
            self.assertTrue(c["overridden"])
            self.assertEqual(c["steps"][0]["action"], "1.自定义步骤文本")
            self.assertEqual(c["steps"][0]["expect"], "1.自定义期望结果")
            self.assertEqual(c["steps"][1]["action"], "2.车辆冷启动(修改后)")
            # 编辑人工验证点文本后仍保留 manual 标记(runner 继续弹步骤级人工确认)
            case = {"case_id": "M-001", "steps": [
                {"op": "tx", "action": "1.模拟发送CCU_ExtAmbT = 35℃",
                 "msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT",
                 "value": 35, "expect": "1.车外温度显示 35 ℃"},
                {"op": "wait", "action": "2.车辆冷启动 [人工验证点]",
                 "duration_ms": 10, "expect": "x"}]}
            self.assertTrue(apply_to_case(case, store.overrides.load()))
            self.assertEqual(case["steps"][1]["action"], "2.车辆冷启动(修改后)")
            self.assertTrue(case["steps"][1].get("manual"))


class TestStepConfirmPrompt(unittest.TestCase):
    """步骤级人工确认弹窗内容应包含所属用例与期望结果"""

    def test_prompt_includes_case_and_expect(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())

        def fake_spawn(req):
            return FakeProc([
                "【人工确认】用例 IC常显-023 当前档位 — 步骤2: 2.报文超时＜TMsg_Cyclex10（1000ms）",
                "  期望结果: 2.车外温度显示 35 ℃",
                "  符合=y / 不符合=n / 跳过=s  [120s超时=n]:",
            ])

        rm._spawn = fake_spawn
        rm.submit(RunRequest(run_id=rm.new_run_id(), project_id="p",
                             owner_id="A", owner_label="Alice"))
        s = {}
        for _ in range(60):
            s = rm.snapshot("A", 0)
            if s["confirm_prompt"]:
                break
            time.sleep(0.05)
        self.assertEqual(s["confirm_kind"], "step")
        self.assertIn("IC常显-023", s["confirm_prompt"])
        self.assertIn("期望结果", s["confirm_prompt"])
        self.assertIn("车外温度显示 35 ℃", s["confirm_prompt"])
        if rm.proc is not None:
            rm.proc.release.set()
        for _ in range(40):
            if not rm.running:
                break
            time.sleep(0.05)
        rm.shutdown()


class TestCanBusyAutoRetry(unittest.TestCase):
    """测试子进程因CAN通道未打开(rc=2)退出时, 服务端自动释放连接并换新进程重跑"""

    def test_auto_retry_on_can_busy(self):
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        # 测试中缩短退避(生产默认总和≈100s覆盖ZLG固件自愈窗口)
        rm.CAN_AUTO_RETRY_DELAYS = (0.05, 0.05)
        calls = {"n": 0, "before": 0}

        def fake_spawn(req):
            calls["n"] += 1
            p = FakeProc(["[错误] CAN通道打开失败: ZCAN_StartCAN失败 channel=0"])
            p.returncode = 2 if calls["n"] == 1 else 0
            p.release.set()
            return p

        rm._spawn = fake_spawn
        rm.on_before_run = lambda: calls.__setitem__("before",
                                                     calls["before"] + 1)
        rm.submit(RunRequest(run_id=rm.new_run_id(), project_id="p",
                             owner_id="A", owner_label="A"))
        for _ in range(120):
            if not rm.running and calls["n"] >= 2:
                break
            time.sleep(0.05)
        self.assertEqual(calls["n"], 2)          # 自动重跑一次
        self.assertGreaterEqual(calls["before"], 2)
        rm.shutdown()

    def test_auto_retry_delays_cover_heal_window(self):
        """自动重跑退避总和需覆盖 ZLG 固件 1~2分钟自愈窗口"""
        total = sum(RunManager.CAN_AUTO_RETRY_DELAYS)
        self.assertGreaterEqual(total, 80.0)
        self.assertEqual(RunManager.CAN_AUTO_RETRY_DELAYS,
                         tuple(sorted(RunManager.CAN_AUTO_RETRY_DELAYS)))

    def test_auto_retry_stops_when_alt_device_available(self):
        """当前设备号故障且探测到另一设备可用 → 停止自动重连并提示切换设备号"""
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        rm.CAN_AUTO_RETRY_DELAYS = (0.02, 0.02)
        rm.zlg_alt_hint = lambda cur, payload: (
            f"当前ZLG设备号{cur}打开失败; 检测到可用 设备号1 — 请改为 1")
        calls = {"n": 0}

        def fake_spawn(req):
            calls["n"] += 1
            p = FakeProc(["[错误] CAN通道打开失败: ZCAN_StartCAN失败 index=0"])
            p.returncode = 2
            p.release.set()
            return p

        rm._spawn = fake_spawn
        req = RunRequest(run_id=rm.new_run_id(), project_id="p",
                         owner_id="A", owner_label="A",
                         interface="zlg", device_index="0")
        rm.submit(req)
        for _ in range(120):
            if not rm.running:
                break
            time.sleep(0.05)
        self.assertEqual(calls["n"], 1)          # 不再盲目重连
        s = rm.snapshot("A", 0)
        self.assertFalse(s["running"])
        self.assertIn("设备号1", s["last_error"])
        self.assertFalse(s["retrying"])
        logs = "\n".join(rm.log.snapshot(0)[0])
        self.assertIn("停止自动重连", logs)
        rm.shutdown()

    def test_alt_device_probe_payload(self):
        """RunManager 传给探测回调的参数(通道/波特率/FD/当前序号)"""
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        got = {}

        def hint(cur, payload):
            got["cur"] = cur
            got["payload"] = payload
            return ""

        rm.zlg_alt_hint = hint
        req = RunRequest(run_id=rm.new_run_id(), project_id="p",
                         owner_id="A", owner_label="A",
                         interface="zlg", channel="1", device_index="1",
                         bitrate="250000", protocol="canfd",
                         dbitrate="2000000", canfd_standard="noniso",
                         brs=True, abit_sample=80)
        self.assertEqual(rm._alt_device_hint(req), "")
        self.assertEqual(got["cur"], 1)
        self.assertEqual(got["payload"]["channel"], 1)
        self.assertEqual(got["payload"]["bitrate"], 250000)
        self.assertEqual(got["payload"]["data_bitrate"], 2000000)
        self.assertTrue(got["payload"]["fd"])
        self.assertEqual(got["payload"]["canfd_standard"], 1)
        self.assertEqual(got["payload"]["abit_sample"], 80)
        # 非zlg接口不探测
        req.interface = "virtual"
        got.clear()
        self.assertEqual(rm._alt_device_hint(req), "")
        self.assertEqual(got, {})
        rm.shutdown()

    def test_auto_retry_exhausted_reports_error(self):
        """所有重跑都失败(rc=2) → 最终给出错误横幅, 不会无限重试"""
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())
        rm.CAN_AUTO_RETRY_DELAYS = (0.02, 0.02)
        calls = {"n": 0}

        def fake_spawn(req):
            calls["n"] += 1
            p = FakeProc(["[错误] CAN通道打开失败: ZCAN_StartCAN失败 channel=0"])
            p.returncode = 2
            p.release.set()
            return p

        rm._spawn = fake_spawn
        rm.submit(RunRequest(run_id=rm.new_run_id(), project_id="p",
                             owner_id="A", owner_label="A"))
        for _ in range(200):
            if not rm.running:
                break
            time.sleep(0.05)
        self.assertEqual(calls["n"], 1 + len(rm.CAN_AUTO_RETRY_DELAYS))
        s = rm.snapshot("A", 0)
        self.assertIn("通道打开失败", s["last_error"])
        self.assertFalse(s["running"])
        rm.shutdown()


class TestCaseVerdicts(unittest.TestCase):
    """用例最近一次运行结果(通过P/失败F): 供模块视图卡片边框上色"""

    def test_verdicts_captured_from_child_output(self):
        from run_manager import RunManager, RunRequest, CASE_VERDICT_RE
        self.assertEqual(CASE_VERDICT_RE.search(
            "12:00:01 INFO ic_popup.runner: 用例 IC常显-017 结果: P").groups(),
            ("IC常显-017", "P"))
        self.assertEqual(CASE_VERDICT_RE.search(
            "用例 IC常显-018 结果: F").groups(), ("IC常显-018", "F"))
        self.assertIsNone(CASE_VERDICT_RE.search("用例 X-1 结果: PASS"))
        rm = RunManager(rt.CODE_ROOT, tempfile.gettempdir())

        def fake_spawn(req):
            p = FakeProc([
                "12:00:01 INFO ic_popup.runner: 用例 C-1 结果: P",
                "12:00:02 INFO ic_popup.runner: 用例 C-2 结果: F",
                "===== 结果: 1/2 用例通过 =====",
            ])
            p.release.set()
            return p

        rm._spawn = fake_spawn
        rm.submit(RunRequest(run_id=rm.new_run_id(), project_id="p",
                             owner_id="A", owner_label="Alice"))
        for _ in range(60):
            if not rm.running:
                break
            time.sleep(0.05)
        snap = rm.snapshot("A", 0)
        self.assertEqual(snap["case_verdicts"],
                         {"C-1": "P", "C-2": "F"})
        rm.shutdown()


class TestRandomCodeAndHardwire(unittest.TestCase):
    """故障码待定→范围内随机值; 硬线触发用例不做自动转换"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_hw_")
        self.prof = pp.create_project(self.tmp, "hw", "HW")
        matrix = {"messages": {"G": {"msg_id": "0x18FF0A03", "cycle_ms": 10,
                                     "dlc": 8, "signals": {
                                         "RCDM_TCUMFltCode": {
                                             "start_bit": 24, "length": 8,
                                             "scale": 1, "offset": 0,
                                             "init": 0}}}},
                  "signal_index": {"RCDM_TCUMFltCode": "G"}}
        pp.register_matrix(self.prof, "m.json", json.dumps(matrix).encode())
        self.prof = pp.load_project("hw", self.tmp, refresh=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _import(self, rows):
        import openpyxl
        import yaml
        from xlsx_importer import import_xlsx
        xlsx = os.path.join(self.tmp, "hw.xlsx")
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
        return r, yaml.safe_load(open(r["yaml"], encoding="utf-8"))["cases"]

    def test_pending_fault_code_random_value(self):
        pre = "1.电压24v\n3.信号定义：0x18FF0A03，RCDM_TCUMFltCode，周期10ms"
        r, cases = self._import([
            ["T-1", "R1", "A", "故障码待定", "", pre, "P0",
             "1.RCDM_TCUMFltCode  =（故障码待定）", "1.点亮指示灯"]])
        steps = cases[0]["steps"]
        self.assertEqual(steps[0]["op"], "tx")
        self.assertEqual(steps[0]["msg"], "MSG_18FF0A03")
        self.assertEqual(steps[0]["signal"], "RCDM_TCUMFltCode")
        self.assertGreaterEqual(steps[0]["value"], 2)
        self.assertLessEqual(steps[0]["value"], 254)
        self.assertEqual(cases[0]["_stats"]["manual_points"], 0)

    def test_hardwire_case_skipped(self):
        r, cases = self._import([
            ["H-1", "R1", "N", "硬线气压显示", "", "1.电压24v\n3.硬线引脚：B5/B6",
             "P0", "1.B5/B6硬线检测模拟输入电压值=1.75V", "1.显示0.5MPa"],
            ["N-1", "R2", "N", "CAN用例", "", "1.电压24v",
             "P0", "1.RCDM_TCUMFltCode = 1", "1.亮"]])
        ids = [c["case_id"] for c in cases]
        self.assertNotIn("H-1", ids)               # 硬线触发用例不转换
        self.assertIn("N-1", ids)
        self.assertTrue(any("硬线" in s[1] for s in r["skipped"]))

    def test_config_word_hardwire_not_skipped(self):
        """涉及配置字的用例不再屏蔽转换(即使含硬线)"""
        pre = "1.电压24v\n3.硬线信号：\n5.配置字：\nABSESCCtrlrCfg==01:科密"
        r, cases = self._import([
            ["C-1", "R1", "N", "挂车ABS报警指示灯", "", pre, "P0",
             "1.CCU_x =1", "1.点亮指示灯"]])
        ids = [c["case_id"] for c in cases]
        self.assertIn("C-1", ids)                  # 配置字用例保留
        self.assertFalse(any("硬线" in s[1] for s in r["skipped"]))


class TestStepDedupe(unittest.TestCase):
    """提取/导入步骤去重: 相同步骤只保留一条(忽略编号/空白); 同一步多个信号tx合并展示"""

    def test_dedupe_identical_steps_ignore_numbering(self):
        from xlsx_importer import _dedupe_steps
        steps = [
            {"op": "tx", "action": "1.模拟发送A=1", "expect": "1.亮",
             "msg": "M", "signal": "A", "value": 1},
            {"op": "tx", "action": "1.模拟发送A=1", "expect": "1.亮",
             "msg": "M", "signal": "A", "value": 1},
            {"op": "tx", "action": "2.模拟发送A=2", "expect": "2.灭",
             "msg": "M", "signal": "A", "value": 2},
            {"op": "tx", "action": "2.模拟发送A=2", "expect": "2.灭",
             "msg": "M", "signal": "A", "value": 2},
            {"op": "tx", "action": "2.模拟发送A=2", "expect": "2.灭",
             "msg": "M", "signal": "A", "value": 2},
        ]
        out = _dedupe_steps(steps)
        self.assertEqual(len(out), 2)
        self.assertEqual([x["value"] for x in out], [1, 2])
        # 重新编号连续
        self.assertTrue(out[0]["action"].startswith("1."))
        self.assertTrue(out[1]["action"].startswith("2."))

    def test_multi_signal_same_step_grouped(self):
        """同一步骤拆出的多个信号 tx 视为同一逻辑步骤(共享序号)"""
        from xlsx_importer import _dedupe_steps
        steps = [
            {"op": "tx", "action": "1.模拟发送A=1且B=1", "expect": "1.亮",
             "msg": "M", "signal": "A", "value": 1},
            {"op": "tx", "action": "1.模拟发送A=1且B=1", "expect": "1.亮",
             "msg": "M", "signal": "B", "value": 1},
            {"op": "tx", "action": "2.模拟发送A=0", "expect": "2.灭",
             "msg": "M", "signal": "A", "value": 0},
        ]
        out = _dedupe_steps(steps)
        self.assertEqual(len(out), 3)               # 不同信号都保留
        self.assertTrue(out[0]["action"].startswith("1."))
        self.assertTrue(out[1]["action"].startswith("1."))  # 同一步共享编号
        self.assertTrue(out[2]["action"].startswith("2."))

    def test_case_store_display_merges_duplicates(self):
        """模块视图展示: 重复步骤(不同编号同内容)合并为一行"""
        import tempfile, shutil, yaml
        tmp = tempfile.mkdtemp(prefix="ic_dd_")
        try:
            prof = pp.create_project(tmp, "pd", "PD")
            cases = {"cases": [
                {"case_id": "D-001", "name": "去重", "module": "M", "type": "N",
                 "level": "P0", "steps": [
                     {"op": "tx", "action": "1.发送A=1", "expect": "1.亮",
                      "msg": "MSG_1", "signal": "A", "value": 1},
                     {"op": "tx", "action": "1.发送A=1", "expect": "1.亮",
                      "msg": "MSG_1", "signal": "A", "value": 1},
                     {"op": "tx", "action": "1.发送A=1", "expect": "1.亮",
                      "msg": "MSG_1", "signal": "A", "value": 1},
                     {"op": "tx", "action": "2.发送A=0", "expect": "2.灭",
                      "msg": "MSG_1", "signal": "A", "value": 0},
                 ]}]}
            os.makedirs(prof.cases_dir, exist_ok=True)
            with open(os.path.join(prof.cases_dir,
                                   "imported_20260101_000000.yaml"), "w",
                      encoding="utf-8") as f:
                yaml.safe_dump(cases, f, allow_unicode=True)
            store = ProjectStore(prof, OverridesStore(prof.overrides_path))
            det = store.module_detail("M")
            c = det["groups"][0]["cases"][0]
            self.assertEqual(c["step_count"], 2)    # 重复的合并为一行
            self.assertEqual([s["index"] for s in c["steps"]], [1, 2])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestCaseIdFromUid(unittest.TestCase):
    """用例唯一标识符(uid)映射: 导入用例 case_id 使用 Excel 的'用例唯一标识符'列,
    重复时追加 -2; 无效uid(如单字母)回退 module-序号; 回填映射与导入一致"""

    def test_valid_uid(self):
        from xlsx_importer import valid_uid
        self.assertEqual(valid_uid("IC常显-001"), "IC常显-001")
        self.assertEqual(valid_uid("IPC常显-012"), "IPC常显-012")
        self.assertEqual(valid_uid("d"), "")
        self.assertEqual(valid_uid(""), "")

    def test_import_uses_uid_and_dedupe(self):
        import openpyxl
        import yaml
        from xlsx_importer import import_xlsx
        from xlsx_report import _case_map_from_xlsx
        with tempfile.TemporaryDirectory() as tmp:
            prof = pp.create_project(tmp, "pu", "PU")
            xlsx = os.path.join(tmp, "u.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "IC常显"
            ws.append(["用例唯一标识符", "系统需求编号", "类型", "用例名称", "设计方法",
                       "前提条件", "级别", "测试步骤", "期望结果", "P/F"])
            ws.append(["IC常显-101", "R", "N", "温度A", "", "", "P0",
                       "1.模拟发送X = 1\n1.模拟发送X = 1",
                       "1.显示1\n1.显示1", "NT"])
            ws.append(["IC常显-102", "R", "N", "温度B", "", "", "P0",
                       "1.模拟发送X = 2", "1.显示2", "NT"])
            wb.save(xlsx)
            ctx = cv.ConversionContext.from_profile(prof)
            r = import_xlsx(xlsx, out_dir=prof.cases_dir,
                            only_simulatable=False, ctx=ctx)
            data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
            ids = [c["case_id"] for c in data["cases"]]
            self.assertEqual(ids, ["IC常显-101", "IC常显-102"])   # 使用Excel uid
            cmap = _case_map_from_xlsx(xlsx)
            self.assertIn("IC常显-101", cmap)
            self.assertEqual(cmap["IC常显-102"]["row"], 3)


class TestNotEqualCancel(unittest.TestCase):
    """步骤 '信号 ≠ N' 的转换: 识别为可模拟tx, 发送 N-1(≠1→0, ≠3→2), ≠0→1"""

    def test_ne_cancel_value(self):
        import openpyxl
        import yaml
        from xlsx_importer import import_xlsx, step_simulatable
        self.assertTrue(step_simulatable("2.BMS_PackFireAlarm≠ 0x1"))
        self.assertTrue(step_simulatable("2.BMS_BMSFltLvl ≠ 0x3"))
        with tempfile.TemporaryDirectory() as tmp:
            prof = pp.create_project(tmp, "pn", "PN")
            matrix = {"messages": {"M": {"msg_id": "0x18FF09F3", "cycle_ms": 100,
                                         "dlc": 8, "signals": {"BMS_PackFireAlarm": {
                                             "start_bit": 0, "length": 1,
                                             "scale": 1, "offset": 0, "init": 0}}}},
                      "signal_index": {"BMS_PackFireAlarm": "M"}}
            pp.register_matrix(prof, "m.json", json.dumps(matrix).encode())
            prof = pp.load_project("pn", tmp, refresh=True)
            xlsx = os.path.join(tmp, "ne.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "IC报警弹窗"
            ws.append(["用例唯一标识符", "系统需求编号", "类型", "用例名称", "设计方法",
                       "前提条件", "级别", "测试步骤", "期望结果"])
            ws.append(["IC报警弹窗-NE1", "R", "N", "热失控", "", "1.电压24v", "P0",
                       "1.BMS_PackFireAlarm= 0x1\n2.BMS_PackFireAlarm≠ 0x1",
                       "1.一直提示\n2.取消弹窗"])
            wb.save(xlsx)
            ctx = cv.ConversionContext.from_profile(prof)
            r = import_xlsx(xlsx, out_dir=prof.cases_dir,
                            only_simulatable=False, ctx=ctx)
            data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
            steps = data["cases"][0]["steps"]
            self.assertEqual(steps[0]["op"], "tx")
            self.assertEqual(steps[0]["value"], 1)
            self.assertEqual(steps[1]["op"], "tx")        # 不再是 wait
            self.assertEqual(steps[1]["signal"], "BMS_PackFireAlarm")
            self.assertEqual(steps[1]["value"], 0)        # ≠1 → 发 0


class TestEqTypoNormalize(unittest.TestCase):
    """用例笔误 '信号= =0'(中间多空格) → 仍识别为tx步骤"""

    def test_eq_typo(self):
        import openpyxl
        import yaml
        from xlsx_importer import import_xlsx, step_simulatable
        self.assertTrue(step_simulatable("2.CCU_WhlDftlLockSts =0"))
        with tempfile.TemporaryDirectory() as tmp:
            prof = pp.create_project(tmp, "pe", "PE")
            matrix = {"messages": {"M": {"msg_id": "0x18F34ED0", "cycle_ms": 100,
                                         "dlc": 8, "signals": {"CCU_WhlDftlLockSts": {
                                             "start_bit": 38, "length": 1,
                                             "scale": 1, "offset": 0, "init": 0}}}},
                      "signal_index": {"CCU_WhlDftlLockSts": "M"}}
            pp.register_matrix(prof, "m.json", json.dumps(matrix).encode())
            prof = pp.load_project("pe", tmp, refresh=True)
            xlsx = os.path.join(tmp, "eq.xlsx")
            wb = openpyxl.Workbook(); ws = wb.active; ws.title = "IC报警弹窗"
            ws.append(["用例唯一标识符", "系统需求编号", "类型", "用例名称", "设计方法",
                       "前提条件", "级别", "测试步骤", "期望结果"])
            ws.append(["IC报警弹窗-EQ1", "R", "N", "轮间差速锁", "", "1.电压24v", "P0",
                       "1.CCU_WhlDftlLockSts=0x1\n2.CCU_WhlDftlLockSts= =0",
                       "1.提示\n2.取消弹窗"])
            wb.save(xlsx)
            ctx = cv.ConversionContext.from_profile(prof)
            r = import_xlsx(xlsx, out_dir=prof.cases_dir,
                            only_simulatable=False, ctx=ctx)
            data = yaml.safe_load(open(r["yaml"], encoding="utf-8"))
            steps = data["cases"][0]["steps"]
            self.assertEqual(steps[1]["op"], "tx")
            self.assertEqual(steps[1]["signal"], "CCU_WhlDftlLockSts")
            self.assertEqual(steps[1]["value"], 0)


class TestPauseAutoTx(unittest.TestCase):
    """人工判定弹窗出现时停止自动测试: 暂停CAN周期发送, 判定后恢复"""

    @staticmethod
    def _make_sender():
        from can_interface import CANSender, MessageDef, SignalDef
        cfg = {"can": {"interface": "virtual", "channel": "0", "bitrate": 500000,
                       "tx": {"task_period_ms": 5}}}
        tx = CANSender(cfg)
        sent = []

        class FakeBus:
            def send(self, frame):
                sent.append(bytes(frame.data))

        tx.bus = FakeBus()                # 不走真实设备, 只记录发送帧
        tx.register_message(MessageDef(
            name="MSG_1", msg_id=0x18F348D0, cycle_ms=10,
            signals={"S": SignalDef(start_bit=44, length=3, init=0)}))
        tx.register_message(MessageDef(
            name="MSG_2", msg_id=0x18F34ED0, cycle_ms=10,
            signals={"S2": SignalDef(start_bit=0, length=1, init=0)}))
        return tx, sent

    def test_pause_stops_sending_and_resume_restores(self):
        tx, sent = self._make_sender()
        tx.enable_only(["MSG_1"], reset=True)
        tx.tx_signal("MSG_1", "S", 3)
        tx.start()
        try:
            time.sleep(0.1)
            self.assertGreater(len(sent), 0)
            tx.pause()
            time.sleep(0.05)              # 等在途周期结束
            n = len(sent)
            time.sleep(0.1)
            self.assertEqual(len(sent), n)      # 暂停期间不再发送
            tx.resume()
            time.sleep(0.1)
            self.assertGreater(len(sent), n)    # 判定后恢复发送
        finally:
            tx.shutdown()

    def test_resume_restores_scope_only(self):
        tx, _sent = self._make_sender()
        tx.enable_only(["MSG_1"], reset=True)
        tx.pause()
        self.assertFalse(tx.is_enabled("MSG_1"))
        tx.resume()
        self.assertTrue(tx.is_enabled("MSG_1"))
        self.assertFalse(tx.is_enabled("MSG_2"))   # 用例范围外的仍保持停发

    def test_runner_pauses_tx_around_confirms(self):
        from runner import PopupTestRunner, CaseResult
        events = []

        class FakeCan:
            def enable_only(self, names, reset=True):
                pass

            def pause(self):
                events.append("pause")

            def resume(self):
                events.append("resume")

            def tx_signal(self, *a):
                pass

            def clear_signals(self, msg):
                pass

            registered = []

        can = FakeCan()
        runner = PopupTestRunner(
            can, None, {"step_interval_ms": 0}, manual=True, case_confirm=True,
            case_confirm_cb=lambda *a: (events.append("case_confirm"), "pass")[1])
        runner._ask_yn = lambda: "y"       # 步骤级确认直接给"符合", 不读stdin
        cr = CaseResult(case_id="X-1", name="n", case_type="N", level="P0")
        steps = [
            {"op": "tx", "action": "1.发送", "msg": "M", "signal": "S",
             "value": 1, "expect": "1.亮"},
            {"op": "wait", "action": "2.人工验证点", "duration_ms": 1,
             "expect": "2.亮", "manual": True},
        ]
        runner.run_case(cr, steps)
        self.assertEqual(events, ["pause", "resume", "pause", "case_confirm",
                                  "resume"])


class TestIgnRelayAscii(unittest.TestCase):
    """IGN 串口继电器: ascii 协议 A<通道><动作>T + 应答校验 + 自动探测"""

    @staticmethod
    def _cfg(**relay):
        rc = {"port": "COM9", "baudrate": 9600, "protocol": "ascii",
              "channel": 2,
              "ascii": {"expect_reply": True, "reply_timeout_ms": 200},
              "on_is_closed": True, "action_delay_s": 0, "settle_s": 0}
        rc.update(relay)
        return {"ign": {"enabled": True, "type": "relay", "relay": rc}}

    def test_ascii_commands_and_reply(self):
        import types
        from unittest import mock
        import ign_power
        sent = []

        class FakeSer:
            def __init__(self, *a, **k):
                self.buf = b""

            def reset_input_buffer(self):
                self.buf = b""

            def write(self, data):
                data = bytes(data)
                sent.append(data)
                self.buf = {b"A21T\n": b"OUT2 ON\r\n",
                            b"A20T\n": b"OUT2 OFF\r\n"}.get(data, b"")

            def flush(self):
                pass

            def read(self, n=1):
                d, self.buf = self.buf[:n], self.buf[n:]
                return d

            def close(self):
                pass

        port = types.SimpleNamespace(device="COM9", description="USB Serial",
                                     hwid="", vid=None, pid=None,
                                     manufacturer="")
        with mock.patch("serial.Serial", FakeSer), \
                mock.patch("serial.tools.list_ports.comports",
                           lambda: [port]):
            ctl = ign_power.RelayIgnController(self._cfg())
            ok, detail = ctl.on()
            self.assertTrue(ok)
            self.assertIn("OUT2 ON", detail)
            ok, detail = ctl.off()
            self.assertTrue(ok)
            self.assertIn("OUT2 OFF", detail)
            ctl.close()
        self.assertEqual(sent, [b"A21T\n", b"A20T\n"])

    def test_channel1_commands(self):
        import types
        from unittest import mock
        import ign_power
        sent = []

        class FakeSer:
            def __init__(self, *a, **k):
                self.buf = b""

            def reset_input_buffer(self):
                self.buf = b""

            def write(self, data):
                data = bytes(data)
                sent.append(data)
                self.buf = {b"A11T\n": b"OUT1 ON\r\n",
                            b"A10T\n": b"OUT1 OFF\r\n"}.get(data, b"")

            def flush(self):
                pass

            def read(self, n=1):
                d, self.buf = self.buf[:n], self.buf[n:]
                return d

            def close(self):
                pass

        port = types.SimpleNamespace(device="COM9", description="USB Serial",
                                     hwid="", vid=None, pid=None,
                                     manufacturer="")
        with mock.patch("serial.Serial", FakeSer), \
                mock.patch("serial.tools.list_ports.comports",
                           lambda: [port]):
            ctl = ign_power.RelayIgnController(self._cfg(channel=1))
            ok, _ = ctl.on()
            self.assertTrue(ok)
            ok, _ = ctl.off()
            self.assertTrue(ok)
            ctl.close()
        self.assertEqual(sent, [b"A11T\n", b"A10T\n"])

    def test_reply_mismatch_fails(self):
        import types
        from unittest import mock
        import ign_power

        class FakeSer:
            def __init__(self, *a, **k):
                self.buf = b""

            def reset_input_buffer(self):
                pass

            def write(self, data):
                self.buf = b"OUT1 ON\r\n"          # 通道不符(期望 OUT2 ON)

            def flush(self):
                pass

            def read(self, n=1):
                d, self.buf = self.buf[:n], self.buf[n:]
                return d

            def close(self):
                pass

        port = types.SimpleNamespace(device="COM9", description="USB Serial",
                                     hwid="", vid=None, pid=None,
                                     manufacturer="")
        with mock.patch("serial.Serial", FakeSer), \
                mock.patch("serial.tools.list_ports.comports",
                           lambda: [port]):
            ctl = ign_power.RelayIgnController(self._cfg())
            ok, detail = ctl.on()
            self.assertFalse(ok)
            self.assertIn("应答不符", detail)
            ctl.close()

    def test_auto_detect_port(self):
        import types
        from unittest import mock
        import ign_power

        sent, delays = [], []

        class FakeSer:
            def __init__(self, port, *a, **k):
                self.port = port
                self.buf = b""

            def reset_input_buffer(self):
                self.buf = b""

            def write(self, data):
                data = bytes(data)
                sent.append(data)
                # COM7 是继电器(对 IG OFF/ON 均应答), 其它口无应答
                if self.port == "COM7":
                    self.buf = {b"A20T\n": b"OUT2 OFF\r\n",
                                b"A21T\n": b"OUT2 ON\r\n"}.get(data, b"")

            def flush(self):
                pass

            def read(self, n=1):
                d, self.buf = self.buf[:n], self.buf[n:]
                return d

            def close(self):
                pass

        def fake_ports():
            return [types.SimpleNamespace(
                device=d, description="USB Serial", hwid="", vid=None,
                pid=None, manufacturer="") for d in ("COM7", "COM8")]

        with mock.patch("serial.Serial", FakeSer), \
                mock.patch("serial.tools.list_ports.comports", fake_ports), \
                mock.patch("ign_power.time.sleep", lambda s: delays.append(s)):
            ctl = ign_power.RelayIgnController(self._cfg(port="auto"))
            self.assertEqual(ctl.port, "COM7")      # 自动探测到继电器口
            self.assertTrue(any(d["device"] == "COM7" and "继电器" in d["result"]
                                for d in ctl.detect_log))
            self.assertEqual(sent, [b"A20T\n", b"A20T\n", b"A21T\n"])
            self.assertEqual([d for d in delays if d >= 1.0], [1.0])
            self.assertTrue(ctl.auto_check["ok"])   # auto 初始化即 IG OFF→1s→IG ON
            self.assertTrue(ctl.state)              # 结束保持 IG ON
            ctl.close()

    def test_probe_ign_off_then_on(self):
        import types
        from unittest import mock
        import ign_power

        sent, delays = [], []

        class FakeSer:
            def __init__(self, port, *a, **k):
                self.port = port
                self.buf = b""

            def reset_input_buffer(self):
                self.buf = b""

            def write(self, data):
                data = bytes(data)
                sent.append(data)
                self.buf = {b"A20T\n": b"OUT2 OFF\r\n",
                            b"A21T\n": b"OUT2 ON\r\n"}.get(data, b"")

            def flush(self):
                pass

            def read(self, n=1):
                d, self.buf = self.buf[:n], self.buf[n:]
                return d

            def close(self):
                pass

        port = types.SimpleNamespace(device="COM9", description="USB Serial",
                                     hwid="", vid=None, pid=None, manufacturer="")
        with mock.patch("serial.Serial", FakeSer), \
                mock.patch("serial.tools.list_ports.comports", lambda: [port]), \
                mock.patch("ign_power.time.sleep", lambda s: delays.append(s)):
            ctl = ign_power.RelayIgnController(self._cfg())
            res = ign_power.probe_ign(self._cfg(), ctl=ctl)
            ctl.close()
        self.assertEqual(sent, [b"A20T\n", b"A21T\n"])   # 先 IG OFF 再 IG ON
        self.assertEqual([d for d in delays if d >= 1.0], [1.0])  # 间隔 1s
        self.assertTrue(res["ok"])
        self.assertIn("OUT2 OFF", res["reply_off"])
        self.assertIn("OUT2 ON", res["reply_on"])
        self.assertTrue(ctl.state)                       # 检测结束保持 IG ON

    def test_decode_escape(self):
        from ign_power import _decode_escape
        self.assertEqual(_decode_escape("A21T\\n"), b"A21T\n")
        self.assertEqual(_decode_escape("A21T \\r\\n"), b"A21T \r\n")

    def test_runner_ign_step_uses_result(self):
        from runner import PopupTestRunner, CaseResult

        class Ign:
            settle_s = 0

            def on(self):
                return True, "OUT2 ON"

            def off(self):
                return False, "串口 COM13 被占用"

        can = type("C", (), {"enable_only": lambda self, n, reset=True: None,
                             "registered": []})()
        r = PopupTestRunner(can, None, {"step_interval_ms": 0}, manual=True,
                            ign=Ign())
        cr = CaseResult(case_id="P-1", name="p", case_type="P", level="P0")
        steps = [{"op": "ign_off", "action": "IGN OFF", "expect": "下电"},
                 {"op": "ign_on", "action": "IGN ON", "expect": "上电"}]
        r.run_case(cr, steps)
        self.assertFalse(cr.steps[0].passed)       # off 失败 → 步骤 FAIL
        self.assertIn("被占用", cr.steps[0].detail)
        self.assertEqual(len(cr.steps), 1)         # 步骤失败后中止用例


class TestIgnOffGatewayMsg(unittest.TestCase):
    """与IGN交互的用例: IG(IGN) OFF 时同时发送网关报文 0x18FFA0D0, IG(IGN) ON 后停止"""

    @staticmethod
    def _fake_can():
        class FakeCan:
            registered = ["MSG_18FFA0D0", "MSG_OTHER"]

            def __init__(self):
                self.enabled = {}
                self.resumed = []
                self.stopped = []

            def enable_only(self, names, reset=True):
                self.enabled = {n: (n in names) for n in self.registered}

            def is_enabled(self, name):
                return self.enabled.get(name, False)

            def resume_tx(self, name):
                self.resumed.append(name)
                self.enabled[name] = True

            def stop_tx(self, name):
                self.stopped.append(name)
                self.enabled[name] = False

            def tx_signal(self, msg, sig, val):
                pass

        return FakeCan()

    def test_ign_off_enables_gw_msg(self):
        from runner import PopupTestRunner, CaseResult
        can = self._fake_can()
        r = PopupTestRunner(can, None, {"step_interval_ms": 0}, manual=True)
        cr = CaseResult(case_id="P-1", name="p", case_type="P", level="P0")
        r.run_case(cr, [{"op": "ign_on", "action": "IGN ON", "expect": ""}])
        self.assertEqual(can.resumed, [])          # IG ON 不发网关报文
        cr2 = CaseResult(case_id="P-2", name="p", case_type="P", level="P0")
        r.run_case(cr2, [{"op": "ign_off", "action": "IGN OFF", "expect": ""}])
        self.assertEqual(can.resumed, ["MSG_18FFA0D0"])

    def test_ign_on_stops_gw_msg(self):
        from runner import PopupTestRunner, CaseResult
        can = self._fake_can()
        r = PopupTestRunner(can, None, {"step_interval_ms": 0}, manual=True)
        cr = CaseResult(case_id="P-3", name="p", case_type="P", level="P0")
        steps = [{"op": "ign_off", "action": "IGN OFF", "expect": ""},
                 {"op": "ign_on", "action": "IGN ON", "expect": ""}]
        r.run_case(cr, steps)
        self.assertEqual(can.resumed, ["MSG_18FFA0D0"])
        self.assertEqual(can.stopped, ["MSG_18FFA0D0"])   # IG ON 后停止网关报文

    def test_case_own_gw_msg_not_stopped(self):
        """本用例自身就用 0x18FFA0D0(步骤/伴随报文) → IG ON 时不停止"""
        from runner import PopupTestRunner, CaseResult
        can = self._fake_can()
        r = PopupTestRunner(can, None, {"step_interval_ms": 0}, manual=True)
        cr = CaseResult(case_id="P-4", name="p", case_type="P", level="P0")
        steps = [{"op": "tx", "action": "1.发送", "msg": "MSG_18FFA0D0",
                  "signal": "CCU_SourceNID", "value": 1, "expect": ""},
                 {"op": "ign_off", "action": "IGN OFF", "expect": ""},
                 {"op": "ign_on", "action": "IGN ON", "expect": ""}]
        r.run_case(cr, steps)
        self.assertEqual(can.stopped, [])          # 用例自身报文不动


class ConsoleInputTest(unittest.TestCase):
    """统一控制台输入: 超时后不能遗留仍在读 stdin 的线程(否则用例级"重试本条"被吞)"""

    class _BlockingStdin:
        def __init__(self):
            import queue as _q
            self._q = _q.Queue()
            self.consumed = threading.Event()

        def readline(self):
            line = self._q.get()
            if line != "":
                self.consumed.set()
            return line

        def feed(self, line):
            self.consumed.clear()
            self._q.put(line)
            self.consumed.wait(2)

        def eof(self):
            self._q.put("")

    def setUp(self):
        import queue as _q
        import console_input
        self.ci = console_input
        self._stdin = sys.stdin
        self._old = (console_input._q, console_input._thread, console_input._eof)
        console_input._q = _q.Queue()
        console_input._thread = None
        console_input._eof = False
        self.fake = self._BlockingStdin()
        sys.stdin = self.fake

    def tearDown(self):
        sys.stdin = self._stdin
        self.ci._q, self.ci._thread, self.ci._eof = self._old

    def test_timeout_returns_none(self):
        self.assertIsNone(self.ci.read_line(0.15))

    def test_late_answer_after_timeout_is_discarded(self):
        """超时后迟到的旧判定(如 r)不得被下一次提示读到"""
        self.assertIsNone(self.ci.read_line(0.15))
        self.fake.feed("r\n")
        time.sleep(0.05)                      # 等读线程放入队列
        self.ci.drain()
        self.assertIsNone(self.ci.read_line(0.15))

    def test_fresh_answer_returned(self):
        self.ci.drain()
        self.fake.feed("R\n")                 # 大小写/空白归一
        self.assertEqual(self.ci.read_line(2), "r")

    def test_eof_returns_empty(self):
        self.fake.eof()
        self.assertEqual(self.ci.read_line(1), "")

    def test_ask_yn_does_not_steal_next_answer(self):
        """步骤级确认超时后, 下一次确认提交 y 必须由本次读到(不被旧线程抢走)"""
        from runner import PopupTestRunner
        r = PopupTestRunner.__new__(PopupTestRunner)
        r.manual_timeout_s = 0.15
        self.assertEqual(r._ask_yn(), "n")    # 超时 → 不符合
        self.fake.feed("r\n")                 # 迟到的旧判定
        time.sleep(0.05)
        t = threading.Timer(0.1, lambda: self.fake.feed("y\n"))
        t.start()
        try:
            self.assertEqual(r._ask_yn(), "y")
        finally:
            t.cancel()


if __name__ == "__main__":
    unittest.main()

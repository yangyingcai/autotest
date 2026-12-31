# -*- coding: utf-8 -*-
"""面板设计模块单元测试(stdlib unittest, 不依赖硬件):
  signal_catalog  编解码/范围钳位
  panel_store     文档规范化/CRUD/资源
  panel_runtime + CanSession(virtual) 运行态 写值→周期发送→回读解码
  can_holder      子进程协议(tx_sync/tx_set/tx_stop/rx_poll, virtual)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import runtime as rt                      # noqa: E402
import project_profile as pp              # noqa: E402
import signal_catalog as sc               # noqa: E402
import panel_store as ps                  # noqa: E402
import panel_runtime as pr                # noqa: E402


def _make_project(tmp: str, pid: str = "p_ui") -> object:
    """建立带一个小 CAN 矩阵的项目(与现有项目同构)"""
    prof = pp.create_project(tmp, pid, "面板测试项目")
    matrix = {"messages": {"AC1": {
        "msg_id": "0x18FF0F19", "cycle_ms": 50, "dlc": 8,
        "signals": {
            "CCU_ExtAmbT": {"start_bit": 24, "length": 12, "scale": 0.1,
                            "offset": -40, "init": 0, "min": -40, "max": 85,
                            "unit": "℃", "byte_order": "little_endian"},
            "CCU_ACReq": {"start_bit": 0, "length": 1, "scale": 1,
                          "offset": 0, "init": 0},
        }}},
        "signal_index": {"CCU_ExtAmbT": "AC1", "CCU_ACReq": "AC1"}}
    pp.register_matrix(prof, "m.json", json.dumps(matrix).encode())
    prof = pp.load_project(pid, tmp, refresh=True)
    return prof


class TestSignalCatalog(unittest.TestCase):
    def test_encode_decode_roundtrip(self):
        meta = {"start_bit": 24, "length": 12, "scale": 0.1, "offset": -40,
                "min": -40, "max": 85, "is_signed": False,
                "byte_order": "little_endian"}
        raw = sc.encode_signal(-40, meta)
        self.assertEqual(raw, 0)
        self.assertAlmostEqual(sc.decode_signal(raw, meta), -40.0)
        raw = sc.encode_signal(85, meta)
        self.assertEqual(raw, 1250)
        self.assertAlmostEqual(sc.decode_signal(raw, meta), 85.0)
        # 位宽钳位
        self.assertEqual(sc.encode_signal(999, meta), (1 << 12) - 1)
        self.assertEqual(sc.encode_signal(-999, meta), 0)

    def test_extract_insert_bit_layout(self):
        meta = {"start_bit": 24, "length": 12, "scale": 0.1, "offset": -40,
                "is_signed": False, "byte_order": "little_endian"}
        buf = bytearray(8)
        sc.insert_signal(buf, meta, 25.0)
        self.assertAlmostEqual(sc.extract_signal(bytes(buf), meta), 25.0)
        # 跨字节: start=4 len=8 → bit4..11
        meta2 = {"start_bit": 4, "length": 8, "scale": 1, "offset": 0,
                 "is_signed": False}
        buf2 = bytearray(8)
        sc.insert_signal(buf2, meta2, 0xAB)
        self.assertEqual(sc.extract_signal(bytes(buf2), meta2), 0xAB)
        self.assertEqual(buf2[0], 0xB0)
        self.assertEqual(buf2[1], 0x0A)

    def test_clamp_phys(self):
        meta = {"min": -40, "max": 85}
        self.assertEqual(sc.clamp_phys(200, meta), 85.0)
        self.assertEqual(sc.clamp_phys(-100, meta), -40.0)
        self.assertEqual(sc.clamp_phys("bad", meta), 0.0)
        self.assertEqual(sc.clamp_phys(float("nan"), meta), 0.0)

    def test_signed_decode(self):
        meta = {"start_bit": 0, "length": 8, "scale": 1, "offset": 0,
                "is_signed": True, "byte_order": "little_endian"}
        buf = bytearray(8)
        sc.insert_signal(buf, meta, -5)
        self.assertEqual(sc.extract_signal(bytes(buf), meta), -5)

    def test_catalog_from_uploaded_dbc(self):
        """面板关联信号目录: 优先取资源准备上传的 DBC(不是矩阵/内置合并);
        未上传 DBC 时才回退矩阵。"""
        tmp = tempfile.mkdtemp(prefix="ic_cat_")
        try:
            prof = pp.create_project(tmp, "p_cat", "目录测试")
            # 矩阵里有 A_MAT 信号(不在 DBC)
            mj = {"messages": {"MAT": {"msg_id": "0x18FF0001", "cycle_ms": 100,
                                       "dlc": 8, "signals": {"A_MAT": {
                                           "start_bit": 0, "length": 8,
                                           "scale": 1, "offset": 0, "init": 0}}}},
                  "signal_index": {"A_MAT": "MAT"}}
            pp.register_matrix(prof, "m.json", json.dumps(mj).encode())
            # 未上传 DBC → 回退矩阵
            cat0 = sc.catalog(prof)
            self.assertEqual(cat0.get("source"), "raw")
            self.assertTrue(any(m["msg"] == "MSG_18FF0001" for m in cat0["messages"]))
            # 上传 DBC → 目录来自 DBC
            dbc_txt = ('VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ECU\n\n'
                       'BO_ 256 TestMsg: 8 ECU\n'
                       ' SG_ TestSig : 0|8@1+ (2,10) [0|500] "km/h" ECU\n'
                       'VAL_ 256 TestSig 0 "Off" 1 "On" ;\n')
            pp.register_dbc(prof, "my.dbc", dbc_txt.encode())
            prof = pp.load_project("p_cat", tmp, refresh=True)
            cat = sc.catalog(prof)
            self.assertEqual(cat.get("source"), "dbc")
            self.assertEqual(cat.get("dbc_name"), "my.dbc")
            msgs = cat["messages"]
            self.assertEqual(len(msgs), 1)
            m = msgs[0]
            self.assertEqual(m["msg"], "MSG_00000100")
            self.assertEqual(m.get("dbc_name"), "TestMsg")
            self.assertEqual([s["name"] for s in m["signals"]], ["TestSig"])
            s = m["signals"][0]
            self.assertAlmostEqual(s["scale"], 2.0)
            self.assertAlmostEqual(s["offset"], 10.0)
            self.assertEqual(s["unit"], "km/h")
            self.assertEqual(s["min"], 0)
            self.assertEqual(s["max"], 500)
            self.assertEqual([(c["value"], c["label"]) for c in s["choices"]],
                             [(0, "Off"), (1, "On")])
            # 矩阵独有的 MSG_18FF0001 不应出现
            self.assertFalse(any(x["msg"] == "MSG_18FF0001" for x in msgs))
            # find_signal 也从 DBC 目录查
            meta = sc.find_signal(prof, "MSG_00000100", "TestSig")
            self.assertIsNotNone(meta)
            self.assertEqual(meta["length"], 8)
            # 不同项目上传的 DBC 互相隔离(各自目录 + 各自目录缓存)
            prof_b = pp.create_project(tmp, "p_cat_b", "目录测试B")
            dbc_b = ('VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ECU\n\n'
                     'BO_ 512 OtherMsg: 8 ECU\n'
                     ' SG_ OtherSig : 0|8@1+ (1,0) [0|255] "" ECU\n')
            pp.register_dbc(prof_b, "b.dbc", dbc_b.encode())
            prof_b = pp.load_project("p_cat_b", tmp, refresh=True)
            cat_b = sc.catalog(prof_b)
            self.assertEqual(cat_b.get("source"), "dbc")
            self.assertEqual(cat_b.get("dbc_name"), "b.dbc")
            self.assertEqual([m["msg"] for m in cat_b["messages"]],
                             ["MSG_00000200"])
            # A 项目目录不受 B 影响
            cat_a2 = sc.catalog(prof)
            self.assertEqual([m["msg"] for m in cat_a2["messages"]],
                             ["MSG_00000100"])
            self.assertEqual(cat_a2.get("dbc_name"), "my.dbc")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestPanelStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_panel_")
        self.prof = _make_project(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_and_save_load_list(self):
        doc = ps.default_panel(self.prof, "方控面板")
        saved = ps.save_panel(self.prof, doc)
        self.assertTrue(os.path.isfile(ps.panel_path(self.prof, saved["id"])))
        loaded = ps.load_panel(self.prof, saved["id"])
        self.assertEqual(loaded["name"], "方控面板")
        self.assertEqual(loaded["project_id"], "p_ui")
        self.assertEqual(len(loaded["pages"]), 1)
        lst = ps.list_panels(self.prof)
        self.assertEqual(len(lst), 1)
        self.assertEqual(lst[0]["name"], "方控面板")

    def test_normalize_rejects_bad_type_and_clamps(self):
        doc = ps.default_panel(self.prof, "x")
        doc["pages"][0]["controls"].append({
            "id": "c1", "type": "slider", "x": -50, "y": 999999,
            "w": 1, "h": 99999, "name": "温度",
            "binding": {"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT",
                        "mode": "weird"},
            "props": {"min": -40, "max": 85, "step": 1, "unit": "℃",
                      "big": "kept"}})
        saved = ps.save_panel(self.prof, doc)
        c = saved["pages"][0]["controls"][0]
        self.assertEqual(c["x"], 0)
        self.assertEqual(c["y"], ps.MAX_CANVAS)
        self.assertEqual(c["w"], 8)
        self.assertEqual(c["h"], ps.MAX_CANVAS)
        self.assertEqual(c["bindings"][0]["mode"], "rw")
        self.assertEqual(c["props"]["unit"], "℃")
        self.assertEqual(c["props"]["big"], "kept")

        # 不支持的控件类型 → ValueError
        doc["pages"][0]["controls"].append({"id": "c2", "type": "bogus"})
        with self.assertRaises(ValueError):
            ps.save_panel(self.prof, doc)

    def test_multi_bindings_normalize(self):
        """一个控件可绑定多个 DBC 信号(bindings 数组); 旧 binding 单对象兼容; 去重/限数"""
        doc = ps.default_panel(self.prof, "多绑定")
        doc["pages"][0]["controls"].append({
            "id": "btn1", "type": "trigger", "x": 10, "y": 20, "name": "一键双发",
            "bindings": [
                {"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT", "mode": "w"},
                {"msg": "MSG_18FF0F19", "signal": "CCU_ACReq", "mode": "w"},
                {"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT", "mode": "w"},  # 重复 → 去重
            ]})
        # 旧格式 binding 单对象 → bindings[1]
        doc["pages"][0]["controls"].append({
            "id": "c_old", "type": "slider", "x": 10, "y": 80,
            "binding": {"msg": "MSG_18FF0F19", "signal": "CCU_ACReq", "mode": "rw"}})
        saved = ps.save_panel(self.prof, doc)
        cs = {c["id"]: c for c in saved["pages"][0]["controls"]}
        self.assertEqual(len(cs["btn1"]["bindings"]), 2)
        self.assertEqual([b["signal"] for b in cs["btn1"]["bindings"]],
                         ["CCU_ExtAmbT", "CCU_ACReq"])
        self.assertNotIn("binding", cs["btn1"])
        self.assertEqual(len(cs["c_old"]["bindings"]), 1)
        self.assertEqual(cs["c_old"]["bindings"][0]["signal"], "CCU_ACReq")
        # 超限截断
        many = {"id": "c_many", "type": "trigger", "bindings": [
            {"msg": "MSG_18FF0F19", "signal": f"S{i}"} for i in range(ps.MAX_BINDINGS + 5)]}
        doc2 = ps.default_panel(self.prof, "超限")
        doc2["pages"][0]["controls"].append(many)
        saved2 = ps.save_panel(self.prof, doc2)
        self.assertEqual(len(saved2["pages"][0]["controls"][0]["bindings"]),
                         ps.MAX_BINDINGS)

    def test_value_map_multivalue_blink_image(self):
        """值表(valueMap)多值/闪烁/多状态图规范化(档1)"""
        doc = ps.default_panel(self.prof, "值表")
        doc["pages"][0]["controls"].append({
            "id": "led1", "type": "led", "x": 10, "y": 10,
            "props": {"valueMap": [
                {"value": 4, "label": "报警", "on": True, "color": "#e06c6c"},
                {"values": [2, 3], "label": "提醒", "on": True, "color": "#f0c063"},
                {"value": "5", "label": "严重", "on": True, "blink": True},
                {"value": "2-4", "label": "范围", "on": True},   # 范围写法展开
            ]}})
        doc["pages"][0]["controls"].append({
            "id": "img1", "type": "image", "x": 10, "y": 60,
            "props": {"src": "/a.png", "valueMap": [
                {"value": 1, "src": "/b.png"}, {"value": 2, "label": "二", "src": "/c.png"}]}})
        doc["pages"][0]["controls"].append({
            "id": "tr1", "type": "trigger", "x": 10, "y": 120,
            "props": {"sequence": [4, 5], "interval_ms": 500}})
        saved = ps.save_panel(self.prof, doc)
        cs = {c["id"]: c for c in saved["pages"][0]["controls"]}
        vm = cs["led1"]["props"]["valueMap"]
        self.assertEqual(vm[0]["value"], 4.0)
        self.assertEqual(vm[0]["label"], "报警")
        self.assertTrue(vm[0]["on"])
        self.assertEqual(vm[0]["color"], "#e06c6c")
        # values 数组 → value + values
        self.assertEqual(vm[1]["value"], 2.0)
        self.assertEqual(vm[1]["values"], [3.0])
        # 字符串值 + blink
        self.assertEqual(vm[2]["value"], 5.0)
        self.assertTrue(vm[2]["blink"])
        # 范围 "2-4" → 2,3,4
        self.assertEqual(vm[3]["value"], 2.0)
        self.assertEqual(vm[3]["values"], [3.0, 4.0])
        # 图片多状态图 src
        im = cs["img1"]["props"]["valueMap"]
        self.assertEqual(im[0]["src"], "/b.png")
        self.assertEqual(im[1]["src"], "/c.png")
        self.assertEqual(cs["img1"]["props"]["src"], "/a.png")
        # 序列触发 props 保留
        self.assertEqual(cs["tr1"]["props"]["sequence"], [4, 5])
        self.assertEqual(cs["tr1"]["props"]["interval_ms"], 500)
        # 非法的 valueMap 条目被丢弃
        bad = ps.normalize_value_map([{"label": "无值"}, {"value": "abc"}, {"value": 1}])
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]["value"], 1.0)
        # 值表行可选指定信号(msg/signal): 保留; 未指定不输出字段
        vm2 = ps.normalize_value_map([
            {"value": 1, "msg": "MSG_18F345D0", "signal": "CCU_VehFltLvl", "on": True},
            {"value": 2, "on": True},
        ])
        self.assertEqual(vm2[0]["msg"], "MSG_18F345D0")
        self.assertEqual(vm2[0]["signal"], "CCU_VehFltLvl")
        self.assertNotIn("msg", vm2[1])
        self.assertNotIn("signal", vm2[1])

    def test_binding_label_note(self):
        """信号备注(中文/英文)随绑定保存; 空备注不输出; 超长截断为 60 字"""
        doc = ps.default_panel(self.prof, "备注")
        doc["pages"][0]["controls"].append({
            "id": "btn", "type": "trigger", "x": 10, "y": 10,
            "bindings": [
                {"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT", "mode": "w",
                 "label": "车外温度 Ambient Temp"},
                {"msg": "MSG_18FF0F19", "signal": "CCU_ACReq", "mode": "w",
                 "label": "  空调请求  "},
                {"msg": "MSG_18FF0F19", "signal": "CCU_AC_A_CSt", "mode": "w",
                 "label": "x" * 100},
                {"msg": "MSG_18FF0F19", "signal": "CCU_AC_AirInletSt", "mode": "w",
                 "label": "   "},          # 空白备注 → 不输出 label
            ]})
        saved = ps.save_panel(self.prof, doc)
        bs = saved["pages"][0]["controls"][0]["bindings"]
        by = {b["signal"]: b for b in bs}
        self.assertEqual(by["CCU_ExtAmbT"]["label"], "车外温度 Ambient Temp")
        self.assertEqual(by["CCU_ACReq"]["label"], "空调请求")   # 去首尾空白
        self.assertEqual(len(by["CCU_AC_A_CSt"]["label"]), 60)  # 截断
        self.assertNotIn("label", by["CCU_AC_AirInletSt"])      # 空白不写字段
        # 旧文档(无 label)照常加载
        old = ps.default_panel(self.prof, "旧")
        old["pages"][0]["controls"].append({
            "id": "c1", "type": "slider", "binding":
                {"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT", "mode": "rw"}})
        s2 = ps.save_panel(self.prof, old)
        self.assertNotIn("label", s2["pages"][0]["controls"][0]["bindings"][0])
        # 写值/运行态不依赖 label(仍按 msg+signal 工作)
        import signal_catalog as sc2
        m = sc2.find_signal(self.prof, "MSG_18FF0F19", "CCU_ExtAmbT")
        self.assertIsNotNone(m)

    def test_export_import_zcp_zpo(self):
        """工程文件: 导出 .zcp/.zpo → 解析/导入; 导入为新面板(重名加序号);
        ZXDoc .zcp(Panel Window)也可解析"""
        doc = ps.default_panel(self.prof, "我的工程")
        doc["pages"][0]["controls"].append({
            "id": "b1", "type": "trigger", "x": 10, "y": 10, "w": 100, "h": 36,
            "name": "触发",
            "bindings": [{"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT",
                          "mode": "w", "label": "车外温度"}],
            "props": {"text": "触发", "triggerValue": 4}})
        saved = ps.save_panel(self.prof, doc)
        # 导出两种格式
        t_zcp = ps.export_panel_text(saved, "zcp")
        t_zpo = ps.export_panel_text(saved, "zpo")
        env = json.loads(t_zcp)
        self.assertEqual(env["magic"], ps.EXPORT_MAGIC)
        self.assertEqual(env["format"], "zcp")
        self.assertEqual(env["panel"]["name"], "我的工程")
        self.assertEqual(json.loads(t_zpo)["format"], "zpo")
        # 解析回面板
        p1 = ps.parse_panel_file(t_zcp)
        self.assertEqual(p1["name"], "我的工程")
        self.assertEqual(p1["pages"][0]["controls"][0]["bindings"][0]["label"],
                         "车外温度")
        self.assertEqual(ps.parse_panel_file(t_zpo)["name"], "我的工程")
        # 导入为新面板: 新 id, 重名自动加序号
        imp1 = ps.import_panel_text(self.prof, t_zcp)
        self.assertNotEqual(imp1["id"], saved["id"])
        self.assertEqual(imp1["name"], "我的工程 (2)")
        self.assertEqual(
            imp1["pages"][0]["controls"][0]["bindings"][0]["signal"],
            "CCU_ExtAmbT")
        imp2 = ps.import_panel_text(self.prof, t_zpo)
        self.assertEqual(imp2["name"], "我的工程 (3)")
        # 非法内容
        with self.assertRaises(ValueError):
            ps.parse_panel_file("not json")
        with self.assertRaises(ValueError):
            ps.parse_panel_file(json.dumps({"foo": 1}))
        # ZXDoc .zcp 结构(Panel Window.panelControls)解析
        zx = json.dumps({"subWindows": [{
            "windowType": "Panel Window", "name": "方控面板",
            "details": {"panelControls": [
                {"type": 6, "typeName": "BUTTON", "x": 168, "y": 86,
                 "width": 100, "height": 40, "name": "OK",
                 "pressedValue": 1, "releasedValue": 0},
                {"typeName": "LED", "x": 10, "y": 10, "width": 20,
                 "height": 20, "name": "灯"}]}}]})
        zp = ps.parse_panel_file(zx)
        self.assertEqual(zp["name"], "方控面板")
        cts = [(c["type"], c["name"]) for c in zp["pages"][0]["controls"]]
        self.assertEqual(cts, [("button", "OK"), ("led", "灯")])

    def test_duplicate_delete(self):
        doc = ps.default_panel(self.prof, "A")
        doc["pages"][0]["controls"].append({
            "id": "c1", "type": "button", "x": 10, "y": 20})
        saved = ps.save_panel(self.prof, doc)
        dup = ps.duplicate_panel(self.prof, saved["id"])
        self.assertNotEqual(dup["id"], saved["id"])
        self.assertIn("副本", dup["name"])
        self.assertNotEqual(dup["pages"][0]["controls"][0]["id"], "c1")
        self.assertEqual(len(ps.list_panels(self.prof)), 2)
        self.assertTrue(ps.delete_panel(self.prof, dup["id"]))
        self.assertFalse(ps.delete_panel(self.prof, dup["id"]))
        self.assertEqual(len(ps.list_panels(self.prof)), 1)

    def test_asset_save_and_path(self):
        name = ps.save_asset(self.prof, "logo.png", b"\x89PNG test")
        self.assertTrue(name.endswith(".png"))
        self.assertTrue(ps.asset_path(self.prof, name))
        self.assertIsNone(ps.asset_path(self.prof, "../evil.png"))
        with self.assertRaises(ValueError):
            ps.save_asset(self.prof, "x.exe", b"MZ")
        with self.assertRaises(ValueError):
            ps.save_asset(self.prof, "e.png", b"")

    def test_bad_panel_id(self):
        with self.assertRaises(ValueError):
            ps.panel_path(self.prof, "../../etc")
        with self.assertRaises(ValueError):
            ps.load_panel(self.prof, "a/b")


class _FakeApp:
    """PanelRuntime 需要的最小 App 外壳: app.can"""
    def __init__(self, can):
        self.can = can


class TestPanelRuntimeVirtual(unittest.TestCase):
    """virtual CAN 全链路: 写值 → 周期发送 → 回读解码 → 值缓存"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ic_panel_rt_")
        self.prof = _make_project(self.tmp, "p_rt")
        self.doc = ps.default_panel(self.prof, "运行测试")
        self.doc["pages"][0]["controls"] = [
            {"id": "c_t", "type": "slider", "x": 10, "y": 10, "w": 200, "h": 30,
             "name": "温度", "bindings": [{"msg": "MSG_18FF0F19",
                                           "signal": "CCU_ExtAmbT", "mode": "rw"}],
             "props": {"min": -40, "max": 85, "step": 1}},
            {"id": "c_a", "type": "switch", "x": 10, "y": 60, "w": 60, "h": 30,
             "name": "空调", "bindings": [{"msg": "MSG_18FF0F19",
                                           "signal": "CCU_ACReq", "mode": "rw"}],
             "props": {"onValue": 1, "offValue": 0}},
        ]
        self.saved = ps.save_panel(self.prof, self.doc)
        from can_session import CanSession
        self.cs = CanSession(self.tmp)
        self.app = _FakeApp(self.cs)
        self.rt = pr.PanelRuntime()

    def tearDown(self):
        try:
            self.rt.stop(self.app)
        except Exception:
            pass
        try:
            self.cs.disconnect()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _connect_virtual(self):
        res = self.cs.connect(iface="virtual", ch="0", bitrate="500000", dbitrate="")
        self.assertTrue(res["ok"], res)

    def test_full_flow_write_and_readback(self):
        self._connect_virtual()
        res = self.rt.start(self.app, self.prof, self.saved["id"], "c1", "测试员")
        self.assertTrue(res["ok"], res)
        self.assertTrue(self.rt.active)

        # 写温度 25℃
        w = self.rt.write(self.app, self.prof, "MSG_18FF0F19", "CCU_ExtAmbT", 25,
                          owner_id="c1")
        self.assertTrue(w["ok"], w)
        self.assertEqual(w["value"], 25.0)
        # 立即回显(tx 记忆)
        st = self.rt.state(self.app, self.prof)
        self.assertEqual(st["values"]["MSG_18FF0F19|CCU_ExtAmbT"]["v"], 25.0)
        self.assertIn("MSG_18FF0F19", st["sending"])

        # 等周期发送 → 回读帧 → 解码
        ok = False
        deadline = time.time() + 3.0
        while time.time() < deadline:
            self.rt.poll_rx(self.app, self.prof)
            v = self.rt.values.get("MSG_18FF0F19|CCU_ExtAmbT")
            if v and v.get("src") == "rx" and abs(v["v"] - 25.0) < 1e-6:
                ok = True
                break
            time.sleep(0.05)
        self.assertTrue(ok, f"未回读到写入值: {self.rt.values}")

        # 第二个信号(同报文)写 1
        w2 = self.rt.write(self.app, self.prof, "MSG_18FF0F19", "CCU_ACReq", 1,
                           owner_id="c1")
        self.assertTrue(w2["ok"], w2)

        # 超范围写值被钳位
        w3 = self.rt.write(self.app, self.prof, "MSG_18FF0F19", "CCU_ExtAmbT", 999,
                           owner_id="c1")
        self.assertTrue(w3["ok"], w3)
        self.assertEqual(w3["value"], 85.0)

        # 别的人写入被拒绝
        w4 = self.rt.write(self.app, self.prof, "MSG_18FF0F19", "CCU_ExtAmbT", 10,
                           owner_id="c2")
        self.assertFalse(w4["ok"])
        self.assertEqual(w4["code"], "BENCH_LEASED")

        # 未知信号被拒绝
        w5 = self.rt.write(self.app, self.prof, "MSG_18FF0F19", "NoSuchSig", 1,
                           owner_id="c1")
        self.assertFalse(w5["ok"])
        self.assertEqual(w5["code"], "BAD_BINDING")

        # 停发
        rs = self.rt.stop_sending(self.app, "", owner_id="c1")
        self.assertTrue(rs.get("ok", True))
        self.assertEqual(self.rt.sending, set())

        # 结束运行态
        self.rt.stop(self.app)
        self.assertFalse(self.rt.active)

    def test_lease_conflict_and_pause(self):
        self._connect_virtual()
        res = self.rt.start(self.app, self.prof, self.saved["id"], "c1", "甲")
        self.assertTrue(res["ok"], res)
        # 另一个人启动 → 被占用
        res2 = self.rt.start(self.app, self.prof, self.saved["id"], "c2", "乙")
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["code"], "BENCH_LEASED")
        # 测试运行 → 暂停
        self.rt.pause()
        self.assertTrue(self.rt.paused)
        w = self.rt.write(self.app, self.prof, "MSG_18FF0F19", "CCU_ExtAmbT", 20,
                          owner_id="c1")
        self.assertFalse(w["ok"])
        self.assertEqual(w["code"], "PAUSED")
        self.rt.resume()
        w2 = self.rt.write(self.app, self.prof, "MSG_18FF0F19", "CCU_ExtAmbT", 20,
                           owner_id="c1")
        self.assertTrue(w2["ok"], w2)
        self.rt.stop(self.app)

    def test_start_without_can(self):
        res = self.rt.start(self.app, self.prof, self.saved["id"], "c1", "甲")
        self.assertFalse(res["ok"])

    def test_write_many_simultaneous(self):
        """一个控件绑定多个DBC信号: 一次 write_many 同时写入并回读到全部值"""
        self._connect_virtual()
        res = self.rt.start(self.app, self.prof, self.saved["id"], "c1", "测试员")
        self.assertTrue(res["ok"], res)
        w = self.rt.write_many(self.app, self.prof, [
            {"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT", "value": 30},
            {"msg": "MSG_18FF0F19", "signal": "CCU_ACReq", "value": 1},
        ], owner_id="c1")
        self.assertTrue(w["ok"], w)
        self.assertEqual(len(w["written"]), 2)
        self.assertEqual({x["signal"] for x in w["written"]},
                         {"CCU_ExtAmbT", "CCU_ACReq"})
        # 立即回显(tx 记忆)
        st = self.rt.state(self.app, self.prof)
        self.assertEqual(st["values"]["MSG_18FF0F19|CCU_ExtAmbT"]["v"], 30.0)
        self.assertEqual(st["values"]["MSG_18FF0F19|CCU_ACReq"]["v"], 1.0)
        # 回读解码: 两个信号都出现在总线上
        got = {}
        deadline = time.time() + 3.0
        while time.time() < deadline:
            self.rt.poll_rx(self.app, self.prof)
            for k in ("MSG_18FF0F19|CCU_ExtAmbT", "MSG_18FF0F19|CCU_ACReq"):
                v = self.rt.values.get(k)
                if v and v.get("src") == "rx":
                    got[k] = v["v"]
            if len(got) == 2:
                break
            time.sleep(0.05)
        self.assertEqual(got.get("MSG_18FF0F19|CCU_ExtAmbT"), 30.0)
        self.assertEqual(got.get("MSG_18FF0F19|CCU_ACReq"), 1.0)
        # 任一信号非法 → 整体拒绝, 不写一半
        bad = self.rt.write_many(self.app, self.prof, [
            {"msg": "MSG_18FF0F19", "signal": "CCU_ACReq", "value": 0},
            {"msg": "MSG_18FF0F19", "signal": "NoSuchSignal", "value": 1},
        ], owner_id="c1")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "BAD_BINDING")
        # 被拒绝后, 合法的那条也不应被写入(仍是 1)
        st2 = self.rt.state(self.app, self.prof)
        self.assertEqual(st2["values"]["MSG_18FF0F19|CCU_ACReq"]["v"], 1.0)
        # 空列表
        empty = self.rt.write_many(self.app, self.prof, [], owner_id="c1")
        self.assertFalse(empty["ok"])
        # 他人写入被拒绝
        w2 = self.rt.write_many(self.app, self.prof, [
            {"msg": "MSG_18FF0F19", "signal": "CCU_ACReq", "value": 0},
        ], owner_id="c2")
        self.assertFalse(w2["ok"])
        self.assertEqual(w2["code"], "BENCH_LEASED")
        self.rt.stop(self.app)


class TestCanHolderProtocolVirtual(unittest.TestCase):
    """can_holder 子进程协议(virtual 后端): tx_sync/tx_set/rx_poll/tx_stop"""

    def test_holder_command_roundtrip(self):
        tmp = tempfile.mkdtemp(prefix="ic_holder_")
        try:
            cfg = {"can": {"interface": "virtual", "channel": "h0",
                           "bitrate": 500000, "fd": False,
                           "tx": {"task_period_ms": 5}}}
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            proc = subprocess.Popen(
                [sys.executable, "-X", "utf8",
                 os.path.join(ROOT, "src", "can_holder.py")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, cwd=ROOT, env=env)
            try:
                def send(obj):
                    proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n")
                                     .encode("utf-8"))
                    proc.stdin.flush()

                def recv(prefix):
                    while True:
                        line = proc.stdout.readline()
                        if not line:
                            raise RuntimeError("holder 已退出: "
                                               + proc.stderr.read().decode("utf-8", "replace"))
                        line = line.decode("utf-8", "replace").strip()
                        if line.startswith(prefix):
                            return json.loads(line[len(prefix):])

                send({"cfg": cfg})
                first = proc.stdout.readline().decode("utf-8", "replace").strip()
                self.assertEqual(first, "OK")

                # 同步报文定义(注册+不启用)
                msg_spec = {"name": "MSG_18FF0F19", "msg_id": 0x18FF0F19,
                            "cycle_ms": 50, "dlc": 8,
                            "signals": {"CCU_ExtAmbT": {
                                "start_bit": 24, "length": 12, "scale": 0.1,
                                "offset": -40, "init": 0}}}
                send({"cmd": "tx_sync", "msgs": [msg_spec], "enable": []})
                res = recv("@@SYNC_RESULT@@")
                self.assertTrue(res["ok"], res)

                # 写值
                send({"cmd": "tx_set", "msg": "MSG_18FF0F19",
                      "signal": "CCU_ExtAmbT", "value": 12.5})
                res = recv("@@SYNC_RESULT@@")
                self.assertTrue(res["ok"], res)

                # 等待周期发送 → 读回帧, 校验位解码
                meta = {"start_bit": 24, "length": 12, "scale": 0.1,
                        "offset": -40, "is_signed": False}
                got = None
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    send({"cmd": "rx_poll", "max": 500})
                    rr = recv("@@RX_RESULT@@")
                    self.assertTrue(rr.get("ok", True), rr)
                    for fr in rr.get("frames") or []:
                        if int(fr[0]) == 0x18FF0F19:
                            data = bytes.fromhex(fr[1])
                            v = sc.extract_signal(data, meta)
                            if v is not None and abs(v - 12.5) < 1e-6:
                                got = v
                                break
                    if got is not None:
                        break
                    time.sleep(0.05)
                self.assertAlmostEqual(got, 12.5)

                # 多信号同时写(tx_set_many): 同报文两个信号一条命令写入
                msg_spec2 = {"name": "MSG_18FF0F19", "msg_id": 0x18FF0F19,
                             "cycle_ms": 50, "dlc": 8,
                             "signals": {
                                 "CCU_ExtAmbT": {"start_bit": 24, "length": 12,
                                                 "scale": 0.1, "offset": -40,
                                                 "init": 0},
                                 "CCU_ACReq": {"start_bit": 0, "length": 1,
                                               "scale": 1, "offset": 0, "init": 0}}}
                send({"cmd": "tx_sync", "msgs": [msg_spec2], "enable": []})
                self.assertTrue(recv("@@SYNC_RESULT@@")["ok"])
                send({"cmd": "tx_set_many", "items": [
                    {"msg": "MSG_18FF0F19", "signal": "CCU_ExtAmbT", "value": 20.0},
                    {"msg": "MSG_18FF0F19", "signal": "CCU_ACReq", "value": 1},
                ]})
                res = recv("@@SYNC_RESULT@@")
                self.assertTrue(res["ok"], res)
                self.assertEqual(len(res.get("written") or []), 2)
                meta_t = {"start_bit": 24, "length": 12, "scale": 0.1,
                          "offset": -40, "is_signed": False}
                meta_a = {"start_bit": 0, "length": 1, "scale": 1,
                          "offset": 0, "is_signed": False}
                got2 = None
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    send({"cmd": "rx_poll", "max": 500})
                    rr = recv("@@RX_RESULT@@")
                    for fr in rr.get("frames") or []:
                        if int(fr[0]) == 0x18FF0F19:
                            data = bytes.fromhex(fr[1])
                            vt = sc.extract_signal(data, meta_t)
                            va = sc.extract_signal(data, meta_a)
                            if vt is not None and va is not None \
                                    and abs(vt - 20.0) < 1e-6 and isinstance(va, float) and isinstance(vt, float) \
                                    and abs(vt - 20.0) < 1e-6 and abs(va - 1.0) < 1e-6:
                                got2 = (vt, va)
                                break
                    if got2 is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(got2, "未回读到 tx_set_many 写入的两个信号")

                # 停发
                send({"cmd": "tx_stop", "msg": ""})
                res = recv("@@SYNC_RESULT@@")
                self.assertTrue(res["ok"], res)
                # ping
                send({"cmd": "ping"})
                line = proc.stdout.readline().decode("utf-8", "replace").strip()
                self.assertEqual(line, "@@PONG@@")
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

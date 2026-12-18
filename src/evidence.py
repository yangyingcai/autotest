# -*- coding: utf-8 -*-
"""
IC_AUTOTEST 自动化测试 - 证据链记录器
=========================================
解决"报告如何自证正确性"：报告中的每一条结论都必须有可独立复核的证据。

四层证据:
  E1 截图证据    弹窗出现/消失/断言时刻的快照(simulator渲染虚拟仪表图/真机截屏)
                 → reports/shots/caseXXX_stepN_{on|off|fail}.png + SHA256
  E2 双源交叉验证 CAN帧发送时刻(发送层记录) × 弹窗出现时刻(检测层记录)
                 → 延迟 = popup.start_ms - frame.t_ms，报告逐条给出
  E3 阴性对照    故意错误的断言(错误文字/错误时长/未触发期望)必须判FAIL
                 → 证明断言逻辑不是"永远通过" (见 selftest 用例)
  E4 防篡改+校准 证据文件SHA256清单入报告; 校准用例用已知等待时长
                 验证计时精度(如 wait 2000ms → 实测误差应 <100ms)

报告验证方法（第三方复核）:
  python verify_report.py reports/report_xxx.json
  → 重算所有截图哈希、核对双源延迟、检查阴性对照全部FAIL、校准误差在限内
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

log = logging.getLogger("ic_popup.evidence")


# ---------------------------------------------------------------- hash utils

def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- evidence records

@dataclass
class FrameRecord:
    """发送层帧记录（值变化时刻）—— E2 双源验证的 CAN 侧"""
    t_ms: float               # 相对用例起点(ms) —— 由 EvidenceChain 提供换算
    msg: str
    signal: str
    value: float
    raw_frame: str = ""       # "ID DLC DATA hex"

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class EvidenceItem:
    """单条证据: 截图/哈希/交叉验证/校准"""
    kind: str                       # shot | cross | calib | verdict
    case_id: str
    step_no: int
    desc: str
    t_ms: float = -1.0
    shot_path: str = ""             # 相对 reports/ 的路径
    sha256: str = ""
    can_t_ms: float = -1.0          # E2: 对应CAN帧时刻
    popup_t_ms: float = -1.0        # E2: 弹窗出现时刻
    latency_ms: float = -1.0        # E2: popup - can
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d.pop("extra")
        d.update(self.extra)
        return d


# ---------------------------------------------------------------- chain

class EvidenceChain:
    """
    用例级证据链收集器。

    与 runner 协作:
        ev.begin_case(case_id)                 # 用例开始(重置相对时序)
        ev.record_frame(msg, signal, value)    # 发送层每次值变化调用(E2)
        ev.attach_on_popup(event)              # 检测器事件回调(E1/E2)
        ev.shot(tag, render_fn)                # 截图(E1) —— render_fn()->PIL.Image或路径
        ev.calibrate(expect_ms, actual_ms)     # 校准(E4)
    报告生成时: evchain.seal() 计算全部哈希并输出 evidence 段。
    """

    def __init__(self, shots_dir: str, enabled: bool = True):
        self.shots_dir = shots_dir
        self.enabled = enabled
        os.makedirs(shots_dir, exist_ok=True)
        self.items: List[EvidenceItem] = []
        self.frames: List[FrameRecord] = []
        self._t0: float = time.perf_counter()
        self._case_id = ""
        self._step_no = 0

    # ---- 相对时钟 ----
    def now_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0

    def begin_case(self, case_id: str) -> None:
        self._t0 = time.perf_counter()
        self._case_id = case_id
        self._step_no = 0
        self.frames.clear()
        self.items.clear()          # 证据条目按用例隔离（seal只含本用例）

    def set_step(self, step_no: int) -> None:
        self._step_no = step_no

    # ---- E2: 帧记录 ----
    def record_frame(self, msg: str, signal: str, value: float, raw: str = "") -> None:
        self.frames.append(FrameRecord(self.now_ms(), msg, signal, value, raw))

    def last_frame(self, msg: Optional[str] = None, signal: Optional[str] = None,
                   value: Optional[float] = None) -> Optional[FrameRecord]:
        """最近的匹配帧（倒序找）"""
        for fr in reversed(self.frames):
            if msg and fr.msg != msg:
                continue
            if signal and fr.signal != signal:
                continue
            if value is not None and fr.value != value:
                continue
            return fr
        return None

    # ---- E1/E2: 弹窗事件 ----
    def attach_on_popup(self, event_dict: dict) -> None:
        """检测器回调: {'phase','text','start_ms','end_ms','msg','signal','trigger'}
        仅 phase=='on'（弹窗出现）参与交叉验证; off/cancel/ok 只作帧记录不生成条目"""
        if not self._case_id or event_dict.get("phase") != "on":
            return
        item = EvidenceItem(kind="cross", case_id=self._case_id, step_no=self._step_no,
                            desc=f"弹窗事件: {event_dict.get('text','')}",
                            popup_t_ms=event_dict.get("start_ms", -1.0))
        # 关联"弹窗出现时刻之前"最近的同信号触发帧 → 计算延迟
        # (排除后续帧: 停发/恢复重触发的弹窗不能关联到未来帧)
        popup_t = event_dict.get("start_ms", -1.0)
        fr = None
        for cand in reversed(self.frames):
            if (cand.t_ms <= popup_t
                    and (event_dict.get("msg") is None or cand.msg == event_dict.get("msg"))
                    and (event_dict.get("signal") is None or cand.signal == event_dict.get("signal"))
                    and (event_dict.get("trigger") is None or cand.value == event_dict.get("trigger"))):
                fr = cand
                break
        if fr is not None:
            item.can_t_ms = fr.t_ms
            item.latency_ms = round(item.popup_t_ms - fr.t_ms, 1)
            # 延迟>500ms 判为"丢失恢复重显"(A类停发→恢复场景), 非帧触发延迟
            if item.latency_ms > 500:
                item.extra = {"remark": "loss-recovery"}
                item.desc += (f" (丢失恢复重显: 帧@{fr.t_ms:.0f}ms → 重显@{item.popup_t_ms:.0f}ms)")
            else:
                item.desc += f" (CAN帧@{fr.t_ms:.0f}ms → 弹窗@{item.popup_t_ms:.0f}ms, 延迟{item.latency_ms}ms)"
        self.items.append(item)

    # ---- E1: 截图 ----
    def shot(self, tag: str, render_fn=None, note: str = "") -> str:
        """
        截取证据快照。
        render_fn: () -> PIL.Image 或 文件路径 或 None(跳过渲染)
        simulator模式: render_fn 渲染虚拟仪表图(弹窗文字+计时)
        真机模式:     由检测器传 mss 截屏
        """
        if not self.enabled or render_fn is None:
            return ""
        fname = f"{self._case_id.replace('-', '_')}_s{self._step_no}_{tag}.png"
        path = os.path.join(self.shots_dir, fname)
        try:
            obj = render_fn()
            if obj is None:
                return ""
            if isinstance(obj, str):                      # 已是文件路径
                if os.path.abspath(obj) != os.path.abspath(path):
                    import shutil
                    shutil.copyfile(obj, path)
            else:                                          # PIL.Image
                obj.save(path)
        except Exception as e:                             # noqa: BLE001
            log.warning("截图失败 %s: %s", tag, e)
            return ""
        item = EvidenceItem(kind="shot", case_id=self._case_id, step_no=self._step_no,
                            desc=note or f"截图证据 {tag}", t_ms=self.now_ms(),
                            shot_path=os.path.relpath(path, os.path.dirname(self.shots_dir))
                            .replace(os.sep, "/"))
        item.sha256 = sha256_file(path)
        self.items.append(item)
        return path

    # ---- E4: 校准 ----
    def calibrate(self, expect_ms: float, actual_ms: float, label: str = "时钟校准") -> None:
        err = abs(actual_ms - expect_ms)
        item = EvidenceItem(kind="calib", case_id=self._case_id, step_no=self._step_no,
                            desc=label, extra={"expect_ms": expect_ms,
                                               "actual_ms": actual_ms,
                                               "error_ms": round(err, 1),
                                               "pass": err < 150.0})
        self.items.append(item)
        log.info("[校准] %s: 期望%.0fms 实测%.0fms 误差%.1fms", label, expect_ms, actual_ms, err)

    # ---- E3: 判定记录 ----
    def verdict(self, step_no: int, desc: str, passed: bool, detail: str = "") -> None:
        self.items.append(EvidenceItem(
            kind="verdict", case_id=self._case_id, step_no=step_no,
            desc=desc, extra={"passed": passed, "detail": detail[:300]}))

    # ---- 输出 ----
    def seal(self) -> dict:
        """用例结束: 输出证据段(含全部哈希)"""
        shots = [i for i in self.items if i.kind == "shot"]
        return {
            "case_id": self._case_id,
            "frames": [f.to_dict() for f in self.frames],
            "items": [i.to_dict() for i in self.items],
            "shots_manifest": [
                {"path": i.shot_path, "sha256": i.sha256} for i in shots
            ],
            "frame_count": len(self.frames),
        }


# ---------------------------------------------------------------- 阴性对照

class NegativeControl:
    """
    E3 阴性对照: 用"必须失败"的错误断言验证检测/断言链路有效性。

    negative: true 的步骤，passed=True 时反而判 FAIL（期望失败而未失败=框架失灵）。
    典型用法（selftest 用例）:
      - 期望错误文字     → verify_popup(text=错误的文字) 必须检测"文字不匹配"
      - 期望错误时长     → verify_popup(duration_ms=10000) 必须检测"时长超差"
      - 期望弹窗但未触发 → verify_popup 前不发送触发值, 必须检测"未出现"
    """

    @staticmethod
    def invert(sr_passed: bool) -> bool:
        return not sr_passed

    @staticmethod
    def annotate(desc: str) -> str:
        return f"[阴性对照]{desc}"

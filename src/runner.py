# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - 用例执行引擎
=========================================
将《徐工IC报警弹窗测试用例模板》的 5 类测试点映射为可执行时序:

  N类 (基准触发)      → 触发→验证内容/时长→取消（信号值取消, OK键逻辑已移除）
  A类 (--信号丢失)    → 触发→超时未达→超时已达→恢复 (CAN停发模拟)
  P类 (--IGN)         → 触发→IGN OFF→IGN ON (电源切换模拟)
  C类 (--配置字异常)  → 匹配→不匹配→动态切换 (配置字注入)
  专项 (优先级/压力/性能) → 复用同一步骤原语

断言三项（用户要求）:
  ① 弹窗是否弹出          wait_popup → 找到 PopupEvent
  ② 弹窗内容是否准确       text 与期望文字 相似度/精确匹配
  ③ 弹窗显示时间是否准确   duration ∈ [期望-容差, 期望+容差]
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from popup_detector import PopupDetectorBase, PopupEvent
from evidence import NegativeControl

log = logging.getLogger("ic_popup.runner")

# 外部停止信号: GUI停止测试时发送CTRL_BREAK → main的SIGBREAK处理置位,
# 各等待循环(人工确认/用例确认/步骤间)检测后抛KeyboardInterrupt优雅退出
STOP_REQUESTED = threading.Event()


# ---------------------------------------------------------------- data types

@dataclass
class StepResult:
    index: int            # 步骤序号
    action: str           # 操作描述
    expect: str           # 期望结果描述
    passed: bool
    detail: str = ""


@dataclass
class CaseResult:
    case_id: str                       # IC报警弹窗-001
    name: str                          # 用例名称
    case_type: str                     # N/A/P/C/SELFTEST_NEG/专项
    level: str                         # P0/P1/P2
    steps: List[StepResult] = field(default_factory=list)
    screenshots: List[str] = field(default_factory=list)
    popup_events: List[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return bool(self.steps) and all(s.passed for s in self.steps)

    @property
    def verdict(self) -> str:
        return "P" if self.passed else "F"

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id, "name": self.name, "type": self.case_type,
            "level": self.level, "verdict": self.verdict,
            "steps": [s.__dict__ for s in self.steps],
            "popup_events": self.popup_events,
            "screenshots": self.screenshots,
            "evidence": self.evidence,
        }


def fmt_dur(d) -> str:
    if d in (None, 0):
        return "持续显示"
    return f"{int(d)}ms"


# ---------------------------------------------------------------- assertions

class PopupAssertions:
    """断言辅助: 弹出 / 内容 / 时长 —— 三项判定"""

    def __init__(self, det: PopupDetectorBase, timing: dict):
        self.det = det
        self.t = timing

    def wait_and_check_popup(self, step_no: int, action: str,
                             expect_text: str, duration_ms: Optional[float],
                             settle_ms: Optional[int] = None) -> StepResult:
        """① 是否弹出 + ② 内容准确 + ③ 时长准确（一步完成三项判定）

        duration_ms: None/0 → 持续显示类（不校验时长，仅确认不提前消失）
                     >0     → 校验 [期望-容差, 期望+容差]
        """
        settle = settle_ms if settle_ms is not None else int(self.t.get("popup_settle_ms", 300))
        tol = int(self.t.get("duration_tolerance_ms", 400))
        if duration_ms in (None, 0):
            watch = settle + 1500            # 持续显示类: 观察1.5s仍显示即可
        else:
            watch = settle + int(duration_ms) + tol + 800
        expect_desc = f'提示"{expect_text}" {fmt_dur(duration_ms)}'

        ev = self.det.wait_popup(watch, expect_text or None)
        if ev is None:
            return StepResult(step_no, action, expect_desc, False, "超时未检测到弹窗")

        ok_text = True if not expect_text else self.det._text_match(ev.text, expect_text)
        if duration_ms is None:
            # 只验证出现+文字（A类信号丢失用例: 后续停发依赖弹窗在显）
            # 不等待消失, 事件保持open由后续步骤判定
            detail = f"检测到弹窗 {ev!r} (出现验证, 不等消失)"
            return StepResult(step_no, action, expect_desc, ok_text, detail)
        gone, dur = self.det.wait_disappear(ev, watch + 1000)
        if duration_ms in (None, 0):
            ok_dur = not gone                        # 持续显示: 不应消失
            dur_detail = "期望持续显示, " + ("仍在显示" if not gone else f"提前消失({dur:.0f}ms)")
        else:
            ok_dur = (duration_ms - tol) <= dur <= (duration_ms + tol)
            dur_detail = f"显示时长 {dur:.0f}ms (期望 {int(duration_ms)}±{tol}ms)"
        detail = f"检测到弹窗 {ev!r}; {dur_detail}"
        return StepResult(step_no, action, expect_desc, ok_text and ok_dur, detail)

    def check_no_popup(self, step_no: int, action: str, expect: str,
                       observe_ms: int) -> StepResult:
        """断言观察期内 无任何新弹窗"""
        n0 = len(self.det.events)
        t_end = time.perf_counter() + observe_ms / 1000.0
        while time.perf_counter() < t_end:
            time.sleep(0.05)
        new = self.det.events[n0:]
        passed = len(new) == 0
        detail = "观察期内无弹窗" if passed else f"意外弹窗: {[repr(e) for e in new]}"
        return StepResult(step_no, action, expect, passed, detail)

    def check_popup_disappeared(self, step_no: int, action: str, expect: str,
                                ev: PopupEvent, timeout_ms: int,
                                expect_still: bool = False) -> StepResult:
        """断言弹窗已消失（取消值后/到时后）

        expect_still=True 时反向断言: 期望弹窗仍显示（跛行超时例外等场景），
        未消失(gone=False)判为通过。
        """
        gone, dur = self.det.wait_disappear(ev, timeout_ms)
        if expect_still:
            passed = not gone
            detail = ("弹窗仍显示(符合预期)" if passed
                      else f"弹窗意外消失(显示{dur:.0f}ms)")
        else:
            passed = gone
            detail = (f"弹窗已消失(显示{dur:.0f}ms)" if gone
                      else f"弹窗未消失(等待{timeout_ms}ms超时)")
        return StepResult(step_no, action, expect, passed, detail)


# ---------------------------------------------------------------- runner

class PopupTestRunner:
    """
    用例执行器

    op 原语（cases/*.yaml 的 steps 使用, OK键逻辑已移除）:
      操作类:
        tx               发送信号值          {msg, signal, value}
        clear            报文信号恢复初值    {msg}
        stop_tx          报文停发(模拟超时)  {msg, duration_ms}
        resume_tx        报文恢复发送        {msg}
        ign_off/ign_on   电源切换            {}
        wait             等待                {duration_ms}
      验证类:
        verify_popup     弹出+内容+时长三合一 {text, duration_ms, save_as}
        verify_no_popup 无弹窗              {observe_ms}
        verify_disappear 弹窗已消失          {event_ref, timeout_ms}

    半自动模式(manual=True): 框架只负责信号模拟与步骤时序,
    验证类步骤转为控制台人工确认(期望结果打印给测试员, y/n判定)。

    用例级确认(case_confirm=True, 供GUI/半自动批跑):
      每条用例的信号模拟执行完后暂停, 回调 case_confirm_cb(case_id, name,
      expect_summary) → 返回 'pass'|'fail'|'retry'|'stop':
        pass  → 本条判定通过, 继续下一条
        fail  → 本条判定失败(标记F), 继续下一条
        retry → 重新执行本条用例(信号复位后重跑)
        stop  → 中止整批测试
    """

    def __init__(self, can, det: PopupDetectorBase, timing: dict, ign=None,
                 evchain=None, manual: bool = False, manual_timeout_s: int = 120,
                 case_confirm: bool = False, case_confirm_cb=None,
                 auto_confirm: bool = False, step_config_cb=None):
        self.can = can
        self.det = det          # manual模式可为None(不启动检测器)
        self.t = timing
        self.ign = ign          # IgnitionSimulator (P类), 可为None
        self.ev = evchain       # EvidenceChain (证据链, 可为None)
        self.manual = manual
        self.manual_timeout_s = manual_timeout_s
        self.case_confirm = case_confirm
        self.case_confirm_cb = case_confirm_cb
        # 自动确认: 取消"是否符合"人工验证弹窗(步骤级/用例级/配置字确认均自动通过)
        self.auto_confirm = auto_confirm
        # 步骤级配置字回调: fn(step_no, step) → 该步骤涉及配置字时先下发(UDS 0x2E/0x27)
        self.step_config_cb = step_config_cb
        self.asserts = PopupAssertions(det, timing) if det else None
        self.stop_requested = False
        self.last_confirm = "pass"
        self._ign_gw_started = False          # IG OFF 时启动的网关报文 0x18FFA0D0
        # 步骤间等待(默认0.5s): 每步执行后停顿, 便于观察实机仪表对每步信号的响应
        self.step_interval_s = float(timing.get("step_interval_ms", 500)) / 1000.0
        # 人工判定(通过/失败)提交后等待(默认1.5s, 要求1~2s): 再执行下一条用例/步骤
        self.confirm_after_s = float(timing.get("confirm_after_ms", 1500)) / 1000.0

    def _sleep_interruptible(self, seconds: float) -> None:
        """可被外部停止信号打断的等待(GUI停止→Ctrl+Break→STOP_REQUESTED)"""
        end = time.time() + seconds
        while True:
            if STOP_REQUESTED.is_set():
                raise KeyboardInterrupt
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(0.2, left))

    # ---------------------------------------------------- manual mode

    def _pause_auto_tx(self) -> None:
        """判定弹窗出现 → 停止自动测试(暂停周期发送, 仪表不再被持续驱动)。
        只有 CANSender 有 pause()/resume(); 测试用 FakeCan 无此方法时静默跳过。"""
        try:
            if self.can is not None and hasattr(self.can, "pause"):
                self.can.pause()
        except Exception:                         # noqa: BLE001
            pass

    def _resume_auto_tx(self) -> None:
        """人工判定提交后 → 恢复暂停前的周期发送, 继续自动测试"""
        try:
            if self.can is not None and hasattr(self.can, "resume"):
                self.can.resume()
        except Exception:                         # noqa: BLE001
            pass

    def _manual_confirm(self, step_no: int, action: str, expect: str) -> StepResult:
        """半自动模式: 控制台提示测试员人工确认, y/n判定(带所属用例信息)"""
        case_label = getattr(self, "_cur_case", "") or ""
        action_disp = re.sub(r"\s*\[(?:人工验证点|[^\]]*-人工[^\]]*)\]$", "",
                             str(action or ""))
        if self.auto_confirm:
            # 自动确认: 取消"是否符合"人工验证弹窗 → 直接判通过(仍打印步骤信息入日志/报告)
            print(f"\n【自动确认】" + (f"用例 {case_label} — " if case_label else "")
                  + f"步骤{step_no}: {action_disp}")
            print(f"  期望结果: {expect}")
            print("  (已开启自动确认: 跳过人工验证弹窗, 自动判通过)", flush=True)
            return StepResult(step_no, action, expect, True, "自动确认: 符合(跳过人工验证弹窗)")
        print("\n" + "=" * 62)
        print(f"【人工确认】" + (f"用例 {case_label} — " if case_label else "")
              + f"步骤{step_no}: {action_disp}")
        print(f"  期望结果: {expect}")
        print("  请观察实机仪表屏 →")
        # 步骤级判定弹窗出现: 停止自动测试(暂停CAN周期发送), 判定后恢复
        self._pause_auto_tx()
        try:
            ans = self._ask_yn()
            # 判定提交后等待1~2s再继续(期间保持发送暂停, 避免刚点完判定立刻驱动下一步)
            if self.confirm_after_s > 0:
                self._sleep_interruptible(self.confirm_after_s)
        finally:
            self._resume_auto_tx()
        passed = ans == 'y'
        detail = "人工确认: 符合" if passed else "人工确认: 不符合"
        return StepResult(step_no, action, expect, passed, detail)

    def _ask_yn(self) -> str:
        """y/n询问(超时按n=失败处理, 不阻塞自动化)
        统一经 console_input 单读线程读取, 超时不会遗留抢读 stdin 的线程"""
        import console_input
        console_input.drain()
        print(f"  符合=y / 不符合=n / 跳过=s  [{self.manual_timeout_s}s超时=n]: ",
              flush=True)
        ans = console_input.read_line(self.manual_timeout_s, STOP_REQUESTED)
        if STOP_REQUESTED.is_set():
            raise KeyboardInterrupt
        if not ans:
            print("(超时)")
            return 'n'
        return ans[0]

    # ---------------------------------------------------- main entry

    @staticmethod
    def _case_message_names(steps: List[dict]) -> List[str]:
        """本用例步骤涉及到的报文(tx/stop_tx/resume_tx/clear 的 msg)"""
        names: List[str] = []
        for st in steps:
            m = st.get("msg")
            if m and m not in names:
                names.append(m)
        return names

    def run_case(self, cr: CaseResult, steps: List[dict],
                 extra_msgs: Optional[List[str]] = None) -> CaseResult:
        log.info("=" * 60)
        log.info("执行用例 %s %s [%s/%s]", cr.case_id, cr.name, cr.case_type, cr.level)
        self._cur_case = f"{cr.case_id} {cr.name}"   # 人工确认提示中标注所属用例
        # 每条用例只发送该用例相关的报文/信号(其余报文停发, 信号复位初值)
        # extra_msgs: 伴随持续发送报文(如充电界面用例需全程发送网关NM报文)
        self._ign_gw_started = False           # 每条用例重新计: IG OFF 启动的网关报文
        self._case_msgs = self._case_message_names(steps)
        bg_msgs = [m for m in (extra_msgs or []) if m and m not in self._case_msgs]
        self._case_msgs += bg_msgs
        if hasattr(self.can, "enable_only"):
            self.can.enable_only(self._case_msgs, reset=True)
            log.info("  本用例信号范围: %s%s",
                     ", ".join(self._case_msgs) or "(无CAN报文, 仅人工/等待步骤)",
                     f" (含伴随报文: {', '.join(bg_msgs)})" if bg_msgs else "")
        state: Dict[str, PopupEvent] = {}     # 步骤间弹窗事件传递
        if not self.manual:
            self.det.reset()                  # 事件清零、计时归零
            # ---- 三方时钟对齐: det/ev/can 同一时刻归零, E2延迟才可比 ----
            if self.ev:
                self.ev.begin_case(cr.case_id)    # 内部归零
                self.det._t0 = self.ev._t0       # 检测器共用证据链零点
                if self.can and hasattr(self.can, "sync_evidence_clock"):
                    self.can.sync_evidence_clock()
                    self.can._monotonic_t0 = self.ev._t0
        else:
            if self.ev:
                self.ev.begin_case(cr.case_id)
            print(f"\n>>>>>> 用例 {cr.case_id} {cr.name} [{cr.case_type}/{cr.level}] "
                  f"(半自动: 信号模拟自动执行, 结果人工确认) <<<<<<")
        try:
            for i, st in enumerate(steps, 1):
                if STOP_REQUESTED.is_set():
                    raise KeyboardInterrupt
                if self.ev:
                    self.ev.set_step(i)
                # 步骤级配置字: 步骤涉及配置字(如 TireMonTypeCfg=02 && DrvTypCfg=0x0000)时
                # 先通过 UDS 0x2E 下发该步骤的配置字值(含 0x27 解锁), 再执行步骤/人工确认
                if self.step_config_cb is not None:
                    try:
                        self.step_config_cb(i, st)
                    except Exception as e:        # noqa: BLE001
                        log.warning("步骤%d配置字下发异常(忽略): %s", i, e)
                # 半自动: 验证类步骤转人工; 操作类照常自动执行
                # 导入器标记的人工点(wait + "[人工验证点]"/"[...-人工]")同样转人工确认,
                # 否则只静默等待10ms直接判通过, 测试员端看不到任何提示
                manual_point = (self.manual and st["op"] == "wait"
                                and (st.get("manual")
                                     or "人工" in str(st.get("action", ""))))
                if self.manual and (st["op"].startswith("verify")
                                    or manual_point):
                    expect = (st.get("expect") or
                              {"verify_popup": f'提示"{st.get("text", "")}"'
                               f' {fmt_dur(st.get("duration_ms"))}',
                               "verify_no_popup": "不显示弹窗",
                               "verify_disappear": st.get("expect", "弹窗消失/按期望"),
                               }.get(st["op"], "按用例期望"))
                    if st.get("negative"):
                        expect = NegativeControl.annotate(expect)
                    sr = self._manual_confirm(i, st.get("action", st["op"]), expect)
                    if st.get("negative"):
                        sr.passed = not sr.passed
                        sr.detail = NegativeControl.annotate(sr.detail)
                        sr.expect = NegativeControl.annotate(sr.expect)
                else:
                    sr = self._exec_step(i, st, state)
                    # E3 阴性对照: negative 步骤期望失败, 通过→FAIL
                    if st.get("negative"):
                        sr.passed = not sr.passed
                        sr.detail = NegativeControl.annotate(sr.detail)
                        sr.expect = NegativeControl.annotate(sr.expect or "期望本步骤断言失败")
                if self.ev:
                    self.ev.verdict(i, st.get("action", st["op"]), sr.passed, sr.detail)
                    if not self.manual:
                        self._evidence_shot(i, sr)
                cr.steps.append(sr)
                log.info("  步骤%d %s => %s %s", i, st.get("action", st.get("op")),
                         "通过" if sr.passed else "失败", sr.detail)
                if not sr.passed:
                    log.warning("步骤%d失败, 中止用例 %s", i, cr.case_id)
                    break
                # 每个步骤执行后等待2~3s(配置 timing.step_interval_ms, 默认2500ms)
                if self.step_interval_s > 0:
                    self._sleep_interruptible(self.step_interval_s)
        finally:
            self._recover_bus()
        if not self.manual:
            cr.popup_events = [repr(e) for e in self.det.events]
        if self.ev:
            cr.evidence = self.ev.seal()
        log.info("用例 %s 结果: %s", cr.case_id, cr.verdict)
        # ---- 用例级确认(半自动批跑): 信号模拟完成→等人工判定 ----
        if self.case_confirm and self.case_confirm_cb:
            expects = [s.expect for s in cr.steps if s.expect]
            if self.auto_confirm:
                # 自动确认: 取消用例级判定弹窗 → 直接通过, 不等人工
                ans = "pass"
                print(f"\n【自动确认】用例 {cr.case_id} {cr.name} — 跳过用例级判定弹窗, 自动通过",
                      flush=True)
                cr.steps.append(StepResult(
                    len(cr.steps) + 1, "人工判定", "自动判定通过", True,
                    "自动确认: 跳过人工用例级判定弹窗(自动通过)"))
                self.last_confirm = ans
            else:
                # 用例级判定弹窗出现: 停止自动测试(暂停CAN周期发送), 判定后恢复
                self._pause_auto_tx()
                try:
                    ans = self.case_confirm_cb(cr.case_id, cr.name,
                                               cr.verdict, expects)
                    # 点击通过/失败后等待1~2s再执行下一条用例(期间保持发送暂停);
                    # 停止测试无需等待
                    if self.confirm_after_s > 0 and ans != "stop":
                        self._sleep_interruptible(self.confirm_after_s)
                finally:
                    self._resume_auto_tx()
                self.last_confirm = ans            # 批跑层读取: pass/fail/retry/stop
                if ans == "stop":
                    self.stop_requested = True
                    cr.steps.append(StepResult(
                        len(cr.steps) + 1, "人工判定", "停止测试", True,
                        "人工选择停止, 结束本批测试"))
                elif ans == "retry":
                    cr.steps.append(StepResult(
                        len(cr.steps) + 1, "人工判定", "重试本条", True,
                        "人工选择重试(本条将重新执行)"))
                elif ans == "fail":
                    # 人工判定失败: 标记本条为F, 继续下一条用例
                    cr.steps.append(StepResult(
                        len(cr.steps) + 1, "人工判定", "人工判定失败", False,
                        "人工判定: 失败/不符合(继续下一条)"))
                elif ans == "pass":
                    # 人工判定通过: 显式记录人工确认(用例整体判P)
                    cr.steps.append(StepResult(
                        len(cr.steps) + 1, "人工判定", "人工判定通过", True,
                        "人工判定: 通过/符合(继续下一条)"))
        return cr

    def _evidence_shot(self, step_no: int, sr) -> None:
        """E1: 每个验证步骤取证截图（simulator渲染/真机检测器截屏）"""
        if not self.ev:
            return
        render = getattr(self.det, "render_snapshot", None)
        shot_fn = getattr(self.det, "on_shot_request", None)
        tag = "ok" if sr.passed else "fail"
        if callable(render):                      # simulator: 渲染虚拟仪表
            self.ev.shot(tag, render_fn=render,
                         note=f"步骤{step_no} {sr.action} [{'PASS' if sr.passed else 'FAIL'}] {sr.detail[:120]}")
        elif callable(shot_fn):                   # 真机: 检测器截屏
            self.ev.shot(tag, render_fn=shot_fn,
                         note=f"步骤{step_no} {sr.action} [{'PASS' if sr.passed else 'FAIL'}]")

    # ---------------------------------------------------- step dispatch

    # IGN OFF 时同时发送的网关报文(伴随报文): 0x18FFA0D0 → MSG_18FFA0D0
    IGN_OFF_GW_MSG = "MSG_18FFA0D0"

    def _start_ign_off_gw_msg(self) -> None:
        """执行 IG(IGN) OFF 时同时发送网关报文 0x18FFA0D0(周期发送, 直至 IG ON / 用例结束)。
        用例开始时 enable_only 只启用本用例报文, 这里把它重新启用;
        报文需已在 CANSender 注册(项目矩阵/DBC 中的 0x18FFA0D0)。"""
        name = self.IGN_OFF_GW_MSG
        try:
            if self.can is None or not hasattr(self.can, "resume_tx"):
                return
            reg = getattr(self.can, "registered", []) or []
            if name not in reg:
                log.warning("IGN OFF: 网关报文 %s(0x18FFA0D0) 未注册, 跳过", name)
                return
            if hasattr(self.can, "is_enabled") and self.can.is_enabled(name):
                return                            # 本用例自己就在发(如伴随报文)
            self.can.resume_tx(name)
            self._ign_gw_started = True
            log.info("IGN OFF: 同时发送网关报文 %s (0x18FFA0D0)", name)
        except Exception as e:                    # noqa: BLE001
            log.warning("IGN OFF 启用网关报文失败: %s", e)

    def _stop_ign_off_gw_msg(self) -> None:
        """IG(IGN) ON 后: 停止 IG OFF 时启动的网关报文 0x18FFA0D0。
        仅停止本 runner 在 IGN OFF 时启动的那次; 本用例自身报文(步骤/伴随报文)不动。"""
        if not getattr(self, "_ign_gw_started", False):
            return
        name = self.IGN_OFF_GW_MSG
        self._ign_gw_started = False
        try:
            if name in (getattr(self, "_case_msgs", None) or []):
                return                            # 用例自身就在用该报文 → 不停
            if self.can is None or not hasattr(self.can, "stop_tx"):
                return
            if hasattr(self.can, "is_enabled") and not self.can.is_enabled(name):
                return
            self.can.stop_tx(name)
            log.info("IGN ON: 停止发送网关报文 %s (0x18FFA0D0)", name)
        except Exception as e:                    # noqa: BLE001
            log.warning("IGN ON 停止网关报文失败: %s", e)

    def _exec_ign(self, i: int, action: str, st: dict, on: bool) -> StepResult:
        """IGN ON/OFF 步骤: 调 ign 适配器并校验结果(失败判FAIL), 再等稳定时间"""
        expect = st.get("expect", "")
        label = "IGN ON" if on else "IGN OFF"
        if not on:                                # IG(IGN) OFF: 同时发送网关报文 0x18FFA0D0
            self._start_ign_off_gw_msg()
        if not self.ign:
            time.sleep(0.1)
            if on:                                # IG(IGN) ON: 停止 IGN OFF 时发的网关报文
                self._stop_ign_off_gw_msg()
            return StepResult(i, action, expect, True,
                              f"{label} (未启用IGN控制, 仅记录)")
        try:
            res = self.ign.on() if on else self.ign.off()
        except Exception as e:                    # noqa: BLE001
            if on:
                self._stop_ign_off_gw_msg()
            log.error("IGN %s 执行异常: %s", label, e)
            return StepResult(i, action, expect, False, f"{label} 失败: {e}")
        ok, detail = (True, "") if res is None else res
        if on:                                    # IG(IGN) ON 后停止网关报文 0x18FFA0D0
            self._stop_ign_off_gw_msg()
        settle = float(getattr(self.ign, "settle_s", 0) or 0)
        time.sleep(max(0.1, settle))
        if not ok:
            log.error("IGN %s 失败: %s", label, detail)
        return StepResult(i, action, expect, bool(ok),
                          f"{label} {'成功' if ok else '失败'}: {detail}")

    def _exec_step(self, i: int, st: dict, state: Dict[str, PopupEvent]) -> StepResult:
        op = st["op"]
        action = st.get("action", op)

        # ---------- 操作原语 ----------
        if op == "tx":
            self.can.tx_signal(st["msg"], st["signal"], st["value"])
            time.sleep(0.02)
            return StepResult(i, action, st.get("expect", ""), True,
                              f'{st["msg"]}.{st["signal"]}={st["value"]}')

        if op == "clear":
            self.can.clear_signals(st["msg"])
            time.sleep(0.02)
            return StepResult(i, action, st.get("expect", ""), True, "信号恢复初值")

        if op == "stop_tx":
            self.can.stop_tx(st["msg"])
            wait_ms = int(st.get("duration_ms", 0))
            if wait_ms:
                time.sleep(wait_ms / 1000.0)
            # 停发duration到时自动恢复发送（后续显式resume_tx幂等无害）
            self.can.resume_tx(st["msg"])
            return StepResult(i, action, st.get("expect", ""), True,
                              f"报文停发 {wait_ms}ms (已恢复)")

        if op == "resume_tx":
            self.can.resume_tx(st["msg"])
            time.sleep(int(self.t.get("bus_off_recover_ms", 150)) / 1000.0)
            return StepResult(i, action, st.get("expect", ""), True, "报文已恢复发送")

        if op == "ign_off":
            return self._exec_ign(i, action, st, on=False)

        if op == "ign_on":
            return self._exec_ign(i, action, st, on=True)

        if op == "wait":
            ms = int(st.get("duration_ms", 100))
            t0 = time.perf_counter()
            time.sleep(ms / 1000.0)
            actual = (time.perf_counter() - t0) * 1000.0
            if st.get("calibrate") and self.ev:
                self.ev.calibrate(ms, actual, f"步骤{i} 时钟校准(wait {ms}ms)")
            return StepResult(i, action, st.get("expect", ""), True,
                              f"等待{ms}ms (实测{actual:.1f}ms)")

        # ---------- 验证原语 ----------
        if op == "verify_popup":
            sr = self.asserts.wait_and_check_popup(
                i, action, st.get("text", ""), st.get("duration_ms"),
                settle_ms=st.get("settle_ms"))
            if st.get("save_as") and sr.passed:
                ev = self.det.latest_popup(st.get("text") or None)
                if ev is not None:
                    state[st["save_as"]] = ev
            return sr

        if op == "verify_no_popup":
            return self.asserts.check_no_popup(
                i, action, st.get("expect", "不显示弹窗"),
                int(st.get("observe_ms", 1500)))

        if op == "verify_disappear":
            ref = st.get("event_ref", "last")
            if ref == "last":
                ev = self.det.events[-1] if self.det.events else None
            else:
                ev = state.get(ref)
            if ev is None:
                return StepResult(i, action, st.get("expect", "取消弹窗"), False,
                                  "无在显弹窗事件可引用")
            return self.asserts.check_popup_disappeared(
                i, action, st.get("expect", "取消弹窗"), ev,
                int(st.get("timeout_ms", 1500)),
                expect_still=bool(st.get("expect_still", False)))

        return StepResult(i, action, st.get("expect", ""), False, f"未知操作: {op}")

    # ---------------------------------------------------- cleanup

    def _recover_bus(self) -> None:
        """用例结束: 恢复本用例相关报文发送(stop_tx恢复), 其余报文保持停发;
        信号保持末态供人工确认观察, 下一用例开始时再复位初值。"""
        try:
            names = getattr(self, "_case_msgs", None)
            if names is not None and hasattr(self.can, "enable_only"):
                self.can.enable_only(names, reset=False)
            else:
                self.can.resume_all()
                for name in self.can.registered:
                    self.can.clear_signals(name)
        except Exception as e:      # noqa: BLE001
            log.error("总线恢复异常: %s", e)

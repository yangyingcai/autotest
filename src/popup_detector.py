# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - 弹窗检测层
=========================================
三种可切换的弹窗判定模式（can_config.yaml: ui_check.mode）:

  simulator - 内置IC仪表模拟器（无真实仪表/无硬件时闭环自测）:
              按规范策略解析CAN信号自行"弹出"模拟弹窗，由显示时长/
              取消值自动消除（OK键消除逻辑已按需求移除）。用于上真机前
              验证自动化框架的 发送→检测→断言 闭环。

  ocr       - 真机模式: mss截屏 → Tesseract中文OCR → 文字相似度匹配，
              输出 弹窗文字/出现时刻/消失时刻。
              依赖: pip install mss opencv-python pytesseract + Tesseract(chi_sim)

  template  - 真机模式: OpenCV模板匹配弹窗截图（需先运行 prepare_templates.py
              从实机截取各弹窗模板图）。
              依赖: pip install mss opencv-python

统一输出 PopupEvent(start_ms, end_ms, text) 供 runner 断言三项:
  ① 是否弹出  ② 内容是否准确  ③ 显示时长是否准确
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger("ic_popup.ui")


# ---------------------------------------------------------------- result type

class PopupEvent:
    """一次弹窗显示事件"""

    def __init__(self, text: str, start_ms: float, end_ms: Optional[float] = None,
                 msg: str = "", signal: str = "", trigger=None):
        self.text = text
        self.start_ms = start_ms          # 出现时刻（相对用例起点, ms）
        self.end_ms = end_ms              # 消失时刻; None=仍在显示
        self.msg = msg                    # 触发报文名（证据链E2关联用）
        self.signal = signal              # 触发信号名
        self.trigger = trigger            # 触发值
        self.remark: str = ""             # 附加说明（OCR相似度/模板置信度等）

    @property
    def duration_ms(self) -> float:
        if self.end_ms is None:
            return -1.0
        return self.end_ms - self.start_ms

    def __repr__(self) -> str:
        end = "仍显示" if self.end_ms is None else f"{self.end_ms:.0f}ms"
        return f"PopupEvent({self.text!r}, {self.start_ms:.0f}ms→{end}, 时长{self.duration_ms:.0f}ms)"


# ---------------------------------------------------------------- similarity

def similarity(a: str, b: str) -> float:
    """字符级2-gram Dice相似度（对OCR单字识别错误鲁棒）"""
    a = re.sub(r"\s+", "", a or "")
    b = re.sub(r"\s+", "", b or "")
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    grams = lambda s: [s[i:i + 2] for i in range(len(s) - 1)]
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 1.0 if (a in b or b in a) else 0.0
    overlap = sum((Counter(ga) & Counter(gb)).values())
    return 2.0 * overlap / (len(ga) + len(gb))


# ---------------------------------------------------------------- base class

class PopupDetectorBase:
    """检测器接口: start/stop/reset/wait_popup/wait_disappear/latest_popup"""

    POLL_MS = 20

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.events: List[PopupEvent] = []
        self._t0: float = time.perf_counter()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._snapshots: List[Tuple[float, str]] = []   # (rel_ms, 截图路径)
        self.on_event = None        # 证据链回调: fn(event_dict) —— 出现/消失时调用
        self.on_shot_request = None # 截屏请求: fn() -> PIL.Image/路径（真机mss/模拟器渲染）

    def _emit(self, ev: PopupEvent, phase: str) -> None:
        """事件回调（证据链订阅）"""
        if self.on_event:
            try:
                self.on_event({
                    "phase": phase,                      # on / off / cancel / ok / timeout
                    "text": ev.text, "start_ms": ev.start_ms, "end_ms": ev.end_ms,
                    "msg": ev.msg, "signal": ev.signal, "trigger": ev.trigger,
                })
            except Exception as e:                      # noqa: BLE001
                log.warning("证据回调异常: %s", e)

    # ---- 生命周期 ----
    def start(self) -> None:
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._poll_loop, name="PopupDetector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    def reset(self) -> None:
        """用例开始: 清空事件、重置计时零点"""
        self.events.clear()
        self._snapshots.clear()
        self._t0 = time.perf_counter()

    def rel_ms(self) -> float:
        """相对用例起点的当前时刻(ms)"""
        return (time.perf_counter() - self._t0) * 1000.0

    # ---- 子类实现 ----
    def _poll_loop(self) -> None:
        raise NotImplementedError

    # ---- 断言查询接口 ----
    def latest_popup(self, expect_text: Optional[str] = None) -> Optional[PopupEvent]:
        """最近一次弹窗事件（可按期望文字过滤）"""
        if not self.events:
            return None
        if expect_text:
            for ev in reversed(self.events):
                if self._text_match(ev.text, expect_text):
                    return ev
            return None
        return self.events[-1]

    def wait_popup(self, timeout_ms: int, expect_text: Optional[str] = None) -> Optional[PopupEvent]:
        """阻塞等待弹窗出现; 超时返回None"""
        deadline = time.perf_counter() + timeout_ms / 1000.0
        while time.perf_counter() < deadline:
            ev = self.latest_popup(expect_text)
            if ev is not None:
                return ev
            time.sleep(self.POLL_MS / 1000.0)
        return None

    def wait_disappear(self, ev: PopupEvent, timeout_ms: int) -> Tuple[bool, float]:
        """等待弹窗消失; 返回(是否消失, 实际时长ms)"""
        deadline = time.perf_counter() + timeout_ms / 1000.0
        while time.perf_counter() < deadline:
            if ev.end_ms is not None:
                return True, ev.duration_ms
            time.sleep(self.POLL_MS / 1000.0)
        return (ev.end_ms is not None), ev.duration_ms

    def _text_match(self, actual: str, expect: str) -> bool:
        """文字匹配: 精确 → 去空白精确 → 相似度阈值"""
        if actual == expect:
            return True
        strip = lambda s: re.sub(r"\s+", "", s or "")
        if strip(actual) == strip(expect):
            return True
        th = float(self.cfg.get("ui_check", {}).get("ocr", {}).get("match_threshold", 0.75))
        return similarity(actual, expect) >= th

    def snapshot(self, rel_ms: float, path: str) -> None:
        """记录检测结果截图路径（报告用）"""
        self._snapshots.append((rel_ms, path))


# ---------------------------------------------------------------- simulator

class SimulatorDetector(PopupDetectorBase):
    """
    内置IC仪表模拟器（配合 virtual CAN 闭环自测）。

    rules 格式（来自 popup_db.rules_for_simulator / 用例YAML追加项）:
        "CCU_VehFltLvl_Msg.CCU_VehFltLvl":     # 基础键: 报文名.信号名
            trigger: 0x4
            text: "车辆即将断电，请立即停车"
            duration_ms: 3000        # 0/负 = 持续显示
        多值枚举信号会展开成 "报文名.信号名@值" 多条规则（互斥）。

    信号值来源: get_value(msg_name, signal) -> float（由 main.py 注入，
    读 CANSender 当前信号状态 —— 与总线上被测IC所见一致）。

    策略语义（对应真实IC + 规范V2.6, OK键消除逻辑已移除）:
      · 边沿触发: 信号从非触发值跳变到触发值时弹窗显示（持续满足不重弹）
      · 信号≠trigger → 取消弹窗（并解除锁存）
      · 显示时长到 → 消除并锁存该触发值, 条件复位前不再弹
      · 持续显示类(duration_ms≤0): 只能由信号取消消除
      · CAN停发: main.py 注入 timeout_ms 后, 超过阈值视信号为无效(丢失)
        → 标准弹窗显示3s后消失 / 跛行类一直显示（按 persist_on_timeout）
    """

    #: (msg_name, signal) -> 停发后信号丢失的延迟ms（模拟被测IC超时计数）;
    #: 空表=立即丢失。由create_detector按矩阵周期推导注入。
    TIMEOUT_TABLE: Dict[Tuple[str, str], int] = {}

    def __init__(self, cfg: dict, rules: Dict[str, dict],
                 get_value: Callable[[str, str], float],
                 msg_alive: Optional[Callable[[str], bool]] = None):
        super().__init__(cfg)
        # 键: "Msg.Sig" 或 "Msg.Sig@trigger_value"（多值枚举展开）
        self.rules: Dict[str, dict] = dict(rules)
        self.get_value = get_value
        # 报文在线判定: fn(msg_name)->bool; None=恒在线(不走CAN接收语义)
        # False时模拟"被测IC已判CAN超时, 信号值无效"（用例stop_tx生效）
        self.msg_alive = msg_alive or (lambda _m: True)
        # 停发时刻记录: msg_name -> 停发开始的相对时刻（用于超时阈值延迟判定）
        self._offline_since: Dict[str, float] = {}
        # 在线时最后有效信号值（停发后阈值前保持）
        self._hold_val: Dict[Tuple[str, str], float] = {}
        self._lock = threading.RLock()
        self._active: Dict[Tuple[str, str], PopupEvent] = {}   # (msg,sig) -> 在显事件
        # 已消除锁存: (msg,sig) -> 已显示过且被消除(到时/OK)的触发值
        # 同一触发值持续满足不重弹; 换成另一个触发值=新事件, 允许弹
        self._dismissed: Dict[Tuple[str, str], float] = {}
        self._last_seen: Dict[Tuple[str, str], float] = {}     # (msg,sig) -> 信号最后有效时刻
        self._invalidate: Dict[Tuple[str, str], bool] = {}     # 信号是否已判丢失

    # ---- 外部接口 ----
    # 注: OK键消除逻辑已按需求移除（2026-09-07），弹窗消除仅由
    #     信号不满足/显示时长到 触发。保留方法仅为兼容旧调用方并告警。

    def render_snapshot(self) -> "object":
        """渲染虚拟仪表快照（E1截图证据）: 弹窗文字+计时画面"""
        return self._render_ic_screen()

    def _render_ic_screen(self):
        """PIL渲染: 深色仪表背景 + 中央弹窗文字 + 相对计时（无PIL时返回None）"""
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            log.warning("Pillow未安装, 跳过虚拟仪表渲染")
            return None
        with self._lock:
            actives = list(self._active.values())
            now = self.rel_ms()
        W, H = 800, 480
        img = Image.new("RGB", (W, H), (10, 10, 14))
        d = ImageDraw.Draw(img)
        try:
            font_big = ImageFont.truetype("msyh.ttc", 30)
            font_sm = ImageFont.truetype("msyh.ttc", 18)
        except OSError:
            font_big = font_sm = ImageFont.load_default()
        d.text((20, 16), "XG-IC SIMULATOR  (virtual CAN 500k)", fill=(90, 140, 255), font=font_sm)
        d.text((20, 44), f"t = {now:8.0f} ms", fill=(200, 200, 200), font=font_sm)
        if actives:
            ev = actives[-1]
            # 弹窗卡片
            x0, y0, x1, y1 = 60, 170, W - 60, 300
            d.rectangle([x0, y0, x1, y1], fill=(28, 30, 40), outline=(255, 180, 40), width=3)
            d.text((x0 + 24, y0 + 30), "⚠", fill=(255, 200, 60), font=font_big)
            d.text((x0 + 80, y0 + 28), ev.text, fill=(255, 255, 255), font=font_big)
            el = now - ev.start_ms
            d.text((x0 + 24, y0 + 82), f"shown {el:.0f} ms  (since {ev.start_ms:.0f} ms)",
                   fill=(160, 220, 160), font=font_sm)
            d.text((x0 + 24, y0 + 104), f"trigger: {ev.msg}.{ev.signal} == {ev.trigger}",
                   fill=(140, 140, 150), font=font_sm)
        else:
            d.text((W // 2 - 90, 220), "（无弹窗显示）", fill=(90, 90, 100), font=font_sm)
        return img

    def set_timeout(self, msg_name: str, signal: str, threshold_ms: int) -> None:
        """注入/更新某信号的CAN超时阈值（A类用例用）"""
        with self._lock:
            self.TIMEOUT_TABLE[(msg_name, signal)] = int(threshold_ms)

    # ---- 内部 ----
    def _signal_keys(self) -> Dict[Tuple[str, str], List[Tuple[str, dict]]]:
        """(msg,sig) -> [(rule_key, rule), ...]  多值枚举共享同一信号键"""
        out: Dict[Tuple[str, str], List[Tuple[str, dict]]] = {}
        for rk, rule in self.rules.items():
            base = rk.split("@", 1)[0]
            msg, sig = base.split(".", 1)
            out.setdefault((msg, sig), []).append((rk, rule))
        return out

    def _poll_loop(self) -> None:
        by_signal = self._signal_keys()
        while not self._stop_evt.is_set():
            now = self.rel_ms()
            with self._lock:
                # 逐信号评估（OK键消除逻辑已移除）
                for (msg_name, sig_name), rules in by_signal.items():
                    key = (msg_name, sig_name)
                    # 报文在线判定 + 超时阈值延迟（模拟被测IC: 停发后经过
                    # TIMEOUT_TABLE阈值才判信号丢失, 阈值前保持最后有效值）
                    if not self.msg_alive(msg_name):
                        since = self._offline_since.setdefault(msg_name, now)
                        th = self.TIMEOUT_TABLE.get(key, 0)
                        if (now - since) < th:
                            # 阈值未到: 保持上一有效值（模拟IC仍在正常解析）
                            val = self._hold_val.get(key)
                        else:
                            val = None      # 超时: 信号无效
                    else:
                        self._offline_since.pop(msg_name, None)
                        try:
                            val = self.get_value(msg_name, sig_name)
                            self._hold_val[key] = val
                        except KeyError:
                            val = None
                    # CAN超时判定（注入阈值才启用）
                    th = self.TIMEOUT_TABLE.get(key)
                    if th and val is not None:
                        if (now - self._last_seen.get(key, now)) > th:
                            self._invalidate[key] = True
                            log.info("[模拟IC] 信号丢失判定: %s.%s 超时>%dms",
                                     msg_name, sig_name, th)
                    lost = self._invalidate.get(key, False)

                    # 匹配当前值的规则（信号有效且值==trigger）
                    hit_rule = None
                    if val is not None and not lost:
                        for rk, rule in rules:
                            trig = rk.split("@", 1)
                            trig_val = float(trig[1]) if len(trig) > 1 else float(rule["trigger"])
                            if float(val) == trig_val:
                                hit_rule = (rk, rule)
                                break

                    active = self._active.get(key)
                    if hit_rule is None:
                        # 无触发: 取消在显弹窗 + 解除锁存（条件复位）
                        # 例外: 持续显示类且处于信号丢失状态 → 一直显示(跛行例外)
                        persist = any(bool(r.get("persist_on_timeout")) for _rk, r in rules)
                        if active is not None and persist and self._invalidate.get(key, False):
                            log.debug("[模拟IC] 信号丢失但持续显示类保持(跛行例外): %s", active.text)
                            continue
                        if active is not None:
                            active.end_ms = now
                            self._active.pop(key, None)
                            log.info("[模拟IC] 弹窗取消(信号不满足/丢失): %s @%.0fms",
                                     active.text, now)
                            self._emit(active, "cancel")
                        self._dismissed.pop(key, None)
                        continue

                    rk, rule = hit_rule
                    trig_val = float(rk.split("@", 1)[1]) if "@" in rk else float(rule["trigger"])
                    if active is None:
                        # 锁存检查: 同一触发值已消除过 → 不重弹; 新触发值 → 允许
                        if self._dismissed.get(key, None) == trig_val:
                            continue
                        ev = PopupEvent(text=rule["text"], start_ms=now,
                                        msg=msg_name, signal=sig_name,
                                        trigger=trig_val)
                        self._active[key] = ev
                        self.events.append(ev)
                        log.info("[模拟IC] 弹窗显示: %s @%.0fms", rule["text"], now)
                        self._emit(ev, "on")
                    else:
                        # 显示中: 到时自动消除（持续显示类不消除）
                        dur = float(rule.get("duration_ms", 3000))
                        if dur > 0 and (now - active.start_ms) >= dur:
                            active.end_ms = now
                            self._active.pop(key, None)
                            # 到时消除后锁存该触发值: 条件复位前不再重弹
                            self._dismissed[key] = trig_val
                            log.info("[模拟IC] 弹窗到时消失: %s (%.0fms)",
                                     rule["text"], now - active.start_ms)
                            self._emit(active, "timeout")
            self._stop_evt.wait(self.POLL_MS / 1000.0)


# ---------------------------------------------------------------- OCR (真机)

class OcrDetector(PopupDetectorBase):
    """
    真机OCR检测: 采集层抓帧(ui_capture: 屏幕区域/HDMI采集卡/静态图回放)
    → 灰度/二值化 → Tesseract中文 → 与 popup_db 全部弹窗文字做相似度匹配。

    判定策略（区别于旧版"整屏任意文字"）:
      整屏OCR噪声大（车速/档位/时间等常显内容恒在）, 不能"有字=有弹窗"。
      只有当画面文字与 popup_db 中某条弹窗文字 相似度≥match_threshold
      才判定弹窗出现 —— 与 runner 断言的 expect_text 同源, 不会误报。
      popup_texts 未注入时退化为"非空文字=弹窗"（调试模式, 报告会标注）。

    配置(ui_check.ocr):
      lang / psm / match_threshold   Tesseract与匹配阈值
      roi_hint: [x, y, w, h]         可选, 弹窗预期区域(比例0~1, 相对画面),
                                     命中时裁剪该区域识别(提速+抗噪声);
                                     区域内未命中则回落整屏识别(布局漂移容错)
    """

    POLL_MS = 120                  # OCR单帧耗时长(~80-300ms), 20ms轮询无意义

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        try:
            import pytesseract
            self._pytesseract = pytesseract
        except ImportError as e:
            raise RuntimeError("真机OCR模式需要: pip install mss opencv-python pytesseract "
                               "+ 安装Tesseract(含chi_sim中文包)") from e
        from ui_capture import ScreenCapture
        self._cap = ScreenCapture(cfg)
        self._cv2 = __import__("cv2")
        ocr = cfg.get("ui_check", {}).get("ocr", {})
        self.lang = ocr.get("lang", "chi_sim")
        self.psm = int(ocr.get("psm", 7))
        self.threshold = float(ocr.get("match_threshold", 0.75))
        self.roi_hint = ocr.get("roi_hint")            # [x,y,w,h] 比例坐标或None
        self.popup_texts: Dict[str, str] = {}          # 期望文字池(由main注入)
        self._last_text = ""
        self._onset_ms: Optional[float] = None
        self._last_error_logged = 0.0

    def set_popup_texts(self, texts: Dict[str, str]) -> None:
        """注入弹窗文字池 {规则键: 弹窗文字}（来自 popup_db + 用例追加规则）"""
        self.popup_texts = dict(texts)

    def _ocr_text(self, img) -> str:
        """PIL Image → 二值化 → OCR文字"""
        import numpy as np
        gray = self._cv2.cvtColor(np.array(img), self._cv2.COLOR_RGB2GRAY)
        gray = self._cv2.threshold(gray, 0, 255,
                                   self._cv2.THRESH_BINARY + self._cv2.THRESH_OTSU)[1]
        return self._pytesseract.image_to_string(
            gray, lang=self.lang, config=f"--psm {self.psm}").strip()

    def _grab_text(self) -> str:
        img = self._cap.grab()
        if img is None:
            return ""
        # roi_hint: 先只识别弹窗预期区域; 未命中回落整屏（布局漂移容错）
        if self.roi_hint:
            W, H = img.size
            x, y, w, h = self.roi_hint
            crop = img.crop((int(x * W), int(y * H),
                             int((x + w) * W), int((y + h) * H)))
            text = self._ocr_text(crop)
            if text and self._match_known(text):
                return text
        return self._ocr_text(img)

    def _match_known(self, text: str) -> Optional[PopupEvent]:
        """画面文字 vs 弹窗文字池: 返回命中的最佳(文字, 相似度); 无池返回None"""
        if not self.popup_texts:
            return None
        best, best_sim = None, 0.0
        for expect in set(self.popup_texts.values()):
            sim = similarity(text, expect)
            if sim > best_sim:
                best, best_sim = expect, sim
        return (best, best_sim) if best_sim >= self.threshold else None

    def _poll_loop(self) -> None:
        self._cap.open()
        while not self._stop_evt.is_set():
            now = self.rel_ms()
            try:
                text = self._grab_text()
            except Exception as e:      # noqa: BLE001
                # 采集/OCR异常限频记录, 避免日志刷屏
                if now - self._last_error_logged > 3000:
                    log.error("OCR检测失败: %s", e)
                    self._last_error_logged = now
                text = ""
            # 命中判定: 有文字池 → 必须相似度达标; 无池 → 非空即弹窗(调试)
            known = self._match_known(text) if text else None
            has = bool(known) if self.popup_texts else bool(text)
            show_text = known[0] if known else text
            if has and self._onset_ms is None:
                self._onset_ms = now
                ev = PopupEvent(text=show_text, start_ms=now)
                if known:
                    ev.remark = f"OCR相似度{known[1]:.2f}"
                self.events.append(ev)
                log.info("[OCR] 弹窗出现: %r @%.0fms%s", show_text, now,
                         f" (相似度{known[1]:.2f})" if known else "")
                self._emit(ev, "on")
            elif has and self._onset_ms is not None and show_text != self._last_text:
                # 文字变化视为新事件
                self.events[-1].end_ms = now
                self._onset_ms = now
                ev = PopupEvent(text=show_text, start_ms=now)
                self.events.append(ev)
                log.info("[OCR] 弹窗文字变化: %r @%.0fms", show_text, now)
                self._emit(ev, "on")
            elif not has and self._onset_ms is not None:
                self.events[-1].end_ms = now
                self._onset_ms = None
                log.info("[OCR] 弹窗消失 @%.0fms", now)
                self._emit(self.events[-1], "off")
            self._last_text = text
            self._stop_evt.wait(self.POLL_MS / 1000.0)
        self._cap.close()

    # ---- E1 真机取证: 采集层当前帧 ----
    def render_snapshot(self):
        return self._cap.grab()


# ---------------------------------------------------------------- 模板匹配 (真机)

class TemplateDetector(PopupDetectorBase):
    """
    真机模板匹配检测: 采集层抓帧(ui_capture) 与 templates/ 下弹窗模板图做
    OpenCV matchTemplate, 置信度 ≥ threshold 判为弹窗显示。

    事件文字 = 模板文件名(去扩展名)。模板文件名即"弹窗标识", 与用例
    verify_popup.text 匹配走同一 _text_match（精确/去空白/相似度）。
    模板命名建议与弹窗文字一致: templates/车辆即将断电，请立即停车.png

    多尺度: 真机画面分辨率与截模板时不一致会导致匹配失败,
    template.scales(默认[1.0]) 可配多档缩放重试, 如 [0.8, 0.9, 1.0, 1.1]。
    """

    POLL_MS = 60                   # 模板匹配单帧耗时(~20-60ms)

    @staticmethod
    def _imread_gray(path: str):
        """读灰度图。cv2.imread不支持中文路径(模板名=弹窗文字全中文),
        用 np.fromfile + imdecode 兜底"""
        import numpy as np
        cv2 = __import__("cv2")
        if path.isascii():
            return cv2.imread(path, 0)
        try:
            return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        except Exception:                       # noqa: BLE001
            return None

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self._cv2 = __import__("cv2")
        from ui_capture import ScreenCapture
        self._cap = ScreenCapture(cfg)
        import os
        tpl_cfg = cfg.get("ui_check", {}).get("template", {})
        tdir = tpl_cfg.get("dir", "templates/")
        if not os.path.isabs(tdir):
            # 相对路径基于工程根(=src上级), 与运行目录无关
            tdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), tdir)
        self.threshold = float(tpl_cfg.get("threshold", 0.80))
        self.scales = [float(s) for s in tpl_cfg.get("scales", [1.0])]
        self.templates: List[Tuple[str, object]] = []
        if os.path.isdir(tdir):
            for fn in sorted(os.listdir(tdir)):
                if fn.lower().endswith((".png", ".jpg", ".bmp")):
                    img = self._imread_gray(os.path.join(tdir, fn))
                    if img is not None:
                        self.templates.append((os.path.splitext(fn)[0], img))
                    else:
                        log.warning("模板图读取失败: %s", fn)
        if not self.templates:
            log.warning("模板目录为空: %s (先运行 prepare_templates.py 截取模板图)", tdir)
        else:
            log.info("已加载模板 %d 个: %s", len(self.templates),
                     ", ".join(n for n, _ in self.templates[:5]) +
                     ("..." if len(self.templates) > 5 else ""))
        self._onset: Optional[PopupEvent] = None

    def _match_frame(self):
        """当前帧最佳匹配: (模板名, 置信度) 或 (None, 0)"""
        gray = self._cap.grab_gray()
        if gray is None:
            return None, 0.0
        best_name, best_score = None, 0.0
        for name, tpl in self.templates:
            th, tw = tpl.shape[:2]
            for scale in self.scales:
                tpl2 = tpl if scale == 1.0 else self._cv2.resize(
                    tpl, (int(tw * scale), int(th * scale)))
                th2, tw2 = tpl2.shape[:2]
                if gray.shape[0] < th2 or gray.shape[1] < tw2:
                    continue
                res = self._cv2.matchTemplate(gray, tpl2, self._cv2.TM_CCOEFF_NORMED)
                score = float(res.max())
                if score > best_score:
                    best_name, best_score = name, score
                    if best_score > 0.98:      # 已近满分, 不再试其余尺度
                        return best_name, best_score
        return best_name, best_score

    def _poll_loop(self) -> None:
        self._cap.open()
        while not self._stop_evt.is_set():
            now = self.rel_ms()
            try:
                hit, score = self._match_frame()
            except Exception as e:             # noqa: BLE001
                log.error("模板匹配失败: %s", e)
                hit, score = None, 0.0
            hit = hit if score >= self.threshold else None
            if hit and self._onset is None:
                self._onset = PopupEvent(text=hit, start_ms=now)
                self.events.append(self._onset)
                log.info("[模板] 弹窗出现: %s (%.2f) @%.0fms", hit, score, now)
                self._emit(self._onset, "on")
            elif hit and self._onset is not None and hit != self._onset.text:
                self._onset.end_ms = now
                self._onset = PopupEvent(text=hit, start_ms=now)
                self.events.append(self._onset)
                log.info("[模板] 弹窗切换: %s (%.2f) @%.0fms", hit, score, now)
                self._emit(self._onset, "on")
            elif not hit and self._onset is not None:
                self._onset.end_ms = now
                log.info("[模板] 弹窗消失: %s @%.0fms", self._onset.text, now)
                self._emit(self._onset, "off")
                self._onset = None
            self._stop_evt.wait(self.POLL_MS / 1000.0)
        self._cap.close()

    # ---- E1 真机取证: 采集层当前帧 ----
    def render_snapshot(self):
        return self._cap.grab()


# ---------------------------------------------------------------- factory

def create_detector(cfg: dict, rules: Optional[Dict[str, dict]] = None,
                    get_value: Optional[Callable[[str, str], float]] = None,
                    msg_alive: Optional[Callable[[str], bool]] = None) -> PopupDetectorBase:
    """按配置创建检测器"""
    mode = cfg.get("ui_check", {}).get("mode", "simulator")
    if mode == "simulator":
        if rules is None or get_value is None:
            raise ValueError("simulator 模式需要 rules 与 get_value")
        det = SimulatorDetector(cfg, rules, get_value, msg_alive)
        return det
    if mode == "ocr":
        return OcrDetector(cfg)
    if mode == "template":
        return TemplateDetector(cfg)
    raise ValueError(f"未知检测模式: {mode}")

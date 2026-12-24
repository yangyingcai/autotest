# -*- coding: utf-8 -*-
"""统一控制台输入: 单一读线程 + 队列。

问题背景:
  步骤级人工确认(_ask_yn)与用例级判定(_console_case_confirm)过去各自
  启动 daemon 线程调用 input() 并带超时。超时后旧线程仍阻塞在 stdin 上,
  下一次判定提交的字符会被旧线程抢走, 表现为"点了重试本条, 却没有反应"
  (等待120s后按默认通过继续下一条)。

本模块只启动一个读线程, 持续把 stdin 的行放入队列; 各提示按超时从队列
读取, 超时不会遗留任何仍在读 stdin 的线程, 避免抢答。
"""

import queue
import sys
import threading
import time

_q = queue.Queue()
_lock = threading.Lock()
_thread = None
_eof = False


def _pump():
    global _eof
    while True:
        try:
            line = sys.stdin.readline() if sys.stdin is not None else ""
        except Exception:                          # noqa: BLE001
            line = ""
        if line == "":
            _eof = True
            _q.put(None)                           # EOF 哨兵: 唤醒等待者
            return
        _q.put(line.strip().lower())


def _ensure():
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            if not _eof:
                _thread = threading.Thread(
                    target=_pump, name="console-input", daemon=True)
                _thread.start()


def drain():
    """丢弃队列中残留的过期输入(在显示新提示前调用)。"""
    while True:
        try:
            _q.get_nowait()
        except queue.Empty:
            return


def read_line(timeout_s, stop_event=None):
    """读取一行(去首尾空白并小写)。

    返回:
      str  — 读到一行(可能为空串, 表示直接回车或 stdin 已 EOF)
      None — 超时或 stop_event 被置位(由调用方检查 stop_event 决定是否中断)
    """
    global _eof
    _ensure()
    if _eof and _q.empty():
        return ""
    deadline = time.time() + max(0.0, float(timeout_s))
    while True:
        if stop_event is not None and stop_event.is_set():
            return None
        if _eof and _q.empty():
            return ""
        remain = deadline - time.time()
        if remain <= 0:
            return None
        try:
            item = _q.get(timeout=min(0.2, remain))
        except queue.Empty:
            continue
        if item is None:                           # EOF 哨兵
            _eof = True
            return ""
        return item

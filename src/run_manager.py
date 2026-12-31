# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 运行管理器 (多人共享台架)
==============================================
把原先 gui_server 里的"全局单例 STATE/LOG_LINES/子进程"收敛为 RunManager:

    · 运行归属: 谁启动的测试(owner_id/owner_label); 非归属人不能停止/判定
    · FIFO 排队: 运行中再次提交 → 排队(可取消); 上一条子进程真正退出后才启动下一条
      (防止前一条还在关闭 CAN 设备时下一条已开始发帧)
    · 日志缓冲: 单调序号 LogBuffer, 客户端用 log_next 增量拉取, 溢出时 log_reset
    · 优雅停止: 先 CTRL_BREAK/SIGTERM 让 main.py 走 finally 关闭ZLG设备, 超时才强杀
    · 服务退出: shutdown() 终止活动子进程并清空队列

RunManager 不直接读写用例/项目文件 — 提交时由调用方生成 --cases-file 或 --case 过滤。
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional

import runtime as _rt

LOG_MAX = 3000

BANNER_RE = re.compile(r"★ 用例 (\S+) (.+?) — 信号模拟已执行")
EXPECT_RE = re.compile(r"★\s+期望: (.+)")
RESULT_RE = re.compile(r"===== 结果.*|报告:.*")
#: 子进程每用例结果行: "用例 IC常显-017 结果: P" / "... 结果: F"
CASE_VERDICT_RE = re.compile(r"用例\s+(\S+)\s+结果:\s*([PF])(?![A-Za-z0-9])")


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}",
                                "/NH", "/FO", "CSV"],
                               capture_output=True, timeout=5)
            return f'"{pid}"' in r.stdout.decode("gbk", errors="replace")
        except Exception:                         # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- log buffer

class LogBuffer:
    """环形日志缓冲: 每条日志有单调递增序号(seq), 客户端记录已读到的 seq"""

    def __init__(self, maxlen: int = LOG_MAX):
        self.maxlen = maxlen
        self._lock = threading.RLock()
        self._lines: Deque[tuple] = deque(maxlen=maxlen)   # (seq, line)
        self._seq = 0                                      # 下一条日志的序号

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()

    def push(self, line: str) -> int:
        with self._lock:
            seq = self._seq
            self._seq += 1
            self._lines.append((seq, line))
            return seq

    def tail(self, n: int = 200) -> List[str]:
        with self._lock:
            return [l for _s, l in list(self._lines)[-n:]]

    def snapshot(self, after: int = 0):
        """返回 (lines, next_seq, reset):
        after: 客户端"下一条期望收到的序号"(首次=0; 之后传上次返回的 next_seq)。
        reset=True 表示客户端持有的序号已落后于缓冲区(被覆盖), 需清空重载。"""
        with self._lock:
            if not self._lines:
                return [], self._seq, False
            base = self._lines[0][0]
            try:
                after = int(after)
            except (TypeError, ValueError):
                after = 0
            if after < 0:
                after = 0
            # 首次连接(after=0)直接返回当前缓冲全部; 已读过的客户端序号落后则重置
            reset = bool(after != 0 and after < base)
            out = [line for seq, line in self._lines if seq >= after]
            return out, self._seq, reset


# ---------------------------------------------------------------- request

@dataclass
class RunRequest:
    run_id: str
    project_id: str
    owner_id: str
    owner_label: str
    mode: str = "manual"
    interface: str = "zlg"
    channel: str = "0"
    device_index: str = ""         # ZLG设备序号(0=第1台, 1=第2台; 空=用配置文件)
    bitrate: str = "500000"
    dbitrate: str = ""
    protocol: str = ""                 # can / canfd
    canfd_standard: str = ""           # iso / noniso
    brs: Optional[bool] = None         # CANFD加速(BRS)
    abit_sample: Optional[int] = None  # 仲裁域采样点 %
    dbit_sample: Optional[int] = None  # 数据域采样点 %
    case_filter: str = ""
    cases_file: str = ""
    note: str = ""
    label: str = ""
    auto_confirm: bool = False         # 自动确认: 取消"是否符合"人工验证弹窗


# ---------------------------------------------------------------- manager

class RunManager:
    def __init__(self, code_root: str = _rt.CODE_ROOT,
                 data_root: str = _rt.DEFAULT_DATA_ROOT,
                 queue_enabled: bool = True, queue_max: int = 20,
                 log_max: int = LOG_MAX):
        self.code_root = code_root
        self.data_root = os.path.abspath(data_root)
        self.queue_enabled = bool(queue_enabled)
        self.queue_max = int(queue_max or 20)
        self.lock = threading.RLock()
        self.log = LogBuffer(log_max)
        self.running = False
        self.stopping = False
        self.shutting_down = False
        self.proc: Optional[subprocess.Popen] = None
        self.proc_pipe = None
        self.cur: Optional[RunRequest] = None
        self.started_at = ""
        self.confirm_prompt = ""
        self.confirm_kind = ""
        self.result_line = ""
        self.last_report = ""
        self.last_error = ""
        self.exit_code = None
        self.last_request: Optional[RunRequest] = None
        self.project_id = ""
        # 测试子进程PID登记目录: 用于清理残留进程/释放CAN连接
        self.pid_dir = os.path.join(self.data_root, "runtime", "run_pids")
        # 运行协同回调: 子进程启动前(释放服务端CAN连接) / 运行结束空闲后(自动重连)
        self.on_before_run = None
        self.on_run_idle = None
        # ZLG设备号探测回调: (当前序号, 探测参数dict) -> 可用设备提示文本(无则空)
        # 由 GUI 服务装配(zlg_interface.alt_device_hint); 未装配(如单测)则不探测硬件
        self.zlg_alt_hint = None
        self.last_import: dict = {}
        # 每个用例最近一次运行结果: {case_id: "P" | "F"} (供模块视图卡片边框上色)
        self.case_verdicts: Dict[str, str] = {}
        self._queue: Deque[RunRequest] = deque()
        self._run_seq = 0

    # ---- helpers ----
    def new_run_id(self) -> str:
        with self.lock:
            self._run_seq += 1
            n = self._run_seq
        return f"{time.strftime('%Y%m%d_%H%M%S')}_{n:03d}"

    def clear_can_error(self) -> None:
        """CAN设备已恢复连接(服务端重连/手动连接成功) → 清除过期的通道打开失败提示"""
        with self.lock:
            le = self.last_error or ""
            if le and ("通道打开失败" in le or "CAN通道" in le) and not self.running:
                self.last_error = ""
                self.exit_code = None

    def _alt_device_hint(self, req: RunRequest) -> str:
        """CAN通道打开失败后, 探测其它ZLG设备序号是否有可用设备(供提示切换)"""
        fn = getattr(self, "zlg_alt_hint", None)
        if fn is None or not str(req.interface or "").startswith("zlg"):
            return ""
        def _int(v, default):
            try:
                return int(str(v).strip())
            except (TypeError, ValueError):
                return default
        cur = _int(req.device_index or 0, 0)
        payload = {
            "channel": _int(req.channel or 0, 0),
            "bitrate": _int(req.bitrate or 500000, 500000),
            "data_bitrate": _int(req.dbitrate or 2000000, 2000000),
            "fd": str(req.protocol or "").lower() == "canfd",
            "canfd_standard": 1 if str(req.canfd_standard or "").lower()
            in ("1", "noniso") else 0,
            "brs": bool(req.brs) if req.brs is not None else True,
            "abit_sample": req.abit_sample,
            "dbit_sample": req.dbit_sample,
        }
        try:
            return str(fn(cur, payload) or "")
        except Exception:                         # noqa: BLE001
            return ""

    def busy(self) -> bool:
        with self.lock:
            return self.running or bool(self._queue)

    def _build_cmd(self, req: RunRequest) -> List[str]:
        if getattr(sys, "frozen", False):
            # 便携版单exe: 以 --executor 启动自身作为测试执行器(launcher.py 分发)
            exe = sys.executable or os.path.join(self.code_root, "IC_AUTOTEST.exe")
            cmd = [exe, "--executor"]
        else:
            cmd = [sys.executable, "-X", "utf8",
                   os.path.join(self.code_root, "src", "main.py")]
        cmd += ["--project", req.project_id,
                "--data-dir", self.data_root,
                "--run-id", req.run_id]
        if req.cases_file:
            cmd += ["--cases-file", req.cases_file]
        elif req.case_filter:
            cmd += ["--case", req.case_filter]
        if req.interface:
            cmd += ["--interface", req.interface, "--channel", req.channel or "0"]
        if req.device_index not in (None, ""):
            cmd += ["--device-index", str(req.device_index)]
        if req.bitrate:
            cmd += ["--bitrate", str(req.bitrate)]
        if req.dbitrate:
            cmd += ["--dbitrate", str(req.dbitrate)]
        if req.protocol:
            cmd += ["--protocol", req.protocol]
        if req.canfd_standard:
            cmd += ["--canfd-standard", req.canfd_standard]
        if req.brs is not None:
            cmd += ["--brs"] if req.brs else ["--no-brs"]
        if req.abit_sample is not None:
            cmd += ["--abit-sample", str(req.abit_sample)]
        if req.dbit_sample is not None:
            cmd += ["--dbit-sample", str(req.dbit_sample)]
        if req.mode == "manual":
            cmd += ["--manual", "--case-confirm"]
        elif req.mode == "ocr":
            cmd += ["--ui", "ocr"]
        if getattr(req, "auto_confirm", False):
            cmd += ["--auto-confirm"]
        return cmd

    def _spawn(self, req: RunRequest) -> subprocess.Popen:
        cmd = self._build_cmd(req)
        self.log.push(f"$ {' '.join(cmd)}")
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP
            if getattr(sys, "frozen", False):
                # 打包版GUI无控制台: 子进程不弹黑窗
                flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE, cwd=self.code_root,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            creationflags=flags)

    # ---- submit ----
    def submit(self, req: RunRequest) -> dict:
        with self.lock:
            if self.shutting_down:
                return {"status": "error", "ok": False, "code": "SHUTTING_DOWN",
                        "error": "服务正在关闭"}
            if self.running:
                if not self.queue_enabled:
                    return {"status": "busy", "ok": False, "code": "BUSY",
                            "owner": self.cur.owner_id if self.cur else "",
                            "owner_label": self.cur.owner_label if self.cur else "",
                            "error": f"当前由 {self.cur.owner_label if self.cur else '他人'} 运行中"}
                if len(self._queue) >= self.queue_max:
                    return {"status": "busy", "ok": False, "code": "QUEUE_FULL",
                            "owner": self.cur.owner_id if self.cur else "",
                            "owner_label": self.cur.owner_label if self.cur else "",
                            "error": f"运行中且排队已满({self.queue_max})"}
                self._queue.append(req)
                pos = len(self._queue)
                self.log.push(f"(已排队第 {pos} 位: {req.owner_label} "
                              f"{req.label or req.mode} — 等待当前测试结束)")
                return {"status": "queued", "ok": True, "run_id": req.run_id,
                        "position": pos,
                        "owner": self.cur.owner_id if self.cur else "",
                        "owner_label": self.cur.owner_label if self.cur else ""}
            return self._start_locked(req)

    def _start_locked(self, req: RunRequest) -> dict:
        """持锁调用: 启动 req 子进程并进入运行状态"""
        if req.note:
            self.log.push(req.note)
        self.running = True
        self.stopping = False
        self.cur = req
        self.last_request = req                     # 供"重试上次运行"复用
        self.project_id = req.project_id
        self.started_at = time.strftime("%H:%M:%S")
        self.result_line = ""
        self.last_report = ""
        self.last_error = ""
        self.exit_code = None
        self.confirm_prompt = ""
        self.confirm_kind = ""
        # 启动前先清理残留测试进程/占用标记(为本次运行释放CAN连接接口)
        try:
            self._cleanup_orphans()
        except Exception:                         # noqa: BLE001
            pass
        if self.on_before_run:
            try:
                self.on_before_run()              # 释放服务端持有的CAN连接(交给测试进程)
            except Exception:                     # noqa: BLE001
                pass
        try:
            proc = self._spawn(req)
        except Exception as e:                    # noqa: BLE001
            self.log.push(f"启动失败: {e}")
            self.running = False
            self.cur = None
            return {"status": "error", "ok": False, "code": "SPAWN_FAILED",
                    "error": str(e)}
        self.proc = proc
        self.proc_pipe = proc.stdin
        self._register_pid(proc.pid, req.run_id)
        th = threading.Thread(target=self._run_thread, args=(req, proc),
                              daemon=True, name=f"run-{req.run_id}")
        th.start()
        return {"status": "started", "ok": True, "run_id": req.run_id,
                "owner": req.owner_id, "owner_label": req.owner_label}

    # ---- 子进程PID登记 / 残留清理(释放CAN连接接口) ----
    def _pid_file(self, pid: int) -> str:
        return os.path.join(self.pid_dir, f"{pid}.pid")

    def _register_pid(self, pid: int, run_id: str = "") -> None:
        if not pid or pid <= 0:
            return
        try:
            os.makedirs(self.pid_dir, exist_ok=True)
            with open(self._pid_file(pid), "w") as f:
                f.write(f"{pid} {run_id} {time.time():.0f}")
        except OSError:
            pass

    def _unregister_pid(self, pid: int) -> None:
        try:
            os.remove(self._pid_file(pid))
        except OSError:
            pass

    def _cleanup_orphans(self) -> list:
        """清理本数据目录残留的测试子进程(上次GUI异常退出等)并清除失效的
        ZLG占用标记 → 释放CAN连接接口。返回被终止的PID列表。"""
        killed = []
        try:
            names = os.listdir(self.pid_dir)
        except OSError:
            names = []
        for fn in names:
            if not fn.endswith(".pid"):
                continue
            p = os.path.join(self.pid_dir, fn)
            try:
                pid = int(fn[:-4])
            except ValueError:
                pid = 0
            if pid and pid != os.getpid() and \
                    (self.proc is None or pid != self.proc.pid) and _pid_alive(pid):
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                       capture_output=True, timeout=8)
                    else:
                        os.kill(pid, 9)
                    killed.append(pid)
                    self.log.push(f"(已终止残留测试进程 PID {pid}, 释放CAN连接)")
                except Exception:                 # noqa: BLE001
                    pass
            try:
                os.remove(p)
            except OSError:
                pass
        try:
            import zlg_interface
            zlg_interface.release_stale_owner()
        except Exception:                         # noqa: BLE001
            pass
        return killed

    def cleanup_orphans(self) -> list:
        """服务启动时调用: 清理上次异常退出残留的测试进程/占用标记"""
        with self.lock:
            return self._cleanup_orphans()

    # ---- run thread ----
    def _run_thread(self, req: RunRequest, proc: subprocess.Popen) -> None:
        """包装 _run_once: 测试子进程因"服务端仍持有CAN连接"导致通道打开失败时,
        自动释放连接并重跑(静默, 对用户表现为运行成功)"""
        with self.lock:
            self._conn_handover_retry = 0
        self._run_once(req, proc,
                       auto_retry_left=len(self.CAN_AUTO_RETRY_DELAYS))

    #: 子进程因CAN通道打开失败(rc=2)退出后的重跑间隔(秒)。
    #  真机实测: ZLG StartCAN 失败后本进程内重试无效, 且设备固件坏状态需
    #  约1~2分钟自愈 —— 必须换全新进程并等过自愈窗口, 故用逐步拉长的退避。
    CAN_AUTO_RETRY_DELAYS = (2.0, 6.0, 12.0, 20.0, 30.0, 30.0)

    def _run_once(self, req: RunRequest, proc: subprocess.Popen,
                  auto_retry_left: int = 0) -> None:
        pending_expects: list = []
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip()
                self.log.push(line)
                sline = line.strip()
                # 关键错误/重试信息摘要(供页面横幅提示, 不要求用户盯日志)
                if ("通道打开失败" in line or sline.startswith("RuntimeError:")
                        or sline.startswith("启动失败:")
                        or "Traceback (most recent call last)" in line):
                    with self.lock:
                        self.last_error = sline[:300]
                elif ("ZLG通道已启动" in line or "CAN总线已打开" in line) \
                        and "通道打开失败" in self.last_error:
                    with self.lock:
                        self.last_error = ""
                if "符合=y" in line:
                    prompt, expect = "", ""
                    tail = self.log.tail(120)[:-1]
                    for i in range(len(tail) - 1, -1, -1):
                        if "【人工确认】" in tail[i]:
                            prompt = tail[i].split("【人工确认】", 1)[1].strip()
                            # 紧跟的"期望结果:"行并入弹窗提示
                            for j in range(i + 1, min(i + 4, len(tail))):
                                s = tail[j].strip()
                                if s.startswith("期望结果:"):
                                    expect = s.split("期望结果:", 1)[1].strip()
                                    break
                            break
                    full = prompt or "请判定"
                    if expect and expect not in full:
                        full = f"{full}  |  期望结果: {expect}"
                    with self.lock:
                        self.confirm_prompt = full
                        self.confirm_kind = "step"
                    self.log.push("\n=== 【人工确认】" + full
                                  + " → 请在页面上点击判定 ===")
                if "配置字判定: y=" in line:
                    tail = self.log.tail(120)[:-1]
                    lines = []
                    for l in reversed(tail):
                        if "★ 配置字:" in l:
                            lines.append(l.split("★ 配置字:", 1)[1].strip())
                        elif lines:
                            t = l.strip()
                            if t and not (set(t) <= {"★"}):
                                break
                    prompt = "\n".join(reversed(lines)) or "前提涉及配置字, 请选择是否下发配置字"
                    with self.lock:
                        self.confirm_prompt = prompt
                        self.confirm_kind = "uds"
                    self.log.push("\n=== 【配置字下发】请在页面上选择: "
                                  "✓下发配置字并继续 / →跳过不下发 / ■停止测试 ===")
                if BANNER_RE.search(line):
                    pending_expects = []
                m_exp = EXPECT_RE.search(line)
                if m_exp:
                    pending_expects.append(m_exp.group(1))
                if "判定: p=通过" in line:
                    cid, cname = "", ""
                    for l in reversed(self.log.tail(120)[:-1]):
                        m2 = BANNER_RE.search(l)
                        if m2:
                            cid, cname = m2.group(1), m2.group(2)
                            break
                    with self.lock:
                        self.confirm_prompt = (
                            f"用例 {cid} {cname} — 信号模拟已执行, 请观察实机仪表屏。"
                            + " | ".join(f"期望: {e}" for e in pending_expects[:4]))
                        self.confirm_kind = "case"
                    self.log.push("\n=== 【用例级确认】等待判定: 通过/重试/停止 ===")
                m_ver = CASE_VERDICT_RE.search(line)
                if m_ver:
                    with self.lock:
                        self.case_verdicts[m_ver.group(1)] = m_ver.group(2)
                stripped = line.strip()
                if RESULT_RE.match(stripped):
                    with self.lock:
                        if stripped.startswith("====="):
                            self.result_line = stripped
                            self.last_error = ""
                        else:
                            self.last_report = stripped.replace("报告: ", "").strip()
        except Exception as e:                    # noqa: BLE001
            self.log.push(f"(读取子进程输出异常: {e})")
        try:
            proc.wait()
        except Exception:                         # noqa: BLE001
            pass
        rc = proc.returncode
        self.log.push(f"(进程结束, 退出码 {rc})")
        self._unregister_pid(proc.pid)
        # 自动重跑: 子进程因CAN通道打开失败(rc=2)退出时, 释放服务端连接/清理占用,
        # 等待设备交接后【换全新进程】重跑。ZLG 实测 StartCAN 失败后本进程内
        # DLL 状态已被污染(原地重试无效), 设备固件还需约1~2分钟自愈, 因此
        # 用逐步拉长的退避(总和≈100秒)覆盖自愈窗口。
        if (rc == 2 and auto_retry_left > 0
                and not self.shutting_down and not self.stopping):
            # 先探测其它设备序号: 若当前所选设备故障而另一台空闲设备可用,
            # 不再盲目反复重连(用户看到"一直重连"), 直接停下来提示切换设备号
            alt = self._alt_device_hint(req)
            if alt:
                self.log.push("(当前所选ZLG设备打开失败, 检测到其它可用设备 → "
                              "停止自动重连, 请在运行配置切换ZLG设备号后重新运行)")
                self.log.push(f"(提示) {alt}")
                with self.lock:
                    self.last_error = alt[:400]
            else:
                self.log.push(f"(CAN通道打开失败, 自动释放设备并重跑本次测试, 剩余重试 {auto_retry_left} 次)")
                retried = False
                delays = self.CAN_AUTO_RETRY_DELAYS[-auto_retry_left:]
                for attempt, delay in enumerate(delays):
                    try:
                        if self.on_before_run:
                            self.on_before_run()      # 释放服务端持有的CAN连接
                        self._cleanup_orphans()       # 清理残留占用
                    except Exception:                 # noqa: BLE001
                        pass
                    # 可被"停止"打断的分片等待(避免睡死 30s 无法停)
                    end = time.time() + delay
                    while time.time() < end and not self.stopping \
                            and not self.shutting_down:
                        time.sleep(0.2)
                    if self.stopping or self.shutting_down:
                        break
                    try:
                        nproc = self._spawn(req)      # 全新子进程(摆脱进程内坏状态)
                    except Exception as e:            # noqa: BLE001
                        self.log.push(f"重跑启动失败: {e}")
                        continue
                    with self.lock:
                        if self.proc is proc:
                            self.proc = nproc
                            self.proc_pipe = nproc.stdin
                            self._register_pid(nproc.pid, req.run_id)
                    self._run_once(req, nproc, auto_retry_left - attempt - 1)
                    retried = True
                    break
                if retried:
                    return
        with self.lock:
            self.exit_code = rc
            # 用户主动停止/shutting_down 时子进程可能以 1 退出(如已有失败用例),
            # 属正常收尾, 不报"测试进程异常退出"; 仅非预期退出才提示错误。
            if rc != 0 and not self.result_line and not self.stopping \
                    and not self.shutting_down:
                if not self.last_error:
                    self.last_error = f"测试进程异常退出(退出码 {rc})"
                else:
                    self.last_error = (self.last_error[:240]
                                       + f" | 退出码 {rc}")
            if self.proc is proc:                 # 防止旧线程清掉新运行状态
                self.running = False
                self.stopping = False
                self.confirm_prompt = ""
                self.confirm_kind = ""
                self.proc = None
                self.proc_pipe = None
                self.cur = None
                # 派发队列下一条(子进程已真正退出, CAN设备已释放)
                while self._queue and not self.shutting_down:
                    nxt = self._queue.popleft()
                    res = self._start_locked(nxt)
                    if res.get("ok"):
                        self.log.push(f"(队列接续启动: {nxt.owner_label} "
                                      f"{nxt.label or nxt.mode})")
                        break
            idle_now = not self.running and not self._queue
        if idle_now and self.on_run_idle:
            try:
                self.on_run_idle()                # 运行结束空闲: 若之前已连接则自动重连CAN
            except Exception:                     # noqa: BLE001
                pass

    # ---- stop / answer / cancel ----
    def _is_owner(self, client_id: str, admin: bool = False) -> bool:
        if admin:
            return True
        return bool(self.cur and client_id and client_id == self.cur.owner_id)

    def stop(self, client_id: str, admin: bool = False) -> dict:
        with self.lock:
            if not self.running or self.proc is None:
                # 空闲状态点"停止": 视为断开CAN连接/释放接口
                # (清理残留测试进程与失效占用标记, 保证下次"运行"能重新打开设备)
                killed = self._cleanup_orphans()
                if killed:
                    msg = f"已断开CAN连接并释放接口(终止残留测试进程 {len(killed)} 个)"
                else:
                    msg = "已断开CAN连接并释放接口"
                return {"ok": True, "released": True, "killed": killed,
                        "message": msg}
            if not self._is_owner(client_id, admin):
                return {"ok": False, "code": "NOT_OWNER",
                        "error": f"当前测试由 {self.cur.owner_label} 运行中, 只有发起人可以停止",
                        "owner": self.cur.owner_id, "owner_label": self.cur.owner_label}
            if self.stopping:
                return {"ok": True, "stopping": True}
            self.stopping = True
            proc = self.proc
            self.log.push(f"(收到停止请求: {self.cur.owner_label}"
                          + ("[管理员]" if admin else "")
                          + " — 停止后断开CAN连接并释放接口)")
        threading.Thread(target=self._stop_thread, args=(proc,),
                         daemon=True, name="run-stop").start()
        return {"ok": True, "stopping": True}

    def _stop_thread(self, proc: subprocess.Popen) -> None:
        if os.name == "nt":
            try:
                os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
            except Exception:                     # noqa: BLE001
                pass
        else:
            try:
                proc.terminate()
            except Exception:                     # noqa: BLE001
                pass
        try:
            proc.wait(timeout=8)
            return
        except Exception:                         # noqa: BLE001
            pass
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:                         # noqa: BLE001
            pass

    def answer(self, client_id: str, ans: str, admin: bool = False) -> dict:
        with self.lock:
            if not self.running or self.proc_pipe is None:
                return {"ok": False, "code": "NOT_RUNNING", "error": "当前没有运行中的测试"}
            if not self.confirm_prompt and not self.confirm_kind:
                return {"ok": False, "code": "NO_CONFIRM", "error": "当前没有等待中的判定"}
            if not self._is_owner(client_id, admin):
                return {"ok": False, "code": "NOT_OWNER",
                        "error": f"当前测试由 {self.cur.owner_label} 运行中, 只有发起人可以判定",
                        "owner": self.cur.owner_id, "owner_label": self.cur.owner_label}
            pipe = self.proc_pipe
            kind = self.confirm_kind
            self.confirm_prompt = ""
            self.confirm_kind = ""
        try:
            pipe.write((ans + "\n").encode())
            pipe.flush()
            if kind == "case":
                self.log.push(f"(用例级判定已提交: {ans})")
            elif kind == "uds":
                self.log.push(f"(配置字下发选择已提交: {ans})")
            else:
                self.log.push(f"(已提交判定: {ans})")
        except Exception as e:                    # noqa: BLE001
            self.log.push(f"(判定提交失败: {e})")
            return {"ok": False, "code": "PIPE_ERROR", "error": str(e)}
        return {"ok": True}

    def retry_last(self, client_id: str, client_label: str) -> dict:
        """重试上次运行(参数不变, 新的run_id/归属人)"""
        with self.lock:
            last = self.last_request
            if last is None:
                return {"ok": False, "code": "NO_LAST",
                        "error": "没有可重试的上次运行"}
            req = RunRequest(
                run_id=self.new_run_id(), project_id=last.project_id,
                owner_id=client_id, owner_label=client_label,
                mode=last.mode, interface=last.interface, channel=last.channel,
                device_index=last.device_index,
                bitrate=last.bitrate, dbitrate=last.dbitrate,
                protocol=last.protocol, canfd_standard=last.canfd_standard,
                brs=last.brs, abit_sample=last.abit_sample,
                dbit_sample=last.dbit_sample,
                case_filter=last.case_filter, cases_file=last.cases_file,
                auto_confirm=getattr(last, "auto_confirm", False),
                note=f"重试上次运行: {last.label or last.mode}",
                label=last.label or last.mode)
        return self.submit(req)

    def cancel_queued(self, client_id: str, req_id: str = "",
                      admin: bool = False) -> dict:
        with self.lock:
            for i, r in enumerate(list(self._queue)):
                if (req_id and r.run_id == req_id) or \
                        (not req_id and (admin or r.owner_id == client_id)):
                    if admin or r.owner_id == client_id:
                        del self._queue[i]
                        self.log.push(f"(已取消排队: {r.owner_label} "
                                      f"{r.label or r.mode})")
                        return {"ok": True, "run_id": r.run_id}
            return {"ok": False, "code": "NOT_FOUND", "error": "未找到可取消的排队请求"}

    # ---- snapshot ----
    def snapshot(self, client_id: str = "", off: int = 0) -> dict:
        lines, next_seq, reset = self.log.snapshot(off)
        with self.lock:
            cur = self.cur
            queue = [{"run_id": r.run_id, "owner_id": r.owner_id,
                      "owner_label": r.owner_label,
                      "mine": r.owner_id == client_id,
                      "label": r.label or r.mode}
                     for r in self._queue]
            body = {
                "running": self.running,
                "stopping": self.stopping,
                "run_id": cur.run_id if cur else "",
                "owner": cur.owner_id if cur else "",
                "owner_label": cur.owner_label if cur else "",
                "is_owner": bool(cur and client_id and cur.owner_id == client_id),
                "project_id": self.project_id,
                "confirm_prompt": self.confirm_prompt,
                "confirm_kind": self.confirm_kind,
                "result_line": self.result_line,
                "last_error": self.last_error,
                "retrying": bool(self.running and self.last_error
                                 and "通道打开失败" in self.last_error),
                "can_retry": bool(self.last_request is not None
                                  and not self.running and not self._queue),
                "exit_code": self.exit_code,
                "started_at": self.started_at,
                "last_report": self.last_report,
                "case_verdicts": dict(self.case_verdicts),
                "last_import": self.last_import,
                "queue": queue,
                "log_new": lines,
                "log_next": next_seq,
                "log_reset": reset,
            }
        return body

    # ---- shutdown ----
    def shutdown(self) -> None:
        with self.lock:
            self.shutting_down = True
            self._queue.clear()
            proc = self.proc
        if proc is not None:
            try:
                if os.name == "nt":
                    os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
                else:
                    proc.terminate()
                proc.wait(timeout=5)
            except Exception:                     # noqa: BLE001
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:                 # noqa: BLE001
                    pass
            self._unregister_pid(proc.pid)
        try:
            self._cleanup_orphans()
        except Exception:                         # noqa: BLE001
            pass

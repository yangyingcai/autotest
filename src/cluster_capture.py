# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - cluster(仪表Linux)内部抓屏采集源
================================================================
链路: 测试机 → adb(USB) → Android实例 → nc/telnet → 仪表Linux(cluster)
      抓帧路径: cluster上 dd /dev/fb0 → NFS(/run/nfs/share↔Android /share)
      → adb pull → 测试机PIL解码(XRGB8888→RGB)

前置条件(2026-09-08真机已验证):
  · adb连接X9HP域控(usb), adb root可用
  · cluster(172.20.2.36) telnet 23端口开放, root/空密码
  · cluster已挂载Android NFS: /run/nfs/share ← Android:/share
  · cluster上已推送抓帧脚本 /share/cluster_grab.sh (本模块自动部署)

⚠️ 重要现状(务必阅读):
  当前X9HP的仪表HMI是Kanzi引擎, 画面走GPU scanout(DRM plane),
  legacy /dev/fb0 读出为全黑——本采集源链路已打通但画面黑屏。
  待以下任一条件成立后自动生效:
  ① BSP开放fbdev镜像(内核参数video=...:mirror或BSP更新)
  ② HMI改为fbdev渲染
  ③ 改用DD后/dev/fb0指向scanout
  正式测试用HDMI采集卡(capture.source=camera), 本模块作为
  已验证的软件通道+后续演进的保留路径。

用法(集成于 ui_capture.ScreenCapture):
    capture:
      source: cluster
      cluster:
        ip: 172.20.2.36
        fb: /dev/fb0
        width: 1920
        height: 720
        poll_s: 0.3        # 触发式抓帧最小间隔
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from typing import List, Optional, Tuple

log = logging.getLogger("ic_popup.cluster")

# cluster上执行的抓帧脚本(部署到NFS, cluster从/run/nfs/share执行)
GRAB_SH = """#!/bin/sh
# cluster frame grab: dd fb0 -> NFS (deployed by cluster_capture.py)
OUT=/run/nfs/share/_cluster_frame.raw
dd if={fb} of=$OUT bs=1M count=6 2>/dev/null
sync
echo GRABBED $(stat -c %s $OUT 2>/dev/null || echo 0)
"""


class ClusterSession:
    """telnet会话(经Android侧nc中继), 复用MiniTelnet协议状态机"""

    def __init__(self, ip: str, user: str = "root", password: str = ""):
        self.ip = ip
        self.user = user
        self.password = password
        self.p: Optional[subprocess.Popen] = None
        self.out = b""
        self._lock = threading.Lock()
        self._t0 = 0.0

    # ------------------------------------------------------------ lifecycle

    def connect(self) -> None:
        if self.p is not None:
            return
        self.p = subprocess.Popen(
            ['adb', 'shell', f'nc {self.ip} 23'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT)
        self.out = b""
        threading.Thread(target=self._reader, daemon=True).start()
        # 登录时序对齐实测: banner(1.5s) → user(2s) → password(3s)
        time.sleep(3)
        self._send(self.user)
        time.sleep(2)
        self._send(self.password)            # 空密码也发回车
        time.sleep(3)
        t = self.text()
        if 'incorrect' in t[-300:]:
            raise RuntimeError("cluster telnet 登录失败(密码错?)")
        if '# ' not in t[-300:] and '~#' not in t:
            log.warning("登录提示符未确认, 继续尝试: %r", t[-120:])
        log.info("cluster telnet会话已建立: %s", self.ip)

    def close(self) -> None:
        if self.p is not None:
            try:
                self._send("exit")
            except Exception:                       # noqa: BLE001
                pass
            try:
                self.p.kill()
            except Exception:                       # noqa: BLE001
                pass
            self.p = None

    # ------------------------------------------------------------ io

    def _reader(self) -> None:
        while True:
            d = self.p.stdout.read(1)
            if not d:
                break
            with self._lock:
                self.out += d
            self._negotiate()

    def _negotiate(self) -> None:
        """telnet IAC协商: DO→WILL/WONT, WILL→DO (完整状态机见telnet_probe)"""
        with self._lock:
            data = self.out
        resp = b''
        i = 0
        while i < len(data):
            if data[i:i+1] == b'\xff' and i+2 < len(data):
                cmd, opt = data[i+1], data[i+2]
                if cmd == 0xFD:                      # DO
                    if opt == 0x18:
                        resp += b'\xff\xfb\x18\xff\xfa\x18\x00vt100\xff\xf0'
                    elif opt == 0x1F:
                        resp += b'\xff\xfb\x1f\xff\xfa\x1f\x00\x50\x00\x18\xff\xf0'
                    else:
                        resp += b'\xff\xfc' + bytes([opt])
                    i += 3
                    continue
                if cmd == 0xFB:                      # WILL
                    resp += b'\xff\xfe' + bytes([opt])
                    i += 3
                    continue
            i += 1
        if resp:
            try:
                self.p.stdin.write(resp)
                self.p.stdin.flush()
            except Exception:                       # noqa: BLE001
                pass

    def _send(self, s: str, raw: bool = False) -> None:
        data = s.encode() + (b'' if raw else b'\r\n')
        self.p.stdin.write(data if raw else data)
        self.p.stdin.flush()

    def cmd(self, s: str, wait: float = 2.0) -> str:
        """执行命令并等待, 返回新增输出文本"""
        with self._lock:
            mark = len(self.out)
        self._send(s)
        time.sleep(wait)
        with self._lock:
            new = self.out[mark:]
        return re.sub(rb'\xff[\xfa-\xfe].{0,20}', b'', new).decode(errors='replace')

    def text(self) -> str:
        with self._lock:
            clean = re.sub(rb'\xff[\xfa-\xfe].{0,20}', b'', self.out)
        return clean.decode(errors='replace')


class ClusterCapture:
    """cluster内部抓屏采集器 — 与ScreenCapture同接口(grab/grab_gray)"""

    POLL_S = 0.3

    @staticmethod
    def _reports_dir() -> str:
        """报告/缓存目录统一在项目目录下: projects/<id>/reports/"""
        try:
            import project_profile as pp
            return pp.load_project().reports_dir
        except Exception:                         # noqa: BLE001
            return os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "projects", "xcmg_e20", "reports")

    def __init__(self, cfg: dict):
        cc = cfg.get("ui_check", {}).get("capture", {})
        cl = cc.get("cluster", {})
        self.ip = str(cl.get("ip", "172.20.2.36"))
        self.fb = str(cl.get("fb", "/dev/fb0"))
        self.width = int(cl.get("width", 1920))
        self.height = int(cl.get("height", 720))
        self.user = str(cl.get("user", "root"))
        self.password = str(cl.get("password", ""))
        self._sess: Optional[ClusterSession] = None
        self._frame_no = 0
        self._last_grab = 0.0
        self._deployed = False
        self._lock = threading.Lock()
        self._cache_path = os.path.join(self._reports_dir(),
                                        "_cluster_frame.raw")

    # ------------------------------------------------------------ lifecycle

    def open(self) -> None:
        if self._sess is not None:
            return
        self._sess = ClusterSession(self.ip, self.user, self.password)
        self._sess.connect()
        self._deploy_grab_script()
        os.makedirs(os.path.dirname(self._cache_path), exist_ok=True)

    def close(self) -> None:
        if self._sess is not None:
            self._sess.close()
            self._sess = None

    def _deploy_grab_script(self) -> None:
        """部署抓帧脚本到Android的/share(NFS→cluster的/run/nfs/share)"""
        sh = GRAB_SH.format(fb=self.fb)
        # adb push需要本地文件（缓存路径含中文目录名, 部署到ASCII临时路径）
        import tempfile
        local = os.path.join(tempfile.gettempdir(), "cluster_grab.sh")
        with open(local, "w", encoding="ascii", newline="\n") as f:
            f.write(sh)
        r = subprocess.run(["adb", "push", local.replace("/", os.sep), "/share/cluster_grab.sh"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise RuntimeError(f"部署cluster_grab.sh失败: {r.stderr}")
        self._sess.cmd("chmod +x /run/nfs/share/cluster_grab.sh")
        self._deployed = True
        log.info("cluster抓帧脚本已部署(经NFS)")

    # ------------------------------------------------------------ grab

    def grab(self):
        """抓一帧 → PIL.Image(RGB); 失败返回None"""
        if not self._grab_raw():
            return None
        return self._decode_raw()

    def grab_gray(self):
        img = self.grab()
        if img is None:
            return None
        import numpy as np
        return np.array(img.convert("L"))

    def _grab_raw(self) -> bool:
        """触发cluster抓帧 + adb pull回测试机 → bool"""
        now = time.time()
        if now - self._last_grab < self.POLL_S:
            time.sleep(self.POLL_S - (now - self._last_grab))
        self._last_grab = time.time()
        out = self._sess.cmd("sh /run/nfs/share/cluster_grab.sh", wait=3.0)
        if "GRABBED" not in out:
            log.warning("cluster抓帧无确认: %s", out.strip()[-80:])
            return False
        expect = self.width * self.height * 4
        m = re.search(r"GRABBED (\d+)", out)
        if m and int(m.group(1)) < expect:
            log.warning("帧尺寸不足: %s < %d", m.group(1), expect)
        # adb对中文路径支持不稳: pull到ASCII临时路径再复制
        import shutil
        import tempfile
        tmp = os.path.join(tempfile.gettempdir(), "_cluster_frame.raw")
        r = subprocess.run(["adb", "pull", "/share/_cluster_frame.raw", tmp],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0 or not os.path.isfile(tmp):
            log.warning("adb pull帧失败: %s", r.stderr.strip()[:80])
            return False
        shutil.copyfile(tmp, self._cache_path)
        self._frame_no += 1
        return True

    def _decode_raw(self):
        """XRGB8888(LE) raw → PIL RGB"""
        import numpy as np
        from PIL import Image
        w, h = self.width, self.height
        expect = w * h * 4
        raw = open(self._cache_path, "rb").read(expect)
        if len(raw) < expect:
            return None
        a = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)
        return Image.fromarray(a[:, :, [2, 1, 0]])       # BGRX→RGB

    # ------------------------------------------------------------ misc

    @property
    def desc(self) -> str:
        return f"cluster {self.ip}:{self.fb} {self.width}x{self.height} frames={self._frame_no}"

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

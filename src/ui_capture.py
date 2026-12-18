# -*- coding: utf-8 -*-
"""
徐工座舱IC报警弹窗自动化测试 - 真机画面采集层
=============================================
为真机弹窗检测（ocr / template 模式）提供统一的画面源抽象:

  screen  - mss 抓取本机屏幕区域
            适用: 仪表画面经采集卡副屏输出到本机 / 远程桌面被测机
  camera  - OpenCV VideoCapture（HDMI采集卡/UVC相机）
            适用: 仪表HDMI输出 → HDMI采集卡 → USB接入测试机
            采集卡在本机枚举为一个摄像头, camera_index 指定
  cluster - 仪表Linux实例内部抓屏（telnet+fb0+NFS回传, 见cluster_capture.py）
            适用: X9HP仪表cluster核; ⚠️当前fb0为GPU scanout旁路(黑),
            链路已通, 待BSP开放fbdev镜像后生效——正式测试用camera
  image   - 静态图片回放
            适用: 离线调试/回归 —— 用一张真实仪表截图驱动检测器,
                  无硬件也能验证 真机检测代码路径

统一输出 PIL RGB Image（grab）/ 灰度ndarray（grab_gray）。
线程安全: 检测线程与runner取证线程并发调用时内部加锁。

依赖（按 source 懒加载）:
  screen → pip install mss
  camera → pip install opencv-python
  image  → pip install pillow
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

log = logging.getLogger("ic_popup.capture")


class ScreenCapture:
    """真机画面采集器（screen / camera / image 三种源）"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        cap = cfg.get("ui_check", {}).get("capture", {})
        self.source: str = str(cap.get("source", "screen"))
        self.roi = {                       # 屏幕源: 抓取区域(像素)
            "left": int(cap.get("left", 0)),
            "top": int(cap.get("top", 0)),
            "width": int(cap.get("width", 1920)),
            "height": int(cap.get("height", 1080)),
        }
        self.monitor: int = int(cap.get("monitor", 1))     # mss 显示器编号(1=主屏)
        self.camera_index: int = int(cap.get("camera_index", 0))
        self.image_path: str = str(cap.get("image_path", ""))
        self._lock = threading.Lock()
        self._vcap = None                  # cv2.VideoCapture (camera源)
        self._cluster = None               # ClusterCapture (cluster源)
        self._opened = False

    # ------------------------------------------------------------ lifecycle

    def open(self) -> None:
        with self._lock:
            if self._opened:
                return
            if self.source == "cluster":
                from cluster_capture import ClusterCapture
                self._cluster = ClusterCapture(self.cfg)
                self._cluster.open()
                log.info("采集源已打开: %s", self._cluster.desc)
            elif self.source == "camera":
                cv2 = _require_cv2()
                self._vcap = cv2.VideoCapture(self.camera_index)
                if not self._vcap.isOpened():
                    raise RuntimeError(
                        f"采集卡/相机打开失败: index={self.camera_index} "
                        f"(检查HDMI采集卡USB连接/索引, 可用 --camera-index 1 试)")
                log.info("采集源已打开: camera index=%d", self.camera_index)
            elif self.source == "image":
                if not self.image_path:
                    raise RuntimeError("capture.source=image 需配置 capture.image_path")
                _require_pil()
                log.info("采集源已打开: image %s", self.image_path)
            else:                           # screen
                _require_mss()
                log.info("采集源已打开: screen roi=%s monitor=%d", self.roi, self.monitor)
            self._opened = True

    def close(self) -> None:
        with self._lock:
            if self._cluster is not None:
                try:
                    self._cluster.close()
                except Exception:           # noqa: BLE001
                    pass
                self._cluster = None
            if self._vcap is not None:
                try:
                    self._vcap.release()
                except Exception:           # noqa: BLE001
                    pass
                self._vcap = None
            self._opened = False

    # ------------------------------------------------------------ grab

    def grab(self):
        """抓取一帧 → PIL.Image(RGB)；失败返回 None（不抛异常, 由调用方容错）"""
        if not self._opened:
            try:
                self.open()
            except Exception as e:          # noqa: BLE001
                log.error("采集源打开失败: %s", e)
                return None
        try:
            with self._lock:
                return self._grab_locked()
        except Exception as e:              # noqa: BLE001
            log.warning("抓帧失败(%s): %s", self.source, e)
            return None

    def _grab_locked(self):
        if self.source == "cluster":
            return self._cluster.grab()
        if self.source == "screen":
            import mss
            import numpy as np
            from PIL import Image
            with mss.mss() as sct:
                mon = sct.monitors[min(self.monitor, len(sct.monitors) - 1)]
                region = {"left": mon["left"] + self.roi["left"],
                          "top": mon["top"] + self.roi["top"],
                          "width": min(self.roi["width"], mon["width"] - self.roi["left"]),
                          "height": min(self.roi["height"], mon["height"] - self.roi["top"])}
                raw = sct.grab(region)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        if self.source == "camera":
            import numpy as np
            from PIL import Image
            ok, frame = self._vcap.read()
            if not ok or frame is None:
                return None
            return Image.fromarray(frame[:, :, ::-1])       # BGR→RGB
        # image 源: 每次读文件（小图开销可接受, 且支持运行中替换图片做调试）
        from PIL import Image
        return Image.open(self.image_path).convert("RGB")

    def grab_gray(self):
        """抓取一帧 → 灰度ndarray（模板匹配用）；失败返回 None"""
        img = self.grab()
        if img is None:
            return None
        import numpy as np
        return np.array(img.convert("L"))

    # ------------------------------------------------------------ misc

    @property
    def desc(self) -> str:
        if self.source == "cluster":
            return self._cluster.desc if self._cluster else "cluster(未打开)"
        if self.source == "screen":
            return f"screen roi={self.roi}"
        if self.source == "camera":
            return f"camera index={self.camera_index}"
        return f"image {self.image_path}"

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()


# ---------------------------------------------------------------- lazy deps

def _require_mss():
    try:
        import mss          # noqa: F401
    except ImportError as e:
        raise RuntimeError("screen采集需要: pip install mss") from e


def _require_cv2():
    try:
        import cv2
        return cv2
    except ImportError as e:
        raise RuntimeError("camera采集需要: pip install opencv-python") from e


def _require_pil():
    try:
        import PIL          # noqa: F401
    except ImportError as e:
        raise RuntimeError("需要: pip install pillow") from e

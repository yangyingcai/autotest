#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cluster侧DRM帧抓取脚本（在仪表Linux实例上运行, python3.5精简版兼容）
====================================================================
兼容性: 无fcntl/mmap模块 → 用ctypes调libc (ioctl/mmap/read)。
原理: weston将仪表画面合成到scanout GEM buffer(DRM fb对象, fbdev路径为黑)。
      DRM_IOCTL_MODE_GETFB(fb_id) → GEM handle(跨进程有效)
      → DRM_IOCTL_MODE_MAP_DUMB → offset → libc mmap读像素。
输出: 原始XRGB帧(或行裁剪)写NFS共享目录, 测试机端转RGB。
性能: ctypes逐行读+bytes转换, 720行@1920 — 实测见输出耗时。

用法: python3 drm_grab.py [输出路径] [--ppm]
       默认写raw(1920*4字节/行, BGRX顺序), --ppm写PPM图片(便于人工查看)
"""
import ctypes
import ctypes.util
import os
import struct
import sys
import time

CARD = "/dev/dri/card0"
DRI_STATE = "/sys/kernel/debug/dri/0/state"

libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
libc.ioctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p]
libc.ioctl.restype = ctypes.c_int
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
                      ctypes.c_int, ctypes.c_int, ctypes.c_long]
libc.mmap.restype = ctypes.c_void_p
libc.open.restype = ctypes.c_int

PROT_READ = 1
MAP_SHARED = 1


def IOC(d, t, nr, size):
    return (d << 30) | (ord(t) << 8) | nr | (size << 16)

# dir: 1=WRITE(内核写用户buf) 2=READ  GETFB/MAP_DUMB都是_IOC_READ(2)
DRM_IOCTL_MODE_GETFB = IOC(2, 'd', 0xAE, 28)  # drm_mode_fb_cmd=7*u32=28B
DRM_IOCTL_MODE_MAP_DUMB = IOC(2, 'd', 0xB3, 24)


def find_active_fb():
    with open(DRI_STATE) as f:
        for line in f:
            line = line.strip()
            if line.startswith("fb=") and line != "fb=0":
                return int(line.split("=")[1])
    return None


def ioctl_buf(fd, cmd, buf):
    """buf=bytes → ioctl(可写) → bytes"""
    p = ctypes.create_string_buffer(buf, len(buf))
    r = libc.ioctl(fd, cmd, ctypes.cast(p, ctypes.c_void_p))
    if r != 0:
        e = ctypes.get_errno()
        raise OSError("ioctl 0x%X failed: %d (%s)" % (cmd, e, os.strerror(e)))
    return p.raw


def grab(out_path, ppm=False):
    t0 = time.time()
    fb_id = find_active_fb()
    if not fb_id:
        raise RuntimeError("no active fb")
    fd = os.open(CARD, os.O_RDWR)
    try:
        # MODE_GETFB: u32 fb_id,handle,w,h,pitch,bpp,depth (+pad)
        raw = ioctl_buf(fd, DRM_IOCTL_MODE_GETFB,
                        struct.pack("=7I", fb_id, 0, 0, 0, 0, 0, 0) + b"\x00" * 12)
        _fid, handle, w, h, pitch, bpp, depth = struct.unpack("=7I", raw[:28])
        if not handle:
            raise RuntimeError("GETFB handle=0 (权限? 需root)")
        # MODE_MAP_DUMB: u32 handle+pad; u64 offset
        raw = ioctl_buf(fd, DRM_IOCTL_MODE_MAP_DUMB,
                        struct.pack("=I", handle) + b"\x00" * 4 +
                        struct.pack("=Q", 0) + b"\x00" * 8)
        offset = struct.unpack("=Q", raw[8:16])[0]
        size = pitch * h
        addr = libc.mmap(None, size, PROT_READ, MAP_SHARED, fd, offset)
        if addr == ctypes.c_void_p(-1).value or addr in (0, 2**64 - 1):
            raise OSError("mmap failed")
        # 读像素: ctypes string_at 一次读整帧最快
        frame = ctypes.string_at(addr, size)
        if ppm:
            # XRGB8888 LE: B,G,R,X → PPM
            rows = []
            for y in range(h):
                row4 = frame[y*pitch:(y*pitch + w*4)]
                row3 = bytearray(w*3)
                for x in range(w):
                    row3[x*3] = row4[x*4+2]
                    row3[x*3+1] = row4[x*4+1]
                    row3[x*3+2] = row4[x*4+0]
                rows.append(bytes(row3))
            with open(out_path, "wb") as f:
                f.write(b"P6\n%d %d\n255\n" % (w, h))
                for r_ in rows:
                    f.write(r_)
        else:
            # raw: 整帧XRGB(含pitch对齐) — 测试机端裁剪
            with open(out_path, "wb") as f:
                f.write(frame)
        libc.munmap(ctypes.c_void_p(addr), size)
    finally:
        os.close(fd)
    dt = time.time() - t0
    print("GRAB OK %dx%d pitch=%d %dB %.2fs %s" % (w, h, pitch, size, dt, out_path))


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "/run/nfs/share/cluster_grab.raw"
    ppm = "--ppm" in sys.argv
    grab(out, ppm)

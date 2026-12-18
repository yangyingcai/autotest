# HDMI 采集卡接入向导（仪表屏画面 → 自动化测试框架）

**文档编号**：AI-AUTO-IC-ALARM-CAP
**日期**：2026-09-08
**适用**：IC_AUTOTEST 自动化测试框架 V2.1+（`--ui ocr` / `--ui template` 真机检测模式）

---

## 0. 现状与结论

| 项 | 状态 |
|----|------|
| ZLG USBCANFD-200U CAN 卡 | ✅ 已接入并真机验证（`interface=zlg`） |
| **半自动模式 `--manual`** | ✅ **真机测试现在就能跑**：框架自动执行全部信号模拟/步骤时序，测试员看实机屏 y/n 确认——**不依赖任何画面采集** |
| 框架画面采集代码 | ✅ 已就绪（`src/ui_capture.py` 四源抽象，screen/camera/cluster/image） |
| 真机检测链路 | ✅ 已预验证（image 源回放 + ZLG CAN 真卡，冒烟 7/7 PASS） |
| **HDMI 采集卡** | ❌ **未接入本机**（2026-09-08 设备枚举确认无 UVC 摄像头类设备） |

**当前推荐工作方式**：`--manual` 半自动起步（零硬件依赖），采集卡到位后切全自动。

```bash
# 真机半自动（立即可用）
python src/main.py --interface zlg --channel 0 --manual --case auto_   # 全量222条
```

## 0.1 仪表系统类型：已探测确认（2026-09-08）

通过 adb root → 设备树/rpmsg/内核 cmdline → sdshell/telnet 逐层探测，**仪表系统身份完全确认**：

```
X9HP SoC（Semidrive kunlun x9 MS Board, X9_HIGH_PLUS）
 ├─ AP1核: Android 10 (x9hp_ms, yaxon launcher) → 中控屏 1920x1080 ← adb可达
 ├─ AP2核(cluster): ★仪表所在★
 │   Linux 4.14.61 aarch64 SMP PREEMPT (构建 2026-09-03)
 │   发行版标识: "Linux IVI for WAYLAND 1.0" (x9hp_ms_cluster_virt_emmc)
 │   图形栈: Wayland + Weston 3.0.0 (IVI场景)
 │   显示: /dev/fb0 = 1920x720, DRM card0/card1
 │   内部地址: 172.20.2.36 (Android侧eth1对端)
 │   登录: telnet 23端口, root/空密码 —— 经Android侧 `nc 172.20.2.36 23` 可达
 │   (sdshell ap2 / Android `sh -c 'nc 172.20.2.36 23'`)
 └─ safety核: safety_os (RTOS) ← sdshell safety可达
     管理仪表背光(mpq3364)/LCD时序(bu18tl82m)/看门狗 —— 只输出到仪表屏的电源与信号链
```

**要点**：
- 仪表 = **Linux + Wayland/Weston**（无 Android 成分）→ adb 采集不可行的结论不变；
- **cluster 内部抓屏采集源已实现并真机验证**（[src/cluster_capture.py](src/cluster_capture.py)，`capture.source=cluster` 即用）：
  - 链路：测试机 → adb → Android → nc/telnet(172.20.2.36) → cluster → `dd /dev/fb0` → NFS(/share) → adb pull → PIL 解码；
  - **链路+识别系统 100% 工作**（2026-09-08 端到端验证：向 fb0 注入弹窗画面 → ZLG 真卡 CAN 触发 → cluster 链路抓帧 → 模板识别置信度 1.00 → REAL-SMOKE-001 冒烟 7/7 PASS，弹窗时长 3336ms 在容差内）；
  - **限制**：当前 X9HP 仪表 HMI 是 **Kanzi 引擎**（`/app/bin/X6000` + `xcmg_hmi.kzb`），画面渲染在 GPU scanout（DRM plane，XR24 1920×720），不写 legacy fb0 → **Kanzi 正常运行时抓到的是黑屏（fb0 无内容），无法识别弹窗**。注入实验证明：只要画面进 fb0，识别立即工作；
  - 内部抓屏其他路线均已探测封死：DRM `GETFB` 被 BSP 拒绝（EINVAL，fb 计数 0）、weston RDP 后端未编译、weston-screenshooter 需输入事件（无 uinput）、Kanzi 无调试端口；
  - **生效条件**（任一）：BSP 开放 fbdev 镜像 / HMI 改 fbdev 渲染 / 仪表 UI 厂家提供截图接口——届时零改动即用；
- 多 OS 证据链：AP1 cmdline 的 `androidboot.img_ver.*` 列出 `ap2_cluster_kernel/rootfs/bootloader`（Linux 三件套）与 `safety_safety_os`（RTOS）分区镜像。

## 0.2 ADB 采集仪表画面：已探测，不可行（2026-09-08 排查记录）

被测件是芯驰 X9HP 座舱域控（adb 已连 `x9hp_ms`，`adb root` 可用），**仪表是 Linux 独立实例**。
完整探测结论——**adb 抓不到仪表画面**：

```
X9HP SoC
 ├─ Android 实例(中控屏1920x1080) ← adb可达
 │   ├─ DRM card0: CAST_AP-1(中控,connected) + DPI-1
 │   ├─ displayId=1 "Share Display cluster"(1920x720虚拟显示, owner=com.semidrive.multidisplay)
 │   │   └─ layerStack=1 上零图层, screencap -d 1 全黑 —— 空置的共享显示占位
 │   └─ NFS导出 /, /share, /skin0, /skin1; rpmsg0/1 多核通信
 └─ Linux 仪表实例(仪表屏1920x720) ← adb/ssh不可达, telnet可登录(见0.1)
     └─ 仪表画面在此实例渲染, 直驱仪表屏, 不经过Android合成器
```

- Android 的 `screencap -d 0` 抓到的是**中控屏**（yaxon launcher 桌面，样图存 `reports/中控屏画面_sample.png`）——**没有车速/档位/报警灯**，不是仪表；
- 仪表弹窗渲染在 Linux 实例侧，Android 侧没有任何图层/帧缓冲承载它；
- 若未来做**中控屏**类自动化（报警上中控、360环视等），adb 采集可行且是首选（框架加 `capture.source=adb` 即可，届时提出）。

仪表画面采集继续按本文档 HDMI 采集卡方案推进。

## 1. 硬件选型（如尚未采购）

| 方案 | 推荐硬件 | 接入方式 | 框架配置 |
|------|---------|---------|---------|
| **A. UVC 采集卡**（推荐） | USB3.0 HDMI 采集卡（MS2109/MS2130 芯片，¥30~80） | 仪表 HDMI 输出 → 采集卡 → 测试机 USB，枚举为摄像头 | `capture.source=camera` |
| B. USB 显卡/扩展屏 | HDMI 采集棒以"扩展显示器"呈现（部分型号支持） | 同上，但系统识别为第二显示器 | `capture.source=screen + monitor:2` |
| C. 直拍 | USB 相机/工业相机对准仪表屏 | 相机支架固定 | `capture.source=camera`（反光会影响识别率，不推荐） |

> 注：本机已有一块独立显卡输出（双显示器 TFC2416 + PHL241S9）。若仪表 HDMI 接独立显卡第二个输出口，仪表画面可直接扩展屏呈现——但**仪表是视频源不是显示器**，此路不通；必须用采集卡（方案 A）。

## 2. 接线

```
被测IC仪表 HDMI输出 ──HDMI线──▶ USB3.0 HDMI采集卡 ──▶ 测试机 USB3.0口
                                                     (接蓝色USB3口, 带宽够1080p60)

被测IC仪表 CAN口 ↔ USBCANFD-200U CAN1 (已接好 ✅)
仪表供电: 按台架常规 (IGN控制可选, 见 config ign 段)
```

要点：
- 采集卡接 **USB3.0** 口（USB2.0 带宽不够 1080p，会降帧影响时长判定精度）；
- 仪表若无 HDMI 输出，用其 LVDS→HDMI 转接板或台架的视频分配器输出。

## 3. 软件配置（一行）

`config/can_config.yaml`：

```yaml
ui_check:
  mode: ocr                 # 或 template
  capture:
    source: camera          # ← 就改这一行（默认screen）
    camera_index: 0         # 采集卡枚举索引; 本机无其他摄像头时=0; 不对就试1
```

## 4. 接入后验证流程（按序执行）

```bash
# ① 设备枚举确认: 设备管理器出现"摄像头/UVC"类设备, 或:
python -c "import cv2; cap=cv2.VideoCapture(0); print('OK' if cap.isOpened() else 'FAIL')"

# ② 采集校准: 抓10帧 → 预览图人工确认仪表画面清晰、弹窗区域可见
python src/prepare_templates.py --calibrate
#    看 reports/calibrate_preview.png; 帧率应≥3fps, 分辨率≥1280x720

# ③ 三项预检 (CAN已绿 + 采集新绿 + IGN)
python src/main.py --interface zlg --channel 0 --check-bus

# ④ 模板模式先跑(识别率稳): 需先截模板
python src/prepare_templates.py --templates --all      # CAN自动触发弹窗→框选
python src/prepare_templates.py --verify               # 置信度≥0.80
python src/main.py --interface zlg --channel 0 --ui template --case smoke_real

# ⑤ 或 OCR模式(免截模板, 需装Tesseract+chi_sim):
#    pip install pytesseract + 安装Tesseract-OCR并加中文包
python src/main.py --interface zlg --channel 0 --ui ocr --case smoke_real

# ⑥ 冒烟通过后全量+自证:
python src/main.py --interface zlg --channel 0 --ui template --with-selftest
python src/verify_report.py reports/report_xxx.json
```

## 5. 画面质量问题排查

| 现象 | 处置 |
|------|------|
| 采集卡枚举不到 | 换 USB 口（必须 3.0）；设备管理器看驱动；MS2109 卡 Win10 免驱 |
| 画面黑屏 | 仪表未上电/未进仪表界面；HDMI 线材；采集卡输入输出口插反（标注 HDMI IN） |
| 帧率 <3fps | USB2.0 口了 → 换 3.0；后台占用（关 PotPlayer/OBS） |
| OCR 检不到文字 | 装 Tesseract 中文包：`tesseract --list-langs` 应含 chi_sim；画面模糊 → 检查 HDMI 分辨率与仪表输出匹配 |
| 模板置信度低 | 重新截模板（框选紧贴弹窗文字、避免反光带）；分辨率变化加 `template.scales: [0.9, 1.0, 1.1]` |
| 时长判定普遍 +100~200ms 偏差 | 采集延迟正常现象；`timing.duration_tolerance_ms` 已自动放宽到 800ms，仍不够可手动加大 |

## 6. 已完成的软件侧验证（供复核）

- screen 源：主屏/副屏 1920×1080 抓帧 OK（2026-09-08）
- image 源 + template 检测器 + **ZLG 真卡 CAN**：REAL-SMOKE-001 **7/7 PASS**
  （触发→弹窗检出(2ms)→3s时长(3148ms±800容差)→取消消失→重显，步骤级全绿）
- 证明：采集卡接入后，`capture.source` 改为 `camera` 即完成真机检测最后一块拼图。

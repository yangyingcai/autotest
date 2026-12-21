# IC_AUTOTEST 自动化测试框架

**文档编号**：AI-AUTO-IC-ALARM-001
**版本号**：V2.1（新增真机测试支持）
**日期**：2026-09-07
**适用项目**：座舱域（徐工新能源2.0）
**依据**：《徐工IC报警弹窗测试用例_新.xlsx》(222条) + 《E20_VP1_2.0.35_VP1_InfoCAN1_IDCU_20260820.xlsx》CAN矩阵

## 0.1 V2.1 变更：真机测试支持

在 V2.0 虚拟闭环基础上补齐真机测试链路，无硬件时全部可离线自测：

| 新增 | 文件 | 作用 |
|------|------|------|
| **Web GUI** | [src/gui_server.py](src/gui_server.py) | IC自动化测试平台控制界面（localhost:8600）：xlsx用例导入、一键运行/停止、实时日志、**用例级确认（通过/重试/停止）**、用例清单、历史报告——详见 §3.0 |
| **xlsx用例导入** | [src/xlsx_importer.py](src/xlsx_importer.py) | 解析多sheet xlsx各模块→框架步骤（复用generate_from_xlsx的ALIAS信号映射+已上传DBC的信号→报文兜底），标记可模拟/人工步骤并对无定义tx降级人工防运行崩溃；全量样本实测31模块中28模块908条导入 |
| **ZLG CAN后端** | [src/zlg_interface.py](src/zlg_interface.py) | 周立功USBCANFD-200U真机卡适配：ctypes直调zlgcan.dll（python-can无此后端），真机已验证收发，`interface=zlg`即用 |
| **cluster采集源** | [src/cluster_capture.py](src/cluster_capture.py) | 仪表Linux内部抓屏：adb→telnet→dd fb0→NFS→adb pull 链路真机验证可用（写入彩条可完整读回）。⚠️当前Kanzi HMI走GPU scanout不写fb0故平时黑屏，BSP开放fbdev镜像后零改动生效——见向导§0.1 |
| 画面采集层 | [src/ui_capture.py](src/ui_capture.py) | 四源抽象：`screen`(mss屏幕)、`camera`(HDMI采集卡UVC)、`cluster`(仪表内部抓屏)、`image`(静态图回放——离线调试真机代码路径) |
| 真机检测器 | [src/popup_detector.py](src/popup_detector.py) | OCR模式接入**弹窗文字池匹配**（画面文字 vs popup_db 111条规则相似度，杜绝"整屏有字=有弹窗"误报）；模板模式多尺度匹配+真机E1取证 |
| IGN电源层 | [src/ign_power.py](src/ign_power.py) | P类用例电源切换4种适配：manual(人工确认)/relay(USB串口继电器)/psu(程控电源SCPI)/can(CAN控电源柜) |
| 准备工具 | [src/prepare_templates.py](src/prepare_templates.py) | `--calibrate`采集校准 → `--templates`CAN触发+人工框选截模板 → `--verify`模板置信度自检 |
| 真机预检 | `--check-bus` | 升级为三项预检：CAN收发 + 画面采集 + IGN适配器，一次命令验完 |
| 冒烟用例 | [cases/smoke_real.yaml](cases/smoke_real.yaml) | 真机第一条用例：CAN→弹窗→文字→时长→取消→重显 全链路 + 真机阴性对照（真机ZLG卡上7/7 PASS） |
| 自证用例 | [cases/selftest_negative.yaml](cases/selftest_negative.yaml) | 阴性对照3条+时钟校准（补齐V2.0缺失文件） |

```bash
# 真机一键流程（详见 §8.1）
python src/prepare_templates.py --calibrate        # ① 采集校准
python src/main.py --check-bus                     # ② 三项预检
python src/main.py --case smoke_real --with-selftest   # ③ 冒烟+自证
python src/main.py --interface pcan --ui ocr --with-selftest  # ④ 全量
```

## 0. V2.0 变更：从用例xlsx自动生成

```
徐工IC报警弹窗测试用例_新.xlsx (222条) ─┐
                                        ├─ generate_from_xlsx.py ──▶ popup_db.py (34报文/111规则)
E20 CAN矩阵xlsx ──▶ can_matrix_parser.py ─┘                        └─▶ cases/auto_*.yaml (222条)
         (120报文/587信号, Intel位序)                                        │
                                                              main.py 闭环执行
                                                                        ▼
                                              reports/ HTML+MD+JSON + 证据链 + 失败分析
```

```bash
# 一键重生成（xlsx更新后）
python src/can_matrix_parser.py     # CAN矩阵xlsx → src/can_matrix.json
python src/generate_from_xlsx.py    # 用例xlsx → popup_db.py + cases/auto_*.yaml + 覆盖报告
python src/main.py --case auto_     # 全量222条闭环
```

生成产物质量报告：
- `reports/signal_coverage.md` — 53信号核对（矩阵精确命中21 / 别名映射39 / 默认布局25）+ **用例数据冲突清单**
- `reports/failed_cases_analysis.md` — 全量闭环失败用例分类（均属xlsx数据缺陷/写法歧义，非框架缺陷）

---

## 1. 框架概览

通过 **CAN 触发（500kbps）自动模拟发送** 报文信号，自动验证弹窗的：

| 验证项 | 实现方式 |
|--------|---------|
| ① 弹窗是否弹出 | 检测器轮询弹窗状态，`wait_popup()` 捕获 `PopupEvent` |
| ② 弹窗内容是否准确 | OCR文字识别/模板匹配 + 2-gram相似度比对（阈值0.75） |
| ③ 弹窗显示时间是否准确 | `PopupEvent.start_ms/end_ms` 计时，容差 ±400ms（可配） |

```
┌──────────────┐   CAN帧(500k)   ┌──────────────┐   截屏/事件   ┌────────────┐
│ CANSender    │ ──────────────▶ │ 被测IC仪表    │ ───────────▶ │ 弹窗检测器  │
│ (仿真CCU/BMS) │  0x18F345D0...  │ (或模拟器)    │  OCR/模板    │ simulator/ │
└──────────────┘                 └──────────────┘              │ ocr/template│
       ▲                                                        └─────┬──────┘
       │ tx_signal / stop_tx / resume_tx                               │ PopupEvent
       └─────────────────────── runner.py 断言引擎 ◀───────────────────┘
                        (N/A/P/C类用例时序 + 三项判定)
                                      │
                              reports/ MD+JSON报告
```

## 2. 目录结构

```
IC_AUTOTEST/
├── config/
│   └── can_config.yaml        # CAN/采集源/检测模式/IGN/时序容差 全部可配
├── src/
│   ├── main.py                # 主入口（CLI）
│   ├── can_interface.py       # CAN发送层: 500k, 多硬件(pcan/kvaser/vector/socketcan/virtual)
│   ├── ui_capture.py          # 真机画面采集层: screen/camera/image 三源 (V2.1)
│   ├── popup_detector.py      # 弹窗检测层: simulator(闭环)/ocr(真机)/template(真机)
│   ├── ign_power.py           # IGN电源控制: manual/relay/psu/can 四适配 (V2.1)
│   ├── prepare_templates.py   # 真机准备工具: 采集校准/模板截取/模板验证 (V2.1)
│   ├── popup_db.py            # 弹窗数据库(自动生成): 34报文/111规则
│   └── runner.py              # 用例引擎: N/A/P/C类步骤原语 + 三项断言
├── cases/                     # 用例YAML（auto_*.yaml 由xlsx生成, 222条）
│   ├── smoke_real.yaml        # 真机冒烟用例(V2.1)
│   └── selftest_negative.yaml # 自证用例: 阴性对照+时钟校准(V2.1)
├── templates/                 # 模板图（--templates截取后生成）
├── reports/                   # 自动生成 HTML/MD/JSON 报告 + shots/ + can_trace.trc
└── README.md
```

## 3. 快速开始

### 3.0 GUI 界面（IC_AUTOTEST 自动化测试平台，推荐日常使用）

```bash
python src/gui_server.py        # 启动后自动打开浏览器 http://localhost:8600
```

零依赖（纯 Python 标准库）。页面功能：

| 功能 | 说明 |
|------|------|
| **xlsx用例导入** | 上传xlsx（多sheet多模块，如《徐工自动化测试用例样本》31模块/1796条） → 自动解析各模块 → 过滤可模拟用例 → 已上传DBC时信号自动兜底归一（`CCU_x==0x0`双等号/裸报文超时/断上电等写法均识别） → 生成 `cases/imported_*.yaml`（含messages报文定义段） → 过滤框自动填 `imported` |
| 运行配置 | CAN 接口（zlg/virtual）、波特率（10k~1Mbps 主流经典CAN）、FD数据波特率（关闭/1M/2M/4M/5Mbps，CANFD模式）、通道、模式（半自动/全自动模拟/全自动OCR）、用例过滤 |
| ▶ 开始 / ■ 停止 | 一键启动测试 |
| **用例级确认（半自动模式）** | 每条用例 CAN 信号模拟执行完后弹确认框 → **✓通过(下一条) / ↻重试本条 / ■停止测试** |
| 步骤级确认 | 半自动下步骤验证也可逐条人工判定（符合/不符合/跳过） |
| 实时日志 | 每秒刷新，通过/失败着色 |
| 用例清单 / 历史报告 | 清单点行填过滤；报告点行打开 HTML |
| **仪表功能导航** | 顶部按钮 `🔆 指示灯` / `🔔 报警弹窗` / `🔊 报警音`，下方"仪表功能"栏列出10个仪表模块（IC指示灯及报警灯、IC报警弹窗、IC报警音、IC菜单设置、IC常显、电源管理、IC智能驾驶、IC自检和开机动画、IC量表、IC多屏互动，含功能数），点任意模块打开该模块功能清单视图；`📋 全部功能` 汇总展示所有模块 |
| **功能清单视图** | 按功能分组列出各模块用例（指示灯如 安全带未系指示灯、ABS报警指示灯…；弹窗如 车辆即将断电提示、换挡失败信息提醒…；其它仪表功能同理），每条用例显示变体（IGN/信号丢失…）、信号、弹窗文案；支持搜索、按单个功能/单条用例/整模块直接运行 |
| 主页精简 | 主页仅保留 DBC/xlsx 导入、运行配置；运行日志与历史报告在顶部 `📜 运行日志` 中查看 |
| 启动入口 | 双击 `启动测试平台.html` 进入测试平台（需先运行 `python src/gui_server.py` 启动后端服务） |
| 局域网共享给同事 | 台架主机运行服务后，控制台会打印 `局域网访问: http://<本机IP>:8600`，把该地址直接发给同事浏览器打开即可（首次需在主机放行防火墙 TCP 8600）；也可发 `启动测试平台.html`，在"服务器地址"框填 `<主机IP>:8600` 点检测/进入（或链接 `启动测试平台.html?host=<主机IP>&port=8600`） |
| **主题切换** | 页面右上角 `🌙 深色` / `☀ 浅色` 一键切换两套主题（深灰/白色），选择保存在浏览器 localStorage，刷新后保持 |

对应的命令行等价：`python src/main.py --interface zlg --channel 0 --manual --case-confirm --case imported`（`--case-confirm`：每条用例模拟完暂停，p=通过/r=重试/s=停止）。

### 3.1 命令行

```bash
# 依赖安装
pip install python-can pyyaml
# 真机OCR检测还需:
pip install mss opencv-python pytesseract   # + 安装Tesseract并含chi_sim中文包
# IGN继电器/程控电源还需:
pip install pyserial

# 无硬件闭环自测（virtual CAN + 模拟IC，验证框架本身）
python src/main.py

# 列出用例
python src/main.py --list

# 真机半自动模式（推荐起步: 无需画面采集, 测试员看实机屏人工判定）
#   框架自动: CAN信号模拟/报文停发恢复/IGN时序/步骤推进
#   测试员:   每个验证步骤控制台 y/n 确认(期望结果已打印), 120s超时=n
python src/main.py --interface zlg --channel 0 --manual --case smoke_real
python src/main.py --interface zlg --channel 0 --manual --case auto_    # 全量

# 真机全自动模式（需画面采集就绪后）:
python src/prepare_templates.py --calibrate              # ① 采集校准
python src/main.py --interface zlg --channel 0 --check-bus   # ② 三项预检(CAN+采集+IGN)
python src/main.py --interface zlg --channel 0 --case smoke_real   # ③ 冒烟 → 通过后全量

# 真机运行（ZLG + OCR识别屏幕弹窗）
python src/main.py --interface zlg --channel 0 --ui ocr

# 真机运行（模板匹配模式）
python src/main.py --interface zlg --channel 0 --ui template

# 整套循环3轮（压力）
python src/main.py --loop 3

# 只跑某文件内的用例
python src/main.py --case case_3_1
```

## 4. 用例与手工模板的映射

手工模板 5 类测试点 → 自动化步骤原语（**OK键消除逻辑已移除**，弹窗消除统一为信号取消/时长到时）：

**两种执行模式**：
- **全自动**（默认）：信号模拟+画面检测+断言全自动化（需画面采集：camera/ocr/template）
- **半自动 `--manual`**：框架只负责**信号模拟与步骤时序**（tx/stop_tx/resume_tx/ign/wait 自动执行），验证类步骤转控制台人工确认（打印期望结果 → 测试员看实机仪表屏 y/n 判定，120s 超时=n）。**无需任何画面采集**——Kanzi scanout 限制/无采集卡都不影响，真机测试可立即开展；报告 `ui_mode=manual`，人工判定记入步骤明细。

| 手工用例类型 | 自动化时序（op原语） |
|-------------|---------------------|
| N类 基准触发 | `tx` → `verify_popup`(文字+3s) → `tx`(取消值) → `verify_disappear` → `tx`(重触发) → `verify_popup`(重显) |
| A类 信号丢失 | `tx` → `verify_popup` → `stop_tx`(<阈值) → 验证保持 → `stop_tx`(≥阈值) → 验证消失/跛行仍显示 → `resume_tx`+`tx` → `verify_popup`(恢复) |
| P类 IGN切换 | `tx` → `verify_popup` → `ign_off` → `wait` → `ign_on` → `verify_popup`(重显) |
| C类 配置字 | `tx`配置字+`tx`触发 → `verify_popup` / 配置字非匹配值 → `verify_no_popup` |
| 专项/压力 | `--loop N` 循环 + 步骤原语自由组合 |

**断言输出格式与模板期望结果对齐**：`提示"{弹窗文字}"{显示时长}` / `取消弹窗` / `保持弹窗显示` / `不显示弹窗`。

## 5. CAN 报文定义扩展

在 [popup_db.py](../IC_AUTOTEST/src/popup_db.py) 中按同样结构追加56个弹窗：

```python
MESSAGES["CCU_VehFltLvl_Msg"] = MessageDef(
    msg_id=0x18F345D0, cycle_ms=100, extended=True,
    signals={"CCU_VehFltLvl": SignalDef(start_bit=0, length=4, init=0x0)},
)
POPUP_RULES["CCU_VehFltLvl_Msg.CCU_VehFltLvl"] = {
    "trigger": 0x4, "text": "车辆即将断电，请立即停车",
    "duration_ms": 3000, "priority": 3, "fault_list": False,
}
```

> 信号 `start_bit/length` 请以项目 CAN 矩阵/DBC 为准修改（当前为模板示例布局）。

## 6. 真机接入要点

1. **CAN 硬件**：`config/can_config.yaml` 改 `interface: pcan`（或命令行 `--interface`），波特率固定 500kbps；
2. **画面采集**（三选一，`ui_check.capture.source` 配置）：
   - `screen` — 仪表 HDMI 输出 → 采集卡 → 以"扩展屏"方式接入测试机，mss 抓副屏区域（`monitor: 2`）；或远程桌面场景直接抓屏；
   - `camera` — HDMI采集卡/UVC相机枚举为摄像头，`camera_index` 指定（常为1，0是内置摄像头）；
   - `image` — 静态图回放，不接硬件即可调试 OCR/模板 检测代码路径；
3. **弹窗识别**：`--ui ocr`（**弹窗文字池匹配**：画面文字与 popup_db 全部弹窗文字做相似度比对，≥0.75 才判弹出——车速/时间等常显文字不会误报）或 `--ui template`（先 `prepare_templates.py --templates` 截模板）；
4. **IGN 电源**：P类用例 `ign_off/ign_on` 由 [ign_power.py](src/ign_power.py) 驱动——`manual`(控制台人工确认，默认)/`relay`(USB串口继电器)/`psu`(程控电源SCPI)/`can`(CAN控电源柜)，`ign.enabled: true` 启用；
5. **OCR时序补偿**：真机OCR单帧识别 ~80-300ms，框架自动放宽容差（duration_tolerance→800ms、popup_settle→800ms），启动日志会打印补偿明细。

## 7. 时序判定配置（config/can_config.yaml → timing）

| 参数 | 默认 | 说明 |
|------|------|------|
| popup_settle_ms | 300 | 触发后等待弹窗出现的窗口 |
| popup_max_latency_ms | 200 | CAN→弹窗显示延迟上限（规范） |
| popup_duration_ms | 3000 | 标准显示时长 |
| duration_tolerance_ms | 400 | 时长容差（真机OCR检测开销大时可放宽） |
| cancel_propagate_ms | 300 | 取消值→弹窗消失的窗口 |

CAN 超时阈值自动按模板规则推导：<50ms→500ms，50~499ms→cycle×10，500~1999ms→5000ms，≥2000ms→cycle×5。

## 8. 真机接入流程

### 8.1 硬件接线方案（两种，按台架条件选）

> **画面采集硬件未接入时的完整准备**：见 [HDMI采集卡接入向导](HDMI采集卡接入向导.md)
> （硬件选型/接线/一行配置/验证流程/画面质量排查。软件链路已全部预验证就绪。）

```
CAN: 周立功 USBCANFD-200U（本项目真机卡, interface=zlg）✅已接入验证
     CAN_H/CAN_L/GND ↔ 被测IC仪表CAN口, 总线两端120Ω终端电阻
     ZLG卡走ctypes直调zlgcan.dll(E:\ZXDoc\zlgcan.dll), 无需python-can后端

画面（HDMI采集卡, USB3.0口）:
  仪表HDMI输出 → USB3.0 HDMI采集卡(MS2109/MS2130, UVC枚举为摄像头)
  → capture.source=camera + camera_index=0
  （若无采集卡, 可先用 capture.source=image 静态图回放离线验证检测链路）

IGN(可选): USB继电器串接IGN回路 → ign.type=relay
```

**ZLG卡专项说明**（[src/zlg_interface.py](src/zlg_interface.py)，真机已验证收发）：

```bash
# 单独自检CAN通道（打开→发标准帧/扩展帧→监听2s）
python src/zlg_interface.py --channel 0
```

- 设备类型号 41（USBCANFD-200U），通道0/1 对应卡的 CAN1/CAN2；
- 初始化序列：ISO模式(`canfd_standard=0`) → 仲裁段500k(`canfd_abit_baud_rate`) → `InitCAN(TYPE_CANFD)` → `StartCAN`。**不能设置数据段波特率**（真机实测设置后 StartCAN 失败）；
- **固件间歇性坏状态**：真机实测设备会偶发进入约1~2分钟自愈的坏状态（表现为 `StartCAN=0`）。`open()` 内置指数退避重试（2/4/8/16/32/60s）自动吸收；若持续失败：重插USB，或启动一次 ZCANPRO 上位机再关闭；
- 排障记录详见 zlg_interface.py 文件头注释（InitCAN空指针会access violation、can_type语义、dll位数匹配等）。

### 8.2 一键流程

```
步骤0  依赖: pip install python-can pyyaml mss opencv-python
       OCR模式另需: pip install pytesseract + 安装Tesseract(含chi_sim中文包)
       继电器/程控电源另需: pip install pyserial

步骤1  采集校准: python src/prepare_templates.py --calibrate
       → 抓10帧输出分辨率/帧率/预览图 reports/calibrate_preview.png
       → 人工确认画面正确; 不正确则改 config capture 段重来

步骤2  三项预检: python src/main.py --interface zlg --channel 0 --check-bus
       → [1/3] CAN: tx_ok + rx_frames>0 + bus_errors=0（ZLG卡自动加载zlgcan.dll）
       → [2/3] 采集: 抓帧成功 + 预览图 reports/checkbus_preview.png
       → [3/3] IGN: 适配器动作自检(manual模式提示人工配合)
       三项全绿才继续

步骤3a (template模式) 截模板: python src/prepare_templates.py --templates --all
       → 框架自动CAN触发每个弹窗 → 弹出框选窗口(拖拽选弹窗区域, 回车确认)
       → 模板自检: python src/prepare_templates.py --verify (置信度应≥0.80)

步骤3b (ocr模式) 免准备, 直接下一步

步骤4  冒烟: python src/main.py --interface zlg --channel 0 --ui ocr --case smoke_real
       → REAL-SMOKE-001 全链路 + REAL-SMOKE-002 真机阴性对照
       → 失败按步骤号定位: 步骤2失败=CAN触发问题; 检出但文字不符=识别问题

步骤5  全量+自证: python src/main.py --interface zlg --channel 0 --ui ocr --with-selftest

步骤6  复核报告: python src/verify_report.py reports/report_xxx.json
```

### 8.3 真机排障速查

| 现象 | 原因 → 处置 |
|------|------------|
| check-bus rx_frames=0 | 终端电阻/接线/波特率 → 120Ω×2、查CAN_H/L、确认500k |
| ZLG StartCAN失败/间歇打不开 | ① 单次打开内先 ResetCAN+StartCAN 重试一次; ② 退避重试默认 1.5/3/6/10s≈20秒快速失败(可被"停止"打断), 可在 `can_config.yaml: can.zlg.retry_delays` 调长以自动等自愈; ③ 失败信息会附带占用线索(ZCANPRO等进程 / 另一测试进程PID / 无占用=固件坏状态); ④ 页面顶部红色横幅显示重试进度, 失败后提供 **⟳ 重试上次运行** 按钮(参数不变一键重跑)与"查看运行日志"; ⑤ 关闭后 3 秒冷却(`can.zlg.cooldown_s`); ⑥ 诊断命令 `python src/zlg_interface.py --diag`(查占用进程+单次打开测试); 持续失败: 等1~2分钟自愈/重插USB/开一次ZCANPRO再关, 或运行配置切 virtual 仅验证用例流程 |
| ZLG ZCAN_OpenDevice=0且无进程占用 | 固件锁死 → 重插USB（软件复位手段有限） |
| check-bus 采集失败 | source配错/采集卡未识别 → `--calibrate`逐项查, camera模式试遍 index 0~3 |
| OCR永远检不到弹窗 | Tesseract缺chi_sim / ROI偏移 → `tesseract --list-langs`确认; 去掉roi_hint回落整屏 |
| OCR误报(无弹窗却报) | 文字池未注入(旧流程) → 确认走 main.py 启动(日志有"OCR弹窗文字池已注入") |
| 模板置信度低 | 截模板时反光/框选太松 → 重截, 框选贴近弹窗文字; 分辨率变了加 `template.scales` |
| P类用例IGN不动作 | ign.enabled未开 → manual模式按控制台提示人工配合 |
| 真机时长大面积超差 | OCR帧率过低(<3fps) → 降ROI/换采集带宽; 或临时用 template 模式(60ms轮询) |

## 9. 报告自证机制（如何证明报告是可信的）

报告不要求"被相信"，而是提供**可独立复核的证据链**。每份 JSON 报告含 E1~E4 证据段，由独立的 [verify_report.py](../IC_AUTOTEST/src/verify_report.py) 五项校验：

| 层 | 机制 | 回答的质疑 |
|----|------|-----------|
| **E1 截图证据** | 每个验证步骤自动截图（模拟器渲染虚拟仪表画面/真机截屏），SHA256 入报告清单 | "有没有真的看到弹窗？" |
| **E2 双源交叉验证** | CAN 帧发送时刻（发送层记录）× 弹窗出现时刻（检测层记录），端到端延迟逐条入报告 | "弹窗是不是 CAN 触发的？延迟多少？" |
| **E3 阴性对照** | `--with-selftest` 注入**故意错误的断言**（错误文字/错误时长/未触发期窗），必须判 FAIL 才算通过——证明断言不是"永远通过" | "断言逻辑会不会形同虚设？" |
| **E4 时钟校准** | 已知等待时长（如 2000ms）实测误差 <150ms，证明计时精度 | "3s 显示时长的测量准不准？" |
| **E5 结果哈希** | results 段 SHA256 存入 meta，手改 JSON 立即可检出 | "报告数据会不会被事后篡改？" |

```bash
# 交付时推荐（正常用例 + 自证用例一起跑）
python src/main.py --with-selftest

# 第三方复核（不信任报告，独立重验全部证据）
python src/verify_report.py reports/report_xxx.json
#   [V1] 截图证据: 58/58 哈希一致 ✅
#   [V2] 阴性对照: 4/4 通过 ✅ 断言有效性已证
#   [V3] 双源交叉: 16条延迟正常(最大30ms) ✅
#   [V4] 时钟校准: 误差[0ms] ✅
#   [V5] 结果段哈希: ✅ 一致
```

**报告中的证据查看**：Markdown 报告"证据链"章节列出每张截图（可点击）+ 哈希前16位 + CAN↔弹窗延迟表；`reports/shots/` 下为全部步骤截图（含 PASS/FAIL 状态与断言详情文字）。

## 10. 自测结果（virtual闭环, --with-selftest）

```
用例总数: 10  通过: 10  失败: 0  (6条正常 + 4条自证)
IC报警弹窗-001~006  ✅  SELFTEST-NEG-001~003/CAL-001 ✅
截图证据 55张 哈希全一致 | 阴性对照 4/4 | 双源延迟最大30ms | 时钟误差1ms
verify_report.py 独立校验: ✅ 报告证据链完整可信
HTML报告 55张截图全部内嵌, OK键逻辑零残留
```

## 11. 报告格式（三种，同一份数据）

| 格式 | 文件 | 用途 |
|------|------|------|
| **HTML** | report_xxx.html | **日常查看**：自包含单文件（约1.2MB），浏览器直接打开，截图内嵌在每个用例步骤行正下方（点击放大），含汇总卡片/自证状态条/CAN帧记录 |
| Markdown | report_xxx.md | 版本库diff、评审批注 |
| JSON | report_xxx.json | 机器校验主格式，`verify_report.py` 五项独立复核的对象 |

> 注：OK键消除逻辑已于 2026-09-07 按需求移除（同步修订手工用例模板），弹窗消除仅由信号取消或显示时长到时驱动。

## 12. V3.0：多项目档案 / 多人共享台架 / 多实例部署

### 12.1 项目档案（多项目兼容）

所有"项目相关"数据从代码中抽离到 `projects/<项目ID>/`，新增项目无需改代码：

```
projects/registry.yaml              # 项目列表 + active(当前项目)
projects/xcmg_e20/project.yaml      # 徐工 E20(默认, storage_mode=legacy: 引用既有根目录 cases/reports/overrides + 内置 popup_db/can_matrix/ALIAS)
projects/<新项目>/
  project.yaml                      # 数据源开关/模块白名单(空=显示全部模块)/can覆盖/报告保留策略
  aliases.yaml                      # 信号别名:  别名: {signal: 真实信号, msg_id: '0x18F345D0'}
  matrix.json  dbc/active.dbc       # 上传的CAN矩阵 / DBC(持久化, 重启不丢)
  popup_rules.yaml                  # 弹窗规则(simulator用; 格式同 popup_db.POPUP_RULES)
  conversion.yaml                   # 可选: 转换规则(单位别名/阈值步长/步骤规则)
  cases/  cases/archive/  reports/  uploads/  overrides.yaml  runtime/
```

- 首次启动或 `python src/migrate_legacy.py` 自动登记默认项目 `xcmg_e20`（**不移动/不删除**既有数据；可重复执行）。
- GUI 顶部"项目"下拉切换当前项目，`＋` 新建项目；运行/排队中不可切换（其他浏览器下次轮询自动刷新）。
- 新项目接入流程：切换/新建项目 → 上传 CAN 矩阵(`.json` 或 `.xlsx`，表头自动识别) → 上传 DBC → 导入 xlsx 用例 → 查看"转换预检"补齐别名/DBC。
- 运行命令同样支持项目化：`python src/main.py --project xcmg_e20 --list`；不传 `--project` 时使用 registry 的 active 项目（旧命令行为不变）。

### 12.2 转换灵活性

- **别名/矩阵/DBC/弹窗规则**全部来自当前项目档案（`legacy` 项目等价于原内置数据）；新项目默认不继承 E20 任何数据。
- **伴随持续发送报文 (`background_tx`)**：`project.yaml` 中配置匹配规则，例如
  `background_tx: [{match: {module: IC常显, name_contains: 充电界面}, msgs: [MSG_18FFA0D0]}]`——
  导入 xlsx 时给匹配用例写入 `bg_msgs`，运行该用例时在步骤相关报文之外**全程持续发送**这些报文（按矩阵周期，如 0x18FFA0D0/CCU_NM 500ms，默认信号初值）；用例卡片显示"伴随持续发送: MSG_18FFA0D0"，日志打印 `本用例信号范围: ... (含伴随报文: ...)`。徐工项目默认已配置：IC常显"充电界面"9条用例全程发送网关NM报文 0x18FFA0D0。
- **报文超时/丢失自动模拟**：`报文超时＜1000ms` / `报文超时≥ 1000ms` / `报文超时＜TMsg_Cyclex10（1000ms）` 等步骤转为 `stop_tx` 停发报文——`＜` 阈值停发 0.6×阈值（不触发超时判定），`≥` 阈值统一停发 `max(阈值, 报文周期×15)+200ms`（保证报文缺失超过15个周期，避免停发时间不够导致步骤不通过）；报文选步骤内显式ID → 前提信号定义 → 本用例上一条tx报文兜底。
- **阈值写法自动换算**：`模拟发送CCU_ExtAmbT ＞ 85℃` 按信号 scale/offset/位宽换算成下一个可表示物理值（如 0.1 分辨率 → 85.1）生成真实 tx 步骤；`≥/＜/≤/>/</>=/<=` 均支持；单位不符或位宽无法表示则转人工并在预检中说明原因。
- **转换预检报告**：导入后返回/落盘 `runtime/precheck/precheck_<stamp>.json`，按原因统计（人工验证点 / 信号未注册 / 信号不唯一 / 阈值不可表示 / 单位不匹配 / 报文信号未定义降级），GUI 导入面板可展开查看明细，便于新项目快速补 DBC/别名。
- **导入归档**：新项目默认 `keep_snapshots: 1`，导入成功后旧 `imported_*.yaml` 自动移入 `cases/archive/`；临时用例集写到 `runtime/selected_*.yaml`，不再污染 `cases/`。

### 12.3 多人共享同一台架（运行归属 + 排队）

- 每个浏览器有唯一客户端ID(`X-Client-Id`)，启动测试的人为归属人(owner)。
- 运行中再次提交 → 进入 FIFO 队列（`config/server.yaml: queue.enabled/max_len`），当前测试子进程真正退出后才启动下一条（防止CAN设备冲突）；排队者可在页面取消自己的排队。
- 停止/步骤判定/用例判定仅归属人可操作，其他人返回 `NOT_OWNER`；管理员可传 `X-Admin-Token`（`--admin-token` 或 `IC_AUTOTEST_ADMIN_TOKEN`）强制操作。
- 运行/排队期间禁止导入、上传DBC/矩阵、修改信号修正、切换/新建项目（返回 409 `READ_ONLY_DURING_RUN`/`BUSY`）。
- **停止测试 = 断开CAN连接/释放接口**：运行中点"■ 停止"或用例级确认点"■ 停止测试"，子进程优雅退出并关闭ZLG设备（超时强杀，OS回收句柄）；**空闲时点"■ 停止"**同样有效——清理 `runtime/run_pids/` 中残留的测试进程与失效的ZLG占用标记（服务启动时、每次新运行前也会自动清理），确保下次点"▶ 运行"能重新打开CAN设备。
- **通过后自动下一条**：模块视图点单条用例 ▶ 或分组"运行"时，会把该用例及其后（同模块、按显示顺序）的用例一并放入本次运行（日志显示 `用例进度 i/N`）；用例级确认点"✓ 通过(下一条)"后自动开始下一条，"✗ 失败(下一条)"同样继续，"↻ 重试本条"重跑当前，"■ 停止测试"/停止按钮结束整批。主页"开始测试"本身即整批顺序执行。

### 12.4 多实例部署（多台架）

优先级：CLI 参数 > 环境变量 > `<data_root>/config/server.yaml` > 仓库 `config/server.yaml`。

```bash
python src/gui_server.py --port 8601 --data-dir D:\bench2_data --project my_proj
# 或: run_server.bat 8601 D:\bench2_data
# 启动页指定端口: 启动测试平台.html?port=8601
```

- 环境变量：`IC_AUTOTEST_HOST/PORT/DATA_DIR/PROJECT/ADMIN_TOKEN`。
- 同一数据目录默认只允许一个服务进程（`runtime/server.lock` 实例锁）；确需共享加 `--allow-shared-data`。
- 每个实例独立 `data_root` 时用例/报告/项目完全隔离；`--project` 固定项目后不可在页面切换。

### 12.5 免安装便携版（分发给其他人各自使用）

```bash
python -m pip install pyinstaller
python scripts/build_portable.py      # 生成 dist/IC_AUTOTEST_PORTABLE/ (约75MB)
```

- 产物：`IC_AUTOTEST_GUI.exe`（双击启动，自动开浏览器+控制台显示局域网地址）、`main/IC_AUTOTEST_MAIN.exe`（测试执行器，GUI自动调用）、`config/`、`projects/`、`cases/`（最新导入+内置用例）、`reports/`、`runtime/`、`使用说明.txt`。
- 目标电脑**无需安装 Python**；整个目录即数据目录（拷贝目录即可迁移/备份）；把目录压缩成 zip 发给对方解压后双击 exe 即可。
- 打包已剔除 cv2/numpy/pandas/PIL 等重型可选依赖（控制体积）：半自动人工判定、virtual 闭环、用例导入/DBC/矩阵上传、报告均可用；真机 OCR/template 全自动模式需在装有这些依赖的源码环境运行。
- 真机 ZLG 仍需安装周立功驱动（zlgcan.dll 默认找 E:\ZXDoc\ 或 E:\ZCANPRO\，可在 can_config.yaml 指定）。
- 多实例：`IC_AUTOTEST_GUI.exe --port 8601 --data-dir D:ench2_data`；首次运行若被 SmartScreen 拦截点"更多信息→仍要运行"。

### 12.6 性能与健壮性

- 用例索引内存缓存(`case_store.py`)，按文件 mtime/size + overrides 失效：`/api/modules` 首次 ~1.3s、之后 ~15ms；`/api/module-detail` ~15ms（原 1.2s）；`/api/cases` ~25ms（原 17s，且只扫当前项目有效用例源）。
- 日志缓冲按序号增量拉取（`log_next/log_reset`），缓冲溢出自动重载；页面隐藏时暂停轮询。
- 原子写（临时文件 + os.replace）用于用例 yaml、overrides、项目配置、注册表；上传文件名清洗、大小上限（`upload_max_mb`）。
- 报告保留：`project.yaml: report.retention.{keep_last,max_total_mb}`（0=不清理），超限时删除最旧 `report_*.{md,json,html}` 三元组及其未被引用的截图。
- 单元测试：`python -m unittest discover -s tests -v`

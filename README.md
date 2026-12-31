# IC_AUTOTEST 自动化测试框架

**文档编号**：AI-AUTO-IC-ALARM-001
**版本号**：V3.0（多项目档案 / Web GUI / 真机测试）
**日期**：2026-12-22
**适用项目**：`xcmg_e20`（徐工新能源 2.0 座舱域，当前 active）、`xeazon`（犀重智能座舱 26R5）；新项目通过项目档案接入，无需改代码
**依据**：E20 VP2.0.40 DBC / VP1.0.40 CAN 矩阵（126 报文 / 609 信号）+《YX-RD-TEST-002-03-03-XG-01 座舱域（徐工新能源2.0）…测试用例（高配）v3.7-20261218.xlsx》（24 sheet，1565 条，跳过 266 条“自动化=否”）

## 0.1 当前版本能力（V3.0，含 V2.1 真机支持）

在 V2.0 虚拟闭环基础上补齐真机测试链路，并升级为多项目、多人共享台架的平台；无硬件时全部可离线自测：

| 能力 | 文件 | 作用 |
|------|------|------|
| **Web GUI** | [src/gui_server.py](src/gui_server.py) + [src/web/](src/web/) | IC自动化测试平台（localhost:8600）：DBC/矩阵/xlsx 上传、项目切换与新建、CAN 连接管理、模块/用例视图、用例编辑覆盖、实时日志、历史报告与结果 xlsx 下载——详见 §3.0 |
| **面板工程（图形面板）** | [src/panel_store.py](src/panel_store.py) + [src/panel_runtime.py](src/panel_runtime.py) + [src/signal_catalog.py](src/signal_catalog.py) + [src/web/panel.js](src/web/panel.js) | 侧栏「🎛 面板工程」：对标 ZXDoc 面板仿真——工具箱 17 类控件（显示/输入/按钮/容器）、画布拖拽/框选/缩放/对齐/等距/撤销重做/复制粘贴/锁定、属性面板+对象查看器、**信号选择器**（按项目DBC/矩阵搜索）；设计 ⇄ 运行模式，运行态读写 CAN（`/api/panel/*`）。方案见 [docs/方案-面板设计.md](docs/方案-面板设计.md) |
| **xlsx用例导入** | [src/xlsx_importer.py](src/xlsx_importer.py) | 解析多 sheet xlsx → 框架步骤（项目别名/矩阵/DBC 信号兜底），按“自动化=否”过滤，步骤去重，用例 ID 取“用例唯一标识符”，`≠`/`= =` 等写法归一，无定义 tx 降级人工；生成 `cases/imported_*.yaml`、转换预检报告并归档旧快照 |
| **结果回填** | [src/xlsx_report.py](src/xlsx_report.py) | 运行结束后将上传的测试用例 xlsx 拷贝一份并把 P/F 回填到这份拷贝（原上传 xlsx 不改动），输出为 `projects/<id>/reports/report_<时间戳>_cases.xlsx`（含“测试结果明细”sheet），可从历史报告表下载 |
| **UDS 配置字下发** | [src/uds_config.py](src/uds_config.py) | 参考 ZCANPRO UDS 诊断：上传诊断调查表自动生成可写配置字 DID 列表；导入/导出 `.zuds` 配置字文件；GUI 勾选后通过 ISO-TP 0x2E 下发；用例前提涉及配置字时弹窗提示测试员选择下发，再继续执行用例 |
| **多项目档案** | [src/project_profile.py](src/project_profile.py) + [projects/](projects/) | 数据源、模块白名单、弹窗规则、转换规则、报告保留策略全部项目化；`registry.yaml` 已注册 `xcmg_e20` / `xeazon` |
| **CAN 会话与排队** | [src/can_session.py](src/can_session.py) + [src/run_manager.py](src/run_manager.py) | GUI 独立连接/断开 CAN；运行前释放已有连接、结束且队列空时（宽限期后）自动重连；多人共享时 FIFO 排队、归属人判定、通道占用失败自动换新进程重跑（退避覆盖ZLG固件自愈窗口） |
| **ZLG CAN后端** | [src/zlg_interface.py](src/zlg_interface.py) | 周立功多型号适配（USBCANFD-200U/100U/MINI、USBCAN-2E-U、USBCAN2，共 7 个接口名）：ctypes 直调 zlgcan.dll，支持经典 CAN 与 CANFD；真机已验证收发 |
| **cluster采集源** | [src/cluster_capture.py](src/cluster_capture.py) | 仪表Linux内部抓屏：adb→telnet→dd fb0→NFS→adb pull 链路真机验证可用（写入彩条可完整读回）。⚠️当前Kanzi HMI走GPU scanout不写fb0故平时黑屏，BSP开放fbdev镜像后零改动生效——见向导§0.1 |
| 画面采集层 | [src/ui_capture.py](src/ui_capture.py) | 四源抽象：`screen`(mss屏幕)、`camera`(HDMI采集卡UVC)、`cluster`(仪表内部抓屏)、`image`(静态图回放——离线调试真机代码路径) |
| 真机检测器 | [src/popup_detector.py](src/popup_detector.py) | OCR模式接入**弹窗文字池匹配**（画面文字 vs 弹窗规则相似度，杜绝"整屏有字=有弹窗"误报）；模板模式多尺度匹配+真机E1取证 |
| IGN电源层 | [src/ign_power.py](src/ign_power.py) | P类用例电源切换4种适配：manual(人工确认)/relay(USB串口继电器)/psu(程控电源SCPI)/can(CAN控电源柜) |
| 准备工具 | [src/prepare_templates.py](src/prepare_templates.py) | `--calibrate`采集校准 → `--templates`CAN触发+人工框选截模板 → `--verify`模板置信度自检 |
| 真机预检 | `--check-bus` | 三项预检：CAN收发 + 画面采集 + IGN适配器，一次命令验完（`simulator` 模式跳过采集项） |
| 冒烟用例 | [cases/smoke_real.yaml](cases/smoke_real.yaml) | 真机第一条用例：CAN→弹窗→文字→时长→取消→重显 全链路 + 真机阴性对照（真机ZLG卡上7/7 PASS） |
| 自证用例 | [cases/selftest_negative.yaml](cases/selftest_negative.yaml) | 阴性对照3条+时钟校准（补齐V2.0缺失文件） |

```bash
# 真机一键流程（详见 §8.1；无采集卡时推荐半自动起步）
python src/main.py --interface zlg --channel 0 --manual --case-confirm --case smoke_real
python src/prepare_templates.py --calibrate        # ① 采集校准（全自动模式才需要）
python src/main.py --interface zlg --channel 0 --check-bus   # ② 三项预检
python src/main.py --interface zlg --channel 0 --ui ocr --case smoke_real --with-selftest   # ③ 冒烟+自证
python src/main.py --interface zlg --channel 0 --ui ocr --with-selftest   # ④ 全量
```

## 0. V2.0 历史：内置用例生成（legacy）

当前 xcmg_e20 项目仍保留这套内置用例；日常新增用例请走 GUI 的 xlsx 导入（§3.0 / §12.2）。

```
徐工IC报警弹窗测试用例_新.xlsx (222条) ─┐
                                        ├─ generate_from_xlsx.py ──▶ popup_db.py (34报文/111规则)
E20 CAN矩阵xlsx ──▶ can_matrix_parser.py ─┘                        └─▶ cases/auto_*.yaml (222条)
         (现矩阵 126报文/609信号, Intel位序)                                 │
                                                              main.py 闭环执行
                                                                        ▼
                                              reports/ HTML+MD+JSON + 证据链 + 失败分析
```

```bash
# 一键重生成内置用例（遗留流程；xlsx 更新后日常使用 GUI 导入即可）
python src/can_matrix_parser.py     # CAN矩阵xlsx → src/can_matrix.json
python src/generate_from_xlsx.py    # 用例xlsx → popup_db.py + cases/auto_*.yaml + 覆盖报告
python src/main.py --case auto_     # 全量222条内置闭环
```

生成产物质量报告（由 V2.0 内置流程生成，`projects/<id>/reports/` 不入库，当前仓库未保留）：
- `projects/<id>/reports/signal_coverage.md` — 53信号核对（矩阵精确命中21 / 别名映射39 / 默认布局25）+ **用例数据冲突清单**
- `projects/<id>/reports/failed_cases_analysis.md` — 全量闭环失败用例分类（均属xlsx数据缺陷/写法歧义，非框架缺陷）

---

## 1. 框架概览

两种入口：`Web GUI`（推荐日常使用，浏览器操作项目/用例/运行）与 `CLI`（脚本化、无人值守）。两者共用同一套用例与执行引擎。

通过 **CAN 触发（默认 500kbps）自动模拟发送** 报文信号，自动验证弹窗的：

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
                  reports/ HTML+MD+JSON + 结果xlsx + 证据链
                                      ▲
              Web GUI(src/gui_server.py) / CLI(src/main.py)
              + projects/<id> 决定数据源、模块白名单与弹窗规则
```

## 2. 目录结构

```
IC_AUTOTEST/
├── config/
│   ├── can_config.yaml        # CAN/采集源/检测模式/IGN/时序容差 全部可配
│   ├── server.yaml            # GUI 端口/数据目录/队列/上传大小/报告保留兜底
│   └── signal_overrides.yaml  # GUI ✎ 修改后的步骤/期望/模拟信号覆盖
├── src/
│   ├── main.py                # CLI 主入口（--case/--interface/--project/--cases-file 等）
│   ├── gui_server.py          # Web GUI 服务（Python 标准库 http.server，零 Web 框架依赖）
│   ├── web/                   # index.html / app.js / app.css 前端界面
│   ├── can_interface.py       # CAN 发送层：virtual/pcan/kvaser/vector/socketcan
│   ├── zlg_interface.py       # ZLG 直调 zlgcan.dll：FD / 经典 CAN 多型号
│   ├── can_session.py         # GUI 的 CAN 连接会话（连接/断开/运行交接/自动重连）
│   ├── run_manager.py         # 运行归属、FIFO 排队、优雅停止、失败自动重跑
│   ├── ui_capture.py          # 画面采集：screen/camera/cluster/image 四源
│   ├── cluster_capture.py     # 仪表 Linux 内部抓屏（adb/telnet/fb0/NFS）
│   ├── popup_detector.py      # 弹窗检测：simulator(闭环)/ocr(真机)/template(真机)
│   ├── ign_power.py           # IGN 电源控制：manual/relay/psu/can 四适配
│   ├── prepare_templates.py   # 真机准备工具：采集校准/模板截取/模板验证
│   ├── project_profile.py     # 多项目档案：数据源/白名单/规则/保留策略
│   ├── case_store.py          # 用例索引缓存、模块视图、临时用例集
│   ├── conversion.py          # 别名/矩阵/DBC/阈值写法转换
│   ├── xlsx_importer.py       # xlsx 多 sheet 导入、预检、归档
│   ├── xlsx_report.py         # 拷贝上传用例xlsx并回填结果 → 生成测试用例报告 xlsx
│   ├── dbc_importer.py        # DBC 解析与用例交叉验证
│   ├── can_matrix_parser.py   # CAN 矩阵 xlsx → JSON
│   ├── can_matrix.json        # V2.0 内置流程矩阵解析产物（勿手改）
│   ├── audit_matrix.py        # 信号↔矩阵一致性审计（用例/运行定义 vs matrix.json）
│   ├── migrate_legacy.py      # 首次启动登记默认项目 xcmg_e20（不移动既有数据）
│   ├── telnet_probe.py        # 集群 telnet 探测辅助（开发期工具）
│   ├── generate_from_xlsx.py  # V2.0 内置用例生成器（legacy）
│   ├── popup_db.py            # 内置弹窗库（自动生成，勿手改；新项目用项目档案 popup_rules.yaml）
│   ├── runner.py              # 用例引擎：N/A/P/C 类步骤原语 + 三项断言
│   ├── evidence.py            # E1~E4 证据链与哈希
│   ├── html_report.py         # 自包含单文件 HTML 报告
│   ├── verify_report.py       # 独立五项报告复核
│   ├── signal_overrides.py    # GUI 覆盖项读写
│   └── runtime.py             # 路径解析、原子写、锁与实例锁、报告清理
├── projects/
│   ├── registry.yaml          # 项目列表 + active（当前 xcmg_e20）
│   ├── xcmg_e20/              # legacy 模式：引用根 cases/uploads + 内置数据；报告在 xcmg_e20/reports/
│   └── xeazon/                # project 模式：项目内自带 DBC/矩阵/用例/规则
├── cases/                     # auto_*.yaml（内置 222 条）、imported_*.yaml（GUI 导入）、
│                              # smoke_real.yaml（真机冒烟）、selftest_negative.yaml（自证）
├── templates/                 # 模板图（--templates 截取后生成，当前尚未生成）
├── uploads/{cases,dbc,matrix}/# 按类型保存的上传原件（按需创建）
├── projects/xcmg_e20/reports/ # 测试报告统一存项目目录: HTML/MD/JSON/结果xlsx + shots/ + can_trace.trc
├── scripts/build_portable.py  # 免安装便携版打包
├── cluster_side/drm_grab.py   # 集群端 DRM 抓屏实验脚本（仪表侧辅助）
├── tests/test_core.py         # unittest 回归测试（25 类 / 51 用例）
├── dist/IC_AUTOTEST_PORTABLE/ # 打包产物（约 96MB）
├── run_server.bat             # 多实例启动示例
├── HDMI采集卡接入向导.md      # 画面采集硬件接入与排障
└── README.md
```

## 3. 快速开始

### 3.0 GUI 界面（IC_AUTOTEST 自动化测试平台，推荐日常使用）

```bash
python src/gui_server.py        # 启动后自动打开浏览器 http://localhost:8600
python src/gui_server.py --port 8601 --data-dir D:\bench2_data --project xcmg_e20
python src/gui_server.py --stop  # 优雅停止（停止测试→断开 CAN→释放锁）
```

零依赖（纯 Python 标准库，无 Web 框架）。页面功能：

| 功能 | 说明 |
|------|------|
| **项目与数据源** | 顶栏项目下拉切换/`＋` 新建项目（运行或排队中禁止切换）；主页三个独立上传框：`📄 DBC 文件上传`（信号比对基准）、`📊 CAN 矩阵上传`（.json/.xlsx 表头自动识别）、`📂 测试用例导入`（.xlsx 多 sheet → `cases/imported_*.yaml`）；导入后提示导入条数、跳过（含“自动化=否”）、自动操作/人工点、归档份数，并可展开“转换预检”明细 |
| 运行配置 | CAN 接口 `zlg / zlg_2eu / zlg_usbcan2 / virtual`、**协议 CAN/CAN FD**、**仲裁域波特率**（参照 ZCANPRO 预设 1M/800k/500k/250k/125k/100k/50k，可自定义 kbps）与**采样点%**（支持 70/75/80/85/87.5/90 等主流值）、**高级参数折叠区**（CANFD 标准 ISO/非ISO、**CANFD 加速 BRS 是/否**、**数据域波特率** 500k/1M/2M/3M/4M/5M 或自定义、数据域采样点%）、通道、模式（半自动/全自动模拟闭环/全自动 OCR），下方实时显示配置摘要（如 `CAN FD · ISO · 仲裁 500kbps@80% · 数据 2Mbps@80% · BRS 开`）；经典设备自动锁定为 CAN；CANFD 参数无需先切协议（修改任一 CANFD 项会自动切换为 CAN FD），加速=否时数据域=仲裁域；`🔌 连接` / `⏻ 断开` 独立管理 CAN 会话（运行中点击“断开”即停止测试并释放设备），状态行显示连接结果，失败不弹阻塞框并可 `⟳ 重试上次运行` |
| 运行入口 | 顶栏 `📋 全部功能` 或“仪表功能”模块按钮进入模块视图；模块视图 `▶ 运行该模块全部`、用例卡片 `▶ 运行本组(N)` / 单条 `▶`；主页无“开始/停止”按钮 |
| **用例级确认（半自动模式）** | 每条用例执行后弹确认框 → `✓ 通过(下一条) / ✗ 失败(下一条) / ↻ 重试本条 / ■ 停止测试`，弹窗用虚线箭头指向对应用例卡片并高亮/自动滚动；**弹窗期间暂停CAN周期发送（停止自动测试），判定提交后恢复** |
| 步骤级确认 | 半自动下步骤验证逐条人工判定：`✓ 符合 / ✗ 不符合 / → 跳过` |
| **模块/用例视图** | 每条用例独立卡片，显示分组/变体、case_id、等级/类型/步数、前提/信号/伴随持续发送/弹窗文案、三列步骤与期望（序号 / 测试步骤 / 期望结果）；支持搜索；`✎` 可编辑步骤/期望/模拟信号（保存修改写入 `config/signal_overrides.yaml`，project 模式为 `projects/<id>/overrides.yaml`；可“恢复默认”，卡片显示“已修改”） |
| 实时日志 / 历史报告 | 顶栏 `📜 运行日志` 打开日志视图：实时日志每秒增量刷新、着色；历史报告表列“时间/通过/模式/接口/结果xlsx”，点行打开 HTML，`📊` 下载 `report_<时间戳>_cases.xlsx` |
| 启动入口 | 源码版 `python src/gui_server.py`；便携版双击 `IC_AUTOTEST.exe`（单 exe，内含测试执行器）或 `启动测试平台.bat`；服务启动后浏览器自动打开 `http://127.0.0.1:8600` |
| 局域网共享给同事 | 台架主机运行服务后，控制台会打印 `局域网访问: http://<本机IP>:8600`，把该地址直接发给同事浏览器打开即可（首次需在主机放行防火墙 TCP 8600） |
| **主题切换** | 页面右上角 `🌙 深色` / `☀ 浅色` 一键切换两套主题（深灰/白色），选择保存在浏览器 localStorage，刷新后保持 |
| **客户端与提示** | 每个浏览器带 `X-Client-Id` + `X-Client-Name`（运行归属/排队归属显示）；连接/运行错误显示顶部红色横幅，可 `✕ 忽略` 手动关闭；项目信息行显示当前 DBC/矩阵 的报文/信号统计；导入含白名单外模块时给出提示（切换项目或补白名单后可见） |

对应的命令行等价：`python src/main.py --interface zlg --channel 0 --manual --case-confirm --cases-file runtime/<项目ID>/selected_xxx.yaml`（GUI 将当前用例集写入 `runtime/<项目ID>/selected_*.yaml` 再调用 CLI；`--case-confirm` 判定 p=通过/f=失败/r=重试/s=停止）。

### 3.0.1 面板工程（图形面板 / 控件组态 + 运行模式）

侧栏「🎛 面板工程」对标 ZXDoc `仿真→面板仿真`：设计态把控件拖到画布并绑定项目 DBC/矩阵信号；切到「▶ 运行」后按报文周期向总线写信号、并实时回显信号值。数据存 `projects/<id>/panels/<panel_id>.json`（+ `panels/assets/` 图片）。

| 区域 | 能力 |
|------|------|
| 顶栏 | 面板下拉选择、**＋ 新建工程 / 📂 打开工程(.zcp/.zpo/.json) / 💾 另存为…(.zcp/.zpo 到指定路径)**、✎重命名 / ⧉复制 / 🗑删除；↶撤销 / ↷重做（50 步）/ 💾保存（Ctrl+S，编辑后自动保存）/ ▶运行 ⇄ ■停止运行 |
| 工具箱（17 类控件） | 显示：静态文本、数值显示、LED 指示灯、仪表盘、进度条、图片；输入：开关、滑动条、输入框、下拉框；按钮：按钮、触发按钮、状态按钮、单选组、复选框；容器：分组框、选项卡 |
| 画布 | 拖入 / 点击添加；移动（拖动、方向键 1px、Shift=网格）；8 手柄缩放；框选多选（Shift/Ctrl 加选）；网格吸附 + 对齐辅助线；**双击控件 = 关联信号**（命中容差 ±10px，控件边缘/间隙也可双击）；**右键菜单**：关联信号…、替换首个信号…、清除全部绑定、复制/粘贴、锁定、置顶/置底、**🗑 删除该控件**（只删被右键的控件）；工具栏：左/中/右/顶/中/底对齐、水平/垂直等距、复制/粘贴/剪切/删除、锁定/解锁、置顶/置底、🔗关联信号、网格开关、缩放 40~200%（Ctrl+滚轮）；页签（多页 + 新增/删除页） |
| 属性面板 | 名称/位置/大小/层级、**信号绑定（支持一个控件关联多个 DBC 信号）**：绑定列表逐条显示信号名/报文/方向（只读/只写/读写），`＋ 添加信号` 继续追加、点击信号名替换、`✕` 移除、清除全部；**每条绑定可在「备注」框填写中文/英文名称说明**（如 `车外温度 Ambient Temp`，最长 60 字，随绑定保存 `label` 字段；对象查看器/控件悬浮提示/右键菜单/选择器均显示备注）；按控件类型的属性（范围/单位/步长/文字/颜色/字号…）；**LED/图片的「值表」在信号选择器内选**（见「信号选择器」行，属性面板不再显示值表编辑器）；**按钮/触发按钮支持「序列触发」**（`sequence: 4,5` + `interval_ms`，点一次按序写多个值）；未选中时显示画布宽高/网格/吸附。**运行态写值时把该控件所有可写绑定一次请求同时下发（多信号同时发送，跨报文也可）**；**画布下方有「📤 操作记录」区**：运行态每次操作控件发出信号后记录 `时间 · 控件名 · 信号 = 值`（带值表标签），最新在上，可清空/收起；**运行模式还弹出右下角浮动小窗「📤 发送信号」**（可拖动/收起/清空/**四边+四角拖拽调整大小**；**只显示当前操作的那个控件的记录**，标题显示控件名），退出运行模式自动隐藏；**运行态点击只读控件（如只读 LED）会弹出提示**「该控件只读，把方向改为 只写/读写 即可发送」；**LED 绑定改为可写后点击按值表循环发送** |
| 对象查看器 | 当前页控件列表（类型图标/名称/绑定信号），点击选中；未绑定标注为「未绑定」 |
| 信号选择器 | **信号目录来自「资源准备」中上传的 DBC**（`dbc/active.dbc`，按项目隔离；未上传 DBC 才退回矩阵/内置）；标题显示 `项目名 · DBC: 原始文件名`；搜索报文名（含 DBC 报文名，如 `IDCU_TCO1`）/信号名/ID；鼠标悬停预览位布局/scale/offset/单位/范围/值表；**带 DBC 值表的信号行右侧有「值」按钮**（如 `0~3 ▾`）：点击展开该信号的值列表，复选需要的值（全选/清空），勾值会自动勾选该信号，关联后直接写入 LED/图片的值表（含该信号的 `msg/signal`）；选择后自动按信号元信息初始化范围/单位/值表 |
| 运行模式 | **与工作台共用同一条 CAN 连接**（服务端 `CanSession`）：面板顶栏显示 `● CAN 已连接: 接口 通道N` / `○ CAN 未连接(与工作台共用)` + `🔌 连接CAN/⏻ 断开CAN` 按钮（连接沿用工作台「运行配置」的接口/通道/协议/波特率），任一处连接/断开另一处同步；点「▶ 运行」时若未连接会先按工作台配置自动连接；工作台断开 CAN 或测试运行占用时面板运行态自动停止/暂停，测试结束自动恢复。运行态顶部状态条显示 `● 运行中 · 占用人 · 发送报文 N 条 · 正在发送: ...`；可写控件（滑动条/开关/按钮/触发/状态按钮/单选/复选/输入框/下拉）写值（物理值按 min/max 钳位，无范围按位宽）；只读控件实时回显总线解码值（LED 按值表变色、开关/数值/仪表盘/进度条/下拉/单选同步）；「■ 停止运行」停发全部报文；单客户端租约（他人只读） |

**后端接口**（`gui_server.py`）：`GET /api/panel/list|get?id=|catalog|run/state?since=`、`POST /api/panel/save|export|import|delete|duplicate|run/start|run/stop|run/write|run/stop_tx|asset`；静态资源 `/panel.js`、`/panel.css`、`/api/panel/asset/<name>`。`/api/panel/run/write` 支持单信号 `{msg,signal,value}` 与多信号 `{items:[{msg,signal,value},...]}`（同时写：先整体校验，任一信号未定义则整体拒绝；ZLG 持有进程走 `tx_set_many` 一条命令、同一时刻生效）。控件文档为 `bindings:[{msg,signal,mode,label?}]`（兼容旧 `binding` 单对象；最多 32 个/控件，同信号去重；`label` 为可选备注，最长 60 字）。
**工程文件**：`.zcp` / `.zpo` 均为 JSON 文本（`{magic:"ic_autotest_panel_project", format:"zcp|zpo", version:1, exported_at, panel:{...}}`，与 ZXDoc `.zcp` 同为 JSON 文本格式）。`POST /api/panel/export {panel, path, format}` 写到指定路径（绝对路径；相对路径相对数据根；填目录则自动 `<工程名>.zcp`；`format` 缺省按扩展名；写入失败返回 403 说明原因）。`POST /api/panel/import`（multipart 上传 `.zcp/.zpo/.json`）→ 作为新工程导入（重名自动加序号），兼容 ZXDoc `.zcp`（`subWindows[].windowType=="Panel Window"` 的 `panelControls`，typeName 映射到本平台控件类型、信号置未绑定）。「另存为」对话框带**本机文件夹浏览器**：`GET /api/panel/fs?path=` 列出磁盘/目录（只列子文件夹），前端 `📁 浏览…` 可选任意磁盘目录后「✓ 选此文件夹」回填保存路径。
**代码**：`signal_catalog.py`（信号目录+位编解码）、`panel_store.py`（文档规范化/CRUD/工程导出导入）、`panel_runtime.py`（运行态写值/回读/租约）、`live_bridge.py`（帧解码，面板/曲线共用）、`can_holder.py`（持有多进程协议新增 `tx_sync/tx_set/tx_stop/rx_poll`）、`can_session.py`（`live_sync/live_write/live_stop/live_read`）、`can_interface.py`（`register_message` 默认停发、`external_tx/external_stop/external_rx_poll`）、`zlg_interface.py`（收发互斥锁 + `receive(timeout_ms=0)` 非阻塞）。
**测试**：`python -m unittest tests.test_panel -v`（信号编解码/面板存储/多绑定/备注/工程导出导入/运行态 virtual 全链路/holder 子进程协议）。

### 3.1 命令行

```bash
# 基础依赖（导入/报告/DBC/图片采集）
pip install python-can pyyaml openpyxl cantools pillow
# 真机画面采集(screen/camera/cluster): pip install mss numpy
# 真机 OCR 检测: pip install opencv-python pytesseract numpy   # + 安装Tesseract并含chi_sim中文包
# 真机 template 检测: pip install opencv-python numpy
# IGN继电器/程控电源: pip install pyserial
# 模板截取(人工框选): tkinter（Python 自带；Linux 需 python3-tk）
```

`src/main.py` 参数：`--case <子串>`、`--interface`、`--channel`、`--bitrate`、`--dbitrate`（传值即 CANFD 模式）、`--protocol can|canfd`、`--canfd-standard iso|noniso`、`--brs/--no-brs`（CANFD 加速）、`--abit-sample`、`--dbit-sample`（采样点 1~100%）、`--ui simulator|ocr|template`、`--list`、`--loop N`、`--selftest`、`--with-selftest`、`--manual`、`--case-confirm`、`--check-bus`、`--project <ID>`、`--data-dir`、`--run-id`、`--cases-file`。
`src/gui_server.py` 参数：`--host`、`--port`、`--data-dir`、`--project`、`--admin-token`、`--allow-shared-data`、`--no-browser`、`--stop`、`--stop-wait`。
`src/prepare_templates.py` 参数：`--calibrate`、`--templates`、`--triggers <弹窗文字或规则键子串>`、`--all`、`--verify`。
`src/migrate_legacy.py` 参数：`--data-dir`、`--dry-run`（只检查不写盘）。
`src/audit_matrix.py [用例yaml]`：审计用例/运行定义与 `matrix.json` 的一致性（报文ID、位宽、物理范围、未定义信号），退出码 1 表示存在不一致。

```bash
# 无硬件闭环自测（virtual CAN + 模拟IC，验证框架本身）
python src/main.py
python src/main.py --with-selftest       # 交付推荐：正常用例 + 自证用例

# 列出用例 / 按项目与文件过滤
python src/main.py --list
python src/main.py --project xeazon --list
python src/main.py --case auto_3_1       # 内置用例 auto_3_1.yaml
python src/main.py --cases-file cases/imported_20261222_113114.yaml

# 真机半自动模式（推荐起步: 无需画面采集, 测试员看实机屏人工判定）
#   框架自动: CAN信号模拟/报文停发恢复/IGN时序/步骤推进
#   测试员:   每个验证步骤控制台 y/n 确认(期望结果已打印), 120s超时=n
python src/main.py --interface zlg --channel 0 --manual --case smoke_real
python src/main.py --interface zlg --channel 0 --manual --case auto_    # 内置全量
python src/main.py --interface zlg --channel 0 --manual --case-confirm --case imported  # 用例级确认

# 真机全自动模式（需画面采集就绪后）:
python src/prepare_templates.py --calibrate              # ① 采集校准
python src/main.py --interface zlg --channel 0 --check-bus   # ② 三项预检(CAN+采集+IGN)
python src/main.py --interface zlg --channel 0 --ui ocr --case smoke_real --with-selftest   # ③ 冒烟+自证 → 通过后全量

# 真机运行（ZLG + OCR识别屏幕弹窗）
python src/main.py --interface zlg --channel 0 --ui ocr --with-selftest

# 真机运行（模板匹配模式）
python src/main.py --interface zlg --channel 0 --ui template

# 经典 CAN 老设备 / CANFD / 整套循环3轮（压力）
python src/main.py --interface zlg_2eu --channel 0 --bitrate 500000 --manual --case smoke_real
python src/main.py --interface zlg --channel 0 --dbitrate 2000000 --ui ocr --with-selftest
python src/main.py --loop 3
```

## 4. 用例与手工模板的映射

手工模板 5 类测试点 → 自动化步骤原语（**OK键消除逻辑已移除**，弹窗消除统一为信号取消/时长到时）：

**两种执行模式**：
- **全自动**（默认）：信号模拟+画面检测+断言全自动化（需画面采集：camera/ocr/template）
- **半自动 `--manual`**：框架只负责**信号模拟与步骤时序**（tx/stop_tx/resume_tx/ign/wait 自动执行），验证类步骤转控制台人工确认（打印期望结果 → 测试员看实机仪表屏 y/n 判定，120s 超时=n）。**无需任何画面采集**——Kanzi scanout 限制/无采集卡都不影响，真机测试可立即开展；报告 `ui_mode=manual`，人工判定记入步骤明细。**判定弹窗（步骤级 符合/不符合、用例级 通过/失败）出现时暂停 CAN 周期发送（停止自动测试，总线静默、指示灯不再被持续驱动），提交判定后自动恢复发送**。

| 手工用例类型 | 自动化时序（op原语） |
|-------------|---------------------|
| N类 基准触发 | `tx` → `verify_popup`(文字+3s) → `tx`(取消值) → `verify_disappear` → `tx`(重触发) → `verify_popup`(重显) |
| A类 信号丢失 | `tx` → `verify_popup` → `stop_tx`(<阈值) → 验证保持 → `stop_tx`(≥阈值) → 验证消失/跛行仍显示 → `resume_tx`+`tx` → `verify_popup`(恢复) |
| P类 IGN切换 | `tx` → `verify_popup` → `ign_off` → `wait` → `ign_on` → `verify_popup`(重显) |
| C类 配置字 | `tx`配置字+`tx`触发 → `verify_popup` / 配置字非匹配值 → `verify_no_popup` |
| 专项/压力 | `--loop N` 循环 + 步骤原语自由组合 |

**断言输出格式与模板期望结果对齐**：`提示"{弹窗文字}"{显示时长}` / `取消弹窗` / `保持弹窗显示` / `不显示弹窗`。

## 5. CAN 报文定义扩展

内置弹窗库 [popup_db.py](src/popup_db.py) 由 `generate_from_xlsx.py` 自动生成（34 报文/111 规则），**请勿手改**；新项目在 `projects/<项目ID>/popup_rules.yaml` 中按同样结构追加弹窗规则，legacy 项目可复用内置库：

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

> 信号 `start_bit/length` 请以项目 CAN 矩阵/DBC 为准修改（当前为模板示例布局）。GUI 导入 xlsx 时也可直接用上传的 DBC/矩阵做信号→报文兜底与交叉验证。

## 6. 真机接入要点

1. **CAN 硬件**：`config/can_config.yaml` 改 `interface: zlg`（或命令行 `--interface`），默认 500kbps；老设备用 `zlg_2eu`/`zlg_usbcan2`（经典 CAN，仅支持时序表内的固定波特率）；CANFD 传 `--dbitrate`（1/2/4/5 Mbps，8M 会 StartCAN 失败）或在 GUI 选择协议 CAN FD，并可选 `--canfd-standard noniso`、`--no-brs`（数据域=仲裁域）、`--abit-sample/--dbit-sample` 采样点；
2. **画面采集**（四选一，`ui_check.capture.source` 配置，可用 `prepare_templates.py --calibrate` 确认）：
   - `screen` — 仪表 HDMI 输出 → 采集卡 → 以"扩展屏"方式接入测试机，mss 抓指定显示器（`capture.monitor`：1=主屏、2=副屏/采集卡扩展屏，默认 1）；或远程桌面场景直接抓屏；
   - `camera` — HDMI采集卡/UVC相机枚举为摄像头，`camera_index` 按实际枚举试 0~3（不同机器差异较大，当前配置默认 0）；
   - `cluster` — 仪表 Linux 内部抓屏（adb→telnet→dd fb0→NFS→adb pull）；当前 Kanzi HMI 走 GPU scanout，fb0 抓黑屏，仅作预留链路；
   - `image` — 静态图回放，不接硬件即可调试 OCR/模板 检测代码路径；
3. **弹窗识别**：`--ui ocr`（**弹窗文字池匹配**：画面文字与当前项目弹窗规则的文字做相似度比对，≥0.75 才判弹出——车速/时间等常显文字不会误报）或 `--ui template`（先 `prepare_templates.py --templates` 截模板）；
4. **IGN 电源**：P类用例 `ign_off/ign_on` 由 [ign_power.py](src/ign_power.py) 驱动——`manual`(控制台人工确认)/`relay`(USB串口继电器, **COM口自动探测**)/`psu`(程控电源SCPI)/`can`(CAN控电源柜)，`ign.enabled: true` 启用。`relay` 支持 `protocol: ascii`(指令 `A<通道><动作>T`：A11T=继电器1开/A10T=继电器1关/A21T=继电器2开/A20T=继电器2关，模块应答 `OUT<通道> ON/OFF` 并校验)、`ab`、`modbus`；`ign.relay.channel` 选通道(KL15 默认接继电器2)，`port: auto` 逐个串口试发“关”指令探测继电器口；GUI 运行配置区有「IGN 电源 (KL15) 串口继电器」面板：串口/通道/指令 + `🔍 检测继电器` / `🔌 IG ON` / `⏻ IG OFF` / `💾 保存`（保存到 `config/can_config.yaml`）；ign 动作失败时步骤判 FAIL 并在 detail 写明原因；
5. **OCR时序补偿**：真机OCR单帧识别 ~80-300ms，框架自动放宽容差（duration_tolerance→800ms、popup_settle→800ms），启动日志会打印补偿明细；
6. **结果回填**：运行结束后把上传用例 xlsx 拷贝一份并回填 P/F 列, 生成 `projects/<id>/reports/report_<时间戳>_cases.xlsx`（原上传 xlsx 不改动，见 §11）。

## 7. 时序判定配置（config/can_config.yaml → timing）

| 参数 | 默认 | 说明 |
|------|------|------|
| popup_settle_ms | 300 | 触发后等待弹窗出现的窗口（真机 OCR 自动放大到 800） |
| popup_max_latency_ms | 200 | CAN→弹窗显示延迟上限（规范） |
| popup_duration_ms | 3000 | 标准显示时长 |
| duration_tolerance_ms | 400 | 时长容差（真机 OCR 自动放大到 800） |
| cancel_propagate_ms | 300 | 取消值→弹窗消失的窗口 |
| recover_window_ms | 500 | 信号恢复后弹窗重现的窗口 |
| bus_off_recover_ms | 150 | 总线 off 后恢复发送的等待 |
| step_interval_ms | 500 | 用例步骤间等待（每条步骤执行间隔0.5s，给实机响应/测试员观察每步效果） |
| confirm_after_ms | 1500 | 点击通过/失败等人工判定后等待1~2s再执行下一条用例/步骤 |

CAN 超时阈值由 [can_interface.py](src/can_interface.py) 的 `timeout_threshold_ms()` 按模板规则推导：<50ms→500ms，50~499ms→cycle×10，500~1999ms→5000ms，≥2000ms→cycle×5（`config/can_config.yaml` 的 `timeout_policy` 段为预留说明，当前引擎未读取）。同文件还含 `sound_signals`（报警音蜂鸣请求信号，预留）与 `report`（报告目录、截图、CAN 日志开关）配置。

> 注：执行引擎当前实际读取上表中的 `popup_settle_ms`、`duration_tolerance_ms`、`step_interval_ms`、`confirm_after_ms`、`bus_off_recover_ms`（另有 OCR 模式自动放大 settle/容差）；`popup_max_latency_ms`、`popup_duration_ms`、`cancel_propagate_ms`、`recover_window_ms` 为规范期望值/预留项。

## 8. 真机接入流程

### 8.1 硬件接线方案（两种，按台架条件选）

> **画面采集硬件未接入时的完整准备**：见 [HDMI采集卡接入向导](HDMI采集卡接入向导.md)
> （硬件选型/接线/一行配置/验证流程/画面质量排查。软件链路已全部预验证就绪。）

```
CAN: 周立功 USBCANFD-200U（本项目真机卡, interface=zlg）✅已接入验证
     CAN_H/CAN_L/GND ↔ 被测IC仪表CAN口, 总线两端120Ω终端电阻
     ZLG卡走ctypes直调zlgcan.dll(E:\ZXDoc\zlgcan.dll), 无需python-can后端
     其它可选型号: USBCANFD-100U/MINI(经典CAN或CANFD)、
                   USBCAN-2E-U / USBCAN2(仅经典CAN)

画面（HDMI采集卡, USB3.0口）:
  仪表HDMI输出 → USB3.0 HDMI采集卡(MS2109/MS2130, UVC枚举为摄像头)
  → capture.source=camera + camera_index 按枚举试 0~3
  （若无采集卡, 推荐 --manual 半自动；也可用 capture.source=image 静态图回放离线验证检测链路）

IGN(可选): USB继电器串接IGN回路 → ign.type=relay；程控电源 → ign.type=psu
```

**ZLG卡专项说明**（[src/zlg_interface.py](src/zlg_interface.py)，真机已验证收发）：

```bash
# 单独自检CAN通道（打开→发标准帧/扩展帧→监听2s）
python src/zlg_interface.py --channel 0 [--dll E:\ZXDoc\zlgcan.dll] [--diag]
# --diag 输出占用进程与单次打开测试，便于排查 StartCAN=0
```

- 接口名与型号：`zlg`/`zlg_usbcanfd`(USBCANFD-200U)、`zlg_usbcanfd_100u`、`zlg_usbcanfd_mini`、`zlg_2eu`/`zlg_usbcan2eu`(USBCAN-2E-U)、`zlg_usbcan2`(USBCAN2)；GUI 下拉提供前三种常用组合（200U / 2E-U / USBCAN2）；
- FD 设备初始化：CANFD 标准(`canfd_standard`，0=ISO / 1=非ISO，必须最先设) → 仲裁段波特率(`canfd_abit_baud_rate`) → 仲裁域采样点(`canfd_abit_sample_position`，best-effort) → `InitCAN(TYPE_CANFD)` → `StartCAN`；**CANFD 模式会设置数据段波特率** `canfd_dbit_baud_rate`（1/2/4/5 Mbps，8M 会 StartCAN 失败；加速=否时=仲裁段波特率）及数据域采样点(`canfd_dbit_sample_position`，仅加速开，best-effort)；采样点仅在 CANFD 模式设置（经典 CAN 模式由时序表决定，不调用该属性）；采样点属性在部分固件/DLL 上不存在，设置失败仅告警并使用设备默认值，不阻断连接；经典 CAN 设备走 `TYPE_CAN` + SJA1000 时序寄存器表，不支持 CANFD，且非时序表内波特率会明确报错（不再静默按 500k 打开）；
- dll 查找顺序：`can.zlg.dll_path` → `E:\ZXDoc\zlgcan.dll` → `E:\ZCANPRO\zlgcan.dll` → PATH；
- **固件间歇性坏状态**：真机实测设备会偶发进入约1~2分钟自愈的坏状态（表现为 `StartCAN=0`）。实测进一步发现：`StartCAN` 失败后**本进程内**后续重试往往持续失败（DLL/驱动进程内状态被污染），而**全新进程**常能立刻成功。因此采用两段策略：① `open()` 内置退避重试（默认 1.5/3/6/10s ≈20s，可在 `can_config.yaml: can.zlg.retry_delays` 调整）吸收偶发抖动；② 测试子进程因通道打开失败（`rc=2`）退出后，服务端释放设备并**换全新进程重跑**，退避逐步拉长（`run_manager.CAN_AUTO_RETRY_DELAYS` 默认 2/6/12/20/30/30s，总和≈100s）以覆盖固件自愈窗口；关闭后 3 秒冷却（`can.zlg.cooldown_s`）。若持续失败：重插 USB 或等待 1~2 分钟自愈；**注意：不要在测试期间同时打开 ZCANPRO/ZXDoc 等上位机占用同一通道**（会直接导致 `ZCAN_OpenDevice` 失败，占用线索会出现在错误信息里）；
- GUI 连接失败不再弹阻塞框，改状态行红字提示；失败信息附带占用线索（ZCANPRO 等进程 / 另一测试进程 PID / 无占用=固件坏状态），页面提供 `⟳ 重试上次运行`；
- **停止后立刻再运行**：此前"测试结束空闲→服务端自动重连 CAN"会在用户接着点运行时立刻释放重连，形成 `打开→关闭→打开` 的设备反复操作（ZLG 固件叫坏的触发条件之一）。现自动重连加宽限期（`can_session.reconnect_delay_s` 默认 5s），期间有新运行接管则取消重连，把设备直接留给测试子进程；
- 排障记录详见 zlg_interface.py 文件头注释（InitCAN空指针会access violation、can_type语义、dll位数匹配等）。

### 8.2 一键流程

```
步骤0  依赖: pip install python-can pyyaml openpyxl cantools pillow mss opencv-python
       OCR模式另需: pip install pytesseract + 安装Tesseract(含chi_sim中文包)
       继电器/程控电源另需: pip install pyserial

步骤1  采集校准: python src/prepare_templates.py --calibrate
       → 抓10帧输出分辨率/帧率/预览图 projects/<id>/reports/calibrate_preview.png
       → 人工确认画面正确; 不正确则改 config capture 段重来

步骤2  三项预检: python src/main.py --interface zlg --channel 0 --check-bus
       → [1/3] CAN: tx_ok + rx_frames>0 + bus_errors=0（ZLG卡自动加载zlgcan.dll）
       → [2/3] 采集: 抓帧成功 + 预览图 projects/<id>/reports/checkbus_preview.png（simulator 模式跳过此项）
       → [3/3] IGN: 适配器动作自检(manual模式提示人工配合)
       三项全绿才继续（返回码 3 表示有未通过项）

步骤3a (template模式) 截模板: python src/prepare_templates.py --templates --all
       → 框架自动CAN触发每个弹窗 → 弹出框选窗口(拖拽选弹窗区域, 回车确认)
       → 模板自检: python src/prepare_templates.py --verify (置信度应≥0.80)

步骤3b (ocr模式) 免准备, 直接下一步

步骤4  冒烟: python src/main.py --interface zlg --channel 0 --ui ocr --case smoke_real
       → REAL-SMOKE-001 全链路 + REAL-SMOKE-002 真机阴性对照
       → 失败按步骤号定位: 步骤2失败=CAN触发问题; 检出但文字不符=识别问题

步骤5  全量+自证: python src/main.py --interface zlg --channel 0 --ui ocr --with-selftest

步骤6  复核报告: python src/verify_report.py projects/xcmg_e20/reports/report_xxx.json
       → V1~V5 五项证据独立校验（结果 xlsx 的 P/F 回填/生成由运行结束时自动完成, 见 §11）
```

### 8.3 真机排障速查

| 现象 | 原因 → 处置 |
|------|------------|
| check-bus rx_frames=0 | 终端电阻/接线/波特率 → 120Ω×2、查CAN_H/L、确认500k |
| ZLG StartCAN失败/间歇打不开 | ① 单次打开内先 ResetCAN+StartCAN 重试一次; ② 进程内退避重试默认 1.5/3/6/10s≈20秒快速失败(可被"停止"打断), 可在 `can_config.yaml: can.zlg.retry_delays` 调整; ③ 实测 StartCAN 失败后**本进程内重试几乎无效**(DLL进程内状态被污染), 故测试子进程失败(rc=2)后由服务端释放设备并**换全新进程重跑**, 退避总和≈100秒(`run_manager.CAN_AUTO_RETRY_DELAYS`), 覆盖固件1~2分钟自愈; ④ 失败信息附占用线索(ZCANPRO等进程 → 先关该程序 / 另一测试进程PID / 无占用=固件坏状态); ⑤ 页面顶部红色横幅显示重试进度, 失败后提供 **⟳ 重试上次运行** 按钮与"查看运行日志"; ⑥ 关闭后 3 秒冷却(`can.zlg.cooldown_s`), 停止后自动重连有5秒宽限期(期间新运行则取消重连, 避免设备反复开关); ⑦ 诊断命令 `python src/zlg_interface.py --diag`(查占用进程+单次打开测试); 持续失败: 等1~2分钟自愈/重插USB, 或运行配置切 virtual 仅验证用例流程. **勿在测试期间开 ZCANPRO/ZXDoc 占用同一通道** |
| ZLG ZCAN_OpenDevice=0且无进程占用 | 固件锁死 → 重插USB（软件复位手段有限） |
| check-bus 采集失败 | source配错/采集卡未识别 → `--calibrate`逐项查, camera模式试遍 index 0~3 |
| OCR永远检不到弹窗 | Tesseract缺chi_sim / ROI偏移 → `tesseract --list-langs`确认; 去掉roi_hint回落整屏 |
| OCR误报(无弹窗却报) | 文字池未注入(旧流程) → 确认走 main.py 启动(日志有"OCR弹窗文字池已注入") |
| 模板置信度低 | 截模板时反光/框选太松 → 重截, 框选贴近弹窗文字; 分辨率变了加 `template.scales` |
| P类用例IGN不动作 | ign.enabled未开 → manual模式按控制台提示人工配合 |
| 真机时长大面积超差 | OCR帧率过低(<3fps) → 降ROI/换采集带宽; 或临时用 template 模式(60ms轮询) |

## 9. 报告自证机制（如何证明报告是可信的）

报告不要求"被相信"，而是提供**可独立复核的证据链**。每份 JSON 报告含 E1~E5 证据段，由独立的 [verify_report.py](src/verify_report.py) 五项校验：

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
python src/verify_report.py projects/xcmg_e20/reports/report_xxx.json
#   [V1] 截图证据: 58/58 哈希一致 ✅
#   [V2] 阴性对照: 4/4 通过 ✅ 断言有效性已证
#   [V3] 双源交叉: 16条延迟正常(最大30ms) ✅
#   [V4] 时钟校准: 误差[0ms] ✅
#   [V5] 结果段哈希: ✅ 一致
```

**报告中的证据查看**：Markdown 报告"证据链"章节列出每张截图文件名 + 哈希前16位 + CAN↔弹窗延迟表；HTML 报告中截图内嵌于步骤行、点击放大；`projects/<id>/reports/shots/` 下为全部步骤截图（含 PASS/FAIL 状态与断言详情文字）。

## 10. 自测结果（virtual闭环, --with-selftest）

以下为内置用例的历史自测记录（2026-09-07）；当前版本可用 `python src/main.py --with-selftest` 复现：

```
用例总数: 10  通过: 10  失败: 0  (6条正常 + 4条自证)
IC报警弹窗-001~006  ✅  SELFTEST-NEG-001~003/CAL-001 ✅
截图证据 55张 哈希全一致 | 阴性对照 4/4 | 双源延迟最大30ms | 时钟误差1ms
verify_report.py 独立校验: ✅ 报告证据链完整可信
HTML报告 55张截图全部内嵌, OK键逻辑零残留
```

## 11. 报告格式（同一份数据的四种产物）

| 格式 | 文件 | 用途 |
|------|------|------|
| **HTML** | report_xxx.html | **日常查看**：自包含单文件（约1.2MB），浏览器直接打开，截图内嵌在每个用例步骤行正下方（点击放大），含汇总卡片/自证状态条/CAN帧记录 |
| Markdown | report_xxx.md | 版本库diff、评审批注 |
| JSON | report_xxx.json | 机器校验主格式，`verify_report.py` 五项独立复核的对象 |
| **结果 xlsx** | report_xxx_cases.xlsx | 上传的测试用例 xlsx 回填 P/F 后的副本（通过=P / 失败=F，绿/红底色），追加“测试结果明细”sheet；GUI 历史报告表可下载；同时写回源 xlsx 对应结果列，未测试行保持 NT/NA/P/F 原值 |

> 每次运行另存 `can_trace.trc` CAN 报文日志；`shots/` 存放步骤截图。
> 注：OK键消除逻辑已于 2026-09-07 按需求移除（同步修订手工用例模板），弹窗消除仅由信号取消或显示时长到时驱动。

## 12. V3.0：多项目档案 / 多人共享台架 / 多实例部署

### 12.1 项目档案（多项目兼容）

所有"项目相关"数据从代码中抽离到 `projects/<项目ID>/`，新增项目无需改代码：

```
projects/registry.yaml              # 项目列表 + active(当前 xcmg_e20，另有 xeazon)
projects/xcmg_e20/
  project.yaml                      # 徐工 E20(默认, storage_mode=legacy: 引用根 cases/uploads +
                                    #   内置 popup_db/can_matrix/ALIAS)
  dbc/active.dbc  matrix.json       # 上传后持久化的 DBC / 矩阵（126 报文/609 信号）
projects/xeazon/
  project.yaml                      # 犀重智能座舱 26R5（storage_mode=project，180 报文/1190 信号）
  dbc/active.dbc  matrix.json       # 项目内自带 DBC / 矩阵（另存有原始 DBC/xlsx 原件）
  aliases.yaml  popup_rules.yaml  conversion.yaml   # 可选规则文件（导入/保存后按需生成）
  cases/  cases/archive/  reports/  uploads/  runtime/
projects/<新项目>/
  project.yaml                      # 数据源开关/模块白名单(空=显示全部模块)/can覆盖/报告保留策略
  aliases.yaml                      # 信号别名: 别名: {signal: 真实信号, msg_id: '0x18F345D0'}
  matrix.json  dbc/active.dbc       # 上传的CAN矩阵 / DBC(持久化, 重启不丢)
  popup_rules.yaml                  # 弹窗规则(simulator用; 格式同 popup_db.POPUP_RULES)
  conversion.yaml                   # 可选: 转换规则(单位别名/阈值步长/步骤规则)
  cases/  cases/archive/  reports/  uploads/  runtime/
  overrides.yaml                    # 首次保存用例覆盖时生成
```

上传原件按类型分目录：legacy 项目落在 `<data_root>/uploads/{cases,dbc,matrix}/`，project 模式落在 `projects/<id>/uploads/{cases,dbc,matrix}/`。

- 首次启动或 `python src/migrate_legacy.py` 自动登记默认项目 `xcmg_e20`（**不移动/不删除**既有数据；可重复执行）。
- GUI 顶部"项目"下拉切换当前项目，`＋` 新建项目并自动发现未登记的项目目录；运行/排队中（以及 `--project` 固定项目时）不可切换（其他浏览器下次轮询自动刷新）。
- 新项目接入流程：切换/新建项目 → **上传 DBC** → **上传 CAN 矩阵**(`.json` 或 `.xlsx`，表头自动识别) → **导入 xlsx 用例** → 查看"转换预检"补齐别名/DBC。
- 运行命令同样支持项目化：`python src/main.py --project xcmg_e20 --list`；不传 `--project` 时使用 registry 的 active 项目（旧命令行为不变）。
- 当前 `xcmg_e20` 的 xlsx 用例为 v3.7 高配 24 sheet / 1565 条（跳过 266 条“自动化=否”），10 个 IC 模块可见；`only_simulatable: false`，即默认保留纯人工用例。

### 12.2 转换灵活性

- **别名/矩阵/DBC/弹窗规则**全部来自当前项目档案（`legacy` 项目等价于原内置数据）；新项目默认不继承 E20 任何数据。
- **伴随持续发送报文 (`background_tx`)**：`project.yaml` 中配置匹配规则，例如
  `background_tx: [{match: {module: IC常显, name_contains: 充电界面}, msgs: [MSG_18FFA0D0]}]`——
  导入 xlsx 时给匹配用例写入 `bg_msgs`，运行该用例时在步骤相关报文之外**全程持续发送**这些报文（按矩阵周期，如 0x18FFA0D0/CCU_NM 500ms，默认信号初值）；用例卡片显示"伴随持续发送: MSG_18FFA0D0"，日志打印 `本用例信号范围: ... (含伴随报文: ...)`。徐工项目默认已配置：IC常显"充电界面"9条用例全程发送网关NM报文 0x18FFA0D0。
- **报文超时/丢失自动模拟**：`报文超时＜1000ms` / `报文超时≥ 1000ms` / `报文超时＜TMsg_Cyclex10（1000ms）` 等步骤转为 `stop_tx` 停发报文——`＜` 阈值停发 0.6×阈值（不触发超时判定），`≥` 阈值统一停发 `max(阈值, 报文周期×15)+200ms`（保证报文缺失超过15个周期，避免停发时间不够导致步骤不通过）；报文选步骤内显式ID → 前提信号定义 → 本用例上一条tx报文兜底。
- **阈值写法自动换算**：`模拟发送CCU_ExtAmbT ＞ 85℃` 按信号 scale/offset/位宽换算成下一个可表示物理值（如 0.1 分辨率 → 85.1）生成真实 tx 步骤；`≥/＜/≤/>/</>=/<=` 均支持；单位不符或位宽无法表示则转人工并在预检中说明原因。
- **转换预检报告**：导入后返回/落盘 `runtime/<项目ID>/precheck/precheck_<stamp>.json`（project 模式为 `projects/<id>/runtime/precheck/`），按原因统计（人工验证点 / 信号未注册 / 信号不唯一 / 阈值不可表示 / 单位不匹配 / 报文信号未定义降级），GUI 导入面板可展开查看明细，便于新项目快速补 DBC/别名。
- **Excel 写法归一**：case_id 优先取“用例唯一标识符”；步骤去重（忽略编号、合并同一步多信号）；“信号≠值”识别为可模拟 tx（发送集合外值/N-1），“信号= =0”等笔误归一为 tx；“自动化=否”的行跳过。
- **用例编辑覆盖**：GUI 用例卡片 `✎` 可改步骤/期望/模拟信号（报文、信号、值三项同填），保存到 `config/signal_overrides.yaml`（project 模式为 `projects/<id>/overrides.yaml`），可“恢复默认”；运行/排队期间禁止修改。
- **结果回填**：运行结束把上传用例 xlsx 拷贝一份并把 P/F 写回该拷贝的结果列, 生成 `report_<时间戳>_cases.xlsx`（原上传 xlsx 不改动，见 §11）。
- **导入归档**：新项目默认 `keep_snapshots: 1`（`xeazon`=1，`xcmg_e20`=0），导入成功后旧 `imported_*.yaml` 自动移入 `cases/archive/`；临时用例集写到 `runtime/<项目ID>/selected_*.yaml`（project 模式为 `projects/<id>/runtime/`），不再污染 `cases/`。

### 12.3 多人共享同一台架（运行归属 + 排队）

- 每个浏览器有唯一客户端ID(`X-Client-Id`)，启动测试的人为归属人(owner)。
- 运行中再次提交 → 进入 FIFO 队列（`config/server.yaml: queue.enabled/max_len`），当前测试子进程真正退出后才启动下一条（防止CAN设备冲突）；排队者可在页面取消自己的排队。
- 停止/步骤判定/用例判定仅归属人可操作，其他人返回 `NOT_OWNER`；管理员可传 `X-Admin-Token`（`--admin-token` 或 `IC_AUTOTEST_ADMIN_TOKEN`）强制操作。
- 运行/排队期间禁止导入、上传DBC/矩阵、修改信号修正、切换/新建项目（返回 409 `READ_ONLY_DURING_RUN`/`BUSY`）。
- **CAN 连接与停止**：GUI 主页 `🔌 连接` / `⏻ 断开` 由 `can_session.py` 独立管理；运行前服务端先释放已连接设备，结束且队列空时（宽限期 `reconnect_delay_s` 默认5秒后）自动重连（期间有新运行则取消重连，避免ZLG设备反复开关）。运行中点 `⏻ 断开` 或用例级确认点 `■ 停止测试`，子进程优雅退出并关闭 ZLG 设备（超时强杀）；`runtime/run_pids/` 中的残留进程与失效占用标记在服务启动时、每次新运行前自动清理（空闲时点 `⏻ 断开` 仅关闭当前连接）。通道打开失败（`rc=2`）会释放设备并换全新进程重跑（退避总和≈100秒，覆盖ZLG固件1~2分钟自愈窗口）。
- **通过后自动下一条**：模块视图点 `▶ 运行该模块全部` / `▶ 运行本组(N)` / 单条 `▶` 时，会把该用例及其后（同模块、按显示顺序）的用例一并放入本次运行（日志显示 `用例进度 i/N`）；用例级确认点 `✓ 通过(下一条)` 后自动开始下一条，`✗ 失败(下一条)` 同样继续，`↻ 重试本条` 重跑当前，`■ 停止测试` 结束整批；判定弹窗有虚线箭头指向当前用例卡片并高亮/自动滚动。

### 12.4 多实例部署（多台架）

优先级：CLI 参数 > 环境变量 > `<data_root>/config/server.yaml` > 仓库 `config/server.yaml`。

```bash
python src/gui_server.py --port 8601 --data-dir D:\bench2_data --project my_proj
# 或: run_server.bat 8601 D:\bench2_data
# 停止该实例: python src/gui_server.py --port 8601 --stop [--stop-wait 30]
# 其它: --host 0.0.0.0、--no-browser（不自动打开浏览器）
```

- 环境变量：`IC_AUTOTEST_HOST/PORT/DATA_DIR/PROJECT/ADMIN_TOKEN`。
- 同一数据目录默认只允许一个服务进程（`runtime/server.lock` 实例锁）；确需共享加 `--allow-shared-data`。
- 每个实例独立 `data_root` 时用例/报告/项目完全隔离；`--project` 固定项目后不可在页面切换。

### 12.5 免安装便携版（分发给其他人各自使用）

```bash
python -m pip install pyinstaller
python scripts/build_portable.py      # 生成 dist/IC_AUTOTEST_PORTABLE/（约 96MB，随数据增长）
```

- 产物：**`IC_AUTOTEST.exe`（唯一程序：双击=Web GUI 服务；GUI 内部以 `--executor` 启动自身作为测试执行器，无需第二个 exe）**、`_internal/`（含前端与依赖）、`config/`、`projects/`（全部项目档案）、`cases/`（最新导入 + 内置用例）、`uploads/cases/`、`projects/<id>/reports/`、`runtime/`、`启动测试平台.bat`、`停止测试平台.bat`、`使用说明.txt`。
- 目标电脑**无需安装 Python**；整个目录即数据目录（拷贝目录即可迁移/备份）；压缩成 zip 发给对方解压后双击 exe 或 bat 即可。
- **启动**：双击 `IC_AUTOTEST.exe` 或 `启动测试平台.bat`（同窗口前台运行，启动失败会打印原因并暂停；自动打开 `http://127.0.0.1:8600`，控制台显示局域网地址）。
- **停止**：双击 `停止测试平台.bat`（等价 `IC_AUTOTEST.exe --stop`，优雅停止并释放 CAN），或直接关闭黑色控制台窗口（`SetConsoleCtrlHandler` 接管 `CTRL_CLOSE_EVENT`：先停测试子进程/断 CAN/释放实例锁再退出），或点页面右上角 `⏻ 关闭平台`；控制台中 `Ctrl+C` 被忽略，可用 `Ctrl+Pause/Break`。
- 打包已剔除 `cv2/numpy/pandas/lxml/mss/pytesseract` 等重型可选依赖（**Pillow 保留**）：半自动人工判定、virtual 闭环、用例导入/DBC/矩阵上传、报告均可用；真机 OCR/template 全自动模式需在装有这些依赖的源码环境运行。
- 真机 ZLG 仍需安装周立功驱动（zlgcan.dll 默认找 `E:\ZXDoc\` 或 `E:\ZCANPRO\`，可在 `can_config.yaml: can.zlg.dll_path` 指定）。
- 多实例：`IC_AUTOTEST.exe --port 8601 --data-dir D:\bench2_data`；首次运行若被 SmartScreen 拦截点"更多信息→仍要运行"。

### 12.6 性能与健壮性

- 用例索引内存缓存(`case_store.py`)，按文件 mtime/size + overrides 失效：`/api/modules` 首次 ~1.3s、之后 ~15ms；`/api/module-detail` ~15ms（原 1.2s）；`/api/cases` ~25ms（原 17s，且只扫当前项目有效用例源）。
- 日志缓冲按序号增量拉取（`log_next/log_reset`），缓冲溢出自动重载；页面隐藏时暂停轮询。
- 原子写（临时文件 + os.replace）用于用例 yaml、overrides、项目配置、注册表；上传文件名清洗、大小上限（`upload_max_mb`）。
- 报告保留：`project.yaml: report.retention.{keep_last,max_total_mb}`（0=不清理；`xcmg_e20`=0/0 不清理，`xeazon`=200 份/2048MB），超限时删除最旧 `report_*.{md,json,html}` 三元组、同名 `_cases.xlsx` 及未被引用的截图。
- 前端轮询：`/api/state` 每秒增量刷新（日志按序号拉取），`/api/modules` 与历史报告每 15s 刷新；窗口隐藏时暂停轮询。
- 单元测试：`python -m unittest discover -s tests -v`（`tests/test_core.py`，覆盖运行时/转换/项目档案/用例缓存/运行排队/ZLG 兼容与重试/CAN 会话/上传分目录/结果回填/步骤编辑与去重等 25 类 / 51 用例）。

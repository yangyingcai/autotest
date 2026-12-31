# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 免安装便携版打包脚本 (PyInstaller)
======================================================
把平台打成"免安装 Python、双击即用"的便携目录:

    dist/IC_AUTOTEST_PORTABLE/
      IC_AUTOTEST.exe           # 唯一程序(双击=GUI; GUI 内部以 --executor 启动自身做测试执行)
      _internal/                # 运行库
      config/                   # can_config.yaml / server.yaml / signal_overrides.yaml
      projects/                 # 默认项目档案(徐工E20 legacy)
      cases/                    # 默认用例(最新导入 + 内置)
      runtime/                  # 运行生成(各项目报告在 projects/<id>/reports/)
      使用说明.txt

用法(在仓库根目录):
    python -m pip install pyinstaller
    python scripts/build_portable.py
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
DIST = os.path.join(ROOT, "dist")
BUILD = os.path.join(ROOT, "build")
OUT = os.path.join(DIST, "IC_AUTOTEST_PORTABLE")
SEP = os.pathsep  # Windows ';' / POSIX ':'

COMMON_HIDDEN = [
    "popup_db", "generate_from_xlsx", "dbc_importer", "can_matrix_parser",
    "can_interface", "prepare_templates", "ui_capture", "cluster_capture",
    "ign_power", "project_profile", "case_store", "run_manager", "runtime",
    "conversion", "signal_overrides", "xlsx_importer",
    "serial", "serial.tools.list_ports",        # IGN 串口继电器(pyserial)
    "can_holder",                               # GUI"连接"ZLG设备持有子进程
    "console_input",                            # 统一控制台输入(防超时线程抢读判定)
    "zlg_interface",                            # ZLG后端 + 设备序号探测子进程
    "uds_config",                               # UDS配置字下发(调查表/.zuds/ISO-TP)
    "signal_catalog",                           # 面板设计/曲线分析: 信号目录+位编解码
    "panel_store",                              # 面板设计: 面板文档存储
    "panel_runtime",                            # 面板设计: 运行态(写值回读/租约)
    "live_bridge",                              # 面板/曲线共用: 帧解码
]

# 可选的重型依赖(仅真机OCR/模板全自动模式需要): 不打包以控制体积
# (半自动 manual / virtual 闭环 / 用例导入 / 报告 均不需要它们; 缺失时
#  simulator 仍可运行, 仅不生成虚拟仪表截图)
EXCLUDES = [
    "cv2", "numpy", "pandas", "lxml", "mss", "pytesseract",
    "matplotlib", "scipy", "tkinter", "_tkinter", "IPython",
]


def run(cmd: list) -> None:
    print(">>", " ".join(cmd))
    r = subprocess.run(cmd, cwd=ROOT)
    if r.returncode != 0:
        raise SystemExit(f"命令失败(退出码 {r.returncode}): {' '.join(cmd)}")


def pyinstaller(name: str, entry: str, extra_hidden: list = None) -> str:
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onedir", "--console",
        "--name", name,
        "--paths", SRC,
        "--add-data", f"src{os.sep}can_matrix.json{SEP}src",
        "--add-data", f"src{os.sep}web{SEP}src{os.sep}web",
    ]
    for h in (COMMON_HIDDEN + (extra_hidden or [])):
        args += ["--hidden-import", h]
    for m in EXCLUDES:
        args += ["--exclude-module", m]
    # python-can 按接口名动态导入 can.interfaces.<name>, 需整包收集
    args += ["--collect-submodules", "can.interfaces"]
    args += ["--collect-all", "cantools"]
    args.append(entry)
    run(args)
    out_dir = os.path.join(DIST, name)
    if not os.path.isdir(out_dir):
        raise SystemExit(f"未找到打包产物: {out_dir}")
    return out_dir


def copy_tree(src: str, dst: str) -> None:
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)


# 便携目录里属于"用户数据"的子目录(重新打包时要保留, 不能被 rmtree 删掉):
#   projects/  —— 面板工程(projects/<id>/panels/)、报告(reports/)、上传(ups/)、
#                项目档案(project.yaml / matrix.json / dbc/ 等)
#   runtime/   —— 运行期临时文件/锁
#   uploads/   —— 旧版上传目录(兼容)
#   config/    —— can_config.yaml(含用户改过的 IGN 配置)等
USER_DATA_DIRS = ("projects", "runtime", "uploads", "config")


def backup_user_data(out_dir: str, backup_dir: str) -> list:
    """打包前把旧便携目录里的用户数据移到 backup_dir(返回备份了的目录名列表)"""
    saved = []
    if not os.path.isdir(out_dir):
        return saved
    for name in USER_DATA_DIRS:
        src = os.path.join(out_dir, name)
        if os.path.isdir(src):
            dst = os.path.join(backup_dir, name)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
            saved.append(name)
    return saved


def restore_user_data(backup_dir: str, out_dir: str) -> None:
    """打包后把备份的用户数据合并回新便携目录(用户数据优先, 保留打包新增的默认项)"""
    for name in USER_DATA_DIRS:
        src = os.path.join(backup_dir, name)
        if not os.path.isdir(src):
            continue
        dst = os.path.join(out_dir, name)
        # 目录级合并: 用户文件覆盖默认文件, 保留默认新增的文件
        shutil.copytree(src, dst, dirs_exist_ok=True)


def main() -> int:
    if not shutil.which("pyinstaller") and subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--version"],
            capture_output=True).returncode != 0:
        print("请先安装 PyInstaller: python -m pip install pyinstaller")
        return 1
    # 打包前: 备份旧便携目录里的用户数据(projects/runtime/uploads/config),
    # 避免 rmtree(OUT) 把用户做的面板工程/报告/上传/IGN 配置删掉。
    # 备份放 DIST 下(不在 BUILD/OUT 内), 不受 rmtree(BUILD/OUT) 影响
    backup_dir = os.path.join(DIST, "_userdata_backup_tmp")
    if os.path.isdir(backup_dir):
        shutil.rmtree(backup_dir, ignore_errors=True)
    saved = backup_user_data(OUT, backup_dir)
    if saved:
        print("已备份便携版用户数据:", ", ".join(saved))
    # 先清理旧产物(原 OUT 目录)
    for d in (BUILD, OUT):
        if os.path.isdir(d):
            shutil.rmtree(d)

    print("== [1/2] 打包单exe (IC_AUTOTEST.exe: GUI + 测试执行器) ==")
    app_dir = pyinstaller("IC_AUTOTEST", os.path.join("src", "launcher.py"),
                          extra_hidden=["gui_server", "main"])

    print("== [2/2] 组装便携目录 ==")
    copy_tree(app_dir, OUT)                              # IC_AUTOTEST.exe + _internal

    # 配置/项目/用例数据(数据根 = exe 所在目录)
    os.makedirs(os.path.join(OUT, "config"), exist_ok=True)
    for fn in ("can_config.yaml", "server.yaml", "signal_overrides.yaml"):
        p = os.path.join(ROOT, "config", fn)
        if os.path.isfile(p):
            shutil.copy2(p, os.path.join(OUT, "config", fn))
    # Seed/Key 安全访问算法DLL(0x27 解锁用; 32位, 运行时经32位PowerShell调用)
    lib_dir = os.path.join(ROOT, "lib")
    if os.path.isdir(lib_dir):
        copy_tree(lib_dir, os.path.join(OUT, "lib"))
    # 项目档案: 注册表 + 全部项目目录(排除运行期数据/上传原文件/锁)
    proj_root = os.path.join(ROOT, "projects")
    if os.path.isdir(proj_root):
        os.makedirs(os.path.join(OUT, "projects"), exist_ok=True)
        reg = os.path.join(proj_root, "registry.yaml")
        if os.path.isfile(reg):
            shutil.copy2(reg, os.path.join(OUT, "projects", "registry.yaml"))
        for name in sorted(os.listdir(proj_root)):
            src_d = os.path.join(proj_root, name)
            if (not os.path.isdir(src_d) or name.startswith(".")
                    or name == "_tmp"):
                continue
            shutil.copytree(
                src_d, os.path.join(OUT, "projects", name),
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("runtime", "*.lock",
                                              "reports", "uploads"))
    # 用例: 最新一份 imported_*.yaml + 其它内置用例(不打包历史快照/归档)
    os.makedirs(os.path.join(OUT, "cases"), exist_ok=True)
    imported = sorted(glob.glob(os.path.join(ROOT, "cases", "imported_*.yaml")))
    if imported:
        shutil.copy2(imported[-1], os.path.join(OUT, "cases",
                                                os.path.basename(imported[-1])))
    for p in glob.glob(os.path.join(ROOT, "cases", "*.yaml")):
        bn = os.path.basename(p)
        if bn.startswith(("imported_", "selected_")):
            continue
        shutil.copy2(p, os.path.join(OUT, "cases", bn))
    # 报告统一存项目目录下(projects/<id>/reports): 根 reports/ 不再作为输出目录
    os.makedirs(os.path.join(OUT, "runtime"), exist_ok=True)
    for name in sorted(os.listdir(os.path.join(OUT, "projects"))):
        pdir = os.path.join(OUT, "projects", name)
        if os.path.isdir(pdir):
            os.makedirs(os.path.join(pdir, "reports", "shots"),
                        exist_ok=True)
    # 启动脚本: 直接在本控制台窗口运行服务(同窗口便于看到地址/错误; 闪退时也能看到原因并停住)
    # 不用 start 后台方式: exe 启动失败(如端口被占用)时窗口一闪而过看不到任何提示
    with open(os.path.join(OUT, "启动测试平台.bat"), "w",
              encoding="utf-8", newline="\n") as f:
        f.write("@echo off\r\n"
                "chcp 65001 >nul\r\n"
                "cd /d \"%~dp0\"\r\n"
                "\"%~dp0IC_AUTOTEST.exe\" %*\r\n"
                "if errorlevel 1 (\r\n"
                "  echo.\r\n"
                "  echo [启动失败] 服务已退出, 上方为错误原因。\r\n"
                "  echo   常见: 已有平台在运行(端口8600被占用) → 先双击『停止测试平台.bat』再启动\r\n"
                "  echo   按任意键关闭此窗口...\r\n"
                "  pause >nul\r\n"
                ")\r\n")
    with open(os.path.join(OUT, "停止测试平台.bat"), "w",
              encoding="utf-8", newline="\n") as f:
        f.write("@echo off\r\n"
                "cd /d \"%~dp0\"\r\n"
                "\"%~dp0IC_AUTOTEST.exe\" --stop %*\r\n"
                "if errorlevel 1 (\r\n"
                "  echo [提示] 若服务仍未退出, 请直接关闭黑色控制台窗口\r\n"
                ")\r\n"
                "ping -n 2 127.0.0.1 >nul\r\n")

    with open(os.path.join(OUT, "使用说明.txt"), "w", encoding="utf-8") as f:
        f.write(
            "IC_AUTOTEST 自动化测试平台 - 便携免安装版\n"
            "==========================================\n\n"
            "1. 启动平台（无需安装 Python）——双击以下任一文件：\n"
            "   · IC_AUTOTEST.exe   或  · 启动测试平台.bat\n"
            "   启动后会自动打开浏览器 http://127.0.0.1:8600；黑色控制台窗口显示状态与局域网地址"
            "（关闭控制台=停止服务）。\n"
            "   停止平台: 双击『停止测试平台.bat』(优雅停止并释放CAN), 或直接关闭黑色控制台窗口;\n"
            "     注意: 控制台里按 Ctrl+C 不会退出(仅忽略), 可用 Ctrl+Pause/Break 或停止脚本。\n"
            "2. 给同事用：把控制台打印的『局域网访问: http://<本机IP>:8600』发给对方，\n"
            "   对方用浏览器直接打开即可（首次需在本机放行防火墙 TCP 8600，控制台有命令提示）。\n"
            "3. 所有数据都在本目录下：projects/（项目档案; 各项目测试报告在\n"
            "   projects/<项目>/reports/ 下）、cases/（用例）、\n"
            "   config/（CAN/服务配置）、runtime/（临时文件）。\n"
            "   拷贝整个目录到别的电脑/备份即可迁移全部数据。\n"
            "4. 真机测试：需安装周立功 USBCANFD 驱动（zlgcan.dll 默认查找 E:\\ZXDoc\\ 或\n"
            "   E:\\ZCANPRO\\，也可在 config\\can_config.yaml 的 can.zlg.dll_path 指定）。\n"
            "   无硬件可在\"运行配置→CAN接口\"选 virtual 验证用例流程。\n"
            "5. 多实例：命令行运行 IC_AUTOTEST.exe --port 8601 --data-dir D:\\bench2_data\n"
            "6. 首次运行若被 Windows SmartScreen 拦截：点\"更多信息\"→\"仍要运行\"。\n"
            "7. 浏览器建议使用 Edge / Chrome（需支持 ES6）。\n"
        )

    # 打包后: 把备份的用户数据合并回新便携目录(面板工程/报告/上传/IGN配置等)
    if os.path.isdir(backup_dir):
        try:
            restore_user_data(backup_dir, OUT)
            print("已恢复便携版用户数据:", ", ".join(
                n for n in USER_DATA_DIRS
                if os.path.isdir(os.path.join(backup_dir, n))))
        finally:
            shutil.rmtree(backup_dir, ignore_errors=True)

    # 清理 PyInstaller 中间目录
    if os.path.isdir(app_dir) and os.path.abspath(app_dir) != os.path.abspath(OUT):
        shutil.rmtree(app_dir, ignore_errors=True)
    if os.path.isdir(BUILD):
        shutil.rmtree(BUILD, ignore_errors=True)

    total = sum(os.path.getsize(os.path.join(dp, fn))
                for dp, _dn, fns in os.walk(OUT) for fn in fns)
    print("=" * 56)
    print(f"打包完成: {OUT}")
    print(f"目录大小: {total / 1048576:.1f} MB")
    print("双击运行: IC_AUTOTEST.exe")
    return 0


if __name__ == "__main__":
    sys.exit(main())

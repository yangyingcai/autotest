@echo off
rem ============================================================
rem IC_AUTOTEST 测试平台服务启动脚本 (多实例部署示例)
rem   默认: 端口8600, 数据目录=仓库根, 当前项目=registry active
rem 多实例(每台架一个实例/一个数据目录):
rem   run_server.bat 8601 D:\bench2_data
rem   run_server.bat 8602 D:\bench3_data
rem ============================================================
chcp 65001 >nul
setlocal
set PORT=%1
if "%PORT%"=="" set PORT=8600
set DATA_DIR=%2
cd /d "%~dp0"
if "%DATA_DIR%"=="" (
  python src/gui_server.py --port %PORT%
) else (
  python src/gui_server.py --port %PORT% --data-dir "%DATA_DIR%"
)
endlocal

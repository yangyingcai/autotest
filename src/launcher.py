# -*- coding: utf-8 -*-
"""
IC_AUTOTEST 便携版单入口
========================
同一个 exe 承担两种角色（避免 GUI + 执行器两个 exe）:

  · 默认          → 启动 Web GUI 服务（等价 src/gui_server.py）
  · --executor    → 作为测试执行器子进程（等价 src/main.py, 由 GUI 自动调用）

由 run_manager.py 在冻结(frozen)模式下以 `IC_AUTOTEST.exe --executor ...` 调用。
"""
from __future__ import annotations

EXECUTOR_FLAG = "--executor"
CAN_HOLD_FLAG = "--can-hold"
ZLG_PROBE_FLAG = "--zlg-probe"


def main() -> int:
    import sys
    argv = sys.argv
    if EXECUTOR_FLAG in argv[1:2]:     # 执行器角色: 去掉标志后交给 main.py
        argv.remove(EXECUTOR_FLAG)
        import main as executor
        return executor.main()
    if CAN_HOLD_FLAG in argv[1:2]:     # CAN设备持有子进程(GUI"连接"用, 隔离ZLG DLL状态)
        argv.remove(CAN_HOLD_FLAG)
        import can_holder
        return can_holder.main()
    if ZLG_PROBE_FLAG in argv[1:2]:    # ZLG设备序号探测子进程(独立短进程, 不被坏状态污染)
        argv.remove(ZLG_PROBE_FLAG)
        import zlg_interface
        return zlg_interface.main()
    import gui_server                 # 默认: GUI 服务
    return gui_server.main()


if __name__ == "__main__":
    import sys
    sys.exit(main())

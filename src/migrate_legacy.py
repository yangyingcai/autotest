# -*- coding: utf-8 -*-
"""
IC自动化测试平台 - 既有徐工数据迁移脚本(幂等, 非破坏性)
=======================================================
把现有根目录数据(cases/ reports/ config/signal_overrides.yaml + 内置 popup_db/
can_matrix/ALIAS) 登记为默认项目档案 projects/xcmg_e20/project.yaml(storage_mode:
legacy), 并生成 projects/registry.yaml。**不移动、不删除任何现有文件**。

用法:
    python src/migrate_legacy.py --dry-run     # 只显示将要创建的文件
    python src/migrate_legacy.py               # 执行迁移(可重复执行)
    python src/migrate_legacy.py --data-dir D  # 指定数据根(默认仓库根目录)
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import runtime as rt                     # noqa: E402
import project_profile as pp             # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="迁移既有徐工数据为默认项目档案")
    ap.add_argument("--data-dir", default=None, help="数据根目录(默认仓库根)")
    ap.add_argument("--dry-run", action="store_true", help="只检查不写盘")
    args = ap.parse_args()
    data_root = os.path.abspath(args.data_dir or rt.DEFAULT_DATA_ROOT)
    reg_p = pp.registry_path(data_root)
    legacy_dir = os.path.join(data_root, "projects", pp.LEGACY_PROJECT_ID)
    legacy_yaml = os.path.join(legacy_dir, "project.yaml")
    todo = [p for p in (reg_p, legacy_yaml) if not os.path.isfile(p)]
    if not todo:
        print(f"[ok] 迁移已完成, 无需操作: {reg_p}")
        return 0
    if args.dry_run:
        print(f"[dry-run] data_root = {data_root}")
        for p in todo:
            print(f"[dry-run] 将创建: {p}")
        print("[dry-run] 不移动/不删除现有 cases/ reports/ config/ 数据")
        return 0
    pp.ensure_registry(data_root)
    for p in todo:
        print(f"[created] {p}")
    prof = pp.load_project(pp.LEGACY_PROJECT_ID, data_root, refresh=True)
    print(f"[ok] 默认项目: {prof.id} ({prof.name}) mode={prof.storage_mode}")
    print(f"     cases={prof.cases_dir}")
    print(f"     reports={prof.reports_dir}")
    print(f"     overrides={prof.overrides_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""测试环境中的插件包导入辅助。"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

PACKAGE_NAME = PLUGIN_ROOT.name
plugin_package = importlib.import_module(PACKAGE_NAME)


def import_plugin_module(relative_name: str):
    """导入插件包中的指定模块。"""

    return importlib.import_module(f"{PACKAGE_NAME}.{relative_name}")

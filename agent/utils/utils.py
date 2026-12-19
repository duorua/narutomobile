import os
import platform
import sys
from pathlib import Path

from . import debug_dir, root
from .logger import logger


def _is_android() -> bool:
    if (
        sys.platform == "android"
        or "ANDROID_ROOT" in os.environ
        or os.path.exists("/system/build.prop")
        or "android" in platform.platform().lower()
    ):
        logger.info("当前正在安卓环境中运行")
        return True
    return False


is_android = _is_android()


def get_maafw_log_dirs(
    base_debug_dir: Path | None = None,
    base_root: Path | None = None,
) -> list[Path]:
    """
    获取当前运行环境下的 MaaFramework 日志目录列表。
    桌面端仅返回 Agent 对应的 debug 目录；
    安卓 MaaFwApp 环境下主进程日志位于 files/log，Agent 日志位于 files/pi/debug，需一并覆盖。
    """
    target_debug = base_debug_dir if base_debug_dir is not None else debug_dir
    target_root = base_root if base_root is not None else root

    dirs: list[Path] = []
    seen: set[Path] = set()

    def _add(path: Path) -> None:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            dirs.append(path)

    _add(target_debug)

    if is_android and target_root.name == "pi":
        android_main_log_dir = target_root.parent / "log"
        if android_main_log_dir.is_dir():
            _add(android_main_log_dir)

    return dirs

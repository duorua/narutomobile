"""检查桌面版 MAN 的 ModAVD 原生触控连接，不发送点击或运行任务。"""

import argparse
import json
import re
import sys
from pathlib import Path

from maa.controller import AdbController
from maa.define import LoggingLevelEnum, MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum
from maa.tasker import Tasker


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="包含 extras 目录的 ModAVD 安装路径")
    parser.add_argument("address", help="从 ModAVD 管理器复制的实例 ADB 地址")
    parser.add_argument("--adb", type=Path, help="指定 adb 路径，默认使用 ModAVD 自带的 adb")
    parser.add_argument("--lib", type=Path, help="指定可信的 ModAVDExtras 动态库，默认使用安装目录下的 extras")
    args = parser.parse_args()

    # ModAVDExtras 连接本机控制台。避免将远端的 ADB 画面与本机实例的触控配对。
    address = re.fullmatch(r"127\.0\.0\.1:([0-9]{1,5})", args.address)
    if not address or not 1 < int(address[1]) <= 65535:
        parser.error("请使用本机实例的 ADB 地址，格式为 127.0.0.1:端口")

    root = args.root.expanduser().resolve()
    adb = args.adb or root / "sdk" / "platform-tools" / ("adb.exe" if sys.platform == "win32" else "adb")
    adb = adb.expanduser().resolve()
    if not adb.is_file():
        parser.error(f"未找到 {adb}，请使用 --adb 指定 adb 路径")

    if args.lib:
        library = args.lib.expanduser().resolve()
        if not library.is_file():
            parser.error(f"未找到 {library}")
        source = {"lib": str(library)}
    else:
        if not (root / "extras").is_dir():
            parser.error(f"未找到 {root / 'extras'}，请检查 ModAVD 目录或使用 --lib 指定库路径")
        source = {"path": str(root)}
    config = {"extras": {"modavd": {"enable": True, **source}}}
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    controller = AdbController(
        adb,
        args.address,
        screencap_methods=MaaAdbScreencapMethodEnum.Encode,
        input_methods=MaaAdbInputMethodEnum.EmulatorExtras,
        config=config,
    )
    if not controller.post_connection().wait().succeeded:
        print(
            "连接失败，请检查实例 ADB 地址和 ModAVDExtras 库。若引擎不支持原生输入，可尝试 MaaTouch。", file=sys.stderr
        )
        return 1
    if not controller.post_screencap().wait().succeeded:
        print("Encode 截图失败，请检查实例画面和 ADB 连接。", file=sys.stderr)
        return 1

    width, height = controller.resolution
    print(f"EmulatorExtras 已连接，Encode 截图 {width}×{height}。未发送触控事件。", file=sys.stderr)
    print(json.dumps(config, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

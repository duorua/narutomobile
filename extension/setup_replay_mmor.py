import json
import os
import re
import subprocess
import sys
from glob import glob
from pathlib import Path


MUMU_MANAGER_PATTERNS = [
    r"%ProgramFiles%\Netease\MuMuPlayer-*\shell\MuMuManager.exe",
    r"%ProgramFiles(x86)%\Netease\MuMuPlayer-*\shell\MuMuManager.exe",
    r"%LOCALAPPDATA%\Netease\MuMuPlayer-*\shell\MuMuManager.exe",
    r"%APPDATA%\Netease\MuMuPlayer-*\shell\MuMuManager.exe",
    r"%LOCALAPPDATA%\Programs\Netease\MuMuPlayer-*\shell\MuMuManager.exe",
    r"%ProgramFiles%\MuMuPlayer-*\shell\MuMuManager.exe",
    r"%ProgramFiles(x86)%\MuMuPlayer-*\shell\MuMuManager.exe",
]

MMOR_DIR_PATTERNS = [
    r"%APPDATA%\Netease\MuMuPlayer-*\data\gameScript",
    r"%LOCALAPPDATA%\Netease\MuMuPlayer-*\data\gameScript",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_CANDIDATES = [
    PROJECT_ROOT / "assets/resource/base/pipeline/merged.json",
    PROJECT_ROOT / "resource/base/pipeline/merged.json",
    PROJECT_ROOT / "assets/resource/base/pipeline/Routine.json",
    PROJECT_ROOT / "resource/base/pipeline/Routine.json",
]

REPLAY_NODE_NAME = "replay_mmor"
DEFAULT_SPEED = 1.0


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except (KeyboardInterrupt, EOFError):
        raise


def _ask_path(prompt: str) -> Path | None:
    raw = _ask(prompt)
    if not raw:
        return None
    p = Path(raw.strip('"').strip("'"))
    if not p.exists():
        print(f"路径不存在: {p}")
        return None
    return p


def _resolve_input(
    prompt: str,
    expected_name: str | None = None,
    expected_suffix: str | None = None,
) -> Path | None:
    """
    交互式让用户输入路径。可以输入文件，也可以输入目录。
    - 输入文件：验证名称/后缀后直接返回
    - 输入目录：在目录内查找目标文件；找到多个则列出让用户选
    """
    raw = _ask(prompt + " (可输入文件或目录，留空取消): ")
    if not raw:
        return None
    p = Path(raw.strip('"').strip("'"))
    if not p.exists():
        print(f"路径不存在: {p}")
        return None

    # 情况 1：用户输入了文件
    if p.is_file():
        if expected_name and p.name.lower() != expected_name.lower():
            print(f"文件名应为 {expected_name}，实际是 {p.name}")
            return None
        if expected_suffix and p.suffix.lower() != expected_suffix.lower():
            print(f"文件后缀应为 {expected_suffix}，实际是 {p.suffix}")
            return None
        return p

    # 情况 2：用户输入了目录
    if expected_name:
        candidate = p / expected_name
        if candidate.exists():
            print(f"在目录中找到: {candidate}")
            return candidate
        print(f"目录中未找到 {expected_name}: {p}")
        return None

    if expected_suffix:
        files = sorted(p.glob(f"*{expected_suffix}"))
        if not files:
            print(f"目录中没有 {expected_suffix} 文件: {p}")
            return None
        if len(files) == 1:
            print(f"在目录中找到: {files[0]}")
            return files[0]
        print(f"\n=== 目录 {p} 中的 {expected_suffix} 文件 ===")
        for i, f in enumerate(files):
            print(f"  [{i}] {f.name}  ({f.stat().st_size / 1024:.1f} KB)")
        while True:
            raw2 = _ask("请选择编号 [默认 0]: ")
            if not raw2:
                return files[0]
            if raw2.isdigit() and 0 <= int(raw2) < len(files):
                return files[int(raw2)]
            print("请输入有效编号")

    print(f"无法从 {p} 解析出目标文件")
    return None


def _expand_and_glob(patterns: list[str]) -> list[Path]:
    results = []

    def repl(m):
        return os.environ.get(m.group(1), m.group(0))

    for pat in patterns:
        expanded = re.sub(r"%([^%]+)%", repl, pat)
        if "%" in expanded:
            continue
        expanded = expanded.replace("\\", "/")
        for m in glob(expanded):
            p = Path(m)
            if p.exists():
                results.append(p)

    seen: set[str] = set()
    dedup: list[Path] = []
    for p in results:
        try:
            key = str(p.resolve())
        except OSError:
            key = str(p)
        if key not in seen:
            seen.add(key)
            dedup.append(p)
    return dedup


def find_mumu_manager_via_process() -> Path | None:
    try:
        r = subprocess.run(
            [
                "wmic",
                "process",
                "where",
                "name='MuMuManager.exe'",
                "get",
                "ExecutablePath",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        for line in r.stdout.splitlines():
            line = line.strip()
            if line and line.lower().endswith(".exe"):
                p = Path(line)
                if p.exists():
                    return p
    except Exception:
        pass

    try:
        r = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-Process MuMuManager -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Path -First 1",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        )
        for line in r.stdout.splitlines():
            line = line.strip()
            if line and line.lower().endswith(".exe"):
                p = Path(line)
                if p.exists():
                    return p
    except Exception:
        pass
    return None


def find_mumu_manager() -> Path | None:
    p = find_mumu_manager_via_process()
    if p:
        print(f"从运行进程找到: {p}")
        return p

    matches = _expand_and_glob(MUMU_MANAGER_PATTERNS)
    if matches:
        if len(matches) == 1:
            print(f"环境变量搜索命中: {matches[0]}")
            return matches[0]
        print(f"环境变量搜索命中 {len(matches)} 个:")
        for i, m in enumerate(matches):
            print(f"  [{i}] {m}")
        print("  [m] 手动输入路径")
        while True:
            raw = _ask("请选择编号 [默认 0] 或 m 手动: ")
            if raw.lower() == "m":
                return _resolve_input(
                    "请输入 MuMuManager.exe 文件或所在目录",
                    expected_name="MuMuManager.exe",
                )
            if not raw:
                return matches[0]
            if raw.isdigit() and 0 <= int(raw) < len(matches):
                return matches[int(raw)]
            print("请输入有效编号或 m")

    print("未自动找到 MuMuManager.exe")
    return _resolve_input(
        "请输入 MuMuManager.exe 文件或所在目录",
        expected_name="MuMuManager.exe",
    )


def find_mmor_dirs() -> list[Path]:
    return _expand_and_glob(MMOR_DIR_PATTERNS)


def pick_mmor_file(mmor_dirs: list[Path]) -> Path | None:
    all_files: list[Path] = []
    for d in mmor_dirs:
        if d.is_dir():
            all_files.extend(sorted(d.glob("*.mmor")))

    if all_files:
        print(f"\n=== 找到 {len(all_files)} 个 .mmor 文件 ===")
        for i, f in enumerate(all_files):
            print(f"  [{i}] {f}  ({f.stat().st_size / 1024:.1f} KB)")
        print("  [m] 手动输入路径")
        while True:
            raw = _ask("请选择 [默认 0] 或输入 m 手动指定: ")
            if raw.lower() == "m":
                return _resolve_input(
                    "请输入 .mmor 文件或所在目录",
                    expected_suffix=".mmor",
                )
            if not raw:
                return all_files[0]
            if raw.isdigit() and 0 <= int(raw) < len(all_files):
                return all_files[int(raw)]
            print("请输入有效编号或 m")

    print("未找到 .mmor 文件")
    return _resolve_input(
        "请输入 .mmor 文件或所在目录",
        expected_suffix=".mmor",
    )


def locate_pipeline() -> Path | None:
    """在候选列表中搜索 pipeline 文件；多个命中时让用户选。"""
    existing = [p for p in PIPELINE_CANDIDATES if p.exists()]

    if len(existing) == 1:
        print(f" 找到 pipeline: {existing[0]}")
        return existing[0]

    if len(existing) > 1:
        print(f"\n=== 找到 {len(existing)} 个候选 pipeline ===")
        for i, p in enumerate(existing):
            print(f"  [{i}] {p}")
        print("  [m] 手动输入路径")
        while True:
            raw = _ask("请选择 [默认 0] 或输入 m 手动指定: ")
            if raw.lower() == "m":
                return _ask_path("请输入 pipeline 文件完整路径 (留空取消): ")
            if not raw:
                return existing[0]
            if raw.isdigit() and 0 <= int(raw) < len(existing):
                return existing[int(raw)]
            print("请输入有效编号或 m")

    print(f"候选路径都不存在:")
    for p in PIPELINE_CANDIDATES:
        print(f"    {p}")
    return _ask_path("请输入 pipeline 文件完整路径 (留空取消): ")


def query_instances(mumu_manager: Path) -> list[dict]:
    try:
        r = subprocess.run(
            [str(mumu_manager), "info", "-v", "all"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(mumu_manager.parent),
            timeout=10,
        )
    except Exception as e:
        print(f"调用 MuMuManager 失败: {e}")
        return []
    if r.returncode != 0:
        print(f"MuMuManager 错误码 {r.returncode}: {r.stderr[:200]}")
        return []

    text = r.stdout
    start = text.find("{")
    if start < 0:
        return []

    try:
        data = json.loads(text[start:])
    except json.JSONDecodeError as e:
        print(f"JSON 解析失败: {e}")
        return []

    out = []
    for key, info in data.items():
        if not isinstance(info, dict):
            continue
        try:
            idx = int(info.get("index", key))
        except (ValueError, TypeError):
            idx = -1
        out.append(
            {
                "index": idx,
                "adb_port": info.get("adb_port"),
                "is_android_started": bool(info.get("is_android_started", False)),
                "name": info.get("name", f"instance-{key}"),
            }
        )
    out.sort(
        key=lambda x: (
            x["index"] if isinstance(x["index"], int) else 999999,
            str(x["index"]),
        )
    )
    return out


def pick_instance(instances: list[dict]) -> dict | None:
    if not instances:
        return None

    print("\n=== 模拟器实例 ===")
    usable = []
    for i, inst in enumerate(instances):
        ok = inst.get("is_android_started") and inst.get("adb_port")
        status = "✅" if ok else "⏸"
        print(f"  [{i}] {status} index={inst['index']} name={inst['name']!r} adb_port={inst.get('adb_port')}")
        if ok:
            usable.append(i)

    if not usable:
        print("没有运行中的实例")
        return None

    default = usable[0]
    while True:
        raw = _ask(f"请选择编号 [默认 {default}]: ")
        if not raw:
            return instances[default]
        if not raw.isdigit():
            print("请输入数字")
            continue
        idx = int(raw)
        if not (0 <= idx < len(instances)):
            print(f"编号范围 0-{len(instances) - 1}")
            continue
        inst = instances[idx]
        if not (inst.get("is_android_started") and inst.get("adb_port")):
            print(f"实例 {idx} 不可用")
            continue
        return inst


def configure_replay(pipeline: Path, mumu_manager: Path, manual_mmor: Path | None = None) -> None:
    instances = query_instances(mumu_manager)
    instance = pick_instance(instances)
    if instance is None:
        return

    adb = mumu_manager.parent / "adb.exe"
    if not adb.exists():
        print(f"未找到 {adb}")
        adb = _ask_path("请输入 adb.exe 路径 (留空取消): ")
        if adb is None:
            return

    if manual_mmor and manual_mmor.exists():
        print(f"\n 使用预设 .mmor: {manual_mmor}")
        mmor = manual_mmor
    else:
        mmor_dirs = find_mmor_dirs()
        if mmor_dirs:
            print(f"\n 环境变量搜索找到 {len(mmor_dirs)} 个 .mmor 目录:")
            for d in mmor_dirs:
                print(f"    {d}")
        else:
            print("\n环境变量未找到 .mmor 目录")
        mmor = pick_mmor_file(mmor_dirs)
        if mmor is None:
            return

    raw_speed = _ask(f"回放速度 [默认 {DEFAULT_SPEED}]: ")
    try:
        speed = float(raw_speed) if raw_speed else DEFAULT_SPEED
    except ValueError:
        speed = DEFAULT_SPEED

    custom_param = {
        "path": str(mmor).replace("\\", "/"),
        "speed": speed,
        "adb_path": str(adb).replace("\\", "/"),
        "address": f"127.0.0.1:{instance['adb_port']}",
    }

    print("\n将写入 custom_action_param:")
    print(json.dumps(custom_param, ensure_ascii=False, indent=2))

    with open(pipeline, "r", encoding="utf-8") as f:
        data = json.load(f)

    node = data.get(REPLAY_NODE_NAME)
    if node is None:
        if _ask(f"节点 '{REPLAY_NODE_NAME}' 不存在，是否创建? [y/N]: ").lower() != "y":
            return
        data[REPLAY_NODE_NAME] = {
            "recognition": "DirectHit",
            "action": "Custom",
            "custom_action": "ReplayMMOR",
            "custom_action_param": custom_param,
        }
    else:
        node["custom_action_param"] = custom_param
        node.setdefault("recognition", "DirectHit")
        node.setdefault("action", "Custom")
        node.setdefault("custom_action", "ReplayMMOR")

    backup = pipeline.with_suffix(pipeline.suffix + ".bak")
    backup.write_bytes(pipeline.read_bytes())
    with open(pipeline, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"已保存: {pipeline} (备份: {backup.name})")


def main() -> None:
    pipeline: Path | None = None
    mumu_manager: Path | None = None
    manual_mmor: Path | None = None
    manual_mumu_manager: Path | None = None
    manual_pipeline: Path | None = None

    while True:
        print("\n" + "=" * 60)
        print("           ReplayMMOR 配置工具")
        print("=" * 60)
        print(f"  Pipeline:    {(manual_pipeline or pipeline) or '(未确定)'}")
        print(f"  MuMuManager: {manual_mumu_manager or mumu_manager or '(未确定)'}")
        print(f"  .mmor:       {manual_mmor or '(未设置)'}")
        print("=" * 60)
        print("  0 - 退出")
        print("  1 - 配置 ReplayMMOR")
        print("  2 - 查看当前节点配置")
        print("  3 - 手动输入 .mmor 文件或目录")
        print("  4 - 手动输入 MuMuManager.exe 文件或目录")
        print("  5 - 手动指定 pipeline 文件")
        print("  6 - 自动搜索 pipeline 文件")
        print("=" * 60)

        try:
            choice = _ask("请选择 [0-6]: ")
        except (KeyboardInterrupt, EOFError):
            return

        if choice == "0":
            return
        elif choice == "1":
            if manual_pipeline:
                pipeline = manual_pipeline
                print(f" 使用手动指定的 pipeline: {pipeline}")
            if manual_mumu_manager:
                mumu_manager = manual_mumu_manager
                print(f" 使用手动输入的 MuMuManager: {mumu_manager}")
            if mumu_manager is None:
                mumu_manager = find_mumu_manager()
                if mumu_manager is None:
                    continue
            if pipeline is None:
                pipeline = locate_pipeline()
                if pipeline is None:
                    continue
            configure_replay(pipeline, mumu_manager, manual_mmor)
        elif choice == "2":
            if manual_pipeline:
                pipeline = manual_pipeline
            if pipeline is None:
                pipeline = locate_pipeline()
                if pipeline is None:
                    continue
            with open(pipeline, "r", encoding="utf-8") as f:
                data = json.load(f)
            node = data.get(REPLAY_NODE_NAME)
            print(json.dumps(node, ensure_ascii=False, indent=2) if node else "节点不存在")
        elif choice == "3":
            p = _resolve_input(
                "请输入 .mmor 文件或所在目录",
                expected_suffix=".mmor",
            )
            if p:
                manual_mmor = p
                print(f" 已设置 .mmor: {p}")
        elif choice == "4":
            p = _resolve_input(
                "请输入 MuMuManager.exe 文件或所在目录",
                expected_name="MuMuManager.exe",
            )
            if p:
                manual_mumu_manager = p
                mumu_manager = p
                print(f" 已设置 MuMuManager: {p}")
        elif choice == "5":
            p = _ask_path("请输入 pipeline 文件完整路径 (留空取消): ")
            if p:
                manual_pipeline = p
                pipeline = p
                print(f" 已设置 pipeline: {p}")
        elif choice == "6":
            # 清空手动指定，重新走自动搜索
            manual_pipeline = None
            pipeline = locate_pipeline()
            if pipeline:
                print(f" 已选定 pipeline: {pipeline}")
        else:
            print("无效选择，请输入 0-6")

        try:
            _ask("\n按 Enter 返回...")
        except (KeyboardInterrupt, EOFError):
            return


if __name__ == "__main__":
    main()

"""FreezeWatchdog 集成测试（真实 MaaFramework + 真实 agent 进程 + 自定义控制器，不连模拟器）

默认加载仓库里的待提交版 agent（narutomobile/agent/custom/sink.py）：
    <python> tests/itest/itest_freeze_driver.py
用安装目录里的 agent/sink 跑：
    <python> tests/itest/itest_freeze_driver.py --install --install-dir <安装目录>

可选环境变量：
    MAA_INSTALL_DIR   安装目录（提供 maa 包所在 python 与 agent 代码）
    MAA_PYTHON        指定解释器
    ITEST_SCENARIOS   逗号分隔场景名，默认全部

场景：
    itest_gap_entry       两段静止之间插入 25 秒无采样时段 → 仅在恢复后满 30 秒取消
    itest_rate_entry      每 5 秒尝试识别一次（入口不匹配）→ 应被取消
    itest_entry           DirectHit 自循环 + 静态画面（缓存不更新，主动截图仍是同一帧）→ 应被取消
    itest_dynamic_entry   DirectHit 自循环 + 缓存不更新但主动截图可见画面在动 → 应正常成功
    itest_poll_entry      未命中轮询（NextList.Failed）+ 静态画面 → 应被取消
    itest_slow_entry      5000ms 慢轮询（DirectHit 自循环 + post_delay 5000）+ 静态画面 → 应被取消
    itest_color_entry     ColorMatch 命中循环 + 交替亮度（真实图像识别的动态对照）→ 应正常成功
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import numpy as np
from maa.agent_client import AgentClient
from maa.controller import CustomController
from maa.resource import Resource
from maa.tasker import Tasker

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
IDENT = "freezewd" + uuid.uuid4().hex[:16]

SCENARIOS = {
    "itest_gap_entry": dict(
        expect="cancel",
        mode="static",
        min_s=62,
        max_s=79,
        min_caps=15,
        limit=85,
        title="静止 8 秒，中断 25 秒，恢复后重新观察满 30 秒",
    ),
    "itest_rate_entry": dict(
        expect="cancel",
        mode="static",
        min_s=30,
        max_s=48,
        min_caps=10,
        limit=55,
        title="入口 ColorMatch 持续不命中，rate_limit 为 5000 ms",
    ),
    "itest_entry": dict(
        expect="cancel",
        mode="static",
        min_s=30,
        max_s=48,
        min_caps=8,
        limit=60,
        title="DirectHit 自循环 + 静态画面（缓存不更新，主动截图仍是同一帧）",
    ),
    "itest_dynamic_entry": dict(
        expect="success",
        mode="alternating",
        min_s=30,
        max_s=65,
        min_caps=8,
        limit=80,
        title="DirectHit 自循环 + 缓存不更新但主动截图可见画面在动（动态对照）",
    ),
    "itest_poll_entry": dict(
        expect="cancel",
        mode="static",
        min_s=30,
        max_s=48,
        min_caps=8,
        limit=60,
        title="未命中轮询（NextList.Failed）+ 静态画面",
    ),
    "itest_slow_entry": dict(
        expect="cancel",
        mode="static",
        min_s=30,
        max_s=50,
        min_caps=5,
        limit=65,
        title="5000ms 慢轮询（DirectHit 自循环 + post_delay 5000，缓存不更新）+ 静态画面",
    ),
    "itest_color_entry": dict(
        expect="success",
        mode="alternating",
        min_s=30,
        max_s=65,
        min_caps=20,
        limit=80,
        title="ColorMatch 命中循环 + 交替亮度（真实图像识别动态对照）",
    ),
}


class RecordingController(CustomController):
    """记录真实取图次数的自定义控制器。

    static      : 每次截图都返回同一张 128 灰帧（画面静止）
    alternating : 每次截图在 128 / 190 两种亮度间交替（画面在动，且 ColorMatch [100,200] 始终命中）
    """

    def __init__(self):
        self.mode = "static"
        self.screencap_calls = 0
        self._static = np.full((720, 1280, 3), 128, dtype=np.uint8)
        super().__init__()

    def set_mode(self, mode: str):
        self.mode = mode
        self.screencap_calls = 0

    def connect(self):
        return True

    def request_uuid(self):
        return "itest-uuid"

    def start_app(self, intent):
        return True

    def stop_app(self, intent):
        return True

    def screencap(self):
        self.screencap_calls += 1
        if self.mode == "alternating":
            v = 128 if self.screencap_calls % 2 else 190
            return np.full((720, 1280, 3), v, dtype=np.uint8)
        return self._static

    def click(self, x, y):
        return True

    def swipe(self, x1, y1, x2, y2, duration):
        return True

    def touch_down(self, contact, x, y, pressure):
        return True

    def touch_move(self, contact, x, y, pressure):
        return True

    def touch_up(self, contact):
        return True

    def click_key(self, keycode):
        return True

    def input_text(self, text):
        return True

    def key_down(self, keycode):
        return True

    def key_up(self, keycode):
        return True


def read_from(path: Path, start: int) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        f.seek(start)
        return f.read()


def run_scenario(tasker, ctrl, entry, spec, agent_log: Path):
    """返回 (ok, errors)。"""
    print(f"\n=== 场景 {entry}: {spec['title']} ===", flush=True)
    ctrl.set_mode(spec["mode"])
    log_start = agent_log.stat().st_size if agent_log.exists() else 0

    t0 = time.monotonic()
    job = tasker.post_task(entry)
    limit = float(spec.get("limit", 80))
    while not job.done and time.monotonic() - t0 < limit:
        time.sleep(0.2)
    elapsed = time.monotonic() - t0
    forced = False
    if not job.done:
        forced = True
        print(f"任务超过 {limit:.0f}s 仍未结束 → 测试强制 post_stop", flush=True)
        tasker.post_stop().wait()
        time.sleep(1.0)

    st = job.status
    caps = ctrl.screencap_calls
    time.sleep(0.5)
    detail = None
    try:
        detail = job.get()
    except Exception as e:  # noqa: BLE001
        print("job.get() err:", e)
    task_id = getattr(detail, "task_id", None)
    log_new = read_from(agent_log, log_start)
    print(
        f"耗时 {elapsed:.1f}s | succeeded={st.succeeded} failed={st.failed} cancelled={st.cancelled}"
        f" | 控制器实际取图={caps} | task_id={task_id}",
        flush=True,
    )

    errs = []
    if forced:
        errs.append("任务超上限未结束、由测试强制停止（不计通过）")
    expect = spec["expect"]
    if expect == "cancel":
        if not (st.cancelled and not st.failed and not st.succeeded):
            errs.append(
                f"期望被看门狗取消（cancelled=True, failed=False, succeeded=False），"
                f"实际 cancelled={st.cancelled} failed={st.failed} succeeded={st.succeeded}"
            )
        if not (spec["min_s"] <= elapsed <= spec["max_s"]):
            errs.append(f"耗时 {elapsed:.1f}s 不在 {spec['min_s']}~{spec['max_s']}s")
        records = [line for line in log_new.splitlines() if "画面已连续" in line]
        if task_id is None:
            errs.append("无法读取本次任务 ID，不能核验停止记录")
        elif len(records) != 1 or f"entry={entry}, task_id={task_id}," not in records[0]:
            errs.append(f"期望本次任务的唯一停止记录，实际为 {records!r}")
    else:
        if not (st.succeeded and not st.cancelled and not st.failed):
            errs.append(
                f"期望任务正常成功（succeeded=True, cancelled=False, failed=False），"
                f"实际 succeeded={st.succeeded} cancelled={st.cancelled} failed={st.failed}"
            )
        if not (spec.get("min_s", 0) <= elapsed <= spec["max_s"]):
            errs.append(f"耗时 {elapsed:.1f}s 不在 {spec.get('min_s', 0)}~{spec['max_s']}s")
        if "画面已连续" in log_new:
            errs.append("动态场景不应出现看门狗停止记录")

    if caps < spec.get("min_caps", 0):
        errs.append(f"控制器实际取图 {caps} 次 < 期望 ≥{spec['min_caps']}（主动截图复核未生效？）")
    if spec.get("max_caps") and caps > spec["max_caps"]:
        errs.append(f"控制器实际取图 {caps} 次 > 上限 {spec['max_caps']}（轮询速率不符合预期？）")
    if "Traceback (most recent call last)" in log_new:
        errs.append("agent 日志中出现 Traceback")

    return (len(errs) == 0), errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true", help="加载安装目录里的 agent/sink（默认用仓库里的待提交版）")
    ap.add_argument("--install-dir", default=os.environ.get("MAA_INSTALL_DIR", ""))
    ap.add_argument("--scenarios", default=os.environ.get("ITEST_SCENARIOS", ""))
    args = ap.parse_args()

    install = Path(args.install_dir) if args.install_dir else None
    if args.install and install is None:
        print("FAIL: --install 需要通过 --install-dir 或 MAA_INSTALL_DIR 指定安装目录")
        return 1
    python = os.environ.get("MAA_PYTHON") or (str(install / "python" / "python.exe") if install else "")
    if not python or not Path(python).exists():
        python = sys.executable

    if args.install:
        agent_script = install / "agent" / "main.py"
        agent_cwd = install
        print(f"[模式] 安装版: {agent_script}")
    else:
        agent_script = REPO_ROOT / "agent" / "main.py"
        agent_cwd = REPO_ROOT
        print(f"[模式] 仓库待提交版: {agent_script}")
    if not agent_script.exists():
        print(f"FAIL: agent 脚本不存在: {agent_script}")
        return 1

    names = [s.strip() for s in args.scenarios.split(",") if s.strip()] or list(SCENARIOS)
    for n in names:
        if n not in SCENARIOS:
            print(f"FAIL: 未知场景 {n}，可选: {list(SCENARIOS)}")
            return 1

    res = Resource()
    res.post_bundle(str(HERE / "resource")).wait()
    print("resource loaded:", res.loaded, flush=True)
    if not res.loaded:
        print("FAIL: resource bundle 加载失败")
        return 1

    ctrl = RecordingController()
    tasker = Tasker()
    if not tasker.bind(res, ctrl):
        print("FAIL: tasker.bind 失败")
        return 1

    workdir = Path(tempfile.mkdtemp(prefix="freezewd_itest_"))
    agent_log = workdir / "agent_child.log"
    log_f = open(agent_log, "w", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["FREEZE_WATCHDOG_ALERT"] = "0"  # 集成测试不弹真实消息框
    agent = subprocess.Popen(
        [python, "-u", str(agent_script), IDENT],
        cwd=str(agent_cwd),
        stdout=log_f,
        stderr=subprocess.STDOUT,
        env=env,
    )
    print("agent pid:", agent.pid, "| log:", agent_log, "| workdir:", workdir, flush=True)

    client = AgentClient(IDENT)
    results = {}
    try:
        if not client.bind(res) or not client.register_sink(res, ctrl, tasker):
            print("FAIL: 注册事件监听失败")
            return 1
        connected = False
        for _ in range(120):
            time.sleep(0.25)
            if agent.poll() is not None:
                print("FAIL: agent 进程提前退出, code =", agent.returncode)
                print(read_from(agent_log, 0)[-2000:])
                return 1
            try:
                if client.connect():
                    connected = True
                    break
            except Exception as e:  # noqa: BLE001
                print("connect attempt err:", e)
                time.sleep(0.5)
        if not connected:
            print("FAIL: 无法连接 agent")
            return 1
        for _ in range(100):
            if client.connected:
                break
            time.sleep(0.1)
        print("client.connected:", client.connected, flush=True)
        if not client.connected:
            print("FAIL: client 未连接")
            return 1

        for entry in names:
            ok, errs = run_scenario(tasker, ctrl, entry, SCENARIOS[entry], agent_log)
            results[entry] = (ok, errs)
            if ok:
                print(f"PASS: {entry}", flush=True)
            else:
                for e in errs:
                    print(f"FAIL: {entry} -> {e}", flush=True)
    finally:
        try:
            client.disconnect()
        except Exception as e:  # noqa: BLE001
            print("disconnect err:", e)
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()
            agent.wait()
        log_f.close()

    passed = sum(1 for ok, _ in results.values() if ok)
    print(f"\n{passed}/{len(results)} scenarios passed", flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

"""FreezeWatchdog 离线仿真测试（不需要模拟器，不需要真的 MaaFramework）

默认加载仓库里的 agent/custom/sink.py；可用环境变量 FREEZE_WATCHDOG_SINK 指定其它文件
（例如某个已安装版本的 agent/custom/sink.py）。

运行:
    <python> tests/test_freeze_watchdog.py
    # 或  pytest tests/test_freeze_watchdog.py
退出码 0 = 全部通过；1 = 有用例失败。
"""

import importlib.util
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
SINK_PATH = Path(os.environ.get("FREEZE_WATCHDOG_SINK", str(REPO_ROOT / "agent" / "custom" / "sink.py")))


# ---------------- 伪造 maa / utils，加载真实的 sink.py ----------------
class _StubLogger:
    def __init__(self):
        self.errors = []
        self.warnings = []

    def error(self, msg, *a, **k):
        self.errors.append(str(msg))

    def warning(self, msg, *a, **k):
        self.warnings.append(str(msg))

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        pass


LOGGER = _StubLogger()


class _AgentServer:
    @staticmethod
    def tasker_sink():
        return lambda cls: cls

    @staticmethod
    def context_sink():
        return lambda cls: cls


class _NotificationType:
    Starting = 1
    Succeeded = 2
    Failed = 3
    Cancelled = 4


class _TaskerEventSink:
    class TaskerTaskDetail:
        pass


class _ContextEventSink:
    class NodeNextListDetail:
        pass


def _register(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


with patch.dict(sys.modules):
    _register("maa")
    _register("maa.agent")
    _register("maa.agent.agent_server", AgentServer=_AgentServer)
    _register("maa.context", Context=object, ContextEventSink=_ContextEventSink)
    _register("maa.event_sink", NotificationType=_NotificationType)
    _register("maa.tasker", Tasker=object, TaskerEventSink=_TaskerEventSink)
    _register("utils", get_format_timestamp=lambda: "2000-01-01-00-00-00")
    _register("utils.logger", log_dir=Path("."), logger=LOGGER)
    _register("utils.utils", is_android=False)

    if not SINK_PATH.exists():
        raise SystemExit(f"sink.py not found: {SINK_PATH}")

    spec = importlib.util.spec_from_file_location("sink_under_test", str(SINK_PATH))
    sink = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sink)

Core = sink._FreezeWatchdogCore
TaskSink = sink.FreezeWatchdogTaskSink
CtxSink = sink.FreezeWatchdogContextSink
NT = _NotificationType

# 离线仿真不弹真实消息框（不吵桌面、不阻塞测试）；需要验证调用时各用例自行 patch _alert_stop
Core.ALERT_ON_STOP = False

# ---------------- 可控时钟（只替换 sink 模块里的 _monotonic / _sleep，不碰全局 time） ----------------
_clock = SimpleNamespace(now=1000.0)


def _advance(dt):
    _clock.now += dt


sink._monotonic = lambda: _clock.now
sink._sleep = lambda s: _advance(s)


class FakeJob:
    def __init__(self, done=True, succeeded=True, result=None):
        self.done = done
        self.succeeded = succeeded
        self._result = result

    def get(self, wait=False):
        return self._result


class FakeController:
    """cached_image 可以一直不变（模拟 DirectHit 不截图），只有主动截图才拿到新帧"""

    def __init__(self):
        self.image = None  # cached_image：最近一次截图缓存
        self.capture_provider = None  # 主动截图返回的帧；None 表示返回 cached_image
        self.capture_mode = "ok"  # ok / fail / never（never = 截图永不返回，模拟超时）
        self.capture_delay = 0.0  # 模拟一次主动截图耗时
        self.screencap_calls = 0  # 主动截图（真正取图）的次数

    @property
    def cached_image(self):
        if isinstance(self.image, Exception):
            raise self.image
        return self.image

    def post_screencap(self):
        self.screencap_calls += 1
        if self.capture_delay:
            _advance(self.capture_delay)
        if self.capture_mode == "never":
            return FakeJob(done=False)
        if self.capture_mode == "fail":
            return FakeJob(done=True, succeeded=False)
        img = self.capture_provider() if self.capture_provider is not None else self.image
        return FakeJob(done=True, succeeded=True, result=img)


class StopJob:
    """post_stop() 返回的 Job 最小替身（真实 maa.Job 有 job_id 与 failed）"""

    def __init__(self, job_id=200000002, failed=False):
        self.job_id = job_id
        self.failed = failed


class FakeTasker:
    def __init__(self, controller=None):
        self.controller = controller or FakeController()
        self.stop_calls = 0
        self.stop_at = None

    def post_stop(self):
        self.stop_calls += 1
        self.stop_at = _clock.now
        return StopJob()


class Harness:
    """一个 Tasker + 两个 sink 的测试夹具"""

    def __init__(self, controller=None):
        self.tasker = FakeTasker(controller)
        self.ctx = SimpleNamespace(tasker=self.tasker)
        self.task_sink = TaskSink()
        self.ctx_sink = CtxSink()
        self.t0 = None
        self.task_id = None

    def start_task(self, task_id=1, entry="test_entry"):
        self.t0 = _clock.now
        self.task_id = task_id
        self.task_sink.on_tasker_task(self.tasker, NT.Starting, SimpleNamespace(task_id=task_id, entry=entry))

    def end_task(self, task_id=None, noti=NT.Succeeded):
        tid = self.task_id if task_id is None else task_id
        self.task_sink.on_tasker_task(self.tasker, noti, SimpleNamespace(task_id=tid, entry="test_entry"))

    def sample(self, noti=NT.Failed, node="test_node", task_id=None, parent_task_id=None):
        tid = self.task_id if task_id is None else task_id
        self.ctx_sink.on_node_next_list(
            self.ctx, noti, SimpleNamespace(name=node, task_id=tid, parent_task_id=parent_task_id)
        )

    def context_task(self, task_id, parent_task_id, is_start=True):
        noti = NT.Starting if is_start else NT.Succeeded
        self.ctx_sink.on_context_task(self.ctx, noti, SimpleNamespace(task_id=task_id, parent_task_id=parent_task_id))


def reset():
    Core._states.clear()
    Core._parents.clear()
    Core._unattributed_warn_time = 0.0
    LOGGER.errors.clear()
    LOGGER.warnings.clear()


def frame(rng):
    return rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)


def solid(v=100):
    return np.full((720, 1280, 3), v, dtype=np.uint8)


def run_for(h, seconds, step=0.5, task_id=None, parent_task_id=None, on_tick=None):
    """固定推进 seconds 秒（无论是否已经触发停止都继续喂帧），最后再断言调用次数"""
    end = _clock.now + seconds
    while _clock.now < end - 1e-9:
        if on_tick is not None:
            on_tick()
        h.sample(task_id=task_id, parent_task_id=parent_task_id)
        _advance(step)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ---------------- 用例 ----------------
def test_static_stops_once_and_stops_probing():
    """缓存与主动截图都是同一张图：约 30 秒停止；停止后继续喂 10 秒不重复触发、也不再截图"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid(100)
    run_for(h, 40.0)
    check(h.tasker.stop_calls == 1, f"post_stop 调用 {h.tasker.stop_calls} 次，应为 1")
    elapsed = h.tasker.stop_at - h.t0
    check(29.5 <= elapsed <= 33.0, f"触发时刻 {elapsed:.1f}s 应在 30s 附近")
    shots = h.tasker.controller.screencap_calls
    check(shots >= 10, f"主动截图 {shots} 次，应周期性复核（>=10）")
    run_for(h, 10.0)
    check(h.tasker.stop_calls == 1, f"停止后仍继续调用 post_stop：{h.tasker.stop_calls}")
    check(h.tasker.controller.screencap_calls == shots, "停止后不应再发起主动截图")
    h.end_task()
    check(len(Core._states) == 0, "任务结束后状态应清理")


def test_directhit_cache_old_but_screen_moving_no_stop():
    """复审场景：DirectHit 不截图，cached_image 一直是旧帧；主动截图每次拿到新画面 → 不误停"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid(100)  # 老缓存，永远不变
    rng = np.random.default_rng(7)
    h.tasker.controller.capture_provider = lambda: frame(rng)  # 实际画面一直在动
    run_for(h, 60.0)
    check(h.tasker.stop_calls == 0, "画面实际在动（主动截图可见）不应触发停止")
    check(h.tasker.controller.screencap_calls >= 20, "应通过主动截图确认画面，而不是只看缓存")


def test_directhit_static_with_stale_cache_stops():
    """复审场景：DirectHit 缓存不更新、主动截图证明画面仍静止 → 应停止"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid(100)
    run_for(h, 40.0)
    check(h.tasker.stop_calls == 1, "主动截图确认画面静止 30 秒应停止")
    elapsed = h.tasker.stop_at - h.t0
    check(30.0 <= elapsed <= 33.0, f"触发时刻 {elapsed:.1f}s 应在 30~33s")
    check(h.tasker.controller.screencap_calls >= 10, "主动截图次数应 >= 10")


def test_slow_polling_5s_static_stops():
    """复审场景：5000ms 轮询（Team_dash 有 rate_limit 5000）+ 静态画面 → 不能被 5 秒间隔保护反复清零"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid(100)
    run_for(h, 45.0, step=5.0)
    check(h.tasker.stop_calls == 1, "5 秒轮询的静态画面也应触发停止")
    elapsed = h.tasker.stop_at - h.t0
    check(29.0 <= elapsed <= 36.0, f"触发时刻 {elapsed:.1f}s 应在 30s 附近")


def test_probe_timeout_is_acquisition_fault_not_stop():
    """主动截图一直不返回：只告警，不判定静止、不误停"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid(100)
    h.tasker.controller.capture_mode = "never"
    run_for(h, 40.0)
    check(h.tasker.stop_calls == 0, "采集超时不应触发停止")
    check(any("主动截图复核失败" in m for m in LOGGER.warnings), "应记录主动截图失败告警")
    check(len(LOGGER.warnings) <= 3, f"告警应限频（实际 {len(LOGGER.warnings)} 条）")
    calls = h.tasker.controller.screencap_calls
    check(calls >= 2, "失败后应周期性重试主动截图")
    check(calls <= 8, f"失败后退避应限制主动截图次数（40 秒内 {calls} 次）")


def test_dynamic_cache_changes_no_probe():
    """缓存每帧都在变（真实战斗）：走快通道，不需要额外主动截图"""
    reset()
    h = Harness()
    h.start_task()
    rng = np.random.default_rng(2)
    run_for(h, 60.0, on_tick=lambda: setattr(h.tasker.controller, "image", frame(rng)))
    check(h.tasker.stop_calls == 0, "持续变化的画面不应触发")
    check(h.tasker.controller.screencap_calls == 0, "缓存画面在变时不应额外主动截图")


def test_change_resets_timer():
    reset()
    h = Harness()
    h.start_task()
    rng = np.random.default_rng(3)
    a, b = frame(rng), frame(rng)
    h.tasker.controller.image = a
    run_for(h, 20.0)
    check(h.tasker.stop_calls == 0, "前 20 秒不应触发")
    h.tasker.controller.image = b
    run_for(h, 20.0)
    check(h.tasker.stop_calls == 0, "画面变化后计时应重置（再 20 秒不应触发）")
    run_for(h, 14.0)
    check(h.tasker.stop_calls == 1, "从变化点起约 30 秒应触发")


def test_task_switch_resets():
    reset()
    h = Harness()
    h.start_task(task_id=1)
    h.tasker.controller.image = solid(100)
    run_for(h, 20.0)
    h.end_task()
    h.start_task(task_id=2)
    run_for(h, 20.0)
    check(h.tasker.stop_calls == 0, "新任务应重新计时")


def test_small_animation_no_stop():
    reset()
    h = Harness()
    h.start_task()
    rng = np.random.default_rng(5)
    base = frame(rng)
    ctrl = h.tasker.controller

    def tick():
        f = base.copy()
        y = 200 + (int(_clock.now * 2) % 300)
        f[y : y + 60, 400:460] = rng.integers(0, 255, (60, 60, 3), dtype=np.uint8)
        ctrl.image = f

    run_for(h, 60.0, on_tick=tick)
    check(h.tasker.stop_calls == 0, "小块动画不应触发")


def test_slow_drift_no_stop():
    """整屏灰度缓慢上升：单帧差 < 阈值 12，但相对基准帧累积变化 → 不应误判静止"""
    reset()
    h = Harness()
    h.start_task()
    start = _clock.now

    def tick():
        v = min(int((_clock.now - start) * 5), 255)
        h.tasker.controller.image = solid(v)

    run_for(h, 40.0, on_tick=tick)
    check(h.tasker.stop_calls == 0, "缓慢渐变不应触发")


def test_no_sample_for_35s_rebaselines():
    """超过 35 秒没有任何采样 → 无法证明持续静止，重建基线"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid(100)
    h.sample()
    _advance(40.0)
    h.sample()
    check(h.tasker.stop_calls == 0, "40 秒无采样后的一帧不应判静止")
    run_for(h, 20.0)
    check(h.tasker.stop_calls == 0, "重建基线后 20 秒不应触发")
    run_for(h, 14.0)
    check(h.tasker.stop_calls == 1, "重建基线后约 30 秒应触发")


def test_missing_frames_then_recover():
    reset()
    h = Harness()
    h.start_task()
    ctrl = h.tasker.controller
    ctrl.image = None
    ctrl.capture_mode = "fail"
    run_for(h, 15.0)
    check(h.tasker.stop_calls == 0, "拿不到画面时不应触发停止")
    check(any("主动截图复核失败" in m for m in LOGGER.warnings), "拿不到画面应记录采集故障")

    ctrl.capture_mode = "ok"
    ctrl.image = solid(100)
    run_for(h, 20.0)
    check(h.tasker.stop_calls == 0, "画面恢复后应重新计时（20 秒不应触发）")
    run_for(h, 14.0)
    check(h.tasker.stop_calls == 1, "画面恢复后约 30 秒应触发")


def test_two_taskers_isolated():
    reset()
    a, b = Harness(), Harness()
    a.start_task(task_id=11)
    b.start_task(task_id=22)
    a.tasker.controller.image = solid(100)
    b.tasker.controller.image = solid(100)
    run_for(a, 40.0, task_id=11)
    check(a.tasker.stop_calls == 1, "a 应触发停止")
    check(b.tasker.stop_calls == 0, "b 不应受影响")
    a.end_task(task_id=11)
    b.end_task(task_id=22)


def test_subtask_parent_chain_with_two_tasks():
    """多任务并存：子任务事件按 parent_task_id 归属，而不是丢弃或错归"""
    reset()
    a, b = Harness(), Harness()
    a.start_task(task_id=11)
    b.start_task(task_id=22)
    a.tasker.controller.image = solid(100)
    b.tasker.controller.image = solid(100)
    run_for(a, 40.0, task_id=999, parent_task_id=11)  # a 的子上下文任务 999，父任务 11
    check(a.tasker.stop_calls == 1, "子任务事件应沿 parent_task_id 归属到 a")
    check(b.tasker.stop_calls == 0, "b 不应受影响")
    a.end_task(task_id=11)
    b.end_task(task_id=22)


def test_subtask_events_fallback_single_task():
    """只有唯一外层任务、事件又没有 parent_task_id 时回退归属"""
    reset()
    h = Harness()
    h.start_task(task_id=1)
    h.tasker.controller.image = solid(100)
    run_for(h, 40.0, task_id=999)
    check(h.tasker.stop_calls == 1, "唯一外层任务应接住未知 task_id 的事件")
    h.end_task(task_id=1)


def test_unattributed_events_skipped_and_rate_limited():
    """两个外层任务并存、事件既匹配不上也无法追溯父任务 → 跳过并限频记一条 warning"""
    reset()
    a, b = Harness(), Harness()
    a.start_task(task_id=11)
    b.start_task(task_id=22)
    a.tasker.controller.image = solid(100)
    b.tasker.controller.image = solid(100)
    run_for(a, 65.0, task_id=999, parent_task_id=998)
    check(a.tasker.stop_calls == 0 and b.tasker.stop_calls == 0, "无法归属的事件不应记到任何任务头上")
    warns = [m for m in LOGGER.warnings if "无法归属" in m]
    check(2 <= len(warns) <= 3, f"无法归属事件应限频记录（65 秒约 2~3 条，实际 {len(warns)} 条）")
    a.end_task(task_id=11)
    b.end_task(task_id=22)


def test_sample_without_task_no_crash():
    reset()
    h = Harness()
    h.tasker.controller.image = solid(100)
    h.sample()
    check(h.tasker.stop_calls == 0, "没有任务状态时采样应直接忽略")


def test_gap_after_verified_stillness():
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid()
    run_for(h, 8)
    _advance(25)
    resumed = _clock.now
    run_for(h, 30)
    check(not h.tasker.stop_calls, "25 秒无观测不能并入静止计时")
    run_for(h, 5)
    check(h.tasker.stop_calls == 1 and h.tasker.stop_at >= resumed + 30, "恢复后应独立计满 30 秒")


def _outage(cache_available):
    reset()
    h = Harness()
    h.start_task()
    c = h.tasker.controller
    c.image = solid()
    run_for(h, 8)
    c.capture_mode = "fail"
    if not cache_available:
        c.image = None
    run_for(h, 45)
    check(not h.tasker.stop_calls, "主动截图连续失败时不应停止")
    c.capture_mode = "ok"
    c.capture_provider = lambda: solid()
    resumed = _clock.now
    run_for(h, 30)
    check(not h.tasker.stop_calls, "复核恢复不能沿用中断前的计时")
    run_for(h, 8)
    check(h.tasker.stop_calls == 1 and h.tasker.stop_at >= resumed + 30, "复核恢复后应能重新触发")


def test_outage_with_readable_stale_cache():
    _outage(True)


def test_outage_without_cache():
    _outage(False)


def test_delayed_submission_never_counts():
    reset()
    h = Harness()
    h.start_task()
    c = h.tasker.controller
    c.image = solid()
    c.capture_delay = 4
    run_for(h, 45)
    check(not h.tasker.stop_calls and LOGGER.warnings, "提交截图耗时已超过 3 秒时应丢弃结果并告警")


def test_delayed_result_never_counts():
    reset()

    class SlowResult(FakeJob):
        def get(self, wait=False):
            _advance(4)
            return solid()

    ctrl = FakeController()
    ctrl.post_screencap = lambda: SlowResult()
    status, img = Core._capture(ctrl)
    check(status == "timeout" and img is None, "读取结果超时同样不能计为证据")


def test_subtask_parent_from_context_only():
    reset()
    a, b = Harness(), Harness()
    a.start_task(11)
    b.start_task(22)
    a.context_task(33, 11)
    a.context_task(44, 33)
    a.tasker.controller.image = solid()
    run_for(a, 40, task_id=44)
    check(a.tasker.stop_calls == 1 and b.tasker.stop_calls == 0, "应沿之前记录的两级父链归属")


def test_inflight_result_from_replaced_task():
    reset()
    h = Harness()
    h.start_task(1)
    c = h.tasker.controller
    c.image = solid()
    h.sample()
    _advance(2)

    def replace_task():
        h.end_task()
        h.start_task(1)
        return solid()

    c.capture_provider = replace_task
    h.sample()
    check(Core._states[1].baseline is None, "同 ID 的新任务不得继承上一任务正在获取的画面")


def test_recover_controller_exception():
    reset()
    h = Harness()
    h.start_task()

    class BrokenTasker:
        @property
        def controller(self):
            raise RuntimeError("controller disconnected")

    h.ctx.tasker = BrokenTasker()
    run_for(h, 4)
    check(not Core._states[1].probing, "读取控制器异常后不能永久锁住采样状态")
    h.ctx.tasker = h.tasker
    h.tasker.controller.image = solid()
    run_for(h, 40)
    check(h.tasker.stop_calls == 1, "控制器恢复应继续检测")


def test_retry_after_stop_submission_exception():
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid()
    original = h.tasker.post_stop

    def fail_once():
        h.tasker.post_stop = original
        raise RuntimeError("failed to submit")

    h.tasker.post_stop = fail_once
    run_for(h, 50)
    check(h.tasker.stop_calls == 1, "停止请求提交异常后应重新复核再尝试")
    check(h.tasker.stop_at >= h.t0 + 35, "重试必须退避")


def test_observations_every_ten_seconds():
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid()
    run_for(h, 42, step=10.2)
    check(h.tasker.stop_calls == 1, "约 10 秒一轮的连续有效观测仍应生效")


def _switch_during_stop_log(next_id):
    """强制在判定静止和提交停止请求之间结束旧任务。"""
    reset()
    h = Harness()
    h.start_task(11, entry="old")
    h.tasker.controller.image = solid()
    old_state = Core._states[11]

    def switch(msg):
        check("画面已连续" in msg and old_state.stopping, "切换时机应在旧任务触发判定后")
        h.end_task()
        if next_id is not None:
            h.start_task(next_id, entry="new")

    with patch.object(LOGGER, "error", side_effect=switch) as recorded:
        run_for(h, 33)
        check(recorded.call_count == 1, "必须实际走到停止日志")
    check(h.tasker.stop_calls == 0, "结束或切换任务后不应发送旧任务的停止请求")
    if next_id is None:
        check(not Core._states, "结束后应清除旧任务")
    else:
        current = Core._states[next_id]
        check(current is not old_state and not current.stopping, "新状态不能继承旧停止标记")
        run_for(h, 35)
        check(h.tasker.stop_calls == 1 and h.tasker.stop_at - h.t0 >= 30, "新任务应独立计时且只停止一次")


def test_end_before_stop():
    _switch_during_stop_log(None)


def test_switch_before_stop():
    _switch_during_stop_log(22)


def test_reused_id_before_stop():
    _switch_during_stop_log(11)


def test_alert_once_after_stop_submitted():
    """停止请求成功提交后应弹一次提示（且只弹一次）；参数带入口/节点/静止秒数"""
    reset()
    h = Harness()
    h.start_task(entry="alert_entry")
    h.tasker.controller.image = solid()
    with patch.object(Core, "_alert_stop", side_effect=lambda *a, **k: None) as m:
        run_for(h, 40)
        check(h.tasker.stop_calls == 1, "应停止一次")
        check(m.call_count == 1, f"停止后应调用 1 次弹窗提示（实际 {m.call_count}）")
        args = m.call_args.args
        check(args[0] == "alert_entry" and args[2] == "test_node", f"弹窗参数异常: {args!r}")
        check(args[3] >= 30.0, f"弹窗应携带静止秒数: {args[3]!r}")
        run_for(h, 10)
        check(m.call_count == 1, "停止后继续采样不应重复弹窗")


def test_alert_not_called_when_task_replaced_before_stop():
    """判定后任务已结束/被替换（停止请求没提交）→ 不弹窗"""
    reset()
    h = Harness()
    h.start_task(11, entry="old")
    h.tasker.controller.image = solid()

    def switch(msg):
        if "画面已连续" in msg:
            h.end_task()
            h.start_task(22, entry="new")

    with patch.object(LOGGER, "error", side_effect=switch):
        with patch.object(Core, "_alert_stop", side_effect=lambda *a, **k: None) as m:
            run_for(h, 33)
            check(h.tasker.stop_calls == 0, "旧任务被替换后不应提交停止请求")
            check(m.call_count == 0, f"没提交停止请求就不应弹窗（实际 {m.call_count}）")


def test_alert_not_called_when_stop_submission_fails_first():
    """post_stop 第一次抛异常 → 先不弹窗；重试提交成功后才弹一次"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid()
    original = h.tasker.post_stop
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("failed to submit")
        h.tasker.post_stop = original
        return original()

    h.tasker.post_stop = flaky
    with patch.object(Core, "_alert_stop", side_effect=lambda *a, **k: None) as m:
        run_for(h, 50)
        check(h.tasker.stop_calls == 1, "重试后应最终成功停止一次")
        check(m.call_count == 1, f"只有提交成功后才弹一次（实际 {m.call_count}）")
        check(m.call_args.args[0] == "test_entry", "弹窗参数应带入口")


def _stop_rejected_then_retry(bad_return, label):
    """post_stop 首次返回无效/失败 Job → 不弹窗、放开重试，受理成功后才弹一次"""
    reset()
    h = Harness()
    h.start_task()
    h.tasker.controller.image = solid()
    original = h.tasker.post_stop
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] == 1:
            return bad_return
        h.tasker.post_stop = original
        return original()

    h.tasker.post_stop = flaky
    with patch.object(Core, "_alert_stop", side_effect=lambda *a, **k: None) as m:
        run_for(h, 50)
        check(h.tasker.stop_calls == 1, f"{label} 后应退避重试并最终成功停止一次")
        check(h.tasker.stop_at >= h.t0 + 35, f"{label} 后重试必须退避")
        check(m.call_count == 1, f"{label} 只有受理成功后才弹一次（实际 {m.call_count}）")
        check(any("停止请求未被受理" in e for e in LOGGER.errors), f"{label} 应记录未受理日志")


def test_stop_invalid_job_retried():
    _stop_rejected_then_retry(StopJob(job_id=0), "返回无效 Job(job_id=0)")


def test_stop_failed_job_retried():
    _stop_rejected_then_retry(StopJob(job_id=200000003, failed=True), "返回失败 Job")


def test_stop_none_job_retried():
    _stop_rejected_then_retry(None, "post_stop 返回 None")


def test_display_names_for_alert():
    """弹窗任务/节点尽量显示中文：entry→tasks 里的任务名；node→focus 文本"""
    check(sink._strip_tags('<font color="DeepSkyBlue">喂豚豚</font>') == "喂豚豚", "应去掉 font 标签")
    fake_ctx = SimpleNamespace(
        get_node_data=lambda name: (
            {"focus": {"Node.Action.Starting": "<font color='red'>喂豚豚</font>"}} if name == "feed_pig" else None
        )
    )
    check(sink._node_display_name(fake_ctx, "feed_pig") == "喂豚豚", "应取节点的 focus 中文提示")
    check(sink._node_display_name(fake_ctx, "no_such_node") == "no_such_node", "没有 focus 时应退回节点 id")
    names = sink._load_task_names()
    expect_name = "火影情报社(beta)"
    check(names.get("naruto_club") == expect_name, f"entry 应映射到任务中文名（实际 {names.get('naruto_club')!r}）")


CASES = [
    test_end_before_stop,
    test_switch_before_stop,
    test_reused_id_before_stop,
    test_alert_once_after_stop_submitted,
    test_alert_not_called_when_task_replaced_before_stop,
    test_alert_not_called_when_stop_submission_fails_first,
    test_stop_invalid_job_retried,
    test_stop_failed_job_retried,
    test_stop_none_job_retried,
    test_display_names_for_alert,
    test_gap_after_verified_stillness,
    test_outage_with_readable_stale_cache,
    test_outage_without_cache,
    test_delayed_submission_never_counts,
    test_delayed_result_never_counts,
    test_subtask_parent_from_context_only,
    test_inflight_result_from_replaced_task,
    test_recover_controller_exception,
    test_retry_after_stop_submission_exception,
    test_observations_every_ten_seconds,
    test_static_stops_once_and_stops_probing,
    test_directhit_cache_old_but_screen_moving_no_stop,
    test_directhit_static_with_stale_cache_stops,
    test_slow_polling_5s_static_stops,
    test_probe_timeout_is_acquisition_fault_not_stop,
    test_dynamic_cache_changes_no_probe,
    test_change_resets_timer,
    test_task_switch_resets,
    test_small_animation_no_stop,
    test_slow_drift_no_stop,
    test_no_sample_for_35s_rebaselines,
    test_missing_frames_then_recover,
    test_two_taskers_isolated,
    test_subtask_parent_chain_with_two_tasks,
    test_subtask_events_fallback_single_task,
    test_unattributed_events_skipped_and_rate_limited,
    test_sample_without_task_no_crash,
]


def main():
    failed = 0
    for case in CASES:
        try:
            case()
            print(f"PASS  {case.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {case.__name__}: {e}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} passed  (sink={SINK_PATH})")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

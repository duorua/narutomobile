"""
任务事件监听器

在任务开始时检查模拟器分辨率是否为 16:9,如果不是则停止任务并输出警告。
任务取消时保存最近采样的控制器缓存截图。
全局画面静止看门狗：连续一段时间画面没有变化时，请求停止当前任务并弹窗提醒。
"""

import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.context import Context, ContextEventSink
from maa.event_sink import NotificationType
from maa.tasker import Tasker, TaskerEventSink
from numpy import ndarray
from PIL import Image
from utils import get_format_timestamp
from utils.logger import log_dir, logger
from utils.utils import is_android

SCREENSHOT_SAMPLE_INTERVAL = 1.0


@dataclass
class _StopScreenshot:
    last_sample: float = float("-inf")
    image: ndarray | None = None


_active_screenshots: dict[int, _StopScreenshot] = {}

# 目标宽高比：16:9
TARGET_RATIO = 16.0 / 9.0
# 容差范围（±2%）
TOLERANCE = 0.02
# 无需游戏画面即可执行的纯工具/控制任务，跳过 16:9 比例校验
SKIP_CHECK_ENTRIES = frozenset(
    {
        "MaaTaskerPostStop",
        "cleanup_maafw_bak_logs",
        "complete",
        "debug",
        "tip",
        "exit_naruto",
    }
)


def is_aspect_ratio_16x9(width: int, height: int) -> bool:
    """
    检查给定的尺寸是否大约为 16:9
    同时处理横屏(16:9)和竖屏(9:16)方向
    """
    if width <= 0 or height <= 0:
        return False

    ratio = calculate_aspect_ratio(width, height)

    # 检查比例是否在 16:9 的容差范围内
    return abs(ratio - TARGET_RATIO) <= TARGET_RATIO * TOLERANCE


def calculate_aspect_ratio(width: int, height: int) -> float:
    """
    计算宽高比，始终返回 较大/较小 的比值
    这样可以统一处理横屏和竖屏方向
    """
    w = float(width)
    h = float(height)

    # 始终返回较大值/较小值，以统一方向
    if w > h:
        return w / h
    return h / w


@AgentServer.tasker_sink()
class AspectRatioChecker(TaskerEventSink):
    """
    分辨率检查器
    在任务开始时检查设备分辨率是否为 16:9
    """

    def on_tasker_task(
        self,
        tasker: Tasker,
        noti_type: NotificationType,
        detail: TaskerEventSink.TaskerTaskDetail,
    ):
        # 只在任务开始时检查
        if noti_type != NotificationType.Starting:
            return

        # 忽略停止任务及无需游戏画面的纯工具任务
        if detail.entry in SKIP_CHECK_ENTRIES:
            logger.debug(f"任务 {detail.entry} 无需游戏画面，跳过分辨率检查")
            return

        # 每次任务开始时都检查（不再使用 _checked 标志）
        logger.debug(f"任务开始前检查分辨率 - task_id: {detail.task_id}, entry: {detail.entry}")

        # 获取控制器
        controller = tasker.controller
        if controller is None:
            logger.error("无法获取控制器")
            return

        # 优先读取控制器当前分辨率（首帧未截屏前静默返回 (0, 0)，避免访问 cached_image 触发 C++ ERR）
        width, height = 0, 0
        try:
            resolution = controller.resolution
            if resolution is not None:
                width, height = int(resolution[0]), int(resolution[1])
        except Exception as e:
            logger.debug(f"读取控制器分辨率失败({e})，改为尝试主动截图")

        if width <= 0 or height <= 0:
            try:
                img = controller.post_screencap().wait().get()
            except Exception as e:
                logger.error(f"无法获取截图: {e}")
                return

            if img is None:
                logger.error("无法获取截图")
                return

            height, width = img.shape[:2]

        logger.debug(f"截图尺寸: {width} x {height}")

        # 检查宽高比
        if not is_aspect_ratio_16x9(width, height):
            actual_ratio = calculate_aspect_ratio(width, height)
            if is_android:
                hint = "MaaAutoNaruto 仅支持 16:9 比例，安卓端请开启后台模式并使用 720P/1080P 虚拟屏"
            else:
                hint = "MaaAutoNaruto 仅支持 16:9 比例，推荐调整为: 1920x1080"
            logger.error(f"当前分辨率比例不匹配！任务已停止。当前: {width}x{height} (比例: {actual_ratio:.4f})，{hint}")

            # 停止任务
            tasker.post_stop()
        else:
            logger.debug(f"分辨率检查通过: {width}x{height} (16:9)")


@AgentServer.tasker_sink()
class StopScreenshotSink(TaskerEventSink):
    """在原任务取消时保存已采样的缓存截图。"""

    def on_tasker_task(
        self,
        tasker: Tasker,
        noti_type: NotificationType,
        detail: TaskerEventSink.TaskerTaskDetail,
    ) -> None:
        if noti_type not in (
            NotificationType.Succeeded,
            NotificationType.Failed,
            NotificationType.Cancelled,
        ):
            return

        screenshot = _active_screenshots.pop(detail.task_id, None)
        if noti_type != NotificationType.Cancelled or screenshot is None or screenshot.image is None:
            return

        try:
            image = screenshot.image
            if image.ndim == 3 and image.shape[2] == 3:
                image = image[:, :, ::-1]  # BGR 转 RGB

            log_dir.mkdir(parents=True, exist_ok=True)
            path = log_dir / f"{get_format_timestamp()}.stop.{detail.task_id}.png"
            Image.fromarray(image).save(path)
            logger.info(f"任务取消时保存最近采样的缓存截图: {path}")
        except Exception as e:
            logger.warning(f"任务取消时保存截图失败 - task_id: {detail.task_id}: {e}")


@AgentServer.context_sink()
class StopScreenshotSampler(ContextEventSink):
    def on_node_next_list(
        self,
        context: Context,
        noti_type: NotificationType,
        detail: ContextEventSink.NodeNextListDetail,
    ) -> None:
        if noti_type != NotificationType.Starting or detail.parent_task_id:
            return

        # Tasker.Starting 中的反向 RPC 可能让 Agent 先处理首轮 NextList。
        screenshot = _active_screenshots.get(detail.task_id)
        if screenshot is None:
            screenshot = _StopScreenshot()
            _active_screenshots[detail.task_id] = screenshot

        now = monotonic()
        if now - screenshot.last_sample < SCREENSHOT_SAMPLE_INTERVAL:
            return

        # 框架正在等待 Context 回调，可读取控制器缓存；DirectHit 可能沿用上一帧。
        screenshot.last_sample = now
        try:
            image = context.tasker.controller.cached_image
            if image.size:
                screenshot.image = image
        except Exception as e:
            logger.debug(f"停止截图采样失败 - task_id: {detail.task_id}: {e}")


# ---------------------------------------------------------------------------
# 画面静止看门狗（全局防卡死）
#
# 事件通道（MaaFramework 6.x agent 事件分发实测）：
#   - @AgentServer.tasker_sink() 只收得到 Tasker.Task.*（外层任务的开始/结束）；
#   - 节点级事件（Node.*）必须挂 @AgentServer.context_sink()（ContextEventSink）；
#   - context.tasker 的句柄与 tasker_sink 回调里的 tasker 句柄在 agent 进程里
#     不是同一个值（每次回调都会变），所以状态按「任务 id」关联，不按句柄关联。
#   - 子上下文（context.run_task 等）事件带自己的 task_id 和 parent_task_id：
#     先按 task_id 找状态，找不到就沿 parent_task_id 链往上找；仍无法确定
#     归属的事件跳过并限频记录，不记到别的任务头上。
#
# 采样点选 Node.NextList 的 Succeeded / Failed：每轮 next 列表识别结束都会
# 触发（命中/未命中都算），既覆盖“自循环节点”，也覆盖“一直不匹配的等待循环”。
#
# “新画面”的确认：
#   - cached_image 只是“最近一次截图缓存”。节点不要求截图时（如 DirectHit
#     自循环），它可以一直是同一张旧图——“缓存没变”不能当作“画面没变”的证据。
#   - 缓存画面相对基准帧变了 → 说明确实有过新截图，是可信的“画面在动”，
#     立即刷新基准帧与计时；
#   - 缓存画面没变（或缓存为空）→ 只在疑似静止阶段按 PROBE_INTERVAL_SEC 限频
#     调用 controller.post_screencap() 主动取一张新截图来确认：
#       · 新截图与基准帧不同 → 画面在动，重置计时；
#       · 新截图与基准帧相同 → 记一次“静止确证样本”；
#       · 主动截图超时/失败 → 采集异常（限频告警、不计静止、不误停）。
#   只有“满 THRESHOLD_SEC”且“至少 MIN_STILL_SAMPLES 次主动截图确证”才停止。
# ---------------------------------------------------------------------------


# 时钟/休眠函数单独成模块级变量，便于离线测试替换（不影响全局 time 模块）
_monotonic = time.monotonic
_sleep = time.sleep

# 停止任务后是否弹带提示音的消息框（仅 Windows 生效）。
# 可用环境变量 FREEZE_WATCHDOG_ALERT=0 关闭（集成测试启动 agent 时会带上，避免弹窗卡住测试机）
_ALERT_ENABLED = os.environ.get("FREEZE_WATCHDOG_ALERT", "1").strip().lower() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# 弹窗里用的中文可读名称（任务名、节点名）
# ---------------------------------------------------------------------------
_TASK_NAMES: dict[str, str] | None = None


def _strip_tags(text: str) -> str:
    """去掉 <font ...> 之类的标签，得到纯文本。"""
    return re.sub(r"<[^>]+>", "", str(text)).strip()


def _load_task_names() -> dict[str, str]:
    """entry → 中文任务名（来自项目 tasks/*.json 的 task[].name；首次调用时加载，失败返回空表）。"""
    global _TASK_NAMES
    if _TASK_NAMES is None:
        names: dict[str, str] = {}
        try:
            root = Path(__file__).resolve().parents[2]
            files = sorted((root / "assets" / "tasks").glob("*.json")) + sorted((root / "tasks").glob("*.json"))
            for fp in files:
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                for task in data.get("task") or []:
                    if not isinstance(task, dict):
                        continue
                    entry, name = task.get("entry"), task.get("name")
                    if isinstance(entry, str) and isinstance(name, str) and name and entry not in names:
                        names[entry] = name
        except Exception:
            pass
        _TASK_NAMES = names
    return _TASK_NAMES


def _node_display_name(context, node_name: str) -> str:
    """节点在 pipeline 里配置的中文提示（focus 文本，如“喂豚豚”）；取不到就退回节点 id。"""
    if not node_name:
        return node_name or ""
    try:
        data = context.get_node_data(node_name)
    except Exception:
        data = None
    if isinstance(data, dict) and isinstance(data.get("focus"), dict):
        for value in data["focus"].values():
            if isinstance(value, str) and value.strip():
                text = _strip_tags(value)
                if text:
                    return text
    return node_name


class _FreezeState:
    """一个外层任务（task_id）的看门狗状态。"""

    __slots__ = (
        "task_id",
        "entry",
        "baseline",
        "last_change",
        "last_valid_time",
        "last_sample_time",
        "last_probe_time",
        "probe_not_before",
        "probe_failed_since",
        "last_probe_warn",
        "still_samples",
        "stopping",
        "probing",
    )

    def __init__(self, task_id: int, entry: str):
        self.task_id = task_id
        self.entry = entry
        self.baseline = None  # 最近一次确认“画面变了”时的签名帧（基准帧）
        self.last_change = None  # 最近一次确认变化（或重建基线）的时刻
        self.last_valid_time = None  # 上一次有效观测的时刻
        self.last_sample_time = float("-inf")  # 上一次采样尝试的时刻，用于节流
        self.last_probe_time = float("-inf")  # 上一次发起主动截图复核的时刻
        self.probe_not_before = 0.0  # 主动截图失败后的冷却截止时刻
        self.probe_failed_since = None  # 连续主动截图失败的起始时刻
        self.last_probe_warn = None  # 上一次主动截图失败告警的时刻
        self.still_samples = 0  # 当前静止期内“主动截图确证仍与基准帧相同”的次数
        self.stopping = False  # 已请求过 post_stop，避免重复触发
        self.probing = False  # 正在等待主动截图结果（避免并发重复请求）


class _FreezeWatchdogCore:
    THRESHOLD_SEC = 30.0  # 连续多少秒画面不变 → 停止任务
    MIN_SAMPLE_INTERVAL = 0.2  # 两次采样尝试的最小间隔（秒）
    MAX_SAMPLE_GAP_SEC = 12.0  # 容纳 5 秒轮询和一次漏采。更长的证据中断须重新计时
    PROBE_START_AFTER_SEC = 1.5  # 基准帧刷新后多久仍无变化，才开始主动截图复核
    PROBE_INTERVAL_SEC = 2.0  # 主动截图复核的最小间隔（限频）
    PROBE_FAIL_BACKOFF_SEC = 5.0  # 主动截图失败后的冷却（避免反复阻塞事件回调线程）
    CAPTURE_TIMEOUT_SEC = 3.0  # 一次主动截图最多等多久（秒）
    MIN_STILL_SAMPLES = 3  # 触发停止前至少要有多少次主动截图确认“仍与基准帧相同”
    PROBE_WARN_INTERVAL_SEC = 30.0  # 主动截图失败告警的最小间隔
    UNATTRIBUTED_WARN_INTERVAL_SEC = 30.0  # 无法归属事件日志的最小间隔
    DIFF_THRESHOLD = 12  # 灰度差超过这个值算该像素“变了”（0-255）
    CHANGED_RATIO = 0.002  # 变化像素占比 ≥ 这个值算“画面在动”

    _lock = threading.Lock()
    _states: dict[int, _FreezeState] = {}
    _parents: dict[int, int] = {}  # 子任务 task_id -> parent_task_id
    _unattributed_warn_time = 0.0
    ALERT_ON_STOP = _ALERT_ENABLED  # 停止后弹窗+提示音（仅 Windows）
    _alert_lock = threading.Lock()  # 保护 _alert_proc
    _alert_proc = None  # 正在显示的提示框子进程（没关掉之前不再叠弹）
    # 提示框由独立子进程显示（DETACHED/无窗口），不占用也不依赖 agent 进程
    _ALERT_HELPER = (
        "import ctypes, os, threading, time, winsound\n"
        "try:\n"
        "    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))\n"
        "except Exception:\n"
        "    try:\n"
        "        ctypes.windll.shcore.SetProcessDpiAwareness(2)\n"
        "    except Exception:\n"
        "        try:\n"
        "            ctypes.windll.user32.SetProcessDPIAware()\n"
        "        except Exception:\n"
        "            pass\n"
        "def _ring():\n"
        "    wav = os.environ.get('FREEZE_WATCHDOG_ALERT_WAV', '')\n"
        "    if not wav or not os.path.exists(wav):\n"
        "        wav = os.path.join(os.environ.get('SystemRoot', 'C:/Windows'), 'Media', 'Windows Exclamation.wav')\n"
        "    try:\n"
        "        if os.path.exists(wav):\n"
        "            for _ in range(2):\n"
        "                winsound.PlaySound(wav, winsound.SND_FILENAME)\n"
        "                time.sleep(0.25)\n"
        "        else:\n"
        "            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)\n"
        "    except Exception:\n"
        "        try:\n"
        "            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)\n"
        "        except Exception:\n"
        "            pass\n"
        "threading.Thread(target=_ring, daemon=True).start()\n"
        "ctypes.windll.user32.MessageBoxW("
        "0, os.environ.get('FREEZE_WATCHDOG_ALERT_TEXT', ''),"
        " os.environ.get('FREEZE_WATCHDOG_ALERT_TITLE', 'FreezeWatchdog'), 0x51030)\n"
    )

    @classmethod
    def on_task_start(cls, task_id, entry):
        with cls._lock:
            cls._states[task_id] = _FreezeState(task_id, entry)
            cls._parents.pop(task_id, None)

    @classmethod
    def on_task_end(cls, task_id):
        with cls._lock:
            cls._states.pop(task_id, None)
            cls._parents.pop(task_id, None)
            stale = [k for k, v in cls._parents.items() if v == task_id]
            for k in stale:
                cls._parents.pop(k, None)

    @classmethod
    def on_context_task(cls, is_start: bool, task_id, parent_task_id):
        if task_id is None:
            return
        with cls._lock:
            if is_start:
                if task_id not in cls._states and parent_task_id:
                    cls._parents[task_id] = parent_task_id
            else:
                cls._parents.pop(task_id, None)

    @classmethod
    def _resolve_state_locked(cls, task_id, parent_task_id):
        """按 task_id → parent_task_id 链查找外层任务状态；找不到返回 None。"""
        if task_id is not None and task_id in cls._states:
            return cls._states[task_id]
        if task_id is not None and parent_task_id:
            cls._parents[task_id] = parent_task_id
        # NextList 可能省略父 ID，先查 Context.Task.Starting 留下的映射。
        pid = parent_task_id or (cls._parents.get(task_id) if task_id is not None else None)
        has_parent = pid is not None
        seen = set()
        while pid is not None and pid not in seen:
            seen.add(pid)
            st = cls._states.get(pid)
            if st is not None:
                return st
            pid = cls._parents.get(pid)
        # 没有明确的父子关系、且当前只有一个活动外层任务 → 归给它
        if not has_parent and parent_task_id is None and len(cls._states) == 1:
            return next(iter(cls._states.values()))
        return None

    @classmethod
    def on_sample(cls, context, task_id, parent_task_id, node_name: str):
        now = _monotonic()

        with cls._lock:
            st = cls._resolve_state_locked(task_id, parent_task_id)
            if st is None:
                if now - cls._unattributed_warn_time >= cls.UNATTRIBUTED_WARN_INTERVAL_SEC:
                    cls._unattributed_warn_time = now
                    logger.warning(
                        f"[FreezeWatchdog] 收到无法归属到外层任务的节点事件，已跳过"
                        f"（task_id={task_id}, parent_task_id={parent_task_id}, node={node_name}）"
                    )
                return
            if st.stopping or st.probing:
                return
            if now - st.last_sample_time < cls.MIN_SAMPLE_INTERVAL:
                return
            st.last_sample_time = now

            st.probing = True

        # 读取代理对象和截图可能阻塞。锁只保护状态，同一任务只允许一个采样在途。
        try:
            cls._sample_once(context, st, node_name)
        finally:
            with cls._lock:
                st.probing = False

    @classmethod
    def _sample_once(cls, context, st, node_name):
        try:
            tasker = context.tasker
            controller = tasker.controller
        except Exception as exc:
            with cls._lock:
                if cls._states.get(st.task_id) is st and _monotonic() >= st.probe_not_before:
                    cls._note_probe_failure_locked(st, _monotonic(), type(exc).__name__)
            return
        try:
            sig = cls._signature(controller.cached_image)
        except Exception:
            sig = None

        now = _monotonic()
        with cls._lock:
            if cls._states.get(st.task_id) is not st:
                return
            if sig is not None:
                if st.baseline is None or cls._is_changed(sig, st.baseline):
                    cls._rebaseline(st, sig, now)
                    return
                # 读到相同缓存无法证明采集链路正常，绝不能续期 last_valid_time。
                if now - st.last_change < cls.PROBE_START_AFTER_SEC:
                    return
            if now < st.probe_not_before or now - st.last_probe_time < cls.PROBE_INTERVAL_SEC:
                return
            st.last_probe_time = now

        status, img = cls._capture(controller)
        now = _monotonic()
        fresh = cls._signature(img) if status == "ok" else None
        with cls._lock:
            # 截图期间任务可能退出，甚至以同一 ID 建立了新状态。
            if cls._states.get(st.task_id) is not st:
                return
            if fresh is None:
                cls._note_probe_failure_locked(st, now, "empty" if status == "ok" else status)
                return

            st.probe_failed_since = None
            # 不管缓存为空、失效还是反复读到同一张图，都按可靠观测的间隔判定。
            if (
                st.last_valid_time is None
                or now - st.last_valid_time > cls.MAX_SAMPLE_GAP_SEC
                or cls._is_changed(fresh, st.baseline)
            ):
                cls._rebaseline(st, fresh, now)
                return

            st.last_valid_time = now
            st.still_samples += 1
            still_sec = now - st.last_change
            if still_sec < cls.THRESHOLD_SEC or st.still_samples < cls.MIN_STILL_SAMPLES:
                return
            st.stopping = True

        logger.error(
            f"画面已连续 {still_sec:.1f} 秒没有变化（疑似模拟器/游戏卡死），请求停止任务"
            f"（entry={st.entry}, task_id={st.task_id}, node={node_name},"
            f" 静止期主动截图确证={st.still_samples}）"
        )
        # 同步调用提交后再核对返回的 Job；跨进程调用留在锁外，避免回调互锁。
        with cls._lock:
            if cls._states.get(st.task_id) is not st or not st.stopping:
                return
        ok, reason = cls._submit_stop(tasker)
        if not ok:
            # 请求未被受理（抛异常 / 返回无效或失败 Job）：放开重试，退避后重新复核，且不弹提示。
            with cls._lock:
                if cls._states.get(st.task_id) is st:
                    st.stopping = False
                    st.probe_not_before = _monotonic() + cls.PROBE_FAIL_BACKOFF_SEC
            logger.error(f"[FreezeWatchdog] 停止请求未被受理，稍后重新复核（task_id={st.task_id}）：{reason}")
            return
        # 停止请求已受理（异步）：弹一个带提示音的消息框提醒用户（独立子进程，不阻塞事件回调）
        task_name = _load_task_names().get(st.entry, st.entry)
        node_label = _node_display_name(context, node_name)
        cls._alert_stop(st.entry, st.task_id, node_name, still_sec, task_name=task_name, node_label=node_label)

    @classmethod
    def _submit_stop(cls, tasker):
        """提交 post_stop 并核对返回的 Job。返回 (ok, reason)；reason 仅在失败时有意义。"""
        try:
            job = tasker.post_stop()
        except Exception as exc:
            return False, f"提交异常：{type(exc).__name__}: {exc}"
        if job is None:
            return False, "post_stop 返回空"
        try:
            job_id = int(job.job_id)
        except Exception as exc:
            return False, f"返回的 Job 无效（读不到 job_id）：{type(exc).__name__}: {exc}"
        if job_id == 0:
            # 与 MaaInvalidId 一致：Tasker 未就绪/提交失败时返回 0
            return False, "返回无效 Job（job_id=0）"
        try:
            failed = bool(job.failed)
        except Exception as exc:
            return False, f"读取 Job 状态失败：{type(exc).__name__}: {exc}"
        if failed:
            return False, f"返回失败 Job（job_id={job_id}）"
        return True, ""

    @classmethod
    def _alert_stop(cls, entry, task_id, node_name, still_sec, task_name=None, node_label=None):
        """提交停止请求后弹一个带提示音的置顶消息框（仅 Windows）。

        用独立的 python 子进程显示：不阻塞事件回调线程，也不依赖 agent 进程存活
        （任务队列结束、agent 被关闭时，提示框仍留在桌面上）。
        同一时间只保留一个提示框：前一个还没关掉时，后续触发不再叠弹。
        """
        if not cls.ALERT_ON_STOP or sys.platform != "win32":
            return
        with cls._alert_lock:
            proc = cls._alert_proc
            if proc is not None and proc.poll() is None:
                return
            task_text = f"{task_name}（{entry}）" if task_name and task_name != entry else f"{entry}"
            node_text = f"{node_label}（{node_name}）" if node_label and node_label != node_name else f"{node_name}"
            text = (
                f"检测到画面长时间静止（连续 {still_sec:.1f} 秒没有变化），疑似模拟器/游戏卡死。\n"
                f"已请求停止当前任务（task_id={task_id}）。\n\n"
                f"任务：{task_text}\n"
                f"节点：{node_text}\n\n"
                f"请检查模拟器状态；确认正常后在 MFAAvalonia 重新开始任务。"
            )
            title = "画面静止，已请求停止任务"
            try:
                import subprocess

                env = dict(os.environ)
                env["FREEZE_WATCHDOG_ALERT_TEXT"] = text
                env["FREEZE_WATCHDOG_ALERT_TITLE"] = title
                # 提示音：优先使用可选的 agent/custom/alert.wav（用户自行放置）；缺失时回退系统提示音
                env["FREEZE_WATCHDOG_ALERT_WAV"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alert.wav")
                # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP：不闪黑框、独立进程组
                flags = 0x08000000 | 0x00000200
                cls._alert_proc = subprocess.Popen(
                    [sys.executable, "-c", cls._ALERT_HELPER],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                    close_fds=True,
                )
            except Exception as exc:
                logger.warning(f"[FreezeWatchdog] 弹出停止提示框失败：{exc}")

    @classmethod
    def _note_probe_failure_locked(cls, st: _FreezeState, now: float, status: str):
        if st.probe_failed_since is None:
            st.probe_failed_since = now
        # 失败后退避一段时间再试，避免设备卡顿/截图超时时反复阻塞事件回调线程
        st.probe_not_before = now + cls.PROBE_FAIL_BACKOFF_SEC
        if st.last_probe_warn is None or now - st.last_probe_warn >= cls.PROBE_WARN_INTERVAL_SEC:
            st.last_probe_warn = now
            logger.warning(
                f"[FreezeWatchdog] 主动截图复核失败（{status}），"
                f"已 {now - st.probe_failed_since:.1f} 秒无法确认画面是否变化，"
                f"暂不判定静止（entry={st.entry}, task_id={st.task_id}）"
            )

    @classmethod
    def _capture(cls, controller):
        """主动请求一张新截图（带超时）。返回 (status, image)，status ∈ ok / timeout / error / empty。"""
        # 同步的跨进程调用无法强行打断，但返回时超过总预算的图不可采信。
        deadline = _monotonic() + cls.CAPTURE_TIMEOUT_SEC
        try:
            job = controller.post_screencap()
            while _monotonic() < deadline:
                if job.done:
                    break
                _sleep(min(0.02, max(0.0, deadline - _monotonic())))
            else:
                return "timeout", None
            if _monotonic() >= deadline:
                return "timeout", None
            if not job.succeeded:
                return "error", None
            img = job.get()
            if _monotonic() >= deadline:
                return "timeout", None
        except Exception:
            return "error", None
        if img is None or getattr(img, "size", 0) == 0:
            return "empty", None
        return "ok", img

    @classmethod
    def _rebaseline(cls, st: _FreezeState, sig, now: float):
        st.baseline = sig
        st.last_valid_time = now
        st.probe_failed_since = None
        st.last_change = now
        st.still_samples = 0

    @classmethod
    def _is_changed(cls, sig, baseline) -> bool:
        return float((np.abs(sig - baseline) > cls.DIFF_THRESHOLD).mean()) >= cls.CHANGED_RATIO

    @staticmethod
    def _signature(img):
        """把截图缩成 36x64 的灰度小图，作为“画面有没有变”的签名。"""
        if not isinstance(img, np.ndarray) or img.ndim not in (2, 3) or not img.size:
            return None
        h, w = img.shape[:2]
        if h <= 0 or w <= 0:
            return None
        ys = np.linspace(0, h - 1, 36).astype(int)
        xs = np.linspace(0, w - 1, 64).astype(int)
        small = img[ys[:, None], xs]
        if small.ndim == 3:
            small = small[:, :, :3].mean(axis=2)
        return small.astype(np.int16)


@AgentServer.tasker_sink()
class FreezeWatchdogTaskSink(TaskerEventSink):
    """任务级生命周期：外层任务开始 → 建状态；结束 → 清状态。"""

    def on_tasker_task(self, tasker, noti_type, detail):
        if noti_type == NotificationType.Starting:
            _FreezeWatchdogCore.on_task_start(detail.task_id, detail.entry)
        else:
            _FreezeWatchdogCore.on_task_end(detail.task_id)


@AgentServer.context_sink()
class FreezeWatchdogContextSink(ContextEventSink):
    """上下文级采样：每轮 next 列表识别结束（命中或未命中）时检查画面。"""

    def on_context_task(self, context, noti_type, detail):
        _FreezeWatchdogCore.on_context_task(
            noti_type == NotificationType.Starting,
            getattr(detail, "task_id", None),
            getattr(detail, "parent_task_id", None),
        )

    def on_node_next_list(self, context, noti_type, detail):
        if noti_type not in (NotificationType.Succeeded, NotificationType.Failed):
            return
        _FreezeWatchdogCore.on_sample(
            context,
            getattr(detail, "task_id", None),
            getattr(detail, "parent_task_id", None),
            getattr(detail, "name", ""),
        )

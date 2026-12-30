from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils.logger import logger

from ..utils import click

# 720p (1280x720) 实测区域
ROI_TOP_LIVE_TAB = (310, 0, 120, 63)
ROI_TOP_ACTIVITY_TAB = (846, 0, 88, 63)
ROI_LEFT_MENU = (30, 50, 140, 660)
ROI_LIVE_BADGE = (30, 70, 120, 45)
ROI_REWARD_TITLE = (840, 65, 360, 65)
ROI_REWARD_PANEL = (840, 120, 360, 460)
ROI_OPEN_TIME_HINT = (840, 600, 360, 80)

PROGRESS_PATTERN = re.compile(r"[(（]?\s*(\d+)\s*/\s*(\d+)\s*[)）]?")
OPEN_TIME_PATTERN = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})\s*开启")
BEIJING_TZ = timezone(timedelta(hours=8))


@dataclass
class OcrItem:
    text: str
    box: tuple[int, int, int, int]


@dataclass
class WatchPanelState:
    claim_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    claimed_count: int = 0
    uncompleted_count: int = 0
    progress_pairs: list[tuple[int, int]] = field(default_factory=list)

    @property
    def has_any_status(self) -> bool:
        return bool(self.claim_boxes) or self.claimed_count > 0 or self.uncompleted_count > 0

    @property
    def is_all_claimed(self) -> bool:
        return not self.claim_boxes and self.uncompleted_count == 0 and self.claimed_count > 0

    @property
    def max_total(self) -> int | None:
        if not self.progress_pairs:
            return None
        return max(total for _, total in self.progress_pairs)

    @property
    def current_minutes(self) -> int | None:
        if not self.progress_pairs:
            return None
        target = self.max_total
        assert target is not None
        for cur, total in self.progress_pairs:
            if total == target:
                return cur
        return max(cur for cur, _ in self.progress_pairs)

    @property
    def remaining_minutes(self) -> int | None:
        if self.max_total is None or self.current_minutes is None:
            return None
        return max(0, self.max_total - self.current_minutes)


def parse_watch_panel(items: Sequence[OcrItem]) -> WatchPanelState:
    """解析「观赛领奖」右侧面板的 OCR 结果。"""
    state = WatchPanelState()
    seen_totals: dict[int, int] = {}

    for item in items:
        text = item.text.strip()
        if not text:
            continue

        if "已领取" in text:
            state.claimed_count += 1
        elif "领取" in text:
            state.claim_boxes.append(item.box)
        elif "未完成" in text:
            state.uncompleted_count += 1

        for match in PROGRESS_PATTERN.finditer(text):
            cur, total = int(match.group(1)), int(match.group(2))
            if total <= 0 or cur > total:
                continue
            prev = seen_totals.get(total)
            if prev is None or cur > prev:
                seen_totals[total] = cur

    state.claim_boxes.sort(key=lambda b: b[1])
    state.progress_pairs = sorted((cur, total) for total, cur in seen_totals.items())
    return state


def parse_open_time_minutes(items: Sequence[OcrItem]) -> tuple[int, str] | None:
    """从底部提示提取今日观赛任务开启时间,返回 (总分钟数, 'HH:MM')。"""
    for item in items:
        match = OPEN_TIME_PATTERN.search(item.text)
        if not match:
            continue
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour * 60 + minute, f"{hour:02d}:{minute:02d}"
    return None


def _beijing_now_minutes() -> int:
    now = datetime.now(BEIJING_TZ)
    return now.hour * 60 + now.minute


def compute_wait_seconds(
    remaining_minutes: int | None,
    round_idx: int,
    probe_seconds: int,
    buffer_seconds: int,
    budget_seconds: float,
) -> int:
    """计算本轮在直播页需要等待的秒数。"""
    if budget_seconds <= 0:
        return 0
    if remaining_minutes is None:
        raw_wait = probe_seconds
    else:
        raw_wait = max(1, remaining_minutes) * 60 + buffer_seconds
        if round_idx == 1:
            raw_wait = min(raw_wait, probe_seconds)
    return int(min(raw_wait, budget_seconds))


def _scan_ocr(context: Context, roi: tuple[int, int, int, int], expected: list[str] | None = None) -> list[OcrItem]:
    """截屏并返回指定 ROI 内全部 OCR 命中项。"""
    context.tasker.controller.post_screencap().wait()
    image = context.tasker.controller.cached_image
    if image is None:
        return []

    param: dict[str, object] = {"roi": list(roi)}
    if expected is not None:
        param["expected"] = expected

    reco_detail = context.run_recognition(
        "event_watch_ocr_probe",
        image,
        {
            "event_watch_ocr_probe": {
                "recognition": {
                    "type": "OCR",
                    "param": param,
                }
            }
        },
    )
    if reco_detail is None:
        return []

    results = reco_detail.filtered_results if expected is not None else reco_detail.all_results
    if not results:
        return []

    items: list[OcrItem] = []
    for res in results:
        text = getattr(res, "text", None)
        box = getattr(res, "box", None)
        if text and box is not None and len(box) == 4:
            items.append(OcrItem(text=str(text), box=(int(box[0]), int(box[1]), int(box[2]), int(box[3]))))
    return items


def _find_text_box(
    context: Context,
    roi: tuple[int, int, int, int],
    expected: list[str],
) -> tuple[int, int, int, int] | None:
    items = _scan_ocr(context, roi, expected=expected)
    return items[0].box if items else None


def _sleep_interruptible(context: Context, seconds: float, sleep_fn: Callable[[float], None] = sleep) -> bool:
    """可中断等待,返回 True 表示完整等待结束,False 表示收到停止信号。"""
    end = monotonic() + seconds
    while monotonic() < end:
        if context.tasker.stopping:
            return False
        sleep_fn(min(1.0, max(0.05, end - monotonic())))
    return not context.tasker.stopping


def _ensure_watch_reward_page(context: Context, sleep_fn: Callable[[float], None] = sleep) -> bool:
    """确保当前位于「赛事中心 -> 活动 -> 观赛领奖」页面。"""
    for _ in range(3):
        if context.tasker.stopping:
            return False

        if _find_text_box(context, ROI_REWARD_TITLE, ["观看赛事", "丰厚奖励"]):
            return True

        watch_tab = _find_text_box(context, ROI_LEFT_MENU, ["观赛领奖"])
        if watch_tab is not None:
            logger.info("点击左侧「观赛领奖」页签")
            click(context, *watch_tab)
            if not _sleep_interruptible(context, 1.0, sleep_fn):
                return False
            continue

        activity_tab = _find_text_box(context, ROI_TOP_ACTIVITY_TAB, ["活动"])
        if activity_tab is not None:
            logger.info("切回顶部「活动」页签")
            click(context, *activity_tab)
            if not _sleep_interruptible(context, 1.0, sleep_fn):
                return False
            continue

        if not _sleep_interruptible(context, 0.8, sleep_fn):
            return False

    return _find_text_box(context, ROI_REWARD_TITLE, ["观看赛事", "丰厚奖励"]) is not None


def _switch_to_live_tab(context: Context, sleep_fn: Callable[[float], None] = sleep) -> bool:
    """切回顶部「直播」页签并确认处于「直播中/重播中」状态。"""
    for attempt in range(2):
        if context.tasker.stopping:
            return False

        if _find_text_box(context, ROI_LIVE_BADGE, ["直播中", "重播中"]) is not None:
            return True

        live_tab = _find_text_box(context, ROI_TOP_LIVE_TAB, ["直播"])
        if live_tab is not None:
            logger.info("切换到顶部「直播」页签")
            click(context, *live_tab)
            if not _sleep_interruptible(context, 2.5 if attempt == 0 else 3.0, sleep_fn):
                return False
        else:
            if not _sleep_interruptible(context, 1.0, sleep_fn):
                return False

    return _find_text_box(context, ROI_LIVE_BADGE, ["直播中", "重播中"]) is not None


def _claim_all_rewards(context: Context, sleep_fn: Callable[[float], None] = sleep) -> tuple[int, WatchPanelState]:
    """点击右侧面板全部「领取奖励」按钮,返回 (本次领取次数, 最新面板状态)。"""
    claimed_clicks = 0
    state = WatchPanelState()

    for _ in range(8):
        if context.tasker.stopping:
            break

        state = parse_watch_panel(_scan_ocr(context, ROI_REWARD_PANEL))
        if not state.has_any_status:
            if not _sleep_interruptible(context, 1.0, sleep_fn):
                break
            state = parse_watch_panel(_scan_ocr(context, ROI_REWARD_PANEL))

        if not state.claim_boxes:
            break

        target_box = state.claim_boxes[0]
        logger.info(f"点击「领取奖励」按钮: {target_box}")
        click(context, *target_box)
        claimed_clicks += 1
        # 等待「领取成功,奖励已发送到邮箱~」提示条淡出,避免遮挡后续档位 OCR
        if not _sleep_interruptible(context, 2.0, sleep_fn):
            break

    return claimed_clicks, state


def _wait_while_live(
    context: Context,
    wait_seconds: int,
    check_interval_seconds: int,
    sleep_fn: Callable[[float], None] = sleep,
    clock_fn: Callable[[], float] = monotonic,
) -> str:
    """
    在直播页分段等待指定秒数。
    返回: "completed" | "stopped" | "not_live"
    """
    deadline = clock_fn() + wait_seconds
    next_live_check = clock_fn() + check_interval_seconds

    while True:
        if context.tasker.stopping:
            return "stopped"

        now = clock_fn()
        if now >= deadline:
            return "completed"

        if now >= next_live_check:
            if _find_text_box(context, ROI_LIVE_BADGE, ["直播中", "重播中"]) is None:
                # 二次复核,避免切换画面或瞬间缓冲误判
                if not _sleep_interruptible(context, 2.0, sleep_fn):
                    return "stopped"
                if _find_text_box(context, ROI_LIVE_BADGE, ["直播中", "重播中"]) is None:
                    logger.warning("直播页未检测到「直播中/重播中」,提前结束本轮等待")
                    return "not_live"
            next_live_check = clock_fn() + check_interval_seconds

        step = min(1.0, max(0.05, deadline - clock_fn()))
        sleep_fn(step)


def _parse_params(raw_param: str | None) -> dict[str, int]:
    defaults = {
        "max_wait_minutes": 20,
        "probe_seconds": 130,
        "buffer_seconds": 25,
        "check_interval_seconds": 30,
        "max_rounds": 4,
    }
    if not raw_param:
        return defaults
    try:
        parsed = json.loads(raw_param)
        if isinstance(parsed, dict):
            for key in defaults:
                if key in parsed:
                    val = int(parsed[key])
                    if (key == "max_wait_minutes" and val >= 0) or val > 0:
                        defaults[key] = val
    except (ValueError, TypeError) as exc:
        logger.warning(f"EventWatchRewardLoop 参数解析失败,使用默认值: {exc}")
    return defaults


@AgentServer.custom_action("EventWatchRewardLoop")
class EventWatchRewardLoop(CustomAction):
    """
    赛事中心每日观赛领奖闭环：
    1. 检查「活动 -> 观赛领奖」面板,领掉所有可领奖励；
    2. 若已全部领取则立刻结束；
    3. 若仍有未完成档位,切回「直播」确认处于「直播中/重播中」并精准等待剩余时长；
    4. 首轮探测若进度未增长（如未到当日开启时间）则安全提前退出,避免空挂。
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        params = _parse_params(argv.custom_action_param)
        max_wait_seconds = params["max_wait_minutes"] * 60
        probe_seconds = params["probe_seconds"]
        buffer_seconds = params["buffer_seconds"]
        check_interval_seconds = params["check_interval_seconds"]
        max_rounds = params["max_rounds"]

        start_ts = monotonic()
        prev_minutes: int | None = None
        live_ended = False

        for round_idx in range(1, max_rounds + 1):
            if context.tasker.stopping:
                logger.info("赛事观赛领奖收到停止信号,退出")
                return CustomAction.RunResult(success=False)

            if not _ensure_watch_reward_page(context):
                logger.info("未进入「观赛领奖」页面（可能当前休赛期无此活动）,安全退出")
                return CustomAction.RunResult(success=True)

            claimed_clicks, state = _claim_all_rewards(context)
            logger.info(
                f"[第{round_idx}轮] 观赛面板状态: claimed={state.claimed_count}, "
                f"uncompleted={state.uncompleted_count}, progress={state.current_minutes}/{state.max_total}, "
                f"本次领取={claimed_clicks}"
            )

            if state.is_all_claimed:
                logger.info("今日赛事观赛奖励已全部领取完成！")
                return CustomAction.RunResult(success=True)

            if not state.has_any_status:
                logger.warning("观赛领奖面板未识别到有效状态,安全退出")
                return CustomAction.RunResult(success=False)

            if params["max_wait_minutes"] == 0:
                logger.info("当前为「仅领取不挂机」模式,已完成当前可领奖励领取")
                return CustomAction.RunResult(success=True)

            if live_ended:
                logger.info("直播已结束,已领取当前可领奖励,本次未领满全部档位")
                return CustomAction.RunResult(success=False)

            if round_idx == 1:
                open_info = parse_open_time_minutes(_scan_ocr(context, ROI_OPEN_TIME_HINT))
                if open_info is not None:
                    open_minutes, open_label = open_info
                    now_minutes = _beijing_now_minutes()
                    if now_minutes < open_minutes:
                        logger.info(
                            f"当前北京时间 {now_minutes // 60:02d}:{now_minutes % 60:02d} "
                            f"早于今日观赛开启时间 {open_label},跳过挂机"
                        )
                        return CustomAction.RunResult(success=False)

            if round_idx > 1 and claimed_clicks == 0:
                if (
                    prev_minutes is not None
                    and state.current_minutes is not None
                    and state.current_minutes <= prev_minutes
                ):
                    logger.warning(
                        f"观赛进度未增长 ({prev_minutes} -> {state.current_minutes}),"
                        "可能未到今日任务开启时间或当前直播不计入时长,提前安全退出"
                    )
                    return CustomAction.RunResult(success=False)

            elapsed = monotonic() - start_ts
            budget = max_wait_seconds - elapsed
            if budget <= 0:
                logger.info(f"已达最大等待时长上限 ({params['max_wait_minutes']} 分钟),本次未领满全部档位")
                return CustomAction.RunResult(success=False)

            wait_seconds = compute_wait_seconds(
                remaining_minutes=state.remaining_minutes,
                round_idx=round_idx,
                probe_seconds=probe_seconds,
                buffer_seconds=buffer_seconds,
                budget_seconds=budget,
            )
            if wait_seconds <= 0:
                return CustomAction.RunResult(success=False)

            prev_minutes = state.current_minutes

            if not _switch_to_live_tab(context):
                logger.info("当前未检测到「直播中/重播中」,跳过挂机并安全退出")
                return CustomAction.RunResult(success=False)

            logger.info(
                f"开始观赛挂机: 预计等待 {wait_seconds} 秒 "
                f"(当前进度 {state.current_minutes}/{state.max_total},第{round_idx}轮)"
            )
            wait_status = _wait_while_live(
                context=context,
                wait_seconds=wait_seconds,
                check_interval_seconds=check_interval_seconds,
            )
            if wait_status == "stopped":
                logger.info("挂机等待期间收到停止信号,退出")
                return CustomAction.RunResult(success=False)
            if wait_status == "not_live":
                live_ended = True

        # 超过轮次上限前最后回到领奖页把已达标的奖励收一次
        if not context.tasker.stopping and _ensure_watch_reward_page(context):
            _, final_state = _claim_all_rewards(context)
            if final_state.is_all_claimed:
                logger.info("今日赛事观赛奖励已全部领取完成！")
                return CustomAction.RunResult(success=True)
        logger.info("赛事观赛领奖达到轮次上限,本次未领满全部档位")
        return CustomAction.RunResult(success=False)

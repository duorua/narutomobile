from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1] / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from custom.action import event_watch as ew  # noqa: E402


class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


def make_context(*, stopping: bool = False):
    return SimpleNamespace(
        tasker=SimpleNamespace(
            stopping=stopping,
            controller=SimpleNamespace(
                cached_image=object(),
                post_screencap=lambda: SimpleNamespace(wait=lambda: None),
                post_click=lambda x, y: SimpleNamespace(wait=lambda: None),
            ),
        )
    )


def make_argv(params: dict | None = None):
    return SimpleNamespace(custom_action_param=json.dumps(params) if params is not None else "")


def test_parse_watch_panel_real_ocr():
    items = [
        ew.OcrItem("观赛一分钟", (930, 145, 99, 24)),
        ew.OcrItem("(1/1)", (928, 177, 53, 24)),
        ew.OcrItem("已领取", (1088, 158, 73, 28)),
        ew.OcrItem("观赛五分钟", (930, 236, 99, 23)),
        ew.OcrItem("(5/5)", (930, 270, 48, 19)),
        ew.OcrItem("领取奖励", (1085, 251, 77, 24)),
        ew.OcrItem("观赛十分钟", (930, 329, 99, 24)),
        ew.OcrItem("(8/10)", (930, 363, 60, 20)),
        ew.OcrItem("未完成", (1088, 341, 73, 29)),
        ew.OcrItem("观赛十五分钟", (930, 418, 118, 22)),
        ew.OcrItem("（8/15）", (929, 450, 63, 23)),
        ew.OcrItem("未完成", (1088, 430, 73, 27)),
    ]
    state = ew.parse_watch_panel(items)
    assert state.claimed_count == 1
    assert state.uncompleted_count == 2
    assert state.claim_boxes == [(1085, 251, 77, 24)]
    assert state.max_total == 15
    assert state.current_minutes == 8
    assert state.remaining_minutes == 7
    assert not state.is_all_claimed


def test_parse_watch_panel_all_claimed():
    items = [
        ew.OcrItem("(1/1)", (928, 177, 53, 24)),
        ew.OcrItem("已领取", (1088, 158, 73, 28)),
        ew.OcrItem("(5/5)", (930, 270, 48, 19)),
        ew.OcrItem("已领取", (1088, 251, 73, 28)),
        ew.OcrItem("(10/10)", (930, 363, 60, 20)),
        ew.OcrItem("已领取", (1088, 341, 73, 29)),
        ew.OcrItem("(15/15)", (929, 450, 63, 23)),
        ew.OcrItem("已领取", (1088, 430, 73, 27)),
    ]
    state = ew.parse_watch_panel(items)
    assert state.is_all_claimed is True
    assert state.remaining_minutes == 0


def test_parse_open_time_minutes():
    items = [ew.OcrItem("注：今日观看任务于16：30开启", (881, 627, 264, 18))]
    assert ew.parse_open_time_minutes(items) == (16 * 60 + 30, "16:30")
    assert ew.parse_open_time_minutes([ew.OcrItem("12月2日-12月20日", (321, 676, 167, 22))]) is None


def test_compute_wait_seconds():
    # 首轮受 probe_seconds 限制
    assert ew.compute_wait_seconds(7, round_idx=1, probe_seconds=130, buffer_seconds=25, budget_seconds=1200) == 130
    # 首轮仅剩 1 分钟直接精确等待 85 秒
    assert ew.compute_wait_seconds(1, round_idx=1, probe_seconds=130, buffer_seconds=25, budget_seconds=1200) == 85
    # 第二轮不再受 probe_seconds 限制
    assert ew.compute_wait_seconds(5, round_idx=2, probe_seconds=130, buffer_seconds=25, budget_seconds=1200) == 325
    # 受剩余预算封顶
    assert ew.compute_wait_seconds(5, round_idx=2, probe_seconds=130, buffer_seconds=25, budget_seconds=100) == 100
    assert ew.compute_wait_seconds(5, round_idx=1, probe_seconds=130, buffer_seconds=25, budget_seconds=0) == 0


def test_loop_noop_when_already_all_claimed(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context()
    all_claimed = ew.WatchPanelState(claimed_count=4, uncompleted_count=0, progress_pairs=[(15, 15)])
    switched_live = []

    monkeypatch.setattr(ew, "_ensure_watch_reward_page", lambda c: True)
    monkeypatch.setattr(ew, "_claim_all_rewards", lambda c: (0, all_claimed))
    monkeypatch.setattr(ew, "_switch_to_live_tab", lambda c: switched_live.append(True) or True)

    res = ew.EventWatchRewardLoop().run(ctx, make_argv())
    assert res.success is True
    assert switched_live == []


def test_loop_claim_only_mode(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context()
    partial = ew.WatchPanelState(claimed_count=2, uncompleted_count=2, progress_pairs=[(8, 15)])
    switched_live = []

    monkeypatch.setattr(ew, "_ensure_watch_reward_page", lambda c: True)
    monkeypatch.setattr(ew, "_claim_all_rewards", lambda c: (1, partial))
    monkeypatch.setattr(ew, "_switch_to_live_tab", lambda c: switched_live.append(True) or True)

    res = ew.EventWatchRewardLoop().run(ctx, make_argv({"max_wait_minutes": 0}))
    assert res.success is True
    assert switched_live == []


def test_loop_stops_early_when_before_open_time(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context()
    partial = ew.WatchPanelState(claimed_count=0, uncompleted_count=4, progress_pairs=[(0, 15)])
    switched_live = []

    monkeypatch.setattr(ew, "_ensure_watch_reward_page", lambda c: True)
    monkeypatch.setattr(ew, "_claim_all_rewards", lambda c: (0, partial))
    monkeypatch.setattr(
        ew,
        "_scan_ocr",
        lambda c, roi, expected=None: [ew.OcrItem("注：今日观看任务于16:30开启", (881, 627, 264, 18))],
    )
    monkeypatch.setattr(ew, "_beijing_now_minutes", lambda: 16 * 60 + 10)
    monkeypatch.setattr(ew, "_switch_to_live_tab", lambda c: switched_live.append(True) or True)

    res = ew.EventWatchRewardLoop().run(ctx, make_argv())
    assert res.success is False
    assert switched_live == []


def test_loop_stops_early_when_not_live(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context()
    partial = ew.WatchPanelState(claimed_count=1, uncompleted_count=3, progress_pairs=[(3, 15)])
    waits = []

    monkeypatch.setattr(ew, "_ensure_watch_reward_page", lambda c: True)
    monkeypatch.setattr(ew, "_claim_all_rewards", lambda c: (0, partial))
    monkeypatch.setattr(ew, "_scan_ocr", lambda c, roi, expected=None: [])
    monkeypatch.setattr(ew, "_switch_to_live_tab", lambda c: False)
    monkeypatch.setattr(ew, "_wait_while_live", lambda **kwargs: waits.append(kwargs) or "completed")

    res = ew.EventWatchRewardLoop().run(ctx, make_argv())
    assert res.success is False
    assert waits == []


def test_loop_stops_early_when_progress_stalled(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context()
    clock = FakeClock()
    stalled = ew.WatchPanelState(claimed_count=0, uncompleted_count=4, progress_pairs=[(0, 15)])
    waits = []

    monkeypatch.setattr(ew, "monotonic", clock)
    monkeypatch.setattr(ew, "_ensure_watch_reward_page", lambda c: True)
    monkeypatch.setattr(ew, "_claim_all_rewards", lambda c: (0, stalled))
    monkeypatch.setattr(ew, "_scan_ocr", lambda c, roi, expected=None: [])
    monkeypatch.setattr(ew, "_switch_to_live_tab", lambda c: True)

    def fake_wait(**kwargs):
        waits.append(kwargs["wait_seconds"])
        clock.sleep(kwargs["wait_seconds"])
        return "completed"

    monkeypatch.setattr(ew, "_wait_while_live", fake_wait)

    res = ew.EventWatchRewardLoop().run(ctx, make_argv({"probe_seconds": 130}))
    assert res.success is False
    # 仅探测 1 轮发现进度未涨就立刻退出，不会傻等 15 分钟
    assert waits == [130]


def test_loop_full_progression_to_all_claimed(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context()
    clock = FakeClock()
    snapshots = iter(
        [
            (1, ew.WatchPanelState(claimed_count=2, uncompleted_count=2, progress_pairs=[(8, 15)])),
            (1, ew.WatchPanelState(claimed_count=3, uncompleted_count=1, progress_pairs=[(10, 15)])),
            (1, ew.WatchPanelState(claimed_count=4, uncompleted_count=0, progress_pairs=[(15, 15)])),
        ]
    )
    waits = []

    monkeypatch.setattr(ew, "monotonic", clock)
    monkeypatch.setattr(ew, "_ensure_watch_reward_page", lambda c: True)
    monkeypatch.setattr(ew, "_claim_all_rewards", lambda c: next(snapshots))
    monkeypatch.setattr(ew, "_scan_ocr", lambda c, roi, expected=None: [])
    monkeypatch.setattr(ew, "_switch_to_live_tab", lambda c: True)

    def fake_wait(**kwargs):
        waits.append(kwargs["wait_seconds"])
        clock.sleep(kwargs["wait_seconds"])
        return "completed"

    monkeypatch.setattr(ew, "_wait_while_live", fake_wait)

    res = ew.EventWatchRewardLoop().run(
        ctx,
        make_argv({"max_wait_minutes": 20, "probe_seconds": 130, "buffer_seconds": 25}),
    )
    assert res.success is True
    # 第 1 轮先探测 130s，第 2 轮精准等待剩余 5 分钟 + 25s = 325s
    assert waits == [130, 325]


def test_loop_aborts_on_stopping_signal(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context(stopping=True)
    res = ew.EventWatchRewardLoop().run(ctx, make_argv())
    assert res.success is False


def test_loop_safe_exit_when_reward_page_absent(monkeypatch: pytest.MonkeyPatch):
    ctx = make_context()
    monkeypatch.setattr(ew, "_ensure_watch_reward_page", lambda c: False)
    res = ew.EventWatchRewardLoop().run(ctx, make_argv())
    assert res.success is True

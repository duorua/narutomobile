import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from custom.gameplay import duel_guard as guard
from PIL import Image

ASSETS = Path(__file__).resolve().parents[1] / "assets"
BASE = ASSETS / "resource/base"
OPTION = "开战前关闭只匹配玩家"
PREP, MORE, BOX, BACK, WAR = (683, 687), (72, 504), (633, 367), (90, 691), (1167, 608)


@pytest.mark.parametrize("interface", ["interface.json", "android/interface.json"])
def test_only_normal_duel_can_opt_in(interface):
    imports = json.loads((ASSETS / interface).read_text(encoding="utf-8"))["import"]
    parts = [json.loads((ASSETS / path).read_text(encoding="utf-8")) for path in imports]
    tasks = {task["name"]: task for part in parts for task in part.get("task", [])}
    options = {key: opt for part in parts for key, opt in part.get("option", {}).items()}
    task = tasks["决斗场(连点器)"]
    assert task["entry"] == "weekly_win"
    assert "打排位" in task["option"] and OPTION not in task["option"]
    assert options["打排位"]["default_case"] == "No"
    ranked = {case["name"]: case for case in options["打排位"]["cases"]}
    assert OPTION in ranked["No"]["option"]
    assert OPTION not in ranked["Yes"].get("option", [])
    switch = options[OPTION]
    assert switch["default_case"] == "No"
    cases = {case["name"]: case for case in switch["cases"]}
    assert not cases["No"].get("pipeline_override")
    assert cases["Yes"]["pipeline_override"] == {
        "go_to_war": {
            "recognition": "Custom",
            "custom_recognition": "SoloDuelReady",
            "action": "Custom",
            "custom_action": "StartSoloDuel",
            "on_error": [],
        }
    }


@pytest.fixture
def duel(monkeypatch):
    handlers = {}

    def register(name):
        return lambda cls: handlers.setdefault(name, cls())

    guard.register(SimpleNamespace(custom_action=register, custom_recognition=register), BASE)
    monkeypatch.setattr(guard, "time", Mock())
    controller = Mock()
    tasker = SimpleNamespace(stopping=False, controller=controller)
    context = SimpleNamespace(tasker=tasker, get_hit_count=Mock(return_value=0))
    argv = SimpleNamespace(task_detail=SimpleNamespace(entry="weekly_win", task_id=1), node_name="go_to_war")
    return context, argv, handlers["SoloDuelReady"], handlers["StartSoloDuel"]


ON = (BOX, True, BACK)
OFF = (BOX, False, BACK)
MOVED = ((645, 367), False, BACK)


@pytest.mark.parametrize(
    "frames, error, expected",
    [
        ([OFF, OFF], None, [BACK, WAR]),
        ([ON, ON, OFF, OFF], None, [BOX, BACK, WAR]),
        ([ON, OFF, OFF], None, [BACK, WAR]),
        ([ON, ON, OFF, ON, OFF, ON, OFF], None, [BOX]),
        ([ON, ON] + [MOVED] * 5, None, [BOX]),
        ([None] * 5, None, []),
        ([ON, ON, OFF, OFF], "click", [BOX]),
        ([ON, ON, OFF, OFF], "cancel", []),
        ([ON, ON, OFF, OFF], "capture", []),
        ([ON, ON, OFF, OFF], "recheck", [BOX]),
    ],
)
def test_start_duel(duel, monkeypatch, frames, error, expected):
    context, argv, _, action = duel
    controller = context.tasker.controller
    sequence = enumerate([PREP, MORE, *frames, WAR])
    clicks = []

    def capture():
        index, frame = next(sequence)
        if error == "cancel" and index == 3:
            context.tasker.stopping = True
        # Maa 截图失败时 get() 仍能返回上一帧。
        failed = (error == "capture" and index == 3) or (error == "recheck" and index == 5)
        return SimpleNamespace(succeeded=not failed, get=lambda: frame)

    def click(x, y):
        clicks.append((x, y))
        ok = error != "click" or (x, y) != BOX
        return SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=ok))

    monkeypatch.setattr(guard.Screen, "locate", lambda self, ctx, image, stage: image)
    controller.post_screencap.return_value.wait.side_effect = capture
    controller.post_click.side_effect = click
    assert action.run(context, argv) is (WAR in expected)
    assert clicks == [PREP, MORE, *expected]


def test_target_box_must_be_next_to_the_full_label():
    screen = guard.Screen(BASE)
    row = SimpleNamespace(text="决斗场只匹配玩家", score=0.99, box=(230, 352, 183, 27))
    image = np.zeros((720, 1280, 3), dtype=np.uint8)

    def paste(name, x):
        with Image.open(BASE / f"image/Shop/{name}.png") as template:
            image[345 : 345 + template.height, x : x + template.width] = np.asarray(template.convert("RGB"))[:, :, ::-1]

    paste("check", 1123)
    assert screen.checkbox(image, [row]) is None
    paste("not_check", 611)
    assert screen.checkbox(image, [row]) == (BOX, False)
    paste("check", 610)
    assert screen.checkbox(image, [row]) == (BOX, True)
    assert screen.checkbox(image, [row, row]) is None
    row.text = "只匹配玩家"
    assert screen.checkbox(image, [row]) is None


@pytest.mark.parametrize("merged", ["战备决斗任务", "战备决斗任务战报"])
def test_solo_lobby_with_merged_bottom_labels(duel, merged):
    context, argv, ready, _ = duel
    argv.image = np.zeros((720, 1280, 3), dtype=np.uint8)
    argv.image[150:300, 70:108, 2] = 180
    full = [
        SimpleNamespace(text="单人模式", box=(26, 135, 58, 176), score=0.96),
        SimpleNamespace(text=merged, box=(630, 661, 231, 44), score=0.99),
    ]
    prep = SimpleNamespace(text="战备", box=(627, 662, 105, 44), score=0.99)
    mission = SimpleNamespace(text="决斗任务", box=(745, 665, 115, 39), score=0.99)
    regions = {(0, 0, 1280, 720): full, (613, 659, 126, 55): [prep], (744, 657, 132, 62): [mission]}

    def recognize(name, image, override=None):
        assert image is argv.image
        if name == "solo_duel_icon":
            return SimpleNamespace(hit=True, box=(1122, 563, 90, 90), best_result=SimpleNamespace(score=0.99))
        if name == "loading_page":
            return SimpleNamespace(hit=False)
        rows = regions[tuple(override["custom_ocr"]["roi"])]
        return SimpleNamespace(hit=bool(rows), all_results=rows)

    context.run_recognition = recognize
    screen = guard.Screen(BASE)
    assert screen.locate(context, argv.image, "战备") == (679, 684)
    assert ready.analyze(context, argv) == (*WAR, 1, 1)
    full.append(SimpleNamespace(text="匹配中"))
    assert ready.analyze(context, argv) is None
    full.pop()
    mission.score = 0.7
    assert ready.analyze(context, argv) is None
    mission.score = 0.99
    regions[(613, 659, 126, 55)].clear()
    assert screen.locate(context, argv.image, "战备") is None


def test_matching_and_loading_interrupt_same_round_retry(duel, monkeypatch):
    context, argv, ready, action = duel
    argv.image = np.zeros((720, 1280, 3), dtype=np.uint8)
    argv.image[150:300, 70:108, 2] = 180
    rows = [
        SimpleNamespace(text="单人模式", score=0.99, box=(36, 144, 42, 161)),
        SimpleNamespace(text="战备", score=0.99, box=(638, 673, 90, 28)),
        SimpleNamespace(text="决斗任务", score=0.99, box=(750, 669, 106, 35)),
    ]
    results = {
        "solo_duel_icon": SimpleNamespace(hit=True, box=(1122, 563, 90, 90), best_result=SimpleNamespace(score=0.99)),
        "custom_ocr": SimpleNamespace(hit=True, all_results=rows),
        "loading_page": SimpleNamespace(hit=False),
    }
    context.run_recognition = lambda name, *_: results[name]
    monkeypatch.setattr(guard, "start", lambda *_: True)
    argv.image[420:560, 70:108, 2] = 180
    assert ready.analyze(context, argv) is None
    argv.image[420:560, 70:108, 2] = 0
    assert ready.analyze(context, argv) and action.run(context, argv)
    for now in (0, 1.5, 2, 3, 4.5, 5, 6, 7.5, 8.9):
        guard.time.monotonic.return_value = now
        results["loading_page"].hit = now == 2
        results["custom_ocr"].all_results = rows + ([SimpleNamespace(text="匹配中")] if now == 5 else [])
        assert ready.analyze(context, argv) is None
    guard.time.monotonic.return_value = 9
    assert ready.analyze(context, argv)


@pytest.mark.parametrize("settlement", ["weekly_win_without_fail", "win_counter"])
def test_only_one_retry_until_win_or_loss(duel, monkeypatch, settlement):
    context, argv, ready, action = duel
    argv.image = None
    counts = {}
    context.get_hit_count = lambda node: counts.get(node, 0)
    monkeypatch.setattr(guard.Screen, "locate", lambda *args: WAR)
    start = Mock(return_value=True)
    monkeypatch.setattr(guard, "start", start)
    assert ready.analyze(context, argv) and action.run(context, argv)

    def retry(at):
        for elapsed in (0, 1, 2, 3):
            guard.time.monotonic.return_value = at + elapsed
            assert bool(ready.analyze(context, argv)) == (elapsed == 3)
        return action.run(context, argv)

    assert retry(0)
    counts[settlement] = 1
    assert ready.analyze(context, argv) and action.run(context, argv)
    assert retry(4)
    assert not retry(8)
    assert start.call_count == 4

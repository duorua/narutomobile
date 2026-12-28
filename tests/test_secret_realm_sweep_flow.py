from types import SimpleNamespace

import pytest
from custom.action import secret_realm_sweep as flow
from utils.counter import Counter


@pytest.fixture
def mock_run(monkeypatch):
    local_counter = Counter()
    monkeypatch.setattr(flow, "counter", local_counter)
    monkeypatch.setattr(flow.time, "sleep", lambda _: None)
    ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
    argv = SimpleNamespace(
        custom_action_param="{}",
        task_detail=SimpleNamespace(task_id=123, entry="secret_realm"),
    )
    return ctx, argv, local_counter


@pytest.mark.parametrize(
    ("initial", "target", "outcome", "wanted_clicks", "wanted_total", "success"),
    [
        (0, 3, "success", 0, 0, True),
        (5, 3, "success", 3, 3, True),
        (5, 7, "success", 5, 5, True),
        (2, 5, "success", 2, 2, True),
        (5, 1, "success", 1, 1, True),
        (5, 3, "blocked", 1, 0, True),
        (5, 3, "unknown", 1, 0, False),
        (5, 3, "no_tickets", 1, 0, False),
    ],
)
def test_loop_respects_total_target_balance_and_failure(
    monkeypatch, mock_run, initial, target, outcome, wanted_clicks, wanted_total, success
):
    ctx, argv, local_counter = mock_run
    argv.custom_action_param = "{}"
    available = [initial]
    clicks = []
    monkeypatch.setattr(flow, "_capture", lambda _: object())
    monkeypatch.setattr(flow, "_remaining_target", lambda *_: local_counter.get_count(123) < target)
    monkeypatch.setattr(flow, "_read_lobby", lambda *_: available[0])
    monkeypatch.setattr(
        flow,
        "_recognize",
        lambda _, node, __: SimpleNamespace(box=(10, 20, 30, 40)) if node == "secret_realm_sweep_button" else None,
    )
    monkeypatch.setattr(flow, "click", lambda _, x, y: clicks.append((x, y)))

    def finish(_, before):
        assert before == available[0]
        if outcome == "success":
            available[0] -= 1
        return outcome

    monkeypatch.setattr(flow.SecretRealmSweep, "_finish_one", staticmethod(finish))
    result = flow.SecretRealmSweep().run(ctx, argv)
    assert result.success is success
    assert len(clicks) == wanted_clicks
    assert local_counter.get_count(123) == wanted_total
    assert local_counter.get_count(flow._sweep_key(123)) == wanted_total


def test_lobby_never_clicks_generic_reward_back(monkeypatch, mock_run):
    ctx, _, _ = mock_run
    frames = iter(["card", "lobby", "lobby"])
    monkeypatch.setattr(flow, "_capture", lambda _: next(frames))
    monkeypatch.setattr(flow, "_read_lobby", lambda *_: 2)
    monkeypatch.setattr(flow, "_action_is_custom", lambda *_: False)
    # Generic back could hit the lobby; it must only be clicked on the reward page.
    monkeypatch.setattr(
        flow,
        "_recognize",
        lambda _, node, frame: (
            SimpleNamespace(box=(1, 1, 2, 2))
            if (frame == "card" and node in ("secret_realm_sweep_reward_card", "secret_realm_win_back_secret_realm"))
            or (frame == "lobby" and node in ("secret_realm_sweep_lobby_marker", "secret_realm_win_back_secret_realm"))
            else None
        ),
    )
    actions = []
    monkeypatch.setattr(flow, "_run_matched_action", lambda _, node, __: actions.append(node) or True)
    assert flow.SecretRealmSweep._finish_one(ctx, 3) == "success"
    assert actions == ["secret_realm_win_back_secret_realm"]


def test_decrement_without_observed_card_page_stops(monkeypatch, mock_run):
    ctx, _, _ = mock_run
    # A UI count change alone could precede the settlement transition.
    clock = iter([0, 1, 2, 46])
    monkeypatch.setattr(flow.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(flow, "_capture", lambda _: object())
    monkeypatch.setattr(flow, "_read_lobby", lambda *_: 2)
    monkeypatch.setattr(
        flow, "_recognize", lambda _, node, __: True if node == "secret_realm_sweep_lobby_marker" else None
    )
    monkeypatch.setattr(flow, "_run_matched_action", lambda *_: pytest.fail("unexpected action"))
    assert flow.SecretRealmSweep._finish_one(ctx, 3) == "unknown"


def test_first_clear_toast_does_not_count_as_sweep(monkeypatch, mock_run):
    ctx, _, _ = mock_run
    monkeypatch.setattr(flow, "_capture", lambda _: object())
    monkeypatch.setattr(flow, "_read_lobby", lambda *_: 3)
    monkeypatch.setattr(
        flow,
        "_recognize",
        lambda _, node, __: (
            True if node in ("secret_realm_sweep_lobby_marker", "secret_realm_sweep_blocked_toast") else None
        ),
    )
    monkeypatch.setattr(flow, "_run_matched_action", lambda *_: pytest.fail("clicked in lobby"))
    assert flow.SecretRealmSweep._finish_one(ctx, 3) == "blocked"


def test_reward_flip_and_return_then_confirm_debit(monkeypatch, mock_run):
    ctx, _, _ = mock_run
    frames = iter(["gear", "return", "lobby", "lobby"])
    monkeypatch.setattr(flow, "_capture", lambda _: next(frames))
    monkeypatch.setattr(flow, "_read_lobby", lambda *_: 1)
    hits = {
        "gear": {"secret_realm_sweep_reward_card", "secret_realm_gear_card"},
        "return": {"secret_realm_sweep_reward_card", "secret_realm_win_back_secret_realm"},
        "lobby": {"secret_realm_sweep_lobby_marker"},
    }
    monkeypatch.setattr(
        flow, "_recognize", lambda _, node, frame: SimpleNamespace(box=(0, 0, 1, 1)) if node in hits[frame] else None
    )
    monkeypatch.setattr(flow, "_action_is_custom", lambda _, node: node == "secret_realm_gear_card")
    actions = []
    monkeypatch.setattr(flow, "_run_matched_action", lambda _, node, __: actions.append(node) or True)
    assert flow.SecretRealmSweep._finish_one(ctx, 2) == "success"
    assert actions == ["secret_realm_gear_card", "secret_realm_win_back_secret_realm"]


def test_insufficient_ticket_toast_has_priority_over_first_clear(monkeypatch, mock_run):
    ctx, _, _ = mock_run
    monkeypatch.setattr(flow, "_capture", lambda _: object())
    monkeypatch.setattr(
        flow, "_recognize", lambda _, node, __: True if node == "secret_realm_ticket_insufficient" else None
    )
    monkeypatch.setattr(flow, "_run_matched_action", lambda *_: pytest.fail("unexpected action"))
    assert flow.SecretRealmSweep._finish_one(ctx, 3) == "no_tickets"


def test_visible_shortage_stops_before_click(monkeypatch, mock_run):
    ctx, argv, count = mock_run
    monkeypatch.setattr(flow, "_capture", lambda _: object())
    monkeypatch.setattr(
        flow, "_recognize", lambda _, node, __: True if node == "secret_realm_ticket_insufficient" else None
    )
    monkeypatch.setattr(flow, "click", lambda *_: pytest.fail("unexpected click"))
    assert not flow.SecretRealmSweep().run(ctx, argv).success
    assert count.get_count(123) == 0


@pytest.mark.parametrize("success", [True, False])
def test_custom_reward_action_runs_recognition_and_action_together(success):
    node = "secret_realm_gear_card"
    calls = []
    ctx = SimpleNamespace(
        get_node_data=lambda _: {"action": {"type": "Custom"}},
        run_task=lambda entry, overrides: (
            calls.append((entry, overrides)) or SimpleNamespace(status=SimpleNamespace(succeeded=success))
        ),
        run_action=lambda *_: pytest.fail("Direct action loses the recognition ID"),
    )
    assert flow._run_matched_action(ctx, node, SimpleNamespace(box=(1, 2, 3, 4))) is success
    assert calls == [(node, {node: {"next": [], "on_error": [], "timeout": 1000}})]


def test_noncustom_reward_action_preserves_match_box():
    ctx = SimpleNamespace(
        get_node_data=lambda _: {"action": "Click"},
        run_task=lambda *_: pytest.fail("Normal click should use matched coordinates"),
        run_action=lambda node, box: SimpleNamespace(success=box == (1, 2, 3, 4)),
    )
    assert flow._run_matched_action(ctx, "secret_realm_celebreate", SimpleNamespace(box=(1, 2, 3, 4)))


def test_exact_daily_manual_clear_toast_goes_directly_to_battle(monkeypatch, mock_run):
    ctx, _, _ = mock_run
    monkeypatch.setattr(flow, "_capture", lambda _: object())
    monkeypatch.setattr(
        flow,
        "_recognize",
        lambda _, node, __: (
            SimpleNamespace(best_result=SimpleNamespace(text="每日手动通关一次，才可进行扫荡。"))
            if node == "secret_realm_sweep_blocked_toast"
            else None
        ),
    )
    monkeypatch.setattr(flow, "_read_lobby", lambda *_: pytest.fail("Must not wait for a count or retry"))
    monkeypatch.setattr(flow, "_run_matched_action", lambda *_: pytest.fail("No extra sweep clicks"))
    assert flow.SecretRealmSweep._finish_one(ctx, 4) == "blocked"


def test_first_clear_template_match_goes_directly_into_manual_battle(monkeypatch, mock_run):
    ctx, _, _ = mock_run
    monkeypatch.setattr(flow, "_capture", lambda _: object())

    def recognize(_, node, __):
        if node == "secret_realm_sweep_first_clear":
            return True
        if node == "secret_realm_ticket_insufficient":
            return None
        pytest.fail("Template hit must immediately stop sweep checks")

    monkeypatch.setattr(flow, "_recognize", recognize)
    assert flow.SecretRealmSweep._finish_one(ctx, 4) == "blocked"


def test_ninja_guide_ingress_checks_sweep_before_create_room():
    import json
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    options = json.loads((repo / "assets/tasks/ninjaGuide.json").read_text(encoding="utf-8"))["option"]
    cases = options["忍界指引寻找秘境"]["cases"]
    checked = set()
    for case in cases:
        for node, data in case.get("pipeline_override", {}).items():
            next_nodes = data.get("next", [])
            if "secret_realm_create_room" in next_nodes:
                index = next_nodes.index("secret_realm_create_room")
                assert next_nodes[index - 2 : index] == ["secret_realm_ticket_insufficient", "secret_realm_sweep_lobby"]
                checked.add(node)
    assert checked == {"ninja_guide_to_funtion_entry", "ninja_guide_returning_player_to_funtion_entry"}

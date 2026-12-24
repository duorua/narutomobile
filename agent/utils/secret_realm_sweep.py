import re

MAX_SWEEPS = 5


def parse_sweep_count(raw: str | None) -> int | None:
    """Read the displayed remaining/5 count; fail closed on ambiguous OCR."""
    if not raw:
        return None
    match = re.fullmatch(r"\s*([0-5])\s*[/／]\s*5\s*", raw)
    return int(match[1]) if match else None


def sweep_allowed(*, completed: int, target: int, available: int | None, locked: bool = False) -> bool:
    """Use the total target and current game balance, not a user sweep cap."""
    return 0 <= completed < target and available is not None and 0 < available <= MAX_SWEEPS and not locked


def decrement_confirmed(before: int, after: int | None) -> bool:
    """Exactly one sweep must have been consumed, not merely a changed number."""
    return 1 <= before <= MAX_SWEEPS and after == before - 1


def _capture(context):
    return context.tasker.controller.post_screencap().wait().get()


def _recognize(context, node, image):
    if image is None:
        return None
    result = context.run_recognition(node, image)
    return result if result is not None and result.hit else None


def _remaining_target(context, image):
    """Use the existing per-task target, including the user's pipeline override."""
    return _recognize(context, "secret_realm_check_overflow", image) is not None


def _sweep_key(task_id):
    return ("secret_realm_sweep", task_id)


def _read_lobby(context, image):
    if not _recognize(context, "secret_realm_sweep_lobby_marker", image):
        return None
    count = _recognize(context, "secret_realm_sweep_count", image)
    if count is None or count.best_result is None:
        return None
    return parse_sweep_count(getattr(count.best_result, "text", None))


def _action_is_custom(context, node):
    data = context.get_node_data(node) or {}
    if not data.get("enabled", True):
        return False
    action = data.get("action")
    if isinstance(action, dict):
        return action.get("type") == "Custom"
    return action == "Custom"


def _run_matched_action(context, node, recognition):
    if _action_is_custom(context, node):
        # run_action supplies reco_id=0, so the framework rejects CustomAction
        # before its Python run method. Re-recognize in a one-node task and
        # prevent the normal reward pipeline from running its successors.
        result = context.run_task(node, {node: {"next": [], "on_error": [], "timeout": 1000}})
        return result is not None and result.status.succeeded
    result = context.run_action(node, recognition.box or (0, 0, 0, 0))
    return result is not None and result.success

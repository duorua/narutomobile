import re
import time

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import Rect
from utils.counter import counter
from utils.logger import logger
from utils.secret_realm_sweep import decrement_confirmed, parse_sweep_count, sweep_allowed

from ..utils import click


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


@AgentServer.custom_recognition("SecretRealmSweepReturnNeeded")
class SecretRealmSweepReturnNeeded(CustomRecognition):
    """Only reopen the lobby when the normal task still needs sweep attempts."""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        hit = argv.task_detail.entry == "secret_realm" and _remaining_target(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1) if hit else None, detail={})


@AgentServer.custom_recognition("SecretRealmSweepRoomCanReturn")
class SecretRealmSweepRoomCanReturn(CustomRecognition):
    """A visible solo-room control, never a return button behind a dialog."""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        image = argv.image
        hit = (
            _recognize(context, "secret_realm_sweep_room_header", image) is not None
            and _recognize(context, "secret_realm_fight", image) is not None
            and _recognize(context, "secret_realm_sweep_confirm_leave", image) is None
        )
        return CustomRecognition.AnalyzeResult(box=Rect(33, 640, 142, 59) if hit else None, detail={})


@AgentServer.custom_action("SecretRealmSweep")
class SecretRealmSweep(CustomAction):
    """Sweep in the normal lobby only, one verified debit at a time."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        if argv.task_detail.entry != "secret_realm":
            logger.error("不是普通秘境任务，停止扫荡")
            return CustomAction.RunResult(success=False)

        task_id = argv.task_detail.task_id
        while not context.tasker.stopping:
            image = _capture(context)
            if _recognize(context, "secret_realm_ticket_insufficient", image):
                logger.info("挑战券不足，结束秘境任务")
                return CustomAction.RunResult(success=False)
            if not _remaining_target(context, image):
                break
            before = _read_lobby(context, image)
            # The existing counter guard above establishes that the target is not met.
            # The current lobby balance and remaining total target govern each sweep.
            if not sweep_allowed(completed=0, target=1, available=before):
                if before == 0:
                    logger.info("没有剩余扫荡次数，开始实战")
                else:
                    logger.warning("未识别到扫荡次数或按钮，这次先打实战")
                break
            # Freshly verify both the number and the button before any irreversible click.
            time.sleep(0.25)
            image = _capture(context)
            if _recognize(context, "secret_realm_ticket_insufficient", image):
                logger.info("挑战券不足，结束秘境任务")
                return CustomAction.RunResult(success=False)
            button = _recognize(context, "secret_realm_sweep_button", image)
            if _read_lobby(context, image) != before or button is None or button.box is None:
                logger.warning("未识别到扫荡次数或按钮，这次先打实战")
                break
            x, y, w, h = button.box
            click(context, x + w // 2, y + h // 2)
            outcome = self._finish_one(context, before)
            if outcome == "no_tickets":
                logger.info("挑战券不足，结束秘境任务")
                return CustomAction.RunResult(success=False)
            if outcome == "blocked":
                logger.info("现在还不能扫荡，先打一次秘境")
                break
            if outcome != "success":
                logger.error("没能确认扫荡结果，先停一下，避免浪费次数")
                return CustomAction.RunResult(success=False)
            counter.increment(_sweep_key(task_id))
            counter.increment(task_id)
            logger.info(
                f"扫荡成功！已扫荡 {counter.get_count(_sweep_key(task_id))} 次，"
                f"累计完成 {counter.get_count(task_id)} 次秘境"
            )

        return CustomAction.RunResult(success=not context.tasker.stopping)

    @staticmethod
    def _finish_one(context, before):
        deadline = time.monotonic() + 45
        blocked = False
        reward_seen = False
        stable_decrement = 0
        stable_unchanged = 0
        handled_cards = set()
        dismissal_count = 0
        while time.monotonic() < deadline and not context.tasker.stopping:
            image = _capture(context)
            if _recognize(context, "secret_realm_ticket_insufficient", image):
                return "no_tickets"
            if not reward_seen and _recognize(context, "secret_realm_sweep_first_clear", image):
                return "blocked"
            blocked_recognition = _recognize(context, "secret_realm_sweep_blocked_toast", image)
            if blocked_recognition:
                # The wider fallback OCR may catch a toast that is slightly shifted.
                result = getattr(blocked_recognition, "best_result", None)
                text = getattr(result, "text", "") or ""
                if any(word in text for word in ("挑战券", "挑战卷", "挑戰券", "挑戰卷")):
                    if any(word in text for word in ("不足", "不够", "不夠")):
                        return "no_tickets"
                if not reward_seen and re.search(
                    "每日\\s*手[动動]\\s*通[关關]\\s*一次\\s*[，,]?\\s*才可(?:以)?\\s*(?:进行|進行)\\s*(?:扫荡|掃蕩)",
                    text,
                ):
                    return "blocked"
                blocked = True

            card_page = _recognize(context, "secret_realm_sweep_reward_card", image)
            reward_seen = reward_seen or card_page is not None
            lobby = _recognize(context, "secret_realm_sweep_lobby_marker", image)
            # The ordinary reward Back template also matches the lobby's Back
            # button. Never use it while the lobby or a room is visible.
            if lobby is not None and card_page is None:
                after = _read_lobby(context, image)
                # If the game still displays a known reward confirmation over
                # the lobby, close it before counting or permitting another sweep.
                if reward_seen and _recognize(context, "secret_realm_sweep_reward_popup", image):
                    popup = _recognize(context, "secret_realm_celebreate", image)
                    if (
                        popup is None
                        or dismissal_count >= 6
                        or not _run_matched_action(context, "secret_realm_celebreate", popup)
                    ):
                        return "unknown"
                    dismissal_count += 1
                    stable_decrement = stable_unchanged = 0
                    time.sleep(0.4)
                    continue
                if reward_seen and decrement_confirmed(before, after):
                    stable_decrement += 1
                    if stable_decrement >= 2:
                        return "success"
                else:
                    stable_decrement = 0
                if blocked and after == before:
                    stable_unchanged += 1
                    if stable_unchanged >= 2:
                        return "blocked"
                else:
                    stable_unchanged = 0
                if after is not None and after not in (before, before - 1):
                    return "unknown"
                time.sleep(0.25)
                continue

            stable_decrement = stable_unchanged = 0
            # Only act on the sweep reward screen after observing the card
            # evidence; the same existing flip actions respect the user's settings.
            handled = False
            if card_page is not None:
                for node in ("secret_realm_gear_card", "secret_realm_flip_has_accessory_card"):
                    if node in handled_cards or not _action_is_custom(context, node):
                        continue
                    recognition = _recognize(context, node, image)
                    if recognition is not None:
                        if not _run_matched_action(context, node, recognition):
                            return "unknown"
                        handled_cards.add(node)
                        handled = True
                        break
                if handled:
                    continue
            if reward_seen and not _recognize(context, "secret_realm_sweep_room_header", image):
                for node in (
                    "secret_realm_celebreate_1",
                    "secret_realm_celebreate",
                    "secret_realm_win_back_secret_realm",
                ):
                    recognition = _recognize(context, node, image)
                    if recognition is not None:
                        if dismissal_count >= 6 or not _run_matched_action(context, node, recognition):
                            return "unknown"
                        dismissal_count += 1
                        handled = True
                        break
            time.sleep(0.4 if handled else 0.25)
        return "unknown"

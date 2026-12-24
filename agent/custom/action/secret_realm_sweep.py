import re
import time

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils.counter import counter
from utils.logger import logger
from utils.secret_realm_sweep import (
    _action_is_custom,
    _capture,
    _read_lobby,
    _recognize,
    _remaining_target,
    _run_matched_action,
    _sweep_key,
    decrement_confirmed,
    sweep_allowed,
)

from ..utils import click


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
                logger.error("无法确认扫荡结果,可能账号上有秘境扫荡卷")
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

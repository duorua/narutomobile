import json
import time

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils.logger import logger

from ..utils import click, get_digit_count


def _centers(reco):
    """取当前帧里所有卡背的中心点。"""
    if not reco or not reco.hit:
        return []
    result = []
    for item in reco.all_results:
        box = item.box
        result.append((item.score, box[0] + box[2] // 2, box[1] + box[3] // 2))
    return result


def _near(points, x, y, tol=60):
    for px, py in points:
        if abs(px - x) <= tol and abs(py - y) <= tol:
            return True
    return False


def _wait_gone(context, node, card_roi, threshold, x, y, timeout=1.2):
    """等这一张真正翻面：同一位置不再匹配到卡背。"""
    deadline = time.monotonic() + max(timeout, 0.3)
    while time.monotonic() < deadline:
        time.sleep(0.2)
        image = context.tasker.controller.post_screencap().wait().get()
        reco = context.run_recognition(node, image, {node: {"roi": card_roi, "threshold": threshold}})
        if not _near([(cx, cy) for _, cx, cy in _centers(reco)], x, y, tol=40):
            return True
    return False


def _flip(context, node, count_roi, card_roi, threshold, budget, max_click, label, cost_of=None, stop_when_unknown=False):
    start = time.monotonic()
    clicked = []

    while len(clicked) < max_click:
        left = budget - (time.monotonic() - start)
        if left <= 0:
            logger.info(f"{label}翻牌预算用完，停止翻牌")
            break

        image = context.tasker.controller.post_screencap().wait().get()
        remain, raw = get_digit_count(context, image, count_roi)
        if remain == 0:
            logger.info(f"{label}计数为 0（原文 {raw}），停止翻牌")
            break
        if remain is None:
            if stop_when_unknown:
                logger.warn(f"{label}数量没读出来（原文 {raw}），停止翻牌")
                break
            logger.warn(f"{label}数量没读出来（原文 {raw}），按卡面继续翻")

        if cost_of is not None and remain is not None:
            cost = cost_of(len(clicked))
            if cost > remain:
                logger.info(f"第 {len(clicked) + 1} 次要消耗 {cost} 张，只剩 {remain} 张，停止翻牌")
                break

        reco = context.run_recognition(
            node,
            image,
            {node: {"roi": card_roi, "threshold": threshold}},
        )
        candidates = [
            (score, cx, cy)
            for score, cx, cy in _centers(reco)
            if not _near(clicked, cx, cy, tol=50)
        ]
        if not candidates:
            logger.info(f"没有可翻的{label}（剩余 {remain}）")
            break

        candidates.sort(key=lambda item: -item[0])
        score, x, y = candidates[0]
        click(context, x, y)
        clicked.append((x, y))
        logger.info(f"{label}翻牌第 {len(clicked)} 次：点击 ({x}, {y})，分数 {score:.2f}，计数 {remain}")

        if not _wait_gone(context, node, card_roi, threshold, x, y, timeout=min(1.2, max(left, 0.3))):
            logger.warn(f"{label}第 {len(clicked)} 次点击后该位置仍是卡背，可能这一下没生效")

    logger.info(f"{label}翻牌结束：点击 {len(clicked)} 次，用时 {time.monotonic() - start:.1f} 秒")
    return clicked


@AgentServer.custom_action("GearCardFlip")
class GearCardFlip(CustomAction):
    """秘境结算翻牌页：翻蓝色忍具卡，第 n 次消耗 n 张忍具翻牌券，卡位由模板匹配动态定位。"""

    count_roi = [499, 602, 64, 32]
    card_roi = [0, 0, 1280, 560]
    threshold = [0.9]
    node = "secret_realm_gear_card"

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        param = json.loads(argv.custom_action_param or "{}")
        _flip(
            context,
            node=self.node,
            count_roi=param.get("count_roi", self.count_roi),
            card_roi=list(param.get("card_roi", self.card_roi)),
            threshold=param.get("threshold", self.threshold),
            budget=float(param.get("budget_ms", 7000)) / 1000,
            max_click=int(param.get("max_click", 4)),
            label="忍具卡",
            cost_of=lambda done: done + 1,
            stop_when_unknown=True,
        )
        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("AccessoryCardFlip")
class AccessoryCardFlip(CustomAction):
    """秘境结算翻牌页：翻红色饰品卡，按剩余饰品翻牌券数量逐张翻，卡位动态定位。"""

    count_roi = [624, 602, 62, 32]
    card_roi = [0, 0, 1280, 560]
    threshold = [0.9]
    node = "secret_realm_flip_has_accessory_card"

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        param = json.loads(argv.custom_action_param or "{}")
        _flip(
            context,
            node=self.node,
            count_roi=param.get("count_roi", self.count_roi),
            card_roi=list(param.get("card_roi", self.card_roi)),
            threshold=param.get("threshold", self.threshold),
            budget=float(param.get("budget_ms", 10000)) / 1000,
            max_click=int(param.get("max_click", 4)),
            label="饰品卡",
        )
        return CustomAction.RunResult(success=True)

import json
import re

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.define import RecognitionDetail, Rect
from numpy import ndarray
from utils.counter import counter
from utils.logger import logger
from utils.utils import is_android

from ..utils import get_digit_count


@AgentServer.custom_recognition("IsCounterOverflow")
class IsCounterOverflow(CustomRecognition):
    """
    计数器溢出检测
    """

    mission_enter = {
        "point_race": "积分赛",
        "secret_realm": "秘境",
        "weekly_win": "决斗场",
    }

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        param = json.loads(argv.custom_recognition_param)
        max_hit = int(param.get("max_hit", "0"))

        if max_hit <= 0:
            logger.error("max_hit 参数错误，请检查")
            context.tasker.post_stop()
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        now_count = counter.get_count(argv.task_detail.task_id)
        entry = argv.task_detail.entry

        task_name = self.mission_enter.get(entry, entry)

        logger.debug(f"当前节点名:{argv.node_name};当前任务入口:{entry};任务id:{argv.task_detail.task_id}")

        if now_count >= max_hit:
            logger.info(f"{task_name}计数器溢出:目标值: {max_hit} 当前值: {now_count}")
            logger.info("达到目标执行次数")
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        logger.info(f"{task_name}计数器状态：目标值: {max_hit} 当前值: {now_count}")
        return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})


@AgentServer.custom_recognition("IsInNinjaGuide")
class IsInNinjaGuide(CustomRecognition):
    """
    是否在忍界引导界面
    """

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        reco_detail = context.run_recognition("in_ninja_guide", argv.image, {})
        if reco_detail and reco_detail.hit:
            # GoIntoEntryByGuide不需要这个box
            return CustomRecognition.AnalyzeResult(
                box=Rect(0, 0, 1, 1),
                detail={},
            )
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("FindPlantableFlower")
class FindPlantableFlower(CustomRecognition):
    """
    中山花店
    在选花界面中寻找可以种的花
    """

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> CustomRecognition.AnalyzeResult:
        flower_config = [
            (
                [400, 355, 111, 32],
                [440, 298, 37, 41],
            ),
            (
                [509, 355, 103, 29],
                [543, 298, 29, 27],
            ),
            (
                [607, 355, 106, 27],
                [642, 295, 34, 34],
            ),
            (
                [711, 355, 103, 32],
                [749, 300, 29, 29],
            ),
            (
                [810, 256, 143, 140],
                [844, 298, 37, 34],
            ),
        ]

        logger.info("开始检测可种植的花(需10个种子)...")

        # 遍历5种花,依次检查种子数量
        for flower_idx, (seed_roi, btn_roi) in enumerate(flower_config):
            flower_num = flower_idx + 1
            logger.debug(f"正在检查第{flower_num}种花...")

            current_seeds = self.get_seed_count(context=context, image=argv.image, roi=seed_roi)
            if current_seeds is None:
                logger.warning(f"第{flower_num}种花:种子数量读取失败,跳过")
                continue

            # 判断种子是否足够(≥10)
            if current_seeds < 10:
                logger.info(f"第{flower_num}种花:种子不足({current_seeds}/10),跳过")
                continue

            # 种子充足,返回按钮位置
            logger.info(f"第{flower_num}种花:种子充足({current_seeds}/10)")
            btn_box = Rect(btn_roi[0], btn_roi[1], btn_roi[2], btn_roi[3])
            return CustomRecognition.AnalyzeResult(
                box=btn_box,
                detail={
                    "flower_num": flower_num,
                    "seed_count": current_seeds,
                    "btn_roi": btn_roi,
                },
            )

        # 无可用种子或全识别失败
        invalid_box = Rect(0, 0, 1, 1)  # 直接返回None的box会重试，所以我返回一个不影响的box
        return CustomRecognition.AnalyzeResult(box=invalid_box, detail={"has_valid_target": False})

    def get_seed_count(self, context: Context, image: ndarray, roi: list[int]) -> int | None:
        """
        在选花界面中寻找可以种的花
        """

        reco_detail = context.run_recognition(
            "GetTextWithNumers",
            image,
            {
                "GetTextWithNumers": {"roi": roi},
            },
        )

        if reco_detail is None:
            logger.warning(f"ROI{roi}:种子数量识别失败(识别器返回None)")
            return None

        if not reco_detail.hit:
            logger.debug(f"ROI{roi}:未识别到种子文本(hit=False)")
            logger.warning(f"ROI{roi}:无法读取到种子数量文本!")
            return None

        if reco_detail.best_result is None:
            logger.warning(f"ROI{roi}:识别到文本但解析失败(best_result为空)")
            return None

        source_text = str(reco_detail.best_result.text).strip().replace(" ", "")  # type: ignore
        logger.debug(f"ROI{roi}:识别到种子文本:{source_text}")

        prefix = "剩余"
        if prefix not in source_text:
            logger.warning(f"ROI{roi}:种子文本无'剩余'关键字,识别文本:{source_text}")
            return None

        colon_index = source_text.find(prefix) + len(prefix)
        if colon_index >= len(source_text) or source_text[colon_index] not in [
            ":",
            "：",
        ]:
            logger.warning(f"ROI{roi}:种子文本格式错误(无有效冒号),识别文本:{source_text}")
            return None

        slash_index = source_text.find("/", colon_index + 1)
        if slash_index == -1:
            logger.warning(f"ROI{roi}:种子文本无'/'分隔符,识别文本:{source_text}")
            return None

        seed_str = source_text[colon_index + 1 : slash_index]
        if not seed_str.isdigit():
            logger.warning(f"ROI{roi}:种子数量不是数字,实际:{seed_str}(识别文本:{source_text})")
            return None

        current_seeds = int(seed_str)
        logger.info(f"ROI{roi}:解析到种子数量:{current_seeds}/10")
        return current_seeds


@AgentServer.custom_recognition("FindBondsWithoutEnoughToken")
class FindBondsWithoutEnoughToken(CustomRecognition):
    """
    羁绊追寻
    固定读取ROI的纯数字
    数字 < 5 ,返回识别通过(非空box)
    数字 ≥ 5 或识别失败,返回识别未通过(空box)
    """

    TOKEN_CHECK_ROI = [846, 639, 111, 80]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        logger.debug("===== 执行FindBondsWithoutEnoughToken节点 =====")

        # 读取token数量
        token_count, _ = get_digit_count(context, argv.image, self.TOKEN_CHECK_ROI)

        # 识别失败
        if token_count is None:
            logger.warning("[FindBondsWithoutEnoughToken] 代币数量识别失败,出错")
            return CustomRecognition.AnalyzeResult(box=None, detail={"token_count": None, "passed": False})

        # 数字 < 5
        if token_count < 5:
            logger.info(f"[FindBondsWithoutEnoughToken] 代币数量{token_count}<5,执行")
            # 返回非空box表示节点识别通过
            pass_box = Rect(0, 0, 1, 1)
            return CustomRecognition.AnalyzeResult(box=pass_box, detail={"token_count": token_count, "passed": True})

        # 数字 ≥ 5
        logger.info(f"[FindBondsWithoutEnoughToken] 代币数量{token_count}≥5,结束")
        return CustomRecognition.AnalyzeResult(box=None, detail={"token_count": token_count, "passed": False})


def get_flip_ticket_count(context: Context, image: ndarray, roi: list[int], text_modifier=lambda x: x) -> int | None:
    """
    独立读取指定ROI的翻牌卷数量(调用custom_oc)，支持自定义文本修改
    :param context: MAA上下文
    :param image: 屏幕图像
    :param roi: 识别区域 [x, y, w, h]
    :param text_modifier: 文本修改函数，入参原始识别文本，返回修改后文本（用于去掉前缀/替换字符等）
    :return: 解析后的整型数字,失败返回None
    """

    reco_detail = context.run_recognition("custom_ocr", image, {"custom_ocr": {"roi": roi}})

    # 基础校验：识别器返回None或未命中文本
    if reco_detail is None or not reco_detail.hit:
        logger.warning(f"[get_flip_ticket_count] ROI{roi} 未识别到任何文本")
        return None

    # 提取并清洗原始识别文本
    source_text = str(reco_detail.best_result.text).strip()  # type: ignore
    logger.debug(f"[get_flip_ticket_count] ROI{roi} 原始识别文本：{source_text}")

    # 执行自定义文本修改（似乎python和低代码的OCR不一样,所以这里目前没有修改）
    modified_text = text_modifier(source_text)
    logger.debug(f"[get_flip_ticket_count] ROI{roi} 修改后识别文本：{modified_text}")

    # 正则提取纯数字
    num_match = re.search(r"\d+", modified_text)
    if not num_match:
        logger.warning(f"[get_flip_ticket_count] ROI{roi} 未提取到有效数字，修改后文本：{modified_text}")
        return None

    # 数字转换（异常捕获）
    try:
        ticket_count = int(num_match.group())
        logger.info(f"[get_flip_ticket_count] ROI{roi} 解析到翻牌卷数量:{ticket_count}")
        return ticket_count
    except ValueError:
        logger.warning(f"[get_flip_ticket_count] ROI{roi} 数字转换失败，提取字符串：{num_match.group()}")
        return None


@AgentServer.custom_recognition("FindAccessoryFlipTicket")
class FindAccessoryFlipTicket(CustomRecognition):
    """
    秘境饰品翻牌卷识别
    """

    # 饰品翻牌卷ROI
    ACCESSORY_TICKET_ROI = [550, 481, 171, 238]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        logger.debug("===== 执行饰品翻牌卷识别 =====")

        # 调用独立识别函数，传入ROI+自定义文本修改
        # lambda x: x[1:] if x else x是去掉第一个字符，无修改则改为lambda x:x
        ticket_count = get_flip_ticket_count(
            context=context,
            image=argv.image,
            roi=self.ACCESSORY_TICKET_ROI,
            text_modifier=lambda x: x,
        )

        if ticket_count is None:
            logger.warning("饰品翻牌卷数量识别失败,出错")
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        if ticket_count > 0:
            logger.info(f"饰品翻牌卷数量{ticket_count}>0,执行")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

        logger.info(f"饰品翻牌卷数量{ticket_count}≤0,结束")
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("FindGearFlipTicket")
class FindGearFlipTicket(CustomRecognition):
    """
    忍具翻牌卷识别:和上面的饰品翻牌差不多
    """

    # 忍具翻牌卷ROI
    GEAR_TICKET_ROI = [436, 483, 138, 236]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        logger.debug("===== 执行忍具翻牌卷识别 =====")

        ticket_count = get_flip_ticket_count(
            context=context,
            image=argv.image,
            roi=self.GEAR_TICKET_ROI,
            text_modifier=lambda x: x,
        )

        if ticket_count is None:
            logger.warning("忍具翻牌卷数量识别失败,出错")
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        if ticket_count > 0:
            logger.info(f"忍具翻牌卷数量{ticket_count}>0,执行")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

        logger.info(f"忍具翻牌卷数量{ticket_count}≤0,结束")
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("SecretRealmTicket")
class SecretRealmTicket(CustomRecognition):
    """
    秘境挑战卷识别:和上面的饰品翻牌差不多
    """

    # 秘境挑战卷ROI
    Secret_Real_Roi = [496, 624, 39, 44]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        logger.debug("===== 执行秘境挑战卷识别 SecretRealmTicket =====")

        ticket_count = get_flip_ticket_count(
            context=context,
            image=argv.image,
            roi=self.Secret_Real_Roi,
            text_modifier=lambda x: x,
        )

        if ticket_count is None:
            logger.warning("[SecretRealmTicket] 秘境挑战卷数量识别失败,出错,可能是挑战卷不够了")
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        if ticket_count > 0:
            logger.info(f"[SecretRealmTicket] 秘境挑战卷数量{ticket_count}>0,执行")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

        logger.info(f"[SecretRealmTicket] 秘境挑战卷数量{ticket_count}≤0,结束")
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("MissionOfficeStrategy")
class MissionOfficeStrategy(CustomRecognition):
    """
    策略
    目前刷新上限 ROI: [1004,614,27,27]
    可接受任务 ROI: [1003,648,22,28]
    判断公式：(目前刷新上限 - 9) * 3 >= 可接受任务
    也就是期望是一次刷新能刷3个神秘箱子任务,紫箱子比较转
    """

    # 资源上限 识别ROI
    MAX_RESOURCE_ROI = [1004, 614, 27, 27]
    # 已获得资源个数 识别ROI
    CURRENT_RESOURCE_ROI = [1003, 648, 22, 28]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        logger.debug("===== 执行任务集会所策略选择 MissionOfficeStrategy =====")

        # 目前刷新上限
        max_resource = get_flip_ticket_count(
            context=context,
            image=argv.image,
            roi=self.MAX_RESOURCE_ROI,
            text_modifier=lambda x: x,
        )

        # 可接受任务
        current_resource = get_flip_ticket_count(
            context=context,
            image=argv.image,
            roi=self.CURRENT_RESOURCE_ROI,
            text_modifier=lambda x: x,
        )

        # 识别失败
        if max_resource is None or current_resource is None:
            logger.warning("[MissionOfficeStrategy] 数字识别失败,执行安全策略(优先紫箱子任务)")
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        logger.info(f"[MissionOfficeStrategy] 识别结果：刷新上限={max_resource},可接取={current_resource}")

        condition = (max_resource - 9) * 3 >= current_resource
        if condition:
            logger.info("[MissionOfficeStrategy] 公式条件成立,执行贪心策略(只接紫箱子任务)")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})
        else:
            logger.info("[MissionOfficeStrategy] 公式条件不成立,执行安全策略(优先紫箱子任务)")
            return CustomRecognition.AnalyzeResult(box=None, detail={})


def read_copper(context, image):
    """返回 (完整OCR文本, (当前轮次, 上限轮次, 当前次数, 上限次数) 或 None)"""
    d = context.run_recognition(
        "custom_ocr_get_copper",
        image,
        {"custom_ocr_get_copper": {"roi": [64, 468, 358, 32]}},
    )
    text = str(d.best_result.text).strip() if d and d.hit else ""

    m1 = re.search(r"(\d+)[/／|](\d+)轮", text)
    m2 = re.search(r"投币.*?(\d+)[/／|](\d+)", text)

    if not (m1 and m2):
        logger.warning(f"招财识别失败,原始文本:{text!r}")
        return text, None

    v = (int(m1[1]), int(m1[2]), int(m2[1]), int(m2[2]))
    if any(x > 50 for x in v):
        logger.warning(f"招财识别数值超过50,原始文本:{text!r}")
        return text, None

    return text, v


@AgentServer.custom_recognition("CheckGetCopperRoll")
class CheckGetCopperRoll(CustomRecognition):
    """检测招财轮次,识别轮次大于设定轮次+1则通过"""

    def analyze(self, context, argv):
        count = int(json.loads(argv.custom_recognition_param).get("count", "1"))
        text, v = read_copper(context, argv.image)
        now_count = v[0] if v else 51
        logger.info(f"当前轮次:{now_count},设定轮次{count},原始文本:{text!r}")
        if now_count >= count + 1:
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("CheckGetCopperCount")
class CheckGetCopperCount(CustomRecognition):
    """检测招财次数,识别次数大于设定次数则通过"""

    def analyze(self, context, argv):
        count = int(json.loads(argv.custom_recognition_param).get("count", "1"))
        text, v = read_copper(context, argv.image)
        now_count = v[2] if v else 51
        logger.info(f"当前次数:{now_count},设定次数{count},原始文本:{text!r}")
        if now_count >= count:
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("InitBuyEnergyCount")
class InitBuyEnergyCount(CustomRecognition):
    """
    初始化购买体力计数器: 识别到 0-30 的数字则通过,重置 CheckBuyEnergyCount 的初始值
    """

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        roi = [637, 379, 120, 56]
        value, _ = get_digit_count(context, argv.image, roi)

        if value is None:
            logger.info("初始值未识别到数字")
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        if not (0 <= value <= 30):
            logger.warning(f"识别值 {value} 出错,")
            return CustomRecognition.AnalyzeResult(box=None, detail={"value": value})

        CheckBuyEnergyCount.start_count = value
        logger.info(f"InitBuyEnergyCount: 识别到有效值 {value}")
        return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"value": value})


@AgentServer.custom_recognition("CheckBuyEnergyPrice")
class CheckBuyEnergyPrice(CustomRecognition):
    """
    检测购买体力单次所需金币,超过设定上限或识别异常时通过(触发停止购买)
    """

    GOLD_COST_ROI = [555, 465, 85, 45]
    MIN_OCR_SCORE = 0.85

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        try:
            param = json.loads(argv.custom_recognition_param or "{}")
            max_price = int(param.get("max_price", "40"))
        except (TypeError, ValueError, json.JSONDecodeError):
            logger.warning(f"单次金币上限参数无效:{argv.custom_recognition_param!r},任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

        if max_price <= 0:
            logger.warning(f"单次金币上限配置无效({max_price}),任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"max_price": max_price})

        reco_detail = context.run_recognition(
            "GetTextWithNumers",
            argv.image,
            {"GetTextWithNumers": {"roi": self.GOLD_COST_ROI}},
        )
        if reco_detail is None or not reco_detail.hit or reco_detail.best_result is None:
            logger.warning("未识别到购买体力所需金币,出于安全考虑停止购买")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

        source_text = str(reco_detail.best_result.text).strip()
        score = float(getattr(reco_detail.best_result, "score", 0.0))
        if score < self.MIN_OCR_SCORE:
            logger.warning(f"购买体力金币识别置信度过低({score:.3f},文本:{source_text!r}),任务停止")
            return CustomRecognition.AnalyzeResult(
                box=Rect(0, 0, 1, 1),
                detail={"text": source_text, "score": score},
            )

        nums = re.findall(r"\d+", source_text, re.ASCII)
        if len(nums) != 1:
            logger.warning(f"购买体力金币文本异常({source_text!r}),任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"text": source_text})

        price = int(nums[0])
        if price < 10 or price > 1000 or price % 10 != 0:
            logger.warning(f"购买体力金币识别值异常({price},文本:{source_text!r}),任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"price": price})

        if price > max_price:
            logger.info(f"当前单次购买体力需 {price} 金币,超过设定上限 {max_price} 金币,任务停止")
            return CustomRecognition.AnalyzeResult(
                box=Rect(0, 0, 1, 1),
                detail={"price": price, "max_price": max_price},
            )

        logger.debug(f"购买体力金币检查通过:当前单价 {price} <= 设定上限 {max_price}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"price": price, "max_price": max_price})


@AgentServer.custom_recognition("CheckBuyEnergyCount")
class CheckBuyEnergyCount(CustomRecognition):
    """
    检测购买体力次数是否达到停止条件:
    - mode=delta(默认): 第一次识别剩余次数 - 当前剩余次数 >= count 时通过
    - mode=min_remain: 当前剩余次数 <= min_remain 时通过
    - mode=price_only: 仅当剩余次数为 0 或识别异常时通过(由 CheckBuyEnergyPrice 控制停止)
    """

    REMAIN_COUNT_ROI = [637, 379, 120, 56]
    start_count = -1

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        try:
            param = json.loads(argv.custom_recognition_param or "{}")
        except (TypeError, json.JSONDecodeError):
            logger.warning(f"购买体力参数解析失败:{argv.custom_recognition_param!r},任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

        mode = str(param.get("mode", "delta"))

        value, _ = get_digit_count(context, argv.image, self.REMAIN_COUNT_ROI)
        if value is None:
            logger.info("识别数字出错,任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

        now_count = value
        if not (0 <= now_count <= 30):
            logger.warning(f"识别剩余购买次数异常({now_count}),任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"now_count": now_count})

        if now_count == 0:
            logger.info("今日购买体力剩余次数为 0,任务停止")
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"now_count": now_count})

        if mode == "price_only":
            logger.debug(f"仅按金币上限模式,当前剩余次数:{now_count}")
            return CustomRecognition.AnalyzeResult(box=None, detail={"now_count": now_count})

        if mode == "min_remain":
            try:
                min_remain = int(param.get("min_remain", "20"))
            except (TypeError, ValueError):
                logger.warning(f"最低剩余购买次数参数无效:{param.get('min_remain')!r},任务停止")
                return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"now_count": now_count})

            if not (0 <= min_remain <= 30):
                logger.warning(f"最低剩余购买次数超出范围({min_remain}),任务停止")
                return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"now_count": now_count})

            if now_count <= min_remain:
                logger.info(f"剩余购买次数 {now_count} 已达到设定下限 {min_remain},任务停止")
                return CustomRecognition.AnalyzeResult(
                    box=Rect(0, 0, 1, 1),
                    detail={"now_count": now_count, "min_remain": min_remain},
                )

            logger.debug(f"剩余次数下限模式:当前剩余:{now_count},设定下限:{min_remain}")
            return CustomRecognition.AnalyzeResult(box=None, detail={"now_count": now_count})

        if mode == "delta":
            try:
                count = int(param.get("count", "1"))
            except (TypeError, ValueError):
                logger.warning(f"购买次数参数无效:{param.get('count')!r},任务停止")
                return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"now_count": now_count})

            if self.start_count == -1:
                logger.info("出错,未初始化")
                return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

            sum_count = self.start_count - now_count

            if sum_count < 0:
                logger.info("识别值大于初始值,识别出错,任务停止")
                return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"now_count": now_count})

            if sum_count >= count:
                logger.info(
                    f"达到设定值{count},累计值:{sum_count},初始值{self.start_count},识别值{now_count}"  # noqa: E501
                )
                return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"now_count": now_count})

            logger.debug(
                f"购买体力计数器状态:设定值:{count} 累计值:{sum_count},初始值{self.start_count},识别值{now_count}"  # noqa: E501
            )
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        logger.warning(f"未知购买体力模式:{mode!r},任务停止")
        return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={"mode": mode})


@AgentServer.custom_recognition("SwitchAccountFindTargetArea")
class SwitchAccountFindTargetArea(CustomRecognition):
    """
    切换账号找目标区
    """

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        param = json.loads(argv.custom_recognition_param)
        target_area = param.get("expected", "521")
        area_roi = context.run_recognition("switch_account_target_area_roi", argv.image)
        for result in area_roi.all_results:
            box = list(result.box)
            reco_detail = context.run_recognition("custom_ocr", argv.image, {"custom_ocr": {"roi": box}})
            if reco_detail and reco_detail.hit:
                try:
                    area_num = reco_detail.best_result.text.strip()
                    if area_num == target_area:
                        return CustomRecognition.AnalyzeResult(box=box, detail={})
                except (AttributeError, ValueError, TypeError):
                    continue
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("CheckIsAndroid")
class CheckIsAndroid(CustomRecognition):
    """
    是否在安卓环境中运行
    """

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        if is_android:
            context.override_pipeline(
                {
                    "start_up_switch_social_media_account": {
                        "action": "DoNothing",
                        "focus": {
                            "Node.Action.Starting": '<font color="tomato">安卓端man-MaaFwApp目前不尝试唤起qq</font>'
                        },
                    },
                    "switch_account_switch_social_media_account": {
                        "action": "DoNothing",
                        "focus": {
                            "Node.Action.Starting": '<font color="tomato">安卓端man-MaaFwApp目前不尝试唤起qq</font>'
                        },
                    },
                },
            )
            return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})
        return CustomRecognition.AnalyzeResult(box=None, detail={})


@AgentServer.custom_recognition("NodeRecognitionResultRegister")
class NodeRecognitionResultRegister(CustomRecognition):
    """
    节点识别结果寄存器,储存一个节点的识别结果
    """

    storage: dict[str, RecognitionDetail] = {}

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        param = json.loads(argv.custom_recognition_param)
        node = param.get("node")
        key = param.get("key", node)

        info = context.run_recognition(node, argv.image)
        NodeRecognitionResultRegister.storage[key] = info
        # print(NodeRecognitionResultRegister.storage)

        if info is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={})
        return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1), detail={})

    @classmethod
    def get(cls, key: str) -> RecognitionDetail | None:
        return cls.storage.get(key)

    @classmethod
    def clear(cls, node: str) -> None:
        cls.storage.pop(node, None)


def get_all_texts(info: RecognitionDetail | None) -> set[str]:
    if info is None:
        return set()
    return {r.text.strip() for r in (info.filtered_results or []) if getattr(r, "text", None)}


def find_substring_pairs(
    ta: set[str],
    tb: set[str],
) -> set[tuple[str, str]]:
    """
    刷体力(做装备)识别结果配对,如果两个结果是双向字串就返回成功
    """
    return {(x, y) for x in ta for y in tb if x in y or y in x}


@AgentServer.custom_recognition("UseEnergyCheckGear")
class UseEnergyCheckGear(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        param = json.loads(argv.custom_recognition_param)
        node = param.get("node")
        ref_key = param.get("key", node)

        current = context.run_recognition(node, argv.image)
        ref = NodeRecognitionResultRegister.get(ref_key)

        ref_texts = get_all_texts(ref)
        cur_texts = get_all_texts(current)
        common = find_substring_pairs(ref_texts, cur_texts)

        if common:
            NodeRecognitionResultRegister.clear(ref_key)
            logger.info(f"[UseEnergyCheckGear] 匹配: {common}")
            return CustomRecognition.AnalyzeResult(
                box=Rect(0, 0, 1, 1),
                detail={"matched": [f"{a} ~ {b}" for a, b in common]},
            )

        logger.warning("[UseEnergyCheckGear] 未匹配")
        logger.warning(f"  ref     ({ref_key}): {sorted(ref_texts)}")
        logger.warning(f"  current ({node}): {sorted(cur_texts)}")
        return CustomRecognition.AnalyzeResult(box=None, detail={})

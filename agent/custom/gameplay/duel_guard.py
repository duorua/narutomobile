import time

from .vision import best, image_at, match_template

# 单独识别图标，避免在 go_to_war 自定义识别里递归调用自身。
ICON = {
    "recognition": "TemplateMatch",
    "roi": [1069, 506, 190, 190],
    "template": "Weekly_win/go_to_war.png",
    "threshold": 0.9,
}
TARGET = "决斗场只匹配玩家"


def center(box):
    x, y, w, h = box
    return x + w // 2, y + h // 2


def label(rows, text, area, confidence=0.9):
    found = [row for row in rows if row.text == text]
    if len(found) != 1 or found[0].score < confidence:
        return None
    x, y, w, h = found[0].box
    left, top, right, bottom = area
    if left <= x < x + w <= right and top <= y < y + h <= bottom:
        return x, y, w, h


def red_tab(region):
    b, g, r = region.astype(int).transpose(2, 0, 1)
    return ((r > 110) & (r > 2 * g) & (r > 2 * b)).mean() > 0.25


class Screen:
    def __init__(self, base):
        self.back = image_at(str(base / "image/Easy_season/team_dash_back.png"))
        self.boxes = [image_at(str(base / f"image/Shop/{key}.png")) for key in ("not_check", "check")]

    def back_button(self, image):
        if self.back is None:
            return None
        scores = match_template(image[630:, :190], self.back)
        score, (x, y) = best(scores)
        if score >= 0.85:
            return center((x, y + 630, self.back.shape[1], self.back.shape[0]))

    def checkbox(self, image, rows):
        import numpy as np

        box = label(rows, TARGET, (205, 334, 441, 398))
        if not box or any(t is None for t in self.boxes):
            return None
        _, y, w, h = box
        if not (20 <= h <= 36 and 162 <= w <= 207):
            return None
        mid = y + h // 2
        # 1280×720 实测左列第三行框中心约 (633, 368)。右列同一行有另一个绿勾。
        crop = image[333:401, 586:680]
        matches = []
        for checked, template in enumerate(self.boxes):
            scores = match_template(crop, template)
            score, (x, y) = best(scores)
            if score >= 0.87:
                ys, xs = np.where(scores >= 0.87)
                if np.ptp(xs) > 8 or np.ptp(ys) > 8:
                    return None
                matches.append((bool(checked), x, y, template.shape[:2]))
        if len(matches) != 1:
            return None
        checked, x, y, (h, w) = matches[0]
        point = center((586 + x, 333 + y, w, h))
        if abs(point[0] - 633) > 12 or abs(point[1] - mid) > 10:
            return None
        b, g, r = crop[y : y + h, x : x + w].astype(int).transpose(2, 0, 1)
        green = ((g > 160) & (g > r + 65) & (g > b + 25)).mean()
        if (checked and 0.08 <= green <= 0.45) or (not checked and green < 0.005):
            return point, checked

    def locate(self, context, image, stage):
        if image is None or image.shape != (720, 1280, 3):
            return None
        if stage in ("战备", "开战"):
            war = context.run_recognition("solo_duel_icon", image, {"solo_duel_icon": ICON})
            if not war or not war.hit or war.best_result.score < ICON["threshold"]:
                return None
            wx, wy = center(war.box)
            if not (1140 <= wx <= 1200 and 580 <= wy <= 635):
                return None
            # 加载时完整单人页可能仍在底层。候选和两次点击前都须在本帧排除加载。
            loading = context.run_recognition("loading_page", image)
            if loading is None or loading.hit is not False:
                return None

        def ocr(roi):
            detail = context.run_recognition(
                "custom_ocr", image, {"custom_ocr": {"roi": roi, "expected": [".+"], "replace": []}}
            )
            return detail.all_results if detail and detail.hit else []

        rows = ocr([0, 0, 1280, 720])
        if not rows:
            return None
        if any(word in row.text for row in rows for word in ("是否", "购买", "确认", "取消", "接受", "拒绝", "邀请")):
            return None
        if stage in ("战备", "开战"):
            if any(word in row.text for row in rows for word in ("匹配", "寻找", "对手", "排队", "时间", "战斗力一致")):
                return None
            # 单人和双人标签同时存在，红色选中背景才说明当前为单人。
            if not (
                label(rows, "单人模式", (0, 90, 110, 360))
                and red_tab(image[150:300, 70:108])
                and not red_tab(image[420:560, 70:108])
            ):
                return None
            # 全屏 OCR 可能把战备、决斗任务和战报合成一行。按本帧的独立按钮定位，避免点击合并框中心。
            prep = label(ocr([613, 659, 126, 55]), "战备", (610, 646, 745, 716))
            if prep and label(ocr([744, 657, 132, 62]), "决斗任务", (730, 640, 890, 720)):
                return center(prep) if stage == "战备" else (wx, wy)
        if stage in ("更多设置", "检查开关"):
            # 公告可能遮挡页标题，以左栏同屏的三个独立标签核对战备大厅。
            more = label(rows, "更多设置", (0, 465, 145, 545))
            if not (
                more and label(rows, "预设阵容", (0, 100, 155, 190)) and label(rows, "常用秘卷", (0, 365, 155, 470))
            ):
                return None
            if stage == "更多设置":
                return center(more)
            if not (red_tab(image[479:533, 105:132]) and label(rows, "PVP屏蔽伤害数字", (200, 170, 445, 250))):
                return None
            state = self.checkbox(image, rows)
            back = self.back_button(image)
            if state and back:
                return *state, back


def start(context, screen):
    tasker = context.tasker
    controller = tasker.controller

    def wait(stage, *, verify=None):
        previous = None
        for attempt in range(5):
            if attempt:
                time.sleep(0.3)
            if tasker.stopping:
                return None
            capture = controller.post_screencap().wait()
            if not capture.succeeded:
                print("决斗场截图失败", stage, flush=True)
                return None
            result = screen.locate(context, capture.get(), stage)
            if result and stage != "检查开关":
                return result
            if result:
                point, checked, _ = result
                if verify and (checked or max(abs(a - b) for a, b in zip(point, verify, strict=True)) > 6):
                    previous = None
                    continue
                if previous == result:
                    return result
            previous = result
        print("决斗场未能确认", "关闭后复核" if verify else stage, flush=True)
        return None

    def tap(point):
        if not point or tasker.stopping or not controller.post_click(*point).wait().succeeded:
            return False
        time.sleep(0.4)
        return True

    for stage in ("战备", "更多设置"):
        if not tap(wait(stage)):
            return False
    state = wait("检查开关")
    if not state:
        return False
    if state[1]:
        if not tap(state[0]):
            return False
        print("决斗场已点一次只匹配玩家，等待空框", flush=True)
        state = wait("检查开关", verify=state[0])
        if not state:
            return False
    print("决斗场已确认只匹配玩家关闭", flush=True)
    if not tap(state[2]):
        return False
    return tap(wait("开战"))


def register(resource, base):
    from maa.custom_action import CustomAction
    from maa.custom_recognition import CustomRecognition

    screen = Screen(base)
    last_round = None

    def round_key(context, argv):
        return (
            argv.task_detail.task_id,
            context.get_hit_count("weekly_win_without_fail"),
            context.get_hit_count("win_counter"),
        )

    @resource.custom_recognition("SoloDuelReady")
    class SoloReady(CustomRecognition):
        pending = None

        def analyze(self, context, argv):
            if argv.task_detail.entry != "weekly_win" or argv.node_name != "go_to_war":
                return None
            point = screen.locate(context, argv.image, "开战")
            if not point:
                self.pending = None
                return None
            current = round_key(context, argv)
            if current == last_round:
                # 上游匹配节点先命中时不会调用本识别器，匹配次数变化也要打断连续确认。
                key = (current, context.get_hit_count("weekly_win_matching"), point)
                now = time.monotonic()
                if not self.pending or self.pending[0] != key or now - self.pending[2] > 2:
                    self.pending = (key, now, now)
                    return None
                _, since, _ = self.pending
                self.pending = (key, since, now)
                if now - since < 3:
                    return None
            self.pending = None
            return (*point, 1, 1)

    @resource.custom_action("StartSoloDuel")
    class GuardedStart(CustomAction):
        attempts = 0

        def run(self, context, argv):
            nonlocal last_round
            if argv.task_detail.entry != "weekly_win" or argv.node_name != "go_to_war":
                return False
            # 上游开战页会自循环（例如提示再次开战）。没有新结算时至多重新检查一次。
            current = round_key(context, argv)
            self.attempts = self.attempts + 1 if current == last_round else 1
            last_round = current
            if self.attempts > 2:
                print("决斗场连续停留在开战页，停止本次任务", flush=True)
                return False
            return start(context, screen)

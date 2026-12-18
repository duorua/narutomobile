import ctypes
import json
import sys
from pathlib import Path
from time import monotonic, sleep

from maa.agent.agent_server import AgentServer, TaskDetail
from maa.context import Context
from maa.custom_action import CustomAction
from maa.define import RectType
from utils.counter import counter
from utils.logger import logger
from utils.utils import get_maafw_log_dirs

from ..utils import (
    check_resolution,
    clean_images_in_dirs,
    clean_logs_in_dir,
    cleanup_maafw_bak_logs,
    click,
    fast_ocr,
    fast_swipe,
    nonlinear_swipe,
    save_screenshot,
    validate_config,
    validate_mfa,
    wait_for_freezes,
)

root = Path(__file__).parent.parent.parent.parent
sys.path.insert(0, str(root))


@AgentServer.custom_action("StopTaskList")
class StopTaskList(CustomAction):
    """
    停止当前任务以及后续任务列表
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        context.tasker.post_stop()
        return CustomAction.RunResult(success=False)


@AgentServer.custom_action("Screenshot")
class Screenshot(CustomAction):
    """
    自定义截图动作，保存当前屏幕截图到指定目录。

    参数格式:
    {
        "save_dir": "保存截图的目录路径"
    }
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        save_screenshot(context)
        task_detail: TaskDetail = context.tasker.get_task_detail(argv.task_detail.task_id)  # type: ignore
        logger.debug(
            f"task_id: {task_detail.task_id}, task_entry: {task_detail.entry}, status: {task_detail.status._status}"
        )

        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("RetryFailed")
class RetryFailed(CustomAction):
    """
    重试失败
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        check_resolution(context)
        save_screenshot(context)
        validate_config(context)
        validate_mfa(context)
        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("GoIntoEntry")
class GoIntoEntry(CustomAction):
    """
    从主界面获取功能入口
    参数:
    {
        "template": "功能入口的匹配模板"
    }
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        target = json.loads(argv.custom_action_param).get("template", "")
        if not isinstance(target, str) and not isinstance(target, list):
            logger.error(f"目标格式错误: {target}")
            context.tasker.post_stop()
            return CustomAction.RunResult(success=False)
        # 检查目标是否为空字符串或空列表
        if (isinstance(target, str) and not target.strip()) or (isinstance(target, list) and len(target) == 0):
            logger.error(f"目标为空: {target}")
            context.tasker.post_stop()
            return CustomAction.RunResult(success=False)

        found, box = self.rec_entry(context, target)
        if found and box is not None:
            logger.info("识别到功能入口")
            click(context, *box)
            return CustomAction.RunResult(success=True)

        if context.tasker.stopping:
            logger.info("任务停止，提前退出")
            return CustomAction.RunResult(success=False)

        # 右滑两次
        for i in range(2):
            logger.info(f"右滑第{i + 1}次")
            context.run_task("main_screen_swipe_to_right")
            context.tasker.controller.post_screencap().wait()
            found, box = self.rec_entry(context, target)
            if found and box is not None:
                logger.info("识别到功能入口")
                click(context, *box)
                return CustomAction.RunResult(success=True)
            if context.tasker.stopping:
                logger.info("任务停止，提前退出")
                return CustomAction.RunResult(success=False)

        # 左滑两次
        for i in range(2):
            logger.info(f"左滑第{i + 1}次")
            context.run_task("main_screen_swipe_to_left")
            context.tasker.controller.post_screencap().wait()
            found, box = self.rec_entry(context, target)
            if found and box is not None:
                logger.info("识别到功能入口")
                click(context, *box)
                return CustomAction.RunResult(success=True)
            if context.tasker.stopping:
                logger.info("任务停止，提前退出")
                return CustomAction.RunResult(success=False)

        logger.error("获取功能入口失败")
        return CustomAction.RunResult(success=False)

    def rec_entry(self, context: Context, template: str | list[str]) -> tuple[bool, RectType | None]:
        reco_detail = context.run_recognition(
            "click_entry",
            context.tasker.controller.cached_image,
            {
                "click_entry": {
                    "recognition": {
                        "param": {
                            "template": template,
                        }
                    }
                },
            },
        )
        if reco_detail is None or not reco_detail.hit:
            logger.info("未识别到功能入口")
            return False, None

        if reco_detail.best_result is None:
            logger.warning("识别到功能入口但解析失败(best_result为空)")
            return False, None

        return True, reco_detail.best_result.box  # type: ignore


@AgentServer.custom_action("GoIntoEntryByGuide")
class GoIntoEntryByGuide(CustomAction):
    """
    从忍界指引进入特定功能
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        enter_name = json.loads(argv.custom_action_param).get("entry_name", "")
        if enter_name == "":
            logger.error("功能入口名称不能为空!")
            context.tasker.post_stop()
            return CustomAction.RunResult(success=False)

        if not isinstance(enter_name, str) and not isinstance(enter_name, list):
            logger.error(f"输入错误: {enter_name}")
            context.tasker.post_stop()
            return CustomAction.RunResult(success=False)
        if isinstance(enter_name, str):
            enter_name = [enter_name]

        start = [0, 0]
        end = [0, 0]
        list_roi = (26, 60, 404, 616)

        if context.tasker.stopping:
            logger.info("任务停止，提前退出")
            return CustomAction.RunResult(success=False)

        box = fast_ocr(context=context, expected=["回流"], roi=(0, 0, 195, 285))
        if box is None:
            logger.debug("该账号不为回归账号")
            start = [70, 600]
            end = [70, 300]
            list_roi = (0, 66, 219, 627)  # 防止识别到背景的排行榜
        else:
            logger.debug("该账号为回归账号")
            start = [300, 600]
            end = [300, 300]
            list_roi = (209, 88, 200, 580)
            box = fast_ocr(context, expected=["忍界指引"], roi=(0, 600, 212, 120))
            if box is None:
                return CustomAction.RunResult(success=False)

            click(context, *box)

        wait_for_freezes(context, 300)
        if context.tasker.stopping:
            logger.info("任务停止，提前退出")
            return CustomAction.RunResult(success=False)

        # 如果等级较低还有东西没解锁就会聚焦到这里
        # 此时需要先划到最顶上
        logger.info("滑动到最顶端")
        while True:
            if context.tasker.stopping:
                logger.info("任务停止，提前退出")
                return CustomAction.RunResult(success=False)

            if fast_ocr(
                context,
                expected=["天赋"],
                roi=list_roi,
                absolutely=True,
            ):
                break

            nonlinear_swipe(
                context,
                start_x=end[0],
                start_y=end[1],
                end_x=start[0],
                end_y=start[1],
                end_hold=False,
            )

        max_sweep_attempts = 20
        box = None
        logger.info(f"开始查找功能入口: {enter_name}")
        for _ in range(max_sweep_attempts):
            if context.tasker.stopping:
                logger.info("任务停止，提前退出")
                return CustomAction.RunResult(success=False)

            box = fast_ocr(context, expected=enter_name, roi=list_roi, absolutely=True)
            if box:
                logger.debug(f"识别到功能入口: {enter_name}")
                break

            logger.debug("未识别到功能入口，滑动页面")
            nonlinear_swipe(
                context,
                start_x=start[0],
                start_y=start[1],
                end_x=end[0],
                end_y=end[1],
            )

        if box is None:
            return CustomAction.RunResult(success=False)

        if context.tasker.stopping:
            logger.info("任务停止，提前退出")
            return CustomAction.RunResult(success=False)

        click(context, *box)
        sleep(0.5)

        box = fast_ocr(context, ["前往"], (834, 539, 287, 149))
        if box is None:
            return CustomAction.RunResult(success=False)
        else:
            click(context, *box)
            return CustomAction.RunResult(success=True)


@AgentServer.custom_action("CounterIncrement")
class CounterIncrement(CustomAction):
    """
    计数器自增动作
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        task_id = argv.task_detail.task_id
        counter.increment(task_id)
        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("NonlinearSwipe")
class NonlinearSwipe(CustomAction):
    """
    调用非线性滑动
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        swipe_params = {
            "start_x": 0,
            "start_y": 0,
            "end_x": 0,
            "end_y": 0,
            "end_hold": False,
            "duration": 150,
            "after_swipe_delay": 300,
            "steps": 5,
        }

        try:
            if argv.custom_action_param:
                swipe_params.update(json.loads(argv.custom_action_param))

            nonlinear_swipe(
                context=context,
                start_x=int(swipe_params["start_x"]),
                start_y=int(swipe_params["start_y"]),
                end_x=int(swipe_params["end_x"]),
                end_y=int(swipe_params["end_y"]),
                duration=int(swipe_params["duration"]),
                end_hold=swipe_params["end_hold"],
                after_swipe_delay=int(swipe_params["after_swipe_delay"]),
                steps=int(swipe_params["steps"]),
            )
            return CustomAction.RunResult(success=True)

        except Exception as e:
            logger.error(f"非线性滑动执行失败: {str(e)}")
            return CustomAction.RunResult(success=False)


@AgentServer.custom_action("CleanupAgentDebug")
class CleanupAgentDebug(CustomAction):
    def run(self, context, argv):
        keep_count = 3
        if argv.custom_action_param:
            param_dict = json.loads(argv.custom_action_param)
            count_val = param_dict.get("save_log_count", "")
            if count_val and str(count_val).isdigit():
                keep_count = max(int(count_val), 1)

        log_dirs = [d for d in get_maafw_log_dirs() if d.exists()]
        if not log_dirs:
            logger.info("[日志清理action] 日志目录不存在,跳过")
            return CustomAction.RunResult(success=True)

        has_error = False
        for target_dir in log_dirs:
            try:
                cutoff = cleanup_maafw_bak_logs(keep_count, target_debug_dir=target_dir)
                if cutoff is None:
                    logger.info(f"[日志清理action] 目录 {target_dir} 无法确定最旧日志,跳过日志/图片清理")
                    continue
                clean_logs_in_dir(cutoff, target_debug_dir=target_dir)
                clean_images_in_dirs(cutoff, target_debug_dir=target_dir)
            except Exception as e:
                logger.error(f"[日志清理action] 清理目录 {target_dir} 执行异常: {e}")
                has_error = True

        return CustomAction.RunResult(success=not has_error)


@AgentServer.custom_action("ShopSwipeBack")
class ShopSwipeBack(CustomAction):
    """
    商店兑换滑动回商品头部
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            context.clear_hit_count("shop_swipe_for_goods")
            fast_swipe(context, 280, 409, 1200, 404)
            return CustomAction.RunResult(success=True)
        except Exception as e:
            print(f"ShopSwipeBack动作执行失败: {e}")
            return CustomAction.RunResult(success=False)


@AgentServer.custom_action("SecondaryPasswordAction")
class SecondaryPasswordAction(CustomAction):
    """
    二级密码动作
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("ClickWithConsent")
class ClickWithConsent(CustomAction):
    """
    带用户授权校验的点击动作。
    只有当 custom_action_param 等于 "我同意" 时才执行点击。
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        # 1. 校验用户授权
        # 注意：从 pipeline_override 传递的 JSON 字符串可能被额外包裹引号
        consent = argv.custom_action_param
        # 去除可能的首尾空格和引号（JSON 字符串常会带引号）
        if isinstance(consent, str):
            consent = consent.strip().strip('"').strip("'")

        logger.info(f"收到授权文本: '{consent}'")

        if consent != "我同意":
            logger.error(f"未经授权（输入为“{consent}”），禁止执行协议勾选动作！")
            context.tasker.post_stop()
            return CustomAction.RunResult(success=False)

        # 2. 授权通过，执行点击逻辑
        node_name = argv.node_name  # "agree_agreement"
        image = context.tasker.controller.cached_image
        if image is None:
            logger.error("无法获取截图")
            return CustomAction.RunResult(success=False)

        # 使用节点自身的 recognition 配置来识别
        reco_detail = context.run_recognition(node_name, image, {})
        if reco_detail is None or not reco_detail.hit:
            logger.error("未识别到协议勾选框")
            return CustomAction.RunResult(success=False)

        best_box = reco_detail.best_result.box
        if best_box is None:
            logger.error("识别结果无有效 box")
            return CustomAction.RunResult(success=False)

        # 原 target_offset 为 [9, -45, -17, -20]
        x, y, w, h = best_box
        click_x = x + 9
        click_y = y - 45

        # 确保点击坐标在屏幕内
        resolution = context.tasker.controller.resolution
        click_x = max(0, min(click_x, resolution[0] - 1))
        click_y = max(0, min(click_y, resolution[1] - 1))

        logger.debug(f"执行协议勾选点击，坐标: ({click_x}, {click_y})")
        context.tasker.controller.post_click(click_x, click_y).wait()

        return CustomAction.RunResult(success=True)


def _mask_password_in_log_inplace(log_file: Path, psd: str) -> int:
    """
    分块扫描并在原位等长覆写日志中的密码字节，避免截断(O_TRUNC)主进程正在追加写入的活跃日志。
    返回实际脱敏替换次数。
    """
    psd_bytes = psd.encode("utf-8")
    psd_len = len(psd_bytes)
    if psd_len == 0:
        return 0

    mask_bytes = b"*" * psd_len
    chunk_size = 1024 * 1024
    overlap = psd_len - 1
    offsets: list[int] = []

    with open(log_file, "rb") as f:
        base_offset = 0
        tail = b""
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            buf = tail + chunk
            buf_start = base_offset - len(tail)
            search_from = 0
            while True:
                idx = buf.find(psd_bytes, search_from)
                if idx == -1:
                    break
                abs_offset = buf_start + idx
                if not offsets or abs_offset >= offsets[-1] + psd_len:
                    offsets.append(abs_offset)
                    search_from = idx + psd_len
                else:
                    search_from = max(idx + 1, offsets[-1] + psd_len - buf_start)
            base_offset += len(chunk)
            tail = buf[-overlap:] if overlap > 0 and len(buf) >= overlap else (buf if overlap > 0 else b"")

    if not offsets:
        return 0

    replaced = 0
    with open(log_file, "r+b") as f:
        for off in offsets:
            f.seek(off)
            if f.read(psd_len) == psd_bytes:
                f.seek(off)
                f.write(mask_bytes)
                replaced += 1
        f.flush()

    return replaced


@AgentServer.custom_action("SecondaryPasswordClear")
class SecondaryPasswordClear(CustomAction):
    """
    二级密码日志脱敏
    苦手的馊主意,如果任务没有执行或者炸了就不会脱敏
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        psd = ""
        if argv.custom_action_param:
            try:
                param = json.loads(argv.custom_action_param)
                psd = str(param.get("psd", "")).strip()
            except (json.JSONDecodeError, AttributeError, TypeError) as e:
                logger.error(f"SecondaryPasswordClear: 参数解析失败: {e}")
                return CustomAction.RunResult(success=False)

        # 过滤空值、默认值 "0" 及过短字符串，避免误把日志中常见数字替换成 "*"
        if len(psd) < 4:
            logger.info("SecondaryPasswordClear: 未提供有效二级密码(长度不足4位或为默认值), 跳过脱敏")
            return CustomAction.RunResult(success=True)

        log_files = [log_dir / "maafw.log" for log_dir in get_maafw_log_dirs()]
        existing_files = [p for p in log_files if p.exists()]
        if not existing_files:
            logger.warning(f"SecondaryPasswordClear: 日志文件不存在: {', '.join(str(p) for p in log_files)}")
            return CustomAction.RunResult(success=True)

        total_replaced = 0
        has_error = False
        for log_file in existing_files:
            try:
                count = _mask_password_in_log_inplace(log_file, psd)
                total_replaced += count
                if count > 0:
                    logger.info(f"SecondaryPasswordClear: 已完成脱敏 {log_file} (共替换 {count} 处)")
            except OSError as e:
                logger.error(f"SecondaryPasswordClear: 文件读写失败 ({log_file}): {e}")
                has_error = True
            except Exception as e:
                logger.error(f"SecondaryPasswordClear 执行失败 ({log_file}): {e}")
                has_error = True

        if total_replaced == 0 and not has_error:
            logger.info("SecondaryPasswordClear: 日志中未发现密码字符串, 无需脱敏")

        return CustomAction.RunResult(success=not has_error)


class _MumuIPC:
    """MuMu IPC 封装，使用多指 finger_touch_down / finger_touch_up 接口。"""

    def __init__(self, mumu_path: str, instance_index: int, package: bytes):
        dll_path = Path(mumu_path) / "shell" / "sdk" / "external_renderer_ipc.dll"
        if not dll_path.exists():
            raise RuntimeError(f"DLL 不存在: {dll_path}")

        self.lib = ctypes.CDLL(str(dll_path))

        self.lib.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
        self.lib.nemu_connect.restype = ctypes.c_int

        self.lib.nemu_get_display_id.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        self.lib.nemu_get_display_id.restype = ctypes.c_int

        # 多指接口 finger_touch_down / finger_touch_up
        self.lib.nemu_input_event_finger_touch_down.argtypes = [
            ctypes.c_int,  # handle
            ctypes.c_int,  # display_id
            ctypes.c_int,  # finger_id (1-based)
            ctypes.c_int,  # x
            ctypes.c_int,  # y
        ]
        self.lib.nemu_input_event_finger_touch_down.restype = ctypes.c_int

        self.lib.nemu_input_event_finger_touch_up.argtypes = [
            ctypes.c_int,  # handle
            ctypes.c_int,  # display_id
            ctypes.c_int,  # finger_id (1-based)
        ]
        self.lib.nemu_input_event_finger_touch_up.restype = ctypes.c_int

        self.handle = self.lib.nemu_connect(mumu_path, instance_index)
        if self.handle == 0:
            raise RuntimeError(f"nemu_connect 失败: mumu_path={mumu_path}, instance_index={instance_index}")

        self.display_id = self.lib.nemu_get_display_id(self.handle, package, 0)
        if self.display_id < 0:
            raise RuntimeError(f"nemu_get_display_id 失败: package={package!r}")

    def down(self, finger_id: int, x: int, y: int) -> int:
        return self.lib.nemu_input_event_finger_touch_down(self.handle, self.display_id, finger_id, x, y)

    def up(self, finger_id: int) -> int:
        return self.lib.nemu_input_event_finger_touch_up(self.handle, self.display_id, finger_id)

    def release_all(self) -> None:
        """抬起 finger_id 1-11,清理残留。"""
        for fid in range(1, 11):
            try:
                self.up(fid)
            except Exception:
                pass


# .mmor 坐标映射默认边界(这是测试时候的近似值,可能没那么准)
_MMOR_A_TOP, _MMOR_A_BOTTOM = 0.55, 0.0
_MMOR_B_LEFT, _MMOR_B_RIGHT = 0.0, 1.75


def _mmor_convert(a: float, b: float, screen_w: int, screen_h: int) -> tuple[int, int]:
    """press_rel:(a,b) → 像素坐标 (x,y)。"""
    nx = (b - _MMOR_B_LEFT) / (_MMOR_B_RIGHT - _MMOR_B_LEFT) * screen_w
    ny = (a - _MMOR_A_TOP) / (_MMOR_A_BOTTOM - _MMOR_A_TOP) * screen_h
    return int(round(nx)), int(round(ny))


def _build_timeline(actions: list, screen_w: int, screen_h: int):
    """解析成 (time_ms, cid, kind, x, y) ;up 事件保留最后一次坐标。"""
    tl: list[tuple[int, str, str, int, int]] = []
    t = 0
    active: dict[str, tuple[int, int]] = {}
    for act in actions:
        t += act.get("timing", 0)
        if act.get("type") != "touch":
            continue
        cid = str(act.get("extra1", ""))
        if not cid:
            continue
        data = act.get("data", "")
        if data.startswith("press_rel:"):
            a, b = map(float, data.split(":", 1)[1].strip("()").split(","))
            x, y = _mmor_convert(a, b, screen_w, screen_h)
            kind = "move" if cid in active else "down"
            tl.append((t, cid, kind, x, y))
            active[cid] = (x, y)
        elif data == "release" and cid in active:
            x, y = active[cid]  # 记录的最后位置
            tl.append((t, cid, "up", x, y))
            del active[cid]
    tl.sort(key=lambda e: e[0])
    return tl


@AgentServer.custom_action("ReplayMMOR")
class ReplayMMOR(CustomAction):
    """
    重放 .mmor 录制文件，通过 MuMu 多指 IPC 接口发送触控事件。

    可选参数:
        instance_index: int,默认 0
        package: str,游戏包名,默认从 .mmor 的 info.package_name 读取
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        param = json.loads(argv.custom_action_param or "{}")
        path = Path(param["path"])
        speed = float(param.get("speed", 1.0))
        adb_path = param.get("adb_path", "")
        instance_index = int(param.get("instance_index", 0))
        package_override = param.get("package")

        if not path.exists():
            logger.error(f"[ReplayMMOR] 文件不存在: {path}")
            return CustomAction.RunResult(success=False)

        if not adb_path:
            logger.error("[ReplayMMOR] 缺少 adb_path 参数")
            return CustomAction.RunResult(success=False)

        mumu_path = Path(adb_path).parent.parent

        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        # 从 .mmor 的 info 读取分辨率和包名
        info = data.get("info", {})
        screen_w = int(info.get("resolution_x", 1600))
        screen_h = int(info.get("resolution_y", 900))
        package = (package_override or info.get("package_name") or "com.tencent.KiHan").encode()

        timeline = _build_timeline(data.get("actions", []), screen_w, screen_h)
        if not timeline:
            logger.warning("[ReplayMMOR] 没有可重放的事件")
            return CustomAction.RunResult(success=True)

        try:
            nemu = _MumuIPC(str(mumu_path), instance_index, package)
        except Exception as e:
            logger.error(f"[ReplayMMOR] IPC 初始化失败: {e}")
            return CustomAction.RunResult(success=False)

        # cid → finger_id (1-based)
        cid_to_fid: dict[str, int] = {}
        next_fid = 1
        for _, cid, kind, _, _ in timeline:
            if kind == "down" and cid not in cid_to_fid:
                if next_fid > 10:
                    logger.warning(f"[ReplayMMOR] finger_id 超限，跳过 cid={cid}")
                    continue
                cid_to_fid[cid] = next_fid
                next_fid += 1

        logger.info(f"[ReplayMMOR] finger 映射: {cid_to_fid}")

        # 重放前清理残留触点
        nemu.release_all()
        sleep(0.1)

        t_start = monotonic()
        try:
            for t_ms, cid, kind, x, y in timeline:
                if cid not in cid_to_fid:
                    continue
                fid = cid_to_fid[cid]

                target = t_start + t_ms / 1000.0 / speed
                now = monotonic()
                if target > now:
                    sleep(target - now)

                if kind == "down":
                    nemu.down(fid, x, y)
                elif kind == "move":
                    # NemuIPC 没有独立 move，用 down 刷新坐标
                    nemu.down(fid, x, y)
                elif kind == "up":
                    nemu.up(fid)
        finally:
            nemu.release_all()

        logger.info(f"[ReplayMMOR] 重放完成，共 {len(timeline)} 个事件")
        return CustomAction.RunResult(success=True)

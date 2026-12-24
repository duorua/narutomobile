from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.define import Rect
from utils.secret_realm_sweep import _recognize, _remaining_target


@AgentServer.custom_recognition("SecretRealmSweepReturnNeeded")
class SecretRealmSweepReturnNeeded(CustomRecognition):
    """Only reopen the lobby when the normal task still needs sweep attempts."""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> CustomRecognition.AnalyzeResult:
        hit = argv.task_detail.entry == "secret_realm" and _remaining_target(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=Rect(0, 0, 1, 1) if hit else None, detail={})


@AgentServer.custom_recognition("SecretRealmSweepRoomCanReturn")
class SecretRealmSweepRoomCanReturn(CustomRecognition):
    """A visible solo-room control, never a return button behind a dialog."""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> CustomRecognition.AnalyzeResult:
        image = argv.image
        hit = (
            _recognize(context, "secret_realm_sweep_room_header", image) is not None
            and _recognize(context, "secret_realm_fight", image) is not None
            and _recognize(context, "secret_realm_sweep_confirm_leave", image) is None
        )
        return CustomRecognition.AnalyzeResult(box=Rect(33, 640, 142, 59) if hit else None, detail={})

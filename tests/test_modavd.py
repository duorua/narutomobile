import json
import sys
from unittest.mock import patch

import pytest
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum

from tools import check_modavd


@pytest.fixture
def device(tmp_path, monkeypatch):
    adb = tmp_path / "adb"
    adb.touch()
    (tmp_path / "extras").mkdir()
    monkeypatch.setattr(sys, "argv", ["check_modavd.py", str(tmp_path), "127.0.0.1:5555", "--adb", str(adb)])
    with patch.object(check_modavd, "AdbController", autospec=True) as controller, patch.object(check_modavd, "Tasker"):
        controller.return_value.resolution = (1280, 720)
        yield controller


def test_check_modavd(device, tmp_path, capsys):
    assert check_modavd.main() == 0
    config = {"extras": {"modavd": {"enable": True, "path": str(tmp_path)}}}
    assert json.loads(capsys.readouterr().out) == config
    device.assert_called_once_with(
        tmp_path / "adb",
        "127.0.0.1:5555",
        screencap_methods=MaaAdbScreencapMethodEnum.Encode,
        input_methods=MaaAdbInputMethodEnum.EmulatorExtras,
        config=config,
    )
    assert [call[0] for call in device.return_value.method_calls] == ["post_connection", "post_screencap"]


def test_external_library(device, tmp_path, capsys):
    lib = tmp_path / "libmodavd_extras.so"
    lib.touch()
    sys.argv.extend(["--lib", str(lib)])
    assert check_modavd.main() == 0
    assert json.loads(capsys.readouterr().out)["extras"]["modavd"] == {"enable": True, "lib": str(lib)}


@pytest.mark.parametrize("step", ["post_connection", "post_screencap"])
def test_failure_does_not_print_config(device, step, capsys):
    getattr(device.return_value, step).return_value.wait.return_value.succeeded = False
    assert check_modavd.main() == 1
    assert not capsys.readouterr().out
    if step == "post_connection":
        device.return_value.post_screencap.assert_not_called()


def test_reject_remote_device(device):
    sys.argv[2] = "192.0.2.1:5555"
    with pytest.raises(SystemExit):
        check_modavd.main()
    device.assert_not_called()

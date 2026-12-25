import builtins
import io
import runpy
import sys

import pytest

import glow.main as glow
from glow.main import DeviceError, main


VALID_SOURCE = (
    "leds 1;\n"
    "set 0 color #FF0000;\n"
    "on 0;\n"
    "wait 500ms;\n"
    "off 0;\n"
)
VALID_TRACE = (
    "0ms: LED 0 off, color #000000, brightness 100%\n"
    "0ms: LED 0 off, color #FF0000, brightness 100%\n"
    "0ms: LED 0 on, color #FF0000, brightness 100%\n"
    "500ms: LED 0 off, color #FF0000, brightness 100%\n"
    "Время завершения программы: 500 ms\n"
)


def write_program(tmp_path, source=VALID_SOURCE, name="program.glow"):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return path


def test_cli_simulation_success(tmp_path, capsys):
    path = write_program(tmp_path)

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == VALID_TRACE
    assert captured.err == ""


def test_cli_simulation_success_with_custom_stdout(tmp_path):
    path = write_program(tmp_path)
    output = io.StringIO()

    code = main([str(path)], stdout=output)

    assert code == 0
    assert output.getvalue() == VALID_TRACE


def test_cli_simulation_without_commands_prints_initial_state_and_time(tmp_path, capsys):
    path = write_program(tmp_path, "leds 2;\nrepeat 0 { on 0; }\n")

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == (
        "0ms: LED 0 off, color #000000, brightness 100%\n"
        "0ms: LED 1 off, color #000000, brightness 100%\n"
        "Время завершения программы: 0 ms\n"
    )
    assert captured.err == ""


class FakeSerialTransport:
    instances = []
    error_on_send = None
    error_after = 0

    def __init__(self, port, *, baudrate, timeout):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.frames = []
        self.closed = False
        self.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_exc_info):
        self.closed = True

    def send_frame(self, frame):
        self.frames.append(frame)
        if self.error_on_send is not None and len(self.frames) > self.error_after:
            raise self.error_on_send


@pytest.fixture
def fake_serial(monkeypatch):
    FakeSerialTransport.instances = []
    FakeSerialTransport.error_on_send = None
    FakeSerialTransport.error_after = 0
    monkeypatch.setattr(glow, "SerialFrameTransport", FakeSerialTransport)
    return FakeSerialTransport


def test_cli_device_success_and_options(tmp_path, capsys, fake_serial):
    path = write_program(tmp_path, "leds 2;\nset all color #FF0000;\non all;\nwait 15ms;\n")

    code = main(
        [
            str(path),
            "--port",
            "/dev/fake",
            "--baud",
            "9600",
            "--timeout",
            "2.5",
        ]
    )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert captured.err == ""
    assert len(fake_serial.instances) == 1
    transport = fake_serial.instances[0]
    assert (transport.port, transport.baudrate, transport.timeout) == (
        "/dev/fake",
        9600,
        2.5,
    )
    assert transport.frames == [
        "F" + "000000" * 8,
        "F" + "000000" * 8,
        "F" + "FF0000" * 2 + "000000" * 6,
    ]
    assert transport.closed is True


def test_cli_device_rejects_more_than_eight_before_opening(tmp_path, capsys, fake_serial):
    path = write_program(tmp_path, "leds 9;\non 8;\n")

    code = main([str(path), "--device", "/dev/fake"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == (
        "Строка 1, столбец 6: режим устройства поддерживает не более 8 "
        "светодиодов (объявлено 9)\n"
    )
    assert fake_serial.instances == []


def test_cli_device_wraps_err_and_closes_transport(tmp_path, capsys, fake_serial):
    path = write_program(tmp_path, "leds 1;\nrepeat 0 { on 0; }\non 0;\n")
    fake_serial.error_on_send = DeviceError("устройство отклонило кадр (ERR)")
    fake_serial.error_after = 1

    code = main([str(path), "--device", "/dev/fake"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == (
        "Строка 3, столбец 1: ошибка устройства: устройство отклонило кадр (ERR)\n"
    )
    assert fake_serial.instances[0].closed is True


def test_cli_device_open_error_is_reported(tmp_path, capsys, monkeypatch):
    path = write_program(tmp_path)

    def broken_transport(*_args, **_kwargs):
        raise DeviceError("не удалось открыть порт '/dev/missing': нет файла")

    monkeypatch.setattr(glow, "SerialFrameTransport", broken_transport)

    code = main([str(path), "--device", "/dev/missing"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == (
        "Ошибка устройства: не удалось открыть порт '/dev/missing': нет файла\n"
    )


def test_cli_file_not_found(tmp_path, capsys):
    path = tmp_path / "missing.glow"

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == f"Ошибка: файл '{path}' не найден.\n"


def test_cli_path_is_directory(tmp_path, capsys):
    code = main([str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == (
        f"Ошибка: путь '{tmp_path}' является директорией, а не файлом.\n"
    )


def test_cli_permission_error(tmp_path, capsys, monkeypatch):
    path = write_program(tmp_path)

    def mock_open(*_args, **_kwargs):
        raise PermissionError("Access denied")

    monkeypatch.setattr(builtins, "open", mock_open)

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == f"Ошибка: нет прав на чтение файла '{path}'.\n"


def test_cli_unicode_error(tmp_path, capsys, monkeypatch):
    path = write_program(tmp_path)

    def mock_open(*_args, **_kwargs):
        raise UnicodeDecodeError("utf-8", b"", 0, 1, "invalid")

    monkeypatch.setattr(builtins, "open", mock_open)

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == (
        f"Ошибка: файл '{path}' не является корректным UTF-8 текстом.\n"
    )


def test_cli_os_error(tmp_path, capsys, monkeypatch):
    path = write_program(tmp_path)

    def mock_open(*_args, **_kwargs):
        raise OSError("I/O failure")

    monkeypatch.setattr(builtins, "open", mock_open)

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == f"Ошибка при чтении файла '{path}': I/O failure\n"


@pytest.mark.parametrize(
    "source, expected_error",
    [
        ("leds 1; @", "Строка 1, столбец 9: недопустимый символ '@'"),
        (
            "leds 1;\nset 0 color #FF00;",
            "Строка 2, столбец 13: некорректный цветовой литерал: "
            "после '#' должно быть ровно 6 шестнадцатеричных цифр",
        ),
        (
            "leds 1;\nrepeat 2 {\n  on 0;\n",
            "Строка 2, столбец 10: незакрытый блок repeat: отсутствует '}'",
        ),
        (
            "leds 3;\nset 5 brightness 150%;\n",
            "Строка 2: индекс светодиода 5 вне диапазона 0..2\n"
            "Строка 2: яркость 150% вне диапазона 0-100%",
        ),
    ],
)
def test_cli_analysis_errors(tmp_path, capsys, source, expected_error):
    path = write_program(tmp_path, source)

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == expected_error + "\n"


def test_cli_missing_argument_exits_with_error(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main([])

    captured = capsys.readouterr()
    assert exc_info.value.code == 2
    assert "usage:" in captured.err
    assert captured.out == ""


def test_cli_help(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    captured = capsys.readouterr()
    assert exc_info.value.code == 0
    assert "usage:" in captured.out
    assert "Glow" in captured.out
    assert captured.err == ""


def test_script_entry_point(tmp_path, monkeypatch, capsys):
    path = write_program(tmp_path)
    main_path = glow.__file__
    monkeypatch.setattr(sys, "argv", [main_path, str(path)])

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(main_path, run_name="__main__")

    captured = capsys.readouterr()
    assert exc_info.value.code == 0
    assert captured.out == VALID_TRACE
    assert captured.err == ""

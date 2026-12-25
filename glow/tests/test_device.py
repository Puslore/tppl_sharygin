import os
import threading
import time

import pytest

import glow.main as glow
from glow.main import (
    DeviceError,
    GlowError,
    LedState,
    SerialFrameTransport,
    ensure_device_led_count,
    execute_device,
    prepare_program,
)


class FakeTransport:
    def __init__(self, responses=None):
        self.frames = []
        self._responses = list(responses or [])

    def send_frame(self, frame: str) -> None:
        self.frames.append(frame)
        if self._responses:
            response = self._responses.pop(0)
            if isinstance(response, Exception):
                raise response


def device_program(source):
    return prepare_program(source)


def test_execute_device_sends_frames_and_real_waits():
    program = device_program(
        "leds 3;\n"
        "set all color #FF0000;\n"
        "set all brightness 50%;\n"
        "on all;\n"
        "wait 500ms;\n"
        "off 2;\n"
        "wait 1s;\n"
        "wait 0ms;\n"
    )
    transport = FakeTransport()
    sleeps = []

    elapsed = execute_device(program, transport, sleep_func=sleeps.append)

    assert transport.frames == [
        "F" + "000000" * 8,
        "F" + "000000" * 8,
        "F" + "000000" * 8,
        "F" + "800000" * 3 + "000000" * 5,
        "F" + "800000" * 2 + "000000" * 6,
    ]
    assert sleeps == [0.5, 1.0, 0.0]
    assert elapsed == 1500


def test_execute_device_one_frame_per_all_and_repeats():
    transport = FakeTransport()
    sleeps = []
    program = device_program(
        "leds 1;\n"
        "set all color #00FF00;\n"
        "repeat 2 {\n"
        "  on all;\n"
        "  wait 10ms;\n"
        "  off all;\n"
        "}\n"
    )

    elapsed = execute_device(program, transport, sleep_func=sleeps.append)

    assert transport.frames == [
        "F" + "000000" * 8,
        "F" + "000000" * 8,
        "F" + "00FF00" + "000000" * 7,
        "F" + "000000" * 8,
        "F" + "00FF00" + "000000" * 7,
        "F" + "000000" * 8,
    ]
    assert sleeps == [0.01, 0.01]
    assert elapsed == 20


def test_execute_device_repeat_zero_sends_only_initial_frame():
    transport = FakeTransport()
    sleeps = []
    program = device_program("leds 2; repeat 0 { set all color #FFFFFF; wait 5s; }")

    elapsed = execute_device(program, transport, sleep_func=sleeps.append)

    assert transport.frames == ["F" + "000000" * 8]
    assert sleeps == []
    assert elapsed == 0


def test_execute_device_rejects_more_than_eight_leds():
    program = device_program("leds 9;\non 8;")
    transport = FakeTransport()

    with pytest.raises(GlowError) as exc_info:
        execute_device(program, transport, sleep_func=lambda _: None)

    assert str(exc_info.value) == (
        "Строка 1, столбец 6: режим устройства поддерживает не более 8 "
        "светодиодов (объявлено 9)"
    )
    assert transport.frames == []


def test_execute_device_wraps_initial_frame_error_with_leds_position():
    program = device_program("leds 1;\nset 0 color #FF0000;\non 0;\n")
    transport = FakeTransport([DeviceError("устройство отклонило кадр (ERR)")])

    with pytest.raises(GlowError) as exc_info:
        execute_device(program, transport, sleep_func=lambda _: None)

    assert str(exc_info.value) == (
        "Строка 1, столбец 6: ошибка устройства: устройство отклонило кадр (ERR)"
    )
    assert len(transport.frames) == 1


def test_execute_device_wraps_transport_error_with_source_position():
    program = device_program("leds 1;\nset 0 color #FF0000;\non 0;\n")
    transport = FakeTransport([None, DeviceError("устройство отклонило кадр (ERR)")])

    with pytest.raises(GlowError) as exc_info:
        execute_device(program, transport, sleep_func=lambda _: None)

    assert str(exc_info.value) == (
        "Строка 2, столбец 1: ошибка устройства: устройство отклонило кадр (ERR)"
    )
    assert len(transport.frames) == 2


def test_ensure_device_led_count_accepts_eight():
    program = device_program("leds 8;")
    ensure_device_led_count(program)


def _read_line_from_master(master_fd: int) -> bytes:
    line = bytearray()
    while not line.endswith(b"\n"):
        chunk = os.read(master_fd, 1)
        if not chunk:
            break
        line.extend(chunk)
    return bytes(line)


def _start_responder(master_fd, replies, received, greeting=None):
    def worker():
        try:
            if greeting is not None:
                os.write(master_fd, greeting)
            for reply in replies:
                line = _read_line_from_master(master_fd)
                received.append(line)
                if not line:
                    return
                if reply is not None:
                    os.write(master_fd, reply)
        except OSError:
            return

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread


@pytest.fixture
def pty_port():
    master_fd, slave_fd = os.openpty()
    port = os.ttyname(slave_fd)
    slaves = [slave_fd]
    masters = [master_fd]
    threads = []

    def factory(timeout=0.5, baudrate=115200):
        transport = SerialFrameTransport(port, timeout=timeout, baudrate=baudrate)
        if slaves:
            os.close(slaves.pop())
        return transport

    yield factory, master_fd, masters, threads

    for thread in threads:
        thread.join(timeout=2)
    for fd in slaves:
        try:
            os.close(fd)
        except OSError:
            pass
    for fd in masters:
        try:
            os.close(fd)
        except OSError:
            pass


def test_serial_transport_sends_frame_skips_ready_and_reads_ok(pty_port):
    factory, master_fd, _masters, threads = pty_port
    transport = factory()
    received = []
    frame = "F" + "FF0000" * 8

    thread = _start_responder(
        master_fd,
        [b"OK\n"],
        received,
        greeting=b"READY\n",
    )
    threads.append(thread)

    with transport:
        transport.send_frame(frame)

    assert received == [(frame + "\n").encode("ascii")]
    transport.close()
    with pytest.raises(DeviceError, match="закрыт"):
        transport.send_frame(frame)


def test_serial_transport_handles_ok_then_err_and_unexpected(pty_port):
    factory, master_fd, _masters, threads = pty_port
    transport = factory(timeout=0.05)
    received = []
    frame = "F" + "000000" * 8

    thread = _start_responder(
        master_fd,
        [b"OK\n", b"ERR\n", b"WHAT\n"],
        received,
    )
    threads.append(thread)

    with transport:
        transport.send_frame(frame)
        with pytest.raises(DeviceError, match="ERR"):
            transport.send_frame(frame)
        with pytest.raises(DeviceError, match="неожиданный ответ"):
            transport.send_frame(frame)

    assert len(received) == 3


def test_serial_transport_discards_garbage_before_ready(pty_port):
    factory, master_fd, _masters, threads = pty_port
    transport = factory()
    received = []
    frame = "F" + "FF0000" * 8
    greeting = b"\xff\x00boot log\r\nold junk without newline R x RREADY\r\n"

    thread = _start_responder(
        master_fd,
        [b"OK\n"],
        received,
        greeting=greeting,
    )
    threads.append(thread)

    with transport:
        transport.send_frame(frame)

    assert received == [(frame + "\n").encode("ascii")]


def test_serial_transport_discards_garbage_without_ready(pty_port):
    factory, master_fd, _masters, threads = pty_port
    transport = factory(timeout=0.05)
    received = []
    frame = "F" + "000000" * 8

    thread = _start_responder(
        master_fd,
        [b"OK\n"],
        received,
        greeting=b"boot garbage without newline",
    )
    threads.append(thread)

    with transport:
        transport.send_frame(frame)

    assert received == [(frame + "\n").encode("ascii")]


def test_serial_transport_ready_without_newline_and_extra_ready(pty_port):
    factory, master_fd, _masters, threads = pty_port
    transport = factory()
    received = []
    frame = "F" + "123456" * 8

    thread = _start_responder(
        master_fd,
        [b"OK\n"],
        received,
        greeting=b"READY\nREADY\n",
    )
    threads.append(thread)

    with transport:
        transport.send_frame(frame)

    assert received == [(frame + "\n").encode("ascii")]


def test_serial_transport_ready_without_any_tail(pty_port):
    factory, master_fd, _masters, threads = pty_port
    transport = factory()
    received = []
    frame = "F" + "654321" * 8

    thread = _start_responder(
        master_fd,
        [b"OK\n"],
        received,
        greeting=b"READY",
    )
    threads.append(thread)

    with transport:
        transport.send_frame(frame)

    assert received == [(frame + "\n").encode("ascii")]


def test_serial_transport_synchronize_closed_and_flush_error(pty_port, monkeypatch):
    factory, _master_fd, _masters, _threads = pty_port
    transport = factory(timeout=0.05)

    with transport:
        real_fd = transport._fd
        assert real_fd is not None
        transport._fd = None
        with pytest.raises(DeviceError, match="закрыт"):
            transport._synchronize()
        transport._fd = real_fd

        monkeypatch.setattr(transport, "_read_byte", lambda _deadline: None)
        monkeypatch.setattr(
            glow.termios,
            "tcflush",
            lambda *_args: (_ for _ in ()).throw(glow.termios.error("flush")),
        )
        transport._synchronize()
        assert transport._synchronized is True


def test_serial_transport_decodes_invalid_utf8_as_unexpected(pty_port):
    factory, master_fd, _masters, threads = pty_port
    transport = factory(timeout=0.05)
    received = []

    thread = _start_responder(master_fd, [b"\xff\n"], received)
    threads.append(thread)

    with transport:
        with pytest.raises(DeviceError, match="неожиданный ответ"):
            transport.send_frame("F" + "000000" * 8)


def test_serial_transport_times_out_without_response(pty_port):
    factory, _master_fd, _masters, _threads = pty_port
    transport = factory(timeout=0.05)

    with transport:
        with pytest.raises(DeviceError, match="не ответило за 0.05 с"):
            transport.send_frame("F" + "000000" * 8)


def test_serial_transport_constructor_errors(pty_port, tmp_path):
    factory, _master_fd, _masters, _threads = pty_port

    with pytest.raises(DeviceError, match="положительным"):
        factory(timeout=0)
    with pytest.raises(DeviceError, match="положительным"):
        factory(timeout=float("nan"))
    with pytest.raises(DeviceError, match="неподдерживаемая скорость"):
        factory(baudrate=12345)
    with pytest.raises(DeviceError, match="не удалось открыть порт"):
        SerialFrameTransport(str(tmp_path / "missing"))

    regular_file = tmp_path / "not_a_port.txt"
    regular_file.write_text("text", encoding="utf-8")
    with pytest.raises(DeviceError, match="не удалось настроить порт"):
        SerialFrameTransport(str(regular_file))


def test_serial_transport_rejects_non_posix(monkeypatch):
    monkeypatch.setattr(glow, "termios", None)
    with pytest.raises(DeviceError, match="POSIX"):
        SerialFrameTransport("/dev/null")


def test_serial_transport_write_error_and_zero_write(pty_port, monkeypatch):
    factory, _master_fd, _masters, _threads = pty_port
    transport = factory(timeout=0.05)

    with transport:
        monkeypatch.setattr(
            glow.os,
            "write",
            lambda _fd, _data: (_ for _ in ()).throw(OSError(5, "нет места")),
        )
        with pytest.raises(DeviceError, match="ошибка записи в устройство: нет места"):
            transport.send_frame("F" + "000000" * 8)

        monkeypatch.setattr(glow.os, "write", lambda _fd, _data: 0)
        with pytest.raises(DeviceError, match="не удалось записать кадр"):
            transport.send_frame("F" + "000000" * 8)


def test_serial_transport_handles_partial_writes(pty_port, monkeypatch):
    factory, _master_fd, _masters, _threads = pty_port
    transport = factory(timeout=0.1)
    real_write = os.write
    calls = {"count": 0}

    def partial_write(fd, data):
        if fd == transport._fd and calls["count"] == 0:
            calls["count"] += 1
            return real_write(fd, bytes(data)[:1])
        return real_write(fd, data)

    with transport:
        monkeypatch.setattr(glow.os, "write", partial_write)
        monkeypatch.setattr(transport, "_read_line", lambda: "OK")
        transport.send_frame("F" + "000000" * 8)

    assert calls["count"] == 1


def test_serial_transport_read_branches(pty_port, monkeypatch):
    factory, _master_fd, _masters, _threads = pty_port
    transport = factory(timeout=0.1)
    frame = "F" + "000000" * 8

    with transport:
        real_fd = transport._fd
        assert real_fd is not None
        transport._fd = None
        with pytest.raises(DeviceError, match="закрыт"):
            transport._read_line()
        transport._fd = real_fd

        ticks = iter([0.0, 10.0])
        monkeypatch.setattr(glow.time, "monotonic", lambda: next(ticks))
        with pytest.raises(DeviceError, match="не ответило"):
            transport._read_line()
        monkeypatch.undo()
        transport._fd = real_fd

        monkeypatch.setattr(
            glow.select,
            "select",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError(5, "сбой select")),
        )
        with pytest.raises(DeviceError, match="ошибка чтения из устройства: сбой select"):
            transport._read_line()

        monkeypatch.setattr(
            glow.select,
            "select",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("плохой fd")),
        )
        with pytest.raises(DeviceError, match="ошибка чтения из устройства: плохой fd"):
            transport._read_line()

        monkeypatch.setattr(glow.select, "select", lambda *_args, **_kwargs: ([real_fd], [], []))
        monkeypatch.setattr(
            glow.os,
            "read",
            lambda _fd, _n: (_ for _ in ()).throw(OSError(5, "сбой read")),
        )
        with pytest.raises(DeviceError, match="ошибка чтения из устройства: сбой read"):
            transport._read_line()

        monkeypatch.setattr(glow.os, "read", lambda _fd, _n: b"")
        with pytest.raises(DeviceError, match="закрыло соединение"):
            transport._read_line()


def test_serial_transport_close_ignores_restore_and_close_errors(pty_port, monkeypatch):
    factory, _master_fd, _masters, _threads = pty_port
    transport = factory()
    fd = transport._fd
    assert fd is not None

    monkeypatch.setattr(
        glow.termios,
        "tcsetattr",
        lambda *_args: (_ for _ in ()).throw(glow.termios.error("restore")),
    )
    monkeypatch.setattr(
        glow.os,
        "close",
        lambda _fd: (_ for _ in ()).throw(OSError("close")),
    )
    transport.close()
    assert transport._fd is None
    monkeypatch.undo()
    os.close(fd)

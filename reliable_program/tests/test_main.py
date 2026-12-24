"""Тесты сборщика показаний с локальными тестовыми серверами."""

from __future__ import annotations

import csv
import re
import socket
import threading
import time
from dataclasses import replace

import pytest

from reliable_program import main


def build_packet(spec: main.ServerSpec, values: tuple[object, ...]) -> bytes:
    payload = spec.decoder.pack(*values)
    return payload + bytes([sum(payload) & 0xFF])


def read_exact(
    conn: socket.socket,
    size: int,
    stop: threading.Event,
) -> bytes | None:
    data = bytearray()
    while len(data) < size:
        if stop.is_set():
            return None
        try:
            chunk = conn.recv(size - len(data))
        except socket.timeout:
            continue
        except OSError:
            return None
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


class FakeServer:
    """Простой многопоточный TCP-сервер для проверки протокола."""

    def __init__(self, handler, host: str = "127.0.0.1") -> None:
        self._handler = handler
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._clients: list[socket.socket] = []
        self._threads: list[threading.Thread] = []
        self._connection_index = 0

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, 0))
        self._sock.listen(16)
        self._sock.settimeout(0.05)
        self.port = self._sock.getsockname()[1]

        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        with self._lock:
            clients = list(self._clients)
        for conn in clients:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        self._thread.join(timeout=1.0)
        for thread in list(self._threads):
            thread.join(timeout=1.0)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            with self._lock:
                index = self._connection_index
                self._connection_index += 1
                self._clients.append(conn)

            thread = threading.Thread(
                target=self._run_client,
                args=(conn, index),
                daemon=True,
            )
            with self._lock:
                self._threads.append(thread)
            thread.start()

    def _run_client(self, conn: socket.socket, index: int) -> None:
        conn.settimeout(0.05)
        try:
            self._handler(conn, self._stop, index)
        finally:
            try:
                conn.close()
            except OSError:
                pass


@pytest.fixture
def start_server():
    servers: list[FakeServer] = []

    def start(handler, host: str = "127.0.0.1") -> FakeServer:
        server = FakeServer(handler, host)
        server.start()
        servers.append(server)
        return server

    yield start
    for server in reversed(servers):
        server.close()


def greeting(conn: socket.socket, stop: threading.Event) -> bool:
    key = read_exact(conn, len(main.SECRET_KEY), stop)
    if key != main.SECRET_KEY:
        return False
    conn.sendall(main.GRANTED)
    return True


def test_valid_packet_validation():
    spec = main.SERVER_SPECS[0]
    packet = build_packet(spec, (123456, 21.5, 1000))

    assert main.is_valid_packet(packet, spec.packet_size)
    assert not main.is_valid_packet(packet[:-1], spec.packet_size)

    corrupted = bytearray(packet)
    corrupted[8] ^= 0xFF
    assert not main.is_valid_packet(bytes(corrupted), spec.packet_size)


def test_host_selector_switches_on_failure():
    selector = main.HostSelector(("primary", "fallback"))

    assert selector.candidates() == ("primary", "fallback")
    selector.mark_failure("primary")
    assert selector.candidates() == ("fallback", "primary")
    selector.mark_success("fallback")
    assert selector.candidates() == ("fallback", "primary")


def test_writer_streams_and_deduplicates(tmp_path):
    spec = main.SERVER_SPECS[0]
    stats = main.ServerStats()
    writer = main.MeasurementWriter(spec, stats, str(tmp_path))
    path = tmp_path / spec.csv_filename

    writer.start()
    try:
        assert path.read_text(encoding="utf-8") == (
            "timestamp_us,temperature,pressure\n"
        )

        writer.submit((100, 21.5, 1000))
        writer.submit((100, 21.5, 1000))
        writer.submit((101, 22.25, 1001))

        deadline = time.monotonic() + 1.0
        rows: list[list[str]] = []
        while time.monotonic() < deadline:
            with path.open("r", encoding="utf-8", newline="") as file:
                rows = list(csv.reader(file))
            if len(rows) >= 3:
                break
            time.sleep(0.02)

        assert len(rows) == 3
    finally:
        writer.stop()

    with path.open("r", encoding="utf-8", newline="") as file:
        rows = list(csv.reader(file))

    assert rows == [
        ["timestamp_us", "temperature", "pressure"],
        ["100", "21.5", "1000"],
        ["101", "22.25", "1001"],
    ]
    assert stats.snapshot() == (0, 0, 2)


def test_collects_from_two_servers_with_invalid_and_duplicates(
    tmp_path,
    start_server,
    capsys,
):
    spec1 = replace(main.SERVER_SPECS[0])
    spec2 = replace(main.SERVER_SPECS[1])

    valid1 = build_packet(spec1, (1000, 20.5, 1000))
    valid1_dup = build_packet(spec1, (1000, 20.5, 1000))
    valid1_next = build_packet(spec1, (2000, 21.0, 1001))
    corrupt1 = bytearray(build_packet(spec1, (1500, 99.0, 1002)))
    corrupt1[-1] ^= 0x01
    packets1 = [valid1, valid1_dup, valid1_next, bytes(corrupt1)]

    valid2 = build_packet(spec2, (3000, 1, -2, 3))
    valid2_dup = build_packet(spec2, (3000, 1, -2, 3))
    valid2_next = build_packet(spec2, (4000, 4, 5, -6))
    packets2 = [valid2, valid2_next, valid2_dup]

    def make_handler(packets: list[bytes]):
        def handler(
            conn: socket.socket,
            stop: threading.Event,
            index: int,
        ) -> None:
            try:
                if not greeting(conn, stop):
                    return
                position = 0
                while not stop.is_set():
                    command = read_exact(conn, len(main.GET_COMMAND), stop)
                    if command != main.GET_COMMAND:
                        return
                    conn.sendall(packets[position % len(packets)])
                    position += 1
                    stop.wait(0.002)
            except OSError:
                return

        return handler

    server1 = start_server(make_handler(packets1))
    server2 = start_server(make_handler(packets2))
    spec1 = replace(spec1, port=server1.port)
    spec2 = replace(spec2, port=server2.port)

    exit_code = main.collect(
        0.4,
        output_dir=str(tmp_path),
        hosts=("127.0.0.1",),
        connections_per_server=2,
        specs=(spec1, spec2),
    )
    captured = capsys.readouterr()

    assert exit_code == 0

    with (tmp_path / spec1.csv_filename).open(
        "r",
        encoding="utf-8",
        newline="",
    ) as file:
        rows1 = list(csv.reader(file))
    with (tmp_path / spec2.csv_filename).open(
        "r",
        encoding="utf-8",
        newline="",
    ) as file:
        rows2 = list(csv.reader(file))

    assert rows1[0] == ["timestamp_us", "temperature", "pressure"]
    assert rows2[0] == ["timestamp_us", "x", "y", "z"]
    parsed1 = [
        (int(row[0]), float(row[1]), int(row[2]))
        for row in rows1[1:]
    ]
    parsed2 = [
        (int(row[0]), int(row[1]), int(row[2]), int(row[3]))
        for row in rows2[1:]
    ]
    assert set(parsed1) == {(1000, 20.5, 1000), (2000, 21.0, 1001)}
    assert len(parsed1) == 2
    assert set(parsed2) == {(3000, 1, -2, 3), (4000, 4, 5, -6)}
    assert len(parsed2) == 2

    lines = [line for line in captured.out.splitlines() if line]
    assert len(lines) == 2
    match1 = re.fullmatch(
        r"server1: received=(\d+), valid=(\d+), saved=(\d+)",
        lines[0],
    )
    match2 = re.fullmatch(
        r"server2: received=(\d+), valid=(\d+), saved=(\d+)",
        lines[1],
    )
    assert match1 is not None
    assert match2 is not None

    received1, valid1_count, saved1 = map(int, match1.groups())
    received2, valid2_count, saved2 = map(int, match2.groups())
    assert saved1 == 2
    assert saved2 == 2
    assert received1 > valid1_count
    assert valid1_count > saved1
    assert valid2_count > saved2


def test_reconnects_after_corrupt_packet(tmp_path, start_server, capsys):
    spec = main.SERVER_SPECS[0]
    valid1 = build_packet(spec, (100, 20.5, 1000))
    valid2 = build_packet(spec, (200, 21.5, 1001))
    corrupt = bytearray(build_packet(spec, (150, 99.0, 999)))
    corrupt[-1] ^= 0x01

    def handler(
        conn: socket.socket,
        stop: threading.Event,
        index: int,
    ) -> None:
        try:
            if not greeting(conn, stop):
                return
            while not stop.is_set():
                command = read_exact(conn, len(main.GET_COMMAND), stop)
                if command != main.GET_COMMAND:
                    return
                if index == 0:
                    conn.sendall(valid1)
                    command = read_exact(conn, len(main.GET_COMMAND), stop)
                    if command != main.GET_COMMAND:
                        return
                    conn.sendall(bytes(corrupt))
                    while not stop.is_set():
                        command = read_exact(conn, len(main.GET_COMMAND), stop)
                        if command != main.GET_COMMAND:
                            return
                        conn.sendall(bytes(corrupt))
                else:
                    conn.sendall(valid2)
                    stop.wait(0.002)
        except OSError:
            return

    server = start_server(handler)
    spec = replace(spec, port=server.port)

    exit_code = main.collect(
        0.5,
        output_dir=str(tmp_path),
        hosts=("127.0.0.1",),
        connections_per_server=1,
        specs=(spec,),
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    with (tmp_path / spec.csv_filename).open(
        "r",
        encoding="utf-8",
        newline="",
    ) as file:
        rows = list(csv.reader(file))

    assert set(map(tuple, rows[1:])) == {
        ("100", "20.5", "1000"),
        ("200", "21.5", "1001"),
    }
    assert len(rows) == 3
    assert "saved=2" in captured.out
    match = re.search(
        r"server1: received=(\d+), valid=(\d+), saved=(\d+)",
        captured.out,
    )
    assert match is not None
    received, valid, saved = map(int, match.groups())
    assert saved == 2
    assert valid >= 2
    assert received > valid


def test_reconnects_after_stalled_connection(
    tmp_path,
    start_server,
    capsys,
    monkeypatch,
):
    monkeypatch.setattr(main, "IO_TIMEOUT", 0.1)
    spec = main.SERVER_SPECS[0]
    packet = build_packet(spec, (6000, 23.5, 1005))

    def handler(
        conn: socket.socket,
        stop: threading.Event,
        index: int,
    ) -> None:
        try:
            if not greeting(conn, stop):
                return
            if index == 0:
                stop.wait(2.0)
                return
            while not stop.is_set():
                command = read_exact(conn, len(main.GET_COMMAND), stop)
                if command != main.GET_COMMAND:
                    return
                conn.sendall(packet)
                stop.wait(0.002)
        except OSError:
            return

    server = start_server(handler)
    spec = replace(spec, port=server.port)

    exit_code = main.collect(
        0.6,
        output_dir=str(tmp_path),
        hosts=("127.0.0.1",),
        connections_per_server=1,
        specs=(spec,),
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    with (tmp_path / spec.csv_filename).open(
        "r",
        encoding="utf-8",
        newline="",
    ) as file:
        rows = list(csv.reader(file))

    assert rows == [
        ["timestamp_us", "temperature", "pressure"],
        ["6000", "23.5", "1005"],
    ]
    assert "saved=1" in captured.out


def test_reconnects_after_failed_and_truncated_sessions(
    tmp_path,
    start_server,
    capsys,
):
    spec = main.SERVER_SPECS[1]
    packet = build_packet(spec, (5000, 7, 8, 9))

    def handler(
        conn: socket.socket,
        stop: threading.Event,
        index: int,
    ) -> None:
        try:
            if index == 0:
                return
            if index == 1:
                if not greeting(conn, stop):
                    return
                command = read_exact(conn, len(main.GET_COMMAND), stop)
                if command == main.GET_COMMAND:
                    conn.sendall(packet[:7])
                return

            if not greeting(conn, stop):
                return
            while not stop.is_set():
                command = read_exact(conn, len(main.GET_COMMAND), stop)
                if command != main.GET_COMMAND:
                    return
                conn.sendall(packet)
                stop.wait(0.002)
        except OSError:
            return

    server = start_server(handler)
    spec = replace(spec, port=server.port)

    exit_code = main.collect(
        0.5,
        output_dir=str(tmp_path),
        hosts=("127.0.0.1",),
        connections_per_server=1,
        specs=(spec,),
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    with (tmp_path / spec.csv_filename).open(
        "r",
        encoding="utf-8",
        newline="",
    ) as file:
        rows = list(csv.reader(file))

    assert rows == [
        ["timestamp_us", "x", "y", "z"],
        ["5000", "7", "8", "9"],
    ]
    assert "saved=1" in captured.out


def test_cli_rejects_non_positive_duration(capsys):
    assert main.main(["--duration", "0"]) == 1
    captured = capsys.readouterr()
    assert "должно быть положительным числом" in captured.err

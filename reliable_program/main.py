"""Надёжный сбор измерений с двух сетевых датчиков в CSV-файлы."""

from __future__ import annotations

import argparse
import csv
import math
import os
import queue
import signal
import socket
import struct
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence


PRIMARY_HOST = "95.163.237.76"
FALLBACK_HOST = "84.237.21.36"
DEFAULT_HOSTS = (PRIMARY_HOST, FALLBACK_HOST)

SECRET_KEY = b"isu_pt"
GRANTED = b"granted"
GET_COMMAND = b"get"

DEFAULT_DURATION = 60.0
CONNECTIONS_PER_SERVER = 4

CONNECT_TIMEOUT = 2.0
HANDSHAKE_TIMEOUT = 1.0
IO_TIMEOUT = 1.2
SEND_TIMEOUT = 2.0
POLL_INTERVAL = 0.5
RECV_CHUNK = 4096

RECONNECT_MIN = 0.05
RECONNECT_MAX = 1.0
RECONNECT_AFTER_SESSION = 0.001

HOST_FAILURE_THRESHOLD = 2
HOST_COOLDOWN = 0.25
HOST_COOLDOWN_MAX = 1.0
HOST_ACTIVITY_GRACE = 0.5
FLUSH_INTERVAL = 0.1
SHUTDOWN_GRACE = 3.0

TEMPERATURE_BOUNDS = (-100.0, 200.0)
PRESSURE_BOUNDS = (0, 2000)
ACCELERATION_BOUNDS = (-500, 500)

MIN_OUTLIER_SAMPLES = 20
OUTLIER_Z_THRESHOLD = 6.0
MAD_SCALE = 0.6744897501960817


# ---------------------------------------------------------------------------
# Ошибки обмена
# ---------------------------------------------------------------------------


class StreamError(Exception):
    """Ошибка чтения данных из сетевого потока."""


class ConnectionClosed(StreamError):
    """Соединение закрыто или оборвано."""


class ReadTimeout(StreamError):
    """Данные не поступали дольше допустимого времени."""


class ProtocolError(StreamError):
    """Сервер нарушил протокол обмена."""


class InvalidPacket(StreamError):
    """Пакет не прошёл проверку размера или контрольной суммы."""


class StopCollection(Exception):
    """Сбор завершён по времени или по сигналу остановки."""


# ---------------------------------------------------------------------------
# Описание серверов и пакетов
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ServerSpec:
    """Параметры одного датчика и формат его CSV-файла."""

    name: str
    port: int
    csv_filename: str
    csv_header: tuple[str, ...]
    csv_types: tuple[str, ...]
    value_bounds: tuple[tuple[float, float], ...]
    decoder: struct.Struct
    packet_size: int

    def __post_init__(self) -> None:
        if self.decoder.size + 1 != self.packet_size:
            raise ValueError(f"неверный размер пакета для {self.name}")
        if len(self.csv_types) != len(self.csv_header):
            raise ValueError(f"неверное число типов CSV для {self.name}")
        if len(self.value_bounds) != len(self.csv_header) - 1:
            raise ValueError(f"неверное число границ значений для {self.name}")
        if any(kind not in ("int", "float") for kind in self.csv_types):
            raise ValueError(f"неизвестный тип CSV для {self.name}")
        if any(low > high for low, high in self.value_bounds):
            raise ValueError(f"некорректные границы значений для {self.name}")


SERVER_SPECS = (
    ServerSpec(
        name="server1",
        port=5123,
        csv_filename="temp_pressure.csv",
        csv_header=("timestamp_us", "temperature", "pressure"),
        csv_types=("int", "float", "int"),
        value_bounds=(TEMPERATURE_BOUNDS, PRESSURE_BOUNDS),
        decoder=struct.Struct(">Qfh"),
        packet_size=15,
    ),
    ServerSpec(
        name="server2",
        port=5124,
        csv_filename="accel.csv",
        csv_header=("timestamp_us", "x", "y", "z"),
        csv_types=("int", "int", "int", "int"),
        value_bounds=(
            ACCELERATION_BOUNDS,
            ACCELERATION_BOUNDS,
            ACCELERATION_BOUNDS,
        ),
        decoder=struct.Struct(">Qiii"),
        packet_size=21,
    ),
)


def is_valid_packet(packet: bytes, packet_size: int) -> bool:
    """Проверяет размер пакета и контрольную сумму."""
    return (
        len(packet) == packet_size
        and (sum(packet[:-1]) & 0xFF) == packet[-1]
    )


def measurement_key(values: tuple[object, ...]) -> tuple[object, ...]:
    """Строит ключ дедупликации по метке времени и значениям измерения."""
    return tuple(
        "nan" if isinstance(value, float) and math.isnan(value) else value
        for value in values
    )


def is_valid_measurement(
    spec: ServerSpec,
    values: tuple[object, ...],
) -> bool:
    """Проверяет правдоподобие значений измерения после расшифровки пакета."""
    if len(values) != len(spec.csv_header):
        return False

    timestamp = values[0]
    if (
        isinstance(timestamp, bool)
        or not isinstance(timestamp, int)
        or timestamp <= 0
    ):
        return False

    for value, (low, high) in zip(values[1:], spec.value_bounds):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if isinstance(value, float) and not math.isfinite(value):
            return False
        if value < low or value > high:
            return False

    return True


_CSV_PARSERS: dict[str, type[int] | type[float]] = {
    "int": int,
    "float": float,
}


def _parse_csv_row(
    spec: ServerSpec,
    row: list[str],
) -> tuple[object, ...] | None:
    """Разбирает строку CSV в кортеж значений согласно типам сервера."""
    if len(row) != len(spec.csv_types):
        return None

    try:
        return tuple(
            _CSV_PARSERS[kind](cell)
            for kind, cell in zip(spec.csv_types, row)
        )
    except (KeyError, ValueError):
        return None


def _median_sorted(values: list[float]) -> float:
    """Возвращает медиану уже отсортированного списка чисел."""
    middle = len(values) // 2
    if len(values) % 2 == 1:
        return values[middle]
    return (values[middle - 1] + values[middle]) / 2.0


def _robust_column_bounds(
    column: list[float],
) -> tuple[float, float] | None:
    """Вычисляет устойчивые границы выбросов по медиане и MAD."""
    if len(column) < MIN_OUTLIER_SAMPLES:
        return None

    ordered = sorted(column)
    median = _median_sorted(ordered)
    deviations = sorted(abs(value - median) for value in ordered)
    mad = _median_sorted(deviations)
    if mad <= 0:
        return None

    half_width = OUTLIER_Z_THRESHOLD * mad / MAD_SCALE
    return median - half_width, median + half_width


def clean_measurement_csv(spec: ServerSpec, path: str) -> tuple[int, int]:
    """Удаляет из сохранённого CSV строки с невалидными значениями и выбросами.

    Файл читается в два потоковых прохода: первый собирает значения столбцов
    для расчёта устойчивых границ, второй записывает во временный файл только
    допустимые строки. Замена исходного файла выполняется атомарно через
    os.replace, а при ошибке исходный CSV остаётся нетронутым.

    Возвращает:
        tuple[int, int]: Количество оставленных и удалённых строк данных.
    """
    column_values: list[list[float]] = [
        [] for _ in range(len(spec.value_bounds))
    ]
    total_rows = 0

    with open(path, "r", encoding="utf-8", newline="") as source:
        reader = csv.reader(source)
        try:
            header = next(reader)
        except StopIteration as error:
            raise ValueError(f"пустой CSV-файл '{path}'") from error
        if tuple(header) != spec.csv_header:
            raise ValueError(f"неверный заголовок CSV-файла '{path}'")

        for row in reader:
            total_rows += 1
            values = _parse_csv_row(spec, row)
            if values is None or not is_valid_measurement(spec, values):
                continue
            for index, value in enumerate(values[1:]):
                column_values[index].append(float(value))

    limits = [
        _robust_column_bounds(column)
        for column in column_values
    ]

    directory = os.path.dirname(os.path.abspath(path))
    kept = 0
    temp_path: str | None = None

    try:
        with open(path, "r", encoding="utf-8", newline="") as source:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="",
                dir=directory,
                prefix=os.path.basename(path) + ".",
                suffix=".tmp",
                delete=False,
            ) as temp:
                temp_path = temp.name
                writer = csv.writer(temp, lineterminator="\n")
                writer.writerow(spec.csv_header)
                reader = csv.reader(source)
                next(reader, None)

                for row in reader:
                    values = _parse_csv_row(spec, row)
                    if values is None or not is_valid_measurement(spec, values):
                        continue

                    is_outlier = False
                    for value, bounds in zip(values[1:], limits):
                        if bounds is None:
                            continue
                        low, high = bounds
                        if not (low <= float(value) <= high):
                            is_outlier = True
                            break
                    if is_outlier:
                        continue

                    writer.writerow(row)
                    kept += 1

                temp.flush()
                os.fsync(temp.fileno())

        removed = total_rows - kept
        if removed > 0:
            assert temp_path is not None
            os.replace(temp_path, path)
            temp_path = None
            try:
                dir_fd = os.open(directory, os.O_RDONLY)
            except OSError:
                dir_fd = None
            if dir_fd is not None:
                try:
                    os.fsync(dir_fd)
                except OSError:
                    pass
                finally:
                    os.close(dir_fd)

        return kept, removed
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Статистика и выбор доступного сервера
# ---------------------------------------------------------------------------


@dataclass
class ServerStats:
    """Потокобезопасные счётчики одного сервера."""

    received: int = 0
    valid: int = 0
    saved: int = 0
    _lock: threading.Lock = field(
        default_factory=threading.Lock,
        repr=False,
        compare=False,
    )

    def record_packet(self, valid: bool) -> None:
        with self._lock:
            self.received += 1
            if valid:
                self.valid += 1

    def record_saved(self, count: int = 1) -> None:
        with self._lock:
            self.saved += count

    def set_saved(self, count: int) -> None:
        with self._lock:
            self.saved = count

    def snapshot(self) -> tuple[int, int, int]:
        with self._lock:
            return self.received, self.valid, self.saved


class HostSelector:
    """Выбирает рабочий адрес сервера: основной или резервный."""

    def __init__(self, hosts: Sequence[str]) -> None:
        unique_hosts = tuple(dict.fromkeys(hosts))
        if not unique_hosts:
            raise ValueError("список адресов сервера пуст")
        self._hosts = unique_hosts
        self._active = 0
        self._failure_counts = [0] * len(unique_hosts)
        self._cooldown_until = [0.0] * len(unique_hosts)
        self._last_alive = [float("-inf")] * len(unique_hosts)
        self._lock = threading.Lock()

    def candidates(self, now: float | None = None) -> tuple[str, ...]:
        """Возвращает доступные адреса в порядке предпочтения."""
        current = time.monotonic() if now is None else now
        with self._lock:
            available = [
                index
                for index in range(len(self._hosts))
                if self._cooldown_until[index] <= current
            ]
            if not available:
                return ()
            if self._active in available:
                order = [self._active] + [
                    index for index in available if index != self._active
                ]
            else:
                order = available
            return tuple(self._hosts[index] for index in order)

    def current_host(self, now: float | None = None) -> str | None:
        """Возвращает лучший доступный адрес или None, если все в cooldown."""
        candidates = self.candidates(now)
        return candidates[0] if candidates else None

    def next_available_delay(self, now: float | None = None) -> float:
        """Возвращает время ожидания до освобождения хотя бы одного адреса."""
        current = time.monotonic() if now is None else now
        with self._lock:
            if any(until <= current for until in self._cooldown_until):
                return 0.0
            return max(
                min(self._cooldown_until) - current,
                0.0,
            )

    def mark_success(self, host: str, now: float | None = None) -> None:
        """Закрепляет адрес, на котором удалось установить соединение."""
        current = time.monotonic() if now is None else now
        with self._lock:
            try:
                index = self._hosts.index(host)
            except ValueError:
                return
            self._active = index
            self._failure_counts[index] = 0
            self._cooldown_until[index] = 0.0
            self._last_alive[index] = current

    def mark_alive(self, host: str, now: float | None = None) -> None:
        """Отмечает, что по адресу только что получены корректные данные."""
        current = time.monotonic() if now is None else now
        with self._lock:
            try:
                index = self._hosts.index(host)
            except ValueError:
                return
            self._failure_counts[index] = 0
            self._cooldown_until[index] = 0.0
            self._last_alive[index] = current

    def mark_failure(self, host: str, now: float | None = None) -> bool:
        """Учитывает сбой подключения или рукопожатия выбранного адреса.

        Возвращает True, если адрес был отправлен в cooldown.
        """
        current = time.monotonic() if now is None else now
        with self._lock:
            try:
                index = self._hosts.index(host)
            except ValueError:
                return False
            self._failure_counts[index] += 1
            if len(self._hosts) <= 1:
                return False
            if (
                self._failure_counts[index] < HOST_FAILURE_THRESHOLD
                or current - self._last_alive[index] < HOST_ACTIVITY_GRACE
            ):
                return False
            exponent = min(
                self._failure_counts[index] - HOST_FAILURE_THRESHOLD,
                8,
            )
            cooldown = min(
                HOST_COOLDOWN * (2 ** exponent),
                HOST_COOLDOWN_MAX,
            )
            self._cooldown_until[index] = current + cooldown
            return True


# ---------------------------------------------------------------------------
# Буферизованное чтение из TCP-потока
# ---------------------------------------------------------------------------


class PacketStream:
    """Читает из сокета ровно заданное число байт, сохраняя остаток буфера."""

    def __init__(self, sock: socket.socket, stop_event: threading.Event) -> None:
        self._sock = sock
        self._stop_event = stop_event
        self._buffer = bytearray()

    def read_exact(
        self,
        count: int,
        deadline: float,
        idle_timeout: float,
    ) -> bytes:
        if self._stop_event.is_set() or time.monotonic() >= deadline:
            raise StopCollection

        last_progress = time.monotonic()

        while len(self._buffer) < count:
            if self._stop_event.is_set():
                raise StopCollection

            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                raise StopCollection

            idle_remaining = idle_timeout - (now - last_progress)
            if idle_remaining <= 0:
                raise ReadTimeout(
                    f"данные не поступали более {idle_timeout:.1f} с"
                )

            timeout = min(POLL_INTERVAL, remaining, idle_remaining)
            self._sock.settimeout(timeout)

            try:
                chunk = self._sock.recv(RECV_CHUNK)
            except socket.timeout:
                continue
            except OSError as error:
                raise ConnectionClosed(str(error)) from error

            if not chunk:
                raise ConnectionClosed("соединение закрыто сервером")

            self._buffer.extend(chunk)
            last_progress = time.monotonic()

        data = bytes(self._buffer[:count])
        del self._buffer[:count]
        return data


def _close_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Поток-читатель одного соединения
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionOutcome:
    """Результат одной сессии подключения к серверу."""

    connected: bool = False
    valid_packets: int = 0
    stopped: bool = False
    no_host: bool = False


def _next_reconnect_delay(
    backoff: float,
    outcome: SessionOutcome,
) -> tuple[float, float]:
    """Возвращает задержку до следующей попытки и новое значение backoff."""
    if outcome.valid_packets > 0:
        return RECONNECT_AFTER_SESSION, RECONNECT_MIN
    return backoff, min(backoff * 2, RECONNECT_MAX)


class ConnectionWorker(threading.Thread):
    """Опрашивает сервер по одному TCP-соединению и переподключается при сбоях."""

    def __init__(
        self,
        spec: ServerSpec,
        selector: HostSelector,
        submit: Callable[[tuple[object, ...]], None],
        stats: ServerStats,
        deadline: float,
        stop_event: threading.Event,
        index: int,
    ) -> None:
        super().__init__(name=f"{spec.name}-worker-{index}", daemon=True)
        self._spec = spec
        self._selector = selector
        self._submit = submit
        self._stats = stats
        self._deadline = deadline
        self._stop_event = stop_event

    def _active(self) -> bool:
        return (
            not self._stop_event.is_set()
            and time.monotonic() < self._deadline
        )

    def run(self) -> None:
        backoff = RECONNECT_MIN

        while self._active():
            try:
                outcome = self._run_session()
            except Exception:
                outcome = SessionOutcome(connected=False)

            if not self._active():
                break

            delay, backoff = _next_reconnect_delay(backoff, outcome)
            if outcome.no_host:
                delay = max(
                    delay,
                    self._selector.next_available_delay(),
                )

            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                break
            self._stop_event.wait(min(delay, remaining))

    def _send(self, sock: socket.socket, data: bytes) -> None:
        if not self._active():
            raise StopCollection

        remaining = self._deadline - time.monotonic()
        sock.settimeout(max(0.001, min(SEND_TIMEOUT, remaining)))
        try:
            sock.sendall(data)
        except socket.timeout as error:
            raise ConnectionClosed("таймаут отправки") from error
        except OSError as error:
            raise ConnectionClosed(str(error)) from error

    def _handshake(self, sock: socket.socket, stream: PacketStream) -> None:
        self._send(sock, SECRET_KEY)
        response = stream.read_exact(
            len(GRANTED),
            deadline=self._deadline,
            idle_timeout=HANDSHAKE_TIMEOUT,
        )
        if response != GRANTED:
            raise ProtocolError(f"неожиданный ответ на ключ: {response!r}")

    def _collect(
        self,
        sock: socket.socket,
        stream: PacketStream,
        host: str,
    ) -> int:
        valid_packets = 0
        try:
            while self._active():
                self._send(sock, GET_COMMAND)
                packet = stream.read_exact(
                    self._spec.packet_size,
                    deadline=self._deadline,
                    idle_timeout=IO_TIMEOUT,
                )

                valid = is_valid_packet(packet, self._spec.packet_size)
                self._stats.record_packet(valid)
                if not valid:
                    raise InvalidPacket("пакет повреждён")

                values = self._spec.decoder.unpack(packet[:-1])
                valid_packets += 1
                self._selector.mark_alive(host)
                self._submit(values)
        except StopCollection:
            pass
        except (OSError, StreamError):
            pass
        return valid_packets

    def _run_session(self) -> SessionOutcome:
        if not self._active():
            return SessionOutcome(stopped=True)

        host = self._selector.current_host()
        if host is None:
            return SessionOutcome(no_host=True)

        remaining = self._deadline - time.monotonic()
        sock: socket.socket | None = None

        try:
            sock = socket.create_connection(
                (host, self._spec.port),
                timeout=max(0.001, min(CONNECT_TIMEOUT, remaining)),
            )
            sock.setsockopt(
                socket.IPPROTO_TCP,
                socket.TCP_NODELAY,
                1,
            )
            stream = PacketStream(sock, self._stop_event)
            self._handshake(sock, stream)
        except StopCollection:
            _close_socket(sock)
            return SessionOutcome(stopped=True)
        except (OSError, StreamError):
            _close_socket(sock)
            self._selector.mark_failure(host)
            return SessionOutcome(connected=False)

        self._selector.mark_success(host)

        try:
            valid_packets = self._collect(sock, stream, host)
        finally:
            _close_socket(sock)

        return SessionOutcome(
            connected=True,
            valid_packets=valid_packets,
        )


# ---------------------------------------------------------------------------
# Поток-писатель CSV
# ---------------------------------------------------------------------------


class MeasurementWriter:
    """Пишет уникальные измерения в CSV по мере поступления."""

    def __init__(
        self,
        spec: ServerSpec,
        stats: ServerStats,
        output_dir: str = ".",
    ) -> None:
        self.spec = spec
        self.path = os.path.join(output_dir, spec.csv_filename)
        self.error: BaseException | None = None

        self._stats = stats
        self._queue: queue.Queue[tuple[object, ...] | None] = queue.Queue()
        self._seen: set[tuple[object, ...]] = set()
        self._file: Any | None = None
        self._csv_writer: Any | None = None
        self._thread: threading.Thread | None = None
        self._failed = False

    def submit(self, values: tuple[object, ...]) -> None:
        self._queue.put(values)

    def start(self) -> None:
        file = open(self.path, "w", encoding="utf-8", newline="")
        try:
            csv_writer = csv.writer(file, lineterminator="\n")
            csv_writer.writerow(self.spec.csv_header)
            file.flush()
        except Exception:
            file.close()
            raise

        self._file = file
        self._csv_writer = csv_writer
        self._thread = threading.Thread(
            target=self._run,
            name=f"writer-{self.spec.name}",
            daemon=True,
        )
        try:
            self._thread.start()
        except Exception:
            self._file = None
            self._thread = None
            file.close()
            raise

    def _record_error(self, error: BaseException) -> None:
        if self.error is None:
            self.error = error
        self._failed = True

    def _flush(self) -> None:
        if self._failed or self._file is None:
            return
        try:
            self._file.flush()
        except (OSError, ValueError) as error:
            self._record_error(error)

    def _run(self) -> None:
        last_flush = time.monotonic()

        try:
            while True:
                try:
                    item = self._queue.get(timeout=FLUSH_INTERVAL)
                except queue.Empty:
                    self._flush()
                    last_flush = time.monotonic()
                    continue

                if item is None:
                    break

                if not self._failed:
                    key = measurement_key(item)
                    if key not in self._seen:
                        try:
                            if self._csv_writer is None:
                                raise RuntimeError("CSV-файл не открыт")
                            self._csv_writer.writerow(item)
                        except (OSError, ValueError, csv.Error, RuntimeError) as error:
                            self._record_error(error)
                        else:
                            self._seen.add(key)
                            self._stats.record_saved()

                now = time.monotonic()
                if now - last_flush >= FLUSH_INTERVAL:
                    self._flush()
                    last_flush = now

            if not self._failed:
                self._flush()
            if not self._failed and self._file is not None:
                try:
                    os.fsync(self._file.fileno())
                except (OSError, ValueError) as error:
                    self._record_error(error)
        except Exception as error:
            self._record_error(error)
        finally:
            if self._file is not None:
                try:
                    self._file.flush()
                except (OSError, ValueError):
                    pass
                try:
                    self._file.close()
                except OSError:
                    pass

    def stop(self) -> None:
        """Останавливает писателя, дочитывая очередь и закрывая файл."""
        if self._thread is not None:
            self._queue.put(None)
            self._thread.join()
        if self._file is not None and not self._file.closed:
            try:
                self._file.close()
            except OSError as error:
                self._record_error(error)


# ---------------------------------------------------------------------------
# Управление сбором и CLI
# ---------------------------------------------------------------------------


def _install_signal_handlers(
    stop_event: threading.Event,
) -> dict[int, Callable[[int, object], object] | int | None]:
    if threading.current_thread() is not threading.main_thread():
        return {}

    previous: dict[int, Callable[[int, object], object] | int | None] = {}

    def handle_signal(signum: int, frame: object) -> None:
        stop_event.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, handle_signal)
        except (ValueError, OSError):
            previous.pop(signum, None)

    return previous


def _restore_signal_handlers(
    previous: dict[int, Callable[[int, object], object] | int | None],
) -> None:
    for signum, handler in previous.items():
        try:
            signal.signal(signum, handler)
        except (ValueError, OSError):
            pass


def collect(
    duration: float,
    *,
    stop_event: threading.Event | None = None,
    output_dir: str = ".",
    hosts: Sequence[str] = DEFAULT_HOSTS,
    connections_per_server: int = CONNECTIONS_PER_SERVER,
    specs: Sequence[ServerSpec] = SERVER_SPECS,
) -> int:
    """Собирает данные заданное время, сохраняет CSV и печатает сводку."""
    if stop_event is None:
        stop_event = threading.Event()

    deadline = time.monotonic() + duration
    stats = {spec.name: ServerStats() for spec in specs}
    writers = {
        spec.name: MeasurementWriter(spec, stats[spec.name], output_dir)
        for spec in specs
    }

    try:
        for writer in writers.values():
            writer.start()
    except OSError as error:
        for writer in writers.values():
            writer.stop()
        print(f"Ошибка открытия файла результатов: {error}", file=sys.stderr)
        return 1

    workers: list[ConnectionWorker] = []
    for spec in specs:
        selector = HostSelector(hosts)
        writer = writers[spec.name]
        for index in range(max(1, connections_per_server)):
            worker = ConnectionWorker(
                spec,
                selector,
                writer.submit,
                stats[spec.name],
                deadline,
                stop_event,
                index,
            )
            workers.append(worker)

    for worker in workers:
        worker.start()

    exit_code = 0
    try:
        remaining = deadline - time.monotonic()
        if remaining > 0:
            stop_event.wait(remaining)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()

        join_deadline = time.monotonic() + SHUTDOWN_GRACE
        for worker in workers:
            remaining = join_deadline - time.monotonic()
            if remaining <= 0:
                break
            worker.join(remaining)

        for writer in writers.values():
            writer.stop()

        for writer in writers.values():
            if writer.error is not None:
                print(
                    f"Ошибка записи в файл '{writer.path}': {writer.error}",
                    file=sys.stderr,
                )
                exit_code = 1

        for spec in specs:
            writer = writers[spec.name]
            if writer.error is not None:
                continue
            try:
                kept, _removed = clean_measurement_csv(spec, writer.path)
            except (OSError, ValueError, csv.Error) as error:
                print(
                    f"Ошибка очистки CSV-файла '{writer.path}': {error}",
                    file=sys.stderr,
                )
                exit_code = 1
            else:
                stats[spec.name].set_saved(kept)

    for spec in specs:
        received, valid, saved = stats[spec.name].snapshot()
        print(
            f"{spec.name}: received={received}, valid={valid}, saved={saved}"
        )

    return exit_code


def _positive_duration(value: str) -> float:
    try:
        duration = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("должно быть числом") from error

    if not math.isfinite(duration) or duration <= 0:
        raise argparse.ArgumentTypeError("должно быть положительным числом")
    return duration


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Надёжный сбор показаний с двух сетевых датчиков.",
    )
    parser.add_argument(
        "--duration",
        type=_positive_duration,
        default=DEFAULT_DURATION,
        help="продолжительность сбора в секундах (по умолчанию 60)",
    )

    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return 0 if error.code == 0 else 1

    stop_event = threading.Event()
    previous_handlers = _install_signal_handlers(stop_event)
    try:
        return collect(args.duration, stop_event=stop_event)
    finally:
        _restore_signal_handlers(previous_handlers)


if __name__ == "__main__":
    raise SystemExit(main())

"""Интерпретатор DSL-языка Glow для управления линейкой RGB-светодиодов."""

from __future__ import annotations

import argparse
import math
import os
import select
import sys
import time
from dataclasses import dataclass
from enum import Enum, auto
from typing import Callable, Protocol, TextIO

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - зависит от платформы
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]


MAX_WAIT_MS = 60_000
DEVICE_LED_COUNT = 8
DEFAULT_BAUDRATE = 115200
DEFAULT_TIMEOUT = 2.5
STARTUP_DELAY = 0.2
HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


# ---------------------------------------------------------------------------
# Ошибки и диагностика
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Diagnostic:
    """Одна семантическая ошибка с позицией в исходном тексте."""

    line: int
    message: str
    column: int | None = None

    def format(self) -> str:
        """Возвращает сообщение в требуемом формате."""
        if self.column is None:
            return f"Строка {self.line}: {self.message}"
        return f"Строка {self.line}, столбец {self.column}: {self.message}"


class GlowError(Exception):
    """Базовая ошибка исходного кода или выполнения программы."""

    def __init__(
        self,
        message: str,
        line: int | None = None,
        column: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.line = line
        self.column = column

    def __str__(self) -> str:
        if self.line is None:
            return self.message
        if self.column is None:
            return f"Строка {self.line}: {self.message}"
        return f"Строка {self.line}, столбец {self.column}: {self.message}"


class LexicalError(GlowError):
    """Ошибка лексического анализа."""


class ParseError(GlowError):
    """Синтаксическая ошибка."""


class SemanticError(GlowError):
    """Набор семантических ошибок, найденных за один проход."""

    def __init__(self, diagnostics: list[Diagnostic]) -> None:
        self.diagnostics = tuple(diagnostics)
        super().__init__("\n".join(item.format() for item in diagnostics))


class DeviceError(Exception):
    """Ошибка открытия порта или обмена кадрами с устройством."""


# ---------------------------------------------------------------------------
# Лексер
# ---------------------------------------------------------------------------


class TokenType(Enum):
    """Типы токенов языка Glow."""

    LEDS = auto()
    SET = auto()
    ALL = auto()
    COLOR = auto()
    BRIGHTNESS = auto()
    ON = auto()
    OFF = auto()
    WAIT = auto()
    REPEAT = auto()
    MS = auto()
    S = auto()
    INTEGER = auto()
    COLOR_LITERAL = auto()
    SEMICOLON = auto()
    LBRACE = auto()
    RBRACE = auto()
    PERCENT = auto()
    EOF = auto()


KEYWORDS: dict[str, TokenType] = {
    "leds": TokenType.LEDS,
    "set": TokenType.SET,
    "all": TokenType.ALL,
    "color": TokenType.COLOR,
    "brightness": TokenType.BRIGHTNESS,
    "on": TokenType.ON,
    "off": TokenType.OFF,
    "wait": TokenType.WAIT,
    "repeat": TokenType.REPEAT,
    "ms": TokenType.MS,
    "s": TokenType.S,
}

PUNCTUATION: dict[str, TokenType] = {
    ";": TokenType.SEMICOLON,
    "{": TokenType.LBRACE,
    "}": TokenType.RBRACE,
    "%": TokenType.PERCENT,
}


@dataclass(frozen=True)
class Token:
    """Лексема с координатами начала в исходном файле."""

    type: TokenType
    value: str
    line: int
    column: int

    def __str__(self) -> str:
        return f"({self.type.name}, {self.value}, {self.line}:{self.column})"


def _is_word_start(char: str) -> bool:
    return ("a" <= char <= "z") or ("A" <= char <= "Z") or char == "_"


def _is_word_part(char: str) -> bool:
    return _is_word_start(char) or ("0" <= char <= "9")


def tokenize_text(source: str) -> list[Token]:
    """Разбивает исходный текст на токены и добавляет завершающий EOF."""
    tokens: list[Token] = []
    index = 0
    line = 1
    column = 1
    length = len(source)

    while index < length:
        char = source[index]

        if char in " \t\r\f\v":
            index += 1
            column += 1
            continue

        if char == "\n":
            index += 1
            line += 1
            column = 1
            continue

        if char == "/" and index + 1 < length and source[index + 1] == "/":
            index += 2
            column += 2
            while index < length and source[index] not in "\r\n":
                index += 1
                column += 1
            continue

        if char in PUNCTUATION:
            tokens.append(Token(PUNCTUATION[char], char, line, column))
            index += 1
            column += 1
            continue

        if char == "#":
            start_line, start_column = line, column
            index += 1
            column += 1
            digits_start = index

            while index < length and source[index] in HEX_DIGITS:
                index += 1
                column += 1

            digits = source[digits_start:index]
            has_extra_word_part = index < length and _is_word_part(source[index])
            if len(digits) != 6 or has_extra_word_part:
                raise LexicalError(
                    "некорректный цветовой литерал: после '#' должно быть "
                    "ровно 6 шестнадцатеричных цифр",
                    start_line,
                    start_column,
                )

            tokens.append(Token(TokenType.COLOR_LITERAL, f"#{digits}", start_line, start_column))
            continue

        if "0" <= char <= "9":
            start = index
            start_column = column
            while index < length and "0" <= source[index] <= "9":
                index += 1
                column += 1
            tokens.append(Token(TokenType.INTEGER, source[start:index], line, start_column))
            continue

        if _is_word_start(char):
            start = index
            start_column = column
            while index < length and _is_word_part(source[index]):
                index += 1
                column += 1
            word = source[start:index]
            token_type = KEYWORDS.get(word)
            if token_type is None:
                if word.lower() in KEYWORDS:
                    raise LexicalError(
                        f"неизвестное слово '{word}': ключевые слова записываются "
                        "строчными буквами",
                        line,
                        start_column,
                    )
                raise LexicalError(f"неизвестное слово '{word}'", line, start_column)
            tokens.append(Token(token_type, word, line, start_column))
            continue

        raise LexicalError(f"недопустимый символ '{char}'", line, column)

    tokens.append(Token(TokenType.EOF, "", line, column))
    return tokens


# ---------------------------------------------------------------------------
# AST и парсер
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    """Цель команды: all (index=None) или конкретный светодиод."""

    index: int | None
    line: int
    column: int


@dataclass(frozen=True)
class SetColor:
    target: Target
    color: tuple[int, int, int]
    line: int
    column: int


@dataclass(frozen=True)
class SetBrightness:
    target: Target
    brightness: int
    line: int
    column: int


@dataclass(frozen=True)
class TurnOn:
    target: Target
    line: int
    column: int


@dataclass(frozen=True)
class TurnOff:
    target: Target
    line: int
    column: int


@dataclass(frozen=True)
class Wait:
    amount: int
    unit: str
    duration_ms: int
    line: int
    column: int


@dataclass(frozen=True)
class Repeat:
    count: int
    body: tuple[Statement, ...]
    line: int
    column: int


Statement = SetColor | SetBrightness | TurnOn | TurnOff | Wait | Repeat


@dataclass(frozen=True)
class Program:
    led_count: int
    led_count_line: int
    led_count_column: int
    statements: tuple[Statement, ...]


def _format_token(token: Token) -> str:
    if token.type is TokenType.EOF:
        return "конец файла"
    return f"'{token.value}'"


class Parser:
    """Рекурсивный спуск по грамматике Glow."""

    def __init__(self, tokens: list[Token]) -> None:
        self._tokens = tokens
        self._position = 0

    def _peek(self) -> Token:
        return self._tokens[self._position]

    def _advance(self) -> Token:
        token = self._tokens[self._position]
        self._position += 1
        return token

    def _check(self, token_type: TokenType) -> bool:
        return self._peek().type is token_type

    def _expect(self, token_type: TokenType, description: str) -> Token:
        token = self._peek()
        if token.type is not token_type:
            raise ParseError(
                f"ожидалось {description}, получено {_format_token(token)}",
                token.line,
                token.column,
            )
        return self._advance()

    def parse_program(self) -> Program:
        """Разбирает программу целиком, начиная с объявления leds."""
        if not self._check(TokenType.LEDS):
            token = self._peek()
            raise ParseError(
                "программа должна начинаться с 'leds'",
                token.line,
                token.column,
            )
        self._advance()

        count_token = self._expect(TokenType.INTEGER, "целое число светодиодов")
        self._expect(TokenType.SEMICOLON, "';'")

        statements: list[Statement] = []
        while not self._check(TokenType.EOF):
            statements.append(self._parse_statement())

        return Program(
            led_count=int(count_token.value),
            led_count_line=count_token.line,
            led_count_column=count_token.column,
            statements=tuple(statements),
        )

    def _parse_statement(self) -> Statement:
        token = self._peek()

        if token.type is TokenType.SET:
            return self._parse_set()
        if token.type is TokenType.ON:
            return self._parse_turn(on=True)
        if token.type is TokenType.OFF:
            return self._parse_turn(on=False)
        if token.type is TokenType.WAIT:
            return self._parse_wait()
        if token.type is TokenType.REPEAT:
            return self._parse_repeat()
        if token.type is TokenType.LEDS:
            raise ParseError(
                "'leds' может быть объявлена только в начале программы",
                token.line,
                token.column,
            )

        raise ParseError(f"неожиданный токен {_format_token(token)}", token.line, token.column)

    def _parse_target(self) -> Target:
        token = self._peek()
        if token.type is TokenType.ALL:
            self._advance()
            return Target(None, token.line, token.column)
        if token.type is TokenType.INTEGER:
            self._advance()
            return Target(int(token.value), token.line, token.column)
        raise ParseError(
            f"ожидалось 'all' или индекс светодиода, получено {_format_token(token)}",
            token.line,
            token.column,
        )

    def _parse_set(self) -> Statement:
        start = self._advance()
        target = self._parse_target()
        property_token = self._peek()

        if property_token.type is TokenType.COLOR:
            self._advance()
            color_token = self._expect(TokenType.COLOR_LITERAL, "цветовой литерал #RRGGBB")
            self._expect(TokenType.SEMICOLON, "';'")
            digits = color_token.value[1:]
            color = (
                int(digits[0:2], 16),
                int(digits[2:4], 16),
                int(digits[4:6], 16),
            )
            return SetColor(target, color, start.line, start.column)

        if property_token.type is TokenType.BRIGHTNESS:
            self._advance()
            value_token = self._expect(TokenType.INTEGER, "целое число яркости")
            self._expect(TokenType.PERCENT, "'%'")
            self._expect(TokenType.SEMICOLON, "';'")
            return SetBrightness(
                target,
                int(value_token.value),
                start.line,
                start.column,
            )

        raise ParseError(
            "после цели команды 'set' ожидалось 'color' или 'brightness', "
            f"получено {_format_token(property_token)}",
            property_token.line,
            property_token.column,
        )

    def _parse_turn(self, *, on: bool) -> Statement:
        start = self._advance()
        target = self._parse_target()
        self._expect(TokenType.SEMICOLON, "';'")
        if on:
            return TurnOn(target, start.line, start.column)
        return TurnOff(target, start.line, start.column)

    def _parse_wait(self) -> Wait:
        start = self._advance()
        amount_token = self._expect(TokenType.INTEGER, "целое число длительности")
        unit_token = self._peek()
        if unit_token.type is TokenType.MS:
            self._advance()
            unit = "ms"
            multiplier = 1
        elif unit_token.type is TokenType.S:
            self._advance()
            unit = "s"
            multiplier = 1000
        else:
            raise ParseError(
                f"ожидалось 'ms' или 's', получено {_format_token(unit_token)}",
                unit_token.line,
                unit_token.column,
            )
        self._expect(TokenType.SEMICOLON, "';'")
        amount = int(amount_token.value)
        return Wait(amount, unit, amount * multiplier, start.line, start.column)

    def _parse_repeat(self) -> Repeat:
        start = self._advance()
        count_token = self._expect(TokenType.INTEGER, "целое число повторений")
        brace_token = self._expect(TokenType.LBRACE, "'{'")

        body: list[Statement] = []
        while not self._check(TokenType.RBRACE):
            if self._check(TokenType.EOF):
                raise ParseError(
                    "незакрытый блок repeat: отсутствует '}'",
                    brace_token.line,
                    brace_token.column,
                )
            body.append(self._parse_statement())
        self._advance()

        return Repeat(int(count_token.value), tuple(body), start.line, start.column)


# ---------------------------------------------------------------------------
# Семантическая проверка
# ---------------------------------------------------------------------------


def validate_program(program: Program) -> None:
    """Проверяет программу целиком до исполнения, включая тело repeat 0."""
    diagnostics: list[Diagnostic] = []

    if program.led_count <= 0:
        diagnostics.append(
            Diagnostic(
                program.led_count_line,
                "количество светодиодов должно быть положительным",
            )
        )

    def check_statements(statements: tuple[Statement, ...]) -> None:
        for statement in statements:
            if isinstance(statement, SetColor):
                check_target(statement.target)
            elif isinstance(statement, SetBrightness):
                check_target(statement.target)
                if not 0 <= statement.brightness <= 100:
                    diagnostics.append(
                        Diagnostic(
                            statement.line,
                            f"яркость {statement.brightness}% вне диапазона 0-100%",
                        )
                    )
            elif isinstance(statement, (TurnOn, TurnOff)):
                check_target(statement.target)
            elif isinstance(statement, Wait):
                if statement.duration_ms > MAX_WAIT_MS:
                    diagnostics.append(
                        Diagnostic(
                            statement.line,
                            f"длительность {statement.duration_ms} мс превышает "
                            f"предел {MAX_WAIT_MS} мс",
                        )
                    )
            else:
                check_statements(statement.body)

    def check_target(target: Target) -> None:
        if target.index is None or program.led_count <= 0:
            return
        if not 0 <= target.index < program.led_count:
            diagnostics.append(
                Diagnostic(
                    target.line,
                    f"индекс светодиода {target.index} вне диапазона "
                    f"0..{program.led_count - 1}",
                )
            )

    check_statements(program.statements)
    if diagnostics:
        raise SemanticError(diagnostics)


# ---------------------------------------------------------------------------
# Исполнение программы
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LedState:
    """Полное состояние одного светодиода."""

    enabled: bool = False
    color: tuple[int, int, int] = (0, 0, 0)
    brightness: int = 100


StateChangeCallback = Callable[
    [Statement, int, tuple[LedState, ...], tuple[int, ...]],
    None,
]
WaitCallback = Callable[[int], None]


class Interpreter:
    """Общий обход AST для симуляции и реального устройства."""

    def __init__(
        self,
        program: Program,
        *,
        on_change: StateChangeCallback,
        on_wait: WaitCallback | None = None,
    ) -> None:
        self.program = program
        self.states: list[LedState] = [LedState() for _ in range(program.led_count)]
        self.time_ms = 0
        self._on_change = on_change
        self._on_wait = on_wait

    def _target_indices(self, target: Target) -> tuple[int, ...]:
        if target.index is None:
            return tuple(range(len(self.states)))
        return (target.index,)

    def run(self) -> int:
        """Исполняет программу и возвращает итоговое виртуальное время."""
        self._execute(self.program.statements)
        return self.time_ms

    def _execute(self, statements: tuple[Statement, ...]) -> None:
        for statement in statements:
            if isinstance(statement, SetColor):
                indices = self._target_indices(statement.target)
                for index in indices:
                    current = self.states[index]
                    self.states[index] = LedState(
                        current.enabled,
                        statement.color,
                        current.brightness,
                    )
                self._on_change(statement, self.time_ms, tuple(self.states), indices)
            elif isinstance(statement, SetBrightness):
                indices = self._target_indices(statement.target)
                for index in indices:
                    current = self.states[index]
                    self.states[index] = LedState(
                        current.enabled,
                        current.color,
                        statement.brightness,
                    )
                self._on_change(statement, self.time_ms, tuple(self.states), indices)
            elif isinstance(statement, TurnOn):
                indices = self._target_indices(statement.target)
                for index in indices:
                    current = self.states[index]
                    self.states[index] = LedState(True, current.color, current.brightness)
                self._on_change(statement, self.time_ms, tuple(self.states), indices)
            elif isinstance(statement, TurnOff):
                indices = self._target_indices(statement.target)
                for index in indices:
                    current = self.states[index]
                    self.states[index] = LedState(False, current.color, current.brightness)
                self._on_change(statement, self.time_ms, tuple(self.states), indices)
            elif isinstance(statement, Wait):
                if self._on_wait is not None:
                    self._on_wait(statement.duration_ms)
                self.time_ms += statement.duration_ms
            else:
                for _ in range(statement.count):
                    self._execute(statement.body)


@dataclass(frozen=True)
class SimulationResult:
    """Результат исполнения в режиме симуляции."""

    trace: list[str]
    elapsed_ms: int
    states: tuple[LedState, ...]


def format_state_line(time_ms: int, index: int, led: LedState) -> str:
    """Форматирует строку трассы для одного светодиода."""
    status = "on" if led.enabled else "off"
    red, green, blue = led.color
    return (
        f"{time_ms}ms: LED {index} {status}, color "
        f"#{red:02X}{green:02X}{blue:02X}, brightness {led.brightness}%"
    )


def simulate(program: Program) -> SimulationResult:
    """Исполняет проверенную программу без реальных задержек."""
    trace: list[str] = []

    def on_change(
        _statement: Statement,
        time_ms: int,
        states: tuple[LedState, ...],
        indices: tuple[int, ...],
    ) -> None:
        for index in indices:
            trace.append(format_state_line(time_ms, index, states[index]))

    interpreter = Interpreter(program, on_change=on_change)
    for index, led in enumerate(interpreter.states):
        trace.append(format_state_line(0, index, led))
    elapsed_ms = interpreter.run()
    return SimulationResult(trace, elapsed_ms, tuple(interpreter.states))


def effective_component(component: int, brightness: int) -> int:
    """Округляет компоненту цвета с учётом яркости вверх."""
    return (component * brightness + 99) // 100


def effective_color(led: LedState) -> tuple[int, int, int]:
    """Возвращает итоговый цвет светодиода для отправки на устройство."""
    if not led.enabled:
        return (0, 0, 0)
    red, green, blue = led.color
    return (
        effective_component(red, led.brightness),
        effective_component(green, led.brightness),
        effective_component(blue, led.brightness),
    )


def render_frame(states: tuple[LedState, ...] | list[LedState]) -> str:
    """Формирует тело кадра из 49 символов без завершающего перевода строки."""
    if len(states) > DEVICE_LED_COUNT:
        raise ValueError("протокол устройства поддерживает не более 8 светодиодов")

    colors: list[str] = []
    for index in range(DEVICE_LED_COUNT):
        if index < len(states):
            red, green, blue = effective_color(states[index])
        else:
            red, green, blue = 0, 0, 0
        colors.append(f"{red:02X}{green:02X}{blue:02X}")
    return "F" + "".join(colors)


def ensure_device_led_count(program: Program) -> None:
    """Проверяет, что объявленное количество помещается в кадр устройства."""
    if program.led_count > DEVICE_LED_COUNT:
        raise GlowError(
            f"режим устройства поддерживает не более {DEVICE_LED_COUNT} "
            f"светодиодов (объявлено {program.led_count})",
            program.led_count_line,
            program.led_count_column,
        )


# ---------------------------------------------------------------------------
# Обмен с реальным устройством
# ---------------------------------------------------------------------------


class FrameTransport(Protocol):
    """Интерфейс транспорта для отправки кадра и получения ответа."""

    def send_frame(self, frame: str) -> None:
        """Отправляет тело кадра и ожидает OK."""


class SerialFrameTransport:
    """Последовательный порт на стандартных termios/tty/select."""

    def __init__(
        self,
        port: str,
        *,
        baudrate: int = DEFAULT_BAUDRATE,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        if termios is None or tty is None:
            raise DeviceError("режим устройства поддерживается только в POSIX-системах")
        if not math.isfinite(timeout) or timeout <= 0:
            raise DeviceError("таймаут ответа устройства должен быть положительным числом")

        speed = getattr(termios, f"B{baudrate}", None)
        if speed is None:
            raise DeviceError(f"неподдерживаемая скорость порта: {baudrate}")

        self._port = port
        self._timeout = timeout
        self._fd: int | None = None
        self._original_attrs: list | None = None
        self._buffer = bytearray()
        self._synchronized = False

        try:
            fd = os.open(port, os.O_RDWR | os.O_NOCTTY)
        except OSError as error:
            detail = error.strerror or str(error)
            raise DeviceError(f"не удалось открыть порт '{port}': {detail}") from error

        try:
            original_attrs = termios.tcgetattr(fd)
            tty.setraw(fd)
            attrs = termios.tcgetattr(fd)
            attrs[2] |= termios.CLOCAL | termios.CREAD
            attrs[2] &= ~getattr(termios, "CRTSCTS", 0)
            attrs[0] &= ~(termios.IXON | termios.IXOFF)
            attrs[4] = speed
            attrs[5] = speed
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
        except (OSError, termios.error) as error:
            os.close(fd)
            detail = getattr(error, "strerror", None) or str(error)
            raise DeviceError(f"не удалось настроить порт '{port}': {detail}") from error

        self._fd = fd
        self._original_attrs = original_attrs

    def __enter__(self) -> SerialFrameTransport:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Восстанавливает настройки порта и закрывает дескриптор."""
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            termios.tcsetattr(fd, termios.TCSANOW, self._original_attrs)
        except (OSError, termios.error):
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def _read_byte(self, deadline: float) -> bytes | None:
        fd = self._fd
        if fd is None:
            raise DeviceError("порт устройства закрыт")

        if self._buffer:
            byte = bytes(self._buffer[:1])
            del self._buffer[:1]
            return byte

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None

        try:
            ready, _, _ = select.select([fd], [], [], remaining)
        except (OSError, ValueError) as error:
            detail = getattr(error, "strerror", None) or str(error)
            raise DeviceError(f"ошибка чтения из устройства: {detail}") from error

        if not ready:
            return None

        try:
            chunk = os.read(fd, 1)
        except OSError as error:
            detail = error.strerror or str(error)
            raise DeviceError(f"ошибка чтения из устройства: {detail}") from error

        if not chunk:
            raise DeviceError("устройство закрыло соединение")
        return chunk

    def _consume_ready_tail(self) -> None:
        deadline = time.monotonic() + 0.05
        while True:
            byte = self._read_byte(deadline)
            if byte is None:
                return
            if byte in (b"\r", b"\n"):
                continue
            self._buffer[0:0] = byte
            return

    def _synchronize(self) -> None:
        fd = self._fd
        if fd is None:
            raise DeviceError("порт устройства закрыт")

        deadline = time.monotonic() + self._timeout
        marker = b"READY"
        matched = 0

        while True:
            byte = self._read_byte(deadline)
            if byte is None:
                try:
                    termios.tcflush(fd, termios.TCIFLUSH)
                except (OSError, termios.error):
                    pass
                self._synchronized = True
                return

            if byte == marker[matched : matched + 1]:
                matched += 1
                if matched == len(marker):
                    self._consume_ready_tail()
                    self._synchronized = True
                    return
            elif byte == b"R":
                matched = 1
            else:
                matched = 0

    def _read_line(self) -> str:
        deadline = time.monotonic() + self._timeout
        data = bytearray()

        while True:
            chunk = self._read_byte(deadline)
            if chunk is None:
                raise DeviceError(
                    f"устройство не ответило за {self._timeout:g} с"
                )
            data.extend(chunk)
            if chunk == b"\n":
                break

        return data.decode("utf-8", errors="replace").strip()

    def send_frame(self, frame: str) -> None:
        """Отправляет кадр, пропускает приветствие READY и ждёт OK/ERR."""
        if self._fd is None:
            raise DeviceError("порт устройства закрыт")

        if not self._synchronized:
            time.sleep(STARTUP_DELAY)
            self._synchronize()

        payload = (frame + "\n").encode("ascii")
        view = memoryview(payload)
        while view:
            try:
                written = os.write(self._fd, view)
            except OSError as error:
                detail = error.strerror or str(error)
                raise DeviceError(f"ошибка записи в устройство: {detail}") from error
            if written <= 0:
                raise DeviceError("не удалось записать кадр в устройство")
            view = view[written:]

        while True:
            response = self._read_line()
            if response == "READY":
                continue
            if response == "OK":
                return
            if response == "ERR":
                raise DeviceError("устройство отклонило кадр (ERR)")
            raise DeviceError(f"неожиданный ответ устройства: {response!r}")


def execute_device(
    program: Program,
    transport: FrameTransport,
    *,
    sleep_func: Callable[[float], None] = time.sleep,
) -> int:
    """Исполняет программу на устройстве с реальными задержками."""
    ensure_device_led_count(program)

    def send_states(states: tuple[LedState, ...], line: int, column: int) -> None:
        frame = render_frame(states)
        try:
            transport.send_frame(frame)
        except DeviceError as error:
            raise GlowError(
                f"ошибка устройства: {error}",
                line,
                column,
            ) from error

    def on_change(
        statement: Statement,
        _time_ms: int,
        states: tuple[LedState, ...],
        _indices: tuple[int, ...],
    ) -> None:
        send_states(states, statement.line, statement.column)

    def on_wait(duration_ms: int) -> None:
        sleep_func(duration_ms / 1000)

    interpreter = Interpreter(program, on_change=on_change, on_wait=on_wait)
    send_states(
        tuple(interpreter.states),
        program.led_count_line,
        program.led_count_column,
    )
    return interpreter.run()


# ---------------------------------------------------------------------------
# Командная строка
# ---------------------------------------------------------------------------


def _read_source(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as stream:
            return stream.read()
    except FileNotFoundError as error:
        raise GlowError(f"Ошибка: файл '{path}' не найден.") from error
    except IsADirectoryError as error:
        raise GlowError(
            f"Ошибка: путь '{path}' является директорией, а не файлом."
        ) from error
    except PermissionError as error:
        raise GlowError(f"Ошибка: нет прав на чтение файла '{path}'.") from error
    except UnicodeDecodeError as error:
        raise GlowError(
            f"Ошибка: файл '{path}' не является корректным UTF-8 текстом."
        ) from error
    except OSError as error:
        raise GlowError(f"Ошибка при чтении файла '{path}': {error}") from error


def prepare_program(source: str) -> Program:
    """Выполняет лексический, синтаксический и семантический анализ."""
    tokens = tokenize_text(source)
    program = Parser(tokens).parse_program()
    validate_program(program)
    return program


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Интерпретатор DSL Glow для управления RGB-светодиодами."
    )
    parser.add_argument("program", help="путь к файлу с исходным кодом программы")
    parser.add_argument(
        "--device",
        "--port",
        dest="device",
        metavar="PORT",
        help="последовательный порт устройства (без флага — режим симуляции)",
    )
    parser.add_argument(
        "--baud",
        type=int,
        default=DEFAULT_BAUDRATE,
        help=f"скорость порта устройства (по умолчанию {DEFAULT_BAUDRATE})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"таймаут ответа устройства в секундах (по умолчанию {DEFAULT_TIMEOUT:g})",
    )
    return parser


def main(argv: list[str] | None = None, *, stdout: TextIO | None = None) -> int:
    """Точка входа CLI; возвращает код завершения."""
    output = stdout if stdout is not None else sys.stdout
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        source = _read_source(args.program)
        program = prepare_program(source)

        if args.device is None:
            result = simulate(program)
            for trace_line in result.trace:
                print(trace_line, file=output)
            print(f"Время завершения программы: {result.elapsed_ms} ms", file=output)
            return 0

        ensure_device_led_count(program)
        with SerialFrameTransport(
            args.device,
            baudrate=args.baud,
            timeout=args.timeout,
        ) as transport:
            execute_device(program, transport)
        return 0
    except GlowError as error:
        print(str(error), file=sys.stderr)
        return 1
    except DeviceError as error:
        print(f"Ошибка устройства: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

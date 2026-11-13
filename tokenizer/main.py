"""Лексический анализатор (токенизатор)."""

import argparse
import os
import sys
from dataclasses import dataclass
from typing import List


# Допустимые типы токенов
class TokenType:
    IDENT = "IDENT"
    KEYWORD = "KEYWORD"
    INT = "INT"
    FLOAT = "FLOAT"
    STRING = "STRING"
    OP = "OP"
    SEP = "SEP"


KEYWORDS = {"if", "else", "while", "return", "for", "def"}
SEPARATORS = {"(", ")", "{", "}", ",", ";"}
# Двухсимвольные операторы проверяются раньше односимвольных
OPERATORS = {"==", "<=", ">=", "+", "-", "*", "/", "=", "<", ">"}


@dataclass
class Token:
    type: str
    value: str
    line: int
    column: int

    def __str__(self) -> str:
        return f"({self.type}, {self.value}, {self.line}:{self.column})"


class LexicalError(Exception):
    """Исключение при обнаружении недопустимого символа или некорректной лексемы."""

    def __init__(self, filename: str, line: int, column: int, message: str) -> None:
        super().__init__(message)
        self.filename = filename
        self.line = line
        self.column = column
        self.message = message

    def __str__(self) -> str:
        return f"{self.filename}:{self.line}:{self.column}: lexical: {self.message}"


class Tokenizer:
    def __init__(self, source: str, filename: str = "<stdin>") -> None:
        self.source = source
        self.filename = filename
        self.pos = 0
        self.length = len(source)
        self.line = 1
        self.column = 1

    def _peek(self, offset: int = 0) -> str:
        idx = self.pos + offset
        if idx < self.length:
            return self.source[idx]
        return ""

    def _advance(self) -> str:
        ch = self.source[self.pos]
        self.pos += 1
        if ch == "\n":
            self.line += 1
            self.column = 1
        else:
            self.column += 1
        return ch

    def _skip_whitespace_and_comments(self) -> None:
        while self.pos < self.length:
            ch = self.source[self.pos]
            if ch in " \t\r\n":
                self._advance()
            elif ch == "#":
                # Пропускаем комментарий до конца текущей строки
                while self.pos < self.length and self.source[self.pos] != "\n":
                    self._advance()
            else:
                break

    def _tokenize_number(self) -> Token:
        start_line = self.line
        start_col = self.column
        chars: List[str] = []

        while self.pos < self.length and self.source[self.pos].isdigit():
            chars.append(self._advance())

        is_float = False
        # Проверяем, является ли число вещественным (наличие точки и следующей за ней цифры)
        if self._peek() == "." and self._peek(1).isdigit():
            is_float = True
            chars.append(self._advance())  # Добавляем точку
            while self.pos < self.length and self.source[self.pos].isdigit():
                chars.append(self._advance())

        token_type = TokenType.FLOAT if is_float else TokenType.INT
        return Token(token_type, "".join(chars), start_line, start_col)

    def _tokenize_string(self) -> Token:
        start_line = self.line
        start_col = self.column
        self._advance()  # Пропускаем открывающую двойную кавычку

        chars: List[str] = []
        closed = False

        while self.pos < self.length:
            ch = self._peek()
            if ch == "\n":
                # Перенос строки внутри строкового литерала не допускается
                raise LexicalError(self.filename, self.line, self.column, "unclosed string literal")
            if ch == '"':
                self._advance()  # Пропускаем закрывающую кавычку
                closed = True
                break
            if ch == "\\":
                # Обработка экранированных символов
                self._advance()
                if self.pos >= self.length:
                    break
                escaped = self._advance()
                chars.append(f"\\{escaped}")
            else:
                chars.append(self._advance())

        if not closed:
            raise LexicalError(self.filename, start_line, start_col, "unclosed string literal")

        return Token(TokenType.STRING, f'\"{"".join(chars)}\"', start_line, start_col)

    def _tokenize_identifier_or_keyword(self) -> Token:
        start_line = self.line
        start_col = self.column
        chars: List[str] = []

        while self.pos < self.length:
            ch = self.source[self.pos]
            if ch.isalnum() or ch == "_":
                chars.append(self._advance())
            else:
                break

        val = "".join(chars)
        token_type = TokenType.KEYWORD if val in KEYWORDS else TokenType.IDENT
        return Token(token_type, val, start_line, start_col)

    def tokenize(self) -> List[Token]:
        tokens: List[Token] = []

        while True:
            self._skip_whitespace_and_comments()
            if self.pos >= self.length:
                break

            start_line = self.line
            start_col = self.column

            # Двухсимвольные операторы (проверяем только если есть следующий символ)
            two_char = self._peek() + self._peek(1)
            if len(two_char) == 2 and two_char in OPERATORS:
                self._advance()
                self._advance()
                tokens.append(Token(TokenType.OP, two_char, start_line, start_col))
                continue

            ch = self._peek()

            # Односимвольные операторы
            if ch in OPERATORS:
                self._advance()
                tokens.append(Token(TokenType.OP, ch, start_line, start_col))
                continue

            # Разделители
            if ch in SEPARATORS:
                self._advance()
                tokens.append(Token(TokenType.SEP, ch, start_line, start_col))
                continue

            # Числовые литералы
            if ch.isdigit():
                tokens.append(self._tokenize_number())
                continue

            # Строковые литералы
            if ch == '"':
                tokens.append(self._tokenize_string())
                continue

            # Идентификаторы и ключевые слова
            if ch.isalpha() or ch == "_":
                tokens.append(self._tokenize_identifier_or_keyword())
                continue

            # Недопустимый символ
            self._advance()
            raise LexicalError(
                self.filename,
                start_line,
                start_col,
                f"unexpected character '{ch}'",
            )

        return tokens


def tokenize_text(source: str, filename: str = "<stdin>") -> List[Token]:
    tokenizer = Tokenizer(source, filename)
    return tokenizer.tokenize()


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Лексический анализатор (токенизатор) исходного кода.",
    )
    parser.add_argument(
        "file",
        help="Путь к файлу с исходным кодом для анализа.",
    )
    args = parser.parse_args(argv)

    if not os.path.exists(args.file):
        print(f"Ошибка: файл '{args.file}' не найден.", file=sys.stderr)
        return 1

    if os.path.isdir(args.file):
        print(f"Ошибка: путь '{args.file}' является директорией, а не файлом.", file=sys.stderr)
        return 1

    try:
        with open(args.file, "r", encoding="utf-8") as f:
            content = f.read()
    except PermissionError:
        print(f"Ошибка: нет прав на чтение файла '{args.file}'.", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        print(f"Ошибка: файл '{args.file}' не является корректным UTF-8 текстом.", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Ошибка при чтении файла '{args.file}': {error}", file=sys.stderr)
        return 1

    try:
        tokens = tokenize_text(content, filename=args.file)
        for token in tokens:
            print(token)
    except LexicalError as error:
        print(error, file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

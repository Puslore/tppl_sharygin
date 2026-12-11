import argparse
import json
import os
import sys
from dataclasses import dataclass
# защита


Number = int | float


class TokenType:
    """Допустимые типы токенов."""

    BEGIN = "BEGIN"
    END = "END"
    PRINT = "PRINT"
    ID = "ID"
    NUMBER = "NUMBER"
    OPERATOR = "OPERATOR"
    ASSIGN = "ASSIGN"
    SEMI = "SEMI"
    LPAREN = "LPAREN"
    RPAREN = "RPAREN"
    DOT = "DOT"
    EOF = "EOF"


KEYWORDS = {
    "BEGIN": TokenType.BEGIN,
    "END": TokenType.END,
    "MOD": TokenType.OPERATOR,
    "PRINT": TokenType.PRINT
}

OPERATORS = {"+", "-", "*", "/", "mod"}
SINGLE_CHAR_TOKENS = {
    ";": TokenType.SEMI,
    "(": TokenType.LPAREN,
    ")": TokenType.RPAREN,
    ".": TokenType.DOT,
}
EXPECTED_TOKENS = {
    TokenType.BEGIN: "'BEGIN'",
    TokenType.END: "'END'",
    TokenType.ASSIGN: "':='",
    TokenType.SEMI: "';'",
    TokenType.LPAREN: "'('",
    TokenType.RPAREN: "')'",
    TokenType.DOT: "'.'",
}


@dataclass
class Token:
    """Токен исходного текста с позицией начала."""

    type: str
    value: str
    line: int
    column: int

    def __str__(self) -> str:
        return f"({self.type}, {self.value}, {self.line}:{self.column})"


class PascalError(Exception):
    """Базовая ошибка интерпретатора с позицией в исходном файле."""

    category = "error"

    def __init__(self, filename: str, line: int, column: int, message: str) -> None:
        super().__init__(message)
        self.filename = filename
        self.line = line
        self.column = column
        self.message = message

    def __str__(self) -> str:
        return f"{self.filename}:{self.line}:{self.column}: {self.category}: {self.message}"


class LexicalError(PascalError):
    """Ошибка лексического анализа."""

    category = "lexical"


class SyntaxError(PascalError):
    """Ошибка синтаксического анализа."""

    category = "syntax"


class RuntimeError(PascalError):
    """Ошибка времени выполнения."""

    category = "runtime"


class Tokenizer:
    """Лексический анализатор исходного текста."""

    def __init__(self, source: str, filename: str = "<stdin>") -> None:
        self.source = source
        self.filename = filename
        self.pos = 0
        self.length = len(source)
        self.line = 1
        self.column = 1

    def _peek(self, offset: int = 0) -> str:
        index = self.pos + offset
        if index < self.length:
            return self.source[index]
        return ""

    def _advance(self) -> str:
        char = self.source[self.pos]
        self.pos += 1
        if char == "\n":
            self.line += 1
            self.column = 1
        else:
            self.column += 1
        return char

    def _skip_whitespace(self) -> None:
        while self.pos < self.length and self.source[self.pos] in " \t\r\n":
            self._advance()

    def _tokenize_number(self) -> Token:
        start_line = self.line
        start_column = self.column
        chars: list[str] = []

        while self.pos < self.length and self.source[self.pos].isdigit():
            chars.append(self._advance())

        if self._peek() == "." and self._peek(1).isdigit():
            chars.append(self._advance())
            while self.pos < self.length and self.source[self.pos].isdigit():
                chars.append(self._advance())

        return Token(TokenType.NUMBER, "".join(chars), start_line, start_column)

    def _tokenize_identifier(self) -> Token:
        start_line = self.line
        start_column = self.column
        chars: list[str] = []

        while self.pos < self.length:
            char = self.source[self.pos]
            if char.isalnum() or char == "_":
                chars.append(self._advance())
            else:
                break

        value = "".join(chars)
        token_type = KEYWORDS.get(value.upper(), TokenType.ID)
        return Token(token_type, value, start_line, start_column)

    def tokenize(self) -> list[Token]:
        """Разбивает исходный текст на токены и добавляет завершающий EOF."""
        tokens: list[Token] = []

        while True:
            self._skip_whitespace()
            if self.pos >= self.length:
                break

            start_line = self.line
            start_column = self.column
            char = self._peek()

            if char == ":" and self._peek(1) == "=":
                self._advance()
                self._advance()
                tokens.append(Token(TokenType.ASSIGN, ":=", start_line, start_column))
                continue

            if char in OPERATORS:
                self._advance()
                tokens.append(Token(TokenType.OPERATOR, char, start_line, start_column))
                continue

            if char in SINGLE_CHAR_TOKENS:
                self._advance()
                tokens.append(
                    Token(SINGLE_CHAR_TOKENS[char], char, start_line, start_column)
                )
                continue

            if char.isdigit():
                tokens.append(self._tokenize_number())
                continue

            if char.isalpha() or char == "_":
                tokens.append(self._tokenize_identifier())
                continue

            self._advance()
            raise LexicalError(
                self.filename,
                start_line,
                start_column,
                f"unexpected character '{char}'",
            )

        tokens.append(Token(TokenType.EOF, "", self.line, self.column))
        return tokens


@dataclass
class NumberLiteral:
    """Числовой литерал."""

    value: Number
    token: Token


@dataclass
class Variable:
    """Использование переменной."""

    name: str
    token: Token


@dataclass
class UnaryOperation:
    """Унарная операция."""

    operator: str
    operand: "Expression"
    token: Token


@dataclass
class BinaryOperation:
    """Бинарная операция."""

    left: "Expression"
    operator: str
    right: "Expression"
    token: Token


class PrintStatement:
    def __init__(self, expression, token):
        self.expression = expression
        self.token = token


Expression = NumberLiteral | Variable | UnaryOperation | BinaryOperation | PrintStatement


@dataclass
class Assignment:
    """Оператор присваивания."""

    target: Variable
    expression: Expression


@dataclass
class Block:
    """Составной оператор BEGIN ... END."""

    statements: list["Statement"]


@dataclass
class EmptyStatement:
    """Пустой оператор."""


Statement = Assignment | Block | EmptyStatement


@dataclass
class Program:
    """Разобранная программа."""

    block: Block


class Parser:
    """Синтаксический анализатор методом рекурсивного спуска."""

    def __init__(self, tokens: list[Token], filename: str = "<stdin>") -> None:
        self.tokens = tokens
        self.filename = filename
        self.pos = 0

    @property
    def current(self) -> Token:
        return self.tokens[self.pos]

    def _advance(self) -> Token:
        token = self.current
        self.pos += 1
        return token

    def _check(self, token_type: str) -> bool:
        return self.current.type == token_type

    def _error(self, token: Token, message: str) -> SyntaxError:
        return SyntaxError(self.filename, token.line, token.column, message)

    def _expect(self, token_type: str) -> Token:
        if not self._check(token_type):
            token = self.current
            raise self._error(token, f"expected {EXPECTED_TOKENS[token_type]}")
        return self._advance()

    def _unexpected(self, token: Token) -> SyntaxError:
        value = "end of file" if token.type == TokenType.EOF else token.value
        return self._error(token, f"unexpected token '{value}'")

    def parse_program(self) -> Program:
        """Разбирает программу целиком."""
        block = self._parse_complex_statement()
        self._expect(TokenType.DOT)

        if not self._check(TokenType.EOF):
            raise self._unexpected(self.current)

        return Program(block)

    def _parse_complex_statement(self) -> Block:
        self._expect(TokenType.BEGIN)
        statements = self._parse_statement_list()
        self._expect(TokenType.END)
        return Block(statements)

    def _parse_statement_list(self) -> list[Statement]:
        statements: list[Statement] = [self._parse_statement()]

        while (
            not self._check(TokenType.END)
            and not self._check(TokenType.EOF)
            and not self._check(TokenType.DOT)
        ):
            self._expect(TokenType.SEMI)
            statements.append(self._parse_statement())

        return statements

    def _parse_statement(self) -> Statement:
        if self._check(TokenType.BEGIN):
            return self._parse_complex_statement()

        if self._check(TokenType.PRINT):
            return self._parse_print()

        if self._check(TokenType.ID):
            return self._parse_assignment()

        if self.current.type in (
            TokenType.END,
            TokenType.SEMI,
            TokenType.EOF,
            TokenType.DOT,
        ):
            return EmptyStatement()

        raise self._unexpected(self.current)

    def _parse_assignment(self) -> Assignment:
        target_token = self._expect(TokenType.ID)
        target = Variable(target_token.value, target_token)
        self._expect(TokenType.ASSIGN)
        expression = self._parse_expr()
        return Assignment(target, expression)

    def _parse_print(self):
        token = self._advance()
        self._expect(TokenType.PRINT)
        expression = self._parse_expr()
        return PrintStatement(expression, token)

    def _parse_expr(self) -> Expression:
        expression = self._parse_term()

        while self._check(TokenType.OPERATOR) and self.current.value in ("+", "-"):
            operator = self._advance()
            right = self._parse_term()
            expression = BinaryOperation(expression, operator.value, right, operator)

        return expression

    def _parse_term(self) -> Expression:
        expression = self._parse_factor()

        while self._check(TokenType.OPERATOR) and self.current.value in ("*", "/", "mod"):
            operator = self._advance()
            right = self._parse_factor()
            expression = BinaryOperation(expression, operator.value, right, operator)

        return expression

    def _parse_factor(self) -> Expression:
        token = self.current

        if token.type == TokenType.OPERATOR and token.value in ("+", "-"):
            operator = self._advance()
            operand = self._parse_factor()
            return UnaryOperation(operator.value, operand, operator)

        if token.type == TokenType.NUMBER:
            self._advance()
            value: Number = (
                float(token.value) if "." in token.value else int(token.value)
            )
            return NumberLiteral(value, token)

        if token.type == TokenType.LPAREN:
            self._advance()
            expression = self._parse_expr()
            self._expect(TokenType.RPAREN)
            return expression

        if token.type == TokenType.ID:
            self._advance()
            return Variable(token.value, token)

        raise self._unexpected(token)


class Environment:
    """Стек областей видимости переменных."""

    def __init__(self, filename: str) -> None:
        self.filename = filename
        self.scopes: list[dict[str, Number]] = [{}]

    def enter(self) -> None:
        self.scopes.append({})

    def leave(self) -> None:
        self.scopes.pop()

    def read(self, name: str, token: Token) -> Number:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]

        raise RuntimeError(
            self.filename,
            token.line,
            token.column,
            f"undefined variable '{name}'",
        )

    def assign(self, name: str, value: Number) -> None:
        for scope in reversed(self.scopes):
            if name in scope:
                scope[name] = value
                return

        self.scopes[-1][name] = value

    @property
    def root(self) -> dict[str, Number]:
        return self.scopes[0]


class Interpreter:
    """Вычислитель дерева разбора."""

    def __init__(self, filename: str) -> None:
        self.environment = Environment(filename)

    def run(self, program: Program) -> dict[str, Number]:
        """Выполняет программу и возвращает корневую область видимости."""
        for statement in program.block.statements:
            self._execute(statement)

        return self.environment.root

    def _execute(self, statement: Statement) -> None:
        if isinstance(statement, Assignment):
            value = self._evaluate(statement.expression)
            self.environment.assign(statement.target.name, value)
            return

        if isinstance(statement, Block):
            self.environment.enter()
            try:
                for nested in statement.statements:
                    self._execute(nested)
            finally:
                self.environment.leave()

    def _evaluate(self, expression: Expression) -> Number:
        if isinstance(expression, NumberLiteral):
            return expression.value

        if isinstance(expression, Variable):
            return self.environment.read(expression.name, expression.token)

        if isinstance(expression, UnaryOperation):
            value = self._evaluate(expression.operand)
            if expression.operator == "+":
                return value
            return -value

        if isinstance(expression, BinaryOperation):
            left = self._evaluate(expression.left)
            right = self._evaluate(expression.right)

            if isinstance(expression, PrintStatement):
                value = self._evaluate(expression)
                print(value)

            if expression.operator == "+":
                return left + right
            if expression.operator == "-":
                return left - right
            if expression.operator == "*":
                return left * right
            if expression.operator == "mod":
                if right == 0:
                    raise RuntimeError(
                        self.environment.filename,
                        expression.token.line,
                        expression.token.column,
                        "division by zero",
                    )
                return left % right

            if right == 0:
                raise RuntimeError(
                    self.environment.filename,
                    expression.token.line,
                    expression.token.column,
                    "division by zero",
                )
            return left / right

        raise AssertionError(f"Неизвестный узел выражения: {expression!r}")


def tokenize_text(source: str, filename: str = "<stdin>") -> list[Token]:
    """Разбивает исходный текст на токены."""
    return Tokenizer(source, filename).tokenize()


def interpret_source(source: str, filename: str = "<stdin>") -> dict[str, Number]:
    """Разбирает и выполняет программу, возвращая корневую область видимости."""
    tokens = tokenize_text(source, filename)
    program = Parser(tokens, filename).parse_program()
    return Interpreter(filename).run(program)


def main(argv: list[str] | None = None) -> int:
    """Запускает интерпретатор для файла из командной строки."""
    parser = argparse.ArgumentParser(
        description="Интерпретатор упрощённой версии языка Pascal.",
    )
    parser.add_argument(
        "file",
        help="Путь к файлу с исходным кодом программы.",
    )

    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return 0 if error.code == 0 else 1

    if not os.path.exists(args.file):
        print(f"Ошибка: файл '{args.file}' не найден.", file=sys.stderr)
        return 1

    if os.path.isdir(args.file):
        print(
            f"Ошибка: путь '{args.file}' является директорией, а не файлом.",
            file=sys.stderr,
        )
        return 1

    try:
        with open(args.file, "r", encoding="utf-8") as file:
            source = file.read()
    except PermissionError:
        print(f"Ошибка: нет прав на чтение файла '{args.file}'.", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        print(
            f"Ошибка: файл '{args.file}' не является корректным UTF-8 текстом.",
            file=sys.stderr,
        )
        return 1
    except OSError as error:
        print(f"Ошибка при чтении файла '{args.file}': {error}", file=sys.stderr)
        return 1

    try:
        result = interpret_source(source, filename=args.file)
    except PascalError as error:
        print(error, file=sys.stderr)
        return 1

    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

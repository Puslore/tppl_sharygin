import runpy
import sys
from pathlib import Path

import pytest

from pascal.main import (
    Assignment,
    BinaryOperation,
    Block,
    EmptyStatement,
    Environment,
    Interpreter,
    LexicalError,
    NumberLiteral,
    Parser,
    Program,
    RuntimeError,
    SyntaxError,
    Token,
    TokenType,
    UnaryOperation,
    Variable,
    interpret_source,
    main,
    tokenize_text,
)


def write_program(tmp_path, source, name="input.pas"):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return path


def run_program(tmp_path, capsys, source, name="input.pas"):
    path = write_program(tmp_path, source, name)
    code = main([str(path)])
    captured = capsys.readouterr()
    return code, captured, path


def test_tokenize_all_token_types():
    source = "Begin x_1 12 0.5 + - * / := ; ( ) . End"
    tokens = tokenize_text(source, filename="input.txt")

    assert [
        (token.type, token.value, token.line, token.column) for token in tokens
    ] == [
        (TokenType.BEGIN, "Begin", 1, 1),
        (TokenType.ID, "x_1", 1, 7),
        (TokenType.NUMBER, "12", 1, 11),
        (TokenType.NUMBER, "0.5", 1, 14),
        (TokenType.OPERATOR, "+", 1, 18),
        (TokenType.OPERATOR, "-", 1, 20),
        (TokenType.OPERATOR, "*", 1, 22),
        (TokenType.OPERATOR, "/", 1, 24),
        (TokenType.ASSIGN, ":=", 1, 26),
        (TokenType.SEMI, ";", 1, 29),
        (TokenType.LPAREN, "(", 1, 31),
        (TokenType.RPAREN, ")", 1, 33),
        (TokenType.DOT, ".", 1, 35),
        (TokenType.END, "End", 1, 37),
        (TokenType.EOF, "", 1, 40),
    ]
    assert str(tokens[0]) == "(BEGIN, Begin, 1:1)"
    assert str(tokens[-1]) == "(EOF, , 1:40)"
    assert tokens[0] == Token(TokenType.BEGIN, "Begin", 1, 1)


@pytest.mark.parametrize("source", ["begin", "Begin", "BEGIN", "bEgIn"])
def test_tokenize_begin_is_case_insensitive(source):
    assert tokenize_text(source)[0].type == TokenType.BEGIN


@pytest.mark.parametrize("source", ["end", "End", "END", "eNd"])
def test_tokenize_end_is_case_insensitive(source):
    assert tokenize_text(source)[0].type == TokenType.END


def test_tokenize_identifiers_are_case_sensitive():
    source = "x X _ x1 begin_ _end ending end2 Begin3"
    tokens = tokenize_text(source)

    assert all(token.type == TokenType.ID for token in tokens[:-1])
    assert [token.value for token in tokens[:-1]] == [
        "x",
        "X",
        "_",
        "x1",
        "begin_",
        "_end",
        "ending",
        "end2",
        "Begin3",
    ]


def test_tokenize_integer_and_real_numbers():
    tokens = tokenize_text("12 0 0.5 12.75")

    assert [(token.type, token.value) for token in tokens[:-1]] == [
        (TokenType.NUMBER, "12"),
        (TokenType.NUMBER, "0"),
        (TokenType.NUMBER, "0.5"),
        (TokenType.NUMBER, "12.75"),
    ]


def test_tokenize_dot_is_separate_without_fraction():
    tokens = tokenize_text(".5 5. 1.2.3")

    assert [(token.type, token.value) for token in tokens[:-1]] == [
        (TokenType.DOT, "."),
        (TokenType.NUMBER, "5"),
        (TokenType.NUMBER, "5"),
        (TokenType.DOT, "."),
        (TokenType.NUMBER, "1.2"),
        (TokenType.DOT, "."),
        (TokenType.NUMBER, "3"),
    ]


def test_tokenize_exponent_is_not_supported():
    tokens = tokenize_text("1e3")

    assert [(token.type, token.value) for token in tokens[:-1]] == [
        (TokenType.NUMBER, "1"),
        (TokenType.ID, "e3"),
    ]


def test_tokenize_tracks_lines_and_columns():
    tokens = tokenize_text("BEGIN\n\tEND.")

    assert [(token.type, token.line, token.column) for token in tokens] == [
        (TokenType.BEGIN, 1, 1),
        (TokenType.END, 2, 2),
        (TokenType.DOT, 2, 5),
        (TokenType.EOF, 2, 6),
    ]


def test_tokenize_skips_carriage_returns_and_tabs():
    tokens = tokenize_text("\r\n\tBEGIN\r\n\tEND.\r\n")

    assert [(token.type, token.line, token.column) for token in tokens] == [
        (TokenType.BEGIN, 2, 2),
        (TokenType.END, 3, 2),
        (TokenType.DOT, 3, 5),
        (TokenType.EOF, 4, 1),
    ]


@pytest.mark.parametrize(
    "source, line, column",
    [
        ("", 1, 1),
        ("BEGIN", 1, 6),
        ("BEGIN\n", 2, 1),
        ("BEGIN\nEND", 2, 4),
        ("BEGIN\nEND.", 2, 5),
    ],
)
def test_tokenize_eof_position(source, line, column):
    eof = tokenize_text(source)[-1]

    assert eof.type == TokenType.EOF
    assert eof.line == line
    assert eof.column == column


@pytest.mark.parametrize(
    "source, character, line, column",
    [
        ("@", "@", 1, 1),
        ("x @", "@", 1, 3),
        (":", ":", 1, 1),
        (": x", ":", 1, 1),
        ("x : 1", ":", 1, 3),
        ("\\", "\\", 1, 1),
        ("{", "{", 1, 1),
        ("=", "=", 1, 1),
        ("==", "=", 1, 1),
        (",", ",", 1, 1),
    ],
)
def test_lexical_error(source, character, line, column):
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text(source, filename="input.txt")

    assert str(exc_info.value) == (
        f"input.txt:{line}:{column}: lexical: unexpected character '{character}'"
    )
    assert exc_info.value.line == line
    assert exc_info.value.column == column
    assert exc_info.value.message == f"unexpected character '{character}'"


def test_lexer_accepts_valid_assignment_symbol():
    tokens = tokenize_text(":= :=")

    assert [(token.type, token.value) for token in tokens[:-1]] == [
        (TokenType.ASSIGN, ":="),
        (TokenType.ASSIGN, ":="),
    ]


def test_parse_program_builds_ast():
    source = "BEGIN x := 1 + 2 * 3; BEGIN y := -x END END."
    program = Parser(tokenize_text(source, filename="input.txt"), "input.txt").parse_program()

    assert isinstance(program, Program)
    assert isinstance(program.block, Block)
    assert len(program.block.statements) == 2

    first = program.block.statements[0]
    assert isinstance(first, Assignment)
    assert first.target.name == "x"
    assert isinstance(first.expression, BinaryOperation)
    assert first.expression.operator == "+"
    assert isinstance(first.expression.left, NumberLiteral)
    assert first.expression.left.value == 1
    assert isinstance(first.expression.right, BinaryOperation)
    assert first.expression.right.operator == "*"
    assert isinstance(first.expression.right.left, NumberLiteral)
    assert first.expression.right.left.value == 2
    assert isinstance(first.expression.right.right, NumberLiteral)
    assert first.expression.right.right.value == 3

    second = program.block.statements[1]
    assert isinstance(second, Block)
    nested = second.statements[0]
    assert isinstance(nested, Assignment)
    assert nested.target.name == "y"
    assert isinstance(nested.expression, UnaryOperation)
    assert nested.expression.operator == "-"
    assert isinstance(nested.expression.operand, Variable)
    assert nested.expression.operand.name == "x"


@pytest.mark.parametrize(
    "source, expected",
    [
        ("BEGIN END.", {}),
        ("BEGIN ; ; END.", {}),
        ("BEGIN ; END.", {}),
        ("BEGIN x := 1; END.", {"x": 1}),
        ("BEGIN x := 1;; y := 2 END.", {"x": 1, "y": 2}),
        ("BEGIN BEGIN END END.", {}),
        ("BEGIN x := 1 END.", {"x": 1}),
        ("begin x := 1 end.", {"x": 1}),
        ("BEGIN x := 1; ; y := 2; END.", {"x": 1, "y": 2}),
    ],
)
def test_interpret_valid_semicolon_cases(source, expected):
    assert interpret_source(source) == expected


@pytest.mark.parametrize(
    "source, expected",
    [
        ("", "input.txt:1:1: syntax: expected 'BEGIN'"),
        ("x := 1. BEGIN END.", "input.txt:1:1: syntax: expected 'BEGIN'"),
        ("BEGIN", "input.txt:1:6: syntax: expected 'END'"),
        ("BEGIN END", "input.txt:1:10: syntax: expected '.'"),
        ("BEGIN END x", "input.txt:1:11: syntax: expected '.'"),
        ("BEGIN END. x", "input.txt:1:12: syntax: unexpected token 'x'"),
        ("BEGIN x 1 END.", "input.txt:1:9: syntax: expected ':='"),
        ("BEGIN x := END.", "input.txt:1:12: syntax: unexpected token 'END'"),
        (
            "BEGIN x := 1 + END.",
            "input.txt:1:16: syntax: unexpected token 'END'",
        ),
        (
            "BEGIN x := (1 + 2 END.",
            "input.txt:1:19: syntax: expected ')'",
        ),
        ("BEGIN x := 1", "input.txt:1:13: syntax: expected 'END'"),
        ("BEGIN x := 1;", "input.txt:1:14: syntax: expected 'END'"),
        (
            "BEGIN x := 1 y := 2 END.",
            "input.txt:1:14: syntax: expected ';'",
        ),
        (
            "BEGIN x := 1. END.",
            "input.txt:1:13: syntax: expected 'END'",
        ),
        (
            "BEGIN x := 1; .",
            "input.txt:1:15: syntax: expected 'END'",
        ),
        (
            "BEGIN x := 1 + ",
            "input.txt:1:16: syntax: unexpected token 'end of file'",
        ),
        (
            "BEGIN END. BEGIN END.",
            "input.txt:1:12: syntax: unexpected token 'BEGIN'",
        ),
        ("BEGIN x := 1;;", "input.txt:1:15: syntax: expected 'END'"),
        ("BEGIN x := () END.", "input.txt:1:13: syntax: unexpected token ')'"),
        (
            "BEGIN ; ) END.",
            "input.txt:1:9: syntax: unexpected token ')'",
        ),
        (
            "BEGIN x :=",
            "input.txt:1:11: syntax: unexpected token 'end of file'",
        ),
    ],
)
def test_syntax_errors(source, expected):
    with pytest.raises(SyntaxError) as exc_info:
        interpret_source(source, filename="input.txt")

    assert str(exc_info.value) == expected


@pytest.mark.parametrize(
    "source, expected",
    [
        ("BEGIN x := 2 + 3 * (2 + 3) END.", {"x": 17}),
        ("BEGIN x := 10 / 4 END.", {"x": 2.5}),
        ("BEGIN x := 2 / 2 END.", {"x": 1.0}),
        ("BEGIN x := -7 / 2 END.", {"x": -3.5}),
        ("BEGIN x := +3 * -2 END.", {"x": -6}),
        ("BEGIN x := 1.5 + 1 END.", {"x": 2.5}),
        ("BEGIN x := 2 * 1.5 END.", {"x": 3.0}),
        ("BEGIN x := -(-2) END.", {"x": 2}),
        ("BEGIN x := 1 - 2 - 3 END.", {"x": -4}),
        ("BEGIN x := 8 / 4 / 2 END.", {"x": 1.0}),
        ("BEGIN x := (1 + 2) * 3 END.", {"x": 9}),
        ("BEGIN x := +2.5 END.", {"x": 2.5}),
        ("BEGIN x := 4 / 2 END.", {"x": 2.0}),
    ],
)
def test_arithmetic_and_value_types(source, expected):
    result = interpret_source(source)

    assert result == expected
    for name, value in expected.items():
        assert type(result[name]) is type(value)


def test_assignment_updates_outer_scope_and_discards_inner_variables():
    source = """
    BEGIN
        x := 1;
        BEGIN
            x := x + 1;
            y := 10
        END;
        z := x
    END.
    """

    assert interpret_source(source) == {"x": 2, "z": 2}


def test_nested_scopes_can_read_outer_variables():
    source = """
    BEGIN
        x := 5;
        BEGIN
            y := x * 2;
            BEGIN
                z := y + x
            END
        END
    END.
    """

    assert interpret_source(source) == {"x": 5}


def test_undefined_variable_error():
    source = "BEGIN\n    x := y + 1\nEND.\n"

    with pytest.raises(RuntimeError) as exc_info:
        interpret_source(source, filename="input.txt")

    assert str(exc_info.value) == (
        "input.txt:2:10: runtime: undefined variable 'y'"
    )


def test_undefined_variable_in_nested_scope_error():
    source = "BEGIN\n    BEGIN\n        z := missing\n    END\nEND.\n"

    with pytest.raises(RuntimeError) as exc_info:
        interpret_source(source, filename="input.txt")

    assert str(exc_info.value) == (
        "input.txt:3:14: runtime: undefined variable 'missing'"
    )


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            "BEGIN\n    x := 1 / 0\nEND.\n",
            "input.txt:2:12: runtime: division by zero",
        ),
        (
            "BEGIN\n    x := 1 / 0.0\nEND.\n",
            "input.txt:2:12: runtime: division by zero",
        ),
        (
            "BEGIN\n    x := 1 / (2 - 2)\nEND.\n",
            "input.txt:2:12: runtime: division by zero",
        ),
    ],
)
def test_division_by_zero_error(source, expected):
    with pytest.raises(RuntimeError) as exc_info:
        interpret_source(source, filename="input.txt")

    assert str(exc_info.value) == expected


def test_environment_assign_and_read():
    environment = Environment("input.txt")
    environment.assign("x", 1)
    environment.enter()
    environment.assign("x", 2)
    environment.assign("y", 3)

    assert environment.read("x", Token(TokenType.ID, "x", 1, 1)) == 2
    assert environment.read("y", Token(TokenType.ID, "y", 1, 1)) == 3
    assert environment.root == {"x": 2}

    environment.leave()
    assert environment.read("x", Token(TokenType.ID, "x", 1, 1)) == 2
    assert environment.root == {"x": 2}


def test_environment_read_raises_for_unknown_name():
    environment = Environment("input.txt")

    with pytest.raises(RuntimeError) as exc_info:
        environment.read("x", Token(TokenType.ID, "x", 4, 7))

    assert str(exc_info.value) == (
        "input.txt:4:7: runtime: undefined variable 'x'"
    )


def test_interpreter_rejects_unknown_expression_node():
    interpreter = Interpreter("input.txt")

    with pytest.raises(AssertionError):
        interpreter._evaluate(object())


@pytest.mark.parametrize(
    "source, expected_output",
    [
        ("BEGIN\nEND.\n", "{}\n"),
        (
            "BEGIN\n"
            "  x := 2 + 3 * (2 + 3);\n"
            "  y := 2 / 2 - 2 + 3 * ((1 + 1) + (1 + 1));\n"
            "END.\n",
            '{"x": 17, "y": 11.0}\n',
        ),
        (
            "BEGIN\n"
            "  y := 2;\n"
            "  BEGIN\n"
            "    a := 3;\n"
            "    a := a;\n"
            "    b := 10 + a + 10 * y / 4;\n"
            "    c := a - b\n"
            "  END;\n"
            "  x := 11;\n"
            "END.\n",
            '{"x": 11, "y": 2}\n',
        ),
        (
            "BEGIN\n"
            "  a := -7 / 2;\n"
            "  b := +3 * -2;\n"
            "END.\n",
            '{"a": -3.5, "b": -6}\n',
        ),
        (
            "BEGIN\n"
            "  a := 1.5;\n"
            "  b := a * 2;\n"
            "  c := 1 / 4;\n"
            "  d := a + 1;\n"
            "  e := 4 / 2\n"
            "END.\n",
            '{"a": 1.5, "b": 3.0, "c": 0.25, "d": 2.5, "e": 2.0}\n',
        ),
        (
            "BEGIN\n"
            "  x := 1;\n"
            "  BEGIN\n"
            "    x := x + 1;\n"
            "    y := 10\n"
            "  END;\n"
            "  z := x\n"
            "END.\n",
            '{"x": 2, "z": 2}\n',
        ),
    ],
)
def test_cli_success_examples(tmp_path, capsys, source, expected_output):
    code, captured, _ = run_program(tmp_path, capsys, source)

    assert code == 0
    assert captured.out == expected_output
    assert captured.err == ""


@pytest.mark.parametrize(
    "source, expected_error",
    [
        (
            "BEGIN\n"
            "    x := y + 1\n"
            "END.\n",
            "runtime: undefined variable 'y'",
        ),
        (
            "BEGIN\n"
            "    x := 1 / 0\n"
            "END.\n",
            "runtime: division by zero",
        ),
        (
            "BEGIN\n"
            "    x := 1\n"
            "    y := 2\n"
            "END.\n",
            "syntax: expected ';'",
        ),
    ],
)
def test_cli_error_examples(tmp_path, capsys, source, expected_error):
    code, captured, path = run_program(tmp_path, capsys, source)

    assert code == 1
    assert captured.out == ""
    assert expected_error in captured.err
    line, column = {
        "runtime: undefined variable 'y'": (2, 10),
        "runtime: division by zero": (2, 12),
        "syntax: expected ';'": (3, 5),
    }[expected_error]
    assert captured.err == f"{path}:{line}:{column}: {expected_error}\n"


def test_cli_prints_sorted_json(tmp_path, capsys):
    source = "BEGIN b := 2; a := 1.5; _ := 3; X := 4 END."

    code, captured, _ = run_program(tmp_path, capsys, source)

    assert code == 0
    assert captured.out == '{"X": 4, "_": 3, "a": 1.5, "b": 2}\n'
    assert captured.err == ""


def test_cli_file_not_found(tmp_path, capsys):
    path = tmp_path / "missing.pas"

    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert f"Ошибка: файл '{path}' не найден." in captured.err
    assert captured.out == ""


def test_cli_path_is_directory(tmp_path, capsys):
    code = main([str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 1
    assert f"Ошибка: путь '{tmp_path}' является директорией, а не файлом." in captured.err
    assert captured.out == ""


def test_cli_permission_error(tmp_path, monkeypatch, capsys):
    path = write_program(tmp_path, "BEGIN END.")

    def mock_open(*args, **kwargs):
        raise PermissionError("Access denied")

    monkeypatch.setattr("builtins.open", mock_open)
    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert f"Ошибка: нет прав на чтение файла '{path}'." in captured.err
    assert captured.out == ""


def test_cli_unicode_error(tmp_path, monkeypatch, capsys):
    path = write_program(tmp_path, "BEGIN END.")

    def mock_open(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"", 0, 1, "invalid")

    monkeypatch.setattr("builtins.open", mock_open)
    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert (
        f"Ошибка: файл '{path}' не является корректным UTF-8 текстом."
        in captured.err
    )
    assert captured.out == ""


def test_cli_os_error(tmp_path, monkeypatch, capsys):
    path = write_program(tmp_path, "BEGIN END.")

    def mock_open(*args, **kwargs):
        raise OSError("I/O failure")

    monkeypatch.setattr("builtins.open", mock_open)
    code = main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert f"Ошибка при чтении файла '{path}': I/O failure" in captured.err
    assert captured.out == ""


def test_cli_missing_argument(capsys):
    code = main([])

    captured = capsys.readouterr()
    assert code == 1
    assert "usage:" in captured.err
    assert captured.out == ""


def test_cli_help(capsys):
    code = main(["--help"])

    captured = capsys.readouterr()
    assert code == 0
    assert "usage:" in captured.out
    assert captured.err == ""


def test_script_entry_point(tmp_path, monkeypatch, capsys):
    path = write_program(tmp_path, "BEGIN x := 1 END.")
    main_path = Path(__file__).resolve().parents[1] / "main.py"
    monkeypatch.setattr(sys, "argv", [str(main_path), str(path)])

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(str(main_path), run_name="__main__")

    captured = capsys.readouterr()
    assert exc_info.value.code == 0
    assert captured.out == '{"x": 1}\n'
    assert captured.err == ""

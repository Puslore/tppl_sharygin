import pytest
from tokenizer.main import (
    LexicalError,
    Token,
    TokenType,
    main,
    tokenize_text,
)


def test_tokenize_example_from_task():
    source = "x = y * 2 + z * 3"
    tokens = tokenize_text(source, filename="input.txt")
    expected = [
        (TokenType.IDENT, "x", 1, 1),
        (TokenType.OP, "=", 1, 3),
        (TokenType.IDENT, "y", 1, 5),
        (TokenType.OP, "*", 1, 7),
        (TokenType.INT, "2", 1, 9),
        (TokenType.OP, "+", 1, 11),
        (TokenType.IDENT, "z", 1, 13),
        (TokenType.OP, "*", 1, 15),
        (TokenType.INT, "3", 1, 17),
    ]
    assert [(t.type, t.value, t.line, t.column) for t in tokens] == expected
    formatted = [str(t) for t in tokens]
    assert formatted == [
        "(IDENT, x, 1:1)",
        "(OP, =, 1:3)",
        "(IDENT, y, 1:5)",
        "(OP, *, 1:7)",
        "(INT, 2, 1:9)",
        "(OP, +, 1:11)",
        "(IDENT, z, 1:13)",
        "(OP, *, 1:15)",
        "(INT, 3, 1:17)",
    ]


def test_tokenize_all_keywords():
    source = "if else while return for def"
    tokens = tokenize_text(source)
    assert all(t.type == TokenType.KEYWORD for t in tokens)
    assert [t.value for t in tokens] == ["if", "else", "while", "return", "for", "def"]


def test_tokenize_identifiers_with_underscores_and_digits():
    source = "_var var_1 foo_bar_99"
    tokens = tokenize_text(source)
    assert [t.type for t in tokens] == [TokenType.IDENT, TokenType.IDENT, TokenType.IDENT]
    assert [t.value for t in tokens] == ["_var", "var_1", "foo_bar_99"]


def test_tokenize_integers_and_floats():
    source = "0 42 3.14 0.005 100.0"
    tokens = tokenize_text(source)
    assert [(t.type, t.value) for t in tokens] == [
        (TokenType.INT, "0"),
        (TokenType.INT, "42"),
        (TokenType.FLOAT, "3.14"),
        (TokenType.FLOAT, "0.005"),
        (TokenType.FLOAT, "100.0"),
    ]


def test_tokenize_strings():
    source = '"hello world" "with \\"escape\\"" ""'
    tokens = tokenize_text(source)
    assert [(t.type, t.value) for t in tokens] == [
        (TokenType.STRING, '"hello world"'),
        (TokenType.STRING, '"with \\"escape\\""'),
        (TokenType.STRING, '""'),
    ]


def test_tokenize_operators():
    source = "== <= >= + - * / = < >"
    tokens = tokenize_text(source)
    assert all(t.type == TokenType.OP for t in tokens)
    assert [t.value for t in tokens] == [
        "==",
        "<=",
        ">=",
        "+",
        "-",
        "*",
        "/",
        "=",
        "<",
        ">",
    ]


def test_tokenize_separators():
    source = "( ) { } , ;"
    tokens = tokenize_text(source)
    assert all(t.type == TokenType.SEP for t in tokens)
    assert [t.value for t in tokens] == ["(", ")", "{", "}", ",", ";"]


def test_tokenize_whitespace_and_comments():
    source = """
    # Заголовочный комментарий
    def test() { # объявление
        return 42;
    }
    """
    tokens = tokenize_text(source)
    assert [(t.type, t.value) for t in tokens] == [
        (TokenType.KEYWORD, "def"),
        (TokenType.IDENT, "test"),
        (TokenType.SEP, "("),
        (TokenType.SEP, ")"),
        (TokenType.SEP, "{"),
        (TokenType.KEYWORD, "return"),
        (TokenType.INT, "42"),
        (TokenType.SEP, ";"),
        (TokenType.SEP, "}"),
    ]
    assert tokens[0].line == 3
    assert tokens[5].line == 4


def test_lexical_error_unexpected_character():
    source = "a @ b"
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text(source, filename="input.txt")
    err = exc_info.value
    assert str(err) == "input.txt:1:3: lexical: unexpected character '@'"
    assert err.line == 1
    assert err.column == 3


def test_lexical_error_unclosed_string():
    source = '"unclosed string\n'
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text(source, filename="test.txt")
    assert "lexical: unclosed string literal" in str(exc_info.value)


def test_main_cli_success(tmp_path, capsys):
    test_file = tmp_path / "code.txt"
    test_file.write_text("x = 10\n", encoding="utf-8")

    code = main([str(test_file)])
    assert code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "(IDENT, x, 1:1)",
        "(OP, =, 1:3)",
        "(INT, 10, 1:5)",
    ]


def test_main_cli_lexical_error(tmp_path, capsys):
    test_file = tmp_path / "bad.txt"
    test_file.write_text("a @ b", encoding="utf-8")

    code = main([str(test_file)])
    assert code != 0
    captured = capsys.readouterr()
    assert f"{test_file}:1:3: lexical: unexpected character '@'" in captured.err


def test_lexical_error_unclosed_string_at_eof():
    source = '"unclosed at eof'
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text(source, filename="eof.txt")
    assert "lexical: unclosed string literal" in str(exc_info.value)


def test_lexical_error_unclosed_string_with_escape_at_eof():
    source = '"ends with backslash\\'
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text(source, filename="slash.txt")
    assert "lexical: unclosed string literal" in str(exc_info.value)


def test_main_cli_file_not_found(capsys):
    code = main(["non_existent_file_123.txt"])
    assert code != 0
    captured = capsys.readouterr()
    assert "не найден" in captured.err


def test_main_cli_directory_error(tmp_path, capsys):
    code = main([str(tmp_path)])
    assert code != 0
    captured = capsys.readouterr()
    assert "является директорией" in captured.err


def test_main_cli_permission_error(tmp_path, monkeypatch, capsys):
    test_file = tmp_path / "locked.txt"
    test_file.write_text("x = 1\n", encoding="utf-8")

    def mock_open(*args, **kwargs):
        raise PermissionError("Access denied")

    monkeypatch.setattr("builtins.open", mock_open)
    code = main([str(test_file)])
    assert code != 0
    captured = capsys.readouterr()
    assert "нет прав на чтение" in captured.err


def test_main_cli_unicode_error(tmp_path, monkeypatch, capsys):
    test_file = tmp_path / "bad_encoding.txt"
    test_file.write_text("x = 1\n", encoding="utf-8")

    def mock_open(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"", 0, 1, "invalid")

    monkeypatch.setattr("builtins.open", mock_open)
    code = main([str(test_file)])
    assert code != 0
    captured = capsys.readouterr()
    assert "не является корректным UTF-8 текстом" in captured.err


def test_main_cli_os_error(tmp_path, monkeypatch, capsys):
    test_file = tmp_path / "os_err.txt"
    test_file.write_text("x = 1\n", encoding="utf-8")

    def mock_open(*args, **kwargs):
        raise OSError("I/O failure")

    monkeypatch.setattr("builtins.open", mock_open)
    code = main([str(test_file)])
    assert code != 0
    captured = capsys.readouterr()
    assert "Ошибка при чтении файла" in captured.err


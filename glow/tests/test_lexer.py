import pytest

from glow.main import LexicalError, Token, TokenType, tokenize_text


def test_tokenize_valid_program_with_positions():
    source = (
        "leds 2;\n"
        "set all color #Aa00Ff;\n"
        "set 1 brightness 50%;\n"
        "on 0;\n"
        "off all;\n"
        "wait 250ms;\n"
        "wait 1 s;\n"
        "repeat 2 { on all; } // комментарий\n"
    )
    tokens = tokenize_text(source)

    assert [(token.type, token.value) for token in tokens] == [
        (TokenType.LEDS, "leds"),
        (TokenType.INTEGER, "2"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.SET, "set"),
        (TokenType.ALL, "all"),
        (TokenType.COLOR, "color"),
        (TokenType.COLOR_LITERAL, "#Aa00Ff"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.SET, "set"),
        (TokenType.INTEGER, "1"),
        (TokenType.BRIGHTNESS, "brightness"),
        (TokenType.INTEGER, "50"),
        (TokenType.PERCENT, "%"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.ON, "on"),
        (TokenType.INTEGER, "0"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.OFF, "off"),
        (TokenType.ALL, "all"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.WAIT, "wait"),
        (TokenType.INTEGER, "250"),
        (TokenType.MS, "ms"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.WAIT, "wait"),
        (TokenType.INTEGER, "1"),
        (TokenType.S, "s"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.REPEAT, "repeat"),
        (TokenType.INTEGER, "2"),
        (TokenType.LBRACE, "{"),
        (TokenType.ON, "on"),
        (TokenType.ALL, "all"),
        (TokenType.SEMICOLON, ";"),
        (TokenType.RBRACE, "}"),
        (TokenType.EOF, ""),
    ]
    assert tokens[0].line == 1 and tokens[0].column == 1
    assert tokens[3].line == 2 and tokens[3].column == 1
    assert tokens[6].line == 2 and tokens[6].column == 15
    assert tokens[-1].line == 9
    assert tokens[-1].column == 1


def test_token_positions_with_tabs_crlf_and_comments():
    source = "// шапка\r\n\tleds 1; // строка\r\n\twait 500ms;\r\n"
    tokens = tokenize_text(source)

    assert [(token.type, token.line, token.column) for token in tokens] == [
        (TokenType.LEDS, 2, 2),
        (TokenType.INTEGER, 2, 7),
        (TokenType.SEMICOLON, 2, 8),
        (TokenType.WAIT, 3, 2),
        (TokenType.INTEGER, 3, 7),
        (TokenType.MS, 3, 10),
        (TokenType.SEMICOLON, 3, 12),
        (TokenType.EOF, 4, 1),
    ]


def test_comment_without_newline_at_end():
    tokens = tokenize_text("leds 1; // до конца")
    assert tokens[-1].type is TokenType.EOF
    assert (tokens[-1].line, tokens[-1].column) == (1, 20)


@pytest.mark.parametrize(
    "source",
    ["wait 1ms;", "wait 1ms ;", "wait 1 ms;"],
)
def test_time_unit_with_and_without_space(source):
    tokens = tokenize_text(source)
    assert [(token.type, token.value) for token in tokens[:4]] == [
        (TokenType.WAIT, "wait"),
        (TokenType.INTEGER, "1"),
        (TokenType.MS, "ms"),
        (TokenType.SEMICOLON, ";"),
    ]


def test_time_unit_s_without_space():
    tokens = tokenize_text("wait 2s;")
    assert [(token.type, token.value) for token in tokens[:4]] == [
        (TokenType.WAIT, "wait"),
        (TokenType.INTEGER, "2"),
        (TokenType.S, "s"),
        (TokenType.SEMICOLON, ";"),
    ]


def test_token_string_representation():
    token = Token(TokenType.LEDS, "leds", 1, 1)
    assert str(token) == "(LEDS, leds, 1:1)"


@pytest.mark.parametrize(
    "literal",
    ["#FF0000", "#00ff00", "#aBcDeF", "#000000"],
)
def test_valid_color_literals(literal):
    tokens = tokenize_text(literal)
    assert tokens[0].type is TokenType.COLOR_LITERAL
    assert tokens[0].value == literal
    assert tokens[0].column == 1


@pytest.mark.parametrize(
    "source",
    [
        "#",
        "#FF",
        "#FF000",
        "#FF00000",
        "#GG0000",
        "#FF00G0",
        "#FF0000G",
        "#FF0000_",
    ],
)
def test_invalid_color_literals(source):
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text("  " + source)

    error = exc_info.value
    assert error.line == 1
    assert error.column == 3
    assert "ровно 6 шестнадцатеричных цифр" in str(error)


def test_two_colors_can_follow_each_other_without_space():
    tokens = tokenize_text("#FF0000#00FF00")
    assert [token.type for token in tokens[:2]] == [
        TokenType.COLOR_LITERAL,
        TokenType.COLOR_LITERAL,
    ]


def test_uppercase_keyword_is_rejected_with_hint():
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text("LEDS 1;")

    assert str(exc_info.value) == (
        "Строка 1, столбец 1: неизвестное слово 'LEDS': "
        "ключевые слова записываются строчными буквами"
    )


def test_unknown_word_is_rejected():
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text("leds 1;\n  foo bar;")

    assert str(exc_info.value) == (
        "Строка 2, столбец 3: неизвестное слово 'foo'"
    )


@pytest.mark.parametrize(
    "source, character, line, column",
    [
        ("@", "@", 1, 1),
        ("leds 1;\n / ", "/", 2, 2),
        ("leds 1; ?", "?", 1, 9),
        ("leds 1; -5", "-", 1, 9),
        ("leds 1; .", ".", 1, 9),
    ],
)
def test_unexpected_character(source, character, line, column):
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text(source)

    error = exc_info.value
    assert error.line == line
    assert error.column == column
    assert error.message == f"недопустимый символ '{character}'"


def test_words_are_case_sensitive_and_lowercase_keywords_only():
    with pytest.raises(LexicalError) as exc_info:
        tokenize_text("Wait 1ms;")
    assert "ключевые слова записываются строчными буквами" in str(exc_info.value)


def test_empty_source_gives_only_eof():
    tokens = tokenize_text("")
    assert tokens == [Token(TokenType.EOF, "", 1, 1)]


def test_lexical_error_string_without_column_uses_line_only():
    error = LexicalError("тест", 3)
    assert str(error) == "Строка 3: тест"


def test_lexical_error_without_position():
    error = LexicalError("тест")
    assert str(error) == "тест"

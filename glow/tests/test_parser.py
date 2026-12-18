import pytest

from glow.main import (
    ParseError,
    Parser,
    Program,
    Repeat,
    SetBrightness,
    SetColor,
    Target,
    TurnOff,
    TurnOn,
    Wait,
    prepare_program,
    tokenize_text,
)


def parse(source):
    return Parser(tokenize_text(source)).parse_program()


def test_parse_empty_program():
    program = parse("leds 8;")

    assert isinstance(program, Program)
    assert program.led_count == 8
    assert (program.led_count_line, program.led_count_column) == (1, 6)
    assert program.statements == ()


def test_parse_all_statement_types():
    program = parse(
        "leds 4;\n"
        "set 0 color #FF0000;\n"
        "set all color #00ff00;\n"
        "set 2 brightness 75%;\n"
        "set all brightness 0%;\n"
        "on 2;\n"
        "on all;\n"
        "off 0;\n"
        "off all;\n"
        "wait 250ms;\n"
        "wait 1 s;\n"
    )

    assert program.led_count == 4
    assert len(program.statements) == 10

    first = program.statements[0]
    assert first == SetColor(Target(0, 2, 5), (255, 0, 0), 2, 1)

    second = program.statements[1]
    assert second == SetColor(Target(None, 3, 5), (0, 255, 0), 3, 1)

    third = program.statements[2]
    assert third == SetBrightness(Target(2, 4, 5), 75, 4, 1)

    fourth = program.statements[3]
    assert fourth == SetBrightness(Target(None, 5, 5), 0, 5, 1)

    assert program.statements[4] == TurnOn(Target(2, 6, 4), 6, 1)
    assert program.statements[5] == TurnOn(Target(None, 7, 4), 7, 1)
    assert program.statements[6] == TurnOff(Target(0, 8, 5), 8, 1)
    assert program.statements[7] == TurnOff(Target(None, 9, 5), 9, 1)

    wait_ms = program.statements[8]
    assert wait_ms == Wait(250, "ms", 250, 10, 1)

    wait_s = program.statements[9]
    assert wait_s == Wait(1, "s", 1000, 11, 1)


def test_parse_repeat_without_semicolon_and_nested_empty_blocks():
    program = parse(
        "leds 2;\n"
        "repeat 3 {\n"
        "  on 0;\n"
        "  repeat 0 { set 99 brightness 150%; }\n"
        "  repeat 2 {}\n"
        "}\n"
    )

    repeat = program.statements[0]
    assert isinstance(repeat, Repeat)
    assert repeat.count == 3
    assert (repeat.line, repeat.column) == (2, 1)
    assert len(repeat.body) == 3

    inner_zero = repeat.body[1]
    assert isinstance(inner_zero, Repeat)
    assert inner_zero.count == 0
    assert len(inner_zero.body) == 1

    inner_empty = repeat.body[2]
    assert isinstance(inner_empty, Repeat)
    assert inner_empty.count == 2
    assert inner_empty.body == ()


def test_parse_leading_zeros_in_integers():
    program = parse("leds 007; wait 000ms;")
    assert program.led_count == 7
    assert program.statements[0].duration_ms == 0


@pytest.mark.parametrize(
    "source, expected",
    [
        ("", "Строка 1, столбец 1: программа должна начинаться с 'leds'"),
        ("set 0 color #000000;", "Строка 1, столбец 1: программа должна начинаться с 'leds'"),
        ("leds;", "Строка 1, столбец 5: ожидалось целое число светодиодов, получено ';'"),
        ("leds 8", "Строка 1, столбец 7: ожидалось ';', получено конец файла"),
        ("leds 8; set;", "Строка 1, столбец 12: ожидалось 'all' или индекс светодиода, получено ';'"),
        (
            "leds 8; set 0;",
            "Строка 1, столбец 14: после цели команды 'set' ожидалось 'color' или 'brightness', получено ';'",
        ),
        (
            "leds 8; set 0 color;",
            "Строка 1, столбец 20: ожидалось цветовой литерал #RRGGBB, получено ';'",
        ),
        (
            "leds 8; set 0 color #FFFFFF",
            "Строка 1, столбец 28: ожидалось ';', получено конец файла",
        ),
        (
            "leds 8; set 0 brightness 50;",
            "Строка 1, столбец 28: ожидалось '%', получено ';'",
        ),
        (
            "leds 8; set 0 brightness 50%",
            "Строка 1, столбец 29: ожидалось ';', получено конец файла",
        ),
        (
            "leds 8; on;",
            "Строка 1, столбец 11: ожидалось 'all' или индекс светодиода, получено ';'",
        ),
        (
            "leds 8; off 0",
            "Строка 1, столбец 14: ожидалось ';', получено конец файла",
        ),
        (
            "leds 8; wait ms;",
            "Строка 1, столбец 14: ожидалось целое число длительности, получено 'ms'",
        ),
        (
            "leds 8; wait 500;",
            "Строка 1, столбец 17: ожидалось 'ms' или 's', получено ';'",
        ),
        (
            "leds 8; wait 500s",
            "Строка 1, столбец 18: ожидалось ';', получено конец файла",
        ),
        (
            "leds 8; repeat { on 0; }",
            "Строка 1, столбец 16: ожидалось целое число повторений, получено '{'",
        ),
        (
            "leds 8; repeat 2 on 0;",
            "Строка 1, столбец 18: ожидалось '{', получено 'on'",
        ),
        (
            "leds 8; repeat 2 { on 0; ",
            "Строка 1, столбец 18: незакрытый блок repeat: отсутствует '}'",
        ),
        (
            "leds 8; repeat 2 { on 0; } ;",
            "Строка 1, столбец 28: неожиданный токен ';'",
        ),
        (
            "leds 8; leds 9;",
            "Строка 1, столбец 9: 'leds' может быть объявлена только в начале программы",
        ),
        (
            "leds 8; }",
            "Строка 1, столбец 9: неожиданный токен '}'",
        ),
    ],
)
def test_syntax_errors_have_positions(source, expected):
    with pytest.raises(ParseError) as exc_info:
        parse(source)

    assert str(exc_info.value) == expected


def test_parse_error_without_position():
    assert str(ParseError("тест")) == "тест"


def test_prepare_program_combines_all_stages():
    program = prepare_program("leds 1; on 0;")
    assert len(program.statements) == 1
    assert isinstance(program.statements[0], TurnOn)

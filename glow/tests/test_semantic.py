import pytest

from glow.main import (
    Diagnostic,
    MAX_WAIT_MS,
    Parser,
    SemanticError,
    prepare_program,
    tokenize_text,
    validate_program,
)


def validate(source):
    program = Parser(tokenize_text(source)).parse_program()
    validate_program(program)


def test_task_example_reports_both_errors():
    source = "leds 3;\nset 5 brightness 150%;\n"

    with pytest.raises(SemanticError) as exc_info:
        validate(source)

    assert str(exc_info.value) == (
        "Строка 2: индекс светодиода 5 вне диапазона 0..2\n"
        "Строка 2: яркость 150% вне диапазона 0-100%"
    )
    assert len(exc_info.value.diagnostics) == 2


def test_zero_leds_is_semantic_error_and_skips_range_checks():
    source = "leds 0;\nset 5 brightness 150%;\non all;\n"

    with pytest.raises(SemanticError) as exc_info:
        validate(source)

    assert [item.format() for item in exc_info.value.diagnostics] == [
        "Строка 1: количество светодиодов должно быть положительным",
        "Строка 2: яркость 150% вне диапазона 0-100%",
    ]


def test_valid_boundary_values():
    validate(
        "leds 1;\n"
        "set 0 color #FFFFFF;\n"
        "set 0 brightness 0%;\n"
        "set all brightness 100%;\n"
        "on 0;\n"
        "off all;\n"
        "wait 0ms;\n"
        f"wait {MAX_WAIT_MS}ms;\n"
        f"wait {MAX_WAIT_MS // 1000}s;\n"
        "wait 3600s;\n"
    )


def test_target_bounds_for_all_commands():
    source = (
        "leds 3;\n"
        "set 3 color #000000;\n"
        "set 4 brightness 50%;\n"
        "on 5;\n"
        "off 6;\n"
        "set all color #000000;\n"
        "on all;\n"
        "off all;\n"
    )

    with pytest.raises(SemanticError) as exc_info:
        validate(source)

    assert [item.message for item in exc_info.value.diagnostics] == [
        "индекс светодиода 3 вне диапазона 0..2",
        "индекс светодиода 4 вне диапазона 0..2",
        "индекс светодиода 5 вне диапазона 0..2",
        "индекс светодиода 6 вне диапазона 0..2",
    ]


def test_invalid_brightness_above_100():
    with pytest.raises(SemanticError) as exc_info:
        validate("leds 1;\n  set all brightness 101%;\n")
    assert str(exc_info.value) == (
        "Строка 2: яркость 101% вне диапазона 0-100%"
    )


@pytest.mark.parametrize(
    "source, message",
    [
        (
            f"leds 1; wait {MAX_WAIT_MS + 1}ms;",
            f"длительность {MAX_WAIT_MS + 1} мс превышает предел {MAX_WAIT_MS} мс",
        ),
        (
            f"leds 1; wait {MAX_WAIT_MS // 1000 + 1}s;",
            f"длительность {MAX_WAIT_MS + 1000} мс превышает предел {MAX_WAIT_MS} мс",
        ),
    ],
)
def test_duration_limit(source, message):
    with pytest.raises(SemanticError) as exc_info:
        validate(source)
    assert message in str(exc_info.value)


def test_repeat_zero_body_is_still_checked_and_nested_errors_are_collected():
    source = (
        "leds 2;\n"
        "repeat 0 {\n"
        "  set 9 brightness 200%;\n"
        "  repeat 5 {\n"
        "    wait 3601s;\n"
        "    on 7;\n"
        "  }\n"
        "}\n"
    )

    with pytest.raises(SemanticError) as exc_info:
        validate(source)

    assert [item.line for item in exc_info.value.diagnostics] == [3, 3, 5, 6]


def test_diagnostic_format_with_column():
    assert Diagnostic(4, "ошибка", 7).format() == "Строка 4, столбец 7: ошибка"
    assert Diagnostic(4, "ошибка").format() == "Строка 4: ошибка"


def test_prepare_program_rejects_semantic_error():
    with pytest.raises(SemanticError):
        prepare_program("leds 1; set 1 color #000000;")

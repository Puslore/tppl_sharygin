import pytest

from glow.main import (
    LedState,
    effective_color,
    effective_component,
    format_state_line,
    prepare_program,
    render_frame,
    simulate,
)


def run(source):
    return simulate(prepare_program(source))


def initial_lines(count):
    return [
        f"0ms: LED {index} off, color #000000, brightness 100%"
        for index in range(count)
    ]


def test_task_example_trace_and_total_time():
    source = (
        "leds 1;\n"
        "set 0 color #FF0000;\n"
        "on 0;\n"
        "wait 500ms;\n"
        "off 0;\n"
    )
    result = run(source)

    assert result.trace == initial_lines(1) + [
        "0ms: LED 0 off, color #FF0000, brightness 100%",
        "0ms: LED 0 on, color #FF0000, brightness 100%",
        "500ms: LED 0 off, color #FF0000, brightness 100%",
    ]
    assert result.elapsed_ms == 500
    assert result.states == (LedState(False, (255, 0, 0), 100),)


def test_set_does_not_turn_on_and_off_preserves_color_and_brightness():
    source = (
        "leds 1;\n"
        "set 0 color #123456;\n"
        "set 0 brightness 40%;\n"
        "on 0;\n"
        "off 0;\n"
        "on 0;\n"
    )
    result = run(source)

    assert result.trace == initial_lines(1) + [
        "0ms: LED 0 off, color #123456, brightness 100%",
        "0ms: LED 0 off, color #123456, brightness 40%",
        "0ms: LED 0 on, color #123456, brightness 40%",
        "0ms: LED 0 off, color #123456, brightness 40%",
        "0ms: LED 0 on, color #123456, brightness 40%",
    ]
    assert result.states == (LedState(True, (0x12, 0x34, 0x56), 40),)


def test_initial_state_is_off_black_and_brightness_100():
    result = run("leds 2;")
    assert result.trace == initial_lines(2)
    assert result.elapsed_ms == 0
    assert result.states == (LedState(), LedState())


def test_all_changes_every_led_at_one_moment_in_index_order():
    result = run(
        "leds 3;\n"
        "set all color #00AAFF;\n"
        "set all brightness 80%;\n"
        "on all;\n"
        "off all;\n"
    )

    assert result.trace == initial_lines(3) + [
        "0ms: LED 0 off, color #00AAFF, brightness 100%",
        "0ms: LED 1 off, color #00AAFF, brightness 100%",
        "0ms: LED 2 off, color #00AAFF, brightness 100%",
        "0ms: LED 0 off, color #00AAFF, brightness 80%",
        "0ms: LED 1 off, color #00AAFF, brightness 80%",
        "0ms: LED 2 off, color #00AAFF, brightness 80%",
        "0ms: LED 0 on, color #00AAFF, brightness 80%",
        "0ms: LED 1 on, color #00AAFF, brightness 80%",
        "0ms: LED 2 on, color #00AAFF, brightness 80%",
        "0ms: LED 0 off, color #00AAFF, brightness 80%",
        "0ms: LED 1 off, color #00AAFF, brightness 80%",
        "0ms: LED 2 off, color #00AAFF, brightness 80%",
    ]
    assert result.elapsed_ms == 0


def test_repeat_zero_does_not_execute_body():
    result = run(
        "leds 1;\n"
        "repeat 0 { set 0 color #FFFFFF; on 0; wait 5s; }\n"
        "wait 1ms;\n"
    )
    assert result.trace == initial_lines(1)
    assert result.elapsed_ms == 1
    assert result.states == (LedState(),)


def test_nested_repeats_and_time_accumulation():
    result = run(
        "leds 2;\n"
        "repeat 2 {\n"
        "  on 0;\n"
        "  wait 300ms;\n"
        "  off 0;\n"
        "  repeat 2 {\n"
        "    on 1;\n"
        "    wait 1s;\n"
        "    off 1;\n"
        "    wait 0ms;\n"
        "  }\n"
        "}\n"
    )

    assert result.elapsed_ms == 2 * (300 + 2 * (1000 + 0))
    assert len(result.trace) == 2 + 2 * (2 + 2 * 2)
    assert result.trace[:2] == initial_lines(2)
    assert result.trace[-4:] == [
        "2600ms: LED 1 on, color #000000, brightness 100%",
        "3600ms: LED 1 off, color #000000, brightness 100%",
        "3600ms: LED 1 on, color #000000, brightness 100%",
        "4600ms: LED 1 off, color #000000, brightness 100%",
    ]


def test_leds_more_than_eight_supported_in_simulation():
    result = run("leds 10; on 9;")
    assert len(result.states) == 10
    assert result.states[9].enabled is True
    assert result.trace == initial_lines(10) + [
        "0ms: LED 9 on, color #000000, brightness 100%"
    ]


def test_format_state_line():
    led = LedState(True, (1, 15, 255), 5)
    assert format_state_line(123, 4, led) == (
        "123ms: LED 4 on, color #010FFF, brightness 5%"
    )


def test_effective_component_rounds_up():
    assert effective_component(255, 100) == 255
    assert effective_component(255, 50) == 128
    assert effective_component(1, 50) == 1
    assert effective_component(1, 49) == 1
    assert effective_component(255, 0) == 0
    assert effective_component(255, 33) == 85
    assert effective_component(255, 31) == 80


def test_effective_color_depends_on_enabled_flag():
    assert effective_color(LedState(False, (255, 255, 255), 100)) == (0, 0, 0)
    assert effective_color(LedState(True, (255, 100, 1), 50)) == (128, 50, 1)
    assert effective_color(LedState(True, (255, 255, 255), 0)) == (0, 0, 0)


def test_render_frame_single_red_led_and_padding_to_eight():
    states = [LedState(True, (255, 0, 0), 100)]
    frame = render_frame(states)

    assert frame == "FFF0000" + "000000" * 7
    assert len(frame) == 49
    assert frame.startswith("F")
    assert "\n" not in frame


def test_render_frame_uses_effective_brightness_and_off_state():
    states = [
        LedState(True, (255, 0, 0), 50),
        LedState(False, (255, 255, 255), 100),
        LedState(True, (0, 128, 255), 0),
        LedState(True, (0, 255, 0), 100),
    ]
    frame = render_frame(states)

    assert frame == "F" + "800000" + "000000" + "000000" + "00FF00" + "000000" * 4


def test_render_frame_empty_list_is_all_off():
    assert render_frame([]) == "F" + "000000" * 8


def test_render_frame_rejects_more_than_eight_leds():
    with pytest.raises(ValueError, match="не более 8"):
        render_frame([LedState() for _ in range(9)])


def test_trace_contains_raw_color_not_effective_color():
    result = run("leds 1; set 0 color #FFFFFF; set 0 brightness 50%; on 0;")
    assert result.trace[-1] == "0ms: LED 0 on, color #FFFFFF, brightness 50%"
    assert render_frame(result.states)[1:] == "808080" + "000000" * 7

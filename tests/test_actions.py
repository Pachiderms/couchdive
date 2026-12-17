import pytest

from couchdive.agent.actions import Click, Done, ParseError, TypeText, parse_step
from couchdive.control.coords import model_to_screen


def test_parse_plain_json():
    s = parse_step('{"thought":"ouvrir","action":{"type":"click","element_id":3}}')
    assert isinstance(s.action, Click) and s.action.element_id == 3
    assert s.risky is False


def test_parse_fenced_and_chatter():
    raw = 'Voici :\n```json\n{"thought":"","risky":true,"action":{"type":"type","text":"é","submit":true}}\n```'
    s = parse_step(raw)
    assert isinstance(s.action, TypeText) and s.action.text == "é" and s.risky


def test_parse_done():
    assert isinstance(parse_step('{"action":{"type":"done","summary":"ok"}}').action, Done)


@pytest.mark.parametrize("raw", ["pas de json", '{"action":{"type":"fly"}}', "{cassé"])
def test_parse_errors(raw):
    with pytest.raises(ParseError):
        parse_step(raw)


def test_coords_norm1000():
    assert model_to_screen(500, 500, "norm1000", 1280, 720, 2560, 1440) == (1280, 720)
    assert model_to_screen(1000, 1000, "norm1000", 1280, 720, 2560, 1440) == (2559, 1439)


def test_coords_pixel_and_clamp():
    assert model_to_screen(640, 360, "pixel", 1280, 720, 2560, 1440) == (1280, 720)
    assert model_to_screen(-50, 9999, "pixel", 1280, 720, 2560, 1440) == (0, 1439)

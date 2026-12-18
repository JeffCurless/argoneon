"""Tests for the OLED driver (argoneonoled.py) using the real font/background files."""
import os

import pytest
from conftest import REPO_DIR

import argoneonoled as oled


@pytest.fixture(name="oled_env", autouse=True)
def fixture_oled_env(monkeypatch, fake_bus):
    """Use the repository's oled data files, a fake bus and a blank buffer."""
    monkeypatch.setattr(oled, "OLED_DATADIR", os.path.join(REPO_DIR, "oled") + os.sep)
    monkeypatch.setattr(oled, "bus", fake_bus)
    oled.oled_clearbuffer()
    return fake_bus


def pixel(x, y):
    """State of a pixel in the image buffer."""
    return (oled.oled_imagebuffer[oled.OLED_WD * (y >> 3) + x] >> (y & 7)) & 1


def lit_pixels():
    """Set of (x, y) pixels that are on."""
    return {(x, y) for x in range(oled.OLED_WD) for y in range(oled.OLED_HT) if pixel(x, y)}


def test_dimensions():
    """128x64 display, one bit per pixel."""
    assert oled.oled_getmaxX() == 128
    assert oled.oled_getmaxY() == 64
    assert len(oled.oled_imagebuffer) == 128 * 64 // 8


def test_clearbuffer():
    """Clear to off or on."""
    oled.oled_clearbuffer(1)
    assert set(oled.oled_imagebuffer) == {0xFF}
    oled.oled_clearbuffer(0)
    assert set(oled.oled_imagebuffer) == {0}


def test_writebuffer_sets_and_clears_pixels():
    """Individual pixels can be set, cleared and XORed."""
    oled.oled_writebuffer(5, 10, 1)
    assert lit_pixels() == {(5, 10)}
    oled.oled_writebuffer(5, 11, 1)
    oled.oled_writebuffer(5, 10, 0)
    assert lit_pixels() == {(5, 11)}
    oled.oled_writebuffer(5, 11, 1, mode=1)
    assert not lit_pixels()


def test_writebyterow_modes():
    """Replace, XOR and OR modes."""
    oled.oled_writebyterow(0, 0, 0x0F)
    assert oled.oled_imagebuffer[0] == 0x0F
    oled.oled_writebyterow(0, 0, 0xFF, 1)
    assert oled.oled_imagebuffer[0] == 0xF0
    oled.oled_writebyterow(0, 0, 0x01, 2)
    assert oled.oled_imagebuffer[0] == 0xF1
    oled.oled_writebyterow(1, 9, 0xAA)
    assert oled.oled_imagebuffer[128 + 1] == 0xAA


@pytest.mark.parametrize("x, y, wd, ht", [
    (0, 0, 8, 8), (10, 3, 5, 2), (10, 3, 5, 20), (100, 60, 4, 4), (24, 20, 3, 21),
    (0, 0, 128, 64), (7, 9, 1, 1)])
def test_drawfilledrectangle(x, y, wd, ht):
    """Exactly the pixels inside the rectangle are lit."""
    oled.oled_drawfilledrectangle(x, y, wd, ht)
    assert lit_pixels() == {(px, py) for px in range(x, x + wd) for py in range(y, y + ht)}


def test_loadbg_from_file():
    """Background files are loaded into the buffer."""
    oled.oled_loadbg("bgcpu")
    with open(os.path.join(REPO_DIR, "oled", "bgcpu.bin"), "rb") as file:
        expected = list(file.read())[:oled.OLED_BUFFERIZE]
    assert oled.oled_imagebuffer == expected


def test_loadbg_builtin_and_missing():
    """bgblack / bgwhite are built in; a missing file clears the buffer."""
    oled.oled_loadbg("bgwhite")
    assert set(oled.oled_imagebuffer) == {0xFF}
    oled.oled_loadbg("bgdoesnotexist")
    assert set(oled.oled_imagebuffer) == {0}
    oled.oled_clearbuffer(1)
    oled.oled_loadbg("bgblack")
    assert set(oled.oled_imagebuffer) == {0}


def test_loadbg_short_file(tmp_path, monkeypatch):
    """A short background file is padded with blank pixels."""
    (tmp_path / "bgshort.bin").write_bytes(bytes([0xFF] * 10))
    monkeypatch.setattr(oled, "OLED_DATADIR", str(tmp_path) + os.sep)
    oled.oled_clearbuffer(1)
    oled.oled_loadbg("bgshort")
    assert oled.oled_imagebuffer[:10] == [0xFF] * 10
    assert set(oled.oled_imagebuffer[10:]) == {0}
    assert len(oled.oled_imagebuffer) == oled.OLED_BUFFERIZE


def test_writetext_fast_and_slow_paths_agree():
    """Text on a page boundary (fast path) looks the same as text shifted down a pixel."""
    oled.oled_writetext("Hi 42%", 3, 8)
    aligned = lit_pixels()
    assert aligned
    oled.oled_clearbuffer()
    oled.oled_writetext("Hi 42%", 3, 9)
    assert lit_pixels() == {(x, y + 1) for x, y in aligned}


def test_writetext_sizes_and_clipping():
    """Each font size draws something; text off the edge is clipped, not an error."""
    for charwd in (6, 8, 12, 16, 24, 32, 48):
        oled.oled_clearbuffer()
        oled.oled_writetext("8", 0, 0, charwd)
        assert lit_pixels(), charwd
    oled.oled_clearbuffer()
    oled.oled_writetext("WWWWWWWWWWWWWWWWWWWWWWWWW", 120, 60)
    oled.oled_writetext("W", -20, 0)
    assert all(x < 128 and y < 64 for x, y in lit_pixels())


def test_writetext_missing_fonts(tmp_path, monkeypatch):
    """No font files: nothing is drawn."""
    monkeypatch.setattr(oled, "OLED_DATADIR", str(tmp_path) + os.sep)
    oled.oled_writetext("abc", 0, 0)
    assert not lit_pixels()


def test_writetext_unknown_size_uses_small_font():
    """A width with no font file falls back to the 8x6 font."""
    oled.oled_writetext("A", 0, 0, 10)
    fallback = lit_pixels()
    oled.oled_clearbuffer()
    oled.oled_writetext("A", 0, 0, 6)
    assert fallback == lit_pixels()


@pytest.mark.parametrize("alignmode, expected_x", [(0, 10), (1, 10 + (60 - 18) // 2),
                                                   (2, 10 + 60 - 18)])
def test_writetextaligned(alignmode, expected_x, monkeypatch):
    """Left, centered and right alignment within the box."""
    calls = []
    monkeypatch.setattr(oled, "oled_writetext", lambda *args: calls.append(args))
    oled.oled_writetextaligned("abc", 10, 5, 60, alignmode)
    assert calls == [("abc", expected_x, 5, 6, 0)]


def test_flushimage_sends_whole_buffer(oled_env):
    """The buffer is sent in 32x8 blocks, wrapped in display off/on."""
    oled.oled_imagebuffer[:] = list(range(256)) * 4
    oled.oled_flushimage()
    blocks = [entry for entry in oled_env.log if entry[0] == "write_i2c_block_data"]
    assert len(blocks) == (128 // 32) * (64 // 8)
    sent = {}
    for index, xoffset in enumerate(range(0, 128, 32)):
        for page in range(8):
            sent[(xoffset, page)] = blocks[index * 8 + page][3]
    assert sent[(32, 1)] == oled.oled_imagebuffer[128 + 32:128 + 64]
    commands = oled_env.writes(oled.ADDR_OLED)
    assert commands[0] == (0, 0xAE)
    assert commands[-1] == (0, 0xAF)


def test_flushimage_without_hiding(oled_env):
    """hidescreen=False leaves the display power alone."""
    oled.oled_flushimage(False)
    assert (0, 0xAE) not in oled_env.writes()


def test_power_inverse_fullwhite_commands(oled_env):
    """Single byte commands."""
    oled.oled_power(True)
    oled.oled_power(False)
    oled.oled_inverse(True)
    oled.oled_inverse(False)
    oled.oled_fullwhite(True)
    oled.oled_fullwhite(False)
    assert oled_env.writes() == [(0, 0xAF), (0, 0xAE), (0, 0xA7), (0, 0xA6),
                                 (0, 0xA5), (0, 0xA4)]


def test_reset_and_fill(oled_env):
    """Reset sends the addressing setup; fill clears and flushes."""
    oled.oled_reset()
    assert [value for _, value in oled_env.writes()] == [
        0x20, 0x1, 0x21, 0, 127, 0x22, 0, 7, 0x20, 0x2, 0xB0, 0x40]
    oled.oled_imagebuffer[5] = 3
    oled.oled_fill(0)
    assert set(oled.oled_imagebuffer) == {0}


def test_i2c_errors_are_ignored(oled_env):
    """A missing display does not raise."""
    oled_env.fail = True
    oled.oled_power(True)
    oled.oled_reset()
    oled.oled_flushimage()
    oled.oled_flushblock(0, 0)

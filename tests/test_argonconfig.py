"""Tests for argonconfig.py, argonlogging.py and version.py."""
import configparser
import logging
import re

import argonconfig
import argonlogging
import version


def test_version_is_a_date():
    """The version is a YYYY.MM.DD date string."""
    assert re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", version.ARGON_VERSION)


def test_missing_config_file_is_created_with_defaults(config_file):
    """With no config file, defaults are returned and written out."""
    config = argonconfig.loadConfigAndDefaults()
    assert config_file.exists()
    assert config['General']['temperature'] == 'C'
    assert config['General']['debug'] == 'N'
    assert config['OLED']['screenduration'] == '40'
    assert config['OLED']['screensaver'] == '30'
    assert config['OLED']['screenlist'] == 'clock cpu storage bandwidth raid ram temp ip'
    assert config['OLED']['enabled'] == 'Y'
    assert dict(config['CPUFan']) == argonconfig.CPUFAN_DEFAULTS
    assert dict(config['HDDFan']) == argonconfig.HDDFAN_DEFAULTS

    written = configparser.ConfigParser()
    written.read(config_file)
    assert dict(written['HDDFan']) == argonconfig.HDDFAN_DEFAULTS


def test_hdd_defaults_match_readme():
    """The HDD fan defaults are the documented ones (50.0 = 50, no duplicate keys)."""
    assert argonconfig.HDDFAN_DEFAULTS == {'40.0': '25', '44.0': '30', '46.0': '35',
                                           '48.0': '40', '50.0': '50', '52.0': '55',
                                           '54.0': '60', '60.0': '100'}


def test_existing_values_are_kept_and_gaps_filled(config_file):
    """Values in the file win; missing keys get defaults; the file is not rewritten."""
    original = ("[General]\ntemperature = F\n\n[OLED]\nscreenlist = clock ip\n\n"
                "[CPUFan]\n50.0 = 10\n")
    config_file.write_text(original)
    config = argonconfig.loadConfigAndDefaults()
    assert config['General']['temperature'] == 'F'
    assert config['General']['debug'] == 'N'
    assert config['OLED']['screenlist'] == 'clock ip'
    assert config['OLED']['enabled'] == 'Y'
    # Fan tables are never merged with the defaults
    assert dict(config['CPUFan']) == {'50.0': '10'}
    assert dict(config['HDDFan']) == argonconfig.HDDFAN_DEFAULTS
    assert config_file.read_text() == original


def test_corrupt_config_is_logged_not_fatal(config_file, caplog):
    """A file that is not valid INI logs an error, and defaults are used."""
    config_file.write_text("this is not an ini file\n")
    with caplog.at_level(logging.ERROR):
        config = argonconfig.loadConfigAndDefaults()
    assert config['General']['temperature'] == 'C'
    assert "Error processing configuration file" in caplog.text


def test_unwritable_config_is_logged_not_fatal(tmp_path, monkeypatch, caplog):
    """If the config file cannot be created (e.g. not root), defaults are still returned."""
    monkeypatch.setattr(argonconfig, "CONFIG_FILE", str(tmp_path / "missing" / "dir.conf"))
    with caplog.at_level(logging.ERROR):
        config = argonconfig.loadConfigAndDefaults()
    assert config['General']['debug'] == 'N'
    assert "Unable to write configuration file" in caplog.text


def test_section_loaders(config_file):
    """The convenience loaders return the matching section/value."""
    config_file.write_text("[General]\ntemperature = F\ndebug = Y\n"
                           "[OLED]\nenabled = N\n[HDDFan]\n30.0 = 20\n")
    assert dict(argonconfig.loadCPUFanConfig()) == argonconfig.CPUFAN_DEFAULTS
    assert dict(argonconfig.loadHDDFanConfig()) == {'30.0': '20'}
    assert argonconfig.loadOLEDConfig()['enabled'] == 'N'
    assert argonconfig.loadTempConfig() == 'F'
    assert argonconfig.loadDebugMode() is True


def test_debug_mode_only_for_y(config_file):
    """Only 'Y' enables debugging."""
    for value, expected in (('Y', True), ('N', False), ('yes', False), ('y', False)):
        config_file.write_text(f"[General]\ndebug = {value}\n")
        assert argonconfig.loadDebugMode() is expected


def test_set_defaults_on_empty_config():
    """The section default helpers create the sections."""
    config = configparser.ConfigParser()
    argonconfig.setGeneralDefaults(config)
    argonconfig.setOLEDDefaults(config)
    assert dict(config['General']) == argonconfig.GENERAL_DEFAULTS
    assert dict(config['OLED']) == argonconfig.OLED_DEFAULTS


def test_enable_logging(monkeypatch):
    """enableLogging configures the log file and level."""
    calls = []
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: calls.append(kwargs))
    argonlogging.enableLogging(True)
    argonlogging.enableLogging()
    assert calls[0]['level'] == logging.DEBUG
    assert calls[1]['level'] == logging.INFO
    assert calls[0]['filename'] == argonlogging.LOGGING_FILE
    assert calls[0]['filemode'] == 'a'


def test_log_helpers(caplog):
    """Each helper logs at its level."""
    with caplog.at_level(logging.DEBUG):
        argonlogging.logDebug("d")
        argonlogging.logInfo("i")
        argonlogging.logWarning("w")
        argonlogging.logError("e")
    assert [(r.levelname, r.message) for r in caplog.records] == [
        ("DEBUG", "d"), ("INFO", "i"), ("WARNING", "w"), ("ERROR", "e")]

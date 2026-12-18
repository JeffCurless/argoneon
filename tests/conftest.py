"""
Shared pytest setup.  The hardware modules are replaced with fakes before any of the
scripts are imported, and nothing touches /etc, /var/log or /tmp/fanspeed.txt.
"""
import importlib.util
import os
import sys

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(TESTS_DIR)
sys.path.insert(0, REPO_DIR)
sys.path.insert(0, TESTS_DIR)

# pylint: disable=wrong-import-position
import fakes

fakes.install_hardware_fakes()

import argonconfig
import argonlogging
import argonsysinfo


def load_script(name, filename):
    """Import a script whose file name is not a valid module name (e.g. argon-status.py)."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO_DIR, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def isolate_files(tmp_path, monkeypatch):
    """Redirect every file the scripts write to the test's temporary directory."""
    monkeypatch.setattr(argonconfig, "CONFIG_FILE", str(tmp_path / "argoneon.conf"))
    monkeypatch.setattr(argonlogging, "LOGGING_FILE", str(tmp_path / "argoneon.log"))
    monkeypatch.setattr(argonsysinfo, "FANSPEED_FILE", tmp_path / "fanspeed.txt")


@pytest.fixture
def config_file(tmp_path):
    """Path of the (redirected) configuration file; write to it to configure a test."""
    return tmp_path / "argoneon.conf"


@pytest.fixture
def argon_status():
    """The argon-status.py script as a module."""
    return load_script("argon_status", "argon-status.py")


@pytest.fixture
def fake_bus():
    """A fresh fake I2C bus."""
    return fakes.FakeBus()

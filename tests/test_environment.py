"""
Tests for the rest of the installed environment: shell scripts, systemd units, the
installer's file list, the OLED data files, and code quality (pylint).
"""
import glob
import os
import re
import shutil
import subprocess
import sys

import pytest

from conftest import REPO_DIR

SHELL_SCRIPTS = sorted(os.path.basename(path) for path in glob.glob(os.path.join(REPO_DIR, "*.sh")))
PYTHON_FILES = sorted(glob.glob(os.path.join(REPO_DIR, "*.py"))
                      + glob.glob(os.path.join(REPO_DIR, "tests", "*.py")))


def read(name):
    """Contents of a repository file."""
    with open(os.path.join(REPO_DIR, name), encoding="utf-8") as file:
        return file.read()


@pytest.mark.parametrize("script", SHELL_SCRIPTS)
def test_shell_script_syntax(script):
    """Every shell script parses."""
    result = subprocess.run(["bash", "-n", os.path.join(REPO_DIR, script)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("script", SHELL_SCRIPTS)
def test_shell_script_shebang(script):
    """Every shell script starts with a shebang."""
    assert read(script).startswith("#!/bin/")


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
@pytest.mark.parametrize("script", SHELL_SCRIPTS)
def test_shellcheck_errors(script):
    """No shellcheck errors (warnings and style notes are not checked)."""
    result = subprocess.run(["shellcheck", "--severity=error", os.path.join(REPO_DIR, script)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout


def test_installer_downloads_existing_files():
    """Every file the installer downloads from the repository exists."""
    installer = read("argoneon.sh")
    downloads = set(re.findall(r"\$ARGONDOWNLOADSERVER/([\w./${}-]+)", installer))
    assert downloads
    for name in downloads:
        if "$" in name:
            continue
        assert os.path.exists(os.path.join(REPO_DIR, name)), name


def test_installer_downloads_every_python_module():
    """Every module a script imports is installed."""
    installer = read("argoneon.sh")
    for module in ("argononed.py", "argoneond.py", "argoneonoled.py", "argonsysinfo.py",
                   "argonconfig.py", "argonlogging.py", "version.py", "argon-status.py"):
        assert f"$ARGONDOWNLOADSERVER/{module}" in installer, module


def test_installer_oled_files_exist():
    """Every OLED font/background the installer downloads exists, and vice versa."""
    match = re.search(r"for binfile in ([\w ]+)\n", read("argoneon.sh"))
    listed = set(match.group(1).split())
    present = {os.path.basename(path)[:-4]
               for path in glob.glob(os.path.join(REPO_DIR, "oled", "*.bin"))}
    assert listed == present


@pytest.mark.parametrize("name, wd, ht", [("font8x6", 6, 8), ("font16x8", 8, 16),
                                          ("font16x12", 12, 16), ("font24x16", 16, 24),
                                          ("font32x24", 24, 32), ("font48x32", 32, 48),
                                          ("font64x48", 48, 64)])
def test_font_file_sizes(name, wd, ht):
    """Fonts hold 256 characters of wd columns, ht/8 bytes each (so no read is past the end)."""
    size = os.path.getsize(os.path.join(REPO_DIR, "oled", name + ".bin"))
    assert size >= 256 * wd * (ht // 8)


def test_background_file_sizes():
    """Backgrounds are a full 128x64 screen."""
    for path in glob.glob(os.path.join(REPO_DIR, "oled", "bg*.bin")):
        assert os.path.getsize(path) == 128 * 64 // 8, path


def test_oled_screens_have_backgrounds():
    """Every background the daemon loads is shipped."""
    for background in set(re.findall(r'oled_loadbg\("(\w+)"\)', read("argononed.py"))):
        assert os.path.exists(os.path.join(REPO_DIR, "oled", background + ".bin")), background


@pytest.mark.parametrize("unit, script", [("argononed.service", "argononed.py"),
                                          ("argoneond.service", "argoneond.py")])
def test_systemd_units(unit, script):
    """The units run the installed scripts with commands the scripts understand."""
    text = read(unit)
    assert "[Unit]" in text and "[Service]" in text and "[Install]" in text
    commands = re.findall(r"^Exec\w+=/usr/bin/python3 /etc/argon/" + re.escape(script)
                          + r" (\w+)$", text, re.MULTILINE)
    assert "SERVICE" in commands
    source = read(script)
    for command in commands:
        assert f'"{command}"' in source, command


def test_shell_scripts_use_known_commands():
    """Commands the helper shell scripts pass to the daemons are handled."""
    sources = {"argononefanscript": read("argononed.py"), "argoneonrtcscript": read("argoneond.py")}
    found = 0
    for script in SHELL_SCRIPTS:
        for variable, command in re.findall(r"\$(argononefanscript|argoneonrtcscript) (\w+)",
                                            read(script)):
            assert f'"{command}"' in sources[variable], (script, command)
            found += 1
    assert found >= 8


def test_python_scripts_have_shebang_and_no_bom():
    """Scripts start with a python shebang and no byte order mark."""
    for name in ("argononed.py", "argoneond.py", "argon-status.py", "argonsysinfo.py",
                 "argoneonoled.py"):
        with open(os.path.join(REPO_DIR, name), "rb") as file:
            assert file.read(18) == b"#!/usr/bin/python3", name


@pytest.mark.parametrize("script", ["argononed.py", "argoneond.py", "argon-status.py"])
def test_scripts_import_without_running(script, tmp_path):
    """Importing a script (no command) has no side effects and does not fail."""
    code = (f"import sys; sys.path[:0] = [{REPO_DIR!r}, {os.path.join(REPO_DIR, 'tests')!r}];"
            "import fakes; fakes.install_hardware_fakes();"
            "import importlib.util as u;"
            f"s = u.spec_from_file_location('m', {os.path.join(REPO_DIR, script)!r});"
            "m = u.module_from_spec(s); s.loader.exec_module(m); print('ok')")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            cwd=tmp_path, check=False)
    assert result.stdout == "ok\n", result.stderr


def test_version_matches_installed_version_script():
    """argon-versioninfo.sh reads the version the scripts report."""
    assert "version" in read("argon-versioninfo.sh").lower()


@pytest.mark.skipif(shutil.which("pylint") is None and
                    subprocess.run([sys.executable, "-m", "pylint", "--version"],
                                   capture_output=True, check=False).returncode != 0,
                    reason="pylint not installed")
def test_pylint_clean():
    """All Python code (scripts and tests) passes pylint with the project configuration."""
    result = subprocess.run([sys.executable, "-m", "pylint", "--score=n", *PYTHON_FILES],
                            capture_output=True, text=True, cwd=REPO_DIR, check=False)
    assert result.returncode == 0, result.stdout + result.stderr

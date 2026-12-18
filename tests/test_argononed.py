"""Tests for the fan, power button and OLED display daemon (argononed.py)."""
import datetime
import logging

import pytest
import fakes
from fakes import FakeQueue, RecordingOled

import argononed


class StopLoop(Exception):
    """Raised by fakes to break out of the daemon's infinite loops."""


@pytest.fixture(name="bus")
def fixture_bus(monkeypatch, fake_bus):
    """The fan controller bus."""
    monkeypatch.setattr(argononed, "bus", fake_bus)
    return fake_bus


@pytest.fixture(name="sleeps")
def fixture_sleeps(monkeypatch):
    """Record sleeps instead of sleeping."""
    calls = []
    monkeypatch.setattr(argononed.time, "sleep", calls.append)
    return calls


@pytest.fixture(name="screen")
def fixture_screen(monkeypatch):
    """A recording OLED, with canned system information for every screen."""
    recorder = RecordingOled()
    monkeypatch.setattr(argononed, "oled", recorder)
    canned = {
        "argonsysinfo_listcpuusage": lambda *args: [
            {"title": "cpu0", "value": 12}, {"title": "cpu1", "value": 99},
            {"title": "cpu2", "value": 50}, {"title": "cpu3", "value": 1},
            {"title": "cpu4", "value": 0}],
        "argonsysinfo_listhddusage": lambda: {
            "sda": {"total": 1953514584, "used": 1, "percent": 45.6},
            "averyverylongdisk": {"total": 5000, "used": 1, "percent": 3.0}},
        "argonsysinfo_diskusage": lambda: [{"disk": "sda", "readsector": 1000,
                                           "writesector": 2000}],
        "argonsysinfo_listraid": lambda: {"hddlist": [], "raidlist": [
            {"title": "md0", "value": "raid1", "info": {
                "size": 1953382464, "state": "clean, checking", "resync": "12% complete",
                "active": 2, "devices": 2, "working": 2, "failed": 0}}]},
        "argonsysinfo_getram": lambda: {"percent": "42", "gb": "8"},
        "argonsysinfo_gethddtemp": lambda: {"sda": 38.5, "sdb": 44.25},
        "argonsysinfo_getcputemp": lambda: 51.234,
        "argonsysinfo_getipList": lambda: [("eth0", "192.168.1.2"), ("wlan0", "10.0.0.7")],
    }
    for name, value in canned.items():
        monkeypatch.setattr(argononed, name, value)
    monkeypatch.setattr(argononed.time, "sleep", lambda seconds: None)
    return recorder


def test_bus_and_constants():
    """Fan controller address and power button pin."""
    assert argononed.ADDR_FAN == 0x1a
    assert argononed.PIN_SHUTDOWN == 4
    assert argononed.OLED_ENABLED


@pytest.mark.parametrize("pulsetime, action", [
    (1, None), (2, "REBOOT"), (3, "REBOOT"), (4, "SHUTDOWN"), (5, "SHUTDOWN"),
    (6, "OLEDSWITCH"), (7, "OLEDSWITCH"), (8, None), (100, None)])
def test_pulse_action(pulsetime, action):
    """Pulse width in 10ms units selects the action."""
    assert argononed.pulseAction(pulsetime) == action


def test_shutdown_check(monkeypatch, sleeps):
    """Pulses are measured, and the matching command or message issued."""
    assert sleeps == []
    gpio = argononed.GPIO
    pulses = [6, 2, 4, 9]   # 10ms samples the pin stays high after the first one
    state = {"remaining": 0}

    def wait_for_edge(pin, edge):
        assert (pin, edge) == (argononed.PIN_SHUTDOWN, gpio.RISING)
        if not pulses:
            raise StopLoop
        state["remaining"] = pulses.pop(0) - 1

    def read_pin(pin):
        assert pin == argononed.PIN_SHUTDOWN
        state["remaining"] -= 1
        return gpio.HIGH if state["remaining"] >= 0 else gpio.LOW

    commands = []
    monkeypatch.setattr(gpio, "wait_for_edge", wait_for_edge)
    monkeypatch.setattr(gpio, "input", read_pin)
    monkeypatch.setattr(argononed.os, "system", commands.append)
    queue = FakeQueue([])
    with pytest.raises(StopLoop):
        argononed.shutdown_check(queue)
    assert commands == ["reboot", "shutdown now -h"]
    assert queue.messages == ["OLEDSWITCH", "OLEDSTOP", "OLEDSTOP"]


def test_setup_gpio():
    """The button pin is an input with a pull down."""
    gpio = argononed.GPIO
    fakes.GPIO_CALLS.clear()
    argononed.setupGPIO()
    assert ("setmode", (gpio.BCM,), {}) in fakes.GPIO_CALLS
    assert ("setup", (4, gpio.IN), {"pull_up_down": gpio.PUD_DOWN}) in fakes.GPIO_CALLS


@pytest.mark.parametrize("temp, speed", [
    (20, 0), (54.9, 0), (55, 30), (59, 30), (60, 55), (64.9, 55), (65, 100), (90, 100)])
def test_get_fanspeed(temp, speed):
    """Highest threshold reached wins."""
    assert argononed.get_fanspeed(temp, {'55.0': '30', '60.0': '55', '65.0': '100'}) == speed


def test_get_fanspeed_empty_table():
    """No thresholds, fan off."""
    assert argononed.get_fanspeed(80, {}) == 0


def set_temps(monkeypatch, cpu, hdd):
    """Fix the temperatures setFanSpeed sees."""
    monkeypatch.setattr(argononed, "argonsysinfo_getcputemp", lambda: cpu)
    monkeypatch.setattr(argononed, "argonsysinfo_getmaxhddtemp", lambda: hdd)


def test_set_fan_speed_from_temperatures(monkeypatch, bus, sleeps):
    """The higher of the CPU and HDD speeds is used, with a spin up first."""
    set_temps(monkeypatch, 61, 47)
    assert argononed.setFanSpeed() == 55
    assert bus.log == [("write_byte", 0x1a, 100), ("write_byte", 0x1a, 55)]
    assert sleeps == [1]
    assert argononed.argonsysinfo_getCurrentFanSpeed() == 55

    set_temps(monkeypatch, 40, 54)
    assert argononed.setFanSpeed() == 60
    assert argononed.argonsysinfo_getCurrentFanSpeed() == 60


def test_set_fan_speed_unchanged_does_not_write(monkeypatch, bus, sleeps):
    """No write if the speed does not change."""
    argononed.argonsysinfo_recordCurrentFanSpeed(30)
    set_temps(monkeypatch, 56, 0)
    assert argononed.setFanSpeed() == 30
    assert bus.log == []
    assert sleeps == []


def test_set_fan_speed_lowering_is_delayed(monkeypatch, bus, sleeps):
    """Lowering the speed waits 30s unless instantaneous."""
    argononed.argonsysinfo_recordCurrentFanSpeed(100)
    set_temps(monkeypatch, 0, 0)
    assert argononed.setFanSpeed(instantaneous=False) == 0
    assert sleeps == [30]
    assert bus.log == [("write_byte", 0x1a, 0)]


def test_set_fan_speed_override_and_clamp(bus, sleeps):
    """Overrides are always written, and clamped to 0..100."""
    assert argononed.setFanSpeed(overrideSpeed=150) == 100
    assert argononed.setFanSpeed(overrideSpeed=100) == 100
    assert argononed.setFanSpeed(overrideSpeed=-5) == 0
    assert [entry[2] for entry in bus.log] == [100, 100, 100, 100, 0]
    assert sleeps == [1, 1]


def test_fan_off_and_flat_out(bus, sleeps):
    """Helpers for 0% and 100%."""
    assert sleeps == []
    argononed.setFanFlatOut()
    argononed.setFanOff()
    assert bus.log[-1] == ("write_byte", 0x1a, 0)
    assert argononed.argonsysinfo_getCurrentFanSpeed() == 0


def test_set_fan_speed_i2c_error(bus, sleeps, caplog):
    """An I2C failure is logged and the previous speed returned."""
    assert sleeps == []
    argononed.argonsysinfo_recordCurrentFanSpeed(30)
    bus.fail = True
    with caplog.at_level(logging.ERROR):
        assert argononed.setFanSpeed(overrideSpeed=80) == 30
    assert "Error trying to update fan speed" in caplog.text
    assert argononed.argonsysinfo_getCurrentFanSpeed() == 30


def test_temp_check_loop(monkeypatch, bus):
    """Starts with the fan off, then adjusts once a minute."""
    set_temps(monkeypatch, 70, 0)
    calls = []

    def sleep(seconds):
        calls.append(seconds)
        if seconds == 60:
            raise StopLoop

    monkeypatch.setattr(argononed.time, "sleep", sleep)
    with pytest.raises(StopLoop):
        argononed.temp_check()
    assert [entry[2] for entry in bus.log] == [0, 100, 100]
    assert calls == [1, 60]


@pytest.mark.parametrize("value, scale, expected", [
    (51.234, "C", "51.2"), (5.5, "C", "5.5"), (51.234, "F", "124.2"), (0, "F", "32.0")])
def test_format_temperature(value, scale, expected):
    """Truncated to fit the display."""
    assert argononed.formatTemperature(value, scale) == expected


@pytest.mark.parametrize("state, status", [
    ("clean", "Clean"), ("active, degraded", "Degraded"),
    ("clean, degraded, recovering", "Recovering"), ("a, b, c, d", "C")])
def test_raid_status(state, status):
    """The most relevant part of the state is shown."""
    assert argononed.raidStatus(state) == status


def renderer(temperature="C"):
    """A ScreenRenderer (needs the screen fixture)."""
    return argononed.ScreenRenderer(temperature)


def test_draw_cpu_pages(screen):
    """Four cores per page, the rest on the next."""
    draw = renderer()
    assert draw.draw("cpu")
    assert screen.text() == ["cpu0: 12%", "cpu1: 99%", "cpu2: 50%", "cpu3: 1%"]
    assert screen.calls[0] == ("oled_getmaxX", (), {})
    assert ("oled_loadbg", ("bgcpu",), {}) in screen.calls
    bars = [call[1] for call in screen.calls if call[0] == "oled_drawfilledrectangle"]
    assert bars[1] == (54, 28, int(70 * 99 / 100), 2)
    screen.calls.clear()
    assert draw.draw("cpu")
    assert screen.text() == ["cpu4: 0%"]
    assert not draw.curlist


def test_draw_storage(screen):
    """Size, percent used and (truncated) name per disk."""
    assert renderer().draw("storage")
    assert screen.text() == ["2TB", "45%", "sda", "5MB", "3%", "averyver"]


def test_draw_bandwidth(screen, monkeypatch):
    """KB/s from the sector counts since the previous sample."""
    clock = iter([0, 2_000_000_000])
    monkeypatch.setattr(argononed.time, "clock_gettime_ns", lambda clockid: next(clock))
    draw = renderer()
    monkeypatch.setattr(argononed, "argonsysinfo_diskusage", lambda: [
        {"disk": "sda", "readsector": 1000 + 4096, "writesector": 2000 + 8192}])
    assert draw.draw("bandwidth")
    assert screen.text() == ["BANDWIDTH", "Write", "Read", "Device", "2MB", "1MB", "sda"]


def test_draw_raid(screen):
    """Array name, type, size, status and device counts."""
    assert renderer().draw("raid")
    assert screen.text() == ["md0", "raid1", "2TB", "Checking", "Progess: 12%",
                             "Active:2/2", "Working:2/2", "Failed:0/2"]


def test_draw_raid_rebuild_label(screen, monkeypatch):
    """A rebuilding (not checking) array says Rebuild."""
    monkeypatch.setattr(argononed, "argonsysinfo_listraid", lambda: {"raidlist": [
        {"title": "md1", "value": "raid5", "info": {
            "size": 1024, "state": "active, degraded, recovering", "resync": "5% complete",
            "active": 2, "devices": 3, "working": 3, "failed": 1}}]})
    assert renderer().draw("raid")
    assert "Rebuild: 5%" in screen.text()


def test_draw_ram(screen):
    """Free percent and total."""
    assert renderer().draw("ram")
    assert screen.text() == ["42%", "of", "8GB"]


def test_draw_temp_with_disks(screen):
    """CPU and disk min/max, bar from the hottest."""
    assert renderer().draw("temp")
    degree = chr(167)
    assert screen.text() == ["CPU: 51.2" + degree + "C", "HDD MIN:", "     38.5" + degree + "C",
                             "HDD MAX:", "     44.2" + degree + "C"]
    tempbar = [call[1] for call in screen.calls if call[0] == "oled_drawfilledrectangle"][0]
    barht = int(21 * (51.234 - 40) / 40)
    assert tempbar == (24, 20 + 21 - barht, 3, barht, 2)


def test_draw_temp_cpu_only_fahrenheit(screen, monkeypatch):
    """Without disk temperatures only the CPU is shown; bar is clamped."""
    monkeypatch.setattr(argononed, "argonsysinfo_gethddtemp", dict)
    monkeypatch.setattr(argononed, "argonsysinfo_getcputemp", lambda: 95.0)
    assert renderer("F").draw("temp")
    assert screen.text() == ["203.0" + chr(167) + "F"]
    tempbar = [call[1] for call in screen.calls if call[0] == "oled_drawfilledrectangle"][0]
    assert tempbar == (24, 20, 3, 21, 2)


def test_draw_ip_pages(screen):
    """One interface per page."""
    draw = renderer()
    assert draw.draw("ip")
    assert screen.text() == ["eth0", "192.168.1.2"]
    assert draw.draw("ip")
    assert screen.text()[2:] == ["wlan0", "10.0.0.7"]


def test_draw_clock(screen, monkeypatch):
    """Month/day, weekday and zero padded time."""
    class FixedDateTime(datetime.datetime):
        """datetime with a fixed now()."""
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime(2026, 3, 7, 9, 5)

    monkeypatch.setattr(argononed.datetime, "datetime", FixedDateTime)
    assert renderer().draw("clock")
    assert screen.text() == ["MAR 7", "Sat", "09:05"]
    screen.calls.clear()
    assert renderer().draw("unknown-screen-name")
    assert screen.text() == ["MAR 7", "Sat", "09:05"]


@pytest.mark.parametrize("name, func", [
    ("cpu", "argonsysinfo_listcpuusage"), ("storage", "argonsysinfo_listhddusage"),
    ("raid", "argonsysinfo_listraid"), ("ip", "argonsysinfo_getipList")])
def test_draw_nothing_to_show(screen, monkeypatch, name, func):
    """Screens with no data report that nothing was drawn."""
    empty = {"argonsysinfo_listraid": lambda: {"raidlist": [], "hddlist": []},
             "argonsysinfo_listhddusage": dict}.get(func, lambda *args: [])
    monkeypatch.setattr(argononed, func, empty)
    assert not renderer().draw(name)
    assert screen.text() == []


def test_draw_bandwidth_nothing_to_show(screen, monkeypatch):
    """No disks, no bandwidth screen."""
    monkeypatch.setattr(argononed, "argonsysinfo_diskusage", list)
    assert not renderer().draw("bandwidth")
    assert screen.text() == []


def test_draw_error_is_logged(screen, monkeypatch, caplog):
    """A failure gathering data is logged, and the screen skipped."""
    def fail():
        raise OSError("no meminfo")
    monkeypatch.setattr(argononed, "argonsysinfo_getram", fail)
    draw = renderer()
    draw.curlist = ["stale"]
    with caplog.at_level(logging.ERROR):
        assert not draw.draw("ram")
    assert "RAM display: no meminfo" in caplog.text
    assert not draw.curlist
    assert screen.text() == []


def test_screensaver(screen):
    """Blanks the screen once, after the timeout."""
    saver = argononed.ScreenSaver(3)
    saver.tick()
    saver.tick()
    assert not saver.active
    saver.tick()
    assert saver.active
    saver.tick()
    assert screen.names() == ["oled_fill", "oled_reset", "oled_power"]
    saver.reset()
    assert not saver.active
    assert saver.counter == 0


def test_load_display_settings(config_file):
    """Screen saver, duration and screens from the config."""
    config_file.write_text('[OLED]\nscreensaver = 15\nscreenduration = 5\n'
                           'screenlist = "clock ram"\nenabled = Y\n')
    assert argononed.loadDisplaySettings() == (15, 5, ["clock", "ram"])
    config_file.write_text('[OLED]\nenabled = N\n')
    assert argononed.loadDisplaySettings()[2] == []


@pytest.mark.usefixtures("screen")
def test_wait_for_event_messages():
    """Button messages end the wait immediately."""
    saver = argononed.ScreenSaver(100)
    draw = renderer()
    assert argononed.waitForEvent(FakeQueue(["OLEDSWITCH"]), 30, saver, draw) == "OLEDSWITCH"
    assert argononed.waitForEvent(FakeQueue(["OLEDSTOP"]), 30, saver, draw) == "OLEDSTOP"
    assert argononed.waitForEvent(FakeQueue(["junk", "OLEDSTOP"]), 30, saver, draw) == "OLEDSTOP"
    assert saver.counter == 1


def test_wait_for_event_timeout_and_refresh(screen):
    """Times out after the screen duration; refreshes every minute when manual."""
    draw = renderer()
    saver = argononed.ScreenSaver(1000)
    assert argononed.waitForEvent(FakeQueue([]), 5, saver, draw) == "TIMEOUT"
    assert saver.counter == 5
    assert len(draw.cpuusagelist) == 5
    assert argononed.waitForEvent(FakeQueue([]), 0, saver, draw) == "REFRESH"
    assert saver.counter == 65
    assert screen.names().count("oled_fill") == 0


def test_wait_for_event_screensaver_suppresses_refresh(screen):
    """Once the screen saver is on, data is not refreshed (the wait continues)."""
    saver = argononed.ScreenSaver(10)
    assert argononed.waitForEvent(FakeQueue([]), 70, saver, renderer()) == "TIMEOUT"
    assert saver.active
    assert screen.names().count("oled_fill") == 1


def write_oled_config(config_file, screens, duration=30):
    """Configure the display."""
    config_file.write_text(f"[General]\ntemperature = C\n[OLED]\nscreenlist = {screens}\n"
                           f"screenduration = {duration}\nscreensaver = 120\nenabled = Y\n")


def screens_shown(recorder):
    """Background of each flushed screen, in order."""
    shown = []
    background = None
    for name, args, _ in recorder.calls:
        if name == "oled_loadbg":
            background = args[0]
        elif name == "oled_clearbuffer":
            background = "bandwidth"
        elif name == "oled_flushimage":
            shown.append(background)
    return shown


def test_display_loop_cycles_screens(screen, config_file, monkeypatch):
    """Screens are shown in order, with pages, until stopped."""
    write_oled_config(config_file, "ram ip clock")
    events = iter(["TIMEOUT", "TIMEOUT", "OLEDSWITCH", "TIMEOUT", "OLEDSTOP"])
    monkeypatch.setattr(argononed, "waitForEvent", lambda *args: next(events))
    argononed.display_loop(FakeQueue([]))
    assert screens_shown(screen) == ["bgram", "bgip", "bgip", "bgtime", "bgram"]
    assert screen.names()[-2:] == ["oled_fill", "oled_reset"]


def test_display_loop_skips_empty_screens(screen, config_file, monkeypatch):
    """A screen with nothing to show moves straight to the next."""
    monkeypatch.setattr(argononed, "argonsysinfo_listraid", lambda: {"raidlist": []})
    write_oled_config(config_file, "raid ram")
    events = iter(["OLEDSTOP"])
    monkeypatch.setattr(argononed, "waitForEvent", lambda *args: next(events))
    argononed.display_loop(FakeQueue([]))
    assert screens_shown(screen) == ["bgram"]


def test_display_loop_refresh_stays_on_screen(screen, config_file, monkeypatch):
    """A refresh redraws the same screen, without hiding it while updating."""
    write_oled_config(config_file, "ram clock", duration=0)
    events = iter(["REFRESH", "REFRESH", "OLEDSTOP"])
    monkeypatch.setattr(argononed, "waitForEvent", lambda *args: next(events))
    argononed.display_loop(FakeQueue([]))
    assert screens_shown(screen) == ["bgram"] * 3
    flushes = [call[1] for call in screen.calls if call[0] == "oled_flushimage"]
    assert flushes == [(True,), (False,), (False,)]


def test_display_loop_disabled(screen, config_file):
    """A disabled display is just blanked."""
    config_file.write_text("[OLED]\nenabled = N\n")
    argononed.display_loop(FakeQueue([]))
    assert screen.names() == ["oled_getmaxX", "oled_fill", "oled_reset"]


def test_display_defaultimg(screen):
    """Blank screen."""
    argononed.display_defaultimg()
    assert screen.calls == [("oled_fill", (0,), {}), ("oled_reset", (), {})]


class FakeThread:  # pylint: disable=too-few-public-methods
    """threading.Thread stand-in recording what would run."""
    started = []

    def __init__(self, target, args=()):
        self.target = target
        self.args = args

    def start(self):
        """Record the start."""
        FakeThread.started.append(self.target.__name__)


def test_start_service(monkeypatch):
    """Button, temperature and display threads are started."""
    FakeThread.started = []
    monkeypatch.setattr(argononed, "Thread", FakeThread)
    monkeypatch.setattr(argononed.Queue, "join", lambda self: None)
    argononed.startService()
    assert FakeThread.started == ["shutdown_check", "temp_check", "display_loop"]
    FakeThread.started = []
    monkeypatch.setattr(argononed, "OLED_ENABLED", False)
    argononed.startService()
    assert FakeThread.started == ["shutdown_check", "temp_check"]


@pytest.fixture(name="main_env")
def fixture_main_env(monkeypatch, bus, sleeps, screen):
    """Make main() safe to call: no real logging setup, record service starts."""
    assert sleeps == [] and screen is not None
    logged = []
    started = []
    monkeypatch.setattr(argononed, "enableLogging", logged.append)
    monkeypatch.setattr(argononed, "startService", lambda: started.append(True))
    return {"bus": bus, "logging": logged, "started": started}


def test_main_without_command(main_env):
    """No command, nothing happens."""
    argononed.main(["argononed.py"])
    assert main_env["logging"] == []
    assert main_env["bus"].log == []


def test_main_version(main_env, capsys):
    """VERSION prints the version."""
    argononed.main(["argononed.py", "version"])
    assert capsys.readouterr().out == "Version: " + argononed.ARGON_VERSION + "\n"
    assert main_env["logging"] == [False]


def test_main_shutdown(main_env):
    """SHUTDOWN turns the fan off then signals the MCU to cut power."""
    argononed.main(["argononed.py", "SHUTDOWN"])
    assert main_env["bus"].log == [("write_byte", 0x1a, 0), ("write_byte", 0x1a, 0xFF)]


def test_main_fanoff(main_env, screen):
    """FANOFF turns the fan off and blanks the display."""
    argononed.main(["argononed.py", "FANOFF"])
    assert main_env["bus"].log == [("write_byte", 0x1a, 0)]
    assert screen.names() == ["oled_fill", "oled_reset"]


def test_main_service(main_env, config_file):
    """SERVICE starts the threads, with debug logging if configured."""
    config_file.write_text("[General]\ndebug = Y\n")
    argononed.main(["argononed.py", "SERVICE"])
    assert main_env["started"] == [True]
    assert main_env["logging"] == [True]


def test_main_service_failure_cleans_up_gpio(main_env, monkeypatch):
    """If the service dies, the GPIO is released."""
    assert main_env["started"] == []

    def fail():
        raise RuntimeError("boom")

    monkeypatch.setattr(argononed, "startService", fail)
    fakes.GPIO_CALLS.clear()
    argononed.main(["argononed.py", "SERVICE"])
    assert ("cleanup", (), {}) in fakes.GPIO_CALLS

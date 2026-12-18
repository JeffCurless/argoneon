"""Tests for the RTC daemon (argoneond.py), with a fake PCF8563 on a fake I2C bus."""
import datetime
import types

import pytest

import argoneond

RTC = argoneond.ADDR_RTC


class StopLoop(Exception):
    """Raised by fakes to break out of the service loop."""


@pytest.fixture(name="rtc")
def fixture_rtc(monkeypatch, fake_bus):
    """The fake bus the RTC is on."""
    monkeypatch.setattr(argoneond, "bus", fake_bus)
    return fake_bus


@pytest.fixture(name="utc_offset")
def fixture_utc_offset(monkeypatch):
    """Set the local timezone offset (hours, minutes); defaults to UTC."""
    def set_offset(hours=0, minutes=0):
        offset = datetime.timedelta(hours=hours, minutes=minutes)
        monkeypatch.setattr(argoneond, "getLocaltimeOffset", lambda: offset)
    set_offset()
    return set_offset


@pytest.fixture(name="now")
def fixture_now(monkeypatch):
    """Fix the time argoneond sees as now: now(datetime)."""
    def set_now(fixed):
        class FixedDateTime(datetime.datetime):
            """datetime with a fixed now()."""
            @classmethod
            def now(cls, tz=None):
                return fixed

        monkeypatch.setattr(argoneond, "datetime", types.SimpleNamespace(
            datetime=FixedDateTime, timedelta=datetime.timedelta,
            timezone=datetime.timezone))
    return set_now


@pytest.fixture(name="rtc_config")
def fixture_rtc_config(tmp_path, monkeypatch):
    """A temporary RTC schedule file."""
    path = tmp_path / "argoneonrtc.conf"
    monkeypatch.setattr(argoneond, "RTC_CONFIGFILE", str(path))
    return path


def alarm_registers(bus):
    """The alarm registers (minute, hour, date, weekday) as written."""
    regs = bus.registers.get(RTC, {})
    return [regs.get(reg) for reg in (9, 10, 11, 12)]


def test_bcd_round_trip():
    """Every two digit value survives conversion to BCD and back."""
    for value in range(100):
        assert argoneond.numBCDtoDEC(argoneond.numDECtoBCD(value)) == value
    assert argoneond.numDECtoBCD(59) == 0x59
    assert argoneond.numBCDtoDEC(0x23) == 23


def test_rtc_weekday():
    """RTC weekdays start at Sunday = 0."""
    assert argoneond.pythonToRTCWeekday(datetime.datetime(2026, 3, 8)) == 0   # Sunday
    assert argoneond.pythonToRTCWeekday(datetime.datetime(2026, 3, 9)) == 1   # Monday
    assert argoneond.pythonToRTCWeekday(datetime.datetime(2026, 3, 14)) == 6  # Saturday


def test_event_flags(rtc):
    """Raised flags are reported and cleared; enabling sets the enable bit."""
    rtc.set_registers(RTC, {1: 0x08})
    assert argoneond.hasRTCAlarmFlag()
    assert not argoneond.hasRTCTimerFlag()
    assert argoneond.clearRTCAlarmFlag()
    assert rtc.registers[RTC][1] == 0
    assert not argoneond.clearRTCAlarmFlag()
    assert not argoneond.clearRTCTimerFlag()

    rtc.set_registers(RTC, {1: 0x1C})
    argoneond.setRTCEventFlag(argoneond.RTC_ALARM_BIT, True)
    assert rtc.registers[RTC][1] == 0x06
    argoneond.setRTCEventFlag(argoneond.RTC_ALARM_BIT, False)
    assert rtc.registers[RTC][1] == 0x04


@pytest.mark.parametrize("number, suffix", [(1, "st"), (2, "nd"), (3, "rd"), (4, "th"),
                                            (10, "th"), (11, "th"), (12, "th"), (13, "th"),
                                            (21, "st"), (22, "nd"), (23, "rd"), (30, "th")])
def test_number_suffix(number, suffix):
    """Ordinal suffixes."""
    assert argoneond.getNumberSuffix(number) == suffix


@pytest.mark.parametrize("control, count, showsetting, expected", [
    (0x83, 0x09, False, "Every 10 Minute(s)"),
    (0x82, 0x00, False, "Every 1 Second(s)"),
    (0x81, 0x00, True, "Every 1/64th Second"),
    (0x03, 0x00, True, "Disabled (Interval every 1 Minute(s))"),
    (0x00, 0x00, True, "Disabled (Interval every 1/4096th Second)"),
    (0x03, 0x00, False, "None")])
def test_describe_timer(rtc, control, count, showsetting, expected):
    """Timer register descriptions."""
    rtc.set_registers(RTC, {14: control, 15: count})
    assert argoneond.describeTimer(showsetting) == expected


@pytest.mark.parametrize("hour, minute, expected", [
    (-1, 5, ""), (0, 0, "12mn"), (0, 5, "12:05am"), (9, 0, "9am"), (9, 30, "9:30am"),
    (12, 0, "12nn"), (12, 1, "12:01pm"), (13, 45, "1:45pm"), (23, -1, "11pm")])
def test_describe_hour_minute(hour, minute, expected):
    """Friendly times."""
    assert argoneond.describeHourMinute(hour, minute) == expected


@pytest.mark.parametrize("lists, expected", [
    (([-1], [-1], [-1], [-1], [-1]), "Every minute"),
    (([-1], [-1], [-1], [-1], [0]), "At the start of every hour"),
    (([-1], [-1], [-1], [-1], [15, 45]), "Hourly: At 15th,45th minute"),
    (([-1], [-1], [-1], [7], [30]), "Daily: 7:30am"),
    (([-1], [-1], [-1], [7], [-1]), "Daily: 7am every minute"),
    (([-1], [1, 3], [-1], [18], [0]), "Weekly: on Mon,Wed,at 6pm"),
    (([-1], [-1], [1, 15], [0], [0]), "Monthly: Every 1st,15th of the Month,at 12mn"),
    (([2], [-1], [29], [12], [0]), "Annually: Every Feb 29th,at 12nn"),
    (([-1], [5], [13], [-1], [-1]), "Monthly: Every 13th of the Month,on Fri,Every minute"),
])
def test_describe_schedule(lists, expected):
    """Schedule descriptions."""
    assert argoneond.describeSchedule(*lists) == expected


def test_describe_alarm(rtc, utc_offset):
    """Alarm registers are described in local time and UTC."""
    assert utc_offset is not None
    rtc.set_registers(RTC, {9: 0x80, 10: 0x80, 11: 0x80, 12: 0x80})
    assert argoneond.describeAlarm() == "None"
    utc_offset(2)
    rtc.set_registers(RTC, {9: 0x30, 10: 0x06})
    assert argoneond.describeAlarm() == \
        "Daily: 8:30am Local (RTC Schedule: Daily: 6:30am UTC)"


def test_describe_control_registers(rtc, utc_offset, capsys):
    """Prints flags, alarm and timer."""
    assert utc_offset is not None
    rtc.set_registers(RTC, {1: 0x0A, 9: 0x80, 10: 0x80, 11: 0x80, 12: 0x80, 14: 3})
    argoneond.describeControlRegisters()
    out = capsys.readouterr().out
    assert "Alarm Flag: True ( Enabled = True )" in out
    assert "Timer Flag: False ( Enabled = False )" in out
    assert "\tNone\n" in out


@pytest.mark.parametrize("offset, local, utc", [
    # (hours, minutes), (weekday, date, hour, minute) local -> UTC
    ((0, 0), (1, 10, 7, 30), [1, 10, 7, 30]),
    ((9, 0), (1, 10, 7, 30), [0, 9, 22, 30]),
    ((9, 0), (-1, -1, 7, 30), [-1, -1, 22, 30]),
    ((-5, 0), (1, 10, 7, 30), [1, 10, 12, 30]),
    ((-5, 0), (6, 10, 21, 0), [0, 11, 2, 0]),
    ((5, 30), (1, 10, 7, 10), [1, 10, 1, 40]),
    ((5, 30), (1, 10, 5, 10), [0, 9, 23, 40]),
    ((0, 0), (-1, -1, -1, 5), [-1, -1, -1, 5]),
])
def test_convert_alarm_timezone(utc_offset, now, offset, local, utc):
    """Local alarm times are converted to UTC (and back), carrying into hour and day."""
    now(datetime.datetime(2026, 3, 1))
    utc_offset(*offset)
    assert argoneond.convertAlarmTimezone(*local, True) == utc
    assert argoneond.convertAlarmTimezone(*utc, False) == list(local)


def test_convert_alarm_timezone_month_end(utc_offset, now):
    """Moving the date across a month end wraps to the end/start of the month."""
    now(datetime.datetime(2026, 2, 10))
    utc_offset(3)
    assert argoneond.convertAlarmTimezone(-1, 1, 1, 0, True) == [-1, 28, 22, 0]
    utc_offset(-3)
    assert argoneond.convertAlarmTimezone(-1, 28, 22, 0, True) == [-1, 1, 1, 0]


def test_set_rtc_alarm(rtc, utc_offset):
    """Valid alarms are written as BCD; unused fields are disabled."""
    assert utc_offset is not None
    rtc.set_registers(RTC, {1: 0x08})
    assert argoneond.setRTCAlarm(True, 3, -1, 7, 45) == 0
    assert alarm_registers(rtc) == [0x45, 0x07, 0x80, 0x03]
    assert rtc.registers[RTC][1] == 0x02
    assert argoneond.setRTCAlarmHourly(True, 5) == 0
    assert alarm_registers(rtc) == [0x05, 0x80, 0x80, 0x80]
    assert argoneond.setRTCAlarmDaily(True, 23, 59) == 0
    assert alarm_registers(rtc) == [0x59, 0x23, 0x80, 0x80]
    assert argoneond.setRTCAlarmWeekly(False, 0, 0, 0) == 0
    assert alarm_registers(rtc) == [0x00, 0x00, 0x80, 0x00]
    assert rtc.registers[RTC][1] == 0x00
    assert argoneond.setRTCAlarmMonthly(True, 31, 12, 0) == 0
    assert alarm_registers(rtc) == [0x00, 0x12, 0x31, 0x80]


@pytest.mark.parametrize("args", [(-1, -1, -1, -1), (-1, -1, -1, 60), (-1, -1, 24, 0),
                                  (7, -1, 0, 0), (-1, 32, 0, 0)])
def test_set_rtc_alarm_invalid(rtc, args):
    """Invalid alarms are rejected without touching the RTC."""
    assert argoneond.setRTCAlarm(True, *args) == -1
    assert rtc.log == []


def test_remove_rtc_alarm(rtc):
    """All alarm fields are disabled."""
    rtc.set_registers(RTC, {1: 0x0A})
    argoneond.removeRTCAlarm()
    assert alarm_registers(rtc) == [0x80] * 4
    assert rtc.registers[RTC][1] == 0x00


def test_timer(rtc):
    """Timer interval in minutes or seconds; removal resets to the slowest rate."""
    assert argoneond.setRTCTimerInterval(True, 0) == -1
    assert argoneond.setRTCTimerInterval(True, 256) == -1
    assert argoneond.setRTCTimerInterval(True, 15) == 0
    assert (rtc.registers[RTC][14], rtc.registers[RTC][15]) == (0x83, 0x15)
    assert argoneond.setRTCTimerInterval(True, 5, inSeconds=True) == 0
    assert rtc.registers[RTC][14] == 0x82
    assert rtc.registers[RTC][1] & 0x01
    argoneond.removeRTCTimer()
    assert (rtc.registers[RTC][14], rtc.registers[RTC][15]) == (3, 0)
    assert not rtc.registers[RTC][1] & 0x01


def test_get_rtc_datetime(rtc, utc_offset):
    """Time registers (UTC, BCD) are read sequentially and converted to local time."""
    assert utc_offset is not None
    utc_offset(1)
    rtc.set_registers(RTC, {2: 0x85, 3: 0x07, 4: 0x23, 5: 0x31, 6: 0x02, 7: 0x12, 8: 0x26})
    assert argoneond.getRTCdatetime() == datetime.datetime(2027, 1, 1, 0, 7, 5)
    assert ("write_byte", RTC, 2) in rtc.log


def test_get_rtc_datetime_uninitialised(rtc, utc_offset):
    """A reset RTC (month 0) or impossible date gives a sensible fallback."""
    assert utc_offset is not None
    rtc.set_registers(RTC, {2: 0, 3: 0, 4: 0, 5: 0x01, 7: 0x00, 8: 0x00})
    assert argoneond.getRTCdatetime() == datetime.datetime(2000, 1, 1)
    rtc.set_registers(RTC, {5: 0x31, 7: 0x02})
    assert argoneond.getRTCdatetime() == datetime.datetime(2000, 1, 1)


def test_set_rtc_datetime(rtc, utc_offset):
    """The local time is written to the RTC as UTC, in BCD."""
    assert utc_offset is not None
    utc_offset(2)
    argoneond.setRTCdatetime(datetime.datetime(2026, 3, 8, 1, 2, 3))
    assert rtc.writes(RTC) == [(2, 0x03), (3, 0x02), (4, 0x23), (5, 0x07), (6, 0x06),
                               (7, 0x03), (8, 0x26)]


def test_get_localtime_offset():
    """The real offset is a whole number of minutes."""
    offset = argoneond.getLocaltimeOffset()
    assert offset.total_seconds() % 60 == 0


def test_sync_system_time(monkeypatch):
    """The system clock is set from the RTC."""
    commands = []
    monkeypatch.setattr(argoneond, "getRTCdatetime", lambda: datetime.datetime(2026, 1, 2, 3, 4))
    monkeypatch.setattr(argoneond.os, "system", commands.append)
    argoneond.syncSystemTime()
    assert commands == ["date -s '2026-01-02T03:04:00' >/dev/null 2>&1"]


@pytest.mark.parametrize("value, expected", [("*", [-1]), ("5", [5]), ("1,13", [1, 13]),
                                             ("x", [-1]), ("1,x", [-1])])
def test_get_config_value(value, expected):
    """cron style field values."""
    assert argoneond.getConfigValue(value) == expected


def test_new_command_schedule():
    """A line expands to one schedule per combination; month is ignored."""
    assert argoneond.newCommandSchedule("0 1,13 * 5 2 off") == [
        {"minute": 0, "hour": 1, "date": -1, "month": -1, "weekday": 2, "cmd": "off"},
        {"minute": 0, "hour": 13, "date": -1, "month": -1, "weekday": 2, "cmd": "off"}]
    assert argoneond.newCommandSchedule("0 1 * *") == []


def test_config_file_round_trip(rtc_config):
    """Save, load (skipping comments, junk and every-minute lines) and remove entries."""
    rtc_config.write_text("# comment\n\n0 1 * * * off\n* 1 * * * off\nshort line\n"
                          "30\t7 * * 1 on\n15 8 * * * \x01off\n")
    entries = argoneond.loadConfigList(str(rtc_config))
    assert entries == ["0 1 * * * off", "30 7 * * 1 on", "15 8 * * * off"]

    argoneond.removeConfigEntry(str(rtc_config), 1)
    text = rtc_config.read_text()
    assert text.startswith("#\n# Argon RTC Configuration\n")
    assert argoneond.loadConfigList(str(rtc_config)) == ["0 1 * * * off", "15 8 * * * off"]

    argoneond.removeConfigEntry(str(rtc_config), 7)
    argoneond.removeConfigEntry(str(rtc_config), -1)
    assert argoneond.loadConfigList(str(rtc_config)) == ["0 1 * * * off", "15 8 * * * off"]


def test_load_missing_config(tmp_path):
    """A missing schedule file is an empty schedule."""
    assert not argoneond.loadConfigList(str(tmp_path / "nothing"))


def test_form_command_schedule_list():
    """Lines are expanded and concatenated."""
    schedules = argoneond.formCommandScheduleList(["0 1 * * * off", "0 7 * * 1,2 on"])
    assert [(s["hour"], s["weekday"], s["cmd"]) for s in schedules] == [
        (1, -1, "off"), (7, 1, "on"), (7, 2, "on")]


def test_describe_config(rtc_config, capsys):
    """Entries are listed from index 2."""
    assert argoneond.describeConfigListEntry("0 7 * * 1 on") == "Startup | Weekly: on Mon,at 7am"
    assert argoneond.describeConfigListEntry("0 23 * * * off") == "Shutdown | Daily: 11pm"
    assert argoneond.describeConfigListEntry("0 23") == ""

    argoneond.describeConfigList(str(rtc_config))
    assert capsys.readouterr().out == "  No Existing Schedules\n"
    rtc_config.write_text("0 7 * * 1 on\n0 23 * * * off\n")
    argoneond.describeConfigList(str(rtc_config))
    assert capsys.readouterr().out == ("  2.  Startup | Weekly: on Mon,at 7am\n"
                                       "  3.  Shutdown | Daily: 11pm\n")


def schedule(minute=-1, hour=-1, date=-1, weekday=-1, **extra):
    """Build a command schedule (extra may give cmd and month)."""
    return {"minute": minute, "hour": hour, "date": date, "month": extra.get("month", -1),
            "weekday": weekday, "cmd": extra.get("cmd", "on")}


def test_check_date_for_command_schedule():
    """Every fixed field must match."""
    when = datetime.datetime(2026, 3, 9, 7, 30)   # Monday
    assert argoneond.checkDateForCommandSchedule(schedule(30, 7), when)
    assert argoneond.checkDateForCommandSchedule(schedule(30, 7, weekday=1), when)
    assert argoneond.checkDateForCommandSchedule(schedule(date=9, month=3), when)
    assert argoneond.checkDateForCommandSchedule({}, when)
    assert not argoneond.checkDateForCommandSchedule(schedule(31, 7), when)
    assert not argoneond.checkDateForCommandSchedule(schedule(30, 7, weekday=2), when)
    assert not argoneond.checkDateForCommandSchedule(schedule(date=10), when)
    assert not argoneond.checkDateForCommandSchedule(schedule(month=4), when)


def test_get_command_for_time():
    """The first matching command of the requested type."""
    when = datetime.datetime(2026, 3, 9, 23, 0)
    schedules = [schedule(0, 23, cmd="on"), schedule(0, 23, cmd="OFF"), schedule(0, 22, cmd="")]
    assert argoneond.getCommandForTime(schedules, when, "off") == "OFF"
    assert argoneond.getCommandForTime(schedules, when, "") == "on"
    assert argoneond.getCommandForTime(schedules, when.replace(hour=22), "") == ""


@pytest.mark.parametrize("year, month, last", [(2026, 1, 31), (2026, 2, 28), (2024, 2, 29),
                                               (2026, 4, 30), (2026, 12, 31)])
def test_last_month_date(year, month, last):
    """Days in the month."""
    assert argoneond.getLastMonthDate(year, month) == last


@pytest.mark.parametrize("sched, start, expected", [
    (schedule(), datetime.datetime(2026, 3, 9, 7, 30), datetime.datetime(2026, 3, 9, 7, 31)),
    (schedule(), datetime.datetime(2026, 3, 9, 7, 59), datetime.datetime(2026, 3, 9, 8, 0)),
    (schedule(0), datetime.datetime(2026, 3, 9, 7, 0), datetime.datetime(2026, 3, 9, 8, 0)),
    (schedule(0, 7), datetime.datetime(2026, 3, 9, 7, 0), datetime.datetime(2026, 3, 10, 7, 0)),
    (schedule(0, 7), datetime.datetime(2026, 2, 28, 7, 0), datetime.datetime(2026, 3, 1, 7, 0)),
    (schedule(0, 7, 31), datetime.datetime(2026, 3, 31, 7, 0),
     datetime.datetime(2026, 5, 31, 7, 0)),
    (schedule(0, 7, 31), datetime.datetime(2026, 12, 31, 7, 0),
     datetime.datetime(2027, 1, 31, 7, 0)),
    (schedule(0, 7, 29, month=2), datetime.datetime(2024, 2, 29, 7, 0),
     datetime.datetime(2028, 2, 29, 7, 0)),
    (schedule(0, 7, 10, month=6), datetime.datetime(2026, 6, 10, 7, 0),
     datetime.datetime(2027, 6, 10, 7, 0)),
])
def test_increment_command_schedule_time(sched, start, expected):
    """Next candidate time, skipping fixed fields."""
    assert argoneond.incrementCommandScheduleTime(sched, start, "minute") == expected


@pytest.mark.parametrize("sched, current, expected", [
    (schedule(30, 7), datetime.datetime(2026, 3, 9, 6, 0, 10),
     datetime.datetime(2026, 3, 9, 7, 30)),
    (schedule(30, 7), datetime.datetime(2026, 3, 9, 8, 0, 10),
     datetime.datetime(2026, 3, 10, 7, 30)),
    (schedule(0), datetime.datetime(2026, 3, 9, 8, 10), datetime.datetime(2026, 3, 9, 9, 0)),
    (schedule(0, 7, weekday=1), datetime.datetime(2026, 3, 9, 8, 0),
     datetime.datetime(2026, 3, 16, 7, 0)),
    (schedule(0, 7, weekday=5), datetime.datetime(2026, 3, 9, 8, 0),
     datetime.datetime(2026, 3, 13, 7, 0)),
    (schedule(0, 7, date=31), datetime.datetime(2026, 2, 10, 8, 0),
     datetime.datetime(2026, 3, 31, 7, 0)),
    (schedule(0, 7, date=31), datetime.datetime(2026, 4, 10, 8, 0),
     datetime.datetime(2026, 5, 31, 7, 0)),
    (schedule(0, 7, date=29, month=2), datetime.datetime(2026, 2, 10, 8, 0),
     datetime.datetime(2028, 2, 29, 7, 0)),
    (schedule(0, 7, date=13, weekday=5), datetime.datetime(2026, 1, 1, 0, 0),
     datetime.datetime(2026, 2, 13, 7, 0)),
])
def test_next_schedule_time(sched, current, expected):
    """The next time a schedule fires."""
    assert argoneond.nextScheduleTime(sched, current) == expected


def test_next_schedule_time_never():
    """A date that never exists, or a weekday/date combination too rare, never fires."""
    assert argoneond.nextScheduleTime(schedule(0, 7, date=32), datetime.datetime(2026, 2, 1)) \
        is None
    assert argoneond.nextScheduleTime(schedule(0, 7, date=31, month=2),
                                      datetime.datetime(2026, 2, 1)) is None
    assert argoneond.nextScheduleTime(schedule(0, 7, date=30, weekday=1, month=2),
                                      datetime.datetime(2026, 1, 1)) is None


def test_set_next_alarm(rtc, utc_offset, now):
    """The earliest "on" schedule sets the RTC alarm."""
    assert utc_offset is not None
    current = datetime.datetime(2026, 3, 9, 8, 0, 30)   # Monday
    now(current)
    schedules = [schedule(0, 9, weekday=3), schedule(30, 7), schedule(0, 8, cmd="off")]
    assert argoneond.setNextAlarm(schedules, current) == datetime.datetime(2026, 3, 10, 7, 30)
    assert alarm_registers(rtc) == [0x30, 0x07, 0x80, 0x80]

    schedules = [schedule(15, 6, date=12)]
    assert argoneond.setNextAlarm(schedules, current) == datetime.datetime(2026, 3, 12, 6, 15)
    assert alarm_registers(rtc) == [0x15, 0x06, 0x12, 0x80]


def test_set_next_alarm_none(rtc, utc_offset, now):
    """No "on" schedule removes the alarm; a future alarm is left alone."""
    assert utc_offset is not None
    current = datetime.datetime(2026, 3, 9, 8, 0)
    now(current)
    assert argoneond.setNextAlarm([schedule(0, 1, cmd="off")], current) == current
    assert alarm_registers(rtc) == [0x80] * 4
    rtc.log.clear()
    later = current + datetime.timedelta(hours=1)
    assert argoneond.setNextAlarm([schedule(0, 1)], later) == later
    assert rtc.log == []


def test_run_service_shuts_down(rtc, utc_offset, now, rtc_config, monkeypatch):
    """The service syncs the clock, keeps the alarm set and shuts down on schedule."""
    assert utc_offset is not None
    rtc_config.write_text("0 7 * * * on\n0 23 * * * off\n")
    current = datetime.datetime(2026, 3, 9, 23, 0, 5)
    now(current)
    commands = []
    sleeps = []
    monkeypatch.setattr(argoneond.os, "system", commands.append)
    monkeypatch.setattr(argoneond.time, "sleep", sleeps.append)
    argoneond.runService()
    assert commands[0].startswith("date -s ")
    assert commands[1:] == ["shutdown now -h"]
    assert sleeps == [60]
    assert alarm_registers(rtc) == [0x00, 0x07, 0x80, 0x80]


def test_run_service_loops(rtc, utc_offset, now, rtc_config, monkeypatch):
    """Without a shutdown due, the service checks once a minute."""
    assert rtc is not None and utc_offset is not None
    rtc_config.write_text("0 23 * * * off\n")
    now(datetime.datetime(2026, 3, 9, 12, 0))
    monkeypatch.setattr(argoneond.os, "system", lambda cmd: None)
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise StopLoop

    monkeypatch.setattr(argoneond.time, "sleep", sleep)
    with pytest.raises(StopLoop):
        argoneond.runService()
    assert sleeps == [60, 60, 60]


def test_main_commands(rtc, utc_offset, rtc_config, monkeypatch, capsys):
    """Command line dispatch."""
    assert utc_offset is not None
    rtc_config.write_text("0 7 * * 1 on\n0 23 * * * off\n")
    argoneond.main(["argoneond.py"])
    argoneond.main(["argoneond.py", "bogus"])
    assert rtc.log == []

    argoneond.main(["argoneond.py", "getschedulelist"])
    argoneond.main(["argoneond.py", "SHOWSCHEDULE", "3"])
    argoneond.main(["argoneond.py", "SHOWSCHEDULE", "9"])
    argoneond.main(["argoneond.py", "SHOWSCHEDULE", "x"])
    argoneond.main(["argoneond.py", "SHOWSCHEDULE"])
    assert capsys.readouterr().out == ("  2.  Startup | Weekly: on Mon,at 7am\n"
                                       "  3.  Shutdown | Daily: 11pm\n"
                                       "   Shutdown | Daily: 11pm\n"
                                       "   Invalid Schedule\n")

    argoneond.main(["argoneond.py", "REMOVESCHEDULE", "2"])
    argoneond.main(["argoneond.py", "REMOVESCHEDULE"])
    assert argoneond.loadConfigList(str(rtc_config)) == ["0 23 * * * off"]

    rtc.set_registers(RTC, {1: 0x0C})
    argoneond.main(["argoneond.py", "SHUTDOWN"])
    assert rtc.registers[RTC][1] == 0
    argoneond.main(["argoneond.py", "CLEAN"])
    assert alarm_registers(rtc) == [0x80] * 4

    rtc.set_registers(RTC, {5: 0x01, 7: 0x01, 8: 0x26})
    argoneond.main(["argoneond.py", "GETRTCTIME"])
    assert capsys.readouterr().out == "RTC Time: 2026-01-01 00:00:00\n"
    argoneond.main(["argoneond.py", "UPDATERTCTIME"])
    assert capsys.readouterr().out.startswith("RTC Time: ")

    started = []
    monkeypatch.setattr(argoneond, "runService", lambda: started.append(True))
    argoneond.main(["argoneond.py", "SERVICE"])
    assert started == [True]


def test_describe_schedule_month_only():
    """A month without a date is listed by name (months are not used by the config file)."""
    assert argoneond.describeSchedule([3], [-1], [-1], [9], [0]) == \
        "Monthly: Every Mar of the Month,Daily: 9am"


@pytest.mark.parametrize("sched, current, expected", [
    # Fixed month shorter than today's date: the last day of that month
    (schedule(0, 7, month=2), datetime.datetime(2026, 1, 31, 8, 0),
     datetime.datetime(2026, 2, 28, 7, 0)),
    # Fixed date not in this month, any hour/minute: from midnight on the next such date
    (schedule(date=31), datetime.datetime(2026, 2, 10, 8, 0),
     datetime.datetime(2026, 3, 31, 0, 0)),
    # Weekly, any time of day: from midnight of the next matching day
    (schedule(weekday=3), datetime.datetime(2026, 3, 9, 8, 0, 30),
     datetime.datetime(2026, 3, 11, 0, 0)),
    # Today is the scheduled weekday, any hour: later this hour
    (schedule(15, weekday=1), datetime.datetime(2026, 3, 9, 8, 0, 30),
     datetime.datetime(2026, 3, 9, 8, 15)),
])
def test_next_schedule_time_corner_cases(sched, current, expected):
    """Wildcard fields are filled in sensibly."""
    assert argoneond.nextScheduleTime(sched, current) == expected


def test_next_schedule_time_beyond_limit():
    """A leap day on a given weekday can be decades away: ignored."""
    # 29 Feb is next a Monday in 2044, more than CHECK_LIMIT_YEARS away
    assert argoneond.nextScheduleTime(schedule(0, 7, date=29, weekday=1, month=2),
                                      datetime.datetime(2026, 3, 1)) is None


def test_next_schedule_time_impossible_hour():
    """An hour out of range does not crash the daemon (setRTCAlarm later rejects it)."""
    current = datetime.datetime(2026, 3, 9, 8, 0)
    assert argoneond.nextScheduleTime(schedule(0, 25), current) > current

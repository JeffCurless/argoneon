#!/usr/bin/python3
"""
Argon EON RTC daemon and helpers for the PCF8563 real time clock (I2C address 0x51).

The daemon keeps the system clock in sync with the RTC, and uses the RTC alarm to power the
system on, and the schedule in RTC_CONFIGFILE to shut it down.  argoneon-rtcconfig.sh uses
the other commands to show and edit the schedule.
"""

import sys
import datetime
import math
import os
import time

# Initialize I2C Bus
import smbus
from RPi import GPIO

bus = smbus.SMBus(1 if GPIO.RPI_REVISION in (2, 3) else 0)

ADDR_RTC = 0x51

#################
# Common/Helpers
#################

RTC_CONFIGFILE = "/etc/argoneonrtc.conf"

RTC_ALARM_BIT = 0x8
RTC_TIMER_BIT = 0x4

# Alarm registers
RTC_ALARM_MINUTE = 9
RTC_ALARM_HOUR = 10
RTC_ALARM_DATE = 11
RTC_ALARM_WEEKDAY = 12

# How far in the future (in years) to look for the next alarm.  Divisible by 4 for leap day.
CHECK_LIMIT_YEARS = 12

# PCF8563 number system Binary Coded Decimal (BCD)


def numBCDtoDEC(val):
    """BCD to Decimal"""
    return (val & 0xf) + (((val >> 4) & 0xf) * 10)


def numDECtoBCD(val):
    """Decimal to BCD"""
    return (math.floor(val / 10) << 4) + (val % 10)


def pythonToRTCWeekday(datetimeobj):
    """Weekday of a datetime in RTC numbering: python Sunday = 6, RTC Sunday = 0."""
    return (datetimeobj.weekday() + 1) % 7


def hasRTCEventFlag(flagbit):
    """Check if Event Bit is raised"""
    bus.write_byte(ADDR_RTC, 1)
    out = bus.read_byte_data(ADDR_RTC, 1)
    return (out & flagbit) != 0


def clearRTCEventFlag(flagbit):
    """Clear Event Bit if raised.  Returns True if it was raised."""
    out = bus.read_byte_data(ADDR_RTC, 1)
    if (out & flagbit) != 0:
        # Unset only if fired
        bus.write_byte_data(ADDR_RTC, 1, out & (0xff - flagbit))
        return True
    return False


def setRTCEventFlag(flagbit, enabled):
    """Enable (or disable) the Event Flag, and clear the raised flag."""
    # 0x10 = TI_TP flag, 0 by default
    ti_tp_flag = 0x10
    # flagbit=0x4 for timer flag, 0x1 for enable timer flag
    # flagbit=0x8 for alarm flag, 0x2 for enable alarm flag
    enableflagbit = flagbit >> 2
    disableflagbit = 0
    if not enabled:
        disableflagbit = enableflagbit
        enableflagbit = 0

    out = bus.read_byte_data(ADDR_RTC, 1)
    bus.write_byte_data(ADDR_RTC, 1,
                        (out & (0xff - flagbit - disableflagbit - ti_tp_flag)) | enableflagbit)


def getNumberSuffix(numval):
    """Helper method to add proper suffix to numbers"""
    if numval % 100 in (11, 12, 13):
        return "th"
    onesvalue = numval % 10
    if onesvalue == 1:
        return "st"
    if onesvalue == 2:
        return "nd"
    if onesvalue == 3:
        return "rd"
    return "th"


def describeTimer(showsetting):
    """Describe Timer Setting"""
    out = bus.read_byte_data(ADDR_RTC, 14)
    outstr = {3: " Minute(s)",
              2: " Second(s)",
              1: "/64th Second",
              0: "/4096th Second"}[out & 3]

    if (out & 0x80) != 0:
        out = bus.read_byte_data(ADDR_RTC, 15)
        return "Every " + str(numBCDtoDEC(out) + 1) + outstr
    if showsetting:
        return "Disabled (Interval every 1" + outstr + ")"
    # Setting might matter to save resources
    return "None"


def describeHourMinute(hour, minute):
    """Describe a time, e.g. 1:05pm, 12nn (noon) or 12mn (midnight)."""
    if hour < 0:
        return ""

    if hour == 0:
        outstr = "12"
        ampmstr = "am"
    elif hour <= 12:
        outstr = str(hour)
        ampmstr = "pm" if hour == 12 else "am"
    else:
        outstr = str(hour - 12)
        ampmstr = "pm"

    if minute <= 0:
        if hour == 0:
            ampmstr = "mn"
        elif hour == 12:
            ampmstr = "nn"
        return outstr + ampmstr

    return outstr + f":{minute:02}" + ampmstr


def _describeMonthDate(monthlist, datelist):
    """Returns (prefix, description, has date) for the month and date parts of a schedule."""
    monthnamelist = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    hasDate = False
    hasMonth = False
    parts = []
    for curmonth in monthlist:
        for curdate in datelist:
            if curdate >= 0:
                hasDate = True
                datestr = str(curdate) + getNumberSuffix(curdate)
                if curmonth >= 0:
                    hasMonth = True
                    parts.append(monthnamelist[curmonth - 1] + " " + datestr)
                else:
                    parts.append(datestr)
            elif curmonth >= 0:
                parts.append(monthnamelist[curmonth - 1])

    if not parts:
        return "", "", hasDate
    if hasMonth:
        return "Annually:", " Every " + ",".join(parts), hasDate
    return "Monthly:", " Every " + ",".join(parts) + " of the Month", hasDate


def _describeHourMinutes(hourlist, minutelist, hasDate):
    """Describe the hour and minute parts of a schedule."""
    hasHour = False
    hasMinute = False
    parts = []
    for curhour in hourlist:
        for curminute in minutelist:
            if curhour >= 0:
                hasHour = True
                if curminute >= 0:
                    hasMinute = True
                parts.append(describeHourMinute(curhour, curminute))
            elif curminute >= 0:
                hasMinute = True
                parts.append(str(curminute) + getNumberSuffix(curminute))

    if not parts:
        return "Every minute"
    hourminstr = ",".join(parts)
    if hasHour:
        hourminstr = ("at " if hasDate else "Daily: ") + hourminstr
        if not hasMinute:
            hourminstr = hourminstr + " every minute"
        return hourminstr
    if parts == ["0" + getNumberSuffix(0)]:
        return "At the start of every hour"
    return "Hourly: At " + hourminstr + " minute"


def describeSchedule(monthlist, weekdaylist, datelist, hourlist, minutelist):
    """Describe Schedule Parameter Values (negative values mean any)"""
    weekdaynamelist = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]

    curprefix, monthdatestr, hasDate = _describeMonthDate(monthlist, datelist)

    weekdays = [weekdaynamelist[curweekday] for curweekday in weekdaylist if curweekday >= 0]
    weekdaystr = ""
    if weekdays:
        hasDate = True
        if len(curprefix) == 0:
            curprefix = "Weekly:"
            weekdaystr = " on " + ",".join(weekdays)
        else:
            weekdaystr = ",on " + ",".join(weekdays)

    hourminstr = _describeHourMinutes(hourlist, minutelist, hasDate)
    if len(curprefix) > 0:
        hourminstr = "," + hourminstr

    return (curprefix + monthdatestr + weekdaystr + hourminstr).strip()


def _readAlarmRegister(register, mask):
    """Value of an alarm register, or -1 if that part of the alarm is disabled."""
    out = bus.read_byte_data(ADDR_RTC, register)
    if (out & 0x80) == 0:
        return numBCDtoDEC(out & mask)
    return -1


def describeAlarm():
    """Describe Alarm Setting"""
    minute = _readAlarmRegister(RTC_ALARM_MINUTE, 0x7f)
    hour = _readAlarmRegister(RTC_ALARM_HOUR, 0x3f)
    date = _readAlarmRegister(RTC_ALARM_DATE, 0x3f)
    weekday = _readAlarmRegister(RTC_ALARM_WEEKDAY, 0x7)

    if weekday < 0 and date < 0 and hour < 0 and minute < 0:
        return "None"

    # Convert from UTC
    utcschedule = describeSchedule([-1], [weekday], [date], [hour], [minute])
    weekday, date, hour, minute = convertAlarmTimezone(weekday, date, hour, minute, False)

    return (describeSchedule([-1], [weekday], [date], [hour], [minute])
            + " Local (RTC Schedule: " + utcschedule + " UTC)")


def describeControlRegisters():
    """Describe Control Flags"""
    out = bus.read_byte_data(ADDR_RTC, 1)

    print("\n***************")
    print("Control Status 2")
    print("\tTI_TP Flag:", (out & 0x10) != 0)
    print("\tAlarm Flag:", (out & RTC_ALARM_BIT) != 0,
          "( Enabled =", (out & (RTC_ALARM_BIT >> 2)) != 0, ")")
    print("\tTimer Flag:", (out & RTC_TIMER_BIT) != 0,
          "( Enabled =", (out & (RTC_TIMER_BIT >> 2)) != 0, ")")

    print("Alarm Setting:")
    print("\t" + describeAlarm())

    print("Timer Setting:")
    print("\t" + describeTimer(True))

    print("***************\n")


#########
# Alarm
#########

def _wrap(value, low, high):
    """Wrap value into low..high, assuming it is at most one range outside it."""
    span = high - low + 1
    if value < low:
        return value + span
    if value > high:
        return value - span
    return value


def convertAlarmTimezone(weekday, date, hour, minute, toutc):
    """Alarm to UTC (toutc True) or Local time.  Negative values are left alone."""
    # Signed offset: timedelta.seconds would turn e.g. -5h into +19h, and move the day
    utcdiffsec = int(getLocaltimeOffset().total_seconds())
    if not toutc:
        utcdiffsec = utcdiffsec * (-1)

    utcdiffsec = utcdiffsec - (utcdiffsec % 60)
    utcdiffmin = utcdiffsec % 3600
    utcdiffhour = int((utcdiffsec - utcdiffmin) / 3600)
    utcdiffmin = int(utcdiffmin / 60)

    addhour = 0
    if minute >= 0:
        minute = minute - utcdiffmin
        if minute < 0:
            addhour = -1
        elif minute > 59:
            addhour = 1
        minute = _wrap(minute, 0, 59)

    addday = 0
    if hour >= 0:
        # Include the carry from the minutes (offsets that are not whole hours)
        tmphour = hour - utcdiffhour + addhour
        hour = _wrap(tmphour, 0, 23)
        if tmphour < 0:
            addday = -1
        elif tmphour > 23:
            addday = 1

    if addday != 0:
        if weekday >= 0:
            weekday = _wrap(weekday + addday, 0, 6)
        if date > 0:
            # Edge cases might not be handled properly though
            curtime = datetime.datetime.now()
            maxmonthdate = getLastMonthDate(curtime.year, curtime.month)
            date = date + addday
            if date == 0:
                # move to end of the month
                date = maxmonthdate
            elif date > maxmonthdate:
                # move to next month
                date = 1

    return [weekday, date, hour, minute]


def hasRTCAlarmFlag():
    """Check if RTC Alarm Flag is ON"""
    return hasRTCEventFlag(RTC_ALARM_BIT)


def clearRTCAlarmFlag():
    """Clear RTC Alarm Flag"""
    return clearRTCEventFlag(RTC_ALARM_BIT)


def enableAlarm(registeraddr, value, mask):
    """Enables RTC Alarm Register"""
    # 0x00 is Enabled
    bus.write_byte_data(ADDR_RTC, registeraddr, numDECtoBCD(value) & mask)


def disableAlarm(registeraddr):
    """Disables RTC Alarm Register"""
    # 0x80 is disabled
    bus.write_byte_data(ADDR_RTC, registeraddr, 0x80)


def removeRTCAlarm():
    """Removes all alarm settings"""
    setRTCEventFlag(RTC_ALARM_BIT, False)

    for register in (RTC_ALARM_MINUTE, RTC_ALARM_HOUR, RTC_ALARM_DATE, RTC_ALARM_WEEKDAY):
        disableAlarm(register)


def setRTCAlarm(enableflag, weekday, date, hour, minute):
    """Set RTC Alarm (Negative values ignored).  Returns 0 on success, -1 if invalid."""
    if date < 1 and weekday < 0 and hour < 0 and minute < 0:
        return -1
    if minute > 59 or hour > 23 or weekday > 6 or date > 31:
        return -1

    # Convert to UTC
    weekday, date, hour, minute = convertAlarmTimezone(weekday, date, hour, minute, True)

    clearRTCAlarmFlag()
    setRTCEventFlag(RTC_ALARM_BIT, enableflag)

    for register, value in ((RTC_ALARM_MINUTE, minute), (RTC_ALARM_HOUR, hour),
                            (RTC_ALARM_DATE, date), (RTC_ALARM_WEEKDAY, weekday)):
        if value >= 0:
            enableAlarm(register, value, 0x7f)
        else:
            disableAlarm(register)

    return 0


def setRTCAlarmHourly(enableflag, minute):
    """Set RTC Hourly Alarm"""
    return setRTCAlarm(enableflag, -1, -1, -1, minute)


def setRTCAlarmDaily(enableflag, hour, minute):
    """Set RTC Daily Alarm"""
    return setRTCAlarm(enableflag, -1, -1, hour, minute)


def setRTCAlarmWeekly(enableflag, dayofweek, hour, minute):
    """Set RTC Weekly Alarm"""
    return setRTCAlarm(enableflag, dayofweek, -1, hour, minute)


def setRTCAlarmMonthly(enableflag, date, hour, minute):
    """Set RTC Monthly Alarm"""
    return setRTCAlarm(enableflag, -1, date, hour, minute)


#########
# Timer
#########

def hasRTCTimerFlag():
    """Check if RTC Timer Flag is ON"""
    return hasRTCEventFlag(RTC_TIMER_BIT)


def clearRTCTimerFlag():
    """Clear RTC Timer Flag"""
    return clearRTCEventFlag(RTC_TIMER_BIT)


def removeRTCTimer():
    """Remove RTC Timer Setting"""
    setRTCEventFlag(RTC_TIMER_BIT, False)

    # Timer disable and Set Timer frequency to lowest (0x3=1 per minute)
    bus.write_byte_data(ADDR_RTC, 14, 3)
    bus.write_byte_data(ADDR_RTC, 15, 0)


def setRTCTimerInterval(enableflag, value, inSeconds=False):
    """Set RTC Timer Interval (1-255 minutes, or seconds).  Returns 0, or -1 if invalid."""
    if value > 255 or value < 1:
        return -1
    clearRTCTimerFlag()
    setRTCEventFlag(RTC_TIMER_BIT, enableflag)

    # 0x80 Timer Enabled, mode: 0x3=1/Min, 0x2=1/Sec, 0x1=Per 64th Sec, 0=Per 4096th Sec
    timerconfigFlag = 0x82 if inSeconds else 0x83

    bus.write_byte_data(ADDR_RTC, 14, timerconfigFlag)
    bus.write_byte_data(ADDR_RTC, 15, numDECtoBCD(value & 0xff))
    return 0


#############
# Date/Time
#############

def getLocaltimeOffset():
    """Get local time vs UTC"""
    localdatetime = datetime.datetime.now()
    utcdatetime = datetime.datetime.fromtimestamp(localdatetime.timestamp(),
                                                  datetime.timezone.utc)
    # Remove TZ info to allow subtraction
    utcdatetime = utcdatetime.replace(tzinfo=None)

    return localdatetime - utcdatetime


def getRTCdatetime():
    """Returns RTC timestamp as datetime object (Local time)"""

    # Data Sheet Recommends to read this manner (instead of from registers)
    bus.write_byte(ADDR_RTC, 2)

    second = numBCDtoDEC(bus.read_byte(ADDR_RTC) & 0x7f)
    minute = numBCDtoDEC(bus.read_byte(ADDR_RTC) & 0x7f)
    hour = numBCDtoDEC(bus.read_byte(ADDR_RTC) & 0x3f)
    date = numBCDtoDEC(bus.read_byte(ADDR_RTC) & 0x3f)
    bus.read_byte(ADDR_RTC)     # Weekday, not needed
    month = numBCDtoDEC(bus.read_byte(ADDR_RTC) & 0x1f)
    year = numBCDtoDEC(bus.read_byte(ADDR_RTC))

    if month == 0:
        # Reset, uninitialized RTC
        month = 1

    # Timezone is GMT/UTC +0
    # Year is from 2000
    try:
        return (datetime.datetime(year + 2000, month, date, hour, minute, second)
                + getLocaltimeOffset())
    except ValueError:
        return datetime.datetime(2000, 1, 1, 0, 0, 0)


def setRTCdatetime(localdatetime):
    """set RTC time using datetime object (Local time)"""
    # Set local time to UTC
    localdatetime = localdatetime - getLocaltimeOffset()

    # Write to respective registers
    bus.write_byte_data(ADDR_RTC, 2, numDECtoBCD(localdatetime.second))
    bus.write_byte_data(ADDR_RTC, 3, numDECtoBCD(localdatetime.minute))
    bus.write_byte_data(ADDR_RTC, 4, numDECtoBCD(localdatetime.hour))
    bus.write_byte_data(ADDR_RTC, 5, numDECtoBCD(localdatetime.day))
    bus.write_byte_data(ADDR_RTC, 6, numDECtoBCD(pythonToRTCWeekday(localdatetime)))
    bus.write_byte_data(ADDR_RTC, 7, numDECtoBCD(localdatetime.month))

    # Year is from 2000
    bus.write_byte_data(ADDR_RTC, 8, numDECtoBCD(localdatetime.year - 2000))


def syncSystemTime():
    """Sync Time to RTC Time (for Daemon use)"""
    rtctime = getRTCdatetime()
    os.system("date -s '" + rtctime.isoformat() + "' >/dev/null 2>&1")


#########
# Config
#########

CONFIG_HEADER = """#
# Argon RTC Configuration
# - Follows cron general format, but with only * and csv support
# - Each row follows the following format:
#      min hour date month dayOfWeek Command
#      e.g. Shutdown daily at 1am
#            0 1 * * * off
#           Shutdown daily at 1am and 1pm
#            0 1,13 * * * off
# - Commands are currently on or off only
# - Limititations
#      Requires MINUTE value
#      Month values are ignored (edge cases not supported)
#
"""


def getConfigValue(valuestr):
    """Load config value as array of integers ([-1] means any)"""
    if valuestr == "*":
        return [-1]
    try:
        return [int(value) for value in valuestr.split(",")]
    except ValueError:
        return [-1]


def _parseConfigLine(curline):
    """
    Split a config line into (minutelist, hourlist, datelist, monthlist, weekdaylist,
    command), or None if the line is too short.
    """
    linedata = curline.split(" ")
    if len(linedata) < 6:
        return None
    minutelist = getConfigValue(linedata[0])
    hourlist = getConfigValue(linedata[1])
    datelist = getConfigValue(linedata[2])
    monthlist = [-1]    # Month (linedata[3]) is ignored, certain edge cases are not handled
    weekdaylist = getConfigValue(linedata[4])
    cmd = " ".join(linedata[5:]).strip()
    return minutelist, hourlist, datelist, monthlist, weekdaylist, cmd


def newCommandSchedule(curline):
    """Load config line data as array of Command schedule"""
    parsed = _parseConfigLine(curline)
    if parsed is None:
        return []
    minutelist, hourlist, datelist, monthlist, weekdaylist, cmd = parsed

    return [{"minute": curmin, "hour": curhour, "date": curdate, "month": curmonth,
             "weekday": curweekday, "cmd": cmd}
            for curmin in minutelist
            for curhour in hourlist
            for curdate in datelist
            for curmonth in monthlist
            for curweekday in weekdaylist]


def saveConfigList(fname, configlist):
    """Save updated config file"""
    with open(fname, "w", encoding="utf-8") as f:
        f.write(CONFIG_HEADER)
        for config in configlist:
            f.write(config + "\n")


def removeConfigEntry(fname, entryidx):
    """Remove config line"""
    configlist = loadConfigList(fname)
    if 0 <= entryidx < len(configlist):
        configlist.pop(entryidx)
    saveConfigList(fname, configlist)


def loadConfigList(fname):
    """Load config list (removes invalid data)"""
    result = []
    try:
        with open(fname, "r", encoding="utf-8", errors="replace") as fp:
            for curline in fp:
                curline = curline.strip().replace('\t', ' ')
                # Handle special characters that get encoded
                tmpline = "".join([c for c in curline if 0x20 <= ord(c) <= 0x7e])

                if not tmpline or tmpline[0] == "#":
                    continue
                checkdata = tmpline.split(" ")
                # Don't include every minute type of schedule
                if len(checkdata) > 5 and checkdata[0] != "*":
                    result.append(tmpline)
    except OSError:
        return []
    return result


def formCommandScheduleList(configlist):
    """Form Command Schedule list from config list"""
    result = []
    for config in configlist:
        result = result + newCommandSchedule(config)
    return result


def describeConfigListEntry(configlistitem):
    """Describe config list entry"""
    parsed = _parseConfigLine(configlistitem)
    if parsed is None:
        return ""
    minutelist, hourlist, datelist, monthlist, weekdaylist, cmd = parsed

    cmd = "Startup" if cmd.lower() == "on" else "Shutdown"
    return cmd + " | " + describeSchedule(monthlist, weekdaylist, datelist, hourlist, minutelist)


def describeConfigList(fname):
    """Describe config list and show indices"""
    # 1 is reserved for New schedule
    ctr = 2
    for config in loadConfigList(fname):
        tmpline = describeConfigListEntry(config)
        if len(tmpline) > 0:
            print("  " + str(ctr) + ". ", tmpline)
            ctr = ctr + 1
    if ctr == 2:
        print("  No Existing Schedules")


def checkDateForCommandSchedule(commandschedule, datetimeobj):
    """Check Command schedule if it should fire for the give time"""
    for key, value in (("minute", datetimeobj.minute), ("hour", datetimeobj.hour),
                       ("date", datetimeobj.day), ("month", datetimeobj.month),
                       ("weekday", pythonToRTCWeekday(datetimeobj))):
        testvalue = commandschedule.get(key, -1)
        if 0 <= testvalue != value:
            return False
    return True


def getCommandForTime(commandschedulelist, datetimeobj, checkcmd):
    """Get the command (matching checkcmd, or any if empty) scheduled for the given time"""
    for commandschedule in commandschedulelist:
        testcmd = commandschedule.get("cmd", "")
        if (testcmd.lower() == checkcmd or len(checkcmd) == 0) and len(testcmd) > 0:
            if checkDateForCommandSchedule(commandschedule, datetimeobj):
                return testcmd
    return ""


def getLastMonthDate(year, month):
    """Get Last Date of Month"""
    if month < 12:
        testtime = datetime.datetime(year, month + 1, 1)
    else:
        testtime = datetime.datetime(year + 1, 1, 1)
    testtime = testtime - datetime.timedelta(days=1)
    return testtime.day


def _nextMonth(year, month):
    """(year, month) of the month after the given one."""
    if month < 12:
        return year, month + 1
    return year + 1, 1


def _incrementYear(testtime):
    """The same date next year (the next leap year for 29 Feb)."""
    nextyear = testtime.year + 1
    if testtime.month == 2 and testtime.day == 29:
        # Leap day handling
        while testtime.day > getLastMonthDate(nextyear, testtime.month):
            nextyear = nextyear + 1
    return testtime.replace(year=nextyear)


def _incrementMonth(testtime):
    """The same date in the next month that has that date."""
    nextyear, nextmonth = _nextMonth(testtime.year, testtime.month)
    while testtime.day > getLastMonthDate(nextyear, nextmonth):
        nextyear, nextmonth = _nextMonth(nextyear, nextmonth)
    return testtime.replace(month=nextmonth, year=nextyear)


def incrementCommandScheduleTime(commandschedule, testtime, addmode):
    """
    Increment to the next iteration of command schedule.  addmode is the field to start
    incrementing at (minute, hour, date, month or year); fields fixed by the schedule are
    skipped, and a field at its maximum rolls over into the next field.
    """
    if addmode == "year":
        return _incrementYear(testtime)

    nextmode = {"minute": "hour", "hour": "date", "date": "month"}.get(addmode, "year")
    if commandschedule.get(addmode, -1) >= 0:
        # Fixed by the schedule, move on to the next field
        return incrementCommandScheduleTime(commandschedule, testtime, nextmode)
    if addmode == "month":
        return _incrementMonth(testtime)

    # (current value, maximum value, increment, value to reset to when rolling over)
    current, maximum, delta, reset = {
        "minute": (testtime.minute, 59, datetime.timedelta(minutes=1), {"minute": 0}),
        "hour": (testtime.hour, 23, datetime.timedelta(hours=1), {"hour": 0}),
        "date": (testtime.day, getLastMonthDate(testtime.year, testtime.month),
                 datetime.timedelta(days=1), {"day": 1}),
    }[addmode]
    if current < maximum:
        return testtime + delta
    return incrementCommandScheduleTime(commandschedule, testtime.replace(**reset), nextmode)


def _firstCandidateTime(commandschedule, curtime):
    """
    The first time to consider for a schedule: its fixed fields with the rest taken from
    curtime.  Returns None if the schedule can never fire (e.g. a date that is never valid).
    """
    testminute = commandschedule.get("minute", -1)
    testhour = commandschedule.get("hour", -1)
    testdate = commandschedule.get("date", -1)
    testmonth = commandschedule.get("month", -1)

    tmpminute = testminute if testminute >= 0 else curtime.minute
    tmphour = testhour if testhour >= 0 else curtime.hour
    tmpdate = testdate if testdate >= 0 else curtime.day
    tmpmonth = testmonth if testmonth >= 0 else curtime.month
    tmpyear = curtime.year

    maxmonthdate = getLastMonthDate(tmpyear, tmpmonth)
    if tmpdate > maxmonthdate:
        # Invalid month date
        if testdate < 0:
            tmpdate = maxmonthdate
        else:
            # Date is fixed
            if testminute < 0:
                tmpminute = 0
            if testhour < 0:
                tmphour = 0
            if testmonth < 0 and testdate <= 31:
                # Look for next valid month
                while tmpdate > maxmonthdate:
                    tmpyear, tmpmonth = _nextMonth(tmpyear, tmpmonth)
                    maxmonthdate = getLastMonthDate(tmpyear, tmpmonth)
            elif tmpdate == 29 and tmpmonth == 2:
                # Fixed to leap day
                while tmpdate > maxmonthdate:
                    tmpyear = tmpyear + 1
                    maxmonthdate = getLastMonthDate(tmpyear, tmpmonth)
            else:
                return None
    try:
        return datetime.datetime(tmpyear, tmpmonth, tmpdate, tmphour, tmpminute)
    except ValueError:
        # Force time diff
        return curtime - datetime.timedelta(hours=1)


def _advanceToWeekday(commandschedule, testtime, curtime):
    """
    Move testtime forward to the first time on the scheduled weekday that is not in the
    past.  Returns None if no such time is found within CHECK_LIMIT_YEARS.
    """
    testweekday = commandschedule.get("weekday", -1)
    weekDay = pythonToRTCWeekday(testtime)

    if weekDay != testweekday or (curtime - testtime).total_seconds() > 0:
        # Resulting 0-ed time will be <= the testtime
        if commandschedule.get("minute", -1) < 0:
            testtime = testtime.replace(minute=0)
        if commandschedule.get("hour", -1) < 0:
            testtime = testtime.replace(hour=0)

        dayoffset = testweekday - weekDay
        if dayoffset <= 0:
            dayoffset = dayoffset + 7

        testtime = testtime + datetime.timedelta(days=dayoffset)

    # Just look for the next valid weekday; Can be optimized
    while (not checkDateForCommandSchedule(commandschedule, testtime)
           and (testtime.year - curtime.year) < CHECK_LIMIT_YEARS):
        testtime = testtime + datetime.timedelta(days=7)

    if (testtime.year - curtime.year) >= CHECK_LIMIT_YEARS:
        # Too many iterations, abort/ignore
        return None
    return testtime


def nextScheduleTime(commandschedule, curtime):
    """
    The next time after curtime that the schedule fires, or None if it never does (within
    CHECK_LIMIT_YEARS).
    """
    testtime = _firstCandidateTime(commandschedule, curtime)
    if testtime is None:
        return None

    if commandschedule.get("weekday", -1) >= 0:
        testtime = _advanceToWeekday(commandschedule, testtime, curtime)
        if testtime is None:
            return None

    # Find next iteration that's greater than the current time (Day of Week check
    # already handled)
    if (curtime - testtime).total_seconds() > 0:
        while (curtime - testtime).total_seconds() >= 0:
            testtime = incrementCommandScheduleTime(commandschedule, testtime, "minute")

    if (curtime - testtime).total_seconds() < 0:
        return testtime
    return None


def setNextAlarm(commandschedulelist, prevdatetime):
    """
    Set the RTC alarm for the next "on" command of the schedule.  Returns the time of the
    alarm (or the current time if there is none, so it is checked again next time).
    """
    curtime = datetime.datetime.now()
    if prevdatetime > curtime:
        return prevdatetime

    nextcommandschedule = None
    # To be sure it's later than any schedule
    nextcommandtime = curtime.replace(year=curtime.year + CHECK_LIMIT_YEARS)

    for commandschedule in commandschedulelist:
        if commandschedule.get("cmd", "").lower() != "on":
            continue
        testtime = nextScheduleTime(commandschedule, curtime)
        if testtime is not None and nextcommandtime > testtime:
            nextcommandschedule = commandschedule
            nextcommandtime = testtime

    if nextcommandschedule is None:
        removeRTCAlarm()
        # This will ensure that this will be replaced next iteration
        return curtime

    # Schedule Alarm
    weekday = nextcommandschedule.get("weekday", -1)
    date = nextcommandschedule.get("date", -1)
    if weekday >= 0 or date > 0:
        # Set alarm based on hour/minute of next occurrence to factor in timezone changes
        setRTCAlarm(True, weekday, date, nextcommandtime.hour, nextcommandtime.minute)
    else:
        # no date,weekday involved just shift the hour and minute accordingly
        setRTCAlarm(True, weekday, date, nextcommandschedule.get("hour", -1),
                    nextcommandschedule.get("minute", -1))
    return nextcommandtime


def runService():
    """The RTC daemon: sync the clock, then keep the alarm set and handle shutdowns."""
    syncSystemTime()
    commandschedulelist = formCommandScheduleList(loadConfigList(RTC_CONFIGFILE))
    nextrtcalarmtime = setNextAlarm(commandschedulelist, datetime.datetime.now())
    while True:
        clearRTCAlarmFlag()
        clearRTCTimerFlag()

        tmpcurrenttime = datetime.datetime.now()
        if nextrtcalarmtime <= tmpcurrenttime:
            # Update RTC Alarm to next iteration
            nextrtcalarmtime = setNextAlarm(commandschedulelist, nextrtcalarmtime)
        elif len(getCommandForTime(commandschedulelist, tmpcurrenttime, "off")) > 0:
            # Shutdown detected, issue command then end service loop
            os.system("shutdown now -h")
            # Sleep while command executes (prevents service to restart)
            time.sleep(60)
            return

        time.sleep(60)


def _scheduleIndex(argv):
    """The 0-based schedule index from argv[2] (displayed starting at 2), or None."""
    if len(argv) > 2 and argv[2].isdigit():
        return int(argv[2]) - 2
    return None


def _showSchedule(argv):
    """Describe the schedule entry whose (displayed) index is argv[2]."""
    configidx = _scheduleIndex(argv)
    if configidx is None:
        return
    configlist = loadConfigList(RTC_CONFIGFILE)
    if 0 <= configidx < len(configlist):
        print("  ", describeConfigListEntry(configlist[configidx]))
    else:
        print("   Invalid Schedule")


def _removeSchedule(argv):
    """Remove the schedule entry whose (displayed) index is argv[2]."""
    configidx = _scheduleIndex(argv)
    if configidx is not None:
        removeConfigEntry(RTC_CONFIGFILE, configidx)


def _updateRTCTime():
    """Set the RTC from the system clock, and show the result."""
    setRTCdatetime(datetime.datetime.now())
    print("RTC Time:", getRTCdatetime())


COMMANDS = {
    "CLEAN": lambda argv: (removeRTCAlarm(), removeRTCTimer()),
    "SHUTDOWN": lambda argv: (clearRTCAlarmFlag(), clearRTCTimerFlag()),
    "GETRTCTIME": lambda argv: print("RTC Time:", getRTCdatetime()),
    "UPDATERTCTIME": lambda argv: _updateRTCTime(),
    "GETSCHEDULELIST": lambda argv: describeConfigList(RTC_CONFIGFILE),
    "SHOWSCHEDULE": _showSchedule,
    "REMOVESCHEDULE": _removeSchedule,
    "SERVICE": lambda argv: runService(),
}


def main(argv):
    """Process the command given on the command line."""
    if len(argv) > 1 and argv[1].upper() in COMMANDS:
        COMMANDS[argv[1].upper()](argv)


if __name__ == "__main__":
    main(sys.argv)

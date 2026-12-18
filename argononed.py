#!/usr/bin/python3
"""
This script sets the fan speed and monitors power button events.

Fan Speed is set by sending 0 to 100 to the MCU (Micro Controller Unit)
The values will be interpreted as the percentage of fan speed, 100% being maximum

Power button events are sent as a pulse signal to BCM Pin 4 (BOARD P7)
A pulse width of 20-30ms indicates reboot request (double-tap)
A pulse width of 40-50ms indicates shutdown request (hold and release after 3 secs)

Standard Deployment/Triggers:
 * Raspbian, OSMC: Runs as service via /lib/systemd/system/argononed.service
 * lakka, libreelec: Runs as service via /storage/.config/system.d/argononed.service
 * recalbox: Runs as service via /etc/init.d/
"""

# For Libreelec/Lakka, note that we need to add system paths
# import sys
# sys.path.append('/storage/.kodi/addons/virtual.rpi-tools/lib')
import sys
import os
import time
import datetime
from threading import Thread
from queue import Queue

import smbus
from RPi import GPIO

sys.path.append("/etc/argon/")
# pylint: disable=wrong-import-position
from argonsysinfo import (argonsysinfo_getCurrentFanSpeed, argonsysinfo_recordCurrentFanSpeed,
                          argonsysinfo_getcputemp, argonsysinfo_getmaxhddtemp,
                          argonsysinfo_gethddtemp, argonsysinfo_listcpuusage,
                          argonsysinfo_listhddusage, argonsysinfo_diskusage,
                          argonsysinfo_listraid, argonsysinfo_getram,
                          argonsysinfo_getipList, argonsysinfo_kbstr)
from argonlogging import enableLogging, logDebug, logInfo, logError
from argonconfig import (loadCPUFanConfig, loadHDDFanConfig, loadOLEDConfig, loadTempConfig,
                         loadDebugMode)
from version import ARGON_VERSION

try:
    import argoneonoled as oled
    OLED_ENABLED = True
except ImportError:
    oled = None
    OLED_ENABLED = False
# pylint: enable=wrong-import-position

# Initialize I2C Bus
bus = smbus.SMBus(1 if GPIO.RPI_REVISION in (2, 3) else 0)

ADDR_FAN = 0x1a
PIN_SHUTDOWN = 4

WEEKDAYNAMELIST = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHLIST = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

FONTWD_SML = 6       # Maps to 6x8
FONTWD_REG = 8       # Maps to 8x16
STD_LEFT_OFFSET = 54
DEGREE_SIGN = chr(167)


def setupGPIO():
    """Configure the power button pin."""
    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(PIN_SHUTDOWN, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)


def pulseAction(pulsetime):
    """
    Map the width of a power button pulse (in 10ms units) to the action to take:
    "REBOOT", "SHUTDOWN", "OLEDSWITCH" or None.
    """
    if 2 <= pulsetime <= 3:
        return "REBOOT"
    if 4 <= pulsetime <= 5:
        return "SHUTDOWN"
    if 6 <= pulsetime <= 7:
        return "OLEDSWITCH"
    return None


def shutdown_check(writeq):
    """
    Thread that monitors activity on the shutdown pin.  The pulse width is measured, and the
    corresponding shell command will be issued.
    """
    while True:
        pulsetime = 1
        GPIO.wait_for_edge(PIN_SHUTDOWN, GPIO.RISING)
        time.sleep(0.01)
        while GPIO.input(PIN_SHUTDOWN) == GPIO.HIGH:
            time.sleep(0.01)
            pulsetime += 1
        action = pulseAction(pulsetime)
        if action == "REBOOT":
            writeq.put("OLEDSTOP")
            os.system("reboot")
        elif action == "SHUTDOWN":
            writeq.put("OLEDSTOP")
            os.system("shutdown now -h")
        elif action == "OLEDSWITCH":
            writeq.put("OLEDSWITCH")


def get_fanspeed(tempval, configlist):
    """
    Returns the corresponding fan speed for the given temperature. The
    configuration data is a dict mapping temperature thresholds to fan speeds.
    """
    retval = 0
    for k in configlist.keys():
        if tempval >= float(k):
            retval = int(configlist[k])
            logDebug(f"Temperature ({tempval}) >= {k} suggesting fanspeed of {retval}")
    logDebug(f"Returning fanspeed of {retval}")
    return retval


def setFanOff():
    """Turn the fan off."""
    setFanSpeed(overrideSpeed=0)


def setFanFlatOut():
    """Run the fan at full speed."""
    setFanSpeed(overrideSpeed=100)


def setFanSpeed(overrideSpeed: int = None, instantaneous: bool = True):
    """
    Set the fanspeed.  Support override (overrideSpeed) with a specific value, and
    an instantaneous change.  Lowering the speed is delayed by 30 seconds unless
    instantaneous is set, to prevent fluctuations.  Some hardware does not like the sudden
    change, it wants the speed set to 100% THEN changed to the new value.
    """
    prevspeed = argonsysinfo_getCurrentFanSpeed()
    if not prevspeed:
        prevspeed = 0
        argonsysinfo_recordCurrentFanSpeed(prevspeed)

    if overrideSpeed is not None:
        newspeed = overrideSpeed
    else:
        newspeed = max(get_fanspeed(argonsysinfo_getcputemp(), loadCPUFanConfig()),
                       get_fanspeed(argonsysinfo_getmaxhddtemp(), loadHDDFanConfig()))
        if newspeed < prevspeed and not instantaneous:
            # Pause 30s before speed reduction to prevent fluctuations
            time.sleep(30)

    # Make sure the value is in 0-100 range
    newspeed = max(min(100, newspeed), 0)
    if overrideSpeed is not None or prevspeed != newspeed:
        try:
            if newspeed > 0:
                # Spin up to prevent issues on older units
                bus.write_byte(ADDR_FAN, 100)
                time.sleep(1)
            bus.write_byte(ADDR_FAN, int(newspeed))
            logDebug(f"writing to fan port, speed {newspeed}")
            argonsysinfo_recordCurrentFanSpeed(newspeed)
        except OSError:
            logError("Error trying to update fan speed.")
            return prevspeed
    return newspeed


def temp_check():
    """
    Main thread for processing the temperature check functionality. Sets fan speed once
    a minute. Starts with the fan off.
    """
    setFanOff()
    while True:
        setFanSpeed(instantaneous=False)
        time.sleep(60)


def formatTemperature(celsius, scale):
    """Format a temperature for the OLED, converting to Fahrenheit if scale is not 'C'."""
    if scale == "C":
        return str(celsius)[0:4]
    return str(32 + 9 * celsius / 5)[0:5]


def raidStatus(state):
    """Pick the most relevant part of a RAID state such as "clean, degraded, recovering"."""
    statusList = state.split(", ")
    return statusList[min(len(statusList), 3) - 1].capitalize()


class ScreenRenderer:
    """
    Draws the individual OLED screens.  Screens that have more data than fits on a page
    (e.g. several disks) keep the remainder in self.curlist, and are shown again until it
    is empty.  Every draw method returns True if something was drawn, False if there was
    nothing to show (so the display moves on to the next screen).
    """

    def __init__(self, temperature):
        self.width = oled.oled_getmaxX()
        self.temperature = temperature
        self.curlist = []
        self.cpuusagelist = []
        # Used to calculate bandwidth
        self.prevData = argonsysinfo_diskusage()
        self.prevTime = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        self.timespan = 1

    def draw(self, screen):
        """Draw the named screen.  Unknown names show the clock."""
        handler = getattr(self, "draw_" + screen, self.draw_clock)
        try:
            return handler()
        except Exception as error:  # pylint: disable=broad-exception-caught
            # Never let a failure to gather data kill the display thread
            logError(f"Error processing information for {screen.upper()} display: {error}")
            self.curlist = []
            return False

    def draw_cpu(self):
        """CPU usage, a bar per core."""
        if not self.curlist:
            if not self.cpuusagelist:
                self.cpuusagelist = argonsysinfo_listcpuusage()
            self.curlist = self.cpuusagelist
        if not self.curlist:
            return False
        oled.oled_loadbg("bgcpu")
        yoffset = 0
        for _ in range(4):
            if not self.curlist:
                break
            tmpitem = self.curlist.pop(0)
            oled.oled_writetext(tmpitem["title"] + ": " + str(tmpitem["value"]) + "%",
                                STD_LEFT_OFFSET, yoffset, FONTWD_SML)
            oled.oled_drawfilledrectangle(
                STD_LEFT_OFFSET, yoffset + 12,
                int((self.width - STD_LEFT_OFFSET - 4) * tmpitem["value"] / 100), 2)
            yoffset = yoffset + 16
        return True

    def draw_storage(self):
        """Storage size and percent used for each disk."""
        if not self.curlist:
            tmpobj = argonsysinfo_listhddusage()
            for curdev, info in tmpobj.items():
                self.curlist.append({"title": curdev,
                                     "value": argonsysinfo_kbstr(info['total']),
                                     "usage": int(info['percent'])})
        if not self.curlist:
            return False
        oled.oled_loadbg("bgstorage")
        yoffset = 16
        for _ in range(3):
            if not self.curlist:
                break
            tmpitem = self.curlist.pop(0)
            # Right column first, safer to overwrite white space
            oled.oled_writetextaligned(tmpitem["value"], 77, yoffset, self.width - 77, 2,
                                       FONTWD_SML)
            oled.oled_writetextaligned(str(tmpitem["usage"]) + "%", 50, yoffset, 74 - 50, 2,
                                       FONTWD_SML)
            oled.oled_writetext(tmpitem["title"][0:8], 0, yoffset, FONTWD_SML)
            yoffset = yoffset + 16
        return True

    def draw_bandwidth(self):
        """Read and write bandwidth of each disk since the previous sample."""
        if not self.curlist:
            diskdata = argonsysinfo_diskusage()
            for istop in diskdata:
                for istart in self.prevData:
                    if istop['disk'] == istart['disk']:
                        istart['readsector'] = istop['readsector'] - istart['readsector']
                        istart['writesector'] = istop['writesector'] - istart['writesector']
            self.curlist = self.prevData
            self.prevData = diskdata
            stoptime = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            self.timespan = (stoptime - self.prevTime) / 1000000000
            self.prevTime = stoptime
        if not self.curlist:
            return False

        oled.oled_clearbuffer()
        oled.oled_writetextaligned("BANDWIDTH", 0, 0, self.width, 1, FONTWD_SML)
        oled.oled_writetextaligned("Write", 77, 16, self.width - 77, 2, FONTWD_SML)
        oled.oled_writetextaligned("Read", 50, 16, 74 - 50, 2, FONTWD_SML)
        oled.oled_writetext("Device", 0, 16, FONTWD_SML)

        yoffset = 32
        for _ in range(2):
            if not self.curlist:
                break
            item = self.curlist.pop(0)
            bandwidth = int((item['writesector'] / 2) / self.timespan)
            oled.oled_writetextaligned(argonsysinfo_kbstr(bandwidth), 77, yoffset,
                                       self.width - 77, 2, FONTWD_SML)
            bandwidth = int((item['readsector'] / 2) / self.timespan)
            oled.oled_writetextaligned(argonsysinfo_kbstr(bandwidth), 50, yoffset, 74 - 50, 2,
                                       FONTWD_SML)
            oled.oled_writetext(item['disk'], 0, yoffset, FONTWD_SML)
            yoffset = yoffset + 16
        return True

    def draw_raid(self):
        """Status of each RAID array, one per page."""
        if not self.curlist:
            self.curlist = argonsysinfo_listraid()['raidlist']
        if not self.curlist:
            return False
        oled.oled_loadbg("bgraid")
        tmpitem = self.curlist.pop(0)
        info = tmpitem["info"]
        oled.oled_writetextaligned(tmpitem["title"], 0, 0, STD_LEFT_OFFSET, 1, FONTWD_SML)
        oled.oled_writetextaligned(tmpitem["value"], 0, 8, STD_LEFT_OFFSET, 1, FONTWD_SML)
        oled.oled_writetextaligned(argonsysinfo_kbstr(info["size"]), 0, 56, STD_LEFT_OFFSET, 1,
                                   FONTWD_SML)
        status = raidStatus(info['state'])
        oled.oled_writetext(status, STD_LEFT_OFFSET, 8, FONTWD_SML)
        rebuild = info['resync']
        if len(rebuild) > 0:
            label = "Progess: " if status.lower() == "checking" else "Rebuild: "
            oled.oled_writetext(label + rebuild.split(" ")[0], STD_LEFT_OFFSET, 16, FONTWD_SML)
        devices = str(int(info["devices"]))
        for label, key, yoffset in (("Active:", "active", 32),
                                    ("Working:", "working", 40),
                                    ("Failed:", "failed", 48)):
            oled.oled_writetext(label + str(int(info[key])) + "/" + devices,
                                STD_LEFT_OFFSET, yoffset, FONTWD_SML)
        return True

    def draw_ram(self):
        """Free memory percentage, and total memory."""
        oled.oled_loadbg("bgram")
        tmpraminfo = argonsysinfo_getram()
        boxwidth = self.width - STD_LEFT_OFFSET
        oled.oled_writetextaligned(tmpraminfo["percent"] + "%", STD_LEFT_OFFSET, 8, boxwidth, 1,
                                   FONTWD_REG)
        oled.oled_writetextaligned("of", STD_LEFT_OFFSET, 24, boxwidth, 1, FONTWD_REG)
        oled.oled_writetextaligned(tmpraminfo["gb"] + "GB", STD_LEFT_OFFSET, 40, boxwidth, 1,
                                   FONTWD_REG)
        return True

    def draw_temp(self):
        """CPU temperature (and disk min/max if known), with a bar for the highest."""
        oled.oled_loadbg("bgtemp")
        hddtemps = list(argonsysinfo_gethddtemp().values())
        cpucval = argonsysinfo_getcputemp()
        unit = DEGREE_SIGN + self.temperature
        if hddtemps:
            maxcval = max(*hddtemps, cpucval)
            alltempobj = {"cpu": cpucval, "hdd min": min(hddtemps), "hdd max": max(hddtemps)}
            displayrowht = 8
            displayrow = 8
            for curdev, value in alltempobj.items():
                tmpstr = formatTemperature(value, self.temperature)
                if len(curdev) <= 3:
                    oled.oled_writetext(curdev.upper() + ": " + tmpstr + unit,
                                        STD_LEFT_OFFSET, displayrow, FONTWD_SML)
                else:
                    oled.oled_writetext(curdev.upper() + ":", STD_LEFT_OFFSET, displayrow,
                                        FONTWD_SML)
                    oled.oled_writetext("     " + tmpstr + unit, STD_LEFT_OFFSET,
                                        displayrow + displayrowht, FONTWD_SML)
                displayrow = displayrow + displayrowht * 2
        else:
            maxcval = cpucval
            oled.oled_writetextaligned(formatTemperature(cpucval, self.temperature) + unit,
                                       STD_LEFT_OFFSET, 24, self.width - STD_LEFT_OFFSET, 1,
                                       FONTWD_REG)

        # Temperature Bar: 40C is min, 80C is max
        maxht = 21
        barht = max(1, min(maxht, int(maxht * (maxcval - 40) / 40)))
        oled.oled_drawfilledrectangle(24, 20 + (maxht - barht), 3, barht, 2)
        return True

    def draw_ip(self):
        """Interface name and IP address, one per page."""
        if not self.curlist:
            self.curlist = argonsysinfo_getipList()
        if not self.curlist:
            return False
        item = self.curlist.pop(0)
        oled.oled_loadbg("bgip")
        oled.oled_writetextaligned(item[0], 0, 0, self.width, 1, FONTWD_REG)
        oled.oled_writetextaligned(item[1], 0, 16, self.width, 1, FONTWD_REG)
        return True

    def draw_clock(self):
        """Date, day of the week and time (HH:MM)."""
        oled.oled_loadbg("bgtime")
        curtime = datetime.datetime.now()
        boxwidth = self.width - STD_LEFT_OFFSET

        # Month/Day
        outstr = MONTHLIST[curtime.month - 1] + f"{curtime.day:>2}"
        oled.oled_writetextaligned(outstr, STD_LEFT_OFFSET, 8, boxwidth, 1, FONTWD_REG)

        # Day of Week
        oled.oled_writetextaligned(WEEKDAYNAMELIST[curtime.weekday()], STD_LEFT_OFFSET, 24,
                                   boxwidth, 1, FONTWD_REG)

        # Time
        outstr = f"{curtime.hour:02}:{curtime.minute:02}"
        oled.oled_writetextaligned(outstr, STD_LEFT_OFFSET, 40, boxwidth, 1, FONTWD_REG)
        return True


class ScreenSaver:
    """Tracks idle seconds, and blanks the screen once the timeout is reached."""

    def __init__(self, timeout):
        self.timeout = timeout
        self.counter = 0
        self.active = False

    def reset(self):
        """Activity seen; the screen may be shown again."""
        self.active = False
        self.counter = 0

    def tick(self):
        """Count a second of inactivity, blanking the display if the timeout is reached."""
        self.counter = self.counter + 1
        if self.timeout <= self.counter and not self.active:
            self.active = True
            oled.oled_fill(0)
            oled.oled_reset()
            oled.oled_power(False)


def loadDisplaySettings():
    """
    Return (screen saver seconds, seconds per screen, list of screens) from the OLED
    configuration.  The list is empty if the display is disabled.
    """
    screensaversec = 120
    screenjogtime = 0
    screenenabled = ["clock", "ip"]

    tmpconfig = loadOLEDConfig()
    if "screensaver" in tmpconfig:
        screensaversec = int(tmpconfig["screensaver"])
    if "screenduration" in tmpconfig:
        screenjogtime = int(tmpconfig["screenduration"])
    if "screenlist" in tmpconfig:
        screenenabled = tmpconfig["screenlist"].replace("\"", "").split(" ")
    if tmpconfig.get("enabled") == "N":
        screenenabled = []
    return screensaversec, screenjogtime, screenenabled


def waitForEvent(readq, screenjogtime, screensaver, renderer):
    """
    Wait while a screen is displayed.  Returns "OLEDSWITCH" if the button asked for the next
    screen, "OLEDSTOP" if the display should shut down, "REFRESH" if the screen should be
    redrawn (once a minute) or "TIMEOUT" once the screen has been shown for screenjogtime
    seconds.
    """
    timeoutcounter = 0
    while timeoutcounter < screenjogtime or screenjogtime == 0:
        qdata = readq.get() if not readq.empty() else ""
        if qdata in ("OLEDSWITCH", "OLEDSTOP"):
            return qdata

        screensaver.tick()
        if timeoutcounter == 0:
            # Use 1 sec sleep get CPU usage
            renderer.cpuusagelist = argonsysinfo_listcpuusage(1)
        else:
            time.sleep(1)

        timeoutcounter = timeoutcounter + 1
        if timeoutcounter >= 60 and not screensaver.active:
            # Refresh data every minute, unless screensaver got triggered
            return "REFRESH"
    return "TIMEOUT"


def display_loop(readq):
    """
    Thread that updates the OLED, cycling through the configured screens.  Messages on
    readq (from the power button thread) switch screens or stop the display.
    """
    temperature = loadTempConfig()
    print("Temperature config is " + temperature)

    screensaversec, screenjogtime, screenenabled = loadDisplaySettings()
    screensaver = ScreenSaver(screensaversec)
    renderer = ScreenRenderer(temperature)

    curscreen = ""
    screenid = 0
    screenjogflag = 0  # start with screenid 0

    while len(screenenabled) > 0:
        if len(renderer.curlist) == 0 and screenjogflag == 1:
            screensaver.reset()
            screenid = (screenid + 1) % len(screenenabled)
        prevscreen = curscreen
        curscreen = screenenabled[screenid]

        # A jog time of 0 means only switch manually
        screenjogflag = 0 if screenjogtime == 0 else 1

        if not renderer.draw(curscreen):
            # Next page due to error/no data
            screenjogflag = 1
            continue

        if not screensaver.active:
            # Update screen if not screen saver mode
            oled.oled_power(True)
            oled.oled_flushimage(prevscreen != curscreen)
            oled.oled_reset()

        event = waitForEvent(readq, screenjogtime, screensaver, renderer)
        if event == "OLEDSWITCH":
            screenjogflag = 1
            screensaver.reset()
        elif event == "OLEDSTOP":
            break
        elif event == "REFRESH":
            screenjogflag = 0
    display_defaultimg()


def display_defaultimg():
    """Blank the display."""
    oled.oled_fill(0)
    oled.oled_reset()


def startService():
    """Start the power button, temperature and (if available) OLED threads."""
    logInfo("argononed service version " + ARGON_VERSION + " starting.")
    ipcq = Queue()
    threads = [Thread(target=shutdown_check, args=(ipcq,)),
               Thread(target=temp_check)]
    if OLED_ENABLED:
        threads.append(Thread(target=display_loop, args=(ipcq,)))
    for thread in threads:
        thread.start()
    ipcq.join()


def main(argv):
    """Process the command given on the command line."""
    if len(argv) <= 1:
        return
    enableLogging(loadDebugMode())
    setupGPIO()

    cmd = argv[1].upper()
    if cmd == "SHUTDOWN":
        # Signal poweroff
        logInfo("SHUTDOWN requested via shutdown of command of argononed service")
        setFanOff()
        bus.write_byte(ADDR_FAN, 0xFF)

    elif cmd == "FANOFF":
        # Turn off fan
        setFanOff()
        logInfo("FANOFF requested via fanoff command of the argononed service")
        if OLED_ENABLED:
            display_defaultimg()

    elif cmd == "SERVICE":
        # Starts the power button and temperature monitor threads
        try:
            startService()
        except:  # pylint: disable=bare-except
            GPIO.cleanup()

    elif cmd == "VERSION":
        print("Version: " + ARGON_VERSION)


if __name__ == "__main__":
    main(sys.argv)

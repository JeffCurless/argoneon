#!/usr/bin/python3
"""
Misc methods to retrieve system information: CPU, memory, temperatures, storage, RAID,
network addresses and the recorded fan speed.
"""

import os
import time
import socket
from pathlib import Path

import psutil

FANSPEED_FILE = Path('/tmp/fanspeed.txt')

SMARTCTL = "/usr/sbin/smartctl"

# Map from the "key : value" lines of `mdadm -D` to the keys we return
RAID_DETAIL_FIELDS = {
    "raid level": "raidtype",
    "array size": "size",
    "used dev size": "used",
    "state": "state",
    "total devices": "devices",
    "active devices": "active",
    "working devices": "working",
    "failed devices": "failed",
    "spare devices": "spare",
    "rebuild status": "resync",
    "resync status": "resync",
    "check status": "resync",
}


def checkPermission():
    """
    Determine if the user can properly execute the script.  Must have sudo or be root
    """
    return 'SUDO_UID' in os.environ or os.geteuid() == 0


def _readLines(fname):
    """Return the lines of a (proc/sys) file."""
    with open(fname, "r", encoding="utf-8") as tempfp:
        return tempfp.readlines()


def _runCommand(cmd):
    """Run a shell command, returning its standard output as a string."""
    with os.popen(cmd) as command:
        return command.read()


def _isScsiDisk(devname):
    """True for sdX and hdX style device names."""
    return devname[0:2] in ("sd", "hd")


def argonsysinfo_getCurrentFanSpeed():
    """ Get the current fanspeed of the system, by reading a file we have stored the speed in.
    This allows other applications for determine what the current fan speed is, as we cannot
    read (apparently) from the device when we set the speed.
    """
    try:
        return int(float(FANSPEED_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def argonsysinfo_recordCurrentFanSpeed(theSpeed):
    """ Record the current fanspeed for external applications to use.
    """
    try:
        FANSPEED_FILE.write_text(str(theSpeed), encoding="utf-8")
    except OSError:
        pass


def argonsysinfo_listcpuusage(sleepsec=1):
    """
    Return a list of {"title": cpuname, "value": percent} for each CPU core, measured over
    sleepsec seconds.
    """
    outputlist = []
    curusage_a = argonsysinfo_getcpuusagesnapshot()
    time.sleep(sleepsec)
    curusage_b = argonsysinfo_getcpuusagesnapshot()

    for cpuname, usage_a in curusage_a.items():
        if cpuname == "cpu":
            continue
        usage_b = curusage_b[cpuname]
        if usage_a["total"] == usage_b["total"]:
            outputlist.append({"title": cpuname, "value": 0})
        else:
            total = usage_b["total"] - usage_a["total"]
            idle = usage_b["idle"] - usage_a["idle"]
            outputlist.append({"title": cpuname, "value": int(100 * (total - idle) / total)})
    return outputlist


def argonsysinfo_getcpuusagesnapshot():
    """
    Read /proc/stat and return {cpuname: {"total": jiffies, "idle": idle+iowait jiffies}}.
    """
    cpupercent = {}
    try:
        # user, nice, system, idle, iowait, irc, softirq, steal, guest, guest nice
        for temp in _readLines("/proc/stat"):
            infolist = temp.split()
            if not infolist or not infolist[0].startswith("cpu"):
                continue
            values = [int(value) for value in infolist[1:]]
            total = sum(values)
            idle = sum(values[3:5])
            if total > 0:
                cpupercent[infolist[0]] = {"total": total, "idle": idle}
    except OSError:
        pass
    return cpupercent


def argonsysinfo_liststoragetotal():
    """
    Return a list of {"title": device, "value": size} for each whole disk listed in
    /proc/partitions.
    """
    outputlist = []
    try:
        for temp in _readLines("/proc/partitions"):
            infolist = temp.split()
            if len(infolist) < 4 or infolist[3] == "name":
                continue
            devname = infolist[3]
            if devname[0:3] == "ram":
                continue
            if _isScsiDisk(devname):
                wholedisk = not devname[-1].isdigit()
            else:
                # SD Cards / NVMe: partitions end in pN
                wholedisk = devname[-2] != "p"
            if wholedisk:
                outputlist.append({"title": devname,
                                   "value": argonsysinfo_kbstr(int(infolist[2]))})
    except OSError:
        pass
    return outputlist


def argonsysinfo_getram():
    """
    Return {'percent': free percent, 'gb': total GB} (both strings) from /proc/meminfo.
    Buffers and Cache are counted as free.
    """
    totalram = 0
    totalfree = 0
    for temp in _readLines("/proc/meminfo"):
        infolist = temp.split()
        if len(infolist) >= 2:
            if infolist[0] == "MemTotal:":
                totalram = int(infolist[1])
            elif infolist[0] in ("MemFree:", "Buffers:", "Cached:"):
                totalfree = totalfree + int(infolist[1])
    if totalram == 0:
        return {'percent': '0', 'gb': '0'}
    return {'percent': str(int(100 * totalfree / totalram)),
            'gb': str((totalram + 512 * 1024) >> 20)}


def argonsysinfo_getmaxhddtemp():
    """
    Return the highest temperature of any disk in the system, 0 if unknown.
    """
    try:
        return max(argonsysinfo_gethddtemp().values(), default=0)
    except (OSError, ValueError):
        return 0


def argonsysinfo_getcputemp():
    """
    Return the CPU temperature in degrees C, or 0 if it cannot be read.
    """
    try:
        temp = _readLines("/sys/class/thermal/thermal_zone0/temp")[0]
        return float(int(temp) / 1000)
    except (OSError, IndexError, ValueError):
        return 0


def _getSmartTemp(smartCmd):
    """
    Run a smartctl command, and extract the temperature from the output.  Returns None if no
    temperature could be determined.
    """
    if not checkPermission() and not smartCmd.startswith("sudo"):
        smartCmd = "sudo " + smartCmd
    try:
        smartctlOutRaw = _runCommand(smartCmd)
    except OSError as error:
        print(error)
        return None
    if 'scsi error unsupported scsi opcode' in smartctlOutRaw:
        return None

    smartctlOut = [line for line in smartctlOutRaw.split('\n') if line]

    # (line prefix, index of the temperature field) in order of preference
    for smartAttr, fieldidx in (("194", 9), ("190", 9), ("Temperature:", 1)):
        matches = [line for line in smartctlOut if line.startswith(smartAttr)]
        if not matches:
            continue
        parts = matches[0].split()
        try:
            return float(parts[fieldidx])
        except (IndexError, ValueError):
            continue
    return None


def argonsysinfo_gethddtemp():
    """
    Return {device: temperature C} for every sd/hd disk that smartctl can report on.
    """
    outputobj = {}
    if not os.path.exists(SMARTCTL):
        return outputobj

    tmp = _runCommand("lsblk | grep -e '0 disk' | awk '{print $1}'")
    for curdev in [line for line in tmp.split("\n") if line]:
        if not _isScsiDisk(curdev):
            continue
        theTemp = _getSmartTemp(f"{SMARTCTL} -d sat -n standby,0 -A /dev/{curdev}")
        if not theTemp:
            theTemp = _getSmartTemp(f"{SMARTCTL} -n standby,0 -A /dev/{curdev}")
        if theTemp:
            outputobj[curdev] = theTemp
    return outputobj


def argonsysinfo_getip():
    """
    Return the IP address of the interface used for the default route, or 'N/A'.
    """
    st = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Connect to nonexistent device
        st.connect(('254.255.255.255', 1))
        ipaddr = st.getsockname()[0]
    except OSError:
        ipaddr = 'N/A'
    finally:
        st.close()
    return ipaddr


def get_ip_addresses(family):
    """
    Generate (interface, address) for every address of the given family, skipping the
    loopback and any bridge interfaces.
    """
    for interface, snics in psutil.net_if_addrs().items():
        if interface != "lo" and not interface.startswith("br"):
            for snic in snics:
                if snic.family == family:
                    yield (interface, snic.address)


def argonsysinfo_getipList():
    """
    Return a list of (interface, IPv4 address) tuples.
    """
    return list(get_ip_addresses(socket.AF_INET))


def argonsysinfo_getrootdev():
    """
    Return the device mounted as /, or "" if it cannot be found.
    """
    for temp in _runCommand('mount').split("\n"):
        infolist = temp.split()
        if len(infolist) >= 3 and infolist[2] == "/":
            return infolist[0]
    return ""


def _dfDeviceName(curdev, rootdev, raidinfo, raiddevlist, mapper):
    """
    Translate a /dev/xxx partition reported by df into the name of the disk it is on.
    Returns None if the device is part of a RAID array (it is reported via the array).
    """
    if curdev == "/dev/root" and rootdev != "":
        curdev = rootdev

    curdev = curdev[curdev.rfind("/") + 1:]
    if curdev in raidinfo['hddlist']:
        return None
    if curdev not in raiddevlist and not mapper:
        if _isScsiDisk(curdev):
            curdev = curdev[0:-1]
        else:
            curdev = curdev[0:-2]
    return curdev


def argonsysinfo_listhddusage():
    """
    Return {disk: {"used": KB, "total": KB, "percent": used percent}} for every disk with a
    mounted filesystem.  Devices that are part of a RAID array are reported as the array.
    Device mapper devices also get a "mapper" key naming the underlying dm device.
    """
    outputobj = {}
    raidinfo = argonsysinfo_listraid()
    raiddevlist = [raid['title'] for raid in raidinfo['raidlist']]
    rootdev = argonsysinfo_getrootdev()

    for temp in _runCommand('df').split("\n"):
        infolist = temp.split()
        if len(infolist) < 6 or infolist[1] == "Size":
            continue
        if not infolist[0].startswith("/dev/"):
            continue
        mapper = None
        if infolist[0].startswith('/dev/mapper/'):
            mapper = Path(infolist[0]).readlink().name

        curdev = _dfDeviceName(infolist[0], rootdev, raidinfo, raiddevlist, mapper)
        if curdev is None:
            continue

        if curdev not in outputobj:
            outputobj[curdev] = {"used": 0, "total": 0, "percent": 0}
            if mapper:
                outputobj[curdev]["mapper"] = mapper

        entry = outputobj[curdev]
        entry["used"] += int(infolist[2])
        entry["total"] += int(infolist[1])
        if entry["total"] > 0:
            entry["percent"] = round((entry["used"] / entry["total"]) * 100, 1)

    return outputobj


def argonsysinfo_kbstr(kbval, wholenumbers=True):
    """
    Convert a KB value into a human readable string such as 12GB.  If wholenumbers is False
    values under 100 get a single decimal place.
    """
    remainder = 0
    suffixidx = 0
    suffixlist = ["KB", "MB", "GB", "TB"]
    while kbval > 1023 and suffixidx < len(suffixlist) - 1:
        remainder = kbval & 1023
        kbval = kbval >> 10
        suffixidx = suffixidx + 1

    remainderstr = ""
    if kbval < 100 and not wholenumbers:
        remainder = int((remainder + 50) / 100)
        if remainder > 0:
            remainderstr = "." + str(remainder)
    elif remainder >= 500:
        kbval = kbval + 1
    return str(kbval) + remainderstr + suffixlist[suffixidx]


def argonsysinfo_listraid():
    """
    Parse /proc/mdstat.  Returns {'raidlist': [{"title", "value", "info"}...],
    'hddlist': [devices that are members of an array]}.
    """
    hddlist = []
    outputlist = []
    try:
        alllines = _readLines("/proc/mdstat")
    except OSError:
        # No raid
        alllines = []

    for temp in alllines:
        infolist = temp.split()
        # Check if raid info, e.g. "md0 : active raid1 sdb1[1] sda1[0]"
        if len(infolist) < 4 or infolist[0] == "Personalities" or infolist[1] != ":":
            continue
        devname = infolist[0]
        raidtype = infolist[3]
        for tmpdevname in infolist[4:]:
            tmpidx = tmpdevname.find("[")
            if tmpidx >= 0:
                tmpdevname = tmpdevname[0:tmpidx]
            hddlist.append(tmpdevname)
        devdetail = argonsysinfo_getraiddetail(devname)
        outputlist.append({"title": devname, "value": raidtype, "info": devdetail})

    return {'raidlist': outputlist, 'hddlist': hddlist}


def argonsysinfo_getraiddetail(devname):
    """
    Run `mdadm -D` on the array, and return a dict describing it.
    """
    detail = {'state': "", 'raidtype': "", 'size': "0", 'used': "0", 'devices': "0",
              'active': "0", 'working': "0", 'failed': "0", 'spare': "0", 'resync': ""}
    hddlist = []
    prefix = "" if checkPermission() else "sudo "
    tmp = _runCommand(prefix + 'mdadm -D /dev/' + devname)

    for temp in tmp.split("\n"):
        temp = " ".join(temp.split())
        infolist = temp.split(" : ")
        if len(infolist) == 2:
            field = RAID_DETAIL_FIELDS.get(infolist[0].lower())
            if field in ("size", "used"):
                # e.g. "1953382464 (1862.89 GiB 2000.26 GB)"
                tmpidx = infolist[1].find(" ")
                if tmpidx > 0:
                    detail[field] = infolist[1][0:tmpidx]
            elif field:
                detail[field] = infolist[1]
        else:
            infolist = temp.split(" ")
            if len(infolist) == 7:
                hddlist.append(infolist[6])

    for field in ('size', 'used', 'devices', 'active', 'working', 'failed', 'spare'):
        detail[field] = int(detail[field])
    detail['hddlist'] = hddlist
    return detail


def argonsysinfo_diskusagedetail(disk, mapper: str = None):
    """
    Return {'disk', 'readsector', 'writesector'} from /sys/block/<disk>/stat.  If mapper is
    given, the statistics of that (device mapper) device are used instead.
    """
    readsector = 0
    writesector = 0

    this = mapper if mapper else disk
    try:
        data = " ".join(_readLines("/sys/block/" + this + "/stat")).split()
    except OSError:
        data = []
    if len(data) >= 11:
        readsector = data[2]
        writesector = data[6]

    return {'disk': disk, 'readsector': int(readsector), 'writesector': int(writesector)}


def argonsysinfo_diskusage():
    """
    Return a list of argonsysinfo_diskusagedetail() results, one per disk.
    """
    usage = []
    for disk, info in argonsysinfo_listhddusage().items():
        parms = {"disk": disk}
        if "mapper" in info:
            parms["mapper"] = info["mapper"]
        usage.append(argonsysinfo_diskusagedetail(**parms))
    return usage


def argonsysinfo_truncateFloat(value, dp):
    """ make sure the value passed in has no more decimal places than the
    passed in (dp) number of places.
    """
    value *= pow(10, dp)
    value = round(value)
    value /= pow(10, dp)
    return value


def argonsysinfo_convertCtoF(rawTemp, dp):
    """ Convert a raw temperature in degrees C to degrees F, and make sure the
    value is truncated to the specified number of decimal places
    """
    rawTemp = 32 + (rawTemp * 9) / 5
    return argonsysinfo_truncateFloat(rawTemp, dp)

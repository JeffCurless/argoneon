"""Tests for argonsysinfo.py, using canned /proc, /sys and command output."""
# pylint: disable=protected-access
import socket
from types import SimpleNamespace

import pytest

import argonsysinfo

PROC_STAT_1 = """cpu  100 0 100 800 0 0 0 0 0 0
cpu0 50 0 50 400 0 0 0 0 0 0
cpu1 50 0 50 400 0 0 0 0 0 0
intr 12345
"""
PROC_STAT_2 = """cpu  200 0 200 1000 0 0 0 0 0 0
cpu0 150 0 50 400 0 0 0 0 0 0
cpu1 50 0 50 400 0 0 0 0 0 0
intr 12399
"""

MEMINFO = """MemTotal:        8000000 kB
MemFree:         1000000 kB
MemAvailable:    5000000 kB
Buffers:          500000 kB
Cached:          2500000 kB
SwapCached:            0 kB
"""

PARTITIONS = """major minor  #blocks  name

   1        0       4096 ram0
 179        0   31166976 mmcblk0
 179        1     524288 mmcblk0p1
 179        2   30638464 mmcblk0p2
   8        0 1953514584 sda
   8        1 1953513560 sda1
 259        0  500107608 nvme0n1
 259        1  500106584 nvme0n1p1
"""

MDSTAT = """Personalities : [raid1] [linear]
md0 : active raid1 sdb1[1] sda1[0]
      1953382464 blocks super 1.2 [2/2] [UU]

unused devices: <none>
"""

MDADM = """/dev/md0:
           Version : 1.2
        Raid Level : raid1
        Array Size : 1953382464 (1862.89 GiB 2000.26 GB)
     Used Dev Size : 1953382464 (1862.89 GiB 2000.26 GB)
     Total Devices : 2
             State : clean, resyncing
    Active Devices : 2
   Working Devices : 2
    Failed Devices : 0
     Spare Devices : 0
     Resync Status : 42% complete

    Number   Major   Minor   RaidDevice State
       0       8        1        0      active sync   /dev/sda1
       1       8       17        1      active sync   /dev/sdb1
"""

MOUNT = """/dev/mmcblk0p2 on / type ext4 (rw,noatime)
/dev/mmcblk0p1 on /boot/firmware type vfat (rw,relatime)
"""

DF = """Filesystem     1K-blocks      Used Available Use% Mounted on
/dev/root       30000000  10000000  20000000  34% /
tmpfs            4000000         0   4000000   0% /dev/shm
/dev/mmcblk0p1    500000    100000    400000  20% /boot/firmware
/dev/sdc1        2000000   1000000   1000000  50% /mnt/usb
/dev/md0       100000000  25000000  75000000  25% /srv
/dev/nvme0n1p1  40000000  30000000  10000000  75% /data
"""

SMART_ATTR = """smartctl 7.3
ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE
190 Airflow_Temperature_Cel 0x0032   062   050   000    Old_age   Always       -       38
194 Temperature_Celsius     0x0022   063   051   000    Old_age   Always       -       37 (Min/Max 20/49)
"""

SMART_NVME_STYLE = """smartctl 7.3
Temperature:                        41 Celsius
"""


@pytest.fixture(name="files")
def fixture_files(monkeypatch):
    """Map of file name -> contents used instead of the real files."""
    contents = {}

    def read_lines(fname):
        if fname not in contents:
            raise FileNotFoundError(fname)
        value = contents[fname]
        if isinstance(value, list):
            value = value.pop(0)
        return value.splitlines(keepends=True)

    monkeypatch.setattr(argonsysinfo, "_readLines", read_lines)
    monkeypatch.setattr(argonsysinfo.time, "sleep", lambda seconds: None)
    return contents


@pytest.fixture(name="commands")
def fixture_commands(monkeypatch):
    """Map of command -> output (or callable) used instead of running commands."""
    outputs = {}
    ran = []

    def run(cmd):
        ran.append(cmd)
        for prefix, value in outputs.items():
            if cmd.startswith(prefix):
                return value(cmd) if callable(value) else value
        return ""

    monkeypatch.setattr(argonsysinfo, "_runCommand", run)
    outputs["_ran"] = ran
    return outputs


@pytest.fixture(name="as_root")
def fixture_as_root(monkeypatch):
    """Pretend to be running with sudo."""
    monkeypatch.setenv("SUDO_UID", "0")


def test_check_permission(monkeypatch):
    """Root or sudo are needed."""
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.setattr(argonsysinfo.os, "geteuid", lambda: 1000)
    assert not argonsysinfo.checkPermission()
    monkeypatch.setattr(argonsysinfo.os, "geteuid", lambda: 0)
    assert argonsysinfo.checkPermission()
    monkeypatch.setattr(argonsysinfo.os, "geteuid", lambda: 1000)
    monkeypatch.setenv("SUDO_UID", "1000")
    assert argonsysinfo.checkPermission()


def test_fan_speed_record_and_read():
    """The recorded fan speed can be read back."""
    assert argonsysinfo.argonsysinfo_getCurrentFanSpeed() is None
    argonsysinfo.argonsysinfo_recordCurrentFanSpeed(55)
    assert argonsysinfo.argonsysinfo_getCurrentFanSpeed() == 55
    argonsysinfo.FANSPEED_FILE.write_text("30.0", encoding="utf-8")
    assert argonsysinfo.argonsysinfo_getCurrentFanSpeed() == 30
    argonsysinfo.FANSPEED_FILE.write_text("garbage", encoding="utf-8")
    assert argonsysinfo.argonsysinfo_getCurrentFanSpeed() is None


def test_fan_speed_record_failure_is_ignored(monkeypatch, tmp_path):
    """Failing to record the speed is not fatal."""
    monkeypatch.setattr(argonsysinfo, "FANSPEED_FILE", tmp_path / "no" / "such" / "file")
    argonsysinfo.argonsysinfo_recordCurrentFanSpeed(10)


def test_cpu_snapshot(files):
    """Total and idle (idle + iowait) jiffies per CPU."""
    files["/proc/stat"] = "cpu0 1 2 3 4 5 6 7\ncpu1 0 0 0 0 0\nintr 1\n"
    assert argonsysinfo.argonsysinfo_getcpuusagesnapshot() == {
        "cpu0": {"total": 28, "idle": 9}}


def test_cpu_snapshot_missing_file(files):
    """No /proc/stat, no data."""
    assert not files
    assert not argonsysinfo.argonsysinfo_getcpuusagesnapshot()


def test_cpu_usage(files):
    """Usage per core between two snapshots; an idle core reports 0."""
    files["/proc/stat"] = [PROC_STAT_1, PROC_STAT_2]
    assert argonsysinfo.argonsysinfo_listcpuusage(0) == [
        {"title": "cpu0", "value": 100},
        {"title": "cpu1", "value": 0}]


def test_cpu_usage_partial(files):
    """Percent of busy time over the interval."""
    files["/proc/stat"] = ["cpu0 10 0 0 10\n", "cpu0 40 0 10 70\n"]
    assert argonsysinfo.argonsysinfo_listcpuusage(0) == [{"title": "cpu0", "value": 40}]


def test_storage_total(files):
    """Whole disks only: no ram disks or partitions."""
    files["/proc/partitions"] = PARTITIONS
    assert argonsysinfo.argonsysinfo_liststoragetotal() == [
        {"title": "mmcblk0", "value": "30GB"},
        {"title": "sda", "value": "2TB"},
        {"title": "nvme0n1", "value": "477GB"}]


def test_storage_total_missing_file(files):
    """No /proc/partitions, no disks."""
    assert not files
    assert not argonsysinfo.argonsysinfo_liststoragetotal()


def test_get_ram(files):
    """Free includes buffers and cache; total is rounded GB."""
    files["/proc/meminfo"] = MEMINFO
    assert argonsysinfo.argonsysinfo_getram() == {"percent": "50", "gb": "8"}


def test_get_ram_no_total(files):
    """No MemTotal reports zeros instead of dividing by zero."""
    files["/proc/meminfo"] = "MemFree: 10 kB\n"
    assert argonsysinfo.argonsysinfo_getram() == {"percent": "0", "gb": "0"}


def test_cpu_temp(files):
    """Millidegrees to degrees; errors report 0."""
    files["/sys/class/thermal/thermal_zone0/temp"] = "48312\n"
    assert argonsysinfo.argonsysinfo_getcputemp() == pytest.approx(48.312)
    files["/sys/class/thermal/thermal_zone0/temp"] = "junk\n"
    assert argonsysinfo.argonsysinfo_getcputemp() == 0
    del files["/sys/class/thermal/thermal_zone0/temp"]
    assert argonsysinfo.argonsysinfo_getcputemp() == 0


@pytest.mark.parametrize("kbval, wholenumbers, expected", [
    (0, True, "0KB"),
    (1023, True, "1023KB"),
    (1024, True, "1MB"),
    (1536, True, "2MB"),
    (1300, True, "1MB"),
    (1300, False, "1.3MB"),
    (1024 * 1024 * 5, True, "5GB"),
    (1953514584, True, "2TB"),
    (500107608, True, "477GB"),
    (2 ** 50, True, "1048576TB"),
])
def test_kbstr(kbval, wholenumbers, expected):
    """Human readable sizes."""
    assert argonsysinfo.argonsysinfo_kbstr(kbval, wholenumbers) == expected


def test_truncate_and_convert():
    """Rounding, and C to F conversion."""
    assert argonsysinfo.argonsysinfo_truncateFloat(12.3456, 2) == 12.35
    assert argonsysinfo.argonsysinfo_truncateFloat(12.3456, 0) == 12
    assert argonsysinfo.argonsysinfo_convertCtoF(100, 1) == 212
    assert argonsysinfo.argonsysinfo_convertCtoF(37.123, 1) == 98.8


def test_listraid(files, commands, as_root):
    """Arrays from /proc/mdstat, detail from mdadm."""
    assert as_root is None
    files["/proc/mdstat"] = MDSTAT
    commands["mdadm -D /dev/md0"] = MDADM
    result = argonsysinfo.argonsysinfo_listraid()
    assert result["hddlist"] == ["sdb1", "sda1"]
    assert len(result["raidlist"]) == 1
    raid = result["raidlist"][0]
    assert raid["title"] == "md0"
    assert raid["value"] == "raid1"
    assert raid["info"] == {
        'state': 'clean, resyncing', 'raidtype': 'raid1', 'size': 1953382464,
        'used': 1953382464, 'devices': 2, 'active': 2, 'working': 2, 'failed': 0,
        'spare': 0, 'resync': '42% complete', 'hddlist': ['/dev/sda1', '/dev/sdb1']}


def test_listraid_without_raid(files):
    """No /proc/mdstat means no arrays."""
    assert not files
    assert argonsysinfo.argonsysinfo_listraid() == {"raidlist": [], "hddlist": []}


def test_raiddetail_uses_sudo_when_not_root(commands, monkeypatch):
    """mdadm is run via sudo for normal users; missing fields default to 0/empty."""
    monkeypatch.setattr(argonsysinfo, "checkPermission", lambda: False)
    detail = argonsysinfo.argonsysinfo_getraiddetail("md1")
    assert commands["_ran"] == ["sudo mdadm -D /dev/md1"]
    assert detail["size"] == 0
    assert detail["state"] == ""
    assert detail["hddlist"] == []


def test_rootdev(commands):
    """The device mounted on /."""
    commands["mount"] = MOUNT
    assert argonsysinfo.argonsysinfo_getrootdev() == "/dev/mmcblk0p2"
    commands["mount"] = ""
    assert argonsysinfo.argonsysinfo_getrootdev() == ""


def test_listhddusage(files, commands, as_root, monkeypatch):
    """Partitions are summed per disk, RAID members are reported via the array."""
    assert as_root is None
    files["/proc/mdstat"] = MDSTAT
    commands["mdadm"] = MDADM
    commands["mount"] = MOUNT
    commands["df"] = DF + "/dev/sda1 100 50 50 50% /never\n"
    monkeypatch.setattr(argonsysinfo, "Path", None)
    usage = argonsysinfo.argonsysinfo_listhddusage()
    assert usage == {
        "mmcblk0": {"used": 10100000, "total": 30500000, "percent": 33.1},
        "sdc": {"used": 1000000, "total": 2000000, "percent": 50.0},
        "md0": {"used": 25000000, "total": 100000000, "percent": 25.0},
        "nvme0n1": {"used": 30000000, "total": 40000000, "percent": 75.0},
    }


def test_listhddusage_device_mapper(files, commands, monkeypatch):
    """Device mapper volumes keep their name and record the dm device."""
    assert not files
    commands["mount"] = ""
    commands["df"] = ("Filesystem 1K-blocks Used Available Use% Mounted on\n"
                      "/dev/mapper/vg-data 1000 250 750 25% /data\n")

    class FakePath:  # pylint: disable=too-few-public-methods
        """Path stand-in resolving the mapper symlink."""
        def __init__(self, name):
            assert name == "/dev/mapper/vg-data"

        def readlink(self):
            """The dm device the link points at."""
            return SimpleNamespace(name="dm-0")

    monkeypatch.setattr(argonsysinfo, "Path", FakePath)
    assert argonsysinfo.argonsysinfo_listhddusage() == {
        "vg-data": {"used": 250, "total": 1000, "percent": 25.0, "mapper": "dm-0"}}


def test_diskusagedetail(files):
    """Sectors read/written from /sys/block/<dev>/stat; mapper devices use the dm stats."""
    files["/sys/block/sda/stat"] = "  100  0  2000  0  50  0  4000  0  0  0  0\n"
    files["/sys/block/dm-0/stat"] = "1 0 7 0 1 0 9 0 0 0 0\n"
    assert argonsysinfo.argonsysinfo_diskusagedetail("sda") == {
        "disk": "sda", "readsector": 2000, "writesector": 4000}
    assert argonsysinfo.argonsysinfo_diskusagedetail("vg", "dm-0") == {
        "disk": "vg", "readsector": 7, "writesector": 9}
    assert argonsysinfo.argonsysinfo_diskusagedetail("nope") == {
        "disk": "nope", "readsector": 0, "writesector": 0}


def test_diskusage(monkeypatch):
    """One detail entry per disk, passing on the mapper device."""
    monkeypatch.setattr(argonsysinfo, "argonsysinfo_listhddusage",
                        lambda: {"sda": {}, "vg": {"mapper": "dm-0"}})
    monkeypatch.setattr(argonsysinfo, "argonsysinfo_diskusagedetail",
                        lambda disk, mapper=None: (disk, mapper))
    assert argonsysinfo.argonsysinfo_diskusage() == [("sda", None), ("vg", "dm-0")]


def test_smart_temp_attribute(commands, as_root):
    """Attribute 194 is preferred, then 190, then a Temperature: line."""
    assert as_root is None
    commands["smartctl"] = SMART_ATTR
    assert argonsysinfo._getSmartTemp("smartctl -A /dev/sda") == 37.0
    commands["smartctl"] = SMART_ATTR.replace("194 Temp", "999 Temp")
    assert argonsysinfo._getSmartTemp("smartctl -A /dev/sda") == 38.0
    commands["smartctl"] = SMART_NVME_STYLE
    assert argonsysinfo._getSmartTemp("smartctl -A /dev/sda") == 41.0
    commands["smartctl"] = "nothing useful\n194 short line\n"
    assert argonsysinfo._getSmartTemp("smartctl -A /dev/sda") is None
    commands["smartctl"] = "scsi error unsupported scsi opcode"
    assert argonsysinfo._getSmartTemp("smartctl -A /dev/sda") is None


def test_smart_temp_uses_sudo(commands, monkeypatch):
    """smartctl needs root, so sudo is added for normal users."""
    monkeypatch.setattr(argonsysinfo, "checkPermission", lambda: False)
    argonsysinfo._getSmartTemp("smartctl -A /dev/sda")
    argonsysinfo._getSmartTemp("sudo smartctl -A /dev/sdb")
    assert commands["_ran"] == ["sudo smartctl -A /dev/sda", "sudo smartctl -A /dev/sdb"]


def test_smart_temp_command_failure(monkeypatch, capsys):
    """A command that cannot be run gives no temperature."""
    def fail(cmd):
        raise OSError("cannot run " + cmd)
    monkeypatch.setattr(argonsysinfo, "_runCommand", fail)
    monkeypatch.setattr(argonsysinfo, "checkPermission", lambda: True)
    assert argonsysinfo._getSmartTemp("smartctl") is None
    assert "cannot run" in capsys.readouterr().out


def test_hddtemp(commands, monkeypatch, as_root):
    """sd/hd disks are queried, falling back to no -d sat if needed."""
    assert as_root is None
    monkeypatch.setattr(argonsysinfo.os.path, "exists", lambda path: True)
    commands["lsblk"] = "sda\nsdb\nmmcblk0\nnvme0n1\n"

    def smart(cmd):
        if cmd.endswith("/dev/sda"):
            return SMART_ATTR
        if "-d sat" not in cmd and cmd.endswith("/dev/sdb"):
            return SMART_NVME_STYLE
        return ""

    commands["/usr/sbin/smartctl"] = smart
    assert argonsysinfo.argonsysinfo_gethddtemp() == {"sda": 37.0, "sdb": 41.0}
    assert not any("mmcblk0" in cmd or "nvme" in cmd for cmd in commands["_ran"])


def test_hddtemp_without_smartctl(monkeypatch):
    """No smartctl, no temperatures."""
    monkeypatch.setattr(argonsysinfo.os.path, "exists", lambda path: False)
    assert not argonsysinfo.argonsysinfo_gethddtemp()


def test_maxhddtemp(monkeypatch):
    """Highest disk temperature, 0 if none or on error."""
    monkeypatch.setattr(argonsysinfo, "argonsysinfo_gethddtemp", lambda: {"a": 30, "b": 44.5})
    assert argonsysinfo.argonsysinfo_getmaxhddtemp() == 44.5
    monkeypatch.setattr(argonsysinfo, "argonsysinfo_gethddtemp", dict)
    assert argonsysinfo.argonsysinfo_getmaxhddtemp() == 0

    def fail():
        raise OSError("boom")
    monkeypatch.setattr(argonsysinfo, "argonsysinfo_gethddtemp", fail)
    assert argonsysinfo.argonsysinfo_getmaxhddtemp() == 0


def test_ip_list(monkeypatch):
    """IPv4 addresses, without loopback or bridges."""
    addrs = {
        "lo": [SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")],
        "eth0": [SimpleNamespace(family=socket.AF_INET, address="192.168.1.10"),
                 SimpleNamespace(family=socket.AF_INET6, address="fe80::1")],
        "br-1234": [SimpleNamespace(family=socket.AF_INET, address="172.17.0.1")],
        "wlan0": [SimpleNamespace(family=socket.AF_INET, address="10.0.0.5")],
    }
    monkeypatch.setattr(argonsysinfo.psutil, "net_if_addrs", lambda: addrs)
    assert argonsysinfo.argonsysinfo_getipList() == [("eth0", "192.168.1.10"),
                                                     ("wlan0", "10.0.0.5")]
    assert list(argonsysinfo.get_ip_addresses(socket.AF_INET6)) == [("eth0", "fe80::1")]


class FakeSocket:
    """socket.socket stand-in."""

    def __init__(self, *args, fail=False):
        self.args = args
        self.fail = fail
        self.closed = False

    def connect(self, address):
        """Pretend to connect."""
        if self.fail:
            raise OSError("Network is unreachable")
        self.args = address

    def getsockname(self):
        """Local address."""
        return ("192.168.1.10", 5555)

    def close(self):
        """Close."""
        self.closed = True


def test_getip(monkeypatch):
    """Address of the default route interface, or N/A without a network."""
    sockets = []

    def make(*args):
        sockets.append(FakeSocket(*args))
        return sockets[-1]

    monkeypatch.setattr(argonsysinfo.socket, "socket", make)
    assert argonsysinfo.argonsysinfo_getip() == "192.168.1.10"
    assert sockets[-1].closed

    def make_failing(*args):
        sockets.append(FakeSocket(*args, fail=True))
        return sockets[-1]

    monkeypatch.setattr(argonsysinfo.socket, "socket", make_failing)
    assert argonsysinfo.argonsysinfo_getip() == "N/A"
    assert sockets[-1].closed


def test_read_lines_and_run_command(tmp_path):
    """The real file/command helpers."""
    sample = tmp_path / "sample"
    sample.write_text("a\nb\n")
    assert argonsysinfo._readLines(str(sample)) == ["a\n", "b\n"]
    assert argonsysinfo._runCommand("echo hello") == "hello\n"

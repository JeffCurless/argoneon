"""Tests for the argon-status command."""
import json

import pytest


@pytest.fixture(name="status")
def fixture_status(argon_status, monkeypatch):
    """argon-status with canned system information."""
    canned = {
        "argonsysinfo_listhddusage": lambda: {
            "sda": {"total": 1953514584, "used": 976757292, "percent": 50.0}},
        "argonsysinfo_listraid": lambda: {"hddlist": [], "raidlist": [
            {"title": "md0", "value": "raid1", "info": {
                "raidtype": "raid1", "size": 1953382464, "state": "clean, degraded, recovering",
                "resync": "12% complete"}}]},
        "argonsysinfo_listcpuusage": lambda: [{"title": "cpu0", "value": 5},
                                              {"title": "cpu1", "value": 0}],
        "argonsysinfo_getcputemp": lambda: 48.312,
        "argonsysinfo_getipList": lambda: [("eth0", "192.168.1.2")],
        "argonsysinfo_gethddtemp": lambda: {"sda": 37.0},
        "argonsysinfo_getmaxhddtemp": lambda: 37.0,
        "argonsysinfo_getCurrentFanSpeed": lambda: 30,
        "argonsysinfo_getram": lambda: {"percent": "42", "gb": "8"},
    }
    for name, value in canned.items():
        monkeypatch.setattr(argon_status, name, value)
    usage = iter([[{"disk": "sda", "readsector": 0, "writesector": 0}],
                  [{"disk": "sda", "readsector": 4096, "writesector": 2048}]])
    monkeypatch.setattr(argon_status, "argonsysinfo_diskusage", lambda: next(usage))
    clock = iter([0, 1_000_000_000])
    monkeypatch.setattr(argon_status.time, "clock_gettime_ns", lambda clockid: next(clock))
    monkeypatch.setattr(argon_status.time, "sleep", lambda seconds: None)
    return argon_status


def test_prepare_json(status):
    """Report title becomes the key."""
    assert status.prepareJSON({"title": "Storage Usage:", "values": [1]}) == \
        {"storage_usage": [1]}


def test_print_table(status, capsys):
    """Header row (given or from the keys), then a row per value."""
    status.printTable({"title": "T:", "values": [{"a": 1, "b": "x"}, {"a": 22, "b": None}]})
    assert capsys.readouterr().out == ("\nT:\n" + "a".ljust(14) + "b".ljust(14) + "\n"
                                       + "1".ljust(14) + "x".ljust(14) + "\n"
                                       + "22".ljust(14) + "None".ljust(14) + "\n")
    status.printTable({"headers": ["H"], "values": [{"a": 1}]})
    assert capsys.readouterr().out == "H".ljust(14) + "\n" + "1".ljust(14) + "\n"
    status.printTable(None)
    status.printTable({"title": "Empty", "values": []})
    assert capsys.readouterr().out == ""


def test_show_reports(status):
    """Each report gathers the right data."""
    assert status.show_storage()["values"] == [
        {"Device": "sda", "Total": "2TB", "Used": "932GB", "Percent": "50.0"}]
    assert status.show_raid()["values"] == [
        {"Device": "md0", "Type": "RAID1", "Size": "2TB", "State": "Recovering",
         "Rebuild": "12% complete"}]
    assert status.show_cpuUtilization()["values"] == [{"CPU": "cpu0", "%": 5},
                                                      {"CPU": "cpu1", "%": 0}]
    assert status.show_cpuTemperature()["values"] == [{"C": 48.31, "F": 118.96}]
    assert status.show_ipaddresses()["values"] == [{"interface": "eth0", "ip": "192.168.1.2"}]
    assert status.show_hddTemperature()["values"] == [{"device": "sda", "C": 37.0, "F": 98.6}]
    assert status.show_fanspeed()["values"] == [{"percent": 30}]
    assert status.show_memory()["values"] == [{"Total GB": "8", "Free percent": "42"}]
    assert status.show_hddutilization()["values"] == [
        {"Device": "sda", "Read/Sec": "2MB", "Write/Sec": "1MB"}]


def test_show_raid_without_arrays(status, monkeypatch, capsys):
    """No arrays: a message and no report."""
    monkeypatch.setattr(status, "argonsysinfo_listraid", lambda: {"raidlist": [], "hddlist": []})
    assert status.show_raid() is None
    assert capsys.readouterr().out == "No RAID Arrays configured!\n"


def test_show_raid_without_rebuild(status, monkeypatch):
    """No rebuild in progress."""
    monkeypatch.setattr(status, "argonsysinfo_listraid", lambda: {"raidlist": [
        {"title": "md0", "value": "raid1", "info": {"raidtype": "raid1", "size": 1024,
                                                    "state": "clean", "resync": ""}}]})
    assert status.show_raid()["values"][0]["Rebuild"] is None


def test_show_config(status, config_file, monkeypatch):
    """The fan table marks the thresholds that set the current speed."""
    monkeypatch.setattr(status, "argonsysinfo_getcputemp", lambda: 52.0)
    config_file.write_text("[CPUFan]\n45.0 = 20\n50.0 = 30\n[HDDFan]\n35.0 = 25\n50.0 = 50\n")
    assert status.show_config()["values"] == [
        {"Temperature": "HDD fanspeed", "35.0": "25", "45.0": "", "50.0": "50"},
        {"Temperature": "CPU fanspeed", "35.0": "", "45.0": "20", "50.0": "<30>"}]


def test_show_config_without_fan_speed(status, monkeypatch, config_file):
    """No recorded fan speed does not crash."""
    monkeypatch.setattr(status, "argonsysinfo_getCurrentFanSpeed", lambda: None)
    config_file.write_text("[CPUFan]\n45.0 = 0\n[HDDFan]\n35.0 = 25\n")
    assert status.show_config()["values"][1]["45.0"] == "<0>"


def test_parse_arguments_defaults(status):
    """No arguments: ARGON_STATUS_DEFAULT, else --devices --ip."""
    args = status.parse_arguments([], {})
    assert args.devices and args.ip and not args.all
    args = status.parse_arguments([], {"ARGON_STATUS_DEFAULT": "-t  --hddtemp -f"})
    assert args.temp and args.hddtemp and args.fan and not args.devices
    args = status.parse_arguments(["-a", "-j"], {"ARGON_STATUS_DEFAULT": "-t"})
    assert args.all and args.json and not args.temp


def test_main_tables(status, capsys):
    """Single reports print a table each."""
    status.main(["-f", "-m"], {})
    out = capsys.readouterr().out
    assert "\nFan Speed:\npercent" in out
    assert "\nMemory:\n" in out


def test_main_version(status, capsys):
    """-v prints the version."""
    status.main(["-v"], {})
    assert capsys.readouterr().out == "Currently running version: " + status.ARGON_VERSION + "\n"


def test_main_json_single(status, capsys):
    """A single report as JSON."""
    status.main(["-t", "-j"], {})
    assert json.loads(capsys.readouterr().out) == {"cpu_temperature": [{"C": 48.31, "F": 118.96}]}


def test_main_json_groups(status, capsys):
    """Grouped reports are combined into one JSON object."""
    status.main(["-d", "-j"], {})
    assert set(json.loads(capsys.readouterr().out)) == {
        "storage_temperature", "storage_usage", "raid_arrays"}
    status.main(["-a", "-j"], {})
    assert set(json.loads(capsys.readouterr().out)) == {
        "storage_usage", "raid_arrays", "storage_temperature", "cpu_utilization",
        "cpu_temperature", "ip_addresses", "fan_speed", "memory"}


def test_main_json_without_raid(status, monkeypatch, capsys):
    """No RAID arrays does not break JSON output."""
    monkeypatch.setattr(status, "argonsysinfo_listraid", lambda: {"raidlist": [], "hddlist": []})
    status.main(["-d", "-j"], {})
    out = capsys.readouterr().out
    assert set(json.loads(out.split("\n", 1)[1])) == {"storage_temperature", "storage_usage"}
    status.main(["-r", "-j"], {})
    assert capsys.readouterr().out == "No RAID Arrays configured!\n"


def test_main_cooling(status, capsys):
    """--cooling shows temperatures, fan speed and the fan table."""
    status.main(["--cooling"], {})
    out = capsys.readouterr().out
    for title in ("CPU Temperature:", "Storage Temperature:", "Fan Speed:",
                  "Temperature Settings Table:"):
        assert title in out


def test_main_every_flag(status, capsys):
    """Every option produces output without errors."""
    status.main(["-a", "-c", "-d", "-f", "-i", "-m", "-r", "-s", "-t", "-u", "--hddtemp",
                 "--cooling"], {})
    assert "Storage Utilization:" in capsys.readouterr().out


def test_main_uses_sys_argv(status, monkeypatch, capsys):
    """Called as a script, sys.argv is used."""
    monkeypatch.setattr(status.sys, "argv", ["argon-status", "-f"])
    status.main()
    assert "Fan Speed:" in capsys.readouterr().out

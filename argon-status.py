#!/usr/bin/python3
"""
argon-status: report on the state of the Argon EON (storage, RAID, temperatures, fan, CPU,
memory and network), as tables or JSON.
"""

import sys
import os
import time
import json
import argparse

sys.path.append("/etc/argon/")
# pylint: disable=wrong-import-position
from argonsysinfo import (argonsysinfo_listhddusage, argonsysinfo_kbstr, argonsysinfo_listraid,
                          argonsysinfo_listcpuusage, argonsysinfo_getcputemp,
                          argonsysinfo_truncateFloat, argonsysinfo_convertCtoF,
                          argonsysinfo_getipList, argonsysinfo_gethddtemp,
                          argonsysinfo_getCurrentFanSpeed, argonsysinfo_diskusage,
                          argonsysinfo_getram, argonsysinfo_getmaxhddtemp)
from argonconfig import loadHDDFanConfig, loadCPUFanConfig
from version import ARGON_VERSION
# pylint: enable=wrong-import-position


def prepareJSON(data):
    """
    Convert a report ({'title', 'values', ...}) into {title_as_key: values}.
    """
    title = data.get('title', '')
    title = title.lower()
    title = title.replace(':', '')
    title = title.replace(' ', '_')
    return {title: data.get('values', None)}


def printJSON(data):
    """Print a single report as JSON."""
    print(json.dumps(prepareJSON(data), indent=4), end='')


def printTable(data):
    """ Pretty print a report (a list of dictionaries) as a table.
    If column names (headers) aren't specified, the keys of the first value are used.
    Author: Therry Husson - Use it as you want but don't blame me.
    """
    if data is None:
        return

    title = data.get('title', None)
    headers = data.get('headers', None)
    values = data.get('values', None)

    if not values:
        return

    if title:
        print(f"\n{title}")

    if not headers:
        headers = values[0].keys()
    for head in headers:
        print(f'{head: <14}', end='')
    print()

    for value in values:
        for item in value.values():
            print(f'{str(item): <14}', end='')
        print()


def printOutput(data, args):
    """Print a report as JSON or as a table, depending on the arguments."""
    if data is None:
        return
    if args.json:
        printJSON(data)
    else:
        printTable(data)


def show_storage():
    """ Display the storage devices in the system.  Note that devices involved
    in a RAID array are NOT displayed, however the RAID device is.
    """
    devices = argonsysinfo_listhddusage()
    values = []
    for dev, info in devices.items():
        values.append({"Device": dev,
                       "Total": argonsysinfo_kbstr(info['total']),
                       "Used": argonsysinfo_kbstr(info['used']),
                       "Percent": f"{info['percent']}"})

    return {'values': values,
            'headers': ["Device", "Total", "Used", "Percent"],
            'title': 'Storage Usage:'}


def show_raid():
    """
    If software RAID is setup, report on the status of the RAID sets.  If there is
    no RAID setup, inform the user.
    """
    values = []
    for item in argonsysinfo_listraid()['raidlist']:
        stateArray = item['info']['state'].split(", ")
        state = stateArray[min(len(stateArray), 3) - 1]
        raidDict = {'Device': item['title'],
                    'Type': item['info']['raidtype'].upper(),
                    'Size': argonsysinfo_kbstr(item['info']['size']),
                    'State': state.capitalize(),
                    'Rebuild': None}
        if len(item['info']['resync']) > 0:
            raidDict['Rebuild'] = item['info']['resync']
        values.append(raidDict)

    if len(values) > 0:
        return {'title': "RAID Arrays:", 'values': values}
    print("No RAID Arrays configured!")
    return None


def show_cpuUtilization():
    """
    Display the current CPU utilization. Not all that helpful as it is simply a
    snapshot, and tools such as htop etc work much better.
    """
    values = [{'CPU': d['title'], "%": d["value"]} for d in argonsysinfo_listcpuusage()]
    return {'title': 'CPU Utilization:', 'headers': ['CPU', '%'], 'values': values}


def show_cpuTemperature():
    """
    Display the current CPU temperature
    """
    rawTemp = argonsysinfo_getcputemp()
    ctemp = argonsysinfo_truncateFloat(rawTemp, 2)
    ftemp = argonsysinfo_convertCtoF(rawTemp, 2)
    return {'title': 'CPU Temperature:', 'values': [{"C": ctemp, "F": ftemp}]}


def show_ipaddresses():
    """
    Display a list of all Network interfaces configured with IP addresses, with the
    exception of any bridge types setup for containers
    """
    values = [{"interface": item[0], 'ip': item[1]} for item in argonsysinfo_getipList()]
    return {'title': 'IP Addresses:', 'values': values}


def show_hddTemperature():
    """
    Display the current temperatures of any disk devices in the system, note that
    this includes the temperature for any NVME device, so you may need to modify your
    fan triggers
    """
    values = []
    for item, rawTemp in argonsysinfo_gethddtemp().items():
        ctemp = argonsysinfo_truncateFloat(rawTemp, 1)
        ftemp = argonsysinfo_convertCtoF(rawTemp, 1)
        values.append({'device': item, "C": ctemp, "F": ftemp})
    return {'title': 'Storage Temperature:', 'values': values}


def show_fanspeed():
    """
    Display the current fan speed percentage.
    """
    return {'title': 'Fan Speed:',
            'headers': ['percent'],
            'values': [{"percent": argonsysinfo_getCurrentFanSpeed()}]}


def show_hddutilization():
    """
    Display the current disk device utilization, this is basically useless, use dstat.
    """
    start = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    usage1 = argonsysinfo_diskusage()
    time.sleep(1)
    usage2 = argonsysinfo_diskusage()
    stop = time.clock_gettime_ns(time.CLOCK_MONOTONIC)

    for istop in usage2:
        for istart in usage1:
            if istop['disk'] == istart['disk']:
                istart['readsector'] = istop['readsector'] - istart['readsector']
                istart['writesector'] = istop['writesector'] - istart['writesector']
    span = (stop - start) / 1000000000
    values = []
    for item in usage1:
        readbw = (item['readsector'] / 2) / span
        writebw = (item['writesector'] / 2) / span
        values.append({'Device': item['disk'],
                       "Read/Sec": argonsysinfo_kbstr(int(readbw)),
                       "Write/Sec": argonsysinfo_kbstr(int(writebw))})
    return {'title': 'Storage Utilization:', 'values': values}


def show_memory():
    """
    Display current memory utilization
    """
    memory = argonsysinfo_getram()
    return {'title': 'Memory:',
            'values': [{"Total GB": memory['gb'], "Free percent": memory['percent']}]}


def show_config():
    """
    Create a table of the HDD and CPU temperatures, and then add in all of the marked fan
    speeds for the given temps.  We also highlight the thing that is forcing the current
    fanspeed.
    """
    hddtempvalues = loadHDDFanConfig()
    cputempvalues = loadCPUFanConfig()

    actualcpu = argonsysinfo_getcputemp()
    actualhdd = argonsysinfo_getmaxhddtemp()
    fanspeed = argonsysinfo_getCurrentFanSpeed()

    def fanRow(label, tempvalues, actual):
        row = {'Temperature': label}
        for temp in sorted(set(hddtempvalues.keys()) | set(cputempvalues.keys())):
            if temp not in tempvalues:
                row[temp] = ''
            elif float(actual) >= float(temp) and int(tempvalues[temp]) == int(fanspeed or 0):
                row[temp] = '<' + tempvalues[temp] + '>'
            else:
                row[temp] = tempvalues[temp]
        return row

    return {'title': 'Temperature Settings Table:',
            'values': [fanRow('HDD fanspeed', hddtempvalues, actualhdd),
                       fanRow('CPU fanspeed', cputempvalues, actualcpu)]}


SHOW_FUNCTIONS = {
    "storage": show_storage,
    "raid": show_raid,
    "cpuUtilization": show_cpuUtilization,
    "cpuTemperature": show_cpuTemperature,
    "ipaddresses": show_ipaddresses,
    "hddTemperature": show_hddTemperature,
    "fanspeed": show_fanspeed,
    "hddutilization": show_hddutilization,
    "memory": show_memory,
    "config": show_config,
}

# Command line flag -> reports to display, in the order they are processed
FLAG_REPORTS = (
    ("cpu", ["cpuUtilization"]),
    ("devices", ["hddTemperature", "storage", "raid"]),
    ("fan", ["fanspeed"]),
    ("raid", ["raid"]),
    ("storage", ["storage"]),
    ("temp", ["cpuTemperature"]),
    ("hddtemp", ["hddTemperature"]),
    ("ip", ["ipaddresses"]),
    ("memory", ["memory"]),
    ("hdduse", ["hddutilization"]),
    ("all", ["storage", "raid", "hddTemperature", "cpuUtilization", "cpuTemperature",
             "ipaddresses", "fanspeed", "memory"]),
    ("cooling", ["cpuTemperature", "hddTemperature", "fanspeed", "config"]),
)


def show_all(show_list, args):
    """
    Display all of the named reports.  For JSON output they are combined into a single
    JSON object.
    """
    all_list = {}
    for show in show_list:
        result = SHOW_FUNCTIONS[show]()
        if result is None:
            continue
        if args.json:
            all_list.update(prepareJSON(result))
        else:
            printTable(result)

    if args.json:
        print(json.dumps(all_list, indent=4), end='')


def print_version():
    """
    Display the version currently running
    """
    print('Currently running version: ' + ARGON_VERSION)


def setup_arguments():
    """
    Setup all of the arguments that we recognize.
    """
    parser = argparse.ArgumentParser()
    options = (
        ('-v', '--version', 'Display the version of the argon scripts.'),
        ('-a', '--all', 'Display full status of the Argon EON.'),
        ('-c', '--cpu', 'Display the current CPU utilization.'),
        ('-d', '--devices', 'Display informaton about devices in the EON.'),
        ('-f', '--fan', 'Get current fan speed.'),
        ('-i', '--ip', 'Display currently configured IP addresses.'),
        ('-j', '--json', 'Display output in json format'),
        ('-m', '--memory', 'Display memory utilization on the EON.'),
        ('-r', '--raid', 'Display current state of the raid Array if it exists.'),
        ('-s', '--storage', 'Display information about the storage system.'),
        ('-t', '--temp', 'Display information about the current temperature.'),
        ('-u', '--hdduse', 'Display disk utilization.'),
        (None, '--hddtemp', 'Display the temperature of the storage devices.'),
        (None, '--cooling', 'Display cooling information about the EON.'),
    )
    for short, long, helptext in options:
        flags = [short, long] if short else [long]
        parser.add_argument(*flags, action='store_true', help=helptext)
    return parser


def parse_arguments(argv, environ):
    """
    Parse the command line.  With no arguments, the environment variable
    ARGON_STATUS_DEFAULT supplies them, falling back to --devices --ip.
    """
    parser = setup_arguments()
    if len(argv) > 0:
        return parser.parse_args(argv)
    if 'ARGON_STATUS_DEFAULT' in environ:
        return parser.parse_args(environ['ARGON_STATUS_DEFAULT'].split())
    return parser.parse_args(['--devices', '--ip'])


def main(argv=None, environ=None):
    """
    Process all command line options here.  This is where we modify the default settings
    based on the environment variable ARGON_STATUS_DEFAULT.
    """
    args = parse_arguments(sys.argv[1:] if argv is None else argv,
                           os.environ if environ is None else environ)

    if args.version:
        print_version()
    for flag, reports in FLAG_REPORTS:
        if not getattr(args, flag):
            continue
        if len(reports) > 1:
            show_all(reports, args)
        else:
            printOutput(SHOW_FUNCTIONS[reports[0]](), args)


if __name__ == "__main__":
    main()

"""
Stand-ins for the Raspberry Pi hardware modules (smbus, RPi.GPIO) so the scripts can be
imported and exercised on any machine.
"""
import sys
import types


class FakeBus:
    """
    A fake smbus.SMBus.  Each device address has a set of byte registers.  Every call is
    recorded in self.log, and setting self.fail makes every call raise OSError (as a missing
    or failing I2C device does).
    """

    def __init__(self, busnum=1):
        self.busnum = busnum
        self.registers = {}
        self.pointer = {}
        self.log = []
        self.fail = False

    def _record(self, *entry):
        if self.fail:
            raise OSError(121, "Remote I/O error")
        self.log.append(entry)

    def set_registers(self, addr, values):
        """Preload registers of a device from {register: value}."""
        self.registers.setdefault(addr, {}).update(values)

    def write_byte(self, addr, value):
        """Write a byte; for register based devices this sets the register pointer."""
        self._record("write_byte", addr, value)
        self.pointer[addr] = value

    def read_byte(self, addr):
        """Read the register at the pointer, and advance the pointer."""
        self._record("read_byte", addr)
        reg = self.pointer.get(addr, 0)
        self.pointer[addr] = reg + 1
        return self.registers.get(addr, {}).get(reg, 0)

    def write_byte_data(self, addr, reg, value):
        """Write a register."""
        self._record("write_byte_data", addr, reg, value)
        self.registers.setdefault(addr, {})[reg] = value

    def read_byte_data(self, addr, reg):
        """Read a register."""
        self._record("read_byte_data", addr, reg)
        return self.registers.get(addr, {}).get(reg, 0)

    def write_i2c_block_data(self, addr, reg, data):
        """Write a block of data."""
        self._record("write_i2c_block_data", addr, reg, list(data))

    def writes(self, addr=None):
        """(register, value) of every write_byte_data, optionally only for one address."""
        return [(entry[2], entry[3]) for entry in self.log
                if entry[0] == "write_byte_data" and addr in (None, entry[1])]


# Calls made to the fake RPi.GPIO functions: (name, args, kwargs)
GPIO_CALLS = []


def make_gpio_module():
    """Build a fake RPi.GPIO module."""
    def recorder(name):
        def record(*args, **kwargs):
            GPIO_CALLS.append((name, args, kwargs))
        return record

    return types.SimpleNamespace(
        RPI_REVISION=3, BCM=11, IN=1, PUD_DOWN=21, RISING=31, HIGH=1, LOW=0,
        setwarnings=recorder("setwarnings"), setmode=recorder("setmode"),
        setup=recorder("setup"), cleanup=recorder("cleanup"),
        wait_for_edge=recorder("wait_for_edge"), input=lambda pin: 0)


def install_hardware_fakes():
    """Put fake smbus and RPi.GPIO modules in sys.modules (before importing the scripts)."""
    gpio = make_gpio_module()
    sys.modules["smbus"] = types.SimpleNamespace(SMBus=FakeBus)
    sys.modules["RPi"] = types.SimpleNamespace(GPIO=gpio)
    sys.modules["RPi.GPIO"] = gpio


class RecordingOled:
    """Stand-in for the argoneonoled module that records every drawing call."""

    def __init__(self, width=128):
        self.width = width
        self.calls = []

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return self.width if name == "oled_getmaxX" else None
        return record

    def names(self):
        """Names of the functions called, in order."""
        return [call[0] for call in self.calls]

    def text(self):
        """All text written, in order."""
        return [call[1][0] for call in self.calls
                if call[0] in ("oled_writetext", "oled_writetextaligned")]


class FakeQueue:
    """A queue.Queue stand-in that hands out a scripted list of messages."""

    def __init__(self, messages):
        self.messages = list(messages)

    def empty(self):
        """True when there are no more messages."""
        return not self.messages

    def get(self):
        """Next message."""
        return self.messages.pop(0)

    def put(self, message):
        """Add a message."""
        self.messages.append(message)

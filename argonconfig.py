"""
Configuration processing for the Argon EON scripts.

All settings live in a single INI style file (CONFIG_FILE).  Anything missing from the
file is filled in with a default value, and if the file does not exist it is created.
"""
import os
import configparser

from argonlogging import logError

CONFIG_FILE = '/etc/argoneon.conf'

GENERAL_DEFAULTS = {'temperature': 'C',
                    'debug': 'N'}

OLED_DEFAULTS = {'screenduration': '40',
                 'screensaver': '30',
                 'screenlist': 'clock cpu storage bandwidth raid ram temp ip',
                 'enabled': 'Y'}

# Fan tables are only used when the section is missing entirely; the keys of these
# sections are user chosen temperatures, so they are never merged key by key.
CPUFAN_DEFAULTS = {'55.0': '30', '60.0': '55', '65.0': '100'}

HDDFAN_DEFAULTS = {'40.0': '25', '44.0': '30', '46.0': '35',
                   '48.0': '40', '50.0': '50', '52.0': '55',
                   '54.0': '60', '60.0': '100'}


def _setSectionDefaults(config, section, defaults):
    """Create section if needed, and add any key from defaults that is missing."""
    if section not in config:
        config[section] = {}
    for key, value in defaults.items():
        if key not in config[section]:
            config[section][key] = value


def setOLEDDefaults(config):
    """
    Setup the default settings for the OLED section of the config file. Fills in
    missing keys with defaults: screenduration, screensaver, screenlist, and enabled.
    """
    _setSectionDefaults(config, 'OLED', OLED_DEFAULTS)


def setGeneralDefaults(config):
    """
    Setup the defaults for the General section of the configuration file.
    """
    _setSectionDefaults(config, 'General', GENERAL_DEFAULTS)


def loadConfigAndDefaults():
    """
    Load up the configuration file.  We utilize a single config file, and for everything that
    is missing we setup default values for it.  If the file does not exist it is written out
    with the defaults, so there is one place to go to change the configuration.
    """
    config = configparser.ConfigParser()
    try:
        config.read(CONFIG_FILE)
    except configparser.Error as error:
        logError(f"Error processing configuration file {CONFIG_FILE}, exception is {error}")

    #
    # Setup defaults for anything that is missing
    #
    setGeneralDefaults(config)
    setOLEDDefaults(config)
    if 'CPUFan' not in config:
        config['CPUFan'] = CPUFAN_DEFAULTS
    if 'HDDFan' not in config:
        config['HDDFan'] = HDDFAN_DEFAULTS

    if not os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'w', encoding='utf-8') as configfile:
                config.write(configfile)
        except OSError as error:
            logError(f"Unable to write configuration file {CONFIG_FILE}: {error}")

    return config


def loadCPUFanConfig():
    """
    Load the main configuration and return just the CPUFan portion. Configuration is
    reloaded on every call so that changes to the config file are picked up automatically.
    """
    return loadConfigAndDefaults()['CPUFan']


def loadHDDFanConfig():
    """
    Load the main configuration and return just the HDDFan portion. Configuration is
    reloaded on every call so that changes to the config file are picked up automatically.
    """
    return loadConfigAndDefaults()['HDDFan']


def loadOLEDConfig():
    """
    Obtain the OLED configuration info, and return it.
    """
    return loadConfigAndDefaults()['OLED']


def loadTempConfig():
    """
    Return the temperature scale we are supposed to be using, either 'C' (Celsius) or
    'F' (Fahrenheit).
    """
    return loadConfigAndDefaults()['General']['temperature']


def loadDebugMode():
    """
    Return the value of the debugging setting.  'Y' is used to enable debug, anything else
    means no debugging.
    """
    return loadConfigAndDefaults()['General']['debug'] == 'Y'

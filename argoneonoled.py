#!/usr/bin/python3
"""
Driver for the 128x64 SSD1306 OLED display (I2C address 0x3c) of the Argon EON.

Drawing happens in an in-memory image buffer (oled_imagebuffer), which is then sent to the
display with oled_flushimage().  The buffer is organised as the display is: 8 pages of
128 columns, each byte holding 8 vertical pixels (bit 0 at the top).
"""

# Initialize I2C Bus
import smbus
from RPi import GPIO

bus = smbus.SMBus(1 if GPIO.RPI_REVISION in (2, 3) else 0)

OLED_WD = 128
OLED_HT = 64
OLED_SLAVEADDRESS = 0x6a
ADDR_OLED = 0x3c

OLED_NUMFONTCHAR = 256

# Location of the font*.bin and bg*.bin files
OLED_DATADIR = "/etc/argon/oled/"

OLED_BUFFERIZE = (OLED_WD * OLED_HT) >> 3
oled_imagebuffer = [0] * OLED_BUFFERIZE


def _writeCommand(cmd):
    """Send a single command byte to the display, ignoring I2C errors."""
    try:
        bus.write_byte_data(ADDR_OLED, 0, cmd)
    except OSError:
        pass


def _readDataFile(name):
    """Return the contents of OLED_DATADIR/name as a list of ints."""
    with open(OLED_DATADIR + name, "rb") as file:
        return list(file.read())


def oled_getmaxY():
    """Height of the display in pixels."""
    return OLED_HT


def oled_getmaxX():
    """Width of the display in pixels."""
    return OLED_WD


def oled_loadbg(bgname):
    """
    Load a background image into the image buffer.  "bgblack" and "bgwhite" are built in,
    anything else is loaded from OLED_DATADIR/<bgname>.bin.  A missing file clears the buffer.
    """
    if bgname == "bgblack":
        oled_clearbuffer()
        return
    if bgname == "bgwhite":
        oled_clearbuffer(1)
        return
    try:
        bgbytes = _readDataFile(bgname + ".bin")
    except FileNotFoundError:
        oled_clearbuffer()
        return
    ctr = len(bgbytes)
    if ctr >= OLED_BUFFERIZE:
        oled_imagebuffer[:] = bgbytes[0:OLED_BUFFERIZE]
    else:
        # Copy what we have, and clear the rest of the buffer
        oled_imagebuffer[:] = bgbytes + [0] * (OLED_BUFFERIZE - ctr)


def oled_clearbuffer(value=0):
    """Set every pixel of the image buffer off (value 0) or on (anything else)."""
    if value != 0:
        value = 0xff
    oled_imagebuffer[:] = [value] * OLED_BUFFERIZE


def oled_writebyterow(x, y, bytevalue, mode=0):
    """
    Write 8 vertical pixels at column x of the page containing y.  mode 0 replaces, mode 1
    XORs, anything else ORs with the current contents.
    """
    bufferoffset = OLED_WD * (y >> 3) + x
    if mode == 0:
        oled_imagebuffer[bufferoffset] = bytevalue
    elif mode == 1:
        oled_imagebuffer[bufferoffset] = bytevalue ^ oled_imagebuffer[bufferoffset]
    else:
        oled_imagebuffer[bufferoffset] = bytevalue | oled_imagebuffer[bufferoffset]


def oled_writebuffer(x, y, value, mode=0):
    """
    Set the single pixel (x, y) on (value != 0) or off.  If bit 0 of mode is set the pixel
    is XORed instead.
    """
    yoffset = y >> 3
    yshift = y & 0x7
    ybit = 1 << yshift

    ymask = 0xFF ^ ybit

    if value != 0:
        value = ybit

    bufferoffset = OLED_WD * yoffset + x

    curval = oled_imagebuffer[bufferoffset]
    if mode & 1:
        oled_imagebuffer[bufferoffset] = curval ^ value
    else:
        oled_imagebuffer[bufferoffset] = curval & ymask | value


def oled_fill(value):
    """Fill the screen with on or off pixels and display it."""
    oled_clearbuffer(value)
    oled_flushimage()


def oled_flushimage(hidescreen=True):
    """
    Send the image buffer to the display.  If hidescreen is True the display is turned off
    while updating, and back on afterwards.
    """
    if hidescreen:
        # Reset/Hide screen
        oled_power(False)

    for xctr in range(0, OLED_WD, 32):
        for yctr in range(0, OLED_HT, 8):
            oled_flushblock(xctr, yctr)

    if hidescreen:
        # Display
        oled_power(True)


def oled_flushblock(xoffset, yoffset):
    """Send a 32 pixel wide, 8 pixel high block of the image buffer to the display."""
    yoffset = yoffset >> 3
    blocksize = 32
    try:
        # Set COM-H Addressing
        bus.write_byte_data(ADDR_OLED, 0, 0x20)
        bus.write_byte_data(ADDR_OLED, 0, 0x1)

        # Set Column range
        bus.write_byte_data(ADDR_OLED, 0, 0x21)
        bus.write_byte_data(ADDR_OLED, 0, xoffset)
        bus.write_byte_data(ADDR_OLED, 0, xoffset + blocksize - 1)

        # Set Row Range
        bus.write_byte_data(ADDR_OLED, 0, 0x22)
        bus.write_byte_data(ADDR_OLED, 0, yoffset)
        bus.write_byte_data(ADDR_OLED, 0, yoffset)

        # Set Display Start Line
        bus.write_byte_data(ADDR_OLED, 0, 0x40)

        bufferoffset = OLED_WD * yoffset + xoffset
        # Write Out Buffer
        bus.write_i2c_block_data(ADDR_OLED, OLED_SLAVEADDRESS,
                                 oled_imagebuffer[bufferoffset:(bufferoffset + blocksize)])
    except OSError:
        pass


def oled_drawfilledrectangle(x, y, wd, ht, mode=0):
    """Draw a filled rectangle of wd x ht pixels with top left corner (x, y)."""
    ymax = y + ht
    cury = y & 0xF8

    xmax = x + wd
    if (y & 0x7) != 0:
        yshift = y & 0x7
        bytevalue = (0xFF << yshift) & 0xFF

        # If 8 no additional masking needed
        if ymax - cury < 8:
            yshift = 8 - ((ymax - cury) & 0x7)
            bytevalue = bytevalue & (0xFF >> yshift)

        for curx in range(x, xmax):
            oled_writebyterow(curx, cury, bytevalue, mode)
        cury = cury + 8

    # Draw 8 rows at a time when possible
    while cury + 8 <= ymax:
        for curx in range(x, xmax):
            oled_writebyterow(curx, cury, 0xFF, mode)
        cury = cury + 8

    if cury < ymax:
        yshift = 8 - ((ymax - cury) & 0x7)
        bytevalue = 0xFF >> yshift

        for curx in range(x, xmax):
            oled_writebyterow(curx, cury, bytevalue, mode)


def oled_writetextaligned(textdata, x, y, boxwidth, alignmode,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                          charwd=6, mode=0):
    """
    Write text within a box of boxwidth pixels starting at x.  alignmode 0 is left
    aligned, 1 is centered and 2 is right aligned.
    """
    leftoffset = 0
    if alignmode == 1:
        # Centered
        leftoffset = (boxwidth - len(textdata) * charwd) >> 1
    elif alignmode == 2:
        # Right aligned
        leftoffset = boxwidth - len(textdata) * charwd

    oled_writetext(textdata, x + leftoffset, y, charwd, mode)


def _loadFont(charht, charwd):
    """
    Load the font of the given size, falling back to the 8x6 font.  Returns
    (charht, charwd, font bytes) of the font loaded, or None if there is no font.
    """
    try:
        return charht, charwd, _readDataFile("font" + str(charht) + "x" + str(charwd) + ".bin")
    except FileNotFoundError:
        try:
            # Default to smallest
            return 8, 6, _readDataFile("font8x6.bin")
        except FileNotFoundError:
            return None


def oled_writetext(textdata, x, y, charwd=6, mode=0):
    """
    Write text with its top left corner at (x, y), using the font that is charwd pixels
    wide (the height is derived from the width).
    """
    charwd = max(charwd, 6)

    charht = int((charwd << 3) / 6)
    if charht & 0x7:
        charht = (charht & 0xF8) + 8

    font = _loadFont(charht, charwd)
    if font is None:
        return
    charht, charwd, fontbytes = font

    if (y & 0x7) == 0:
        # Use optimized loading
        oled_fastwritetext(textdata, x, y, charht, charwd, fontbytes, mode)
        return

    _slowwritetext(textdata, x, y, charht, charwd, fontbytes, mode)


def _slowwritetext(textdata, x, y, charht, charwd,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                   fontbytes, mode=0):
    """Write text whose top is not on a page boundary, a pixel at a time."""
    numfontrow = charht >> 3
    for character in textdata:
        fontoffset = ord(character) * charwd
        fontcol = 0
        while fontcol < charwd and x < OLED_WD:
            fontrow = 0
            row = y
            while fontrow < numfontrow and row < OLED_HT and x >= 0:
                curbyte = fontbytes[fontoffset + fontcol + (OLED_NUMFONTCHAR * charwd * fontrow)]
                # Least significant bit is the top pixel (as in the display memory)
                for bit in range(8):
                    if row >= OLED_HT:
                        break
                    oled_writebuffer(x, row, (curbyte >> bit) & 1, mode)
                    row = row + 1
                fontrow = fontrow + 1
            fontcol = fontcol + 1
            x = x + 1


def oled_fastwritetext(textdata, x, y, charht, charwd,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                       fontbytes, mode=0):
    """Write text whose top lies on a page boundary, copying whole font bytes at a time."""
    numfontrow = charht >> 3
    for character in textdata:
        fontoffset = ord(character) * charwd
        fontcol = 0
        while fontcol < charwd and x < OLED_WD:
            fontrow = 0
            row = y & 0xF8
            while fontrow < numfontrow and row < OLED_HT and x >= 0:
                curbyte = fontbytes[fontoffset + fontcol + (OLED_NUMFONTCHAR * charwd * fontrow)]
                oled_writebyterow(x, row, curbyte, mode)
                fontrow = fontrow + 1
                row = row + 8
            fontcol = fontcol + 1
            x = x + 1


def oled_power(turnon=True):
    """Turn the display on or off."""
    _writeCommand(0xAF if turnon else 0xAE)


def oled_inverse(enable=True):
    """Enable or disable inverse video."""
    _writeCommand(0xA7 if enable else 0xA6)


def oled_fullwhite(enable=True):
    """Turn every pixel on (ignoring the display RAM), or go back to showing the RAM."""
    _writeCommand(0xA5 if enable else 0xA4)


def oled_reset():
    """Reset the addressing mode and ranges of the display."""
    try:
        # Set COM-H Addressing
        bus.write_byte_data(ADDR_OLED, 0, 0x20)
        bus.write_byte_data(ADDR_OLED, 0, 0x1)

        # Set Column range
        bus.write_byte_data(ADDR_OLED, 0, 0x21)
        bus.write_byte_data(ADDR_OLED, 0, 0)
        bus.write_byte_data(ADDR_OLED, 0, OLED_WD - 1)

        # Set Row Range
        bus.write_byte_data(ADDR_OLED, 0, 0x22)
        bus.write_byte_data(ADDR_OLED, 0, 0)
        bus.write_byte_data(ADDR_OLED, 0, (OLED_HT >> 3) - 1)

        # Set Page Addressing
        bus.write_byte_data(ADDR_OLED, 0, 0x20)
        bus.write_byte_data(ADDR_OLED, 0, 0x2)
        # Set GDDRAM Address
        bus.write_byte_data(ADDR_OLED, 0, 0xB0)

        # Set Display Start Line
        bus.write_byte_data(ADDR_OLED, 0, 0x40)
    except OSError:
        pass

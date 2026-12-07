"""OB_7 packet construction, independent of either operating system's radio APIs."""

import hashlib
import hmac
import struct

SERVICE_UUID = "a5c1c000-cc20-ba91-0c1a-ef3f9e643d79"
LED_UUID = "a5c1cc01-cc20-ba91-0c1a-ef3f9e643d79"
CONFIG_UUID = "a5c1cc02-cc20-ba91-0c1a-ef3f9e643d79"
SERIAL_UUID = "a5c1cc03-cc20-ba91-0c1a-ef3f9e643d79"
TEMPLATE = bytes.fromhex("02150112233445566778899aabbccddeeff033020304c3")
PACKET_VERSION = 2


def enrollment_nonce(seed):
    """Nonce after command 1's software reset, including OB_7's boot adjustment.

    Command 1 derives the initial byte at 0x271a0. Software-reset boot adds
    fifteen at 0x27b68, reserving zero as a special value.
    """
    initial = (seed >> 4) & 255 or 0xab
    return (initial + 15) & 255 or 15


def button_name(serial):
    return f"OB{serial[3] & 15:X}{serial[4]:02X}-07"


def pairing_command(value):
    value = bytes(value)
    lengths = {1: 4, 2: 10, 3: 1}
    if len(value) < 2 or value[0] not in lengths:
        raise ValueError("Unsupported pairing command.")
    size = lengths[value[0]]
    if value[1] != size or len(value) != size + 2:
        raise ValueError("Invalid pairing command length.")
    return value[0], value[2:]


def manufacturer_data(secret, counter, mode, salt, sequence, battery=100):
    if len(secret) != 10 or not 0 <= counter <= 0xffffffff:
        raise ValueError("Invalid secret or counter.")
    if any(not 0 <= v <= 255 for v in (mode, salt, sequence)) or not 0 <= battery <= 100:
        raise ValueError("Invalid button state.")
    key = secret + struct.pack("<IBB", counter, mode, salt)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    token = (int.from_bytes(digest[offset:offset + 4], "big") & 0x7fffffff) % 1000000
    body = bytearray(TEMPLATE)
    body[2], body[3] = mode, battery
    struct.pack_into("<I", body, 4, token)
    body[8], body[9] = sequence, 6
    struct.pack_into("<I", body, 10, counter)
    body[14], body[15], body[17] = mode, 0, salt
    return bytes((26, 0xff, 0x59, 0)) + body


def advertising_data(secret, counter, mode, salt, sequence, battery=100):
    # A complete legacy advertisement, including Flags and Nordic manufacturer AD.
    # OB_7 0x2742e writes Flags 0x06 into the advertising-data structure.
    return b"\x02\x01\x06" + manufacturer_data(secret, counter, mode, salt, sequence, battery)


def pairing_fingerprint(secret, seed, mode):
    return hashlib.sha256(secret + struct.pack("<IB", seed, mode)).hexdigest()

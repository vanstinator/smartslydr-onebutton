"""Run the original OB_7 ARM packet builder and compare with the Python encoder.

This uses a locally extracted vendor image; no firmware is copied into the add-on.
Only the final Nordic BLE configure call is intercepted. SHA1, HMAC, HOTP,
manufacturer packing, and the advertising-data encoder execute from the image.
"""

import hashlib
from pathlib import Path
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_R0,
                              UC_ARM_REG_R1, UC_ARM_REG_R2, UC_CPU_ARM_CORTEX_M4)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "onebutton/rootfs/app"))
from protocol import advertising_data, manufacturer_data

IMAGE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("OB_7.bin")
BASE = 0x26000
RAM = 0x20000000
STOP = 0x2f000
REGISTERS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2)


def machine():
    image = IMAGE.read_bytes()
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M4)
    uc.mem_map(BASE, 0xa000)
    uc.mem_write(BASE, image)
    uc.mem_map(RAM, 0x10000)
    # OB_7's startup copy table at 0x2635c initializes this data segment.
    src, dst, end = struct.unpack_from("<III", image, 0x35c)
    uc.mem_write(dst, image[src - BASE:src - BASE + end - dst])
    uc.reg_write(UC_ARM_REG_SP, RAM + 0xf000)
    uc.reg_write(UC_ARM_REG_LR, STOP | 1)
    return uc


def run_authentication(secret, counter, mode, nonce):
    uc = machine()
    uc.mem_write(RAM + 0x2a74, secret)
    for reg, value in zip(REGISTERS, (counter, mode, nonce)):
        uc.reg_write(reg, value)
    uc.emu_start(0x28531, STOP, timeout=5_000_000, count=2_000_000)
    return uc.reg_read(UC_ARM_REG_R0)


def run_packet(secret, counter, mode, nonce, sequence, battery):
    uc = machine()
    uc.mem_write(RAM + 0x2a74, secret)
    uc.mem_write(RAM + 0x22e8, b"\x01")
    uc.mem_write(RAM + 0x22f3, bytes((mode,)))
    uc.mem_write(RAM + 0x22e0, struct.pack("<I", counter))
    uc.mem_write(RAM + 0x2a83, bytes((nonce,)))
    uc.mem_write(RAM + 0x2a84, bytes((sequence,)))
    uc.mem_write(RAM + 0x228c, bytes((battery,)))
    uc.reg_write(UC_ARM_REG_R0, 0)
    captured = []

    def intercept(uc, address, size, data):
        if address == 0x26f58:
            # sd_ble_gap_adv_set_configure(handle*, adv_data*, params*)
            desc = uc.reg_read(UC_ARM_REG_R1)
            pointer = struct.unpack("<I", uc.mem_read(desc, 4))[0]
            length = struct.unpack("<H", uc.mem_read(desc + 4, 2))[0]
            captured.append(bytes(uc.mem_read(pointer, length)))
            uc.emu_stop()

    uc.hook_add(UC_HOOK_CODE, intercept)
    uc.emu_start(0x273b1, STOP, timeout=5_000_000, count=2_000_000)
    if len(captured) != 1:
        raise RuntimeError("Firmware did not reach its final BLE configure call.")
    return captured[0]


if __name__ == "__main__":
    print("firmware_sha256", hashlib.sha256(IMAGE.read_bytes()).hexdigest())
    for counter, mode, nonce, sequence in ((1, 5, 17, 0), (42, 5, 17, 7),
                                          (0x6553f100, 6, 0xab, 7)):
        secret = bytes(range(10))
        actual_token = run_authentication(secret, counter, mode, nonce)
        expected_manufacturer = manufacturer_data(secret, counter, mode, nonce, sequence)
        expected_token = int.from_bytes(expected_manufacturer[8:12], "little")
        actual_packet = run_packet(secret, counter, mode, nonce, sequence, 100)
        expected_packet = advertising_data(secret, counter, mode, nonce, sequence)
        print("vector", counter, mode, nonce, sequence)
        print("token", actual_token, expected_token)
        print("firmware", actual_packet.hex())
        print("python  ", expected_packet.hex())
        assert actual_token == expected_token, "HOTP mismatch against original firmware"
        assert actual_packet == expected_packet, "Advertising packet mismatch against original firmware"
    print("All original-firmware comparisons passed.")

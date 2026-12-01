# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Read-only Modbus TCP access to the cell's PLC.

ReadOnlyModbus exposes exactly two calls, FC03 Read Holding Registers and
FC01 Read Coils. There is deliberately no write method anywhere on it, so no
code in this project can command the cell through it. A packet capture of a
run shows only function codes 01 and 03.
"""
from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException

from .cellmap import COIL, COIL_READ_COUNT, HR, HR_READ_COUNT


class ReadOnlyModbus:
    """Reads only. There is deliberately no write method on this class."""

    def __init__(self, host, port, timeout=1.0):
        self._c = ModbusTcpClient(host, port=port, timeout=timeout, retries=0)

    def connect(self):
        return self._c.connect()

    def read_holding_registers(self, address, count):
        return self._c.read_holding_registers(address, count=count)

    def read_coils(self, address, count):
        return self._c.read_coils(address, count=count)

    def snapshot(self):
        """One FC03 + one FC01 read of the whole map -> ({name: value}, {name: 0/1}).
        Raises OSError / ModbusException / RuntimeError when the PLC does not answer."""
        rh = self.read_holding_registers(0, HR_READ_COUNT)
        rc = self.read_coils(0, COIL_READ_COUNT)
        if rh.isError() or rc.isError():
            raise RuntimeError(f'Modbus error response: {rh if rh.isError() else rc}')
        hr = {name: rh.registers[addr] for name, addr in HR.items()}
        co = {name: int(rc.bits[addr]) for name, addr in COIL.items()}
        return hr, co

    def close(self):
        self._c.close()


READ_ERRORS = (OSError, ModbusException, RuntimeError, AttributeError)

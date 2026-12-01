# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Read-only Modbus TCP access to the cell's PLC.

ReadOnlyModbus exposes exactly two calls, FC03 Read Holding Registers and
FC01 Read Coils. There is deliberately no write method anywhere on it, so no
code in this project can command the cell through it. A packet capture of a
run shows only function codes 01 and 03.

The Micro850 answers only for addresses that are in its Modbus mapping table
(anything else is exception 2, illegal data address), so the map is read in
small groups. probe() finds out once which groups this PLC exposes: on bench
3, for example, the laser registers 20/21 are not mapped.
"""
from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException

from .cellmap import COIL, COIL_READ_COUNT, HR

HR_GROUPS = [(0, 2), (10, 2), (20, 2), (30, 3), (40, 1), (50, 3), (60, 1)]   # (start, count), see docs/cell_modbus_map.md
HR_NAME_AT = {addr: name for name, addr in HR.items()}


class ReadOnlyModbus:
    """Reads only. There is deliberately no write method on this class."""

    def __init__(self, host, port, timeout=1.0):
        self._c = ModbusTcpClient(host, port=port, timeout=timeout, retries=0)
        self.groups = None                       # HR groups this PLC answers for (after probe)
        self.missing = []                        # register names it does not expose

    def connect(self):
        return self._c.connect()

    def read_holding_registers(self, address, count):
        return self._c.read_holding_registers(address, count=count)

    def read_coils(self, address, count):
        return self._c.read_coils(address, count=count)

    def probe(self):
        """Try each register group once; keep the ones the PLC maps. Returns the missing register names."""
        self.groups, self.missing = [], []
        for start, n in HR_GROUPS:
            r = self.read_holding_registers(start, n)
            if r.isError():
                if getattr(r, 'exception_code', None) != 2:
                    raise RuntimeError(f'Modbus error response while probing HR {start}: {r}')
                self.missing += [HR_NAME_AT[a] for a in range(start, start + n) if a in HR_NAME_AT]
            else:
                self.groups.append((start, n))
        if not self.groups:
            raise RuntimeError('the PLC maps none of the expected holding registers')
        return self.missing

    def snapshot(self):
        """Read every mapped group -> ({name: value}, {name: 0/1}). Registers the PLC does not map are
        left out. Raises OSError / ModbusException / RuntimeError when the PLC does not answer."""
        if self.groups is None:
            self.probe()
        hr = {}
        for start, n in self.groups:
            r = self.read_holding_registers(start, n)
            if r.isError():
                raise RuntimeError(f'Modbus error response (HR {start}+{n}): {r}')
            for i, v in enumerate(r.registers[:n]):
                name = HR_NAME_AT.get(start + i)
                if name:
                    hr[name] = v
        rc = self.read_coils(0, COIL_READ_COUNT)
        if rc.isError():
            raise RuntimeError(f'Modbus error response (coils): {rc}')
        co = {name: int(rc.bits[addr]) for name, addr in COIL.items()}
        return hr, co

    def close(self):
        self._c.close()
        self.groups = None                       # probe again after a reconnect


READ_ERRORS = (OSError, ModbusException, RuntimeError, AttributeError)

"""Chargeur d'amorçage STK500 v1 simulé, octet par octet, comme celui de l'UNO."""
from __future__ import annotations


class FakeBootloader:
    def __init__(self, baud=115200, signature=bytes((0x1E, 0x95, 0x0F)), corrupt_read=False,
                 silent_after_pages=None) -> None:
        self.baud = baud
        self.signature = signature
        self.corrupt_read = corrupt_read
        self.silent_after_pages = silent_after_pages
        self.flash = bytearray(b"\xFF" * 32768)
        self.pages_written = 0
        self.opened_bauds = []
        self.left_programming = False

    def open(self, baud):
        self.opened_bauds.append(baud)
        return _Port(self, baud)


class _Port:
    def __init__(self, loader: FakeBootloader, baud: int) -> None:
        self.loader = loader
        self.baud = baud
        self._dtr = True
        self.rts = True
        self.active = False
        self.input = bytearray()
        self.output = bytearray()
        self.address = 0
        self.closed = False

    @property
    def dtr(self) -> bool:
        return self._dtr

    @dtr.setter
    def dtr(self, value: bool) -> None:
        # Le front de DTR redémarre la carte : le chargeur prend la main
        if value and not self._dtr:
            self.active = True
            self.input.clear()
        self._dtr = value

    def close(self) -> None:
        self.closed = True

    def reset_input_buffer(self) -> None:
        self.output.clear()

    def read(self, size: int) -> bytes:
        data = bytes(self.output[:size])
        del self.output[:size]
        return data

    def write(self, data: bytes) -> int:
        if self.active and self.baud == self.loader.baud:
            self.input.extend(data)
            self._process()
        return len(data)

    def _reply(self, payload: bytes = b"") -> None:
        loader = self.loader
        if loader.silent_after_pages is not None and loader.pages_written >= loader.silent_after_pages:
            return
        self.output.extend(b"\x14" + payload + b"\x10")

    def _process(self) -> None:
        loader = self.loader
        buffer = self.input
        while buffer:
            command = buffer[0]
            if command in (0x30, 0x50, 0x51, 0x75):
                if len(buffer) < 2:
                    return
                del buffer[:2]
                if command == 0x75:
                    self._reply(loader.signature)
                else:
                    loader.left_programming |= command == 0x51
                    self._reply()
            elif command == 0x55:
                if len(buffer) < 4:
                    return
                self.address = (buffer[1] | (buffer[2] << 8)) * 2
                del buffer[:4]
                self._reply()
            elif command == 0x64:
                if len(buffer) < 4:
                    return
                size = (buffer[1] << 8) | buffer[2]
                if len(buffer) < 4 + size + 1:
                    return
                loader.flash[self.address:self.address + size] = buffer[4:4 + size]
                loader.pages_written += 1
                del buffer[:4 + size + 1]
                self._reply()
            elif command == 0x74:
                if len(buffer) < 5:
                    return
                size = (buffer[1] << 8) | buffer[2]
                del buffer[:5]
                data = bytearray(loader.flash[self.address:self.address + size])
                if loader.corrupt_read:
                    data[0] ^= 0xFF
                self._reply(bytes(data))
            else:
                del buffer[:1]

from __future__ import annotations

import binascii
import itertools
import logging
import socket
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Nomor urut (SID) berbeda tiap permintaan agar jawabannya bisa dicocokkan.
_sid_counter = itertools.count(1)


@dataclass
class FinsResponse:
    raw: bytes

    @property
    def hex(self) -> str:
        return binascii.hexlify(self.raw).decode("ascii")


class FinsUdpClient:
    def __init__(self, ip: str, port: int = 9600, timeout_sec: float = 2.0) -> None:
        self.ip = ip
        self.port = port
        self.timeout_sec = timeout_sec
        self._sock: socket.socket | None = None
        self._expected: bytes | None = None

    def connect(self) -> None:
        if self._sock is not None:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(self.timeout_sec)
        self._sock = sock

    def close(self) -> None:
        if self._sock is None:
            return
        self._sock.close()
        self._sock = None

    @property
    def is_connected(self) -> bool:
        return self._sock is not None

    def send_raw_hex(self, hex_str: str) -> None:
        if self._sock is None:
            raise RuntimeError("Socket not connected")
        payload = bytearray(binascii.unhexlify(hex_str))
        if len(payload) < 12:
            raise ValueError("FINS frame too short")
        payload[9] = next(_sid_counter) % 256
        self._expected = bytes(payload[9:12])  # SID + kode perintah
        self._sock.sendto(payload, (self.ip, self.port))

    def recv(self, max_bytes: int = 2048) -> FinsResponse:
        if self._sock is None:
            raise RuntimeError("Socket not connected")
        # PLC bisa mengirim jawaban milik perangkat lain yang memakai node sama.
        # Jawaban seperti itu dibuang, bukan dianggap hasil permintaan ini.
        deadline = time.monotonic() + self.timeout_sec
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("No matching FINS response")
                self._sock.settimeout(remaining)
                data, _ = self._sock.recvfrom(max_bytes)
                if self._expected is None or data[9:12] == self._expected:
                    return FinsResponse(raw=data)
                logger.warning(
                    "Ignored FINS response for another request: %s. "
                    "Check that CLIENT_NODE is not used by another device.",
                    data[:14].hex(),
                )
        finally:
            self._sock.settimeout(self.timeout_sec)

    def __enter__(self) -> "FinsUdpClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

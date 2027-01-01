"""
Lingkungan uji terisolasi: PLC FINS tiruan, Odoo tiruan, dan SQLite.
Tidak pernah memakai .env, sehingga tidak bisa menyentuh Odoo/PLC asli.
"""
import json
import logging
import os
import socket
import struct
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


class FakePLC:
    def __init__(self):
        self.mem = {}
        self.foreign_replies = []  # jawaban milik perangkat lain
        self.fail_writes = set()  # alamat awal yang tidak dijawab
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                data, peer = self.sock.recvfrom(4096)
            except OSError:
                continue
            header = bytes(9) + data[9:10]
            for foreign in self.foreign_replies:
                self.sock.sendto(foreign, peer)
            address, _, count = struct.unpack(">HBH", data[13:18])
            if data[11] == 1:
                body = struct.pack(f">{count}H", *(self.mem.get(address + i, 0) for i in range(count)))
                self.sock.sendto(header + b"\1\1\0\0" + body, peer)
            elif address not in self.fail_writes:
                for i, word in enumerate(struct.unpack(f">{count}H", data[18:])):
                    self.mem[address + i] = word
                self.sock.sendto(header + b"\1\2\0\0", peer)

    def put(self, address, *words):
        for i, word in enumerate(words):
            self.mem[address + i] = word

    def runnable_slots(self):
        """Slot yang akan diambil PLC: berisi MO dan status_read_data=0."""
        return [
            n + 1
            for n in range(10)
            if self.mem.get(7001 + 100 * n) and not self.mem.get(7076 + 100 * n)
        ]

    def run_batch(self, slot, **words):
        """PLC mengerjakan slot: salin WRITE -> READ area, tandai sudah dibaca."""
        for i in range(77):
            self.mem[6000 + 100 * (slot - 1) + i] = self.mem.get(7000 + 100 * (slot - 1) + i, 0)
        self.mem[7076 + 100 * (slot - 1)] = 1


class FakeOdoo(HTTPServer):
    SESSION = "SECRET-SESSION-ID"

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.reset()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def reset(self):
        self.calls = []
        self.replies = {}
        self.mos = []

    def sent(self, suffix):
        return [body for path, body in self.calls if path.endswith(suffix)]


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        odoo = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        odoo.calls.append((self.path, body))
        reply = next((r for s, r in odoo.replies.items() if self.path.endswith(s)), None)
        login = self.path.endswith("authenticate")
        if reply == "drop":
            self.connection.close()
            return
        if reply is None:
            if not login and odoo.SESSION not in (self.headers.get("Cookie") or ""):
                reply = {"error": {"code": 100, "message": "Odoo Session Expired"}}
            elif "mo-list" in self.path:
                rows = odoo.mos[body["offset"]: body["offset"] + body["limit"]]
                reply = {"result": {"status": "success", "data": rows}}
            elif login:
                reply = {"result": {"status": "success", "uid": 2, "session_id": odoo.SESSION}}
            else:
                reply = {"result": {"status": "success"}}
        raw = json.dumps({"jsonrpc": "2.0", "id": None, **reply}).encode()
        self.send_response(200)
        if login:
            self.send_header("Set-Cookie", f"session_id={odoo.SESSION}; Path=/")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("asyncio").setLevel(logging.WARNING)
_plc, _odoo = FakePLC(), FakeOdoo()
_url = f"http://127.0.0.1:{_odoo.server_port}"
API_KEY = "test-key"
os.environ.update(
    DATABASE_URL="sqlite://",
    ODOO_BASE_URL=_url,
    ODOO_URL=_url,
    ODOO_DB="test",
    ODOO_USERNAME="test",
    ODOO_PASSWORD="test",
    PLC_IP="127.0.0.1",
    PLC_PORT=str(_plc.port),
    PLC_TIMEOUT_SEC="0.05",
    MIDDLEWARE_API_KEY=API_KEY,
    ENABLE_AUTO_SYNC="false",
    SYNC_BATCH_LIMIT="10",
    EXPECTED_BATCH_MAX_KG="1000",
    BATCH_WEIGHT_WARN_MARGIN_KG="50",
    MANUAL_WEIGHING_REFERENCE_KEY="ALL",
)

import sqlalchemy  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

_create_engine = sqlalchemy.create_engine
_db_file = os.path.join(tempfile.mkdtemp(prefix="middleware-test-"), "test.db")
# Koneksi terpisah per session, seperti Postgres. timeout=0: log yang bentrok dengan
# transaksi berjalan dilewati saja, tidak menunggu.
sqlalchemy.create_engine = lambda *a, **k: _create_engine(
    f"sqlite:///{_db_file}",
    poolclass=NullPool,
    connect_args={"check_same_thread": False, "timeout": 0},
)
from app.core.config import get_settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
import app.models  # noqa: E402,F401
from app.models.system_log import SystemLog  # noqa: E402,F401

sqlalchemy.create_engine = _create_engine
assert get_settings().odoo_base_url == _url and get_settings().plc_ip == "127.0.0.1"

for _table in Base.metadata.tables.values():
    _id = _table.c.id
    _id.type = sqlalchemy.Uuid(as_uuid=True)
    _id.server_default = None
    _id.default = sqlalchemy.ColumnDefault(uuid.uuid4)
    _id.default._set_parent(_id)
    for _column in _table.columns:
        # SQLite menyimpan DEFAULT 'false' sebagai teks; Postgres mengubahnya ke boolean.
        if isinstance(_column.type, sqlalchemy.Boolean) and _column.server_default is not None:
            _value = str(_column.server_default.arg) == "true"
            _column.server_default = sqlalchemy.DefaultClause(sqlalchemy.text(str(int(_value))))


@pytest.fixture(autouse=True)
def _clean():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    _plc.mem.clear()
    _plc.fail_writes.clear()
    _plc.foreign_replies.clear()
    _odoo.reset()


@pytest.fixture
def plc():
    return _plc


@pytest.fixture
def odoo():
    return _odoo


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def make_mo(number, quantity=1000.0, silo101=600.0, tetes=40.0):
    return {
        "mo_id": f"WH/MO/{number:05d}",
        "quantity": quantity,
        "product_name": "JF SUPER 2A 25",
        "equipment": {"code": "PLC01"},
        "components_consumption": [
            {"product_name": "Jagung", "to_consume": silo101, "equipment": {"code": "silo101"}},
            {"product_name": "Tetes", "to_consume": tetes, "equipment": {"code": "lq114"}},
        ],
    }

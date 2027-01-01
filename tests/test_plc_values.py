import pytest

from app.services.plc_read_service import get_plc_read_service
from app.services.plc_write_service import get_plc_write_service


def write(mo_id="WH/MO/00012", **data):
    get_plc_write_service().write_mo_batch_to_plc(
        {"mo_id": mo_id, "finished_goods": "JF SUPER 2A 25", "consumption": 1000, **data}, 1, True
    )


def test_rounding_is_exact():
    convert = get_plc_write_service()._convert_to_words
    for cents in range(1, 200001):
        assert convert(cents / 100, "REAL", scale=100, word_count=2) == [cents >> 16, cents & 0xFFFF]


@pytest.mark.parametrize("mo_id", ["WH/MO/00012", "SPRNK/MO/00012", "WH1/MO/00012"])
def test_mo_name_round_trip(plc, mo_id):
    write(mo_id)
    plc.run_batch(1)
    assert get_plc_read_service().read_batch_data(1)["mo_id"] == mo_id


@pytest.mark.parametrize(
    "words, expected",
    [
        ((0, 8100), 81.0),
        ((0xFFFF, 0xFFFF), 0.0),  # -0.01 kg: timbangan kosong
        ((0xFFFF, 0xF000), None),  # -40.96 kg
        ((0x000A, 0), None),  # 6553.60 kg
    ],
)
def test_silo_value(plc, words, expected):
    write()
    plc.run_batch(1)
    plc.put(6028, *words)
    data = get_plc_read_service().read_batch_data(1)
    assert data["silos"]["a"]["consumption"] == expected
    assert data["invalid_fields"] == ([] if expected is not None else ["SILO ID 101 Consumption"])


def test_silo_110_layout_from_live_snapshot(plc):
    write()
    plc.run_batch(1)
    plc.put(6054, 109, 110, 10700)
    data = get_plc_read_service().read_batch_data(1)
    assert data["silos"]["j"]["consumption"] == 107.0
    assert data["invalid_fields"] == []


# Jawaban asli yang diterima dari PLC produksi untuk permintaan perangkat lain,
# dan jawaban dengan perintah baca/tulis yang sama tetapi nomor urut berbeda.
FOREIGN = [
    bytes.fromhex("c000020001000008002001040000824320824647824b20825441824c55"),
    bytes(10) + b"\1\1\0\0" + b"\x12\x34" * 77,
    bytes(10) + b"\1\2\0\0",
]


def test_replies_for_other_devices_are_ignored(plc, monkeypatch):
    from app.services import fins_client

    monkeypatch.setattr(fins_client, "_sid_counter", iter(range(1, 256)))
    plc.foreign_replies = FOREIGN
    write()
    plc.run_batch(1)
    assert get_plc_read_service().read_batch_data(1)["mo_id"] == "WH/MO/00012"


def test_foreign_reply_does_not_confirm_a_failed_write(plc):
    plc.foreign_replies = FOREIGN
    plc.fail_writes.add(7000)
    with pytest.raises(Exception):
        write()


@pytest.mark.parametrize(
    "odoo_name, expected",
    [
        ("[SPR/STOR/FG/KONS/4.3.2] JAB FEED PLUS 50 KG", "JF PLUS 50 KG"),
        ("[SPR/STOR/FG/KONS/4.3.27] JAB FEED SUPER PLUS UVP", "JF SPR PLUS UVP"),
        ("[40148] FMN", "FMN"),
        ("JF SUPER 2A", "JF SUPER 2A"),
        ("[X] PRODUK BARU NAMA PANJANG", "PRODUK BARU NAMA"),
    ],
)
def test_product_name_has_no_internal_reference(plc, odoo_name, expected):
    write(finished_goods=odoo_name)
    for start in (7009, 7017):
        words = [plc.mem[start + i] for i in range(8)]
        text = "".join(chr(w >> 8) + chr(w & 0xFF) for w in words).rstrip("\0")
        assert text == expected


def test_short_product_names_fit_and_are_unique():
    from app.services.plc_write_service import _load_plc_product_names

    names = _load_plc_product_names()
    assert all(len(short) <= 16 for short in names.values())
    assert len(set(names.values())) == len(names)
    assert all(key == key.upper() for key in names)

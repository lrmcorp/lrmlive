from livehost.textutil import extract_numbers, similarity, speakable, terbilang


def test_terbilang():
    assert terbilang(0) == "nol"
    assert terbilang(11) == "sebelas"
    assert terbilang(19) == "sembilan belas"
    assert terbilang(100) == "seratus"
    assert terbilang(1000) == "seribu"
    assert terbilang(59000) == "lima puluh sembilan ribu"
    assert terbilang(125000) == "seratus dua puluh lima ribu"
    assert terbilang(1500000) == "satu juta lima ratus ribu"


def test_extract_numbers():
    assert (59000.0, "number") in extract_numbers("cuma Rp59.000 aja")
    assert (59000.0, "number") in extract_numbers("59rb kak")
    assert (59000.0, "number") in extract_numbers("59 ribu")
    assert (1500000.0, "number") in extract_numbers("1,5jt")
    assert (10.0, "percent") in extract_numbers("diskon 10%")


def test_speakable():
    assert speakable("harga Rp59.000") == "harga lima puluh sembilan ribu rupiah"
    assert "sepuluh persen" in speakable("diskon 10%")


def test_similarity():
    assert similarity("yuk checkout sekarang juga kak", "yuk checkout sekarang juga kak") == 1.0
    assert similarity("yuk checkout sekarang juga kak", "bahan kaos ini adem banget") == 0.0

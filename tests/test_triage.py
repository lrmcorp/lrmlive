from livehost.brain.triage import triage


def test_categories():
    assert triage("kak harganya berapa?").category == "question"
    assert triage("kak harganya berapa?").priority == 3
    assert triage("halo kak").category == "greeting"
    assert triage("cek link bio www.murah.com").category == "spam"
    assert triage("dasar penipu").category == "abuse"
    assert triage("wkwk").category == "other"

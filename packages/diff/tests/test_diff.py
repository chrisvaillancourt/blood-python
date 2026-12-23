import difflib
import random

import blood_diff
import pytest

OLD = "one\ntwo\nthree\nfour\n"
NEW = "one\n2\nthree\nfour\nfive\n"


def test_unified():
    assert blood_diff.unified(OLD, NEW, "before", "after", context=1) == (
        "--- before\n+++ after\n@@ -1,4 +1,5 @@\n one\n-two\n+2\n three\n four\n+five\n"
    )
    assert blood_diff.unified(OLD, OLD) == ""


def test_edits_and_stats():
    edits = blood_diff.edits(OLD, NEW)
    assert [e.op for e in edits] == ["equal", "delete", "insert", "equal", "insert"]
    assert edits[1] == ("delete", 1, 1, 1, 0)
    assert blood_diff.stats(OLD, NEW) == (2, 1, 3)
    assert blood_diff.stats(OLD, NEW).added == 2


def test_apply():
    assert blood_diff.apply(OLD, blood_diff.unified(OLD, NEW)) == NEW
    with pytest.raises(blood_diff.PatchError, match="line 5 of the patch") as error:
        blood_diff.apply("one\nTWO\nthree\nfour\n", blood_diff.unified(OLD, NEW))
    assert error.value.line == 5
    with pytest.raises(blood_diff.PatchError) as error:
        blood_diff.apply(OLD, "hello")
    assert error.value.line is None


def test_merge():
    clean = blood_diff.merge(OLD, NEW, "zero\n" + OLD)
    assert clean == ("zero\n" + NEW, 0)
    clash = blood_diff.merge("a\n", "b\n", "c\n", "mine", "yours", style="diff3")
    assert clash.conflicts == 1
    assert clash.text == "<<<<<<< mine\nb\n||||||| base\na\n=======\nc\n>>>>>>> yours\n"


def test_random_texts_round_trip_and_agree_with_difflib_on_what_changed():
    rng = random.Random(7)
    words = ["alpha", "beta", "", "ünï", "x\r", "  tab\t"]
    for _ in range(300):
        old = [rng.choice(words) + "\n" for _ in range(rng.randrange(12))]
        new = [w for w in old if rng.random() > 0.3]
        for _ in range(rng.randrange(4)):
            new.insert(rng.randrange(len(new) + 1), rng.choice(words) + "\n")
        a, b = "".join(old), "".join(new)
        if rng.random() < 0.3:
            b = b.removesuffix("\n")
        patch = blood_diff.unified(a, b)
        assert (patch == "") == (a == b)
        if patch:
            assert blood_diff.apply(a, patch) == b
        kept = sum(
            m.size
            for m in difflib.SequenceMatcher(
                None, a.splitlines(True), b.splitlines(True), autojunk=False
            ).get_matching_blocks()
        )
        assert blood_diff.stats(a, b).equal >= kept

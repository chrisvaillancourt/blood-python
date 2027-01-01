import difflib
import random
import re
from pathlib import Path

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
    assert blood_diff.apply(OLD, blood_diff.unified(OLD, OLD)) == OLD


@pytest.mark.parametrize(
    ("patch", "why", "line"),
    [
        ("@@ -1 +1 @@\n-hello\n", "shorter than its header", None),
        ("@@ -1,2 +1,2 @@\n-hello\n+x\n-there\n", "shorter than its header", None),
        ("@@ -1,1 +1,1 @@\n-hello\n+x\n+y\n", "line 4 .* doesn't match its header", 4),
    ],
)
def test_hunks_that_do_not_match_their_header(patch, why, line):
    with pytest.raises(blood_diff.PatchError, match=why) as error:
        blood_diff.apply("hello\nthere\n", patch)
    assert error.value.line == line


def test_a_bad_hunk_header_names_its_line():
    with pytest.raises(blood_diff.PatchError, match="line 3 of the patch") as error:
        blood_diff.apply("a\nb\n", "--- a\n+++ b\n@@ nonsense @@\n-a\n+c\n")
    assert error.value.line == 3


def test_a_short_hunk_does_not_blame_the_next_header_for_its_syntax():
    patch = "@@ -1 +1 @@\n-a\n@@ -2 +2 @@\n-b\n+B\n"
    with pytest.raises(blood_diff.PatchError, match="a hunk can't start here") as error:
        blood_diff.apply("a\nb\n", patch)
    assert error.value.line == 3
    assert blood_diff.apply("a\nb\n", patch.replace("-a\n", "-a\n+A\n")) == "A\nB\n"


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


def test_conflict_styles():
    texts = ("a\nmid\nz\n", "a\nsame\nours\nz\n", "a\nsame\ntheirs\nz\n")
    merge = blood_diff.merge(*texts, style="merge").text
    diff3 = blood_diff.merge(*texts, style="diff3").text
    zdiff3 = blood_diff.merge(*texts, style="zdiff3").text
    assert "|||||||" not in merge
    assert "||||||| base\nmid\n" in diff3
    assert diff3.count("same\n") == 2
    assert "||||||| base\nmid\n" in zdiff3
    assert zdiff3.startswith("a\nsame\n<<<<<<< ours\nours\n")


def test_the_readme_example_runs(capsys):
    readme = (Path(__file__).parents[1] / "README.md").read_text()
    exec(re.search(r"```python\n(.*?)```", readme, re.DOTALL).group(1), {})
    assert capsys.readouterr().out

"""What gets refused, and whether the message says what to change."""

from pathlib import Path

import pytest

from blood_python.build import BuildError, build
from blood_python.surface import Unsupported


def problem(tmp_path: Path, code: str) -> str:
    (tmp_path / "package.blood").write_text('Package { name: "bad" }')
    (tmp_path / "lib.blood").write_text(f"namespace bad\n\n{code}\n")
    with pytest.raises((Unsupported, BuildError)) as error:
        build(tmp_path)
    return str(error.value)


def test_every_problem_is_listed_at_once(tmp_path):
    text = problem(
        tmp_path,
        """
pub fn generic<T: std.Clone>(x: T) -> T { x.clone() }
pub fn mapped() -> Map<str, u64> { Map.new() }
@derive(std.Show) pub enum A { X }
@derive(std.Show) pub enum B { X }
pub fn two(n: u64) -> u64 fails { A, B } {
    if n == 1 { fail A.X }
    if n == 2 { fail B.X }
    n
}
pub struct Shy { priv x: u64 }
pub fn shy() -> Shy { Shy { x: 1 } }
pub enum Loaded { Full(u64), Empty }
pub fn loaded() -> Loaded { .Empty }
pub fn slice(from: u64) -> u64 { from }
pub fn many() -> Vec<Thing> { [] }
pub struct Thing { priv n: u64 }
pub fn Thing.new() -> Thing { Thing { n: 1 } }
pub fn TrapError() -> u64 { 1 }
pub fn fine() -> u64 { 1 }
""",
    )
    for part in (
        "generic functions",
        "`Map<str, u64>`",
        "gather them in one enum",
        "private field `x`",
        "variants that carry data",
        "`from` is a Python keyword",
        "inside another value",
        "`TrapError`",
    ):
        assert part in text
    assert "fine" not in text


def test_a_blood_error_is_shown(tmp_path):
    assert "nope is not bound" in problem(tmp_path, "pub fn f() -> u64 { nope() }")


def test_nothing_public(tmp_path):
    assert "no `pub fn`" in problem(tmp_path, "priv fn f() -> u64 { 1 }")

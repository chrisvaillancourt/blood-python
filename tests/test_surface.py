"""What gets refused, and whether the message says what to change."""

import re
import subprocess
import sys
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


CASES = {
    "generic functions": "pub fn f<T: std.Clone>(x: T) -> T { x.clone() }",
    "`Map<str, u64>` has no Python form": "pub fn f() -> Map<str, u64> { Map.new() }",
    "gather them in one enum": """@derive(std.Show) pub enum A { X }
@derive(std.Show) pub enum B { X }
pub fn f(n: u64) -> u64 fails { A, B } {
    if n == 1 { fail A.X }
    if n == 2 { fail B.X }
    n
}""",
    "`bad.R` is `priv`": "priv struct R { pub n: u64 }\npub fn f() -> R { R { n: 1 } }",
    "`bad.E` is `priv`": """priv struct E { pub n: u64 }
pub fn f(n: u64) -> u64 fails { E } { if n == 0 { fail E { n } } else { n } }""",
    "private field `x`": "pub struct S { priv x: u64 }\npub fn f() -> S { S { x: 1 } }",
    "variants that carry data": "pub enum E { Full(u64), Empty }\npub fn f() -> E { .Empty }",
    "`from` is a Python keyword": "pub fn slice(from: u64) -> u64 { from }",
    "Odd.is: `is` is a Python keyword": """pub struct Odd { priv n: u64 }
pub fn Odd.is(o: Odd) -> u64 { o.n }""",
    "inside another value": """pub struct T { priv n: u64 }
pub fn T.new() -> T { T { n: 1 } }
pub fn f() -> Vec<T> { [] }""",
    "`TrapError`": "pub fn TrapError() -> u64 { 1 }",
    "for generated code": "pub fn bpy_fun() -> u64 { 1 }",
    "start with `_`": "pub fn __all__() -> u64 { 1 }",
    "`HTTP` and `Http` would both be 'http'": """pub enum Mode { HTTP, Http }
pub fn f() -> Mode { .Http }""",
    "two `None`s": "pub fn f() -> Option<Option<u64>> { .None }",
    "two `None`s of `Option<()>`": "pub fn f() -> Option<()> { .None }",
    "as a result and as an exception": """@derive(std.Show) pub struct E { pub n: u64 }
pub fn f() -> E { E { n: 1 } }
pub fn g(n: u64) -> u64 fails { E } { if n == 0 { fail E { n } } else { n } }""",
    "Python uses `n_fields` itself": """pub struct R { pub n_fields: u64 }
pub fn f() -> R { R { n_fields: 1 } }""",
    "Python uses `args` itself": """@derive(std.Show) pub struct E { pub args: u64 }
pub fn f(n: u64) -> u64 fails { E } { if n == 0 { fail E { args: n } } else { n } }""",
    "contains itself": """pub struct Node { pub children: Vec<Node> }
pub fn f() -> Node { Node { children: [] } }""",
    "`()` can't be an argument": "pub fn f(x: ()) -> u64 { let _ = x; 1 }",
    "`__debug__` isn't a name Python lets you use": "pub fn f(__debug__: u64) -> u64 { 1 }",
    "`r#type` isn't a Python name": """pub enum Mode { Go, r#type }
pub fn f() -> Mode { .Go }""",
    "`bad.Option` has variants that carry data": """pub enum Option { Full(u64) }
pub fn f() -> Option { .Full(1) }""",
    "can only default to `.None`": "pub fn f(n: Option<u64> = .Some(8)) -> u64 { n ?? 1 }",
}


@pytest.mark.parametrize("message", CASES)
def test_what_has_no_python_form_is_refused(tmp_path, message):
    text = problem(tmp_path, f"{CASES[message]}\npub fn fine() -> u64 {{ 1 }}")
    assert "no Python form" in text
    assert message in text
    assert "fine" not in text


def test_every_problem_is_listed_at_once(tmp_path):
    text = problem(tmp_path, "pub fn a(x: ()) {}\npub fn b(x: ()) {}")
    assert text.count("  - ") == 2


def test_code_outside_the_namespace_is_refused(tmp_path):
    (tmp_path / "other.blood").write_text("namespace other\n\npub fn lost() -> u64 { 1 }\n")
    assert "other.lost: is outside" in problem(tmp_path, "pub fn found() -> u64 { 1 }")


def test_a_blood_error_is_shown(tmp_path):
    assert "unbound_name: nope" in problem(tmp_path, "pub fn f() -> u64 { nope() }")


def test_nothing_public(tmp_path):
    assert "no `pub fn`" in problem(tmp_path, "priv fn f() -> u64 { 1 }")


def test_a_package_name_with_a_hyphen(tmp_path):
    (tmp_path / "package.blood").write_text('Package { name: "my-pkg" }')
    (tmp_path / "lib.blood").write_text("namespace my_pkg\n\npub fn ok() -> u64 { 1 }\n")
    built = build(tmp_path)
    assert built.module == "my_pkg"


def test_types_named_like_builtins(tmp_path):
    (tmp_path / "package.blood").write_text('Package { name: "names" }')
    code = "pub enum Exception { A, B }\npub struct object { pub int: u64 }\n"
    code += "pub fn f() -> Exception { .A }\npub fn g() -> object { object { int: 1 } }\n"
    (tmp_path / "lib.blood").write_text(f"namespace names\n\n{code}")
    site = tmp_path / "site/names"
    site.mkdir(parents=True)
    (site / "__init__.pyi").write_bytes(build(tmp_path).files["names/__init__.pyi"])
    command = [sys.executable, "-m", "ty", "check", "--python-version", "3.12", str(site)]
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout


def rebuild(project: Path, code: str) -> set[str]:
    (project / "package.blood").write_text('Package { name: "again" }')
    (project / "lib.blood").write_text(f"namespace again\n\n{code}\n")
    stub = build(project).files["again/__init__.pyi"].decode()
    return set(re.findall(r"^def (\w+)", stub, re.MULTILINE))


def test_a_rebuild_follows_renames_and_new_files(tmp_path):
    assert rebuild(tmp_path, "pub fn before() -> u64 { 1 }") == {"before"}
    (tmp_path / "target").mkdir()
    more = "namespace again\n\n/// Not an enum.\npub struct P { pub a: u64 }\n"
    (tmp_path / "target/more.blood").write_text(more + "pub fn more() -> P { P { a: 1 } }\n")
    helper = "namespace again\n\npub fn {}() -> u64 {{ 1 }}\n"
    (tmp_path / "lib_tests.blood").write_text(helper.format("unseen"))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/util.blood").write_text(helper.format("unseen_too"))
    (tmp_path / "spec.blood").write_text(helper.format("seen"))
    assert rebuild(tmp_path, "pub fn after() -> u64 { 1 }") == {"after", "more", "seen"}


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ('Package { name: "class" }', "`class` is a Python keyword"),
        ('Package { name: "p", batches: [Batch { name: "b", include: ["a.blood"] }] }', "batches"),
    ],
)
def test_manifests_that_are_refused(tmp_path, manifest, message):
    (tmp_path / "package.blood").write_text(manifest)
    with pytest.raises((BuildError, Unsupported), match=message):
        build(tmp_path)


def test_a_constructor_with_many_parameters(tmp_path):
    (tmp_path / "package.blood").write_text('Package { name: "wide" }')
    params = ", ".join(f"p{i}: u64" for i in range(300))
    code = "pub struct Wide { priv n: u64 }\n"
    code += f"pub fn Wide.new({params}) -> Wide {{ Wide {{ n: p299 }} }}"
    code += "\npub fn Wide.last(w: Wide) -> u64 { w.n }"
    (tmp_path / "lib.blood").write_text(f"namespace wide\n\n{code}\n")
    for name, data in build(tmp_path).files.items():
        (tmp_path / "site" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "site" / name).write_bytes(data)
    command = "import sys; sys.path.insert(0, sys.argv[1]); from wide import Wide; "
    command += "print(Wide(*range(300)).last(), Wide(*range(299), p299=5).last())"
    done = subprocess.run(
        [sys.executable, "-I", "-c", command, str(tmp_path / "site")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.split() == ["299", "5"]

"""Whether a name in a signature means the same to Python as it does to Blood.

Blood looks a name up in the `namespace` of the file that declares it, and only then in the one that
the declaration's own full name suggests.
"""

import pytest

from blood_python.surface import Unsupported


def test_a_default_has_its_meaning_from_where_it_is_declared(run_package):
    lib = """namespace t
priv const LIMIT: u64 = 7
pub fn t.tools.read(x: u64 = LIMIT) -> u64 { x }
pub fn native() -> u64 { t.tools.read() }
pub struct Box { priv n: u64 }
priv const Box.LIMIT: u64 = 99
priv const Box.SIZE: u64 = 5
pub fn Box.new(n: u64 = LIMIT, size: u64 = SIZE) -> Box { Box { n: n * 10 + size } }
pub fn Box.get(b: Box) -> u64 { b.n }
"""
    tools = """namespace t.tools
pub const LIMIT: u64 = 99
pub fn write(x: u64 = LIMIT) -> u64 { x }
"""
    code = "print(t.read(), t.native(), t.write(), t.Box().get())"
    said = run_package(code, {"lib.blood": lib, "tools.blood": tools})
    assert said == ["7", "7", "99", "75"]


def test_a_type_has_its_meaning_from_where_it_is_declared(run_package):
    lib = """namespace t
pub struct Size { pub near: u64 }
pub fn t.tools.size() -> Size { Size { near: 1 } }
pub struct t.tools.Pair { pub size: Size }
pub fn t.tools.pair() -> t.tools.Pair { t.tools.Pair { size: Size { near: 2 } } }
pub struct t.tools.Bad { pub n: u64 }
impl std.Show for t.tools.Bad { fn show(x: Self, mut s: str) { s.push("shown") } }
pub fn refuse(n: u64) -> u64 fails { t.tools.Bad } {
    if n == 0 { fail t.tools.Bad { n } } else { n }
}
"""
    tools = """namespace t.tools
pub struct Size { pub far: u64 }
"""
    code = """
print(t.size().near, t.pair().size.near)
try:
    t.refuse(0)
except t.Bad as error:
    print(error, error.n)
"""
    said = run_package(code, {"lib.blood": lib, "tools.blood": tools})
    assert said == ["1", "2", "shown", "0"]


def test_a_service_gets_the_layer_that_blood_would_use(run_package):
    lib = """namespace t
pub service t.inner.Greeter default Polite { fn word() -> u64; }
pub layer Polite: t.inner.Greeter { fn word() -> u64 { 7 } }
pub fn greet() -> u64 needs { t.inner.Greeter } { t.inner.Greeter.word() }
pub service Own default Hidden { fn word() -> u64; }
priv layer Hidden: Own { fn word() -> u64 { 8 } }
pub fn own() -> u64 needs { Own } { Own.word() }
"""
    inner = """namespace t.inner
pub layer Polite: Greeter { fn word() -> u64 { 99 } }
"""
    said = run_package("print(t.greet(), t.own())", {"lib.blood": lib, "inner.blood": inner})
    assert said == ["7", "8"]


def test_a_private_layer_in_another_namespace_is_refused(run_package):
    inner = """namespace t.inner
pub service Greeter default Hidden { fn word() -> u64; }
priv layer Hidden: Greeter { fn word() -> u64 { 7 } }
pub fn greet() -> u64 needs { Greeter } { Greeter.word() }
"""
    with pytest.raises(Unsupported, match=r"`t\.inner\.Hidden`, which is `priv`.* Provide it in"):
        run_package("", {"inner.blood": inner})


def test_no_generated_name_hides_a_private_constant(run_package):
    lib = """namespace t
priv const bpy_cx: u64 = 7
priv const bpy_p0: u64 = 8
priv const bpy_p0_given: bool = true
priv const bpy_s: [u64; 2] = [1, 2]
pub fn a(n: u64 = bpy_cx) -> u64 { n }
pub fn b(n: u64 = bpy_p0) -> u64 { n }
pub fn c(n: bool = bpy_p0_given) -> bool { n }
pub fn d(n: [u64] = bpy_s) -> u64 { n.len }
"""
    said = run_package("print(t.a(), t.b(), t.c(), t.d(), t.a(9))", {"lib.blood": lib})
    assert said == ["7", "8", "True", "2", "9"]


@pytest.mark.parametrize("namespace", ["t", "t.inner"])
def test_defaults_of_every_type(run_package, namespace):
    lib = """
priv const PAIR: [f64; 2] = [1.0, 2.0]
priv const WORD: str = "abc"
priv fn made() -> Vec<f64> { [1.0] }
@derive(Copy) pub enum Mode { Fast, Slow }
pub fn constant(x: [f64] = PAIR) -> Vec<f64> { x.to_vec() }
pub fn called(x: [f64] = made(), move y: Vec<f64> = made()) -> u64 { x.len + y.len() }
pub fn empty(x: [f64] = []) -> u64 { x.len }
pub fn words(x: [str] = ["a$$1", WORD]) -> Vec<str> { x.to_vec() }
pub fn raw(x: [u8] = b"xyz", y: Vec<u8> = []) -> u64 { x.len + y.len() }
pub fn text(x: str = WORD) -> str { x.clone() }
pub fn mode(x: Mode = .Slow, y: i32 = -1, z: f32 = 1.5e3) -> (Mode, i32, f32) { (x, y, z) }
pub fn maybe(x: Option<[u8]> = .None) -> bool { x is .None }
"""
    code = """
print(*t.constant(), t.called(), t.empty(), *t.words(), t.raw(), t.text(), *t.mode(), t.maybe())
print(*t.constant([3]), t.called([]), t.empty([1]), *t.words(["q"]), t.raw(b""), t.text("z"))
"""
    said = run_package(code, {"lib.blood": f"namespace {namespace}\n{lib}"})
    first = "1.0 2.0 2 0 a$1 abc 3 abc slow -1 1500.0 True"
    assert said == f"{first} 3.0 1 1 q 0 z".split()

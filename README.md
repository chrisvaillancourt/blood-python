# blood-python

Builds Python packages from [Blood](https://github.com/anomalyco/blood) code. You write plain Blood functions, and Python users install a normal wheel with type hints. They don't need Blood.

It does for Blood what PyO3 and maturin do for Rust. Early days: Blood is pre-alpha, and so is this.

## Example

[`packages/diff`](packages/diff) wraps Blood's `diff` package:

```python
import blood_diff

patch = blood_diff.unified("one\ntwo\n", "one\n2\n")
blood_diff.apply("one\ntwo\n", patch)  # "one\n2\n"
blood_diff.merge("a\n", "b\n", "c\n", style="diff3")  # Merged(text="<<<<<<< ours…", conflicts=1)
```

## Make a package

You need [Blood](https://github.com/anomalyco/blood) 0.0.20, Clang 16 or later, and [uv](https://docs.astral.sh/uv/). A project has three files:

```toml
# pyproject.toml
[project]
name = "shouting"
version = "0.1.0"
requires-python = ">=3.12"

[build-system]
requires = ["blood-python"]
build-backend = "blood_python"

[tool.uv.sources]
blood-python = { path = "../blood-python" }    # it isn't on PyPI yet

[tool.uv]
cache-keys = [{ file = "pyproject.toml" }, { file = "**/*.blood" }, { file = "package.lock" }]
```

```blood
// package.blood
Package { name: "shouting" }
```

```blood
// lib.blood
namespace shouting

/// Makes `text` loud.
pub fn shout(text: str, marks: u64 = 1) -> str {
    let out = text.clone()
    for _ in 0..marks { out.push("!") }
    out
}
```

`uv sync` builds and installs it, and `uv build --wheel` makes the wheel. The `cache-keys` make `uv sync` rebuild after you change Blood code.

To use one of Blood's own packages, add it with `blood pkg add NAME` and call it from your functions. `blood pkg lock` pins the versions.

## What Python sees

Every `pub fn` in the package becomes a function, with its `///` comment as the docstring. Anything that has no Python form stops the build, with a list of what to change. Make helpers `priv`.

| Blood | Python |
|---|---|
| integers, `f32`, `f64`, `bool`, `str` | `int`, `float`, `bool`, `str`; a number that doesn't fit raises `OverflowError` |
| `[u8]`, `Vec<u8>`, `std.bytes.Bytes` | takes any bytes-like object, returns `bytes` |
| `[f64]` and other number slices | takes a matching buffer (`array`, NumPy) without copying, or copies any sequence |
| `mut [f64]` | writes into a writable buffer |
| `[str]`, `Vec<T>` | takes a sequence, returns a `list` |
| `Option<T>`, `(A, B)` | `T \| None`, `tuple` |
| a struct whose fields are all `pub` | returned as a named tuple |
| an enum without data | strings, typed as a `Literal` |
| a struct with functions of its own (`Counter.new`, `Counter.add`) | a class; `new` is the constructor |
| `fails { E }` | raises `E`, with `E`'s public fields (or an enum's `kind`) as attributes |
| a trap, such as an index out of range | raises `TrapError` |
| a default, as in `marks: u64 = 1` | the same default |

Each package has its own `BloodError`, the base of all its exceptions.

## Good to know

- **Threads:** the GIL is released while Blood runs, so calls run in parallel. Don't change a buffer in one thread while Blood reads it in another. Calls on the same object take turns.
- **Pythons:** one wheel works on 3.12 and every later version. Free-threaded Python needs its own wheel, built by running that Python.
- **Platforms:** tested on macOS arm64 and Linux arm64. Linux x86-64 should work but is untested. Windows doesn't work.
- **Linux wheels:** build them in a `manylinux_2_34` image, with Clang added. They then run on glibc 2.34 or later, such as Ubuntu 22.04 and Debian 12. In a `manylinux_2_28` image, Blood 0.0.20 can't fetch packages.
- **Traps leak.** Memory in use when a trap happens is never freed ([blood#950](https://github.com/anomalyco/blood/issues/950)), and an object whose method trapped can't be used again. Prefer `fails` for anything a caller can cause.
- **Objects:** a package can hold about 65,000 live objects of its own classes.
- **Not yet:** maps, generic functions, class instances as arguments, callbacks into Python, functions that fail with more than one type, a package with its own C code, and `.Path` dependencies.

## How it works

`uv` calls `blood_python.build_wheel`, which copies the sources to `.blood-python/source` and then:

1. reads the public signatures with `blood map` and `blood show` (`surface.py`, `signature.py`)
2. writes one `@export` function in Blood for each (`shim.py`)
3. builds those into a static library with `blood build`
4. writes the C that turns Python objects into Blood arguments and back (`glue.py`, `runtime.c`)
5. links both into one extension module, and adds the type stubs (`stubs.py`)

## Work on it

```sh
export BLOOD=~/.blood/toolchains/v0.0.20/blood    # when `blood` on PATH is another version
uv sync && uv run pytest
uv run ruff check . && uv run ty check src
cd packages/diff && uv sync && uv run pytest
```

The first build after installing a Blood version takes up to a minute while Blood compiles its standard library. After that, a build takes about a second.

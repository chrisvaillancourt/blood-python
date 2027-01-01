# blood-python

Builds Python packages from [Blood](https://github.com/anomalyco/blood) code. You write plain Blood functions, and Python users install a normal wheel with type hints. They don't need Blood.

It does for Blood what PyO3 and maturin do for Rust. Early days: Blood is pre-alpha, and so is this.

## Example

[`packages/diff`](packages/diff) wraps Blood's `diff` package. It's on PyPI as [`blood-diff`](https://pypi.org/project/blood-diff/), so `pip install blood-diff` is enough to try it:

```python
import blood_diff

patch = blood_diff.unified("one\ntwo\n", "one\n2\n")
blood_diff.apply("one\ntwo\n", patch)  # "one\n2\n"
blood_diff.merge("a\n", "b\n", "c\n", style="diff3")  # Merged(text="<<<<<<< ours…", conflicts=1)
```

## Make a package

You need [Blood](https://github.com/anomalyco/blood) 0.0.30, Clang 16 or later, and [uv](https://docs.astral.sh/uv/). A project has three files:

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
blood-python = { path = "../blood-python" }    # until it's on PyPI; remove it before you publish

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

`uv sync` builds and installs it, and `uv build --wheel` makes the wheel. The `cache-keys` make `uv sync` rebuild after you add or change a Blood file. uv doesn't notice one that you delete, so run `uv sync --reinstall-package shouting` after that. If you use Blood's other file ending, `.🩸`, add a key for it as well.

To use one of Blood's own packages, add it with `blood pkg add NAME` and call it from your functions. `blood pkg lock` pins the versions.

## What Python sees

Every `pub fn` in the package becomes a function, with its `///` comment as the docstring. One in a nested namespace, such as `shouting.quiet.whisper`, becomes plain `whisper`. Anything that has no Python form stops the build, with a list of what to change. Make helpers `priv`.

Blood decides which files belong to the package, and `blood map --outline` lists what it found. It leaves out its test files (`*_tests.blood`, `tests/`), hidden files, and other packages in folders below. It refuses symbolic links, including ones that have nothing to do with Blood, such as those in a folder called `venv`. Put the code in a folder of its own, with `src: "src"` in `package.blood`, to keep everything else out of its way.

| Blood | As an argument | As a result |
|---|---|---|
| integers, `f32`, `f64` | `int` or `float`; one that doesn't fit raises `OverflowError` | `int` or `float` |
| `bool`, `str` | `bool`, `str` | the same |
| `[u8]`, `Vec<u8>`, `std.bytes.Bytes` | any bytes-like object | `bytes` |
| `[f64]`, `Vec<i32>` and other numbers | any sequence of numbers except `bytes` and `bytearray` | `list` |
| `mut [f64]`, `mut [u8]` | a writable buffer of exactly that type, changed in place | |
| `[str]`, `Vec<str>` | a sequence of `str` | `list` |
| a list of anything else, `(A, B)` | not yet | `list`, `tuple` |
| `Option<T>` | `T \| None` | `T \| None` |
| an enum without data | one of its names as a string, such as `"only_left"` | the same, typed as a `Literal` |
| a struct whose fields are all `pub` | not yet | a tuple whose items also have names, like `time.struct_time` |
| a struct with functions of its own (`Counter.new`, `Counter.add`) | only as the object a method is called on | a class. `new` is the constructor, and fields aren't visible |

- **Defaults:** `marks: u64 = 1` is optional in Python too. An `Option` can only default to `.None`.
- **Services:** a function that `needs` a service gets its default layer. That layer has to be `pub`, or in the package's main namespace. If there's no default, provide the service inside the function.
- **Failures:** `fails { E }` raises `E`, with `E`'s public fields as attributes. When `E` is an enum, its `kind` attribute names the variant.
- **Traps:** a check that fails while Blood runs, such as an index out of range, raises `TrapError`.
- Each package has its own `BloodError`, the base of all its exceptions.

## Good to know

- **Threads:** the GIL is released while Blood runs, so calls run in parallel. Calls on the same object take turns.
- **Buffers:** Blood reads bytes, and a one-dimensional buffer without gaps of exactly the right type (`array`, NumPy) for `[f64]`, where Python keeps them. Anything else is copied first. During a call, other threads mustn't change a buffer that Blood reads, or touch one that Blood changes. A buffer that Blood changes can't share memory with another one it uses in place, so `add(a, out=a)` raises `ValueError`.
- **Pythons:** one wheel works on 3.12 and every later version. Free-threaded Python needs its own wheel, built by running that Python.
- **Platforms:** tested on macOS arm64, Linux arm64 and Linux x86-64. Windows and Intel Macs don't work.
- **Linux wheels:** build them in a `manylinux_2_34` image, with Clang added. They then run on glibc 2.34 or later, such as Ubuntu 22.04 and Debian 12. In a `manylinux_2_28` image, Blood 0.0.30 can't fetch packages.
- **CPUs:** a wheel's name can't say which CPU it needs, so Linux builds leave out instructions that older arm64 and x86-64 processors lack. Set `BLOOD_CPU` to build for a newer one, such as `BLOOD_CPU=x86-64-v3`, if you control where the wheel goes.
- **Traps leak.** Memory in use when a trap happens is never freed ([blood#950](https://github.com/anomalyco/blood/issues/950)), and an object whose method trapped can't be used again. Prefer `fails` for anything a caller can cause.
- **Deep recursion crashes.** Blood code that recurses too deeply ends the process instead of raising an error.
- **Objects:** a package can hold about 65,000 objects of its own classes at a time, and can make about 69 billion before the process has to restart. Both limits come from Blood.
- **Forking:** a child process can hang if it was forked while another thread was inside a call. Start processes with `spawn` instead.
- **What's packed:** an sdist holds `pyproject.toml`, the package's Blood files, `package.lock`, and the README and license files that `pyproject.toml` names, which have to be inside the project. Making one needs Blood too, and fails for the same reasons as a wheel. A wheel also carries Blood's own licenses, because Blood's runtime is part of it. Add the licenses of any other packages you use to `license-files`.
- **Not yet:** maps, generic functions, class instances as arguments or inside other values, structs that contain themselves, callbacks into Python, functions that fail with more than one type, a package with its own C code, and `.Path` dependencies or `batches` in `package.blood`.

## How it works

`uv` calls `blood_python.build_wheel`, which copies the Blood files to a temporary folder and then:

1. checks them with `blood check`, and reads the public signatures with `blood map` and `blood show` (`surface.py`, `signature.py`)
2. writes one `@export` function in Blood for each (`shim.py`)
3. builds those into a static library with `blood build`
4. writes the C that turns Python objects into Blood arguments and back (`glue.py`, `runtime.c`)
5. links both into one extension module, and adds the type stubs (`stubs.py`)

## Work on it

```sh
export BLOOD=~/.blood/toolchains/v0.0.30/blood    # when `blood` on PATH is another version
uv sync --all-packages && uv run pytest    # also builds and tests packages/diff
uv run ruff check . && uv run ty check src
```

The first build after installing a Blood version takes up to a minute while Blood compiles its standard library. After that, a build takes about a second.

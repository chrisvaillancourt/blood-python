# blood-python

A PEP 517 build backend that turns a Blood package into a Python wheel. `README.md` covers what it does, how it works and how to run the tests.

- Tests need Blood 0.0.30. Set `BLOOD` when `blood` on PATH is another version.
- `tests/fixture/lib.blood` holds one function for each supported shape. A new shape gets one there and a test in `tests/test_calls.py` first.
- `runtime.c` uses only the stable ABI of Python 3.12. After changing it, run the call tests under AddressSanitizer and on a free-threaded Python too, as `.github/workflows/test.yml` does. `build_in(work, project)` in `build.py` leaves the generated code in `work`.
- To move to another Blood version, change `BLOOD_VERSION` and the checksums in `.github/workflows/test.yml`, run `blood pkg update` in `packages/diff`, and update the version in `README.md` and here.
- To release `blood-diff`, raise its version, push, and run the `Publish blood-diff` workflow with `publish` ticked. Without it, the workflow only rehearses. Publish only when the owner asks for that release. The backend isn't on PyPI: its name is too close to `bloodpython`.
- After changing the backend, run `uv sync --all-packages --reinstall-package blood-diff`. Otherwise its tests use the copy that the old backend built.
- Don't copy Blood's rules for which files it loads or what a name means. Ask `blood check`, `blood map` and `blood show`, and put generated code beside the declaration it stands for.
- Anything without a Python form must raise `Unsupported` and say what to change. Never guess a conversion.
- The table in `README.md` is the contract: change it with the code.

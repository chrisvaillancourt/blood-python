# blood-python

A PEP 517 build backend that turns a Blood package into a Python wheel. `README.md` covers what it does, how it works and how to run the tests.

- Tests need Blood 0.0.20. Set `BLOOD` when `blood` on PATH is another version.
- `tests/fixture/lib.blood` holds one function for each supported shape. A new shape gets one there and a test in `tests/test_calls.py` first.
- `runtime.c` uses only the stable ABI of Python 3.12. After changing it, run the call tests under AddressSanitizer and on a free-threaded Python too. `build_in(work, project)` in `build.py` leaves the generated code in `work`.
- Anything without a Python form must raise `Unsupported` and say what to change. Never guess a conversion.
- The table in `README.md` is the contract: change it with the code.

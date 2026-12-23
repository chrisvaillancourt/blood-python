"""What a Python caller sees, for every supported type."""

import array
import gc
import inspect
import sys
import threading
import time

import pytest


def test_integers_round_trip_at_their_limits(fx):
    assert fx.add_i64(-(2**63), 1) == -(2**63) + 1
    assert fx.echo_u64(2**64 - 1) == 2**64 - 1
    assert [fx.echo_i8(-128), fx.echo_i8(127), fx.echo_u8(255)] == [-128, 127, 255]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("echo_u8", 256),
        ("echo_u8", -1),
        ("echo_i8", 128),
        ("echo_i8", -129),
        ("echo_u64", 2**64),
        ("echo_u64", -1),
        ("add_i64", 2**63),
    ],
)
def test_out_of_range_integers_are_refused(fx, name, value):
    args = (value, 0) if name == "add_i64" else (value,)
    with pytest.raises(OverflowError):
        getattr(fx, name)(*args)


def test_floats_and_bools(fx):
    assert fx.echo_f64(0.1) == 0.1
    assert fx.echo_f64(3) == 3.0
    assert fx.echo_f32(0.5) == 0.5
    assert fx.invert(True) is False
    assert fx.nothing() is None


def test_wrong_types_are_refused(fx):
    with pytest.raises(TypeError, match="x"):
        fx.echo_u64("3")
    with pytest.raises(TypeError, match="x"):
        fx.echo_u64(1.5)
    with pytest.raises(TypeError, match="x"):
        fx.invert(1)
    with pytest.raises(TypeError, match="text"):
        fx.repeat(b"bytes")
    with pytest.raises(TypeError, match="data"):
        fx.reverse_bytes("text")


def test_defaults_and_keywords(fx):
    assert fx.repeat("ab") == "ab-ab"
    assert fx.repeat("ab", 3) == "ab-ab-ab"
    assert fx.repeat("ab", sep="+") == "ab+ab"
    assert fx.repeat(times=1, text="ab") == "ab"


def test_bad_argument_lists(fx):
    with pytest.raises(TypeError, match=r"missing.*text"):
        fx.repeat()
    with pytest.raises(TypeError, match="at most 3"):
        fx.repeat("a", 1, "b", 4)
    with pytest.raises(TypeError, match=r"unexpected.*nope"):
        fx.repeat("a", nope=1)
    with pytest.raises(TypeError, match=r"multiple values.*text"):
        fx.repeat("a", text="b")


def test_text_is_unicode(fx):
    assert fx.repeat("héé🩸\0x", 2, "") == "héé🩸\0xhéé🩸\0x"
    with pytest.raises(UnicodeEncodeError):
        fx.repeat("\ud800")


def test_bytes_and_buffers(fx):
    assert fx.reverse_bytes(b"") == b""
    assert fx.reverse_bytes(b"abc") == b"cba"
    assert fx.reverse_bytes(bytearray(b"abc")) == b"cba"
    assert fx.reverse_bytes(memoryview(b"abc")) == b"cba"


def test_number_slices(fx):
    assert fx.sum_f64(array.array("d", [1.5, 2.5])) == 4.0
    assert fx.sum_f64([1, 2.5]) == 3.5
    assert fx.sum_f64([]) == 0.0
    assert fx.sum_f64(array.array("d")) == 0.0
    assert fx.sum_i32(array.array("i", [-1, 5])) == 4
    assert fx.sum_i32((1, 2, 3)) == 6
    with pytest.raises(TypeError, match="xs"):
        fx.sum_f64(array.array("f", [1.0]))
    with pytest.raises(TypeError, match="xs"):
        fx.sum_f64(memoryview(array.array("d", [1.0, 2.0, 3.0]))[::2])
    square = memoryview(bytes(32)).cast("d", shape=[2, 2])
    with pytest.raises(TypeError, match="one dimension, not 2"):
        fx.sum_f64(square)
    with pytest.raises(TypeError, match="xs"):
        fx.sum_f64(["a"])
    with pytest.raises(OverflowError):
        fx.sum_i32([2**31])


def test_mutable_slices_write_through(fx):
    xs = array.array("d", [1.0, 2.0])
    assert fx.double_in_place(xs) is None
    assert list(xs) == [2.0, 4.0]
    with pytest.raises((TypeError, BufferError)):
        fx.double_in_place(memoryview(bytes(16)).cast("d"))
    with pytest.raises(TypeError):
        fx.double_in_place([1.0])


def test_text_lists(fx):
    assert fx.split_words("a bb  c") == ["a", "bb", "", "c"]
    assert fx.join_words(["a", "", "ü"]) == "a  ü"
    assert fx.join_words(("a", "b"), sep="") == "ab"
    assert fx.join_words([]) == ""
    with pytest.raises(TypeError, match="words"):
        fx.join_words("ab")
    with pytest.raises(TypeError, match="words"):
        fx.join_words(["a", 1])
    assert fx.squares(4) == [0, 1, 4, 9]


def test_options_and_tuples(fx):
    assert fx.first_word("") is None
    assert fx.first_word("a b") == "a"
    assert fx.or_seven(None) == 7
    assert fx.or_seven(0) == 0
    assert fx.greet() == "hi you"
    assert fx.greet(None) == "hi you"
    assert fx.greet("Ada") == "hi Ada"
    assert fx.div_rem(17, 5) == (3, 2)


def test_records(fx):
    first, second = fx.runs(2)
    assert (first.kind, first.start, first.note) == ("same", 0, "first")
    assert tuple(second) == ("only_right", 10, None)
    assert isinstance(first, fx.Run)
    assert "start=0" in repr(first)


def test_enums_are_strings(fx):
    assert fx.kind_name("same") == "same!"
    assert fx.kind_name() == "left!"
    with pytest.raises(ValueError, match=r"same.*only_left.*only_right"):
        fx.kind_name("nope")


def test_failures_are_exceptions(fx):
    with pytest.raises(fx.RepeatError, match="Empty") as empty:
        fx.repeat("")
    assert isinstance(empty.value, fx.BloodError)
    with pytest.raises(fx.RepeatError, match="1001"):
        fx.repeat("a", 1001)
    with pytest.raises(fx.ParseError) as bad:
        fx.parse_even("3")
    assert (bad.value.line, bad.value.message) == (7, "not even: 3")
    assert str(bad.value) == "not even: 3"


def test_traps_are_exceptions_and_the_module_keeps_working(fx):
    with pytest.raises(fx.TrapError, match="division_by_zero") as trap:
        fx.div_rem(1, 0)
    assert isinstance(trap.value, fx.BloodError)
    assert fx.div_rem(4, 2) == (2, 0)
    with pytest.raises(fx.TrapError, match="overflow"):
        fx.add_i64(2**63 - 1, 1)
    assert fx.add_i64(1, 1) == 2


def test_classes(fx):
    counter = fx.Counter(5)
    assert counter.add("a") == 1
    assert counter.add(word="a") == 2
    assert counter.add("b") == 1
    assert counter.total() == 8
    assert sorted(counter.words()) == ["a", "b"]
    assert fx.Counter(start=1).total() == 1
    assert fx.Counter().total() == 0
    with pytest.raises(fx.RepeatError):
        counter.checked(1)
    assert counter.checked(8) == 8
    with pytest.raises(TypeError):
        fx.Counter("x")


def test_an_object_that_trapped_says_so(fx):
    counter = fx.Counter()
    with pytest.raises(fx.TrapError):
        counter.explode(0)
    with pytest.raises(fx.BloodError, match="Counter"):
        counter.total()


def test_objects_are_freed(fx):
    for _ in range(3):
        alive = [fx.Counter() for _ in range(40_000)]
        assert alive[-1].total() == 0
        del alive
        gc.collect()


def test_one_object_shared_by_threads(fx):
    counter = fx.Counter()
    errors = []

    def work():
        try:
            for _ in range(2000):
                counter.add("w")
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert counter.total() == 16_000


def test_other_threads_run_during_a_call(fx):
    rounds = 60_000_000
    started = time.perf_counter()
    fx.spin(rounds)
    alone = time.perf_counter() - started
    threads = [threading.Thread(target=fx.spin, args=(rounds,)) for _ in range(4)]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert time.perf_counter() - started < 2.5 * alone


def test_documentation_and_signatures(fx):
    assert fx.repeat.__doc__.startswith("Repeats `text`.")
    assert "nothing to repeat" in fx.repeat.__doc__
    assert "Counts words." in fx.Counter.__doc__
    assert list(inspect.signature(fx.repeat).parameters) == ["text", "times", "sep"]
    assert not hasattr(fx, "hidden")


def test_references_balance(fx):
    text = "some text that is not interned " + str(time.time())
    data = bytearray(b"abc")
    words = [text, text]
    before = (sys.getrefcount(text), sys.getrefcount(data), sys.getrefcount(words))
    for _ in range(100):
        fx.repeat(text)
        fx.repeat(text=text, sep=text)
        fx.reverse_bytes(data)
        fx.join_words(words)
        with pytest.raises(TypeError):
            fx.repeat(text, "x")
        with pytest.raises(TypeError):
            fx.join_words([*words, 1])
    assert before == (sys.getrefcount(text), sys.getrefcount(data), sys.getrefcount(words))
    data.append(1)  # a buffer left exported would refuse this


def test_nested_results(fx):
    assert fx.shapes(0) is None
    first, second = fx.shapes(2)
    assert first == ("s0", [(-1, 0.5)], None, [(0, "tag")], b"\x01\x02")
    assert second.center.x == 2
    assert isinstance(second.points[0], fx.Point)
    assert fx.table(2) == [[0, 1], [1, 2]]


def test_arguments_that_move(fx):
    xs = array.array("d", [3.0, 1.0, 2.0])
    assert fx.sorted_copy(xs) == [1.0, 2.0, 3.0]
    assert list(xs) == [3.0, 1.0, 2.0]
    assert fx.longest(["a", "ccc", "bb"]) == "ccc"
    assert fx.glue("x", ["a", "b"], 3) == "xab3"
    assert fx.glue("x", None) == "x?9"
    with pytest.raises(TypeError, match=r"missing.*tail"):
        fx.glue("x")


def test_services(fx, tmp_path):
    file = tmp_path / "f"
    file.write_bytes(b"12345")
    assert fx.file_size(str(file)) == 5
    with pytest.raises(fx.ReadError) as error:
        fx.file_size(str(tmp_path / "missing"))
    assert error.value.kind == "failed"
    assert fx.parallel_squares(5000) == [i * i for i in range(5000)]


def test_other_ways_to_get_an_object(fx):
    counter = fx.Counter.of_words(["a", "b"])
    assert isinstance(counter, fx.Counter)
    assert counter.total() == 2
    assert fx.counter_or_fail(3).total() == 3
    with pytest.raises(fx.RepeatError):
        fx.counter_or_fail(0)
    assert fx.token(9).id() == 9
    with pytest.raises(TypeError, match="cannot create"):
        fx.Token()


def test_the_error_kind_is_a_string(fx):
    with pytest.raises(fx.RepeatError) as error:
        fx.repeat("a", 1001)
    assert error.value.kind == "too_many"

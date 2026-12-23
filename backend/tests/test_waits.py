"""The tests' own waiting helper."""

import threading

import pytest

from backend.tests.waits import PATIENCE, wait_for


def test_the_first_true_value_is_returned_even_with_no_time_left():
    answers = iter([0, "", "there"])
    assert wait_for(lambda: next(answers)) == "there"
    assert wait_for(lambda: 7, timeout=0) == 7


def test_a_wait_that_fails_says_where_the_other_thread_stands():
    release = threading.Event()

    def stuck_in_here() -> None:
        release.wait(PATIENCE)

    thread = threading.Thread(target=stuck_in_here, name="the-stuck-one", daemon=True)
    thread.start()
    try:
        with pytest.raises(AssertionError, match="not reached in 0.05 s") as failure:
            wait_for(lambda: False, timeout=0.05)
        assert "--- the-stuck-one" in str(failure.value) and "in stuck_in_here" in str(failure.value)
    finally:
        release.set()
        thread.join(PATIENCE)

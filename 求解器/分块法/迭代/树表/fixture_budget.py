"""给一次性外部试箱的几何枚举设墙钟限额。到时按验图未知处理。"""

from functools import wraps
import signal
import time


def bounded(function, seconds):
    @wraps(function)
    def call(*args, **kwargs):
        from common import FixtureFailure

        def expired(signum, frame):
            raise FixtureFailure("外部试箱几何枚举达到墙钟限额")

        previous = signal.getsignal(signal.SIGALRM)
        remaining, repeat = signal.getitimer(signal.ITIMER_REAL)
        start = time.monotonic()
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(
            signal.ITIMER_REAL, min(seconds, remaining) if remaining > 0 else seconds
        )
        try:
            return function(*args, **kwargs)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            if remaining > 0:
                signal.setitimer(
                    signal.ITIMER_REAL,
                    max(0.001, remaining - time.monotonic() + start),
                    repeat,
                )

    return call


def install(seconds=2):
    import assemble, fixture_retry, leaf

    if getattr(fixture_retry.mixed_fixture, "tree_budget", False):
        return
    mix = bounded(fixture_retry.mixed_fixture, seconds)
    mix.tree_budget = True
    fixture_retry.mixed_fixture = leaf.mixed_fixture = assemble.mixed_fixture = mix
    original = assemble.pole_fixture

    def fallback(*args, **kwargs):
        return bounded(original(*args, **kwargs), seconds)

    assemble.pole_fixture = fallback

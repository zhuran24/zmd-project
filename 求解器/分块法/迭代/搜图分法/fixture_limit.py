"""限制仓库外试箱布置的回溯时间，保留 CP 候选并沿用原验收器的失败类型。"""

from functools import wraps
import signal

from common import FixtureFailure
import leaf
import assemble


def bounded(fn):
    @wraps(fn)
    def timed(*args, **kwargs):
        if signal.getitimer(signal.ITIMER_REAL)[0]:
            return fn(*args, **kwargs)

        def expired(signum, frame):
            raise FixtureFailure("外侧试箱布置到 8 秒，物理候选未获封口见证")

        prior = signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, 8)
        try:
            return fn(*args, **kwargs)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, prior)

    return timed


def install():
    leaf.mixed_fixture = bounded(leaf.mixed_fixture)
    assemble.mixed_fixture = bounded(assemble.mixed_fixture)
    original = assemble.pole_fixture

    def pole_fixture(*args, **kwargs):
        return bounded(original(*args, **kwargs))

    assemble.pole_fixture = pole_fixture

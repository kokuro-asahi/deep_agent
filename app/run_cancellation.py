"""Cooperative cancellation shared with model/tool executor threads."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event


_signal = ContextVar("run_cancellation", default=None)


def check_cancelled():
    signal = _signal.get()
    if signal is not None and signal.is_set():
        # BaseException bypasses tool-error conversion and model retries.
        raise asyncio.CancelledError("用户已停止本轮执行")


def signal_cancellation():
    signal = _signal.get()
    if signal is not None:
        signal.set()


@contextmanager
def cancellation_scope(signal=None):
    signal = signal if signal is not None else Event()
    token = _signal.set(signal)
    try:
        yield signal
    finally:
        _signal.reset(token)

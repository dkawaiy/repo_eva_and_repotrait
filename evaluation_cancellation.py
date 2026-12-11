"""Cancellation state for tasks submitted by the evaluation platform."""

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from secrets import compare_digest
from threading import Event, Lock, Thread
from time import monotonic


class EvaluationStopped(BaseException):
    """Unwind task stages without treating a requested stop as an evaluation failure."""


class EvaluationGroup:
    def __init__(self):
        self.stop_requested = Event()
        self.running = 0
        self.interrupts = set()
        self.expires_at = 0


_lock = Lock()
_groups = {}
_current = ContextVar("current_evaluation_group", default=None)
_STOP_RETENTION_SECONDS = 3600
_TASK_ID = {
    "measure": re.compile(r"01:\d+:(\d+):\d+:\d+:\d+:\d+"),
    "profiling": re.compile(r"01:\d+:(\d+)"),
}


def valid_stop_token(token):
    try:
        secret = Path(os.getenv("EVALUATION_STOP_TOKEN_FILE", "/run/secrets/smes-evaluation-stop"))
        expected = secret.read_bytes().strip()
    except OSError:
        return False
    return bool(expected and token and compare_digest(expected, token.encode("utf-8")))


def _prune_stopped_groups():
    now = monotonic()
    for key, group in list(_groups.items()):
        if not group.running and group.expires_at and group.expires_at <= now:
            del _groups[key]


def stop_evaluation(kind, record_id):
    with _lock:
        _prune_stopped_groups()
        group = _groups.setdefault((kind, record_id), EvaluationGroup())
        first_stop = not group.stop_requested.is_set()
        group.stop_requested.set()
        group.expires_at = monotonic() + _STOP_RETENTION_SECONDS
        interrupts = tuple(group.interrupts) if first_stop else ()
        stopped = not group.running

    for interrupt in interrupts:
        Thread(target=_interrupt, args=(interrupt,), daemon=True).start()
    return stopped


def _interrupt(interrupt):
    try:
        interrupt()
    except Exception:
        # The request may have closed already. Its own context performs cleanup.
        pass


def run_evaluation(kind, request_id, evaluate, request):
    match = _TASK_ID[kind].fullmatch(str(request_id))
    if not match:
        return evaluate(request)
    key = (kind, int(match.group(1)))
    with _lock:
        _prune_stopped_groups()
        group = _groups.setdefault(key, EvaluationGroup())
        if group.stop_requested.is_set():
            return
        group.running += 1
    current = _current.set(group)
    try:
        check_evaluation_stop()
        evaluate(request)
    except EvaluationStopped:
        pass
    finally:
        _current.reset(current)
        with _lock:
            group.running -= 1
            if not group.running and not group.stop_requested.is_set():
                del _groups[key]


def has_evaluation_context():
    return _current.get() is not None


@contextmanager
def cancellable_semaphore(semaphore):
    if not has_evaluation_context():
        with semaphore:
            yield
        return
    while not semaphore.acquire(timeout=0.1):
        check_evaluation_stop()
    try:
        check_evaluation_stop()
        yield
    finally:
        semaphore.release()


def check_evaluation_stop():
    group = _current.get()
    if group is not None and group.stop_requested.is_set():
        raise EvaluationStopped()


@contextmanager
def interruptible_request(close):
    group = _current.get()
    if group is None:
        yield
        return
    with _lock:
        check_evaluation_stop()
        group.interrupts.add(close)
    try:
        yield
    finally:
        with _lock:
            group.interrupts.discard(close)
        check_evaluation_stop()

def cancellable_model_call(call):
    @wraps(call)
    def wrapped(client, *args, **kwargs):
        with interruptible_request(client._llm.close):
            return call(client, *args, **kwargs)
    return wrapped

"""Runs one call in a thread of its own, for as long as the caller will wait."""

import threading
import time

# Waiting in short steps keeps Ctrl+C working on Windows, where one long wait
# can't be interrupted.
WAIT_STEP_SECONDS = 0.25
_thread = threading.local()


def stop_when(asked):
    """Give the present thread its own Ctrl+C: once ``asked()`` is true, its runs that may be
    stopped end with KeyboardInterrupt."""
    _thread.asked = asked


def _stop_if_asked():
    asked = getattr(_thread, "asked", None)
    if asked is not None and asked():
        raise KeyboardInterrupt


class LimitedRun:
    """One agent or tool call in its own thread, which the caller may stop waiting for."""

    def __init__(self, work, on_late):
        self._work, self._on_late = work, on_late
        self._lock = threading.Lock()
        self._done, self._settled = threading.Event(), threading.Event()
        self._result = self._error = None
        self.abandoned = False
        # A daemon thread, so an agent that never returns can't keep NOVA open.
        self._thread = threading.Thread(target=self._main, daemon=True)

    def _main(self):
        try:
            self._result = self._work()
        except BaseException as exc:  # handed to the caller, see run()
            self._error = exc
        with self._lock:
            self._done.set()
            abandoned = self.abandoned
        if abandoned:
            self._settled.wait()  # the late record follows the timeout's own
            self._on_late(self._result)

    def run(self, seconds, may_stop=False):
        """Return the result, or None if time ran out and the run was abandoned.

        may_stop: ``stop_when`` applies. Leave it out for anything that acts, because
        nobody would hear how an action ended."""
        if may_stop:
            _stop_if_asked()  # before anything has begun
        deadline = time.monotonic() + seconds
        try:
            try:
                self._thread.start()
            except RuntimeError:  # the system has no room for another thread
                self._done.set()  # so nothing is running
                raise
            while True:
                if may_stop:
                    _stop_if_asked()
                left = deadline - time.monotonic()
                if left <= 0 or self._done.wait(min(left, WAIT_STEP_SECONDS)):
                    break
        except BaseException:  # Ctrl+C, even during start(): the agent is running
            self.abandon()
            raise
        if self.abandon():
            return None
        if self._error is not None:
            raise self._error
        return self._result

    def abandon(self):
        """Stop waiting, unless the agent has already ended."""
        with self._lock:
            self.abandoned = not self._done.is_set()
            return self.abandoned

    def settle(self):
        self._settled.set()

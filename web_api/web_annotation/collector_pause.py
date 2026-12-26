"""The process-wide pause of the automatic garbage collection."""
import gc
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock


class CollectorPause:
    """Keep automatic garbage collection off while a holder is active.

    The state of the collector belongs to the process, so the holders of
    all threads share one instance, ``COLLECTOR_PAUSE``. The first holder
    turns automatic collection off. The last one freezes the objects in
    memory and restores the state that the first one found. A holder that
    raises ends in the same way. An explicit ``gc.collect()`` still runs
    during the pause.

    Only reference counts free a frozen object: later collections skip it.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._holders = 0
        self._was_enabled = False

    @contextmanager
    def hold(self) -> Iterator[None]:
        """Keep automatic collection off during the body."""
        with self._lock:
            if self._holders == 0:
                self._was_enabled = gc.isenabled()
                gc.disable()
            self._holders += 1
        try:
            yield
        finally:
            with self._lock:
                self._holders -= 1
                if self._holders == 0:
                    # Freeze first: a collection that starts before the
                    # freeze visits every new object.
                    gc.freeze()
                    if self._was_enabled:
                        gc.enable()


COLLECTOR_PAUSE = CollectorPause()

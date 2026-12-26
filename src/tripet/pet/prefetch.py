"""One speculative frame per visible sprite. Never queue behind slow I/O."""

from PySide6.QtCore import QThreadPool

_pool = None


def decoder_pool():
    global _pool
    if _pool is None:
        _pool = QThreadPool()
        _pool.setMaxThreadCount(2)
        _pool.setExpiryTimeout(10000)
    return _pool


def finish_decoding():
    if _pool is not None:
        _pool.waitForDone()


class Pending:
    """Worker owns immutable input. Only publish a fully decoded image."""

    result = None

    def __init__(self, key, fn, *args):
        self.key = key

        def decode():
            try:
                self.result = fn(*args)
            except (OSError, ValueError, RuntimeError):
                # Playback retries synchronously with normal error reporting.
                pass

        decoder_pool().tryStart(decode)

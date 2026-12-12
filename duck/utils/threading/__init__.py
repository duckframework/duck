"""
Threading utilities and helpers.
"""

import os
import asyncio
import platform
import threading

from concurrent.futures import CancelledError, InvalidStateError
from typing import Any, Callable, List, Optional

try:
    from  duck.logging import logger
except Exception:
    from duck.logging import console as logger


def get_max_workers() -> int:
    """
    Calculate a safe max_workers value for a ThreadPoolExecutor.

    The value is based on CPU count, available memory, stack size and the
    number of threads already running on the system. Works on Linux, Windows
    and macOS without root privileges.

    Returns:
        int: Suggested max_workers value (min 8, max 2000).
    """
    import psutil

    max_threads = 2000

    # System info.
    cpu_count = os.cpu_count() or 1

    try:
        available_memory = psutil.virtual_memory().available
    except Exception:
        available_memory = 2 * 1024**3  # Fallback to 2 GB available.

    all_threads = 0
    try:
        for process in psutil.process_iter():
            try:
                all_threads += process.num_threads()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                # Skip processes that vanished or are not accessible.
                continue
    except Exception:
        all_threads = 500  # Fallback if counting fails.

    # Estimate stack size.
    default_stack_size = 8 * 1024 * 1024

    try:
        if platform.system() == "Windows":
            stack_size = 1 * 1024 * 1024
        else:
            import resource

            stack_size = resource.getrlimit(resource.RLIMIT_STACK)[0]

            if stack_size <= 0 or stack_size > 1024**3:
                # Unlimited or unreasonable value.
                stack_size = default_stack_size
    except Exception:
        stack_size = default_stack_size

    # Limits.
    cpu_limit = cpu_count * 4
    mem_limit = int(available_memory * 0.75 / stack_size)
    thread_limit = max(0, max_threads - all_threads)

    # Final decision.
    max_workers = min(cpu_limit, mem_limit, thread_limit, max_threads)
    return max(8, max_workers)


def async_to_sync_future(async_future: asyncio.Future) -> "SyncFuture":
    """
    Convert an asyncio future to a SyncFuture.

    The outcome of the asyncio future (result, exception or cancellation) is
    transferred to the returned SyncFuture once it completes.

    Args:
        async_future (asyncio.Future): The asyncio future to wrap.

    Returns:
        SyncFuture: A future that can be waited on from synchronous code.
    """
    sync_future = SyncFuture()

    def transfer_result(fut: asyncio.Future) -> None:
        """
        Copy the outcome of the asyncio future to the sync future.

        Args:
            fut (asyncio.Future): The completed asyncio future.
        """
        if fut.cancelled():
            sync_future.set_exception(CancelledError())
            return

        error = fut.exception()
        if error is not None:
            sync_future.set_exception(error)
        else:
            sync_future.set_result(fut.result())

    async_future.add_done_callback(transfer_result)
    return sync_future


class SyncFuture:
    """
    A thread-safe future that blocks until a result or exception is set.

    This class mimics a subset of asyncio.Future for use in synchronous
    (threaded) code. It allows one thread to wait for a value or error that
    will be provided by another thread.

    Attributes:
        name (str): Optional name used for debugging.
    """

    def __init__(self, name: Optional[str] = None):
        """
        Initialize the SyncFuture with no result or exception.

        Args:
            name (Optional[str]): Optional name for debugging. Defaults to repr.
        """
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.result_value: Any = None
        self.error: Optional[BaseException] = None
        self.callbacks: List[Callable[["SyncFuture"], None]] = []
        self.name = name if name is not None else repr(self)

    def done(self) -> bool:
        """
        Check whether the future has completed.

        Returns:
            bool: True if a result or exception has been set.
        """
        return self.event.is_set()

    def exception(self) -> Optional[BaseException]:
        """
        Get the exception set on the future.

        Returns:
            Optional[BaseException]: The exception, or None if not set.
        """
        return self.error

    def set_result(self, value: Any) -> None:
        """
        Set the result of the future and unblock any waiting threads.

        Args:
            value (Any): The result to return from `result()`.

        Raises:
            InvalidStateError: If the future is already done.
        """
        self.finish(value, None)

    def set_exception(self, exception: BaseException) -> None:
        """
        Set an exception on the future and unblock any waiting threads.

        Args:
            exception (BaseException): The exception to raise from `result()`.

        Raises:
            InvalidStateError: If the future is already done.
        """
        self.finish(None, exception)

    def finish(self, value: Any, exception: Optional[BaseException]) -> None:
        """
        Complete the future and run the registered callbacks.

        Callback failures are logged and never alter the future's outcome.

        Args:
            value (Any): The result value.
            exception (Optional[BaseException]): The exception, if any.

        Raises:
            InvalidStateError: If the future is already done.
        """
        with self.lock:
            if self.event.is_set():
                raise InvalidStateError(f"{self.name} is already done.")

            # Set the result or exception
            self.result_value = value
            self.error = exception

            # Set event
            self.event.set()

            # Resolve callbacks
            callbacks, self.callbacks = self.callbacks, []

        for callback in callbacks:
            self.run_callback(callback)

    def run_callback(self, callback: Callable[["SyncFuture"], None]) -> None:
        """
        Run a single done callback, logging any exception it raises.

        Args:
            callback (Callable[[SyncFuture], None]): The callback to run.
        """
        try:
            callback(self)
        except Exception:
            logger.log("Exception in done callback of %s" % self.name, level=logger.WARNING)

    def result(self, timeout: Optional[float] = None) -> Any:
        """
        Block until a result or exception is set, then return or raise it.

        Args:
            timeout (Optional[float]): Maximum seconds to wait. Waits forever
                if None.

        Returns:
            Any: The result value previously set by `set_result()`.

        Raises:
            TimeoutError: If the future is not done within `timeout`.
            BaseException: The exception set by `set_exception()`, if any.
        """
        if not self.event.wait(timeout):
            raise TimeoutError(f"Timed out waiting for {self.name}.")

        if self.error is not None:
            raise self.error

        return self.result_value

    def add_done_callback(self, callback: Callable[["SyncFuture"], None]) -> None:
        """
        Register a callback to run when the future is done.

        If the future is already done, the callback runs immediately.

        Args:
            callback (Callable[[SyncFuture], None]): A callable that takes the
                future as its only argument.
        """
        with self.lock:
            if not self.event.is_set():
                self.callbacks.append(callback)
                return

        # Run the callback immediately.
        self.run_callback(callback)

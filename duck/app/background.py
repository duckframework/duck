"""
Background manager startup for Duck applications.

This module provides helpers for starting the default background managers that
run application tasks, namely `ThreadPoolManager` and `AsyncioLoopManager`
instances. They cover request handling, HTML component tasks, and automations,
and work in both WSGI and ASGI environments.

Example:
    from duck.app.background import start_background_managers

    start_background_managers(
        start_request_handling_threadpool_manager=True,
        start_request_handling_eventloop_manager=True,
    )

Note:
    These are threads and event loops inside a single process, not worker
    processes. The request handling threadpool only runs in WSGI mode, while
    event loop managers can run in either environment.

"""

from duck.settings import SETTINGS
from duck.exceptions.all import ApplicationError
from duck.utils.asyncio.eventloop import get_or_create_loop_manager
from duck.utils.threading.threadpool import get_or_create_thread_manager


def start_task_managers(
    start_request_handling_threadpool_manager: bool,
    start_request_handling_eventloop_manager: bool,
    start_component_threadpool_manager: bool = False,
    start_automations_eventloop_manager: bool = False,
    start_bg_eventloop_if_wsgi: bool = True,
    recreate_managers: bool = False,
) -> None:
    """
    Starts or restarts the background managers that run application tasks.
    
    Managers are the default `ThreadPoolManager` and `AsyncioLoopManager` instances
    used for request handling, component tasks, and automations. They are fetched or
    created on demand, then started with their task type restrictions.

    Args:
        start_request_handling_threadpool_manager (bool):
            Whether to start the request handling threadpool. Only valid in a WSGI environment.

        start_request_handling_eventloop_manager (bool):
            Whether to start the request handling asyncio event loop. Valid in both WSGI and ASGI.

        start_component_threadpool_manager (bool):
            Whether to start the threadpool used for component rendering and assistance. Defaults to False.

        start_automations_eventloop_manager (bool):
            Whether to start a dedicated event loop for automations. Defaults to False.

        start_bg_eventloop_if_wsgi (bool):
            Whether a background event loop is allowed in a WSGI environment. Defaults to True.

        recreate_managers (bool):
            Whether to recreate managers for the current thread and its descendants. Does not affect the automations event
            loop manager. Defaults to False.

    Raises:
        ApplicationError: If the request handling threadpool is requested in an
            ASGI environment, or if the request handling event loop is requested
            in WSGI while `start_bg_eventloop_if_wsgi` is False.

    Note:
        Useful when spawning new worker processes or threads. To get fresh
        managers beforehand, call `get_or_create_loop_manager` or `get_or_create_thread_manager`.
    """
    from duck.utils.threading import get_max_workers

    asynchronous = SETTINGS["ASYNC_HANDLING"]
    max_threadpool_workers = get_max_workers()

    if asynchronous and start_request_handling_threadpool_manager:
        raise ApplicationError(
            "Argument 'start_request_handling_threadpool_manager' can only be True in a WSGI environment."
        )

    if not asynchronous and start_request_handling_eventloop_manager and not start_bg_eventloop_if_wsgi:
        raise ApplicationError(
            "Argument 'start_request_handling_eventloop_manager' can only be True in WSGI if 'start_bg_eventloop_if_wsgi' is True."
        )

    # This block is not affected by recreate_managers.
    if start_automations_eventloop_manager:
        loop_manager = get_or_create_loop_manager(id="automations-eventloop-manager")

        # Start the automations event loop manager but without task type restriction
        loop_manager.start()

    # Start the component threadpool manager.
    if start_component_threadpool_manager:
        component_threadpool_manager = get_or_create_thread_manager(id="component-threadpool-manager", force_create=recreate_managers)

        # Start the component threadpool manager
        component_threadpool_manager.start(
            daemon=True,
            task_type="component-task", # Restrict to `component-task` only.
            max_workers=int(max_threadpool_workers / 2),
            thread_name_prefix="component-task",
        )

    # Start the request handling threadpool manager (WSGI only).
    if not asynchronous and start_request_handling_threadpool_manager:
        request_handling_threadpool_manager = get_or_create_thread_manager(id="request-handling-threadpool-manager", force_create=recreate_managers)
        
        # Start the request handling threadpool manage
        request_handling_threadpool_manager.start(
            daemon=True,
            task_type="request-handling-task", # Restrict to `request-handling-task` only.
            max_workers=max_threadpool_workers,
            thread_name_prefix="request-handling-task",
        )

    # Start the request handling event loop manager (WSGI or ASGI).
    if start_request_handling_eventloop_manager:
        request_handling_loop_manager = get_or_create_loop_manager(id="request-handling-eventloop-manager",force_create=recreate_managers)

        # Start the request handling event loop manager
        request_handling_loop_manager.start(task_type="request-handling-task",) # Restrict to `request-handling-task` only.

import setproctitle
import multiprocessing

from typing import Optional

from duck.logging import logger
from duck.settings import SETTINGS
from duck.settings.loaded import SettingsLoaded
from duck.app.background import start_task_managers


def _start_https_redirect_app(
    in_new_process: bool,
    process_name: Optional[str],
    server_url: Optional[str],
    addr: str,
    port: int,
    domain: Optional[str],
    uses_ipv6: bool,
    logs: bool,
    workers: Optional[int],
    force_worker_processes: bool,
):
    """
    Run the HTTPS redirect application directly.

    Args:
        in_new_process (bool): Whether to start the redirect app in a new process.
        process_name (Optional[str]): Name of the process.
        server_url (Optional[str]): Public-facing absolute server URL.
        addr (str): Address or hostname to bind the server to.
        port (int): Port to bind the server to.
        domain (Optional[str]): Public-facing domain name for the application.
        uses_ipv6 (bool): Whether to use IPv6 networking.
        logs (bool): Whether to enable console logs for the HTTPS redirect server.
        workers (Optional[int]): Number of workers to use for the HTTPS redirect server.
        force_worker_processes (bool): Whether to use worker processes instead of threads for the HTTPS redirect server.
    """
    from duck.setup import setup
    from duck.app.microapp import HttpsRedirectMicroApp

    app = HttpsRedirectMicroApp(
        server_url=server_url,
        addr=addr,
        port=port,
        domain=domain,
        uses_ipv6=uses_ipv6,
        enable_https=False,
        no_logs=not logs,
        workers=workers,
        force_worker_processes=force_worker_processes,
    )

    if in_new_process:
        # Set process name.
        setproctitle.setproctitle(process_name or "duck-https-redirect-server")

        # Setup Duck environment in the new process.
        setup(register_routes_failsafe=True)
        
    # Start the microapp
    app.run(run_forever=True) # type: ignore # This is blocking; run_forever=True is blocking.


def start_https_redirect_app(
    in_new_process: bool = True,
    process_name: Optional[str] = "duck-https-redirect-server",
    server_url: Optional[str] = None,
    addr: str = "localhost",
    port: int = 8080,
    domain: Optional[str] = None,
    uses_ipv6: bool = False,
    logs: bool = False,
    workers: Optional[int] = None,
    force_worker_processes: bool = False,
) -> Optional[multiprocessing.Process]:
    """
    Starts app for redirecting non encrypted traffic to main app using https.

    Args:
        in_new_process (bool): Whether to start the redirect app in a new process. Defaults to True.
        process_name (Optional[str]): Name of the process. Defaults to "duck-https-redirect-server".
        server_url (Optional[str]): Public-facing absolute server URL. Defaults to None.
        addr (str): Address or hostname to bind the server to. Defaults to "localhost".
        port (int): Port to bind the server to. Defaults to 8080.
        domain (Optional[str]): Public-facing domain name for the application. Defaults to None.
        uses_ipv6 (bool): Whether to use IPv6 networking. Defaults to False.
        logs (bool): Whether to enable console logs for the HTTPS redirect server. Defaults to False.
        workers (Optional[int]): Number of workers to use for the HTTPS redirect server. Defaults to None.
        force_worker_processes (bool): Whether to use worker processes instead of threads for the HTTPS redirect server. Defaults to False.
        
    Returns:
        Optional[multiprocessing.Process]: The process object for the HTTPS redirect server, or None if it's not running in a new process.
    """

    if in_new_process:
        # Start the HTTPS redirect microapp in a new process.
        process = multiprocessing.Process(
            target=_start_https_redirect_app,
            kwargs={
                "in_new_process": in_new_process,
                "process_name": process_name,
                "server_url": server_url,
                "addr": addr,
                "port": port,
                "domain": domain,
                "uses_ipv6": uses_ipv6,
                "logs": logs,
                "workers": workers,
                "force_worker_processes": force_worker_processes,
            },
            name=process_name or "duck-https-redirect-server",
        )

        # Start the process
        process.start()

        # Return the process object for further management (e.g., checking if it's alive, terminating it, etc.).
        return process
    
    else:
        # Start the HTTPS redirect microapp in the current process.
        _start_https_redirect_app(
            in_new_process=False,
            process_name=process_name,
            server_url=server_url,
            addr=addr,
            port=port,
            domain=domain,
            uses_ipv6=uses_ipv6,
            logs=logs,
            workers=workers,
            force_worker_processes=force_worker_processes,
        )


def _start_automations_dispatcher(
    log_message: bool = True,
    start_automations_eventloop_manager: bool = True,
    in_new_process: bool = False,
    process_name: Optional[str] = "duck-automations"
):
    """
    Starts automations dispatcher for running and managing automations on runtime.
    """
    from duck.setup import setup
    
    if in_new_process:
        # Set process name.
        setproctitle.setproctitle(process_name or "duck-automations")

        # Setup Duck environment in the new process.
        setup(register_routes_failsafe=True)

    # Initialize the automations dispatcher
    dispatcher = SettingsLoaded.AUTOMATION_DISPATCHER()()
    
    if log_message:
        dispatcher_name = dispatcher.__class__.__name__

        # Log something if applicable.
        logger.log(
            f"Running all automations with {dispatcher_name}",
            level=logger.DEBUG,
        )
        
    for trigger, automation in SettingsLoaded.AUTOMATIONS:
        # Register trigger and automation
        dispatcher.register(trigger, automation)

    if start_automations_eventloop_manager:
        # Start background task manager for automations
        start_task_managers(
            start_request_handling_threadpool_manager=False,
            start_request_handling_eventloop_manager=False,
            start_component_threadpool_manager=False,
            start_automations_eventloop_manager=True,
        )

    # Start automations dispatcher
    dispatcher.start()


def start_automations_dispatcher(
    log_message: bool = True,
    start_automations_eventloop_manager: bool = True,
    in_new_process: bool = False,
    process_name: Optional[str] = "duck-automations"
) -> Optional[multiprocessing.Process]:
    """
    Starts automations dispatcher for running and managing automations on runtime.

    Args:
        log_message (bool): Whether to log a message when starting the dispatcher. Defaults to True.
        start_automations_eventloop_manager (bool): Whether to start the background event loop manager for automations. Defaults to True.
        in_new_process (bool): Whether to start the dispatcher in a new process. Defaults to False.
        process_name (Optional[str]): Name of the process. Defaults to "duck-automations".

    Returns:
        Optional[multiprocessing.Process]: The process object for the automations dispatcher, or None if it's not running in a new process.
    """
    if in_new_process:
        # Start the automations dispatcher in a new process.
        process = multiprocessing.Process(
            target=_start_automations_dispatcher,
            kwargs={
                "log_message": log_message,
                "start_automations_eventloop_manager": start_automations_eventloop_manager,
                "in_new_process": in_new_process,
                "process_name": process_name,
            },
            name=process_name,
        )

        # Start the process
        process.start()

        # Return the process object for further management (e.g., checking if it's alive, terminating it, etc.).
        return process
    
    else:
        # Start the automations dispatcher in the current process.
        _start_automations_dispatcher(
            log_message=log_message,
            start_automations_eventloop_manager=start_automations_eventloop_manager,
            in_new_process=False,
            process_name=process_name,
        )

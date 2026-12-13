"""
All utilities and tools a server needs to startup.

This module provides the necessary components for initializing and running a server, including 
handling requests, managing timeouts, and logging.
"""

import re
import ssl
import time
import uuid
import select
import socket
import threading
import platform
import multiprocessing

from functools import partial
from typing import (
    Optional,
    Tuple,
    Coroutine,
    Union,
    Callable,
    Dict,
    List,
)

from duck.logging import logger
from duck.meta import Meta
from duck.http.core.handler import response_handler
from duck.settings import SETTINGS
from duck.settings.loaded import SettingsLoaded
from duck.exceptions.all import SettingsError
from duck.app.base import BaseApp, AppConfig
from duck.http.core.processor import (AsyncRequestProcessor, RequestProcessor)
from duck.http.request import HttpRequest
from duck.http.request_data import (RawRequestData, RequestData)
from duck.utils.ssl import is_ssl_data
from duck.utils.xsocket import (xsocket, ssl_xsocket, create_xsocket, ssl_wrap_socket)
from duck.utils.xsocket.io import SocketIO, PayloadTooLargeError
from duck.utils.multiprocessing.process_manager import WorkerProcessManager
from duck.utils.multiprocessing.process_manager import HeartbeatHealthCheck as ProcessHeartbeatHealthCheck
from duck.utils.threading.thread_manager import WorkerThreadManager
from duck.utils.threading.thread_manager import HeartbeatHealthCheck as ThreadHeartbeatHealthCheck
from duck.utils.cloning import Clonable


KEEP_ALIVE_PATTERN = re.compile(rb"(?i)\bConnection\s*:\s*keep\s*-?\s*alive\b")
CONNECTION_CLOSE_PATTERN = re.compile(rb"(?i)\bConnection\s*:\s*close\b")
KEEP_ALIVE_TIMEOUT = SETTINGS["KEEP_ALIVE_TIMEOUT"]
CONNECTION_MODE = SETTINGS["CONNECTION_MODE"]
SSL_HANDSHAKE_TIMEOUT = 0.3 # in seconds


def execute_request_handling_task(task: Union[Callable, Coroutine], name: Optional[str] = None):
    """
    This calls the request handling executor with the provided task (thread or coroutine) and the 
    request handling executor keyword arguments set in settings.py.

    Args:
        task (Union[Callable, Coroutine]): The task to execute. Can be a thread or coroutine.
        name (Optional[str]): The name of the task. Defaults to None.
    """
    SettingsLoaded.REQUEST_HANDLING_TASK_EXECUTOR.execute(task, name=name) # execute thread or coroutine.


def start_server_loop_in_worker(
    raw_socket: socket.socket,
    app_config: AppConfig, # type: ignore
    idx: int,
    healthcheck_obj: ProcessHeartbeatHealthCheck | ThreadHeartbeatHealthCheck,
    restart_background_workers: bool = True,
    in_new_process: bool = False,
):
    """
    Starts server loop in a worker.
    
    Args:
        raw_socket (socket.socket):
            The raw socket object to use for the server.

        app_config (Any):
            The application configuration object.

        idx (int):
            The process/thread index.

        healthcheck_obj (HeartbeatHealthCheck):
            Object to update/flag a heartbeat at interval.

        restart_background_workers (bool):
            These are background threads that are used by the app. Defaults to True and 
            may only need to be restarted in new processes.
        
        in_new_process (bool):
            Whether this is running in a new process. Defaults to False.
    """
    # NOTE: This is run in new thread everytime it's called by worker thread manager
    from duck.app import App
    
    # Create compatible xsocket
    sock = xsocket(raw_socket=raw_socket)

    # Resolve app name
    appname = app_config.init_kwargs.get("name")
    
    # Create a duplicate of the app with the same configuration but with no checks, no logs, and skip setup.
    duplicate = App(
        *app_config.init_args,
        **{
            **app_config.init_kwargs,
            "init_runtime_executor": False,
            "no_checks": True,
            "must_set_process_name": False,
            "skip_setup": True,
            "server_logs": False,
            "server_sock": sock,
            "name":  appname + f"-{uuid.uuid4()}" if appname else f"app-{uuid.uuid4()}",
            "must_register_ports": False,  # Do not register ports in worker processes/threads
            "one_instance": False,  # Allow multiple instances of the app in worker processes/threads
        },
    )

    # Manually redo setup for the duplicate app since we skipped setup in the constructor.
    if in_new_process:
        duplicate.setup(skip_original_setup=False, register_routes_failsafe=True)  # Run setup in new process to ensure proper initialization
    
    if restart_background_workers:
        # Restart background workers
        # Recreate managers recreates and attaches new managers fot the current 
        # thread and all its descendents.
        App.start_critical_task_managers_conditional(duplicate,recreate=True, in_worker=True)

    # Start IPC handler for inter-process communication
    duplicate.server.start_ipc_handler(in_new_thread=True)

    # Update server state to running so that the server loop can start
    duplicate.server.running = True
    
    # Now start server loop
    duplicate.server.start_server_loop(interval_fn=lambda: healthcheck_obj.update_heartbeat(idx))


class BaseServer(Clonable):
    """
    Base server class containing core server definitions and behaviors.
    
    Features:
    - HTTP Keep-Alive support for persistent connections.
    - Support for incoming requests using chunked Transfer-Encoding.
    - Synchronous + Asynchronous request handling using `WSGI` or `ASGI`.'
    
    Request Flow:
    1. `start_server` is called.
    2. `accept_and_handle` is called next.
    3. `handle_conn` is called - Full request is received here.
    4. `process_data` is then called - RequestData instance is processed, there is proper socket closure here.
    5. `handle_request_data` is then called last - The RequestData instance is processed further. This func
          is called by `process_data` and no socket closure is done here.
    """
    def __init__(
        self,
        addr: Tuple[str, int],
        application: BaseApp,
        domain: Optional[str] = None,
        uses_ipv6: bool = False,
        enable_ssl: bool = False,
        ssl_params: Optional[Dict] = None,
        no_logs: bool = False,
        workers: Optional[int] = None,
        force_worker_processes: bool = False,
        id: Optional[str] = None,
        sock: Optional[xsocket] = None,
    ):
        """
        Initialize the server instance.

        Args:
            addr (Tuple[str, int]):
                Tuple of address and port.

            application (BaseApp):
                The application that is using this server. Can be either duck main app or micro app.

            domain (Optional[str]):
                The server domain.
                If None, the domain will be inferred from the application.

            uses_ipv6 (bool):
                Whether If the server is on (IPV6)

            enable_ssl (bool):
                Whether to enable `HTTPS`.

            ssl_params (Optional[Dict]):
                Dictionary containing ssl parameters to parse to SSLSocket. If None, default ones will be used.

            no_logs (bool):
                Whether to disable logging.

            workers (Optional[int]):
                Number of workers to use. None will disable workers.

            force_worker_processes (bool):
                Determines whether to use worker **processes** instead of the default worker **threads**. 
                By default, when `workers` is greater than 1, the server will use worker **threads**.  
                Threads avoid cross-process synchronization issues—such as component registry mismatches 
                (e.g., issues with Lively components) that occur when state lives in separate processes.  
                
                Set this flag to `True` only when process isolation is explicitly desired **and** you do not
                require shared in-memory synchronization between workers.
            
            id (Optional[str]):
                Unique ID for this server instance. If None, a new unique ID will be generated.
            
            sock (Optional[xsocket]):
                The socket object to use for the server. If None, a new socket will be created.
        """
        from duck.app.app import App
        from duck.app.microapp import MicroApp
        from duck.etc.ssl_defaults import SSL_DEFAULTS
        
        assert isinstance(addr, tuple), "Argument addr should be an instance of tuple."
        assert len(addr) == 2, "Argument addr should be a tuple of length 2."
        assert isinstance(addr[0], str), "Argument addr[0] should be an instance of str."
        assert isinstance(addr[1], int), "Argument addr[1] should be an instance of int."
        assert isinstance(application, (App, MicroApp)), f"Argument application should be an instance of App or MicroApp, not {type(application)}."
        assert ssl_params is None or isinstance(ssl_params, dict), f"Argument ssl_params should be an instance of dictionary, not {type(ssl_params)}."
        assert not workers or workers >= 1, "Workers argument must be a valid integer from 0 and above."

        # Create some socket object
        self.__sock = None

        if sock:
            self.sock = sock
        else:
            self.sock: xsocket = create_xsocket(family=socket.AF_INET6 if uses_ipv6 else socket.AF_INET)
        
        # This is the server context, will be set on first HTTPS request.
        self._ssl_context = None
        self._ssl_wrap_socket_called = False # Will be set to True if ssl_wrap_socket has been used somehow
        
        # Set some attributes.
        self.addr = addr
        self.application = application
        self.domain = domain
        self.uses_ipv6 = uses_ipv6
        self.enable_ssl = enable_ssl
        self.ssl_params = ssl_params or SSL_DEFAULTS
        self.no_logs = no_logs
        self.workers = workers
        self.force_worker_processes = force_worker_processes
        self.running: bool = False
        self.worker_process_manager: Optional[WorkerProcessManager] = None
        self.worker_thread_manager: Optional[WorkerThreadManager] = None
        self.ID = id or str(uuid.uuid4()) # Unique ID for this server instance.
        self.ipc_file = self.get_ipc_file(self.ID) # IPC file for inter-process communication.

        super().__init__(
            addr=addr,
            application=application,
            domain=domain,
            uses_ipv6=uses_ipv6,
            enable_ssl=enable_ssl,
            ssl_params=ssl_params,
            no_logs=no_logs,
            workers=workers,
            force_worker_processes=force_worker_processes,
            id=self.ID,
        )
    
    @property
    def sock(self): # type: ignore
        return self.__sock
    
    @sock.setter
    def sock(self, s: xsocket): # type: ignore
         if not isinstance(s, xsocket):
             raise TypeError(f"The provided argument must be an instance of `xsocket` not {type(s)}")
         self.__sock = s
         
    @property
    def running(self): # type: ignore
        return self.__running

    @running.setter
    def running(self, state: bool): # type: ignore
        self.__running = state

    @property
    def worker_processes(self) -> List[multiprocessing.Process]:
        """
        Returns list of worker processes.
        """
        if not self.worker_process_manager:
            return []
        return self.worker_process_manager.worker_processes
    
    @property
    def worker_threads(self) -> List[threading.Thread]:
        """
        Returns list of worker threads.
        """
        if not self.worker_thread_manager:
            return []
        return self.worker_thread_manager.worker_threads

    @classmethod
    def get_ipc_file(cls, server_id: str) -> str:
        """
        Returns the IPC file path for the given server ID.
        
        Args:
            server_id (str): The unique ID of the server instance.
        """
        return f"./duck/server-{server_id}-ipc"

    @classmethod
    def write_ipc_message(cls, message: str, server_id: str):
        """
        Writes a message to the IPC file for inter-process communication.
        
        Args:
            message (str): The message to write to the IPC file.
            server_id (str): The unique ID of the server instance to which the message is being sent.
        """
        from duck.utils import ipc
        
        ipc_file = cls.get_ipc_file(server_id)
        
        with ipc.get_writer(filepath=ipc_file) as writer:
            writer.write_message(message)
    
    def start_ipc_handler(self, in_new_thread: bool = True):
        """
        Starts the IPC handler for inter-process communication. This is necessary for worker processes to communicate with the main server process.
        
        Args:
            in_new_thread (bool): If True, the IPC handler will be started in a new thread. If False, it will be started in the current thread.
        """
        from duck.utils import ipc

        def ipc_handler():
            """
            Handles inter-process communication for worker processes.
            """
            ipc_file = self.ipc_file

            while self.running:
                with ipc.get_reader(filepath=ipc_file, delete_on_close=True) as reader:
                    with ipc.get_writer(filepath=ipc_file) as writer:
                        # Clear IPC writer file
                        writer.write_message("")  # Clear ipc shared file
                    
                    while True:
                        # Handle any incoming message.
                        message = reader.read_message().strip()
                        
                        if message:
                            if any({message.lower() == i for i in ["bye", "quit", "exit"]}):
                                self.stop_server(log_to_console=not self.no_logs, wait=True)
                                break

                            if message.lower() == "reload_ssl_context":
                                # Reload SSL context
                                reloaded = self.reload_ssl_context() if getattr(self, "reload_ssl_context", None) else None # type: ignore

                                if not self.no_logs:
                                    if reloaded:
                                        logger.log("Reloaded SSL context successfully", level=logger.DEBUG)
                                    else:
                                        logger.log("Failed to reload SSL context", level=logger.WARNING)

                        # Simulate some delay
                        time.sleep(1)

        if in_new_thread:
            # Start the IPC handler in a separate thread
            ipc_thread = threading.Thread(target=ipc_handler)
            ipc_thread.daemon = True
            ipc_thread.start()
        else:
            ipc_handler()

    def reload_ssl_context(self) -> bool:
        """
        Reloads only the SSL certificate and key files.
        Keeps the base context (protocols, ciphers, etc.) intact.
        
        Raises:
            RuntimeError: If `_ssl_context` is not set and `ssl_wrap_socket` has already been used.
            Exception: Any other exception on error.
        
        Returns:
            bool: Whether reload has actually been performed.
            
        Notes:
            This does nothing if `_ssl_context` not set.
        """
        if not self._ssl_context:
            if not self._ssl_wrap_socket_called:
                return False
            raise RuntimeError("SSL context not set yet, `ssl_wrap_socket` has already been used.")
        
        # Get the key and certificate files from the SSL parameters
        keyfile = self.ssl_params.get("keyfile")
        certfile = self.ssl_params.get("certfile", "")

        # Load the new certificate and key files into the existing SSL context
        self._ssl_context.load_cert_chain(certfile=certfile, keyfile=keyfile)
        
        # Return True to indicate that the reload was successful
        return True
            
    def ssl_wrap_socket(self, client_socket: socket.socket) -> ssl_xsocket:
        """
        Wraps client socket with SSL context.
        """
        if self._ssl_context:
            return ssl_xsocket(client_socket, ssl_context=self._ssl_context, server_side=True)
            
        alpn_protocols = ["http/1.1", "http/1.0"]
        
        if SETTINGS['SUPPORT_HTTP_2']:
            alpn_protocols.insert(0, "h2")
                    
        ssl_sock = ssl_wrap_socket(
            socket_obj=client_socket,
            server_side=True,
            alpn_protocols=alpn_protocols,
            **self.ssl_params,
        )
        
        # Set SSL context and return the ssl socket
        self._ssl_context = ssl_sock.context
        self._ssl_wrap_socket_called = True

        # Return the SSL socket
        return ssl_sock
    
    def stop_server(self, log_to_console: bool = True, wait: bool = True):
        """
        Stops the http(s) server.
        
        Args:
            log_to_console (bool): Log the message that the sever stoped. Defaults to True.
            wait (bool): Wait for worker processes/threads to finish. Defaults to True.
        """
        bold_start = "\033[1m"
        bold_end = "\033[0m"
        
        if multiprocessing.parent_process() is not None:
            # Called inside a subprocess, disallow this as it may cause errors like AssertionError
            return
             
        # Set running to False
        self.running = False
        
        # Close server socket.
        SocketIO.close(self.sock, shutdown=False) # Avoid shutting down server socket, this may raise an error.
        
        # Terminate worker processes
        if self.worker_process_manager:
            self.worker_process_manager.stop(graceful=True, wait=wait, no_logging=not log_to_console)
            
        # Terminate worker threads
        if self.worker_thread_manager:
            self.worker_thread_manager.stop(wait=wait, no_logging=not log_to_console)
            
        if log_to_console:
            logger.log(
                f"{bold_start}Duck server stopped!{bold_end}",
                level=logger.INFO,
                custom_color=logger.Fore.MAGENTA,
            )
             
    def start_server(self, on_server_start_fn: Optional[Callable] = None):
        """
        Starts the `HTTP(S)` server and begins handling requests.
        
        Args:
            on_server_start_fn (Optional[Callable]): Function or callable to execute soon after server `bind` and `listen`.
        """
        host, port = self.addr
        
        # We were only using sock reuse in DEBUG but we are allowing it for both DEBUG and PRODUCTION for fast 
        # server restarts. 
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                self.sock.setsockopt(socket.SO_REUSEPORT, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
                
        # Bind and listen        
        self.sock.bind(self.addr)  # bind socket to (address, port)
        self.sock.listen(SETTINGS["REQUESTS_BACKLOG"]) # 200 by default
        
        # Prepare server setup
        duck_host = self.domain or Meta.get_metadata("DUCK_SERVER_HOST")
        duck_host = (list(duck_host)[0] if isinstance(duck_host, tuple) else duck_host or "localhost")
        server_url = "https" if self.enable_ssl else "http"
        server_url += f"://{duck_host}:{port}"
        server_gateway = "WSGI" if not SETTINGS['ASYNC_HANDLING'] else "ASGI"
        resolved_server_url = self.application.server_url
        
        if not self.no_logs:
            if SETTINGS["DEBUG"]:
                logger.log(f"Started Duck {server_gateway} Server on {server_url}", level=logger.DEBUG)
                logger.log(f"Resolved Server URL: {resolved_server_url}", level=logger.DEBUG)
            
            else:
                logger.log(
                    f"Started Duck Pro {server_gateway} Server on {server_url}\n "
                    f" └── This is a production server, stay secure! ",
                     level=logger.DEBUG,
                )
                logger.log(f"Resolved Server URL: {resolved_server_url}", level=logger.DEBUG)
                 
                if SETTINGS['SUPPORT_HTTP_2'] or SETTINGS['ASYNC_HANDLING']:
                     if SETTINGS['ASYNC_LOOP'] != "uvloop" and (platform.system() or "").lower() != "windows":
                         logger.log("Default asyncio loop enabled", level=logger.WARNING)
                         logger.log("Loop: 'uvloop' is recommended for better performance", level=logger.WARNING)
                         
        # Listen and set the server in running state
        self.running = True
        
        # Set server socket to non-blocking mode
        self.sock.setblocking(False)
        
        if on_server_start_fn:
            on_server_start_fn()
        
        # Start server loop
        if not self.workers or self.workers == 0:
            if not SETTINGS['DEBUG']:
                if not self.no_logs:
                    logger.log(
                        "No worker processes in use"
                        f"\n  └── Consider providing workers argument to the App ",
                        level=logger.WARNING,
                    )
            
            # Start critical task managers in the main process
            self.application.start_critical_task_managers(recreate=False, in_worker=False)
            
            # Start server loop in main process
            self.start_server_loop()
            
        elif self.workers >= 1 and self.force_worker_processes:
            if self.force_worker_processes:
                if not self.no_logs:
                    logger.log("Using worker processes but synchronization between processes is not guaranteed", level=logger.WARNING)
                    
            # Create heartbeat health check object
            healthcheck_obj = ProcessHeartbeatHealthCheck(heartbeat_timeout=SETTINGS['SERVER_POLL'] + 3, max_processes=self.workers)

            # Build args function for worker processes
            args_fn = lambda idx: (
                self.sock.raw_socket,
                self.application.to_config(),
                idx,
                healthcheck_obj,
                True, # restart_background_workers
                True, # in_new_process
            )
            
            # Assign worker process manager
            self.worker_process_manager = WorkerProcessManager(
                worker_fn=start_server_loop_in_worker,
                args_fn=args_fn,
                num_workers=self.workers,
                worker_name_fn=lambda idx: f"duck-worker-{idx}",
                health_check_fn=healthcheck_obj,
                restart_timeout=2,
                enable_logs=(not self.no_logs),
                verbose_logs=SETTINGS['DEBUG'] or (SETTINGS['VERBOSE_LOGGING']),
                enable_monitoring=True,
                process_stop_timeout=3,
            )
            
            # Start worker processes
            self.worker_process_manager.start()
            
        else:
            # Workers are greater than 1, make sure to enforce sticky sessions where clients must have
            # We will use use worker threads instead as they allow components from component registry
            # to persist within each worker rather than using worker processes. Worker processes can't serialize
            # component objects which might make it difficult for component synchronization within 
            # global registry.
            
            # Create heartbeat health check object
            healthcheck_obj = ThreadHeartbeatHealthCheck(heartbeat_timeout=SETTINGS['SERVER_POLL'] + 3)

            # Build args function for worker processes
            args_fn = lambda idx: (
                self.sock.raw_socket,
                self.application.to_config(),
                idx,
                healthcheck_obj,
                True, # restart_background_workers
                False, # in_new_process
            )

            # Assign worker thread manager
            self.worker_thread_manager = WorkerThreadManager(
                worker_fn=start_server_loop_in_worker,
                num_workers=self.workers,
                args_fn=args_fn,
                worker_name_fn=lambda idx: f"duck-worker-{idx}",
                health_check_fn=healthcheck_obj,
                restart_timeout=2,
                enable_logs=(not self.no_logs),
                verbose_logs=SETTINGS['DEBUG'] or (SETTINGS['VERBOSE_LOGGING']),
                enable_monitoring=True,
                thread_stop_timeout=3,
                daemon=True,
            )
            
            # Start worker threads
            self.worker_thread_manager.start()
            
    def start_server_loop(self, interval_fn: Optional[Callable] = None):
        """
        Listen and accept connections.
        
        Args:
            interval_fn (Optional[Callable]): Function to call before each cycle in the loop.
            
        Notes:
        - `self.running` must be True.
        """
        sock = None
        
        # Listen and accept incoming connections
        while self.running:
            try:
                if interval_fn:
                    interval_fn()
                
                # Accept incoming connections
                sock = None
                server = self.sock
                
                # Wait until the server socket is ready (timeout = 1s)
                ready, _, _ = select.select([server], [], [], SETTINGS['SERVER_POLL']) # type: ignore
                
                if server in ready:
                    sock = self.accept_and_handle()
                
            except (ConnectionResetError, BlockingIOError):
                pass
        
            except (KeyboardInterrupt, BrokenPipeError):
                pass
                
            except Exception as e:
                # Close socket immediately.
                if sock:
                    SocketIO.close(sock, ignore_xsocket_error=True)
                    
                # Log the exception if logging allowed.
                if not self.no_logs:
                    if self.running:
                        # Explicitly log if server still in running state
                        if SETTINGS['DEBUG'] or (not SETTINGS['DEBUG'] and SETTINGS['VERBOSE_LOGGING']):
                            logger.log_exception(e)
                        else:
                            logger.log(f"Error in server loop: {e}", level=logger.WARNING)
    
    def accept_and_handle(self) -> xsocket:
        """
        Accepts and handles IPV4/IPV6 connection.
        
        Returns:
            xsocket: The client socket instance.
        """
        flowinfo, scopeid = None, None
        async_handling = SETTINGS['ASYNC_HANDLING']
        
        if self.uses_ipv6:
            accept_info = self.sock.accept()
            sock, [ip, port, flowinfo, scopeid] = accept_info
            addr = (ip, port)
        else:
            sock, addr = self.sock.accept()
        
        # Set the IP & Port
        ip, port = addr
        
        async def create_async_task(sock: xsocket):
            """
            Async way of handling the connection.
            """
            # Set socket blocking to False if set to True.
            sock.setblocking(False)
            
            try:
                if self.enable_ssl:
                    # Wrap & do handshake.
                    sock: ssl_xsocket = self.ssl_wrap_socket(sock)
                    await sock.async_do_handshake(timeout=SSL_HANDSHAKE_TIMEOUT)
                
                else:
                    # Convert sock object to xsocket.
                    sock: xsocket = xsocket(sock)
                
                # Handle connection synchronously.
                await self.async_handle_conn(sock, addr, flowinfo, scopeid)
                 
            except (ConnectionResetError, TimeoutError):
                # Handshake timed out or connection reset
                pass
                
            except ssl.SSLError as e:
                # Wrong protocol used e.g., https on http or vice versa
                logged_error = False
                
                if not self.no_logs and SETTINGS["VERBOSE_LOGGING"] and SETTINGS["DEBUG"]:
                    if "HTTP_REQUEST" in str(e):
                        logger.log(f"Client may be trying to connect with HTTPS on HTTP server or vice-versa: {e}\n", level=logger.WARNING)
                        logged_error = True
                
                if not self.no_logs and not logged_error:
                    if not ("SSLV3_ALERT_CERTIFICATE_UNKNOWN" in str(e) or "unknown ca" in str(e)):
                        # Ignore certificate unknown errors.
                        logger.log(f"SSLError: {e}", level=logger.WARNING)
                        
            except Exception as e:
                if not self.no_logs:
                    # Log exception if allowed.
                    logger.log_exception(e)
            
            finally:
                # Close client socket if not closed
                SocketIO.close(sock, ignore_xsocket_error=True)
                
        def create_thread_task(sock: xsocket):
            """
            Sync way of handling the connection.
            """
            sock = sock

            sock.setblocking(True)
            
            try:
                if self.enable_ssl:
                    # Wrap & do handshake.
                    sock: ssl_xsocket = self.ssl_wrap_socket(sock)
                    sock.do_handshake(timeout=SSL_HANDSHAKE_TIMEOUT)
                else:
                    # Convert sock object to xsocket.
                    sock: xsocket = xsocket(sock)
                    
                # Handle connection synchronously.
                self.handle_conn(sock, addr, flowinfo, scopeid)
                 
            except (ConnectionResetError, TimeoutError):
                # Handshake timed out or connection reset
                pass
                
            except ssl.SSLError as e:
                # Wrong protocol used e.g., https on http or vice versa
                logged_error = False
                
                if not self.no_logs and SETTINGS["VERBOSE_LOGGING"] and SETTINGS["DEBUG"]:
                    if "HTTP_REQUEST" in str(e):
                        logger.log(f"Client may be trying to connect with HTTPS on HTTP server or vice-versa: {e}\n", level=logger.WARNING)
                        logged_error = True
                
                if not self.no_logs and not logged_error:
                    if not ("SSLV3_ALERT_CERTIFICATE_UNKNOWN" in str(e) or "unknown ca" in str(e)):
                        # Ignore certificate unknown errors.
                        logger.log(f"SSLError: {e}", level=logger.WARNING)
                    
            except Exception as e:
                if not self.no_logs:
                    # Log exception if allowed.
                    logger.log_exception(e)
            
            finally:
                # Close client socket if not closed
                SocketIO.close(sock, ignore_xsocket_error=True)  
        
        # Decide how to handle the connection.
        if async_handling:
            # Create an async task to handle the connection
            async_task = create_async_task(sock)

            # Execute the async task using the request handling executor
            execute_request_handling_task(async_task, name=f"client-{ip}@{port}")

        else:
            # Create a thread task to handle the connection
            thread_task = partial(create_thread_task, sock)
            
            # Execute the thread task using the request handling executor
            execute_request_handling_task(thread_task, name=f"client-{ip}@{port}")
            
        # Finally return the client socket
        return sock
        
    def handle_conn(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        flowinfo: Optional[int] = None,
        scopeid: Optional[int] = None,
        return_data_only: bool = False,
    ) -> Optional[bytes]:
        """
        Main entry point to handle new connection (supports both ipv6 and ipv4).

        Args:
            sock (xsocket): The client socket object.
            addr (Tuple[str, int]): Client ip address and port.
            flowinfo (Optional[int]): Flow info if IPv6.
            scopeid (Optional[int]): Scope id if IPv6.
            return_data_only (bool): Whether to only return request data only.
                This may return None if an error happend somehow.
        """
        from duck.contrib.responses.errors import timeout_error, bad_request
        
        sock.addr = addr
        sock.flowinfo = flowinfo
        sock.scopeid = scopeid
        
        try:
            # Receive the full request (in bytes)
            data = SocketIO.receive_full_request(sock)
        
        except TimeoutError:
            # For the first request, client took too long to respond.
            # Send response and close socket.
            response = timeout_error(timeout=SETTINGS["REQUEST_TIMEOUT"])
            self.send_response(sock, response, close=True)
            return
        
        except PayloadTooLargeError as e:
            # Send response and close socket.
            response = bad_request(e)
            self.send_response(sock, response, close=True)
            return
            
        if return_data_only:
            return data
            
        if not data:
            # Client sent an empty request, terminate the connection immediately
            SocketIO.close(sock)
            return
        
        # Process data/request
        self.process_data(sock, addr, RawRequestData(data))
        
        # Close client socket just in case it is not closed
        SocketIO.close(sock)
        
    def process_data(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        request_data: RequestData,
    ) -> None:
        """
        Process and handle the request dynamically.
        """
        # Continue with data processing.
        data = request_data.data if isinstance(request_data, RawRequestData) else request_data.content

        if is_ssl_data(data):
            if SETTINGS['DEBUG']:
                logger.log("Data should be decoded at this point but it seems like it's ssl data", level=logger.WARNING)
                logger.log(f"Client may be trying to connect with https on http server or vice-versa\n", level=logger.WARNING)
            return None

        try:
            self.handle_request_data(sock, addr, request_data)
        
        except Exception as e:
            # Log the error message
            logger.log_exception(e)

        finally:
            # Check if client wants a keep alive connection.
            # Only handle keep alive connection if the server supports it.
            if CONNECTION_MODE == "keep-alive" and self.wants_keep_alive(data):
                self.handle_keep_alive_conn(sock, addr)

            # Finally close the socket if everything is finished
            SocketIO.close(sock)
            
    @staticmethod
    def wants_keep_alive(data: bytes) -> bool:
        """
        Determines whether the HTTP connection should remain persistent.
    
        HTTP/1.1 connections are persistent by default unless the client
        explicitly sends ``Connection: close``. HTTP/1.0 connections are
        non-persistent by default unless ``Connection: keep-alive`` is present.
    
        Args:
            data: Raw HTTP request data.
    
        Returns:
            True if the connection should remain open.
        """
        header_end = data.find(b"\r\n\r\n")
        headers = data if header_end == -1 else data[:header_end]
    
        if CONNECTION_CLOSE_PATTERN.search(headers):
            return False
    
        # HTTP/1.1 uses persistent connections by default.
        request_line_end = headers.find(b"\r\n")
        request_line = headers if request_line_end == -1 else headers[:request_line_end]
        
        if request_line.endswith(b"HTTP/1.1"):
            return True
    
        # HTTP/1.0 requires an explicit keep-alive request.
        return bool(KEEP_ALIVE_PATTERN.search(headers))
    
    def handle_keep_alive_conn(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
    ) -> None:
        """
        Processes and handles keep alive connection.
        """
        # Assume the client wants keep alive to run forever until explicitly stated to end it.
        while True:
            try:
                # Receive client request with a timeout.
                data = SocketIO.receive_full_request(sock=sock, timeout=KEEP_ALIVE_TIMEOUT)
            
            except TimeoutError:
                # Client sent nothing in the expected time. Close connection immediately.
                break
            
            except Exception as e:
                # Unknown exception while waiting for the next request. Log and stop.
                logger.log_exception(e)
                break

            if not data:
                # Client sent nothing or closed connection.
                break

            try:
                # Process and handle the complete request using appropriate WSGI
                self.handle_request_data(sock, addr, RawRequestData(data))
            
            except Exception as e:
                # Request handling failed; connection state is unknown, so stop.
                logger.log_exception(e)
                break

            # Only after a clean cycle do we decide whether to keep going.
            if CONNECTION_MODE == "keep-alive" and self.wants_keep_alive(data):
                continue
            
            break
            
    def handle_request_data(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        request_data: RequestData,
    ) -> None:
        """
        This processes the request using WSGI application callable.

        Args:
            sock (xsocket): Client Socket object
            addr (Tuple[str, int]): Tuple for ip and port from where this request is coming from, ie Client addr
            request_data (RequestData): The request data object
        """
        handle_wsgi_request = SettingsLoaded.WSGI
        
        # Handle request using WSGI
        handle_wsgi_request(
            self.application,
            sock,
            addr,
            request_data,
        )
    
    def send_response(
        self,
        sock: xsocket,
        response,
        request: Optional[HttpRequest] = None,
        close: bool = False,
        finalize: bool = True,
    ):
        """
        Sends response to client at socket level and close connection.
        
        Args:
            sock (xsocket): Client socket object
            response: The HTTP response to send.
            request: The HTTP request if any.
            close: Whether to close connection. Defaults to False.
            finalize: Whether to finalize response, adding security headers, etc.
        """
        if finalize:
            SettingsLoaded.WSGI.finalize_response(response, request=request)
        
        # Send timeout response
        response_handler.send_response(
            response,
            sock=sock,
            disable_logging=self.no_logs,
         )
        
        if close:
            # Close client socket immediately
            SocketIO.close(sock)
        
    # ASYNCHRONOUS IMPLEMENTATIONS
    
    async def async_handle_conn(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        flowinfo: Optional[int] = None,
        scopeid: Optional[int] = None,
        return_data_only: bool = False,
    ) -> Optional[bytes]:
        """
        Asynchronous main entry point to handle new connection (supports both ipv6 and ipv4).

        Args:
            sock (xsocket): The client socket object.
            addr (Tuple[str, int]): Client ip address and port.
            flowinfo (Optional): Flow info if IPv6.
            scopeid (Optional): Scope id if IPv6.
            return_data_only (bool): Whether to only return request data only.
                This may return None if an error happend somehow.
        
        Notes:
            If return_data_only is True and an error happens, the error is handled but the returned data is None.
        """
        from duck.contrib.responses.errors import async_timeout_error, async_bad_request
        
        sock.addr = addr
        sock.flowinfo = flowinfo
        sock.scopeid = scopeid
        
        try:
            # Receive the full request (in bytes)
            data = await SocketIO.async_receive_full_request(sock)
        
        except TimeoutError:
            # For the first request, client took too long to respond.
            # Send response and close socket.
            response = await async_timeout_error(timeout=SETTINGS["REQUEST_TIMEOUT"])
            await self.async_send_response(sock, response, close=True)
            return
        
        except PayloadTooLargeError as e:
            # Send response and close socket.
            response = await async_bad_request(e)
            await self.async_send_response(sock, response, close=True)
            return
            
        if return_data_only:
            return data
            
        if not data:
            # Client sent an empty request, terminate the connection immediately
            SocketIO.close(sock)
            return
        
        # Process data/request
        await self.async_process_data(sock, addr, RawRequestData(data))
        
        # Close client socket just in case it is not closed
        SocketIO.close(sock)
        
    async def async_process_data(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        request_data: RequestData,
    ) -> None:
        """
        Process and handle the request dynamically.
        """
        # Continue with data processing.
        data = request_data.data if isinstance(request_data, RawRequestData) else request_data.content

        if is_ssl_data(data):
            if SETTINGS['DEBUG']:
                logger.log("Data should be decoded at this point but it seems like it's ssl data", level=logger.WARNING)
                logger.log(f"Client may be trying to connect with https on http server or vice-versa\n", level=logger.WARNING)
            return None

        try:
            await self.async_handle_request_data(sock, addr, request_data)
        
        except Exception as e:
            # Log the error message
            logger.log_exception(e)

        finally:
            # Check if client wants a keep alive connection.
            # Only handle keep alive connection if the server supports it.
            if CONNECTION_MODE == "keep-alive" and self.wants_keep_alive(data):
                await self.async_handle_keep_alive_conn(sock, addr)

            # Finally close the socket if everything is finished
            SocketIO.close(sock)
            
    async def async_handle_keep_alive_conn(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
    ) -> None:
        """
        Processes and handles keep alive connection.
        """
        # Assume the client wants keep alive to run forever until explicitly stated to end it.
        while True:
            try:
                # Receive client request with a timeout.
                data = await SocketIO.async_receive_full_request(sock=sock, timeout=KEEP_ALIVE_TIMEOUT)
            
            except TimeoutError:
                # Client sent nothing in the expected time. Close connection immediately.
                break
            
            except Exception as e:
                # Unknown exception while waiting for the next request. Log and stop.
                logger.log_exception(e)
                break

            if not data:
                # Client sent nothing or closed connection.
                break

            try:
                # Process and handle the complete request using appropriate WSGI
                await self.async_handle_request_data(sock, addr, RawRequestData(data))
            
            except Exception as e:
                # Request handling failed; connection state is unknown, so stop.
                logger.log_exception(e)
                break

            # Only after a clean cycle do we decide whether to keep going.
            if CONNECTION_MODE == "keep-alive" and self.wants_keep_alive(data):
                continue
            
            break
            
    async def async_handle_request_data(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        request_data: RequestData,
    ) -> None:
        """
        Asynchronously processes the request using WSGI application callable.

        Args:
            sock (xsocket): Client Socket object
            addr (Tuple[str, int]): Tuple for ip and port from where this request is coming from, ie Client addr
            request_data (RequestData): The request data object
        """
        handle_asgi_request = SettingsLoaded.ASGI
        
        await handle_asgi_request(
            self.application,
            sock,
            addr,
            request_data,
        )
    
    async def async_send_response(
        self,
        sock: xsocket,
        response,
        request: Optional[HttpRequest] = None,
        close: bool = False,
        finalize: bool = True,
    ):
        """
        Asynchronously sends response to client at socket level and close connection.
        
        Args:
            sock (xsocket): Client socket object
            response: The HTTP response to send.
            request: The HTTP request if any.
            close: Whether to close connection. Defaults to False.
            finalize: Whether to finalize response, adding security headers, etc.
        """
        if finalize:
            await SettingsLoaded.ASGI.finalize_response(response, request=request)
        
        # Send timeout response
        await response_handler.async_send_response(
            response,
            sock=sock,
            disable_logging=self.no_logs,
         )
        
        if close:
            # Close client socket immediately
            SocketIO.close(sock)


class BaseMicroServer(BaseServer):
    """
    BaseMicroServer class containing definitions for micro application server.
    
    This class is the base definition of a micro application server.
    """

    def __init__(self, *args, **kwargs):
        from duck.app.microapp import MicroApp

        # Super initialize
        super().__init__(*args, **kwargs)

        # Assign right type for pylance and other type checkers
        self.application: MicroApp

    def handle_request_data(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        request_data: RequestData,
    ) -> None:
        """
        Processes and handles the request.

        Args:
            sock (xsocket): The target client socket.
            addr (Tuple): The client address and port.
            request_data (RequestData): The full request data object.
        """
        from duck.shortcuts import to_response
        
        # Obtain the request class
        request_class = SettingsLoaded.REQUEST_CLASS

        if not issubclass(request_class, HttpRequest):
            raise SettingsError(
                f"REQUEST_CLASS set in settings.py should be an instance of Duck HttpRequest not {request_class}"
            )
        
        try:
            request = request_class(
                client_socket=sock,
                client_address=addr,
            ) # Create an HTTP request instance.
            
            # Parse request data to create a request object.
            request.parse(request_data)
            
            # Process the request and obtain the http response by
            # parsing the request and the predefined request processor.
            # This method also finalizes response by default.
            response = self.application._view(
                request,
                RequestProcessor(request),
            )
            
            # Validate the response type.
            response = to_response(response)
            
            # Send the HTTP response back to client (don't do finalization because it can alter some important headers)
            response_handler.send_response(
                response,
                sock=request.client_socket, # type: ignore
                request=request,
                disable_logging=self.no_logs,
            )

        except Exception as e:
            # Encountered an unknown error.
            from duck.http.core.wsgi import server_error
            
            # Send an http server error response to client.
            response = server_error(e, request)
           
            self.send_response(
                response=response,
                sock=request.client_socket, # type: ignore
                request=request,
            )
            
            if not self.no_logs:
                # If logs are not disabled for the micro application, log error immediately
                logger.log_exception(e)
        
    async def async_handle_request_data(
        self,
        sock: xsocket,
        addr: Tuple[str, int],
        request_data: RequestData,
    ) -> None:
        """
        Processes and handles the request asynchronously.

        Args:
            sock (xsocket): The target client socket.
            addr (Tuple): The client address and port.
            request_data (RequestData): The full request data object.
        """
        from duck.shortcuts import to_response
        
        # Get the request class
        request_class = SettingsLoaded.REQUEST_CLASS

        if not issubclass(request_class, HttpRequest):
            raise SettingsError(
                f"REQUEST_CLASS set in settings.py should be an instance of Duck HttpRequest not {request_class}"
            )
        
        try:
            request = request_class(
                client_socket=sock,
                client_address=addr,
            ) # create an http request instance.
            
            # Parse request data to create a request object.
            request.parse(request_data)
            
            # Process the request and obtain the http response by
            # parsing the request and the predefined request processor.
            # This method also finalizes response by default.
            response = await self.application._async_view(
                request,
                AsyncRequestProcessor(request),
            )
            
            # Validate the response type.
            response = to_response(response)
            
            # Send the HTTP response back to client (don't do finalization because it can alter some important headers)
            await response_handler.async_send_response(
                response,
                sock=request.client_socket, # type: ignore
                request=request,
                disable_logging=self.no_logs,
            )

        except Exception as e:
            # Encountered an unknown error.
            from duck.http.core.asgi import async_server_error
            
            # Send an http server error response to client.
            response = await async_server_error(e, request)
            
            await self.async_send_response(
                response=response,
                sock=request.client_socket, # type: ignore
                request=request,
            )
            
            if not self.no_logs:
                # If logs are not disabled for the micro application, log error immediately
                logger.log_exception(e)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    
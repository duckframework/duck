"""
Module containing server classes.
"""

from typing import (
    Dict,
    Optional,
    Tuple,
    Union,
)

from duck.settings import SETTINGS
from duck.app.base import BaseApp
from duck.http.core.httpd.httpd import (
    BaseMicroServer,
    BaseServer,
)
from duck.http.core.httpd.http2 import BaseHTTP2Server
from duck.utils.xsocket import xsocket


if SETTINGS["SUPPORT_HTTP_2"]:
    BaseServer = BaseHTTP2Server


class HTTPServer(BaseServer): # type: ignore
    """
    HTTPServer class for handling requests.
    """
    
    __instances: int = 0
    """
    This is the current number of server instances.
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
        
        # Super initialize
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
            id=id,
            sock=sock
        )
        
        # Increment instances
        type(self).__instances += 1



class MicroHTTPServer(BaseMicroServer, HTTPServer):
    """
    MicroHTTPServer class.
    """

    def __init__(
        self,
        addr: Tuple[str, int],
        application: BaseApp,
        domain: Optional[str] = None,
        uses_ipv6: bool = False,
        enable_ssl: bool = False,
        ssl_params: Optional[Dict] = None,
        no_logs: bool = True,
        workers: Optional[int] = None,
        force_worker_processes: bool = False,
        id: Optional[str] = None,
        sock: Optional[xsocket] = None,
    ):
        from duck.app.microapp import MicroApp
        
        if not isinstance(application, MicroApp):
            raise ValueError(f"MicroApp instance expected for argument `application` but received {type(application)} instead.")
        
        # Super initialize
        super().__init__(
            addr,
            application=application,
            domain=domain,
            uses_ipv6=uses_ipv6,
            enable_ssl=enable_ssl,
            ssl_params=ssl_params,
            no_logs=no_logs,
            workers=workers,
            force_worker_processes=force_worker_processes,
            id=id,
            sock=sock
        )

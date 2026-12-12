"""
`WorkerProcessManager` manages and monitors a pool of worker processes.
    
**Features:**
- Automatic restart of dead or unhealthy workers.
- Customizable health-check hooks per worker.
- Threaded non-blocking monitoring loop.
- Configurable logging and verbosity.
- Status inspection and graceful shutdown.
    
Example use cases:
- WSGI/ASGI server worker orchestration.
- ML/AI multi-process task runner watchdog.
- Long-running web backend with process self-repair.

Usage Example:
```py
def sample_worker(idx, *args):
    import time, random
    print(f"Worker {idx} started...")
    
    while True:
        time.sleep(1)
        print(f"[Worker {idx}] Sleeping")
        
        # Simulate random crash; restart will occur
        if random.random() < 0.03:
            print(f"[Worker {idx}] Simulating crash")
            exit(1)

def health_check_fn(proc, idx):
    # Returns True if alive; override for custom checks
    return proc.is_alive()

manager = WorkerProcessManager(
    worker_fn=sample_worker,
    num_workers=4,
    args_fn=lambda idx: (...),
    worker_name_fn=lambda idx: f"duck-worker-{idx}",
    health_check_fn=health_check_fn, # Or use HeartbeatHeathCheck object.
    restart_timeout=2,
    enable_logs=True, verbose_logs=False,
    enable_monitoring=True,
    process_stop_timeout=3,
)

try:
    manager.start()
    
    for _ in range(20):  # Monitor for a while
        print("Worker status:", manager.status())
        time.sleep(2)
finally:
    manager.stop()
```
"""

import os
import time
import threading
import multiprocessing

from typing import (
    Callable,
    Optional,
    Union,
)

from duck.exceptions.all import SettingsError

try:
    from duck.logging import logger

except SettingsError:
    from duck.logging import console as logger


class HeartbeatUpdateNeverCalled(Exception):
    """
    Raised by `HeartbeatHealthCheck.check_health` if heartbeats are empty.
    """
    

class HeartbeatHealthCheck:
    """
    Process health check using a heartbeat approach.

    Heartbeats are stored in shared memory, so the object can be passed
    directly in `multiprocessing.Process` args.

    Example:
    ```py
    healthcheck = HeartbeatHealthCheck(heartbeat_timeout=10, max_processes=4)

    def worker_fn(idx, healthcheck, ...):
        while True:
            healthcheck.update_heartbeat(idx)
            # Some tasks here
            ...

    process = multiprocessing.Process(target=worker_fn, args=(0, healthcheck))
    process.start()
    ```
    """

    def __init__(self, heartbeat_timeout: float, max_processes: int):
        """
        Initialize the heartbeat health check.

        Args:
            heartbeat_timeout (float): Seconds allowed between heartbeats
                before a process is considered unhealthy.

            max_processes (int): Maximum number of processes to track.
                Valid indexes are `0` to `max_processes - 1`.
        """
        self.heartbeat_timeout = heartbeat_timeout
        self.max_processes = max_processes

        # One shared double per process, 0.0 means no heartbeat yet
        self.heartbeats = multiprocessing.Array("d", max_processes, lock=False)

    def update_heartbeat(self, idx: int):
        """
        Update the last heartbeat of a process.

        Args:
            idx (int): Index of the process, usually provided to `worker_fn`.

        Raises:
            RuntimeError: If called in the main process instead of a child process.
            IndexError: If `idx` is outside the tracked range.
        """
        if not multiprocessing.parent_process():
            raise RuntimeError("This method must be used in a child process, not main process.")
        self.heartbeats[idx] = time.time()

    def check_health(self, process: multiprocessing.Process, idx: int) -> bool:
        """
        Check whether the last heartbeat has reached the timeout.

        A timed out heartbeat may indicate an unhealthy process.

        Args:
            process (multiprocessing.Process): The process being checked.
            idx (int): Index of the process.

        Returns:
            bool: True if the last heartbeat hasn't timed out, else False.

        Raises:
            HeartbeatUpdateNeverCalled: If no heartbeat has ever been recorded.
                In a process loop, call `update_heartbeat` before handling
                any tasks.
        """
        # Raw snapshot avoids locking on every read
        beats = self.heartbeats[:]

        if not any(beats):
            raise HeartbeatUpdateNeverCalled(
                "Heartbeats are empty, meaning you may not be calling `update_heartbeat` in your child process."
            )

        return time.time() - beats[idx] <= self.heartbeat_timeout

    def __call__(self, process: multiprocessing.Process, idx: int) -> bool:
        """
        Check process health, so the object can be used as a callable.

        Args:
            process (multiprocessing.Process): The process being checked.
            idx (int): Index of the process.

        Returns:
            bool: True if the last heartbeat hasn't timed out, else False.

        Raises:
            HeartbeatUpdateNeverCalled: If no heartbeat has ever been recorded.
        """
        return self.check_health(process, idx)


def worker_fn_wrapper(*args, **kwargs):
    """
    Wrapper function for the worker_fn.
    """
    import setproctitle

    worker_fn = kwargs.pop("_process_worker_fn") # This might raise exception if _process_fn not in kwargs

    # Set process title
    name = kwargs.pop("_process_name", None)

    if name:
        setproctitle.setproctitle(name)

    return worker_fn(*args, **kwargs)
    

class WorkerProcessManager:
    """
    WorkerProcessManager manages and monitors a pool of worker processes.
    
    **Features:**
    - Automatic restart of dead or unhealthy workers.
    - Customizable health-check hooks per worker.
    - Threaded non-blocking monitoring loop.
    - Configurable logging and verbosity.
    - Status inspection and graceful shutdown.
    
    Example use cases:
    - WSGI/ASGI server worker orchestration.
    - ML/AI multi-process task runner watchdog.
    - Long-running web backend with process self-repair.
    """
    def __init__(
        self,
        worker_fn: Callable,
        num_workers: int,
        args_fn: Optional[Callable[[int], tuple]] = None,
        worker_name_fn: Optional[Callable[[int], str]] = None,
        health_check_fn: Optional[Union[Callable[[multiprocessing.Process, int], bool], HeartbeatHealthCheck]] = None,
        restart_timeout: Union[int, float] = 5,
        enable_logs: bool = True,
        verbose_logs: bool = True,
        enable_monitoring: bool = True,
        process_stop_timeout: Optional[float] = 5.0,
        daemon: bool = False,
    ):
        """
        Args:
            worker_fn (Callable):
                Function executed by each worker process.

            num_workers (int):
                Number of worker processes to spawn.

            args_fn (Optional[Callable]):
                Callable (idx) => tuple for args per worker.

            worker_name_fn (Optional[Callable]):
                Callable (idx) => str; worker process name.

            health_check_fn (Optional[Union[Callable[[multiprocessing.Process, int], bool], HeartbeatHealthCheck]]):
                Callable (Process, int) => bool: Function to check health; must return True if worker healthy, False otherwise.
                You can just supply `HeartbeatHealthCheck` object instead to use heartbeat health check.

            restart_timeout (int|float):
                Seconds to wait before restart on process death.

            enable_logs (bool):
                Enable info/warning logging.

            verbose_logs (bool):
                Enable full exception trace logs.

            enable_monitoring (bool):
                Start monitor thread automatically.

            process_stop_timeout (Optional[float]):
                Maximum seconds to wait for worker to stop. Will be parsed to `join()` method.

            daemon (bool):
                Whether to start daemon processes. Defaults to False.
        """
        self.worker_fn = worker_fn
        self.num_workers = num_workers
        self.args_fn = args_fn or (lambda _: ())
        self.worker_name_fn = worker_name_fn or (lambda idx: f"worker-{idx}")
        self.health_check_fn = health_check_fn
        self.restart_timeout = restart_timeout
        self.enable_logs = enable_logs
        self.verbose_logs = verbose_logs
        self.enable_monitoring = enable_monitoring
        self.process_stop_timeout = process_stop_timeout
        self.daemon = daemon
        self.worker_processes = []
        self.worker_locks = [threading.Lock() for _ in range(num_workers)]
        self.running = False
        self.monitor_thread = None
        
        # Assign wrapper; will be called for starting child process
        self.worker_fn_wrapper = worker_fn_wrapper

    def start(self):
        """
        Start worker processes and non-blocking monitor loop.
        """
        self.running = True
        self.worker_processes = []

        for i in range(self.num_workers):
            args = self.args_fn(i)
            
            # Resolve worker name
            name = self.worker_name_fn(i)

            # Create a new process with the worker function and arguments
            process = multiprocessing.Process(
                target=self.worker_fn_wrapper,
                args=args,
                name=name,
                kwargs={"_process_name": name, "_process_worker_fn": self.worker_fn},
            )

            # Start the process
            process.start()

            # Add to list of worker processes
            self.worker_processes.append(process)
            
        if self.enable_monitoring:
            self.monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
            self.monitor_thread.start()
        
        if self.enable_logs:
            logger.log(
                f"Spawned {self.num_workers} worker {'processes' if self.num_workers != 1 else 'process'}; Monitoring: {'ON' if self.enable_monitoring else 'OFF'}",
                level=logger.DEBUG,
            )

    def stop(
        self,
        graceful: bool = True,
        wait: bool = True,
        monitor_stop_timeout: float = 0.5,
        no_logging: bool = False,
    ):
        """
        Stop all worker processes and monitoring thread.
        
        Args:
            graceful (bool): Use terminate() for workers (soft shutdown).
            wait (bool): Whether to wait for processes to finish stopping. Defaults to True.
            monitor_stop_timeout (float): Timeout for waiting on monitor thread.
            no_logging (bool): Whether to log stop message. Use this to temporarily disable logging of stop message.
        """
        self.running = False
        
        # Stop monitoring thread first.
        if wait and self.monitor_thread and self.monitor_thread.is_alive():
            self.monitor_thread.join(timeout=monitor_stop_timeout)
        
        # Now terminate alive processes
        for i, p in enumerate(self.worker_processes):
            if p.is_alive():
                if graceful:
                    p.terminate()
                else:
                    try:
                        p.kill()
                    except AttributeError:
                        p.terminate()
        
        if wait:
            for i, p in enumerate(self.worker_processes):
                p.join(timeout=self.process_stop_timeout)

                if p.is_alive():
                    # Force kill if possible (note: kill only on Unix)
                    try:
                        p.kill()
                    except AttributeError:
                        p.terminate()
    
                if self.enable_logs and p.is_alive() and not no_logging:
                    logger.log(
                        f"Worker process {p.name} (pid={p.pid}) did not shut down gracefully.",
                        level=logger.WARNING,
                    )
        
        if self.enable_logs and not no_logging:
            logger.log(
                "All workers and monitor stopped." if wait else "Stopped worker process manager.",
                level=logger.INFO,
                custom_color=logger.Fore.MAGENTA,
            )

    def _restart_worker(self, idx: int):
        """
        Restart a worker process by index.
        """
        with self.worker_locks[idx]:
            old_p = self.worker_processes[idx]

            if old_p.is_alive():
                old_p.terminate()
                old_p.join(timeout=5)
                
            # Resolve new args for the worker function
            args = self.args_fn(idx)
            
            # Resolve new worker name
            name = self.worker_name_fn(idx)

            # Create a new process with the worker function and arguments
            new_p = multiprocessing.Process(
                target=self.worker_fn_wrapper,
                args=args,
                name=name,
                daemon=self.daemon,
                kwargs={"_process_name": name, "_process_worker_fn": self.worker_fn},
            )
            
            # Start worker process
            new_p.start()

            # Replace old process with new one in the list
            self.worker_processes[idx] = new_p
            
            # Log something if logs enabled.
            if self.enable_logs:
                logger.log(
                    f"Restarted worker process {name} (pid={new_p.pid})\n",
                    level=logger.WARNING,
                )

    def _monitor_loop(self):
        """
        Monitor thread: checks worker health/liveness and restarts unhealthy/dead workers.
        Non-blocking for main thread.
        """
        # Sleep a little
        time.sleep(2)

        # Initialize heartbeat counter
        heartbeat_never_called_counter = 0
        
        while self.running:
            try:
                if os.getenv("DUCK_SUPERVISOR_RESTARTING", "false") == "true":
                    break

                for idx, p in enumerate(list(self.worker_processes)):
                    if os.getenv("DUCK_SUPERVISOR_RESTARTING", "false") == "true":
                        break

                    # Continue processing
                    healthy = p.is_alive()
                    unhealthy_msg = f"Detected dead worker process ({p.name}, pid={p.pid}), restarting..."

                    if healthy and self.health_check_fn:
                        # Thread is alive so the default unhealthy msg must explicitly say worker unhealthy
                        unhealthy_msg = f"Detected unhealthy worker process ({p.name}, pid={p.pid}), restarting..."

                        try:
                            healthy = self.health_check_fn(p, idx)

                        except HeartbeatUpdateNeverCalled as e:
                            healthy = False
                            
                            if self.enable_logs and heartbeat_never_called_counter > 0:
                                # Don't log first error of this type, give .
                                logger.log(f"Exception during process health_check_fn: {e}", level=logger.WARNING)

                                if self.verbose_logs:
                                    logger.log_exception(e)
                                    
                            # Wait for heartbeat_timeout and continue
                            heartbeat_never_called_counter += 1

                            # Sleep for heartbeat_timeout to avoid busy-looping
                            time.sleep(self.health_check_fn.heartbeat_timeout)

                            # Continue
                            continue
                             
                        except (KeyboardInterrupt, BrokenPipeError):
                            # Process might be terminated
                            break
                            
                        except Exception as e:
                            healthy = False

                            if self.enable_logs:
                                logger.log(f"Exception during health_check_fn: {e}", level=logger.WARNING)
                                
                                if self.verbose_logs:
                                    logger.log_exception(e)
                            
                            # Sleep a little to avoid busy-looping
                            time.sleep(2)

                            # Continue monitoring
                            continue
                             
                    # Process is not healthy
                    if not healthy:
                        if self.enable_logs:
                            logger.log_raw(unhealthy_msg, level=logger.WARNING)

                        # Restart the worker process
                        self._restart_worker(idx)

                        # Sleep for restart_timeout to avoid busy-looping
                        time.sleep(self.restart_timeout)
                
                # Sleep a little
                time.sleep(2)
                
            except Exception as e:
                if self.enable_logs:
                    logger.log(f"Error in monitor loop: {e}", level=logger.WARNING)

                    if self.verbose_logs:
                        logger.log_exception(e)

    def running_pids(self):
        """
        Returns a list of PIDs for currently alive worker processes.
        """
        return [p.pid for p in self.worker_processes if p.is_alive()]

    def status(self):
        """
        Returns status list for all worker processes.
        Each dict contains (name, pid, alive).
        """
        status = []

        for _, p in enumerate(self.worker_processes):
            status.append({
                "name": p.name,
                "pid": p.pid,
                "alive": p.is_alive()
            })

        return status

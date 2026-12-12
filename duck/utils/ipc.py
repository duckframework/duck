"""
This module provides a simple inter-process communication (IPC) mechanism using file streams
or named pipes. It allows processes to communicate by writing to and reading from a shared path.

Functions:
- `get_writer()` -> `FileWriter`: Returns a writer for sending messages.
- `get_reader()` -> `FileReader`: Returns a reader for receiving messages.
- `remove_file()` -> `bool`: Safely removes the shared file or pipe.
- `create_pipe()` -> `str`: Creates a named pipe (Unix only).
- `pipe_available()` -> `bool`: Checks whether non-blocking named pipes are supported.

Pass `use_pipe=True` to `get_writer()` and `get_reader()` to communicate through a named
pipe. Messages then stay in memory and are never written to disk. If named pipes are
unavailable (e.g. on Windows), both fall back to the file implementation automatically.

Pipe readers and writers never block. `PipeReader.read_message()` returns an empty string
when no message is ready, and `PipeWriter.write_message()` queues messages until a reader
is connected.

Example Usage:

```py
# Process 1
with get_writer(use_pipe=True) as writer:
    writer.write_message('Hello from Process 1')
```

```py
# Process 2 (the pipe is deleted once the reader is closed)
with get_reader(use_pipe=True, delete_on_close=True) as reader:
    message = reader.read_message()
    print(message)
```
"""

import os
import stat

from pathlib import Path


def remove_file(filepath: str) -> bool:
    """
    Remove a file or pipe, ignoring errors if it is missing or still in use.

    Args:
        filepath (str): The path to the file to remove.

    Returns:
        bool: True if the file was removed, False otherwise.
    """
    try:
        os.remove(filepath)

        # The file was successfully removed.
        return True
    
    except (FileNotFoundError, PermissionError):
        # Already removed by another process, or still open (e.g. on Windows).
        return False


def pipe_available() -> bool:
    """
    Check whether non-blocking named pipes are supported on this platform.

    Returns:
        bool: True if named pipes can be created and opened without blocking.
    """
    return hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK")


def create_pipe(filepath: str) -> str:
    """
    Create a named pipe (FIFO) if it doesn't exist.

    Args:
        filepath (str): The path of the named pipe.

    Returns:
        str: The path of the named pipe.

    Raises:
        NotImplementedError: If the platform has no named pipe support (e.g. Windows).
        FileExistsError: If the path exists but is not a named pipe.
    """
    if not pipe_available():
        raise NotImplementedError("Named pipes are not supported on this platform.")

    if os.path.exists(filepath):
        if not stat.S_ISFIFO(os.stat(filepath).st_mode):
            raise FileExistsError(f"Path '{filepath}' exists but is not a named pipe.")
    else:
        try:
            os.mkfifo(filepath)
        except FileExistsError:
            pass  # Another process created it first.
    return filepath


class FileWriter:
    """
    A class to write messages to a shared file for IPC.
    """

    def __init__(self, filepath: str, delete_on_close: bool = False):
        """
        Initialize the writer and open the file.

        Args:
            filepath (str): The path to the shared file.
            delete_on_close (bool): Whether to delete the file once closed. Defaults to False.
        """
        self.filepath = filepath
        self.delete_on_close = delete_on_close
        self.file = None

        if not self.file:
            self.__enter__()  # Open the file

    def __enter__(self):
        if not self.file:
            self.file = open(self.filepath, "w")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def write_message(self, message: str):
        """
        Write a message to the file.

        Args:
            message (str): The message to write.
        """
        self.file.write(message + "\n")
        self.file.flush()

    def close(self):
        """
        Close the file and delete it if `delete_on_close` is enabled.
        """
        if self.file:
            self.file.close()
            self.file = None

        if self.delete_on_close:
            remove_file(self.filepath)

    def delete(self):
        """
        Close the file and delete it immediately.
        """
        self.close()
        remove_file(self.filepath)


class FileReader:
    """
    A class to read messages from a shared file for IPC.
    """

    def __init__(self, filepath: str, delete_on_close: bool = False):
        """
        Initialize the reader and open the file.

        Args:
            filepath (str): The path to the shared file.
            delete_on_close (bool): Whether to delete the file once closed. Defaults to False.
        """
        self.filepath = filepath
        self.delete_on_close = delete_on_close
        self.file = None

        if not self.file:
            self.__enter__()  # Open the file

    def __enter__(self):
        if not self.file:
            self.file = open(self.filepath, "r")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def read_message(self) -> str:
        """
        Read a message from the file.

        Returns:
            str: The message read from the file.
        """
        self.file.seek(0)

        # Read the next line from the file and strip whitespace.
        return self.file.readline().strip()

    def close(self):
        """
        Close the file and delete it if `delete_on_close` is enabled.
        """
        if self.file:
            self.file.close()
            self.file = None

        if self.delete_on_close:
            remove_file(self.filepath)

    def delete(self):
        """
        Close the file and delete it immediately.
        """
        self.close()
        remove_file(self.filepath)


class PipeWriter(FileWriter):
    """
    A class to write messages to a named pipe for IPC without blocking.

    Messages are queued in memory until a reader is connected and the pipe has room.
    """

    def __init__(self, filepath: str, delete_on_close: bool = False):
        """
        Initialize the writer and try to connect to the pipe.

        Args:
            filepath (str): The path to the named pipe.
            delete_on_close (bool): Whether to delete the pipe once closed. Defaults to False.
        """
        self.fd = None
        self.pending = bytearray()

        # Create the pipe if it doesn't exist.
        super().__init__(filepath, delete_on_close=delete_on_close)

    def __enter__(self):
        self.connect()
        return self

    def connect(self) -> bool:
        """
        Try to open the write end of the pipe without blocking.

        Returns:
            bool: True if connected, False if no reader has opened the pipe yet.
        """
        if self.fd is not None:
            return True

        try:
            self.fd = os.open(self.filepath, os.O_WRONLY | os.O_NONBLOCK)

        except OSError:
            # No reader yet (ENXIO) or the pipe is gone, try again later.
            return False
        
        return True

    def flush(self) -> bool:
        """
        Send as many queued messages as the pipe accepts right now.

        Returns:
            bool: True if nothing is left in the queue, False otherwise.
        """
        if not self.pending:
            return True

        if not self.connect():
            return False

        try:
            written = os.write(self.fd, self.pending)

        except BlockingIOError:
            return False  # Pipe is full, retry later.
        
        except BrokenPipeError:
            # The reader closed, reconnect on the next attempt.
            os.close(self.fd)

            # The pipe is gone, so we can't write anymore.
            self.fd = None

            # Return the flag.
            return False

        del self.pending[:written]
        return not self.pending

    def write_message(self, message: str) -> bool:
        """
        Queue a message and try to deliver it immediately.

        Args:
            message (str): The message to write.

        Returns:
            bool: True if all queued messages were delivered, False if some are still pending.
        """
        self.pending += (message + "\n").encode()
        return self.flush()

    def close(self):
        """
        Make a last delivery attempt, close the pipe and delete it if `delete_on_close` is enabled.

        Messages still pending after the last attempt are discarded.
        """
        self.flush()

        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

        self.pending.clear()

        if self.delete_on_close:
            remove_file(self.filepath)


class PipeReader(FileReader):
    """
    A class to read messages from a named pipe for IPC without blocking.
    """

    def __init__(self, filepath: str, delete_on_close: bool = False):
        """
        Initialize the reader and open the pipe.

        Args:
            filepath (str): The path to the named pipe.
            delete_on_close (bool): Whether to delete the pipe once closed. Defaults to False.
        """
        self.fd = None
        self.buffer = bytearray()

        # Create the pipe if it doesn't exist.
        super().__init__(filepath, delete_on_close=delete_on_close)

    def __enter__(self):
        if self.fd is None:
            self.fd = os.open(self.filepath, os.O_RDONLY | os.O_NONBLOCK)
        return self

    def fill(self):
        """
        Move all data currently available in the pipe into the internal buffer.
        """
        while True:
            try:
                chunk = os.read(self.fd, 65536)
            except BlockingIOError:
                break  # Writer is connected but nothing more to read.

            if not chunk:
                break  # No writer is connected.
            self.buffer += chunk

    def read_message(self) -> str:
        """
        Read the next complete message from the pipe without blocking.

        Pipes can't seek, so each call returns the next message in order.

        Returns:
            str: The next message, or an empty string if none is ready.
        """
        newline = self.buffer.find(b"\n")

        if newline == -1:
            self.fill()
            newline = self.buffer.find(b"\n")

        if newline == -1:
            return ""

        line = bytes(self.buffer[:newline])
        del self.buffer[:newline + 1]
        return line.decode(errors="replace").strip()

    def close(self):
        """
        Close the pipe and delete it if `delete_on_close` is enabled.
        """
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

        self.buffer.clear()

        if self.delete_on_close:
            remove_file(self.filepath)


def get_writer(filepath: str = ".duck/ipc", delete_on_close: bool = False, use_pipe: bool = True) -> FileWriter:
    """
    Get a writer for sending messages.

    Falls back to a file writer if `use_pipe` is True but named pipes are unavailable.

    Args:
        filepath (str): The path to the shared file or named pipe. Defaults to '.ipc'.
        delete_on_close (bool): Whether to delete the file or pipe once closed. Defaults to False.
        use_pipe (bool): Whether to use a named pipe instead of a file. Defaults to True.

    Returns:
        FileWriter: A `PipeWriter` if a pipe is used, otherwise a `FileWriter`.
    """
    if use_pipe:
        try:
            create_pipe(filepath)
            return PipeWriter(filepath, delete_on_close=delete_on_close)
        except (NotImplementedError, OSError):
            pass  # Pipes unavailable, fall back to a file.

    if not os.path.isfile(filepath):
        # Try creating dirs
        os.makedirs(Path(filepath).parent, exist_ok=True)
        
        with open(filepath, "x"):
            pass  # Create the file if it doesn't exist
        
    return FileWriter(filepath, delete_on_close=delete_on_close)


def get_reader(filepath: str = ".duck/ipc", delete_on_close: bool = False, use_pipe: bool = True) -> FileReader:
    """
    Get a reader for receiving messages.

    Falls back to a file reader if `use_pipe` is True but named pipes are unavailable.

    Args:
        filepath (str): The path to the shared file or named pipe. Defaults to '.ipc'.
        delete_on_close (bool): Whether to delete the file or pipe once closed. Defaults to False.
        use_pipe (bool): Whether to use a named pipe instead of a file. Defaults to True.

    Returns:
        FileReader: A `PipeReader` if a pipe is used, otherwise a `FileReader`.
    """
    if use_pipe:
        try:
            create_pipe(filepath)
            return PipeReader(filepath, delete_on_close=delete_on_close)
        except (NotImplementedError, OSError):
            pass  # Pipes unavailable, fall back to a file.

    if not os.path.isfile(filepath):
        # Try creating dirs
        os.makedirs(Path(filepath).parent, exist_ok=True)

        with open(filepath, "x"):
            pass  # Create the file if it doesn't exist

    return FileReader(filepath, delete_on_close=delete_on_close)

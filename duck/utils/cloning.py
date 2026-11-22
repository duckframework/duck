"""
Utility functions for cloning objects (classes for now).
"""

from typing import Tuple, Dict, Any


class Clonable:
    """
    A base class for objects that can be cloned.
    """

    def __init__(self, *args, **kwargs):
        """
        Initializes a new instance of the Clonable class.
        """
        self.__args = args
        self.__kwargs = kwargs

    def args_kwargs(self) -> Tuple[Tuple, Dict[str, Any]]:
        """
        Returns the arguments and keyword arguments used to initialize the object.

        Returns:
            A tuple containing a list of positional arguments and a dictionary of keyword arguments.
        """
        return self.__args, self.__kwargs

    @classmethod
    def clone(cls, *args, **kwargs) -> "Clonable":
        """
        Creates a clone of the object using the provided arguments and keyword arguments.

        Returns:
            A new instance of the object with the same attributes.
        """
        # Create a new instance of the class
        new_instance = cls(*args, **kwargs)

        return new_instance

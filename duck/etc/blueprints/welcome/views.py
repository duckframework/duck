"""
View handlers for the welcome blueprint.
"""

from duck.http.request import HttpRequest
from duck.http.response import FileResponse
from duck.settings import SETTINGS
from duck.utils.path import joinpaths
from duck.shortcuts import static_filepath

from .ui.pages.welcome import WelcomePage


async def welcome(request: HttpRequest) -> WelcomePage:
    """
    Renders the welcome/onboarding page shown after installation.

    Args:
        request: The incoming HTTP request.

    Returns:
        A rendered WelcomePage component.
    """
    return WelcomePage(request=request)


async def favicon(request: HttpRequest) -> FileResponse:
    """
    Serves the favicon.ico file for the application.

    Args:
        request: The incoming HTTP request.

    Returns:
        A FileResponse containing the favicon.
    """
    from .blueprint import Welcome

    favicon = static_filepath("images/favicon.ico", blueprint=Welcome)

    # Return the favicon file as a response
    return FileResponse(favicon)

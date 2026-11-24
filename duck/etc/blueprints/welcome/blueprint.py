"""
Blueprint definition for the Duck Framework welcome page.

Register this in your project settings under BLUEPRINTS to mount
the welcome page at /. Commonly used as the root URL on
fresh installations so new users land here first.
"""

from duck.routes import Blueprint
from duck.urls import path

from . import views


Welcome = Blueprint(
    location=__file__,
    name="welcome",
    urlpatterns=[
        path(
            "/",
            views.welcome,
            name="index",
            methods=["GET"],
        ),
        path(
            "/favicon.ico",
            views.favicon,
            name="favicon",
            methods=["GET"],
        ),
    ],
    prepend_name_to_urls=False,
    enable_static_dir=True,
    enable_template_dir=False,
)

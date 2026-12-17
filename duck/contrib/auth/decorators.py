"""
Decorators for authentication.
"""
import functools
import inspect

from typing import Callable, Optional, Union, Any

from duck.contrib.sync import ensure_async, ensure_sync
from duck.contrib.auth.helpers import get_user_id, async_get_user_id, get_user, async_get_user
from duck.shortcuts import redirect, resolve
from duck.views import View


DEFAULT_LOGIN_URL: Optional[str] = None
DEFAULT_LOGIN_URL_RESOLVER: Optional[Callable] = None


def set_default_login_url(login_url: str) -> None:
    """
    Sets the fallback login_url used by login_required when a decorated
    view provides neither login_url nor login_url_resolver.

    Args:
        login_url: A fixed route name or path to redirect to.
    """
    global DEFAULT_LOGIN_URL, DEFAULT_LOGIN_URL_RESOLVER
    DEFAULT_LOGIN_URL = login_url
    DEFAULT_LOGIN_URL_RESOLVER = None


def set_default_login_url_resolver(login_url_resolver: Callable) -> None:
    """
    Sets the fallback login_url_resolver used by login_required when a
    decorated view provides neither login_url nor login_url_resolver.

    Args:
        login_url_resolver: A callable (sync or async) receiving the request
            and returning the redirect URL as a string.
    """
    global DEFAULT_LOGIN_URL, DEFAULT_LOGIN_URL_RESOLVER
    DEFAULT_LOGIN_URL_RESOLVER = login_url_resolver
    DEFAULT_LOGIN_URL = None


def _is_authenticated(user: Any) -> bool:
    """
    Returns True if user is truthy and its `is_authenticated` flag
    (attribute or method) is truthy. Missing flag counts as authenticated.
    """
    if not user:
        return False
    flag = getattr(user, "is_authenticated", True)
    return bool(flag() if callable(flag) else flag)


def _split_args(first_arg, args: tuple):
    """
    Detects calling convention: View.run method vs plain function.

    Returns:
        (view_obj, request, remaining_args)
    """
    if isinstance(first_arg, View):
        return first_arg, args[0], args[1:]
    return None, first_arg, args


def _prepare_redirect(name: str, url_name: str, url: Optional[str], resolver: Optional[Callable]):
    """
    Validates url/resolver args, applies module-level defaults, and returns
    (sync_redirect_url, async_redirect_url) callables taking the request.
    """
    if url and resolver:
        raise ValueError(f"Decorator `{name}` accepts only one of {url_name} or {url_name}_resolver")

    # Fall back to module-level defaults when neither was provided
    if not url and not resolver:
        url = DEFAULT_LOGIN_URL
        resolver = DEFAULT_LOGIN_URL_RESOLVER

    if not url and not resolver:
        raise ValueError(
            f"Decorator `{name}` requires {url_name} or {url_name}_resolver, "
            "or a default set via set_default_login_url/set_default_login_url_resolver"
        )

    def static_url() -> str:
        try:
            return resolve(url) or url
        except Exception:
            return url

    def sync_url(request) -> str:
        """
        Determines the redirect target for a failing request.
        """
        return ensure_sync(resolver)(request) if resolver else static_url()

    async def async_url(request) -> str:
        """
        Determines the redirect target for a failing request (async).
        """
        return await ensure_async(resolver)(request) if resolver else static_url()

    return sync_url, async_url


def _build_wrapper(fn: Callable, sync_guard: Callable, async_guard: Callable) -> Callable:
    """
    Wraps fn with a guard, matching its calling convention (View.run
    method vs plain function) and sync/async nature.

    A guard returns a response to short-circuit, or None to continue.
    """
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def async_wrapper(first_arg, *args, **kwargs):
            view_obj, request, args = _split_args(first_arg, args)

            response = await async_guard(request)
            if response is not None:
                return response

            if view_obj is not None:
                return await fn(view_obj, request, *args, **kwargs)
            return await fn(request, *args, **kwargs)

        return async_wrapper

    @functools.wraps(fn)
    def sync_wrapper(first_arg, *args, **kwargs):
        view_obj, request, args = _split_args(first_arg, args)

        response = sync_guard(request)
        if response is not None:
            return response

        if view_obj is not None:
            return fn(view_obj, request, *args, **kwargs)
        return fn(request, *args, **kwargs)

    return sync_wrapper


def login_required(
    view: Optional[Union[Callable, View]] = None,
    *,
    login_url: Optional[str] = None,
    login_url_resolver: Optional[Callable] = None,
):
    """
    Restricts a view or View.run method to authenticated users only.

    Only checks that a user_id is present in the session/JWT (no DB read).
    Supports sync and async handlers, and sync/async login_url_resolver.

    Args:
        view: The view function or View.run method being decorated.
        login_url: A fixed route name or path to redirect to.
        login_url_resolver: A callable (sync or async) receiving the request
            and returning the redirect URL as a string.

    Raises:
        ValueError: If both login_url and login_url_resolver are
            given, or if neither is given and no default is set.
    """
    sync_url, async_url = _prepare_redirect("login_required", "login_url", login_url, login_url_resolver)

    def sync_guard(request):
        # Lightweight check, only reads session/JWT, not the DB
        if not get_user_id(request):
            return redirect(sync_url(request))

    async def async_guard(request):
        if not await async_get_user_id(request):
            return redirect(await async_url(request))

    def decorator(fn: Callable) -> Callable:
        return _build_wrapper(fn, sync_guard, async_guard)

    # Support both @login_required and @login_required(login_url=...)
    if view is not None:
        return decorator(view)
    return decorator


def user_required(
    view: Optional[Union[Callable, View]] = None,
    *,
    login_url: Optional[str] = None,
    login_url_resolver: Optional[Callable] = None,
    **get_user_kwargs,
):
    """
    Restricts a view or View.run method to authenticated users only,
    resolving the full user model (a DB read), checking `is_authenticated`,
    and attaching it to `request.user` before calling the handler.

    Args:
        view: The view function or View.run method being decorated.
        login_url: A fixed route name or path to redirect to.
        login_url_resolver: A callable (sync or async) receiving the request
            and returning the redirect URL as a string.
        **get_user_kwargs: Forwarded to get_user/async_get_user after
            request, e.g. select_related=[...] or a tenant scope.

    Raises:
        ValueError: If both login_url and login_url_resolver are
            given, or if neither is given and no default is set.
    """
    sync_url, async_url = _prepare_redirect("user_required", "login_url", login_url, login_url_resolver)

    def sync_guard(request):
        user = get_user(request, attach_user_to_request=True, **get_user_kwargs)
        if not _is_authenticated(user):
            return redirect(sync_url(request))

    async def async_guard(request):
        user = await async_get_user(request, attach_user_to_request=True, **get_user_kwargs)
        if not _is_authenticated(user):
            return redirect(await async_url(request))

    def decorator(fn: Callable) -> Callable:
        return _build_wrapper(fn, sync_guard, async_guard)

    # Support both @user_required and @user_required(login_url=...)
    if view is not None:
        return decorator(view)
    return decorator


def condition_required(
    condition: Callable[..., bool],
    view: Optional[Union[Callable, View]] = None,
    *,
    redirect_url: Optional[str] = None,
    redirect_url_resolver: Optional[Callable] = None,
    condition_args: Optional[tuple] = None,
    condition_kwargs: Optional[dict] = None,
):
    """
    Restricts a view or View.run method to requests matching a
    condition evaluated against the request object.

    Args:
        condition: Callable (sync or async) receiving request (plus any
            condition_args/condition_kwargs) and returning a bool.
        view: The view function or View.run method being decorated.
        redirect_url: A fixed route name or path to redirect to when
            the condition fails.
        redirect_url_resolver: A callable (sync or async) receiving the
            request and returning the redirect URL as a string.
        condition_args: Positional args forwarded to condition after request.
        condition_kwargs: Keyword args forwarded to condition after request.

    Raises:
        ValueError: If both redirect_url and redirect_url_resolver
            are given, if neither is given and no default is set,
            or if condition is not callable.
    """
    if not callable(condition):
        raise ValueError("Decorator `condition_required` requires a `condition` callable as its first argument e.g. @condition_required(condition)")

    sync_url, async_url = _prepare_redirect("condition_required", "redirect_url", redirect_url, redirect_url_resolver)

    condition_args = condition_args or ()
    condition_kwargs = condition_kwargs or {}

    def sync_guard(request):
        if not ensure_sync(condition)(request, *condition_args, **condition_kwargs):
            return redirect(sync_url(request))

    async def async_guard(request):
        if not await ensure_async(condition)(request, *condition_args, **condition_kwargs):
            return redirect(await async_url(request))

    def decorator(fn: Callable) -> Callable:
        return _build_wrapper(fn, sync_guard, async_guard)

    # Support both @condition_required(cond) and @condition_required(cond, redirect_url=...)
    if view is not None:
        return decorator(view)
    return decorator


def prefetch_user(
    view: Optional[Union[Callable, View]] = None,
    **get_user_kwargs,
):
    """
    Tries to fetch USER instance and attaches it to the request object.
    Never redirects; the handler runs regardless of authentication.

    Args:
        view: The view function or View.run method being decorated.
        **get_user_kwargs: Forwarded to get_user/async_get_user after
            request, e.g. select_related=[...] or a tenant scope.
    """
    def sync_guard(request):
        get_user(request, attach_user_to_request=True, **get_user_kwargs)

    async def async_guard(request):
        await async_get_user(request, attach_user_to_request=True, **get_user_kwargs)

    def decorator(fn: Callable) -> Callable:
        return _build_wrapper(fn, sync_guard, async_guard)

    # Support both @prefetch_user and @prefetch_user(...)
    if view is not None:
        return decorator(view)
    return decorator

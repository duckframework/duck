"""
Duck auth helpers — login, logout, and authenticate.

Supports two backends:

- `"session"`: stores user identity in `request.SESSION` (default).
- `"jwt"`: reads/writes identity from `request.JWT`.

Usage:

``python
from duck.contrib.auth import login, logout, authenticate
from duck.contrib.auth.exceptions import AuthenticationError

# Sync
try:
    user = authenticate(request, "brian@example.com", "secret")
except AuthenticationError:
    user = None
    
if user:
    login(request, user)

# Async
try:
    user = await async_authenticate(request, "brian@example.com", "secret")
except AuthenticationError:
    user = None
    
if user:
    await async_login(request, user)
``

Notes:
- These helpers only support Django models via `get_user_model()`.
- Set a process-wide default backend with `set_default_auth_backend()`.
"""

from typing import Any

from duck.http.request import HttpRequest
from duck.contrib.sync import ensure_async
from duck.contrib.jwt import JWTInvalid, JWTExpired
from duck.contrib.auth.exceptions import AuthenticationError

from django.contrib.auth import get_user_model
from django.core.exceptions import FieldDoesNotExist
from django.contrib.auth.hashers import check_password as django_check_password


# Session/JWT key where the authenticated user id is stored
USER_ID_KEY = "_auth_user_id"

# Session/JWT key that records which backend authenticated the user
BACKEND_KEY = "_auth_backend"

# Process-wide default backend, changeable via set_default_auth_backend()
DEFAULT_AUTH_BACKEND = "session"

# Supported backend identifiers
SUPPORTED_BACKENDS = ("session", "jwt")


def _user_is_authenticated(user: Any) -> bool:
    """
    Returns True if user is truthy and its `is_authenticated` flag
    (attribute or method) is truthy. Missing flag counts as authenticated.
    """
    if not user:
        return False
    
    flag = getattr(user, "is_authenticated", True)

    # If the flag is callable (like Django's property), call it to get the value.
    return bool(flag() if callable(flag) else flag)


def _resolve_user(
    request: HttpRequest,
    backend: str,
    attach_user_to_request: bool,
    refetch: bool,
) -> Any | None:
    """
    Shared resolver for `get_user_from_session` and `get_user_from_jwt`.
    Returns None for missing, malformed, inactive or unauthenticated users.
    """
    cached = getattr(request, "user", None)
    if not refetch and _user_is_authenticated(cached):
        return cached

    user_id = get_user_id(request, backend=backend)
    if user_id is None:
        return None

    User = get_user_model()

    # Fetch user from DB, tolerating malformed stored ids
    try:
        user = User.objects.get(pk=user_id)
    except (User.DoesNotExist, ValueError, TypeError):
        return None

    if not getattr(user, "is_active", True) or not _user_is_authenticated(user):
        return None

    if attach_user_to_request:
        request.user = user

    return user


def get_user_id(request, backend: str | None = None):
    """
    Returns the user ID from a supported backend.
    """
    backend = backend or DEFAULT_AUTH_BACKEND
    
    if backend == "jwt":
        try:
            return request.JWT.get(USER_ID_KEY, None)
        except (JWTInvalid, JWTExpired):
            # JWT expired or token invalid
            return
        
    elif backend == "session":
        return request.SESSION.get(USER_ID_KEY, None)
        
    else:
        raise ValueError(
            f"Unknown auth backend: '{backend}'. "
            f"Supported backends are: {', '.join(SUPPORTED_BACKENDS)}."
        )


def set_default_auth_backend(backend: str) -> None:
    """
    Set the process-wide default authentication backend.

    This affects all subsequent calls to `login`, `logout`, and their
    async equivalents when no explicit `backend` argument is passed.

    Args:
        backend: Either `"session"` or `"jwt"`.

    Raises:
        ValueError: If the given backend is not a supported identifier.

    Example:
    ``py
    from duck.contrib.auth import set_default_auth_backend

    set_default_auth_backend("jwt")
    ``
    """
    global DEFAULT_AUTH_BACKEND

    if backend not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"Unknown auth backend: '{backend}'. "
            f"Supported backends are: {', '.join(SUPPORTED_BACKENDS)}."
        )

    # Update the module-level default
    DEFAULT_AUTH_BACKEND = backend


def authenticate(
    request: HttpRequest,
    username: str | None = None,
    password: str | None = None,
    *,
    explicit_username: bool = False,
    attach_user_to_request: bool = True,
    **fields: str,
) -> Any:
    """
    Verify credentials against the User model and return the user if valid.

    Identify the user with exactly one of: `username` (looked up by the
    model's `USERNAME_FIELD`, or by the field literally named `username`
    when `explicit_username` is true), or a single explicit field passed as
    a keyword argument, e.g. `email="brian@example.com"`. Then verifies the
    password using Django's hasher. Does not touch the session or any auth
    state — that is `login`'s responsibility.

    Args:
        request:
            The Duck request object.
        
        username:
            The value to look up. Matched against `USERNAME_FIELD`, or
            against the `username` field when `explicit_username` is true.
            Cannot be combined with an explicit field.
            
        password:
            The plain-text password to verify.
            
        explicit_username:
            If true, look `username` up using the model's
            `username` field instead of `USERNAME_FIELD`.
        
        attach_user_to_request:
            Whether to attach user instance to the request object. Defaults to True.
            
        **fields:
            A single explicit lookup, e.g. `email="brian@example.com"`.
            The field must be a unique field on the User model.

    Returns:
        The matching User instance on success.

    Raises:
        ValueError:
            If `password` is missing, if no identifier or more than
            one identifier is given, if `explicit_username` is set without
            `username`, or if the field does not exist or is not unique.
        
        AuthenticationError:
            If the user does not exist, is inactive, or the
            password does not match.

    Example:
    ``py
    user = authenticate(request, "brian_or_brian@gmail.com", "secret")
    user = authenticate(request, "brian", "secret", explicit_username=True)
    user = authenticate(request, password="secret", email="brian@example.com")
    login(request, user)
    ``
    """
    if password is None:
        raise ValueError("'password' is required.")

    User = get_user_model()

    # The flag only changes how 'username' is resolved, so it needs a value
    if explicit_username and username is None:
        raise ValueError("'explicit_username' requires 'username' to be provided.")

    # Enforce a single identifier: the implicit username or one explicit field
    if username is not None and fields:
        raise ValueError("Provide either 'username' or an explicit field, not both.")

    if username is not None:
        lookup_field = "username" if explicit_username else User.USERNAME_FIELD
        value = username
    
    elif len(fields) == 1:
        lookup_field, value = next(iter(fields.items()))
    
    else:
        raise ValueError(
            "Provide exactly one identifier: 'username' or a single explicit field."
        )

    # Reject unknown or non-unique fields to avoid ambiguous or unsafe lookups
    try:
        model_field = User._meta.get_field(lookup_field)
    except FieldDoesNotExist as exc:
        raise ValueError(f"Invalid lookup field: {lookup_field!r}") from exc

    if not getattr(model_field, "unique", False):
        raise ValueError(f"Lookup field {lookup_field!r} must be unique.")

    try:
        # Fetch user by the explicit field, or the model's primary lookup field
        user = User.objects.get(**{lookup_field: value})
    
    except User.DoesNotExist as exc:
        # Constant-time fallback to prevent user enumeration via timing
        django_check_password(password, "!")
        raise AuthenticationError("Authentication failed: invalid credentials.") from exc

    # Reject inactive accounts before touching the password
    if not getattr(user, "is_active", True):
        raise AuthenticationError("Authentication failed: account is inactive.")

    if not django_check_password(password, user.password):
        raise AuthenticationError("Authentication failed: invalid credentials.")

    if attach_user_to_request:
        request.user = user

    return user


def login(
    request: HttpRequest,
    user: Any | None = None,
    user_id: str | int | None = None,
    backend: str | None = None,
) -> None:
    """
    Log in an authenticated user using the configured authentication backend.

    Either `user` or `user_id` must be provided, but not both. When `user`
    is provided, its `pk` attribute is used as the authenticated identity.
    When `user_id` is provided, it is used directly, which is useful for fast
    logins where the user identity is already known.

    For the `session` backend, the user ID and backend name are stored in
    `request.SESSION`. For the `jwt` backend, the same values are stored in
    `request.JWT`.

    Args:
        request: The Duck request object.
        user: Authenticated user instance returned by `authenticate`.
        user_id: Authenticated user's unique ID.
        backend: Authentication backend to use. Supported values are
            `"session"` and `"jwt"`. Defaults to `DEFAULT_AUTH_BACKEND`.

    Raises:
        AuthenticationError: If neither `user` nor `user_id` is provided,
            if both are provided, if `user` has no valid `pk`, or if
            `user_id` is invalid.
        ValueError: If an unsupported backend name is provided.

    Example 1:
    ``py
    user = authenticate(request, "brian@example.com", "secret")
    login(request, user=user)
    ``
    
    Example 2:
    ``py
    user_id = 1 # If user id is already known.
    login(request, user_id=user_id)
    ``
    """
    if user is None and user_id is None:
        raise AuthenticationError(
            "Cannot log in without a user identity. "
            "Provide either 'user' or 'user_id'."
        )

    if user is not None and user_id is not None:
        raise AuthenticationError(
            "Cannot log in with both 'user' and 'user_id'. "
            "Provide only one identity source."
        )

    # Resolve user ID from the user object.
    if user is not None:
        user_id = getattr(user, "pk", None)

        if user_id is None:
            raise AuthenticationError(
                "Cannot log in an anonymous or unsaved user because "
                "the user object has no valid 'pk'."
            )

    # Validate explicit or resolved user ID.
    if isinstance(user_id, bool) or not isinstance(user_id, (str, int)):
        raise AuthenticationError(
            "Invalid user_id. Expected a non-empty string or integer."
        )

    if isinstance(user_id, str) and not user_id.strip():
        raise AuthenticationError(
            "Invalid user_id. Expected a non-empty string or integer."
        )

    resolved = backend or DEFAULT_AUTH_BACKEND
    user_id = str(user_id)
    
    if resolved not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"Unknown auth backend: {resolved!r}. "
            f"Supported backends are: {', '.join(sorted(SUPPORTED_BACKENDS))}."
        )

    # Attach the fresh user, or clear any stale one so it is refetched
    request.user = user
    
    if resolved == "session":
        # Write identity into the session store.
        request.SESSION[USER_ID_KEY] = user_id
        request.SESSION[BACKEND_KEY] = resolved
        return

    if resolved == "jwt":
        # Write identity into the JWT store.
        request.JWT[USER_ID_KEY] = user_id
        request.JWT[BACKEND_KEY] = resolved
        return


def logout(request: HttpRequest, backend: str | None = None) -> None:
    """
    Clear the current user's auth state from the request.

    For the session backend the entire session is flushed. For the JWT
    backend the JWT store is cleared. JWT is stateless, so token
    invalidation on the client side (discarding the token) is still
    the caller's responsibility. `request.user` is also cleared.

    Args:
        request: The Duck request object.
        backend: Either `"session"` or `"jwt"`. Defaults to the value
            set by `set_default_auth_backend()` (initially `"session"`).

    Raises:
        ValueError: If an unsupported backend name is given.

    Example:
    ``python
    logout(request)
    ``
    """
    resolved = backend or DEFAULT_AUTH_BACKEND

    if resolved == "session":
        # Flush the entire session, not just the auth keys
        request.SESSION.clear()
        request.user = None
        return

    if resolved == "jwt":
        request.JWT.clear()
        request.user = None
        return

    raise ValueError(
        f"Unknown auth backend: '{resolved}'. "
        f"Supported backends are: {', '.join(SUPPORTED_BACKENDS)}."
    )


def get_user(
    request: HttpRequest,
    backend: str | None = None,
    attach_user_to_request: bool = True,
    refetch: bool = False,
) -> Any | None:
    """
    Resolve the currently authenticated user.

    The user identity is read from the selected authentication backend and
    resolved against the configured Django User model. Inactive or
    unauthenticated users resolve to `None`.

    Args:
        request: The Duck request object.
        backend: Authentication backend to use. Supported values are `"session"` and `"jwt"`. Defaults to `DEFAULT_AUTH_BACKEND`.
        attach_user_to_request: Whether to user instance to the HttpRequest. Defaults to True.
        refetch: Whether to do a refetch from DB if the `HttpRequest.user` is already populated. Defaults to False.
        
    Returns:
        The authenticated User instance if a valid identity exists, otherwise
        `None`.

    Raises:
        ValueError: If an unsupported backend name is provided.

    Example:
        ``py
        user = get_user(request)

        if user:
            print(f"Logged in as {user}")
        ``
    """
    resolved = backend or DEFAULT_AUTH_BACKEND

    if resolved == "session":
        return get_user_from_session(request, attach_user_to_request=attach_user_to_request, refetch=refetch)

    if resolved == "jwt":
        return get_user_from_jwt(request, attach_user_to_request=attach_user_to_request, refetch=refetch)

    raise ValueError(
        f"Unknown auth backend: {resolved!r}. "
        f"Supported backends are: {', '.join(SUPPORTED_BACKENDS)}."
    )


def get_user_from_session(
    request: HttpRequest,
    attach_user_to_request: bool = True,
    refetch: bool = False,
) -> Any | None:
    """
    Resolve the currently logged-in user from the session.

    Args:
        request: The Duck request object.
        attach_user_to_request: Whether to user instance to the HttpRequest. Defaults to True.
        refetch: Whether to do a refetch from DB if the `HttpRequest.user` is already populated. Defaults to False.

    Returns:
        The User instance if a valid session entry exists, otherwise `None`.

    Example:
    
    ``py
    user = get_user_from_session(request)

    if user:
        print(f"Logged in as {user}")
    ``
    """
    return _resolve_user(request, "session", attach_user_to_request, refetch)


def get_user_from_jwt(
    request: HttpRequest,
    attach_user_to_request: bool = True,
    refetch: bool = False,
) -> Any | None:
    """
    Resolve the currently authenticated user from the JWT store.

    Reads the user id written by `login` from `request.JWT`. Returns
    `None` if the entry is absent or the referenced user no longer exists.

    Args:
        request: The Duck request object.
        attach_user_to_request: Whether to user instance to the HttpRequest. Defaults to True.
        refetch: Whether to do a refetch from DB if the `HttpRequest.user` is already populated. Defaults to False.

    Returns:
        The User instance if a valid JWT entry exists, otherwise `None`.

    Example:
    
    ``py
    user = get_user_from_jwt(request)

    if user:
        print(f"JWT user: {user}")
    ``
    """
    return _resolve_user(request, "jwt", attach_user_to_request, refetch)


def is_authenticated(request: HttpRequest, backend: str | None = None) -> bool:
    """
    Returns True if the request has a valid, active, authenticated user.
    Resolves the user (a DB read unless already attached to the request).

    Args:
        request: The Duck request object.
        backend: Authentication backend to use. Defaults to `DEFAULT_AUTH_BACKEND`.
    """
    return _user_is_authenticated(get_user(request, backend=backend))


# Async API

async def async_get_user_id(request: HttpRequest, backend: str | None = None):
    """
    Asynchronously returns the user ID from a supported backend.
    """
    return await ensure_async(get_user_id)(request, backend)


async def async_authenticate(
    request: HttpRequest,
    username: str | None = None,
    password: str | None = None,
    *,
    explicit_username: bool = False,
    attach_user_to_request: bool = True,
    **fields: str,
) -> Any:
    """
    Async version of `authenticate`.

    Wraps the sync ORM calls via `ensure_async` so the event loop is
    never blocked.
    
    Args:
        request:
            The Duck request object.
        
        username:
            The value to look up. Matched against `USERNAME_FIELD`, or
            against the `username` field when `explicit_username` is true.
            Cannot be combined with an explicit field.
            
        password:
            The plain-text password to verify.
            
        explicit_username:
            If true, look `username` up using the model's
            `username` field instead of `USERNAME_FIELD`.
        
        attach_user_to_request:
            Whether to attach user instance to the request object. Defaults to True.
            
        **fields:
            A single explicit lookup, e.g. `email="brian@example.com"`.
            The field must be a unique field on the User model.

    Returns:
        The matching User instance on success.

    Raises:
        ValueError:
            If `password` is missing, if no identifier or more than
            one identifier is given, if `explicit_username` is set without
            `username`, or if the field does not exist or is not unique.
        
        AuthenticationError:
            If the user does not exist, is inactive, or the
            password does not match.

    Example:
    ``py
    user = authenticate(request, "brian_or_brian@gmail.com", "secret")
    user = authenticate(request, "brian", "secret", explicit_username=True)
    user = authenticate(request, password="secret", email="brian@example.com")
    login(request, user)
    ``
    """
    return await ensure_async(authenticate)(
        request,
        username,
        password,
        explicit_username=explicit_username,
        attach_user_to_request=attach_user_to_request,
        **fields,
    )


async def async_login(
    request: HttpRequest,
    user: Any | None = None,
    user_id: str | int | None = None,
    backend: str | None = None,
) -> None:
    """
    Asynchronously log in an authenticated user using the configured authentication backend.

    Either `user` or `user_id` must be provided, but not both. When `user`
    is provided, its `pk` attribute is used as the authenticated identity.
    When `user_id` is provided, it is used directly, which is useful for fast
    logins where the user identity is already known.

    For the `session` backend, the user ID and backend name are stored in
    `request.SESSION`. For the `jwt` backend, the same values are stored in
    `request.JWT`.

    Args:
        request: The Duck request object.
        user: Authenticated user instance returned by `authenticate`.
        user_id: Authenticated user's unique ID.
        backend: Authentication backend to use. Supported values are
            `"session"` and `"jwt"`. Defaults to `DEFAULT_AUTH_BACKEND`.

    Raises:
        AuthenticationError: If neither `user` nor `user_id` is provided,
            if both are provided, if `user` has no valid `pk`, or if
            `user_id` is invalid.
        ValueError: If an unsupported backend name is provided.

    Example 1:
    ``py
    user = authenticate(request, "brian@example.com", "secret")
    login(request, user=user)
    ``
    
    Example 2:
    ``py
    user_id = 1 # If user id is already known.
    login(request, user_id=user_id)
    ``
    """
    await ensure_async(login)(request, user, user_id, backend)


async def async_logout(request: HttpRequest, backend: str | None = None) -> None:
    """
    Async version of `logout`.

    Args:
        request: The Duck request object.
        backend: Either `"session"` or `"jwt"`. Defaults to the value
            set by `set_default_auth_backend()` (initially `"session"`).

    Raises:
        ValueError: Propagated from `logout`.
    """
    await ensure_async(logout)(request, backend)


async def async_get_user(
    request: HttpRequest,
    backend: str | None = None,
    attach_user_to_request: bool = True,
    refetch: bool = False,
) -> Any | None:
    """
    Async version of `get_user`.

    Resolves the currently authenticated user using the selected
    authentication backend without blocking the event loop.

    Args:
        request: The Duck request object.
        backend: Authentication backend to use. Supported values are `"session"` and `"jwt"`. Defaults to `DEFAULT_AUTH_BACKEND`.
        attach_user_to_request: Whether to user instance to the HttpRequest. Defaults to True.
        refetch: Whether to do a refetch from DB if the `HttpRequest.user` is already populated. Defaults to False.
        
    Returns:
        The authenticated User instance if a valid identity exists, otherwise
        `None`.

    Raises:
        ValueError: Propagated from `get_user` if an unsupported backend
            name is provided.

    Example:
        ``py
        user = await async_get_user(request)

        if user:
            print(f"Logged in as {user}")
        ``
    """
    return await ensure_async(get_user)(request, backend, attach_user_to_request=attach_user_to_request, refetch=refetch)
    

async def async_get_user_from_session(
    request: HttpRequest,
    attach_user_to_request: bool = True,
    refetch: bool = False,
) -> Any | None:
    """
    Async version of `get_user_from_session`.

    Args:
        request: The Duck request object.
        attach_user_to_request: Whether to user instance to the HttpRequest. Defaults to True.
        refetch: Whether to do a refetch from DB if the `HttpRequest.user` is already populated. Defaults to False.
        
    Returns:
        The User instance if a valid session exists, otherwise `None`.
    """
    return await ensure_async(get_user_from_session)(request, attach_user_to_request=attach_user_to_request, refetch=refetch)


async def async_get_user_from_jwt(
    request: HttpRequest,
    attach_user_to_request: bool = True,
    refetch: bool = False,
) -> Any | None:
    """
    Async version of `get_user_from_jwt`.

    Args:
        request: The Duck request object.
        attach_user_to_request: Whether to user instance to the HttpRequest. Defaults to True.
        refetch: Whether to do a refetch from DB if the `HttpRequest.user` is already populated. Defaults to False.     

    Returns:
        The User instance if a valid JWT entry exists, otherwise `None`.
    """
    return await ensure_async(get_user_from_jwt)(request, attach_user_to_request=attach_user_to_request, refetch=refetch)


async def async_is_authenticated(request: HttpRequest, backend: str | None = None) -> bool:
    """
    Async version of `is_authenticated`.
    """
    return await ensure_async(is_authenticated)(request, backend)

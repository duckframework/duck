# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

--

## Unrealeased

### Added

- Added `failsafe` argumnt to funcs `static` and `media` of `duck.shortcuts` module.

---

## [2.5.0] - December 18, 2026

### Added

- Added decorator `prefetch_user` to `duck.contrib.auth.decorators` module. It tries to fetch and attach user object to HTTP request. You can use it on views that require optional user object.
- Added function `server_domain` to `duck.shortcuts` module - this makes it easy to resolve the server domain.
- Module `duck.utils.ipc` now support pipe usage for inter-process communication. It provides a simple interface for creating, reading from, and writing to named pipes (FIFOs) in a cross-platform manner.
- You can now run automations in a separate process by setting `RUN_AUTOMATIONS_IN_NEW_PROCESS` to `True` in your settings. This allows for better isolation and resource management of automation tasks.
- First step towards Duck's own ORM which will  use sqlalchemy under the hood.
- `duck collectstatic` now asynchronous and you can disable this by running `duck collectstatic --no-async`
- Added `duck.utils.memory` module for memory tracking, inspection and profiling utility for Python applications.
- Added support for app supervision. By default, app is started in supervisor.
- Added support for custom caching backend in `duck.utils.fileio`.

### Changed

- Improved functions `static` and `media` within `duck.shortcuts` module to use storage backends for resolving URLs.
- Improved Duck's Welcome page with a more modern and user-friendly design, including better navigation and clearer information about the framework.
- Moved the starting of background task managers to new module `duck.app.background` and removed `App.start_background_workers` as it is refactored to `duck.app.background.start_task_managers`.
- `AutomationsDispatcher` nolonger accept `appliaction` argument, it's redundant and won't be able to be resolved nicely if automations are run in a new process.
- `PersistentFileUpload` now saves automatically to mediafiles storage backend when `save()` or `async_save` is called and it even supports progress reporting when `onprogress` argument is provided.
- Command `duck collectstatic` now collect staticfiles directly to configured storage backend.
- Added `LocalStorage`, `S3Storage`, `CloudflareR2Storage` as storage backends at `duck.contrib.storage.backends`. All these have ability to report progress when saving data e.g, `0, ..., 40%, ..., 100%`.
- `Blueprints` now support absolute/external static and template directories.
- Changed default `Dashboard` blueprint name from `dashboard` to `duck-dashboard`.
- `authenticate` now accepts a single explicit lookup field as a keyword (e.g. `email="..."`) and a keyword-only `explicit_username` flag to look up by the `username` field instead of `USERNAME_FIELD`; combining multiple identifiers raises `ValueError`.

### Fixed

- Improved and fixed auth bugs (better and secure authentication).
- Fixed security bug in lively naviagation which reused `request.user` object thus letting external updates (like update in admin dashboard) propagate on hard refresh rather than immediately.
- Fixed `FileInput` component bugs.
- Fixed bug in `duck.contrib.sync.smart_async` which created unused event loops.
- Fixed `FileInput` component having a `Clickable` subclass which caused an error.

---

## [2.4.0] - October 27, 2026

### Added

- Added method `set_webmanifest` to the `Page` component.
- Added `duck native` command for management of native apps.
- Added `ensure_browser_state_synced` to Lively WebSocket to easily and securely sync cookies, etc with the browser.
- Added support for excluding extensions e.g., `Button(exclude_extensions=[HighlightExtension])`
- Added new HTML component extensions at `duck.html.components.extensions.clickable`. Extensions include `RippleExtension` and `HighlightExtension`.
- Added `LinkButton` component to `duck.html.components.link`. 
- Added `IconButton` component to `duck.html.components.icon`.
- Added `register_default_extension` to `duck.html.components.extensions` module, you can now register an extension globally by component class.
- `read_chunked()`, `write_chunked()` and their async counterparts `async_read_chunked()`, `async_write_chunked()` helpers.
- First stage towards `Duck Native`. 
- File `duck.toml` now supports packages with versions.
- Added argument `failsafe` to `duck.utils.email.collection.collect_email`. This logs the exception but doesn't really raise it.
- Added `Spacemail` provider to `duck.utils.email` module for easy sending of emails through spacemail.
- Added `duck.html.html_minify` module and enabled html minify by default for HTML components that accept inner HTML.
- Added HTML components `text` property support newline character `\n`, this will be rendered as `<b>` element as HTML.
- `Select` component's `options` prop now accepts a `tuple`/`list` of values (in addition to the existing mapping form), rendering each as an `<option>` with matching `value`/label.
- `FileIOStream.etag` and `FileIOStream.last_modified` — derived from `st_size`/`st_mtime_ns` via a single `os.stat()` call, letting HTTP responses expose stable cache validators without reading file content.
- Conditional request handling (`If-None-Match`, `If-Modified-Since`) with automatic `304 Not Modified` downgrading for cacheable `GET`/`HEAD` responses, using the new `FileIOStream` validators.
- `If-Range` support for byte-range (`Range`) requests — a range is only honored when it matches the resource's current strong `ETag` (or `Last-Modified` as fallback); otherwise the full resource is served, preventing corrupted partial downloads against a changed file.

### Changed

Component JS, CSS, and HTML minification is now enabled by default only in production mode. Configure `COMPONENTS_MINIFY_JS`, `COMPONENTS_MINIFY_CSS`, and `COMPONENTS_MINIFY_HTML` in your settings file to control minification. To force minification in debug mode, use the `COMPONENTS_FORCE_` prefix, e.g., `COMPONENTS_FORCE_MINIFY_JS`.
- All page components automatically refresh when they expire or are no longer registered, ensuring pages always serve fresh, up-to-date content.
- All clickable components are now automatically extended with the `HighlightExtension`.
- Refactored the `Code` component to `CodeBlock` and added support for `filename` and `collapsible` arguments.
- Changed HTML components `add_to_registry` to be not strict about `request` for ownership assignment. If not provided, the error will lazily be flagged on `Lively` event dispatch.
- Improved `Footer` component positioning for mobile responsiveness and improved the whole footer UI logic.
- Changed `FileIOStream` to use `os.stat(...).mtime_ns` instead of `os.stat(...).mtime` for caching modification timestamp.

## Fixed 

- Fixed bug in django storage setup which made changes on django side propagate to duck storage object thus resulting in duck static urls involve `/x-static` instead of `/static`.
- Fixed infinite `session expired` states upon components/page auto recovery.
- Fixed issues scrolling to element for Lively navigation of URLs with hashes.
- `FileIOStream.read()` / `AsyncFileIOStream.read()` now honor the requested `size`. Reads larger than `chunk_size` are collected chunk by chunk until `size` bytes or EOF. Previously they returned at most one chunk, and that short result was cached under the full-size key.
- `FileIOStream.write()` / `AsyncFileIOStream.write()` now write in `chunk_size` pieces until all data is written. The cache is patched and `on_write` hooks fire with the bytes actually written, so a short write can no longer leave the cache holding data that never reached the file.
- A write that fails after some chunks were written now returns the partial byte count, so stream position and cache stay accurate. A failure on the first chunk still raises `OSError`.
- Negative `size` values now read the whole file, matching Python's file API. Previously only `-1` did.
- Fixed MCPView's `run()` bug.
- Fixed `BasicExtension` linebreak replace bug in property `inner_html` setter.
- Fixed `StreamingRangeHttpResponse` not correctly parsing range header - leading to slightly wrong data.

---

## [2.3.2] - September 9, 2026

### Added

- Added argument `consent` to `Page.add_google_analytics` for enabling G4 consent mode.
- Added `duck.html.components.theme` for better theming.
- Added autominify capability to `Script` & `Style` components.

### Changed

- HTML components `style` or `props` now accept boolean values - if True, prop will be added else It wont be added at all.
- Made all builtin components themeable by default.
- Preserved scroll-to-hash-element behavior during partial (patch-based) reloads, matching native full-page navigation.
- Fixed `Connection restored` snackbar to only fire after a genuine network drop, not a server-initiated idle-timeout close.

### Fixed

- **Security:** closed a WebSocket authorization gap in the Lively Component System that let one connected client trigger event handlers on and read state from another user's live component; root UIDs are now cryptographically random and no longer usable across connections without authorization. Thanks to [**@jankesec**](https://github.com/jankesec) & [**@2REBCat**](https://github.com/2REBCat) for responsibly disclosing this critical vulnerability (GHSA-2xr9-r4w3-jx36) 🙏
- Fixed HttpRequest's `extract_url_queries` decoding `+` as a literal plus instead of a space, which caused blank filter selections (e.g. `location=+`) to be treated as real search values and match nothing.
- SVGs are now correctly created in the SVG namespace on partial page navigation.
- Explicit HTML component props/style now take precedence over those defined in `on_create()`.

---

## [2.3.1] - August 18, 2026

### Fixed

- Small bug fixes to `LivelyComponentSystem`.

## [2.3.0] - August 18, 2026

### Added

- Added `Content Type` and `Content Length` fields in request logs.
- Added `duck.html.components.lively_utils.file_request` for fetching file uploads inside `Lively` event handlers without needing a separate upload logic.
- Added `duck.html.components.lively_utils` module for Lively specific operations.
- Added `duck.utils.readable` for human readable formatting utilities.
- Added `duck.http.response.LazyHttpResponse` for lazy loaded HTTP responses.
- Corrected HTTP `keep-alive` handling and updated the server default to `keep-alive`.
- Added settings `DATA_UPLOAD_MAX_SIZE` and `FILE_UPLOAD_MAX_SIZE` and they default to `100MB`
- Added `sync_now()`: diffs a descendant against its own checkpoint and sends only real changes, scoped to that component's subtree — unlike `update_now()`, which force-pushes a full patch unconditionally even on no-op state changes and can't target a nested component without touching its ancestor.
- Added `@login_required` decorator to `duck.contrib.auth.decorators` module.
- Added `@user_required` decorator to `duck.contrib.auth.decorators` module, resolving the full user model and attaching `request.user` before the view runs.
- Added `@condition_required` decorator to `duck.contrib.auth.decorators` module, gating access on an arbitrary sync or async predicate evaluated against `request`.
- Added `async_get_user_id` for better concurrency.
- Added "backend-aware" `duck.contrib.auth` helpers `get_user` and `async_get_user`.
- Improved `duck.utils.validation` helpers.- Prevented mixing `inner_html` and child components to avoid inconsistent UI state during Lively updates.
- Improved state restoration so HTML components are now automatically synchronized with the client after their state is restored. Users no longer need to manually call `ws.update_now()` after restoring a component's state; simply restore the state on the component itself and Duck will handle the required client update automatically.
- Added adaptive load-based scaling to `TransactionThreadPool`'s general-thread freeing, replacing the fixed-percentage strategy with an EWMA load estimate (`load_estimate`), configurable via `headroom_factor`, `idle_grace_period`, `max_free_per_cycle`, and `load_check_interval`.
- Added `duck sync`, a dependency synchronization system that reads project dependencies from `duck.toml`, detects the current environment, resolves the appropriate package manager, and installs missing Python and system dependencies automatically.
- If no `description` is provided in MCP decorators (e.g. `@tool()`), a short summary is automatically extracted from the function's docstring and used as the tool description.
- Added `@cache` and `@async_cache` decorators to `duck.utils.caching.CacheBase`.
- You can now declaratively bind events to HTML components using the `event_handlers` argument (e.g. `Button(event_handlers=[{"click": on_button_click, **extra_kwargs}])`); for document-level events such as `DOMContentLoaded`, use the `document_event_handlers` argument on `Page` with the same event configuration format.
- Added automatic process naming ("duck-server[project_name]") with normalized project names for easier process identification and monitoring.

### Changed

- Simplified `View.run` to accept `request, **kwargs` by default to match the default function convention.
- Changed the "duck monitor" argument from "--duck-process" to "--process" for simplicity and consistency.
- `TransactionThreadPool`'s `general_threads_free_level` now defaults to `None`, using the new adaptive freeing strategy; set it to an int to keep the original fixed-percentage behavior.
- `window.LIVELY_APPLICATION.createDuckEvent` now supports a `raw` argument. When `true`, Duck skips its default event processing (e.g. extracting `value` from a `button`) and passes the `detail` argument directly to Python event handler instead.

### Fixed

- Fixed Path Traversal in `duck.utils.urlcrack.URL.normalize_url`, thanks to [EQSTLab](https://github.com/EQSTLab).
- Fixed text color issue on snackber when `glacier` variant is used.
- Fixed some MCP bug resulting in generating mcp registry.
- Command `duck monitor` not formatting output data correctly causing ValueError.

---

## [2.2.0] - July 15, 2026

### Added

- Added the `UnsupportedBrowserBanner` component to the `duck.html.components.unsupported_browser` module.
- Added the `glacier` variant to the `Snackbar` component, providing a modern frosted-glass appearance.
- Added `set_header_if_absent` to the `Response` object.
- Added `duck.contrib.mcp` for MCP communications.
- Added a `reverse` argument to `VDomNode` to control patch application order. `Page` components now apply patches in reverse order, ensuring the `body` is patched before the `head`.

### Changed

- Updated the `Snackbar` and `Progress` components to support dynamic color updates after initialization.
- Updated `lively.js` and `lively.min.js` to support the new page progress bar and snackbar behavior.
- Simplified the `Page` component implementation.
- Refined Lively's WebSocket connection notifications to display only meaningful status changes, removing the initial **"Connected"** toast.
- Updated `Page` methods such as `set_author`, `set_canonical`, `set_pagination`, and `set_json_ld` to allow multiple invocations without raising `ComponentAttributeProtection` error, making them safe to update or override throughout the page lifecycle.

### Fixed

- Fixed several issues related to snackbar state synchronization and dynamic updates.
- Fixed and refined the `response_finalizer` module.
- Fixed Lively DOM Mutation warning showing in non DEBUG mode.

---

## [2.1.0] - June 20, 2026

### Added

- Added `is_valid_host` to the `duck.utils.net` module.
- Added two built-in template tags and one filter:
  - `smart_truncate`
  - `expand_exception`
  - `to_spaced_camel_case`
  `smart_truncate` and `to_spaced_camel_case` are powered by utilities from the `duck.utils.string` module.

- Improved default blueprint scaffolding:
  - New blueprints now include a `ui/` directory by default.
  - `views.py` is generated automatically.
  - Static assets are automatically discovered from `ui/static/`.
  - Templates are automatically discovered from `ui/templates/`.

- Added a built-in Dashboard blueprint for monitoring and managing Duck applications, including:
  - Request and response metrics
  - Latency tracking
  - Error reporting
  - Route inspection
  - Log monitoring
  - Real-time server state monitoring
  
- Added support for log handlers in the `duck.logging.handler` module, enabling custom integrations and actions to be executed whenever log messages are emitted.
- Added a built-in Dashboard accessible via the `/dashboard` route, providing visibility into:
  - Requests and responses
  - Errors and exceptions
  - Logs and routes
  - Performance metrics
  - Server diagnostics
  
- Added support for the `ENABLE_DASHBOARD` setting, allowing the Dashboard to be enabled or disabled without manual blueprint registration.
- Added `DASHBOARD_USERNAME` and `DASHBOARD_PWD` settings for securing Dashboard access during development and debugging.
- Added `get_user_id` to `duck.contrib.auth` for efficiently retrieving the authenticated user's ID from supported authentication backends such as `jwt` and `session`, avoiding the overhead of loading the full user object when only the identifier is required.
- Added the `duck.security` package for security-related utilities.
- Added a `user_id` argument to `duck.contrib.auth.login` and `duck.contrib.auth.async_login`, enabling fast authentication when the user ID is already known.
- Added a `force_reparent` argument to `InnerHtmlComponent.add_child` and `InnerHtmlComponent.add_children` that automatically detaches a component from any existing parent and component tree before reattaching it. This is useful when reusing components that were temporarily attached elsewhere during construction.
- Added `remove_ansi_escape_codes_str` to the `duck.utils.ansi` module.
- Added the `duck.security.passwords` module for password strength validation and security checks.

### Changed

- Renamed `duck.etc.apps` to `duck.etc.blueprints` to better reflect its purpose.
- Renamed the built-in blueprint:
  
  ```python
  duck.etc.apps.defaultsite.blueprint.Ducksite
  ```
  
  to:
  
  ```python
  duck.etc.blueprints.welcome.blueprint.Welcome
  ```

- Removed `simple_response` from `duck.contrib.responses`.
- Renamed `template_response` to `make_response` for improved clarity and consistency.
- Added `async_make_response` as the asynchronous equivalent of `make_response`.
- Refined middleware implementations and improved middleware debugging messages.
- Modernized Duck's default pages and error pages with a cleaner, more polished user experience.
- Simplified and reduced complexity within `duck.contrib.responses.errors`.
- Dashboard functionality is now only enabled when securely configured.
- Moved the `duck.ansi` module to `duck.utils.ansi`.
- Added `https://fonts.googleapis.com` and `https://fonts.gstatic.com` to the default Content Security Policy (CSP) rules.
- `duck.utils.fileio.FileIOStream` now caches read and write operations to improve performance during repeated access.

### Fixed

- Fixed various issues related to blueprint generation and resource discovery.
- Fixed inconsistencies in default blueprint structure and automatic asset resolution.
- Fixed middleware `process_response` hooks not executing for error responses. `process_response` is now always executed whenever a request object is available.
- Fixed `InnerHtmlComponent.add_children` to iterate over a copy of the provided children collection, preventing issues caused by mutations during iteration.
- Fixed several subtle bugs in `duck.utils.xsocket`.
- Fixed an issue with the `duck collectstatic` command.

---

## [2.0.0] - June 8, 2026

### Added

- Added `static_filepath` and `media_filepath` helpers to the `duck.shortcuts` module.
- Added an `absolute` argument to the `media` and `static` shortcut functions.
- Added a `log_results` argument to the `exec_time` and `async_exec_time` decorators in `duck.utils.performance`.
- Added support for `selected` and `value` keyword arguments to the `Option` HTML/Lively component and improved the `Select` component.
- Added `update_now()` to `LivelyWebsocketView`, allowing immediate synchronization of component state with the client during event execution.
- Added automatic session persistence for Lively events when session data is modified.
- Added the `set_meta()` method to the `Page` component.
- Added the `csrf_exempt` decorator to `duck.views`.
- Introduced a cleaner application architecture where all applications inherit from `duck.app.base.BaseApp`.
- Added a `server_url` argument to `BaseApp` for improved reverse-proxy and deployment support.
- Added support for application events through the `events` argument on core applications from `duck.apps`.
- Added first-class JWT support, modeled after Duck's session system. JWT payloads can now be accessed and modified directly using syntax such as:

  ```python
  request.JWT["key"] = value
  ```

- Added authentication utilities to `duck.contrib.auth`:
  - `authenticate`
  - `login`
  - `logout`
  - `get_user_from_session`
  - `get_user_from_jwt`
- Added `JWTMiddleware` to Duck's default middleware stack.
- Added encrypted cache support through `duck.utils.caching.encrypted`.

### Changed

- Refactored the `static` and `media` helpers to support external URLs in addition to internal assets.
- Refined AI guidelines in the [`ai/`](./ai/) directory.
- Made `duck.http.middlewares.contrib.WWWRedirectMiddleware` optional and removed it from the default middleware configuration.
- Renamed `SessionStore.create()` to `assign_new_session_key()` for improved clarity.
- Made request sessions lazily loaded on first access or modification.
- Renamed `_extract_and_process_request_data()` to `_set_request_fields()`.
- Renamed `duck.utils.port_recorder` to `duck.utils.port_registry` and fully refactored its internals.
- Improved and refined the `ssl-gen` command.
- Improved `SessionStorageConnector` shutdown performance by executing storage cleanup operations in background threads.
- Improved and refined the `duck.app.microapp` module.
- Renamed the `FORCE_HTTPS` setting to `HTTPS_REDIRECT`.
- Improved the `App` API and internal application lifecycle.
- Removed default self-signed certificate generation settings; certificate generation is now entirely optional.
- Reduced the default `DJANGO_SERVER_WAIT_TIME` to 1 second.
- Improved how Lively synchronizes SESSION, JWT, and other server-side state after mutations. Synchronization now uses a secure server-issued flow that updates credentials through a protected `fetch()` request while preserving support for `HttpOnly` cookies.
- Improved session storage security.

### Fixed

- Fixed a Lively navigation issue when navigating from URLs containing fragments (e.g. `https://duckframework.com#section`) to internal routes.

---

## [1.0.2] - March 6, 2026

### Added

- Added minor features and quality-of-life improvements.

### Changed

- Refactored various parts of the codebase to improve maintainability.

### Fixed

- Fixed several minor bugs and stability issues.

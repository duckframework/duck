"""
Lively Component System WebSocket implementation.
"""
import asyncio
import secrets
import msgpack

from typing import (
    List,
    Set,
    Dict,
    Union,
    Any,
    Optional,
    Iterable,
    Callable,
)

from duck.settings import SETTINGS
from duck.logging import logger
from duck.http.request import HttpRequest
from duck.http.response import HttpResponse
from duck.http.core.handler import ResponseHandler
from duck.utils.asyncio import create_task
from duck.contrib.sync import ensure_async
from duck.contrib.websockets import (
    WebSocketView,
    OpCode,
    CloseCode,
)
from duck.html.components.core.sync import (
    sync_now,
    track_sync_now_checkpoints
)
from duck.html.components.core.force_update import (
    ForceUpdate,
    ForceUpdateError,
    check_force_updates,
    update_now,
    track_update_now_force_updates,
)
from duck.html.components.core.opcodes import EventOpCode, PatchCode
from duck.html.components.core.exceptions import (
    JavascriptExecutionError,
    JavascriptExecutionTimedOut,
    UnknownEventError,
)


def generate_uid(length: int = 6) -> str:
    """
    Generate a short unique ID for tracking JS execution results.
    """
    return secrets.token_urlsafe(length)[:length]


class LivelyWebSocketView(WebSocketView):
    """
    WebSocket view for handling communication between server-side HTML components
    and client-side via virtual DOM patching and JavaScript execution.
    """
    __slots__ = (
        "request",
        "execution_futures",
        "event_handler",
    )
    
    RECEIVE_TIMEOUT = 240 # Default is 120 (2 minutes)
    
    def __init__(self, request, **kwargs):
        super().__init__(request, **kwargs)
        self.execution_futures: Dict[str, asyncio.Future] = {}
        self.event_handler = EventHandler(self)
        
    @staticmethod
    def serialize_data(data: Any) -> bytes:
        """
        Serializes data using MessagePack.
        """
        return msgpack.packb(data, use_bin_type=True)

    @staticmethod
    def unserialize_data(data: bytes) -> Any:
        """
        Deserializes MessagePack-encoded binary data.
        """
        return msgpack.unpackb(data, raw=False)

    async def sync_now(self, component):
        """
        Diff a component against its last checkpoint and push the difference
        immediately. Scoped to component's own subtree only.
        """
        return await sync_now(self, component)
        
    async def update_now(self, component, updates: List[str], *args, **kwargs):
        """
        Syncs current updates to the client immediately regardless whether the state changed or not.
        
        Notes:
            This uses `ForceUpdate` logic.
        """
        return await update_now(component, updates, self, *args, **kwargs)
        
    async def send_data(self, data: Any):
        """
        Sends serialized data over the WebSocket.
        """
        data = self.serialize_data(data)
        await self.send_binary(data)
        
    async def send_patches(self, patches: List):
        """
        Sends virtual DOM patch instructions to the client.

        Args:
            patches (List): A list of patch operations.
        """
        payload = [EventOpCode.APPLY_PATCH, patches]
        await self.send_data(payload)

    async def execute_js(
        self,
        code: str,
        timeout: Union[int, float] = None,
        wait_for_result: bool = False,
    ) -> Optional[Any]:
        """
        Sends JavaScript code to the client for execution over WebSocket, optionally awaiting the result.
    
        Args:
            code (str): The JavaScript code to execute on the client.
            timeout (Union[int, float], optional): Maximum time (in seconds) to wait for a result.
            wait_for_result (bool): Whether to wait for the feedback that the JS code has been executed.
            
        Returns:
            Optional[Any]: The result returned by the client if `wait_for_result` is True, otherwise None.
    
        Raises:
            JavascriptExecutionError: If the future is cancelled, usually due to WebSocket disconnection or the client raised an exception.
            JavascriptExecutionTimedOut: If the result was not received within the specified timeout.
            ValueError: If user specified a timeout yet wait_for_result is set to False.
        """
        if SETTINGS['DEBUG']:
            # Strip all whitespace (spaces, tabs, newlines) for fast token matching.
            normalized_code = "".join((code or "").split()).lower()
            location_calls = (
                "window.location.href=",
                "location.href=",
                "window.location.replace(",
                "location.replace(",
                "window.location.assign(",
                "location.assign(",
                "window.location.reload(",
                "location.reload(",
            )
            if any(token in normalized_code for token in location_calls):
                logger.log(
                    "Detected window.location navigation during session save. "
                    "Consider using duckNavigate() or window.open() instead.",
                    level=logger.WARNING,
                )
        if not wait_for_result and timeout:
            raise ValueError("You specified a timeout yet wait_for_result is False. Set wait_for_result to True to wait for the specified timeout.") 
            
        # Generate random UID
        uid = generate_uid()
        
        payload = [
            EventOpCode.EXECUTE_JS,
            code,
            None,
            timeout,
            wait_for_result,
            uid
        ]
        
        if not wait_for_result:
            await self.send_data(payload)
            return None
    
        future = asyncio.get_event_loop().create_future()
        self.execution_futures[uid] = future
        
        # Send payload to the websocket
        await self.send_data(payload)
    
        try:
            # Wait for JS execution
            return await asyncio.wait_for(future, timeout)
        
        except asyncio.CancelledError:
            raise JavascriptExecutionError("Javascript execution failed because websocket has been disconnected")
        
        except asyncio.TimeoutError:
            raise JavascriptExecutionTimedOut(f"JavaScript execution timed out for uid '{uid}'.")
        
        finally:
            self.execution_futures.pop(uid, None)
            
    async def get_js_result(
        self,
        code: str,
        variable: str,
        timeout: Union[int, float, None] = None,
    ) -> Any:
        """
        Executes JavaScript on the client and retrieves the value of a specific variable.
    
        This is useful when the server needs to fetch a value or result produced by JS code
        after execution.
    
        Args:
            code (str): JavaScript code to execute.
            variable (str): The name of the variable whose value should be returned after execution.
            timeout (Union[int, float], optional): Maximum time (in seconds) to wait for the variable's value.
            
        Returns:
            Any: The value of the specified variable returned from the client.
    
        Raises:
            JavascriptExecutionError: If the future is cancelled, typically due to WebSocket disconnection or the client raised an exception.
            JavascriptExecutionTimedOut: If the result is not received within the specified timeout.
        """
        if SETTINGS['DEBUG']:
            # Strip all whitespace (spaces, tabs, newlines) for fast token matching.
            normalized_code = "".join((code or "").split()).lower()
            location_calls = (
                "window.location.href=",
                "location.href=",
                "window.location.replace(",
                "location.replace(",
                "window.location.assign(",
                "location.assign(",
                "window.location.reload(",
                "location.reload(",
            )
            if any(token in normalized_code for token in location_calls):
                logger.log(
                    "Detected window.location navigation during session save. "
                    "Consider using duckNavigate() or window.open() instead.",
                    level=logger.WARNING,
                )
        
        # Generate random UID
        uid = generate_uid()
        
        payload = [
            EventOpCode.EXECUTE_JS,
            code,
            variable,
            timeout, 
            True,
            uid,
        ]
        
        future = asyncio.get_event_loop().create_future()
        self.execution_futures[uid] = future
        
        # Send payload to the websocket.
        await self.send_data(payload)
    
        try:
            # Wait for JS execution result.
            return await asyncio.wait_for(future, timeout)
        
        except asyncio.CancelledError:
            raise JavascriptExecutionError("Javascript execution failed because websocket has been disconnected")
        
        except asyncio.TimeoutError:
            raise JavascriptExecutionTimedOut(f"Timed out waiting for JS result for uid '{uid}'.")
        
        finally:
            self.execution_futures.pop(uid, None)
                   
    async def on_open(self):
        """
        On open event.
        """
        self.bound_root_uids: Set[str] = set()
        
    async def on_close(self, frame):
        """
        On close event.
        """
        from duck.html.components.core.system import LivelyComponentSystem
        
        await super().on_close(frame)
        
        for future in self.execution_futures.values():
            if not future.done():
                future.cancel()
        
        for root_uid in self.bound_root_uids:
            LivelyComponentSystem.mark_disconnected(root_uid)
                    
    async def on_receive(self, data: bytes, opcode: int):
        """
        Handles incoming WebSocket data.

        Args:
            data (bytes): Message data.
            opcode (int): WebSocket frame opcode.
        """
        if opcode != OpCode.BINARY:
            await self.send_close(CloseCode.INVALID_DATA, reason="Expecting MessagePack binary data.")
            return # Invalid data type.

        try:
            data = self.unserialize_data(data)
        except Exception as e:
            await self.send_close(CloseCode.INVALID_DATA, reason=f"Failed to decode MessagePack data: {e}.")
            return # Invalid data received
            
        if not data or not isinstance(data, list):
            await self.send_close(CloseCode.INVALID_DATA, reason="Invalid message format.")
            return # Unrecognized data received.
        
        try:
            event_opcode = data[0] # Get event opcode
            await self.event_handler.dispatch(event_opcode, data[1:])
        
        except (IndexError, Exception) as e:
            if not isinstance(e, (asyncio.CancelledError)):
                if SETTINGS['DEBUG']:
                    logger.log("Error whilst handling lively operation for ws client: ", level=logger.WARNING)
                    logger.log_exception(e)
    
    async def ensure_browser_state_synced(self, root_request: HttpRequest):
        """
        This ensures that the curent state is synced with the browser. It's responsible for telling the browser that it needs 
        to do JS fetch() to certain URL so that sensitive data like HTTPONLY cookies are synced to the browser.
        
        Args:
            root_request: The request for the root component. Note that this doesn't mean this websocket's request but 
                rather the root request e.g. `Page.request`.
            
        Notes:
            This also syncs the root request state from the middlewares e.g. updating request cookies, X- headers (if applicable)
            This calls `self.event_handler.ensure_browser_state_synced` underneath.
        """
        # If SESSION or JWT changed, ensure we tell the browser to update state e.g. Headers/Cookies (if necessary)
        # This also syncs the root request state from the middlewares e.g. updating request cookies (if applicable)
        await self.event_handler.ensure_browser_state_synced(root_request)
 

class EventHandler:
    """
    Event handler for incoming WebSocket messages.
    """
    __slots__ = ("ws_view", "event_map", "browser_state_sync_lock")
    
    def __init__(self, ws_view: LivelyWebSocketView):
       self.ws_view = ws_view
       self.event_map = {
           EventOpCode.DISPATCH_COMPONENT_EVENT: self.dispatch_component_event,
           EventOpCode.JS_EXECUTION_RESULT: self.handle_js_execution_result,
           EventOpCode.NAVIGATE_TO: self.handle_navigation,
           EventOpCode.FILE_UPLOAD_STARTED: self.handle_file_upload_started,
           EventOpCode.FILE_UPLOAD_ERROR: self.handle_file_upload_error,
           EventOpCode.FILE_UPLOAD_PROGRESS: self.handle_file_upload_progress,
       }
       self.browser_state_sync_lock = asyncio.Lock()
       
    async def ensure_browser_state_synced(self, root_request: HttpRequest):
        """
        This ensures that the curent state is synced with the browser. It's responsible for telling the browser that it needs 
        to do JS fetch() to certain URL so that sensitive data like HTTPONLY cookies are synced to the browser.
        
        Notes:
            This also syncs the root request state from the middlewares e.g. updating request cookies, X- headers (if applicable)
        """
        from duck.shortcuts import resolve
        from duck.settings.loaded import SettingsLoaded
        from duck.html.components.core.browser_state import needs_browser_state_update, queue_browser_state_response
        
        if not needs_browser_state_update(root_request):
            return
        
        # Create a dummy response which we will parse through the middlewares and generate cookies based on root_request current state.
        # The status code must be 204 so that when the browser sync view is visited, this same "No content" response will be send.
        dummy_response = HttpResponse(status_code=204)
        
        # Pass the request and dummy response through all middlewares.
        async with self.browser_state_sync_lock:
            
            # Also, sessions may be saved here
            await SettingsLoaded.ASGI.finalize_response(dummy_response, root_request)
            
            # Update the root_request cookies based on cookies attached to dummy_response.
            cookies = dummy_response.get_all_cookies()
            root_request.COOKIES.update(cookies)
            
            # Update X- headers (if they changed) as well.
            for h, v in dummy_response.headers.items():
                if h.startswith("x-"):
                    root_request.set_header(h, v)
            
            # Now add root request and dummy response to queue for browser fetch()
            # Doing this will add the response that needs to be sent to 
            queue_browser_state_response(root_request, dummy_response)
            
            # Now tell the client to sync browser state using fetch().
            fetch_url = resolve("lively.browser-sync") + f"?rid={root_request.ID}"
            await self.ws_view.send_data([EventOpCode.SYNC_BROWSER_STATE, fetch_url])
            
    async def dispatch(self, opcode: EventOpCode, data: List[Any]):
        """
        Handle incoming WebSocket events.
        """
        try:
            handler = self.event_map.get(opcode, None)
            
            if not handler:
                await self.send_close(CloseCode.INVALID_DATA, reason="Unknown event opcode.")
            else:
                # Execute event handler
                await handler(data)
                
        except Exception as e:
            if not isinstance(e, asyncio.CancelledError):
                if SETTINGS['DEBUG']:
                    logger.log("Error whilst handling lively operation for ws client: ", level=logger.WARNING)
                    logger.log_exception(e)
                 
            else:
                logger.log_exception(e)
                
    async def dispatch_component_event(self, data: List[Any]):
        """
        Dispatch a component event e.g. Button click, then send patches to client on changes the button click event made
        on the component tree.
        """
        from duck.html.components.core.system import LivelyComponentSystem
        from duck.html.components.page import Page, EventHandlerChain
        from duck.html.components import HtmlComponent
        
        root_uid, uid, event_name, value, is_document_event = data
        
        # Get some data
        entry = LivelyComponentSystem.registry.get(root_uid)
        owner_token = LivelyComponentSystem.get_owner(root_uid, entry=entry)
        presented_token = self.ws_view.request.COOKIES.get(LivelyComponentSystem.OWNER_COOKIE_KEY)
        
        # Retrieve the component
        component = resolved_component = entry[1].get(uid, None) if entry else None
        
        # Check if there was any registration errors for the component.
        if component and component._skipped_registration_error:
            logger.log(f"Skipped dispatch for component `{uid}`: {component._skipped_registration_error}.\n", level=logger.WARNING)
            return

        # Check if the connection is the owner of the root component.
        if not owner_token:
            reason = "root component has no registered owner token"

        elif not presented_token:
            reason = "connection did not present an owner token"

        elif not secrets.compare_digest(owner_token, presented_token):
            reason = "presented owner token does not match the registered owner"
        
        else:
            reason = None

        if reason:
            if SETTINGS["DEBUG"]:
                logger.log(
                    f"Rejected dispatch for root_uid `{root_uid}`: {reason}.\n",
                    level=logger.WARNING,
                )

            await self.ws_view.send_data([EventOpCode.COMPONENT_UNKNOWN, [uid, False]])
            return
    
        # First time this connection has referenced this root_uid -- bind it,
        # so disconnect knows to clear it later.
        if root_uid not in self.ws_view.bound_root_uids:
            self.ws_view.bound_root_uids.add(root_uid)
            LivelyComponentSystem.mark_connected(root_uid)
            
        if not component:
            msg = (
                f"Component with UID `{uid}` at root UID `{root_uid}` requested by WS client not found."
            )
            if is_document_event:
                msg += (
                    " This appears to be a document-level event. "
                    "Ensure you have bound document events only on Page components."
                )
            else:
                msg += (
                    " This may indicate an unbound or missing component."
                )
            
            # Log some blank line.
            if SETTINGS['DEBUG']:
                logger.log(msg + "\n", level=logger.WARNING)
            
            # Send a response that this component is not found
            must_reload = bool(SETTINGS['RELOAD_ON_UNKNOWN_COMPONENTS'])
            await self.ws_view.send_data([EventOpCode.COMPONENT_UNKNOWN, [uid, must_reload]])
            return
        
        if is_document_event and not isinstance(component, Page):
            if SETTINGS['DEBUG']:
                logger.log(
                    f"Component of type `{type(component).__name__}` with UID `{uid}` "
                    "received a document-specific event, but it is not an instance of Page.\n"
                    "Document events should only be bound on Page components to avoid unexpected behavior.",
                    level=logger.WARNING
                )
                return
        
        # Don't repeat calling DOMContentLoaded if called, must only be called once
        # Useful on back navigation where a previous component can be revisited, so if DOMContentLoaded is already executed,
        # then there is no need to call it again - just assume its a Back Navigation.
        if is_document_event and event_name == "DOMContentLoaded" and getattr(component, "_domcontentloaded_event_called", False):
            event_name = "DuckBackNavigated"
            
            # Just assume its back navigation.
            try:
                _ = component.get_document_event_info(event_name)
            except UnknownEventError:
                # Don't continue no available event handler is available for this event on component.
                return
            
        # Initialize before event handlers in cases the component itself get removed from component tree.
        root_request = component.get_raw_root().request
        
        # Set value if DuckBackNavigated
        if event_name == "DuckBackNavigated":
            value = root_request.fullpath
        
        # Execute event and send patches/updates
        event_handler: Union[Callable, EventHandlerChain]
        update_targets: Set[HtmlComponent]
        
        event_handler, update_targets = component.get_event_info(event_name) if not is_document_event else component.get_document_event_info(event_name)
        update_targets = set(update_targets or [])
        
        # Continue
        old_vdoms = {c: c.to_vdom() for c in update_targets} # Create targets current VDOM's
        event_handler_execution_results: Dict[Callable, Any] = {} # Mapping of event handlers and their return values
        force_updates_patchlist = [] # List of force updates patches already sent to client.
        is_event_handler_chain = isinstance(event_handler, EventHandlerChain)
        
        with track_update_now_force_updates() as update_now_force_updates, track_sync_now_checkpoints(old_vdoms):
            # Track every `ws.update_now` & `ws.sync_now` calls.
            if not is_event_handler_chain:
                # Execute event handler
                # Convert handler to async (if handler is synchronous) in case it is doing long tasks to avoid blocking event loop
                event_handler_coro = ensure_async(event_handler)(component, event_name, value, self.ws_view)
                event_handler_execution_results[event_handler] = await event_handler_coro
            else:
                event_handler_chain = event_handler
                event_handler_execution_results = await event_handler_chain.async_execute((component, event_name, value, self.ws_view), restart=False)
            
        # Rerun all ws.update_now() calls after restoring the state. A restoration
        # can return a component to the exact state it had before the event handler,
        # causing the normal VDOM diff to produce no patch even though the client
        # still needs to be synchronized.
        #
        # Example:
        #
        # VDOM generation before event handler
        #   btn.bg_color = "red"
        #
        # Event handler updates state
        #   btn.bg_color = "green"
        #
        # Immediate client synchronization
        #   ws.update_now(btn, ["style"])
        #
        # State restoration
        #   btn.bg_color = "red"
        #
        # A normal VDOM diff now sees:
        #   "red" -> "red"
        #
        # Therefore, no patch is generated. Rerunning update_now() forces the
        # restored state through the update pipeline so that any required client
        # synchronization is performed.
        #
        # Run as a separate task to allow any pending immediate updates to complete
        # before processing the restored state.
        
        async def rerun_update_now_restoration():
            """
            Restore state to client UI if user forgots to call `ws.update_now` upon state restoration.
            """
            for target in update_now_force_updates:
                await self.ws_view.update_now(
                    target.component,
                    target.updates,
                    track_update=False,
                )
        
        # Schedule the restoration task.
        create_task(rerun_update_now_restoration())
        
        # Continue
        async def on_force_update_patch(patch):
            """
            Action called when new patch found as a result of a force update.
            """
            # Initialize force updates patchlist
            nonlocal force_updates_patchlist
            
            if patch:
                if patch in force_updates_patchlist:
                    # Patch was already sent as a force update before.
                    return
                
                # Finally send patches
                patches = [patch]
                await self.ws_view.send_patches(patches)
                
                # Add force update patch to the list
                force_updates_patchlist.append(patch)
                
                # Flag that a 'prop' update on the component itself happened
                if patch[0] == PatchCode.REPLACE_PROPS and patch[1] == resolved_component.uid:
                    nonlocal resolved_component_props_patch_sent
                    resolved_component_props_patch_sent = True
                    
        async def on_patch(patch):
            """
            Action called when new patch is found.
            """
            # Initialize force updates patch list
            nonlocal force_updates_patchlist
            
            if patch:
                if patch in force_updates_patchlist:
                    # Patch was already sent as a force update.
                    return
                
                # Send patches
                patches = [patch]
                await self.ws_view.send_patches(patches)
                
                # Flag that a 'prop' update on the component itself happened
                if patch[0] == PatchCode.REPLACE_PROPS and patch[1] == resolved_component.uid:
                    nonlocal resolved_component_props_patch_sent
                    resolved_component_props_patch_sent = True
                    
        # Update force updates     
        # Loop over all return values.
        for event_handler, event_handler_return_value in event_handler_execution_results.items():
            if event_handler_return_value:
                if not isinstance(event_handler_return_value, Iterable):
                    if not isinstance(event_handler_return_value, ForceUpdate):
                        raise ForceUpdateError(f"Return value for the event handler {event_handler} must be an instance of `ForceUpdate` or a list of ForceUpdate instances not {type(event_handler_return_value)}")
                    
                    # Send force update patch
                    force_update = event_handler_return_value
                    await force_update.generate_patch_and_act(action=on_force_update_patch)
                
                else:
                    # Check if the list of updates only include `ForceUpdate` instances else raise an error.
                    check_force_updates(event_handler_return_value)
                    
                    # Send force updates first but avoid resending same patches on DOM patch if an identical patch already sent.
                    for force_update in event_handler_return_value:
                        await force_update.generate_patch_and_act(action=on_force_update_patch)
                     
        # This is the flag on whether the resolved component was be diffed somehow.
        # This value will be used to track event bindings.
        # The trick of this is that there will be no need for parsing the resolved component itself
        # to update_targets for changes to event bindings so that they will be updated on client side.
        resolved_component_props_patch_sent = False # will be set in on_patch or on_force_update_patch
        
        for comp in update_targets:
            old_vdom = old_vdoms[comp]
            new_vdom = comp.to_vdom()
            await comp.vdom_diff_and_act(on_patch, old_vdom, new_vdom)

        # Flag that DOMContentLoaded was executed so as to avoid repeated loads if page is revisited esp in backward navigation
        if is_document_event and event_name == "DOMContentLoaded":
            component._domcontentloaded_event_called = True
                
        # If REPLACE_PROPS patch was sent for the current component, reset _event_bindings_changed
        if resolved_component_props_patch_sent:
            # Props patches are definately sent by this time if there were changes to event bindings.
            resolved_component._event_bindings_changed = False
            return
            
        if resolved_component._event_bindings_changed:
            # Manually create patch to avoid creating patches other than props patches.
            patch = [
                PatchCode.REPLACE_PROPS,
                resolved_component.uid,
                resolved_component.props,
            ]
            
            # Send patches.
            await self.ws_view.send_patches([patch])
            
            # Props/events now synced with client, reset the event bindings changed flag.
            resolved_component._event_bindings_changed = False
                
    async def handle_js_execution_result(self, data: List[Any]):
        """
        Process a JavaScript execution result.
        """
        # Send Format: [101, [script_type, code, variable, timeout, wait_for_result, uid]]
        # Recv Format: [111, [result, exception, uid]]
        result, exception, uid = data
        future = self.ws_view.execution_futures.pop(uid, None)
        
        if future and not future.done():
            if exception:
                future.set_exception(JavascriptExecutionError(str(exception)))
            else:
                future.set_result(result)
                  
    def build_navigation_request(self, root_request, fullpath: str, headers: Dict[str, str]) -> HttpRequest:
        """
        Builds a navigation request object for obtaining the next ASGI response.
    
        Args:
            root_request: The request passed to the component, mostly `Page.request`
                for page components.
            fullpath: The full path the user is navigating to.
            headers: The current client headers - may include cookies set using JS.
                
        Returns:
            HttpRequest: The constructed request for retrieving the next response.
        """
        # Never trust headers from the client completely — reuse root request headers instead.
        topheader = f"GET {fullpath} HTTP/1.1"
        request = HttpRequest(
            client_socket=self.ws_view.request.client_socket,
            client_address=self.ws_view.request.client_address
        )
    
        # Parse request to populate all fields needed for processing and response generation.
        request.parse_request(topheader, headers, content=b'')
    
        # Copy essential HTTP headers from the root request.
        allowed = ("host", "accept", "accept-language", "accept-encoding", "user-agent")
        
        for h, v in root_request.headers.items():
            if v is not None and (h.startswith("x-") or h in allowed):
                request.set_header(h, v)
                
        # Assign session and auth fields from the root request.
        request.COOKIES = {**root_request.COOKIES, **request.COOKIES}
        request.SESSION = root_request.SESSION
        request.JWT = root_request.JWT
        request.AUTH = root_request.AUTH
        
        # Don't reuse user object because the user object might need to be refreshed on every navigation so that external updates like those which
        # happened in admin dashboard propagate immediately before a hard refresh.
        # request.user = getattr(root_request, "user", None)
        
        # Reuse the CSP nonce from the root request to keep nonces consistent during patching.
        latest_nonce = root_request.META.get("DUCK_CSP_NONCE", None)
        
        if latest_nonce is not None:
            request.META["DUCK_CSP_NONCE"] = latest_nonce
    
        # Mirror the CSRF cookie update flag and value if present.
        if root_request.META.get("CSRF_COOKIE_NEEDS_UPDATE", False):
            csrf_cookie = root_request.META.get("CSRF_COOKIE", None)
            request.META["CSRF_COOKIE_NEEDS_UPDATE"] = True
    
            if csrf_cookie is not None:
                request.META["CSRF_COOKIE"] = csrf_cookie
    
        return request
        
    async def handle_navigation(self, data: List[Any]):
        """
        Handle a navigation request from the client.
        """
        from duck.settings.loaded import SettingsLoaded
        from duck.http.response import ComponentResponse
        from duck.html.components.core.system import LivelyComponentSystem
        
        # Recv Format [120, [prev_root_component_uid, next_component_uid, path, headers]]
        # Send Format: [121, path, fullreload, component_uid, patches_list]
        fullpath = None
        total_patches = 0
        
        async def on_new_patch(patch):
            """
            Action called when new patch is generated/found.
            """
            nonlocal fullpath
            nonlocal next_component
            nonlocal total_patches
            
            if patch:
                patches = [patch]
                is_final = False # Whether this is the final patch.
                payload = [
                    EventOpCode.NAVIGATION_RESULT,
                    fullpath,
                    False, # fullreload
                    next_component.uid, # component uid
                    patches, # patches list.
                    is_final, # patches are not final yet, this must be False.
                ]
                await self.ws_view.send_data(payload)
                total_patches += 1
                
        # Try producing minimal patches for the new page.
        try:
            prev_component_uid, next_component_uid, fullpath, headers = data
            root_component_uid = prev_component_uid # Same as prev_component uid
            presented_token = self.ws_view.request.COOKIES.get(LivelyComponentSystem.OWNER_COOKIE_KEY)
            prev_component = None
            
            if prev_component_uid and fullpath and headers:
                # Fetch previous root component.
                prev_component_entry= LivelyComponentSystem.registry.get(prev_component_uid)
                prev_component_owner_token = LivelyComponentSystem.get_owner(prev_component_uid, entry=prev_component_entry)
                
                if not prev_component_owner_token or not presented_token or not secrets.compare_digest(prev_component_owner_token, presented_token):
                    # Don't update the prev_component at this point.'
                    if SETTINGS['DEBUG']:
                        logger.log(
                            f"Rejected navigation from root_uid `{next_component_uid}`: connection is not the owner.\n",
                            level=logger.WARNING,
                        )
                
                else:
                    _, data, _ = prev_component_entry
                    prev_component = data.get(prev_component_uid)
                
                # Try getting the next component if available
                next_component = None

                if next_component_uid:
                    next_component_entry= LivelyComponentSystem.registry.get(next_component_uid)
                    next_component_owner_token = LivelyComponentSystem.get_owner(next_component_uid, entry=next_component_entry)
                    
                    if not next_component_owner_token or not presented_token or not secrets.compare_digest(next_component_owner_token, presented_token):
                        # Don't update the next component at this point.'
                        if SETTINGS['DEBUG']:
                            logger.log(
                                f"Rejected navigation to root_uid `{next_component_uid}`: connection is not the owner.\n",
                                level=logger.WARNING,
                            )
                    else:
                        _, data, _ = next_component_entry
                        next_component = data.get(next_component_uid)
                    
                if prev_component:
                    root_request = prev_component.get_raw_root().request

                    if not next_component:
                        # next_component is the last rendered component which was used to fill up the client whole page., usually the Page component.
                        
                        # The following ensures that the curent state is synced with the browser
                        # It's responsible for telling the browser that it needs to do JS fetch() to certain URL so that 
                        # sensitive data like HTTPONLY cookies are synced to the browser.
                        
                        # If SESSION or JWT changed, ensure we tell the browser to update state e.g. Headers/Cookies (if necessary)
                        # This also syncs the root request state from the middlewares e.g. updating request cookies (if applicable)
                        await self.ensure_browser_state_synced(root_request)
                        
                        # Build navigation request with updated state.
                        navigation_request = self.build_navigation_request(root_request, fullpath, headers)
                        
                        # Get the new response
                        response = await SettingsLoaded.ASGI.get_response(navigation_request)
                        
                        if isinstance(response, ComponentResponse):
                            # This is easy to diff.
                            next_component = response.component
                            
                            if not next_component.is_loaded():
                                await ensure_async(next_component.load)()
                           
                    # Check if next component has been set somehow e.g. from ComponentResponse
                    if next_component:
                        # Set dummy response and request (for logging)
                        request = HttpRequest(
                            client_address=self.ws_view.request.client_address, 
                            client_socket=self.ws_view.request.client_socket, 
                        )
                        request.fullpath = fullpath
                        request.method = "GET"
                        response = HttpResponse()
                        
                        if hasattr(next_component, "fullpage_reload") and next_component.fullpage_reload:
                            # Server prefers fullpage_reload
                            await self.ws_view.send_data([
                                EventOpCode.NAVIGATION_RESULT,
                                fullpath,
                                True, # fullreload
                                None, # component uid
                                [], # patches
                                True, # List of patches are final.
                            ])
                            return
                        
                        # Do partial page reload
                        prev_vdom = prev_component.to_vdom()
                        next_vdom = next_component.to_vdom()
                        
                        # Send patches as we are generating every patch
                        # Patch but with reverse=True to patch body first before head if component is a Page.
                        await next_component.vdom_diff_and_act(on_new_patch, old=prev_vdom, new=next_vdom, reverse=True)
                        
                        # Send final empty patches - Flag as patches finished.
                        await self.ws_view.send_data([
                            EventOpCode.NAVIGATION_RESULT,
                            fullpath,
                            False, # fullreload
                            next_component.uid, # component uid
                            [], # patches
                            True, # List of patches are final.
                        ])
                        
                        # Log response after sending patches
                        response.content_obj.set_fake_size(f"[{total_patches} patches]")
                        ResponseHandler.auto_log_response(response, request)
                        return
             
            # Just send full reload response
            await self.ws_view.send_data([
                EventOpCode.NAVIGATION_RESULT,
                fullpath,
                True, # fullreload
                None, # component uid
                [], # patches
                True, # List of patches are final.
            ])
        
        except Exception as e:
             if isinstance(e, asyncio.CancelledError):
                 return
                 
             if SETTINGS['DEBUG']:
                 logger.log("Error whilst handling navigation for ws client: ", level=logger.WARNING)
                 logger.log_exception(e)
                 
             # Fallback to full page reload on every exception
             if fullpath:
                 await self.ws_view.send_data([
                     EventOpCode.NAVIGATION_RESULT,
                     fullpath,
                     True, # fullreload
                     None, # component uid
                     [], # patches
                     True, # These patches are final.
                 ])

    async def handle_file_upload_started(self, data: List[Any]):
        """
        Handle file upload started event.
        """
        from duck.html.components.lively_utils.file_request import mark_file_upload_started
        
        # Recv Format: [132, [file_id]]
        file_id = data[0]
        
        # Mark file upload started
        mark_file_upload_started(file_id)
    
    async def handle_file_upload_error(self, data: List[Any]):
        """
        Handle file upload error event.
        """
        from duck.html.components.lively_utils.file_request import mark_file_upload_failed
        
        # Recv format: [131, [file_id, reason]]
        file_id, reason = data
        
        # Mark file upload failed
        mark_file_upload_failed(file_id, reason=reason or "")

    async def handle_file_upload_progress(self, data: List[Any]):
        """
        Handle file upload progress event.
        """
        from duck.html.components.lively_utils.file_request import notify_file_upload_progress
        
        # Recv format: [133, [file_id, percent]]
        file_id, progress = data
        
        # Notify file upload progress
        await notify_file_upload_progress(file_id, progress)

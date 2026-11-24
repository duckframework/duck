"""
# Page Component Module

This module defines the `Page` component class, a robust foundation for building
full HTML pages with advanced SEO, social media integration, accessibility,
performance optimizations, and analytics support.

## Key Features:
- Complete HTML page structure with <html>, <head>, and <body> elements.
- Language and locale configuration through the `lang` attribute and Content-Language meta tag.
- SEO-friendly meta tags: title, description, robots, canonical URL, and pagination (prev/next links).
- Social media metadata support via OpenGraph and Twitter Card tags for rich previews.
- Support for multiple favicons and Apple Touch Icons, accommodating various device requirements.
- Ability to add custom stylesheets and JavaScript files, with async and defer attributes.
- Embedding JSON-LD structured data, with helpers for common types like Article and Product.
- Simple integration for Google Analytics tracking.
- Accessibility improvements by setting appropriate roles and language attributes.
- An `ErrorPage` subclass for quickly creating customizable error pages.

## Recommended Usage Pattern:

To maintain clean, maintainable, and reusable code, it is strongly encouraged
to **create your own page components by subclassing `Page`**. 

Override the `on_create()` method in your subclass to set page-specific metadata,
manage favicons, add scripts/styles, and define body content.

Example subclass:

```py
class HomePage(Page):
    def on_create(self):
        super().on_create()
        self.set_author("My Name")
        self.set_title("Home - MySite")
        self.set_description("Welcome to MySite, the premier platform for ...")
        self.set_favicon("/static/favicon.ico")
        self.set_opengraph(
            title="Home - MySite",
            description="Welcome to MySite, the premier platform for ...",
            url="https://mysite.com",
            image="https://mysite.com/og-image.png",
            type="website",
            site_name="MySite"
        )
        self.set_twitter_card(card="summary_large_image", title="Home - MySite")
        self.set_json_ld({
            "@context": "https://schema.org",
            "@type": "WebSite",
            "url": "https://mysite.com",
            "name": "MySite",
            "description": "Welcome to MySite, the premier platform for ..."
        })
        # Add additional custom head or body components here as needed
```

**Notes**:
- For all page methods, esp those that has `set*` or `add*` prefix e.g. These methods may override existing component if
      called more than once. Not all methods can do this, others may just return the component generated from using that method.
      You can store the components from such methods for later deletion in cases you wanna override in different page.
- To avoid partial page reload and do a fullpage reload on certain page, just set attribute `fullpage_reload` to True.
- Whenever headers like `Set-Cookie` is found in component response, a fullpage reload is triggered. Just modify page's `fullpage_reload_headers`.

By organizing your pages this way, you isolate page-specific logic inside
dedicated classes, making your code easier to maintain, extend, and debug.

---

**Example use case**

```py
# in your views
from duck.shortcuts import to_response

def home(request):
    homepage = HomePage(request=request)
    return to_response(homepage)
```

This module is designed to be flexible and integrates well within Duck projects
or other Python web frameworks employing component-based rendering.
"""
import json

from typing import (
    Dict,
    List,
    Union,
    Optional,
    Callable,
    Tuple,
    Set,
    Iterable,
    Any,
)

from duck.html.components import (
    Component,
    InnerComponent,
    NoInnerComponent,
    to_component,
)
from duck.html.components.theme import Theme
from duck.html.components.core.exceptions import UnknownEventError, EventAlreadyBound
from duck.html.components.extensions import RequestNotFoundError
from duck.html.components.lively import LivelyScripts
from duck.html.components.script import Script
from duck.html.components.container import Container
from duck.html.components.progressbar import ProgressBar
from duck.html.components.snackbar import Snackbar
from duck.html.components.label import Label
from duck.html.components.style import Style
from duck.html.components.modal import Modal
from duck.html.components.paragraph import Paragraph
from duck.html.components.unsupported_browser import UnsupportedBrowserBanner
from duck.html.components.theme import Theme
from duck.contrib.sync import ensure_async
from duck.utils.lazy import Lazy


try:
    from duck.logging import logger
except Exception:
    from duck.logging import console as logger


BASE_CSS = """
/* Fade-in on add/replace */
.patch-fade-in {
  opacity: 0;
  animation: fadeIn 0.1s forwards;
}

@keyframes fadeIn {
  to { opacity: 1; }
}

/* Fade-out on remove */
.patch-fade-out {
  opacity: 1;
  animation: fadeOut 0.1s forwards;
}

@keyframes fadeOut {
  to { opacity: 0; }
}

"""

GA_SCRIPT = """
window.dataLayer = window.dataLayer || [];

function gtag(){{dataLayer.push(arguments);}}

{consent}

gtag('js', new Date());
gtag('config', '{tracking_id}');
"""

GA_CONSENT_SCRIPT = """
gtag('consent', 'default', {{
    analytics_storage: '{analytics_storage}',
    ad_storage: '{ad_storage}',
    ad_user_data: '{ad_user_data}',
    ad_personalization: '{ad_personalization}'
}});
"""

_theme_sentinel = object()


class PageError(Exception):
    """
    Raised when required request context is missing.
    """


class UnrecommendedAddChildWarning(Warning):
    """
    Warning that gets flagged when a user try to use `add_child` on a **Page** component instead of using `add_to_body` or `add_to_head`.
    """


class EventHandlerChainError(PageError):
    """
    Raised on exceptions related to event handler chaining.
    """
    

class EventHandlerChain:
    """
    Class representing an event handler chain.
    """
    __slots__ = ("_event_handlers", "_execution_results")
    
    def __init__(self):
        self._event_handlers: Dict[Callable, HtmlComponent] = {}
        self._execution_results: Dict[Callable, Any] = {}
     
    def add_event_handler(self, event_handler: Callable, update_targets: Set["HtmlComponent"]):
         """
         Adds new event handler to event handler chain.
         """
         self._event_handlers[event_handler] = update_targets
    
    def all_update_targets(self) -> Set["HtmlComponent"]:
        """
        Returns all update targets for each and every event handler.
        """
        update_targets = set()
        
        for targets in self._event_handlers.values():
            for i in targets:
                update_targets.add(i)
            
        return update_targets

    async def async_execute(self, args: Union[Tuple, Iterable], restart: bool = False) -> Dict[Callable, Any]:
        """
        Execute all event handlers and return results.
        
        Args:
            args (Union[Tuple, Iterable]): These are positional arguments to parse to event handlers.
            restart (bool): By default, if this method is called more than once, the actual 
                event handler execution does not happen and cached results will be returned. This 
                also mean if some some execution of an event handler fails after execution of other event handlers, 
                those successful event handlers' results will be cached. Set this to True to execute all event handlers.
        """
        if restart:
            self._execution_results.clear()
            
        for event_handler in self._event_handlers.keys():
            if not restart and event_handler in self._execution_results.keys():
                continue
            
            try:
                result = await ensure_async(event_handler)(*args)
                self._execution_results[event_handler] = result
            except Exception as e:
                raise EventHandlerChainError(f"Error executing event handler '{event_handler}': {e}")
        
        # Return exection results.
        return self._execution_results


class Page(InnerComponent):
    """
    Full-featured HTML page component with SEO, social, accessibility, i18n, performance,
    and analytics support.
    """

    def __init__(
        self,
        request,
        disable_lively: bool = False,
        lazy: bool = True,
        document_event_handlers: Optional[list[Dict[str, Any]]] = None,
        add_theme_css: bool = True,
        *args,
        **kwargs
    ):
        """
        Initialize the Page component.
        
        Args:
            request (HttpRequest):
                The target HTTP request.
            
            disable_lively (bool):
                This disables `Lively` components for the page. Defaults to False.
            
            lazy (bool):
                This makes the page not aggressively load the page tree on initialization but let the 
                system decide the right time to load the page. Defaults to True.
            
            document_event_handlers (Optional[list[Dict[str, Any]]]):
                Document-level events to automatically bind. Each dictionary maps an event name to its handler and may include additional keyword arguments forwarded to `document_bind()`, 
                e.g. `document_event_handlers=[{"DOMContentLoaded": on_dom_loaded, **extra_kwargs}]`.
            
            add_theme_css (bool):
                Adds the CSS variables for the current global theme. Defaults to True.
        """
        self._request = request
        self._document_event_bindings: Dict[Union[Callable, EventHandlerChain], Set[HtmlComponent]] = {}
        self._add_doctype_declaration = True
        self._domcontentloaded_event_called = False # Will be set on successful DOMContentLoaded event.
        
        self.disable_lively = disable_lively
        self.fullpage_reload = False # Set this to enable full page reload.
        self.fullpage_reload_headers = ["set-cookie"] # Headers that requires fullpage reload.
        self.add_theme_css = add_theme_css
        
        # Super initialization
        super().__init__(*args, disable_lively=disable_lively, lazy=lazy, **kwargs)
        
        # Bind any provided document-specific events.
        if document_event_handlers:
            for event_info in document_event_handlers:
                # Copy so we don't mutate the caller's dictionary.
                event_info = event_info.copy()
        
                # Fetch event name and handler.
                name, handler = next(iter(event_info.items()))
                
                # Delete reference to name: handler
                del event_info[name]
        
                # Bind event.
                self.document_bind(name, handler, **event_info)
                
    @property
    def request(self) -> "HttpRequest":
        """
        Returns the request object, raises if missing.
        """
        request = self._request
        
        if not request:
            # Μaybe this component is used in a template.
            try:
                request = self.get_request_or_raise()
            except RequestNotFoundError:
                raise PageError("Request not provided, further lookup in kwargs or kwargs['context'] failed.")
                
        # Finally, return request.
        return request
        
    def get_request_or_raise(self) -> "HttpRequest":
        """
        Retrieves a request object from component `kwargs` or raise an exception.
        
        Raises:
            RequestNotFoundError:  If the request is not in kwargs or kwargs['context'] (if used in templates).
        """
        # This method overrides the default get_request_or_raise to avoid recursion error when called within the `request` property.
        request = getattr(self, "_request", None) or self.kwargs.get('request')
        
        if not request:
            # Μaybe this component is used in a template.
            context = self.kwargs.get("context", {})
            request = context.get("request")
        
        if not request:
            raise RequestNotFoundError("Request not found in `kwargs` or kwargs['context'] (if component used in a template).")
            
        # Finally, return request.
        return request
        
    def get_element(self) -> str:
        return "html"
          
    def render(self):
        # Override to_string to include doctype declaration.
        return "<!DOCTYPE html>" + super().render()
        
    def document_bind(
        self,
        event: str,
        event_handler: Callable,
        force_bind: bool = False,
        update_targets: List["HtmlComponent"] = None,
        update_self: bool = True,
        event_handler_chaining: bool = False,
    ) -> None:
        """
        Bind an event handler to the document object.
        
        Args:
            event (str):
                The name of the event to bind (e.g., "DOMContentLoaded", "DuckNavigated").
            
            event_handler (Callable):
                A callable (preferably async) that handles the event.
            
            force_bind (bool):
                If True, binds the event even if it's not in the recognized set.
            
            update_targets (List[HtmlComponent], optional):
                Other components whose state may be modified 
                when this event is triggered. Defaults to None.
            
            update_self (bool):
                Whether this component’s state may change as a result of the event. 
                If False, only other components will be considered for DOM updates. Defaults to True.
            
            event_handler_chaining (bool):
                This force binding to event even if the event is already bound. This creates a chain of event 
                handlers that will be executed in order when an event happens.
            
        Raises:
            UnknownEventError: If the event is not recognized and `force_bind` is False.
            AssertionError: If the event handler is not a callable.
            EventAlreadyBound: If event is already bound.
            
        Notes:
        - If `update_self` is False and no `update_targets` are provided, no DOM patch will be sent to the client.
        - This method requires the Lively Component System to be active (i.e., running within a WebSocket context).
        - On navigating to a page, the following events will be fired:
          - `DOMContentLoaded`
          - `DuckNavigated`  
          - `DuckBackNavigated`
          
          You can bind listeners to these events to perform cleanup actions, such as closing open components (dropdowns, modals, etc.).
        
        - Unbinding document event handlers using `document_unbind` **only works** if  no navigation occurs.
          If navigation does happen, the newly visited page will restart following the default  flow
          it was created with, thus, rebinding event handlers (violating the `document_unbind`).
        """
        # Check if component system active
        self.check_component_system_active(
            "Lively Component System is not active. "
            "This is required to enable WebSocket communication for managing lively components."
        )
    
        known_events = {
            "DOMContentLoaded", "DuckNavigated", "DuckBackNavigated"
        }
        
        event_already_bound = event in self._document_event_bindings
        
        if event_already_bound:
            if not event_handler_chaining:
                raise EventAlreadyBound(f"Event `{event}` already bound, please call `document_unbind` first before rebinding or set `event_handler_chaining=True`.")
            
        if not force_bind and event not in known_events:
            raise UnknownEventError(
                f"Event `{event}` not recognized. Set `force_bind=True` to bind anyway. Supported: {known_events}."
            )
    
        assert callable(event_handler), "Event handler must be a callable."
        
        sync_targets = set(update_targets or []) # same as update_targets
        
        if update_self:
            sync_targets.add(self)
        
        if event_already_bound:
            # Event is already bound so lets use event chaining
            existing_event_info = self.get_document_event_info(event)
            existing_event_handler, existing_update_targets = existing_event_info
            event_handler_chain = None
            
            if not isinstance(existing_event_handler, EventHandlerChain):
                event_handler_chain = EventHandlerChain()
                event_handler_chain.add_event_handler(existing_event_handler, existing_update_targets)
                event_handler_chain.add_event_handler(event_handler, sync_targets)
            else:
                event_handler_chain = existing_event_handler
                event_handler_chain.add_event_handler(event_handler, sync_targets)
            
            # Assign new event handler and new sync_updates
            event_handler, sync_targets = event_handler_chain, event_handler_chain.all_update_targets()
                
        # Warn if sibling targets are detected — targeting a shared parent
        # directly is more efficient and results in fewer diff passes.
        self._check_update_targets(sync_targets)
        
        # Register the event
        self._document_event_bindings[event] = (
            event_handler,
            sync_targets,
        )
        
        # Flag event bindings changed.
        self._event_bindings_changed = True
        
    def document_unbind(self, event: str, failsafe: bool = True):
        """
        Remove/unbind an event from the document.
        
        Args:
            event (str): The event name to unbind.
            failsafe (bool, optional): If True (default), silently ignore if the event was never bound.
                If False, raise UnknownEventError if the event does not exist.
    
        Raises
            UnknownEventError: If failsafe is False and the event is not bound.
        
        Notes:
        - Unbinding document event handlers using `document_unbind` **only works** if  no navigation occurs.
          If navigation does happen, the newly visited page will restart following the default  flow
          it was created with, thus, rebinding event handlers (violating the `document_unbind`).
        """
        try:
            del self._document_event_bindings[event]
            
            # Flag event bindings changed.
            self._event_bindings_changed = True
        
        except KeyError:
            if not failsafe:
                raise UnknownEventError(f"Event '{event}' is not bound to the page's document: {self}.")
                
    def get_document_event_info(self, event: str) -> Tuple[Callable, Set["HtmlComponent"]]:
        """
        Returns the event info in form: (event_handler, update_targets).
        """
        event_info = self._document_event_bindings.get(event, None)

        if not event_info:
            raise UnknownEventError(f"Event `{event}` is not bound to the page's document: {self}.")
        
        return event_info
        
    def on_create(self):
        """
        Build the whole page component.
        """
        from duck.html.components.core.system import LivelyComponentSystem
        
        # Super create
        super().on_create()
        
        # Set default page ID
        self.id = "page-root"
        
        # Validate request
        _ = self.request  # Validate request presence
        
        # Add private attributes for storing components, etc.
        self._opengraph_tags = []
        self._twitter_tags = []
        self._stylesheets = []
        self._scripts = []
        self._json_ld_tag = None
        self._analytics_tags = []
        self._keywords = []
        self._author_tag = None
        
        # Base html lang attribute
        self.props["lang"] = "en"
        
        # Core html structure
        self.head = to_component("", "head")
        self.body = to_component("", "body", style={"display": "block"})
        
        # Meta component builder
        meta = lambda **kwargs: to_component("", "meta", no_closing_tag=True, **kwargs)
        
        # Basic meta tags
        self.charset = meta(props={"charset": "UTF-8"})
        self.viewport = meta(props={"name": "viewport", "content": "width=device-width, initial-scale=1.0"})
        self.description = meta(props={"name": "description", "content": ""})
        self.keywords = meta(props={"name": "keywords", "content": ""})
        self.robots = meta(props={"name": "robots", "content": "index, follow"})
        self.lang_http_equiv = meta(props={"http-equiv": "Content-Language", "content": "en"})
        
        # Title, favicon, meta placeholder
        self.title = to_component("", "title")
        self.favicons: List[Component] = []  # support multiple favicons
        self.meta_tags: List[Component] = []  # support multiple meta tags

        # Canonical & pagination links
        self.canonical_link = None
        self.prev_link = None
        self.next_link = None
        self.webmanifest_link = None
        
        # Add head and body to page
        self.add_children([self.head, self.body])
        
        # Add head components
        self.add_to_head([
            self.charset,
            self.viewport,
            self.description,
            self.robots,
            self.keywords,
            self.lang_http_equiv,
            self.title,
        ])
        
        # Add theme css
        if self.add_theme_css:
            self.add_to_head(Theme.current.to_style())
        
        # Add base js.
        self.add_to_head(Style(inner_html=BASE_CSS))
        
        if self.disable_lively or not LivelyComponentSystem.is_active():
            # Disable Lively scripts and other Lively components.
            return
            
        # Expose the component UID via JS
        # This next line should be first before adding LivelyScripts for these scripts to
        # be able to resolve the Page UID.
        self.add_script(inline=f"window.PAGE_UID=document.getElementById(`{self.id}`).dataset.uid;")
        
        # Add other head components
        self.add_to_head([*LivelyScripts().children], force_reparent=True)
        
        # Add default body components
        self.add_default_body_components()
        
    def add_default_body_components(self):
        """
        Adds all default page components e.g., adding page progress bar, page snackbar, etc.
        """
        # Add body components
        # Initialize top page snackbar
        self.page_snackbar = Snackbar(
            id="page-snackbar",
            type="info",
            color="white",
            variant="glacier",
            style={
                "height": ".5px",
                "font-size": ".5rem",
                "width": "fit-content",
                "padding": "8px",
                "margin-top": "7px",
                "margin-left": "auto",
                "margin-right": "auto",
                "border-radius": "8px",
            },
            children=[
                Label(
                    klass="snackbar-label",
                    style={
                        "text-align": "center",
                        "margin": "auto",
                    }
                ),
            ]
        )
        
        # Initialize top page progress
        self.page_progress_bar = ProgressBar(
            id="page-progress-bar",
            style={
                "position": "fixed",
                "z-index": "50000",
            }
        )
        
        # Initialize unsupported browser banner
        self.unsupported_browser_banner = UnsupportedBrowserBanner()
    
        # Add all body components.
        self.add_to_body([self.page_snackbar, self.page_progress_bar, self.unsupported_browser_banner])
        
    def add_child(self, child, *args, **kwargs):
        """
        Add a child component to the page.
        """
        head = getattr(self, 'head', None)
        body = getattr(self, "body", None)
        
        if child not in [head, body]:
            logger.warn("Adding a child directly to page component is not recommended. Consider using `add_to_body` or `add_to_head` instead.", UnrecommendedAddChildWarning)
        
        # Finally add the child component.
        return super().add_child(child, *args, **kwargs)
        
    def set_title(self, title: str):
        """
        Set page title.
        """
        self.title.text = title

    def set_description(self, description: str):
        """
        Set meta description content.
        """
        self.description.props["content"] = description

    def set_author(self, author: str):
        """
        Set the author meta tag.
    
        Args:
            author (str): The author name - personal or organisation name. 
        """
        if not self._author_tag:
            self._author_tag = self.add_meta(name="author", content=author)
        
        else:
            self._author_tag.props.update({"content": author})
            
            if self._author_tag not in self.head.children:
                self.add_to_head(self._author_tag)
    
    def set_keywords(self, keywords: List[str]):
        """
        Set the keywords meta tag.
        
        Args:
            keywords (List[str]): The list of keywords.
        """
        self.keywords.props["content"] = ", ".join(keywords)
        self._keywords = keywords
        
    def set_robots(self, content: str):
        """
        Set robots meta tag content.
        Example: 'noindex, nofollow', 'index, follow', etc.
        """
        self.robots.props["content"] = content
        
    def set_webmanifest(self, href: str):
        """
        Set the web app manifest link, replacing any existing one.

        Args:
            href (str): URL of the manifest file, e.g., '/manifest.webmanifest'.
        """
        if not self.webmanifest_link:
            self.webmanifest_link = to_component(
                "",
                "link",
                no_closing_tag=True,
                props={"rel": "manifest", "href": href},
            )
        else:
            self.webmanifest_link.props["href"] = href
        
        # Make sure the link is in the head.
        if self.webmanifest_link not in self.head.children:
            self.add_to_head(self.webmanifest_link)
            
    def set_lang(self, lang: str):
        """
        Set HTML lang attribute and Content-Language meta.

        Args:
            lang: Language code like 'en', 'fr', 'es-ES'.
        """
        self.props["lang"] = lang
        self.lang_http_equiv.props["content"] = lang
        
    def set_accessibility(self, lang: Optional[str] = None, role: Optional[str] = None):
        """
        Setup accessibility related props on <html> and <body>.

        Args:
            lang: Set html lang attribute.
            role: Set role attribute on body, e.g., 'main'.
        """
        if lang:
            self.set_lang(lang)
        if role:
            self.body.props["role"] = role
            
    def set_favicon(self, source: str, icon_type: str = "image/png", rel: str = "icon", sizes: Optional[str] = None) -> NoInnerComponent:
        """
        Add a favicon or icon link tag.

        Args:
            source: URL/path to icon file.
            icon_type: MIME type (e.g. 'image/png', 'image/svg+xml').
            rel: 'icon', 'apple-touch-icon', etc.
            sizes: Optional icon size string like '32x32'.
        
        Returns:
            NoInnerComponent: The generated favicon component.
        """
        props = {"rel": rel, "href": source}
        
        if icon_type:
            props["type"] = icon_type
        
        if sizes:
            props["sizes"] = sizes

        favicon = to_component("", "link", no_closing_tag=True, props=props)
        
        # Append favicon to list and add it to head.
        self.favicons.append(favicon)
        self.add_to_head(favicon)
        
        # Return favicon component.
        return favicon

    def set_favicons(self, icons: List[Dict[str, str]]) -> List[NoInnerComponent]:
        """
        Add multiple favicons/touch icons at once.

        Args:
            icons: List of dicts with keys: href (required), rel, type, sizes.
        
        Returns:
            List[NoInnerComponent]: List of generated favicons.
        """
        icon_comps = []
        
        for icon in icons:
            icon_comp = self.set_favicon(
                icon.get("href"),
                icon.get("type", "image/png"),
                icon.get("rel", "icon"),
                icon.get("sizes"),
            )
            icon_comps.append(icon_comp)
        return icon_comps
        
    def set_canonical(self, url: str):
        """
        Add or update the canonical URL.
        """
        if not self.canonical_link:
            # Create canonical link component.
            self.canonical_link = to_component("", "link", no_closing_tag=True, props={"rel": "canonical", "href": url})
        else:
            self.canonical_link.props.update({"href": url})
        self.add_to_head(self.canonical_link, force_reparent=True)

    def set_pagination(self, prev_url: Optional[str] = None, next_url: Optional[str] = None):
        """
        Add pagination links.
        """
        if prev_url:
            if not self.prev_link:
                self.prev_link = to_component("", "link", no_closing_tag=True, props={"rel": "prev", "href": prev_url})
                self.add_to_head(self.prev_link)
            else:
                self.prev_link.props.update({"href": prev_url})
                if self.prev_link not in self.head.children:
                    self.add_to_head(self.prev_link)
        
        elif self.prev_link:
            if self.prev_link in self.head.children:
                self.head.remove_child(self.prev_link)
            self.prev_link.props.update({"href": ""})
    
        if next_url:
            if not self.next_link:
                self.next_link = to_component("", "link", no_closing_tag=True, props={"rel": "next", "href": next_url})
                self.add_to_head(self.next_link)
            else:
                self.next_link.props.update({"href": next_url})
                if self.next_link not in self.head.children:
                    self.add_to_head(self.next_link)
        
        elif self.next_link:
            if self.next_link in self.head.children:
                self.head.remove_child(self.next_link)
            self.next_link.props.update({"href": ""})
            
    def set_opengraph(
        self,
        title: Optional[str] = None,
        description: Optional[str] = None,
        url: Optional[str] = None,
        image: Optional[str] = None,
        type: Optional[str] = None,
        site_name: Optional[str] = None,
    ):
        """
        Set OpenGraph meta tags.
        """
        for tag in self._opengraph_tags:
            if tag in self.head.children:
                self.head.remove_child(tag)
        
        self._opengraph_tags.clear()

        props = {
            "title": title,
            "description": description,
            "url": url,
            "image": image,
            "type": type,
            "site_name": site_name,
        }
        
        for key, val in props.items():
            if val is not None:
                tag = to_component(
                    "", "meta", no_closing_tag=True,
                    props={"property": f"og:{key}", "content": val}
                )
                self._opengraph_tags.append(tag)
        
        self.add_to_head(self._opengraph_tags)
        
    def set_twitter_card(
        self,
        card: str = "summary",
        title: Optional[str] = None,
        description: Optional[str] = None,
        image: Optional[str] = None,
        site: Optional[str] = None,
        creator: Optional[str] = None,
    ):
        """
        Add Twitter Card meta tags.

        Args:
            card: Type of card (summary, summary_large_image, etc.)
            title: Card title.
            description: Card description.
            image: Image URL.
            site: Twitter @site.
            creator: Twitter @creator.
        """
        for tag in self._twitter_tags:
            if tag in self.head.children:
                self.head.remove_child(tag)
        
        self._twitter_tags.clear()

        props = {
            "twitter:card": card,
            "twitter:title": title,
            "twitter:description": description,
            "twitter:image": image,
            "twitter:site": site,
            "twitter:creator": creator,
        }
        
        for key, val in props.items():
            if val is not None:
                tag = to_component(
                    "", "meta", no_closing_tag=True,
                    props={"name": key, "content": val}
                )
                self._twitter_tags.append(tag)
        self.add_to_head(self._twitter_tags)
        
    def set_json_ld(self, data: Dict):
        """
        Add JSON-LD structured data script tag.
        """
        if not isinstance(data, dict):
            raise ValueError("JSON-LD data must be a dictionary")
    
        # Serialize to JSON
        json_str = json.dumps(data, ensure_ascii=False)
    
        if not self._json_ld_tag:
            self._json_ld_tag = Script(
                inner_html=json_str,
                props={"type": "application/ld+json"}
            )
            self.add_to_head(self._json_ld_tag)
        
        else:
            self._json_ld_tag.inner_html = json_str
            
            if self._json_ld_tag not in self.head.children:
                self.add_to_head(self._json_ld_tag)
        
    def set_article_json_ld(self, headline: str, author_name: str, date_published: str, description: str, url: Optional[str] = None):
        """
        Add Article JSON-LD structured data.
        """
        data = {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": headline,
            "author": {
                "@type": "Person",
                "name": author_name,
            },
            "datePublished": date_published,
            "description": description,
        }
        
        if url:
            data["url"] = url
        
        self.set_json_ld(data)

    def set_product_json_ld(self, name: str, description: str, sku: str, brand: str, price: str, currency: str, availability: str, url: Optional[str] = None, image: Optional[str] = None):
        """
        Add Product JSON-LD structured data.
        """
        data = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": name,
            "description": description,
            "sku": sku,
            "brand": {
                "@type": "Brand",
                "name": brand,
            },
            "offers": {
                "@type": "Offer",
                "price": price,
                "priceCurrency": currency,
                "availability": availability,
                "url": url or "",
            }
        }
        
        if image:
            data["image"] = image
        
        self.set_json_ld(data)
        
    def add_meta(self, name: str, content: str) -> NoInnerComponent:
        """
        Add a meta tag to the head.

        Args:
            name: The name attribute of the meta tag.
            content: The content attribute of the meta tag.
        
        Returns:
            NoInnerComponent: The generated meta component.
        """
        meta_tag = to_component("", "meta", no_closing_tag=True, props={"name": name, "content": content})
        self.meta_tags.append(meta_tag)
        self.add_to_head(meta_tag)
        return meta_tag
        
    def add_stylesheet(self, href: str, add_to_noscript: bool = False, **attrs) -> Optional[Component]:
        """
        Add a stylesheet link.

        Args:
            href (str): URL of stylesheet.
            add_to_noscript (bool): Whether to add the stylesheet inside `<noscript>` tags.
            **attrs: Additional attributes like media, integrity, crossorigin.
        
        Returns:
            Optional[Component]: The added component or None (if stylesheet source already exists), you can store this component to remove it later. 
        
        Notes:
        - For the "as" property just parse it as `as_` instead.
        """
        # Avoid duplicates
        for sheet in self._stylesheets:
            if sheet.props.get("href") == href:
                return
                
        # Set stylesheet data
        props = {"rel": "stylesheet", "href": href, "type": "text/css", **attrs}
        
        if "as_" in props:
            val = props["as_"]
            props["as"] = val
            del val
            
        link = to_component("", "link", no_closing_tag=True, props=props)
        
        if add_to_noscript:
            noscript = to_component("", "noscript")
            
            # Add link component to noscript
            noscript.add_child(link)
            
            # Add noscript instead of link component.
            self._stylesheets.append(noscript)
            self.add_to_head(noscript)
            
            # Return the link component.
            return noscript
            
        else: 
            self._stylesheets.append(link)
            self.add_to_head(link)
            
            # Return the link component.
            return link
            
    def add_script(
        self,
        src: Optional[str] = None,
        inline: Optional[str] = None,
        async_: bool = False,
        defer: bool = False,
        **attrs,
    ) -> Optional[Script]:
        """
        Add a script tag.

        Args:
            src: External script URL.
            inline: Inline JS code.
            async_: Async attribute.
            defer: Defer attribute.
            attrs: Other script attributes.
        
        Returns:
            Optional[Script]: The script component or None (if script source already exists), you can store this component to remove it later.
        """
        props = {}
        
        if src:
            props["src"] = src
        
        if async_:
            props["async"] = "async"
        
        if defer:
            props["defer"] = "defer"
        
        # Update props
        attrs.setdefault("type", "text/javascript")
        
        if "source" in attrs:
            raise PageError("Keyword argument `source` not allowed. Defer to using `src` instead.")
        
        props.update(attrs)

        # Prevent duplicates by src
        if src:
            for script in self._scripts:
                if script.props.get("src") == src:
                    return

        script = Script(inner_html=inline or "", props=props)
        self._scripts.append(script)
        
        # Add script to head.
        self.add_to_head(script)
        
        # Return script component.
        return script
        
    def add_google_analytics(
        self,
        tracking_id: str,
        *,
        consent_mode: bool = False,
        analytics_granted: bool = False,
    ) -> List[Script]:
        """
        Add Google Analytics 4 to the page.
    
        Args:
            tracking_id:
                Google Analytics 4 measurement ID.
    
            consent_mode:
                Whether to initialize Google Consent Mode v2. When ``False``,
                consent management is left entirely to the application.
                Defaults to False.
    
            analytics_granted:
                Whether the visitor has already consented to analytics
                cookies (from a prior stored choice). Only read when
                ``consent_mode`` is True. Defaults to False, so first-time
                visitors start denied until they accept.
    
        Returns:
            The Google Analytics scripts added to the page.
        """
        if not tracking_id:
            return []
    
        # Add tagmanager script
        s0 = self.add_script(f"https://www.googletagmanager.com/gtag/js?id={tracking_id}", async_=True)
    
        # Build consent script from the visitor's actual stored state
        state = "granted" if analytics_granted else "denied"
        
        # Build consent
        consent = GA_CONSENT_SCRIPT.format(
            analytics_storage=state,
            ad_storage=state,
            ad_user_data=state,
            ad_personalization=state,
        ) if consent_mode else ""
    
        # Add appropriate GA_SCRIPT
        s1 = self.add_script(
            inline=GA_SCRIPT.format(
                tracking_id=tracking_id,
                consent=consent,
            )
        )
    
        # Return added scripts
        return [s0, s1]
        
    def add_to_head(self, child_or_childs: Union[Component, List[Component]], *args, **kwargs):
        """
        Add component(s) to the head.
        """
        if isinstance(child_or_childs, Component):
            child_or_childs = [child_or_childs]
        return self.head.add_children(child_or_childs, *args, **kwargs)

    def add_to_body(self, child_or_childs: Union[Component, List[Component]], *args, **kwargs):
        """
        Add component(s) to the body.
        """
        if isinstance(child_or_childs, Component):
            child_or_childs = [child_or_childs]
        return self.body.add_children(child_or_childs, *args, **kwargs)


class ErrorPage(Page):
    """
    Basic error page with customizable status code and message.
    """

    def __init__(self, status_code: int, message: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.status_code = status_code
        self.message = message

    def on_create(self):
        super().on_create()
        self.set_title(f"Error {self.status_code}")
        self.set_description(self.message)
        self.set_robots("noindex, nofollow")
        self.add_to_body([
            to_component(f"{self.status_code}", "h1"),
            to_component(f"{self.message}", "p"),
        ])

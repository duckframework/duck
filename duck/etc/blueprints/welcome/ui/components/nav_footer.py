"""
NavBar and Footer components — top navigation and bottom footer
for the welcome page, both linking to the official Duck Framework
properties. The navbar also surfaces a link to the project's
dashboard when one is registered.
"""

from duck.html.components import InnerComponent
from duck.html.components.container import Container

from .config import CONTRIBUTE_URL, DOCS_URL, SITE_URL
from .icons import build_icon


def resolve_dashboard_url() -> str | None:
    """
    Attempts to resolve the project's dashboard URL.

    Returns:
        The resolved dashboard URL, or None if no dashboard route
        is registered in the current project.
    """
    from duck.shortcuts import resolve
    return resolve("duck-dashboard.index", fallback_url="") or None


def build_link(
    klass: str,
    label: str,
    url: str,
    external: bool = True,
    icon: str | None = None,
) -> Container:
    """
    Returns a link component.

    Args:
        klass: CSS class for the link.
        label: Link text.
        url: Link destination.
        external: Whether to open the link in a new tab.
        icon: Optional icon name shown after the label.

    Returns:
        A Container rendered as an anchor element.
    """
    props = {"href": url}

    # Open external links in a new tab
    if external:
        props.update({"target": "_blank", "rel": "noopener noreferrer"})

    # Build label and optional icon
    children = [Container(element="span", text=label)]

    if icon:
        children.append(build_icon(icon, size=11))

    return Container(element="a", klass=klass, props=props, children=children)


class NavBar(InnerComponent):
    """
    Sticky, glass-effect top navigation bar with brand mark and links.

    Links to the official site and docs open in a new tab. When the
    project registers a dashboard route, a "Dashboard" link is shown
    as the primary call to action.
    """

    def get_element(self) -> str:
        """
        Returns:
            The HTML element tag for this component.
        """
        return "nav"

    def on_create(self) -> None:
        """
        Builds the brand mark, navigation links, hamburger button,
        and the inline toggle script.
        """
        super().on_create()
        
        # Set class
        self.klass = "wc-nav"
        
        # Add children
        self.add_children([
            self.build_brand(),
            self.build_links(),
            self.build_burger(),
            self.build_toggle_script(),
        ])

    def build_brand(self) -> Container:
        """
        Returns the brand mark with animated pulse dot.

        Returns:
            A Container rendered as an anchor to the official site.
        """
        return Container(
            element="a",
            klass="wc-nav-brand",
            props={
                "href": SITE_URL,
                "target": "_blank",
                "rel": "noopener noreferrer",
            },
            children=[
                Container(element="span", klass="wc-nav-dot"),
                Container(element="span", text="Duck Framework"),
            ],
        )

    def build_links(self) -> Container:
        """
        Returns the navigation link list — shown inline on desktop and
        as a full-width drawer on mobile.

        Returns:
            A Container holding the navigation link anchors.
        """
        links = [
            build_link("wc-nav-link", "Docs", DOCS_URL),
            build_link("wc-nav-link", "Site", SITE_URL),
            build_link("wc-nav-link", "Contribute", CONTRIBUTE_URL),
        ]

        # Append a highlighted dashboard link when one is registered
        dashboard_url = resolve_dashboard_url()

        if dashboard_url:
            links.append(
                build_link(
                    "wc-nav-link wc-nav-link-cta",
                    "Dashboard",
                    dashboard_url,
                    external=False,
                    icon="arrow_right",
                )
            )

        return Container(id="wc-nav-links", klass="wc-nav-links", children=links)

    def build_burger(self) -> Container:
        """
        Returns the hamburger button shown only on mobile.

        Clicking it toggles the `wc-nav-open` class on the nav,
        which slides the link drawer into view and animates the
        burger bars into an X.

        Returns:
            A Container rendered as a <button> element.
        """
        return Container(
            element="button",
            klass="wc-nav-burger",
            id="wc-nav-burger",
            props={
                "aria-label": "Toggle navigation",
                "aria-expanded": "false",
                "aria-controls": "wc-nav-links",
                "type": "button",
                "style": "touch-action:manipulation;-webkit-tap-highlight-color:transparent;",
            },
            children=[Container(element="span", klass="wc-burger-bar") for _ in range(3)],
        )

    def build_toggle_script(self) -> Container:
        """
        Returns an inline script that wires the burger button toggle.

        The script is intentionally tiny — it just flips the
        `wc-nav-open` class and syncs ``aria-expanded``. All visual
        logic lives in CSS.

        Returns:
            A Container rendered as a <script> element.
        """
        return Container(
            element="script",
            inner_html=(
                "(function(){"
                "var btn=document.getElementById('wc-nav-burger');"
                "var nav=btn&&btn.closest('.wc-nav');"
                "if(!btn||!nav||btn.dataset.bound)return;"
                "btn.dataset.bound='1';"
                "btn.addEventListener('click',function(){"
                "var open=nav.classList.toggle('wc-nav-open');"
                "btn.setAttribute('aria-expanded',open);"
                "});"
                # Close the drawer when any link inside it is tapped
                "nav.querySelectorAll('.wc-nav-link').forEach(function(a){"
                "a.addEventListener('click',function(){"
                "nav.classList.remove('wc-nav-open');"
                "btn.setAttribute('aria-expanded','false');"
                "});"
                "});"
                "})();"
            ),
        )


class Footer(InnerComponent):
    """
    Bottom footer with brand attribution and quick links.

    Mirrors the navbar links so they remain reachable after
    scrolling through the full page, and includes the dashboard
    link when one is registered.
    """

    def get_element(self) -> str:
        """
        Returns:
            The HTML element tag for this component.
        """
        return "footer"

    def on_create(self) -> None:
        """
        Builds the footer brand label and link row.
        """
        super().on_create()
        
        # Set class
        self.klass = "wc-footer"
        
        # Add children
        self.add_children([
            self.build_brand(),
            self.build_links(),
        ])

    def build_brand(self) -> Container:
        """
        Returns the footer brand attribution text.

        Returns:
            A Container with the brand markup.
        """
        return Container(
            klass="wc-footer-brand",
            children=[
                Container(element="span", klass="wc-nav-dot"),
                Container(element="span", text="Duck Framework\u00a0·\u00a0Built with Python"),
            ],
        )

    def build_links(self) -> Container:
        """
        Returns the row of footer links, including a dashboard link
        when one is available for this project.

        Returns:
            A Container holding the footer link anchors.
        """
        links = [
            build_link("wc-footer-link", "Official Site", SITE_URL),
            build_link("wc-footer-link", "Documentation", DOCS_URL),
            build_link("wc-footer-link", "Contribute", CONTRIBUTE_URL),
        ]

        # Append the dashboard link when one is registered
        dashboard_url = resolve_dashboard_url()

        if dashboard_url:
            links.append(build_link("wc-footer-link", "Dashboard", dashboard_url, external=False))

        return Container(klass="wc-footer-links", children=links)

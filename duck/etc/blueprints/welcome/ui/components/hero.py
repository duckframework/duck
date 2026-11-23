"""
HeroSection component — the opening hero block of the welcome page.

Renders the eyebrow pill, heading with gradient accent text, tagline,
CTA buttons, and the pip install command card.
"""

from duck.html.components import InnerComponent
from duck.html.components.container import Container

from .config import DOCS_URL, SITE_URL
from .icons import build_icon
from .nav_footer import resolve_dashboard_url


class HeroSection(InnerComponent):
    """
    Full hero block shown at the top of the welcome card.
    """

    def get_element(self) -> str:
        """
        Returns:
            The HTML element tag for this component.
        """
        return "section"

    def on_create(self) -> None:
        """
        Builds all hero sub-blocks and assembles them into the section.
        """
        super().on_create()
        self.props["class"] = "wc-hero"

        self.add_children([
            self.build_version_pill(),
            self.build_heading(),
            self.build_tagline(),
            self.build_cta_row(),
            self.build_install_card(),
        ])

    def build_version_pill(self) -> Container:
        """
        Returns the eyebrow pill showing the installed version.

        Returns:
            A Container with the pill markup.
        """
        from duck.version import version

        return Container(
            klass="wc-version-pill",
            children=[
                Container(element="span", klass="wc-pill-dot"),
                Container(element="span", text=f"v{version}\u00a0·\u00a0Duck Framework"),
            ],
        )

    def build_heading(self) -> Container:
        """
        Returns the primary hero heading with a shimmer accent line.

        Returns:
            A Container rendered as an h1 element.
        """
        return Container(
            element="h1",
            klass="wc-hero-heading",
            children=[
                Container(element="span", text="Build web apps,"),
                Container(element="span", klass="wc-accent", text="the Python way."),
            ],
        )

    def build_tagline(self) -> Container:
        """
        Returns the tagline paragraph with a blinking cursor.

        Returns:
            A Container rendered as a p element.
        """
        return Container(
            element="p",
            klass="wc-tagline",
            children=[
                Container(
                    element="span",
                    text=(
                        "A full-stack Python web framework with a reactive "
                        "WebSocket-driven UI system. Write your entire frontend "
                        "in Python — no JavaScript required."
                    ),
                ),
                Container(element="span", klass="wc-typed-cursor"),
            ],
        )

    def build_cta_row(self) -> Container:
        """
        Returns the row of primary and secondary CTA buttons.

        When the project has a registered dashboard, the primary
        button links there instead of to the docs.

        Returns:
            A Container with both buttons.
        """
        dashboard_url = resolve_dashboard_url()

        # Pick buttons based on dashboard availability
        if dashboard_url:
            primary = self.build_button(
                "Go to Dashboard", dashboard_url, "wc-btn-primary", "arrow_right", external=False
            )
            secondary = self.build_button("Read the Docs", DOCS_URL, "wc-btn-ghost", "globe")
        else:
            primary = self.build_button("Get Started", DOCS_URL, "wc-btn-primary", "arrow_right")
            secondary = self.build_button("Official Site", SITE_URL, "wc-btn-ghost", "globe")

        return Container(klass="wc-cta-row", children=[primary, secondary])

    def build_button(
        self,
        label: str,
        url: str,
        klass: str,
        icon: str,
        external: bool = True,
    ) -> Container:
        """
        Returns a link-styled button.

        Args:
            label: Button text.
            url: Link destination.
            klass: CSS class for the button style.
            icon: Icon name from icons.ICONS.
            external: Whether to open the link in a new tab.

        Returns:
            A Container rendered as an anchor element.
        """
        props = {"href": url}

        # Open external links in a new tab
        if external:
            props.update({"target": "_blank", "rel": "noopener noreferrer"})

        return Container(
            element="a",
            klass=klass,
            props=props,
            children=[build_icon(icon), Container(element="span", text=label)],
        )

    def build_install_card(self) -> Container:
        """
        Returns the pip install command card with clipboard copy on click.

        Returns:
            A Container styled as the install card.
        """
        return Container(
            id="wc-install-card",
            klass="wc-install-card",
            children=[
                Container(element="span", klass="wc-install-prompt", text="$"),
                Container(element="span", klass="wc-install-cmd", text="pip install duckframework"),
                Container(element="span", klass="wc-install-copy", id="wc-copy-label", text="copy"),
            ],
        )

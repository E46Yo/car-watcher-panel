from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Listing:
    site: str
    id: str
    title: str
    url: str
    price: int | None = None
    details: list[str] = field(default_factory=list)  # e.g. mileage, year, seller
    text: str = ""          # everything we can keyword-match against
    image: str | None = None
    year: int | None = None
    engine: float | None = None   # litres, if we could read it


class SiteError(Exception):
    """Raised when a site blocks us or changes its layout."""


class SitePaused(SiteError):
    """The site is blocking us, so we're deliberately leaving it alone for a while."""

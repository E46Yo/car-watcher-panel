"""AutoTrader UK. Uses the same data feed the AutoTrader website itself uses."""
import json
import re
import uuid

from . import Listing, SiteError

BASE = "https://www.autotrader.co.uk"

QUERY = """
query SearchResultsListingsGridQuery($filters:[FilterInput!]!,$channel:Channel!,$page:Int,
  $sortBy:SearchResultsSort,$listingType:[ListingType!],$searchId:String!){
  searchResults(input:{facets:[],filters:$filters,channel:$channel,page:$page,sortBy:$sortBy,
                       listingType:$listingType,searchId:$searchId}){
    listings{ ... on SearchListing{
      advertId title subTitle attentionGrabber price vehicleLocation sellerType images
      badges{ type displayText }
      trackingContext{ advertContext{ make model year price } }
    }}
  }
}"""

# config key -> AutoTrader filter name
FILTER_MAP = {
    "make": "make",
    "model": "model",
    "fuel_type": "fuel_type",
    "transmission": "transmission",
    "body_type": "body_type",
    "min_engine_size": "min_engine_size",
    "max_engine_size": "max_engine_size",
    "keywords": "keywords",
    "postcode": "postcode",
    "distance": "distance",
}


def build_filters(search: dict) -> list[dict]:
    at = search.get("autotrader", {}) or {}
    filters = [{"filter": "price_search_type", "selected": ["total"]}]
    for key, name in FILTER_MAP.items():
        if at.get(key) not in (None, ""):
            filters.append({"filter": name, "selected": [str(at[key])]})
    if search.get("max_price"):
        filters.append({"filter": "max_price", "selected": [str(search["max_price"])]})
    # min_price and years are checked by our own filter in watcher.py
    return filters


def parse(data: dict) -> list[Listing]:
    if data.get("errors"):
        raise SiteError("AutoTrader said: " + data["errors"][0].get("message", "unknown error"))
    results = (data.get("data") or {}).get("searchResults") or {}
    out = []
    for item in results.get("listings") or []:
        ad_id = item.get("advertId")
        if not ad_id:
            continue
        ctx = ((item.get("trackingContext") or {}).get("advertContext")) or {}
        title = " ".join(x for x in [item.get("title"), item.get("subTitle")] if x)
        details = [b["displayText"] for b in item.get("badges") or []
                   if b.get("type") in ("MILEAGE", "REGISTERED_YEAR")]
        seller = {"PRIVATE": "Private seller", "TRADE": "Dealer"}.get(item.get("sellerType"))
        if seller:
            details.append(seller)
        if item.get("vehicleLocation"):
            details.append(re.sub(r"\s*\(.*\)$", "", item["vehicleLocation"]))
        imgs = item.get("images") or []
        out.append(Listing(
            site="AutoTrader",
            id=str(ad_id),
            title=title,
            url=f"{BASE}/car-details/{ad_id}",
            price=ctx.get("price") or _price(item.get("price")),
            details=details,
            text=" ".join(str(x) for x in [title, item.get("attentionGrabber")] if x),
            image=imgs[0].replace("{resize}", "w800") if imgs else None,
            year=ctx.get("year"),
        ))
    return out


def _price(s):
    if not s:
        return None
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) if digits else None


class AutoTrader:
    name = "autotrader"

    def __init__(self, session):
        self.s = session
        self.warmed_up = False

    def _warm_up(self):
        # Load the normal search page once so we get the same cookies a browser would.
        self.s.get(f"{BASE}/car-search?sort=most-recent", timeout=30)
        self.warmed_up = True

    def search(self, search: dict, page: int = 1) -> list[Listing]:
        if not self.warmed_up:
            self._warm_up()
        body = {
            "operationName": "SearchResultsListingsGridQuery",
            "query": QUERY,
            "variables": {
                "filters": build_filters(search),
                "channel": "cars",
                "page": page,
                "sortBy": "most_recent",
                "listingType": ["NATURAL_LISTING"],
                "searchId": str(uuid.uuid4()),
            },
        }
        r = self.s.post(
            f"{BASE}/at-gateway?opname=SearchResultsListingsGridQuery",
            data=json.dumps(body),
            headers={
                "content-type": "application/json",
                "accept": "*/*",
                "origin": BASE,
                "referer": f"{BASE}/car-search",
                "x-sauron-app-name": "sauron-search-results-app",
                "x-sauron-app-version": "2644dffd2a",
            },
            timeout=30,
        )
        if r.status_code != 200:
            self.warmed_up = False
            raise SiteError(f"AutoTrader returned HTTP {r.status_code}")
        try:
            return parse(r.json())
        except ValueError:
            raise SiteError("AutoTrader sent back something that wasn't data (probably a block page)")

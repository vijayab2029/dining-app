import logging
import os
import re
from typing import Dict, List, Optional, Any
from datetime import datetime
from zoneinfo import ZoneInfo
from curl_cffi.requests import AsyncSession
from pydantic import BaseModel, Field, ConfigDict
from cachetools import TTLCache

period_cache: TTLCache = TTLCache(maxsize=20, ttl=300)

# A menu is treated as degenerate (placeholder data, e.g. a closed hall) only when
# it is large enough to judge AND almost everything in it is a repeat.
DEGENERATE_MIN_ITEMS: int = 20
DEGENERATE_MAX_UNIQUE: int = 5
DEGENERATE_MAX_UNIQUE_RATIO: float = 0.2

# A menu is flagged limited_service when at least this share of its items (and at
# least LIMITED_SERVICE_MIN_ITEMS of them) are beverages. Deliberately conservative so
# a normal menu that merely includes a coffee station never triggers it.
LIMITED_SERVICE_RATIO: float = 0.9
LIMITED_SERVICE_MIN_ITEMS: int = 5
BEVERAGE_PATTERN = re.compile(
    r"starbucks|coffee|espresso|latte|macchiato|mocha|cappuccino|americano|"
    r"refresher|lemonade|\btea\b|hot chocolate|steamed milk|cold milk|"
    r"cortado|flat white|\broast\b|misto|creme|\bjuice\b|chai|matcha|"
    r"frappuccino|cold brew|mint majesty|\bdrink\b",
    re.IGNORECASE,
)

# Public hall name -> phrase matched against live location names. Location ids are
# never hardcoded: the provider rotates them, so they are resolved via get_location_id.
SUPPORTED_LOCATIONS: Dict[str, str] = {
    "stetson east": "stetson east",
    "international village": "international village",
    "60 belvidere": "60 belvidere",
}

BASE_URL: str = "https://apiv4.dineoncampus.com/locations/"
LOCATIONS_URL: str = (
    "https://apiv4.dineoncampus.com/sites/5751fd2b90975b60e048929a/"
    "locations-public?for_menus=true&locale=en"
)
LOCATION_MAP_KEY: str = "live"
location_cache: TTLCache = TTLCache(maxsize=1, ttl=3600)

# The API serves the coffee-only menu unless these browser fetch headers are present.
FETCH_HEADERS: Dict[str, str] = {
    "Origin": "https://new.dineoncampus.com",
    "Referer": "https://new.dineoncampus.com/",
    "Accept-Language": "en-US,en;q=0.9",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-site",
}

REQUEST_TIMEOUT_SECONDS: int = 15
CAMPUS_TZ = ZoneInfo("America/New_York")
logger = logging.getLogger("dining.upstream")

def today() -> str:
    return datetime.now(CAMPUS_TZ).date().isoformat()

async def fetch(url: str) -> Dict[str, Any]:
    async with AsyncSession(impersonate="chrome") as session:
        response = await session.get(url, headers=FETCH_HEADERS, timeout=REQUEST_TIMEOUT_SECONDS)
        if not response.ok:
            logger.error(
                "upstream non-2xx url=%s status=%s server=%s cf-ray=%s cf-mitigated=%s body=%r",
                url,
                response.status_code,
                response.headers.get("server"),
                response.headers.get("cf-ray"),
                response.headers.get("cf-mitigated"),
                response.text[:300],
            )
        response.raise_for_status()
        data = response.json()
        return data
    
def _collect_locations(node: Any, found: Dict[str, str]) -> None:
    if isinstance(node, dict):
        name, loc_id = node.get("name"), node.get("id")
        if isinstance(name, str) and isinstance(loc_id, str) and len(loc_id) == 24:
            found.setdefault(" ".join(name.lower().split()), loc_id)
        for value in node.values():
            _collect_locations(value, found)
    elif isinstance(node, list):
        for value in node:
            _collect_locations(value, found)

async def get_location_map() -> Dict[str, str]:
    if LOCATION_MAP_KEY in location_cache:
        return location_cache[LOCATION_MAP_KEY]
    found: Dict[str, str] = {}
    _collect_locations(await fetch(LOCATIONS_URL), found)
    if found:
        location_cache[LOCATION_MAP_KEY] = found
    return found

async def get_location_id(location_name: str) -> Optional[str]:
    """Resolve a hall name to its current provider id, or None if it has no live match.

    Matching is case-insensitive and tolerant: "60 belvidere" matches
    "Campus Roots at 60 Belvidere". Raises KeyError for unsupported halls.
    """
    phrase = SUPPORTED_LOCATIONS[location_name]
    live = await get_location_map()
    if phrase in live:
        return live[phrase]
    for live_name, loc_id in live.items():
        if phrase in live_name:
            return loc_id
    return None

async def get_periods(location_name: str) -> List[Dict[str, str]]:
    location_id = await get_location_id(location_name)
    if location_id is None:
        return []
    url = f"{BASE_URL}{location_id}/periods/?date={today()}"
    
    cache_key = f"periods-{location_id}-{today()}"
    if cache_key in period_cache:
        return period_cache[cache_key]

    data = await fetch(url)
    periods = data.get("periods", [])
    if periods:
        # Don't cache an empty list, so a closed hall is re-checked next time.
        period_cache[cache_key] = periods
    return periods

async def get_period_id_by_name(location_name: str, period_name: str):
    periods = await get_periods(location_name)
    for period in periods:
        if period.get("name") == period_name:
            return period["id"]
    return None

#TODO: Add Vitamin fields later if needed

class Nutrients(BaseModel):
    model_config = ConfigDict(populate_by_name = True)

    calories: float | None = Field(None, alias="Calories")
    protein: float | None = Field(None, alias = "Protein (g)")
    carbohydrates: float | None = Field(None, alias = "Total Carbohydrates (g)")
    total_fat: float | None = Field(None, alias = "Total Fat (g)")
    saturated_fat: float | None = Field(None, alias = "Saturated Fat (g)")
    trans_fat: float | None = Field(None, alias = "Trans Fat (g)")
    dietary_fiber: float | None = Field(None, alias = "Dietary Fiber (g)")
    sugar: float | None = Field(None, alias = "Sugar (g)")
    sodium: float | None = Field(None, alias = "Sodium (mg)")
    cholesterol: float | None = Field(None, alias = "Cholesterol (mg)")
    potassium: float | None = Field(None, alias = "Potassium (mg)")
    calcium: float | None = Field(None, alias = "Calcium (mg)")
    iron: float | None = Field(None, alias = "Iron (mg)")
    calories_from_fat: float | None = Field(None, alias = "Calories From Fat")

class Item(BaseModel):
    name: str = "Unknown Item"
    description: str | None = Field(None, alias = "desc")
    portion: str | None = None
    ingredients: str | None = None
    calories: int | None = None
    dietary_preferences: list[str] = []
    allergens: list[str] = []
    custom_allergens: list[str] = Field(default_factory = list, alias = "customAllergens")
    nutrients: Nutrients

class Category(BaseModel):
    name: str = "Unknown Station"
    items: list[Item]

class Menu(BaseModel):
    categories: list[Category]
    message: str | None = None
    limited_service: bool = False

def parse_valuenumeric(value: str) -> float | None:
    try:
        return float(value)
    except (ValueError, TypeError):
        return None

def parse_nutrients(raw_nutrients: list[Dict[str, Any]]) -> Nutrients:
    nutrient_dict = {}
    for nutrient in raw_nutrients:
        name = nutrient.get("name")
        value = nutrient.get("valueNumeric")
        if name is not None and value is not None:
            nutrient_dict[name] = parse_valuenumeric(value)
    return Nutrients(**nutrient_dict)

def parse_item(raw_item: Dict[str, Any]) -> Item:
    dietary_preferences = []
    allergens = []
    
    for item_filter in raw_item.get("filters", []):
        if item_filter.get("icon") == True:
            dietary_preferences.append(item_filter["name"])
        elif item_filter.get("icon") == False:
            allergens.append(item_filter["name"])

    nutrients = parse_nutrients(raw_item.get("nutrients", []))
    raw_item["dietary_preferences"] = dietary_preferences
    raw_item["allergens"] = allergens
    raw_item["nutrients"] = nutrients
    return Item(**raw_item)

def parse_category(raw_category: dict[str, Any]) -> Category:
    name = raw_category.get("name")
    items_list = []
    category_dict = {}
    
    for item in raw_category.get("items", []):
        items_list.append(parse_item(item))

    category_dict["name"] = name
    category_dict["items"] = items_list
    return Category(**category_dict)

def parse_menu(raw_menu: dict[str, Any]) -> Menu:
    raw_categories = raw_menu.get("period", {}).get("categories", [])
    categories = [parse_category(category) for category in raw_categories]
    
    return Menu(
        categories = categories
    )

async def fetch_menu(location_name: str, period_name: str) -> Menu:
    location_id = await get_location_id(location_name)
    if location_id is None:
        return Menu(categories=[])
    period_id = await get_period_id_by_name(location_name, period_name)
    if period_id is None:
        # The period list no longer contains this name (e.g. after a cache refresh).
        return Menu(categories=[])
    url = f"{BASE_URL}{location_id}/menu?date={today()}&period={period_id}"
    return parse_menu(await fetch(url))

def is_degenerate_menu(menu: Menu) -> bool:
    names = [item.name for category in menu.categories for item in category.items]
    total = len(names)
    if total < DEGENERATE_MIN_ITEMS:
        return False
    unique = len(set(names))
    return unique <= DEGENERATE_MAX_UNIQUE and unique / total <= DEGENERATE_MAX_UNIQUE_RATIO

def is_limited_service(menu: Menu) -> bool:
    names = [item.name for category in menu.categories for item in category.items]
    if len(names) < LIMITED_SERVICE_MIN_ITEMS:
        return False
    beverages = sum(1 for name in names if BEVERAGE_PATTERN.search(name))
    return beverages / len(names) >= LIMITED_SERVICE_RATIO

# --- Request path: serve from Supabase -------------------------------------------
# The provider blocks datacenter IPs, so the request path never calls it. Menus are
# written to cached_menus by scripts/sync_menus.py and read here with the public
# (publishable/anon) key; RLS allows SELECT only.

CACHED_MENUS_TABLE: str = "cached_menus"
PERIOD_ORDER: List[str] = ["Breakfast", "Lunch", "Dinner"]

class MenuStoreError(Exception):
    """Supabase is unreachable, misconfigured, or returned an error."""

def no_menu() -> Menu:
    return Menu(categories=[], message="Menu not available — please refresh today's data.")

async def query_cached_menus(params: Dict[str, str]) -> List[Dict[str, Any]]:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()
    if not url or not key:
        raise MenuStoreError("SUPABASE_URL or SUPABASE_PUBLISHABLE_KEY is not set")
    try:
        async with AsyncSession() as session:
            response = await session.get(
                f"{url}/rest/v1/{CACHED_MENUS_TABLE}",
                params=params,
                headers={"apikey": key, "Authorization": f"Bearer {key}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
    except Exception as e:
        raise MenuStoreError(f"request failed: {type(e).__name__}: {e}") from e
    if not response.ok:
        raise MenuStoreError(f"status={response.status_code} body={response.text[:300]!r}")
    return response.json()

async def get_menu(location_name: str, period_name: str) -> Menu:
    """Today's menu (America/New_York) from cached_menus. Raises KeyError for unsupported halls."""
    SUPPORTED_LOCATIONS[location_name]
    rows = await query_cached_menus({
        "select": "payload",
        "location_name": f"eq.{location_name}",
        "period_name": f"eq.{period_name}",
        "menu_date": f"eq.{today()}",
        "limit": "1",
    })
    if not rows:
        return no_menu()
    menu = Menu.model_validate(rows[0]["payload"])
    if not menu.categories:
        return no_menu()
    menu.message = None
    # Beverage-only menus are real data: flag them, never hide the items.
    menu.limited_service = is_limited_service(menu)
    return menu

async def get_cached_periods(location_name: str) -> List[Dict[str, str]]:
    """Periods with a cached menu for today, in meal order. Raises KeyError for unsupported halls."""
    SUPPORTED_LOCATIONS[location_name]
    rows = await query_cached_menus({
        "select": "period_name",
        "location_name": f"eq.{location_name}",
        "menu_date": f"eq.{today()}",
    })
    names = {row["period_name"] for row in rows}
    ordered = [p for p in PERIOD_ORDER if p in names] + sorted(names - set(PERIOD_ORDER))
    return [{"name": name} for name in ordered]

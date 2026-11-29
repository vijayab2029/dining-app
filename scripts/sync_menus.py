"""Fetch today's menus from Dine On Campus and fully refresh Supabase's cached_menus.

Run on a machine whose IP the provider does not block (datacenter IPs get a
Cloudflare 403):

    backend/venv/bin/python scripts/sync_menus.py

Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the repo-root .env.
Everything is fetched into memory first; the table is wiped and rewritten only
if at least one menu was fetched successfully.
"""

import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from curl_cffi import requests  # noqa: E402
from services.dining_service import (  # noqa: E402
    SUPPORTED_LOCATIONS,
    fetch_menu,
    get_location_id,
    get_periods,
    is_degenerate_menu,
    is_limited_service,
    period_cache,
    today,
)

PERIOD_NAMES: List[str] = ["Breakfast", "Lunch", "Dinner"]
TABLE: str = "cached_menus"
SUPABASE_TIMEOUT_SECONDS: int = 30


@dataclass
class Result:
    location: str
    period: str
    status: str  # "ok" | "skip" | "fail"
    item_count: int = 0
    detail: str = ""
    payload: Optional[Dict[str, Any]] = None


def load_config() -> tuple[str, str]:
    load_dotenv(REPO_ROOT / ".env")
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    missing = [name for name, value in (("SUPABASE_URL", url), ("SUPABASE_SERVICE_ROLE_KEY", key)) if not value]
    if missing:
        sys.exit(f"ERROR: missing {', '.join(missing)} in {REPO_ROOT / '.env'}. Nothing was fetched or written.")
    return url, key


async def fetch_location(location: str) -> List[Result]:
    try:
        location_id = await get_location_id(location)
    except Exception as e:
        return [Result(location, p, "fail", detail=f"location lookup: {type(e).__name__}: {e}") for p in PERIOD_NAMES]
    if location_id is None:
        return [Result(location, p, "fail", detail="no live location id match") for p in PERIOD_NAMES]

    try:
        available = {period.get("name") for period in await get_periods(location)}
    except Exception as e:
        return [Result(location, p, "fail", detail=f"periods: {type(e).__name__}: {e}") for p in PERIOD_NAMES]

    results: List[Result] = []
    for period in PERIOD_NAMES:
        if period not in available:
            results.append(Result(location, period, "skip", detail="period not offered today"))
            continue
        try:
            menu = await fetch_menu(location, period)
            if not menu.categories:
                # Period ids may have rotated since they were cached; refetch once.
                period_cache.pop(f"periods-{location_id}-{today()}", None)
                menu = await fetch_menu(location, period)
        except Exception as e:
            results.append(Result(location, period, "fail", detail=f"menu: {type(e).__name__}: {e}"))
            continue

        item_count = sum(len(category.items) for category in menu.categories)
        if not menu.categories or item_count == 0:
            results.append(Result(location, period, "skip", detail="empty menu"))
            continue
        if is_degenerate_menu(menu):
            results.append(Result(location, period, "skip", item_count, "degenerate placeholder menu"))
            continue

        menu.limited_service = is_limited_service(menu)
        # by_alias=True so Menu.model_validate(payload) round-trips (Item.desc, customAllergens, nutrient names).
        payload = menu.model_dump(mode="json", by_alias=True)
        detail = "limited service (beverages only)" if menu.limited_service else ""
        results.append(Result(location, period, "ok", item_count, detail, payload))
    return results


async def fetch_all() -> List[Result]:
    results: List[Result] = []
    for location in SUPPORTED_LOCATIONS:
        results.extend(await fetch_location(location))
    return results


def supabase_headers(key: str, prefer: str) -> Dict[str, str]:
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


def count_from_content_range(response: Any) -> str:
    content_range = response.headers.get("content-range", "")
    return content_range.rsplit("/", 1)[-1] if "/" in content_range else "?"


def refresh_table(url: str, key: str, rows: List[Dict[str, Any]]) -> tuple[str, str]:
    endpoint = f"{url}/rest/v1/{TABLE}"

    # PostgREST refuses an unfiltered DELETE; menu_date is NOT NULL, so this matches every row.
    deleted = requests.delete(
        endpoint,
        params={"menu_date": "not.is.null"},
        headers=supabase_headers(key, "return=minimal,count=exact"),
        timeout=SUPABASE_TIMEOUT_SECONDS,
    )
    if not deleted.ok:
        sys.exit(f"ERROR: wipe failed ({deleted.status_code}): {deleted.text[:300]}\nTable left as it was.")
    deleted_count = count_from_content_range(deleted)

    inserted = requests.post(
        endpoint,
        json=rows,
        headers=supabase_headers(key, "return=minimal,count=exact"),
        timeout=SUPABASE_TIMEOUT_SECONDS,
    )
    if not inserted.ok:
        sys.exit(
            f"ERROR: wipe succeeded ({deleted_count} rows deleted) but insert failed "
            f"({inserted.status_code}): {inserted.text[:300]}\n"
            "cached_menus is now EMPTY. Fix the error and re-run the sync."
        )
    return deleted_count, count_from_content_range(inserted)


def print_summary(results: List[Result]) -> None:
    print(f"\n{'LOCATION':<24}{'PERIOD':<11}{'ITEMS':>6}  {'STATUS':<6}  DETAIL")
    print("-" * 80)
    for r in results:
        print(f"{r.location:<24}{r.period:<11}{r.item_count:>6}  {r.status:<6}  {r.detail}")
    print("-" * 80)


def main() -> None:
    url, key = load_config()
    menu_date = today()
    print(f"Fetching menus for {menu_date} (America/New_York)...")

    results = asyncio.run(fetch_all())
    print_summary(results)

    ok = [r for r in results if r.status == "ok"]
    if not ok:
        print("\nNo menu fetched successfully. cached_menus was NOT touched (nothing wiped, nothing written).")
        sys.exit(1)

    if menu_date != today():
        sys.exit("\nERROR: the date rolled over during the fetch. Nothing written; re-run the sync.")

    rows = [
        {"location_name": r.location, "period_name": r.period, "menu_date": menu_date, "payload": r.payload}
        for r in ok
    ]
    deleted_count, inserted_count = refresh_table(url, key, rows)
    print(f"\nWipe done: deleted {deleted_count} existing row(s) from {TABLE}.")
    print(f"Wrote {inserted_count} row(s) for {menu_date}.")
    skipped = [r for r in results if r.status != "ok"]
    if skipped:
        print(f"{len(skipped)} slot(s) not written (skip/fail above); the backend will report them as not available.")


if __name__ == "__main__":
    main()

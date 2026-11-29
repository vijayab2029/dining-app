import logging
from typing import Dict, List, Any
from fastapi import APIRouter, HTTPException
from services.dining_service import (
    SUPPORTED_LOCATIONS,
    Menu,
    MenuStoreError,
    get_cached_periods,
    get_menu,
)

router = APIRouter(prefix="/api/menu", tags=["menu"])
logger = logging.getLogger("dining.menu_store")

@router.get("/", response_model_by_alias=False)
async def menu_route(location_name: str, period_name: str) -> Menu:
    try:
        return await get_menu(location_name = location_name, period_name = period_name)
    except KeyError:
        raise HTTPException(status_code = 404, detail = f"unsupported/unknown location: {location_name}")
    except MenuStoreError as e:
        logger.error("menu store read failed: %s", e)
        raise HTTPException(status_code = 503, detail = "Menu store unavailable")

@router.get("/locations")
async def locations_route() -> Dict[str, List[str]]:
    return {"supported_locations": list(SUPPORTED_LOCATIONS.keys())}

@router.get("/periods")
async def periods_route(location_name: str) -> List[Dict[str, Any]]:
    try:
        return await get_cached_periods(location_name)
    except KeyError:
        raise HTTPException(status_code = 404, detail = f"unsupported/unknown location: {location_name}")
    except MenuStoreError as e:
        logger.error("menu store read failed: %s", e)
        raise HTTPException(status_code = 503, detail = "Menu store unavailable")

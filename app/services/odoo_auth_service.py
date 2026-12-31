import logging
from typing import Any, Dict

import httpx

from app.core.config import get_settings
from app.services.odoo_response import unwrap_odoo_response

logger = logging.getLogger(__name__)


def _business_category_params(settings) -> Dict[str, Any]:
    """Return an optional BC scope without overriding Odoo server rules."""
    params: Dict[str, Any] = {}
    if settings.odoo_business_category_id is not None:
        params["business_category_id"] = settings.odoo_business_category_id
    if settings.odoo_business_category_name:
        params["business_category_name"] = settings.odoo_business_category_name
    return params


async def authenticate_odoo(client: httpx.AsyncClient) -> Dict[str, Any]:
    """
    Authenticate ke Odoo dan return session info.
    Endpoint: POST /web/session/authenticate
    
    Args:
        client: Persistent httpx.AsyncClient untuk menyimpan cookies
    """
    settings = get_settings()

    base_url = settings.odoo_base_url.rstrip("/")
    auth_url = f"{base_url}/web/session/authenticate"

    auth_payload = {
        "jsonrpc": "2.0",
        "method": "call",
        "params": {
            "db": settings.odoo_db,
            "login": settings.odoo_username,
            "password": settings.odoo_password,
        },
    }

    try:
        response = await client.post(auth_url, json=auth_payload)
        response.raise_for_status()
        data = response.json()

        if "error" in data:
            logger.error("Odoo auth error: %s", data.get("error"))
            raise RuntimeError(f"Odoo auth failed: {data.get('error')}")

        result = data.get("result") or {}
        logger.info("Odoo auth success for user: %s", result.get("login"))
        return result
    except httpx.ConnectError as exc:
        msg = f"Cannot connect to Odoo at {settings.odoo_base_url}: {exc}"
        logger.error(msg)
        raise RuntimeError(msg) from exc


async def fetch_mo_list_detailed(limit: int = 10, offset: int = 0) -> Dict[str, Any]:
    """
    Fetch detailed MO list from Odoo SCADA API.
    Maintains session across authenticate + fetch requests.
    """
    settings = get_settings()

    base_url = settings.odoo_base_url.rstrip("/")
    use_bc_api = settings.odoo_scada_api_mode.lower() in {"business_category", "bc"}
    endpoint = "/api/scada/bc/mo-list-detailed" if use_bc_api else "/api/scada/mo-list-detailed"
    mo_list_url = f"{base_url}{endpoint}"

    params = {"limit": limit, "offset": offset}
    params.update(_business_category_params(settings))
    mo_list_payload = params if use_bc_api else {
        "jsonrpc": "2.0",
        "method": "call",
        "params": params,
    }

    # Use persistent client to maintain cookies across requests
    async with httpx.AsyncClient(timeout=30.0) as client:
        # Step 1: Authenticate and get session cookie
        await authenticate_odoo(client)

        # Step 2: Fetch MO list using same client (cookies preserved)
        try:
            response = await client.post(mo_list_url, json=mo_list_payload)
            response.raise_for_status()
            data = response.json()
        except httpx.ConnectError as exc:
            msg = f"Cannot connect to Odoo at {base_url}: {exc}"
            logger.error(msg)
            raise RuntimeError(msg) from exc

    # Jangan samakan error Odoo dengan "tidak ada MO".
    result = unwrap_odoo_response(data)
    if result.get("status") == "error":
        raise RuntimeError(f"Odoo rejected MO list request: {result.get('message')}")
    return {"result": result}

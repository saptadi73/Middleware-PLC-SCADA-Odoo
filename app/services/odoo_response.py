"""Helper untuk membaca response JSON-RPC Odoo."""
from typing import Any, Dict


def unwrap_odoo_response(data: Any) -> Dict[str, Any]:
    """
    Buka envelope JSON-RPC Odoo.

    Route type='json' selalu membungkus hasil di "result", dan mengirim error
    (mis. session expired) sebagai HTTP 200 dengan key "error".
    """
    if not isinstance(data, dict):
        return {"status": "error", "message": f"Unexpected Odoo response: {data!r}"}

    error = data.get("error")
    if error:
        message = error
        if isinstance(error, dict):
            detail = error.get("data")
            message = (
                (detail.get("message") if isinstance(detail, dict) else None)
                or error.get("message")
                or error
            )
        return {"status": "error", "message": str(message)}

    result = data.get("result", data)
    if not isinstance(result, dict):
        return {"status": "error", "message": f"Unexpected Odoo result: {result!r}"}
    return result

from fastapi import APIRouter, Depends

from app.api.routes.admin import router as admin_router
from app.api.routes.auth import router as auth_router
from app.api.routes.health import router as health_router
from app.api.routes.plc import router as plc_router
from app.api.routes.scada import router as scada_router
from app.api.routes.equipment_failure import router as equipment_failure_router
from app.api.routes.logs import router as logs_router
from app.core.security import require_api_key, require_api_key_for_writes

router = APIRouter(dependencies=[Depends(require_api_key_for_writes)])
router.include_router(health_router, prefix="/api")
router.include_router(auth_router, prefix="/api")
router.include_router(scada_router, prefix="/api")
router.include_router(admin_router, prefix="/api")
router.include_router(plc_router, prefix="/api")
router.include_router(
    logs_router, prefix="/api/logs", tags=["System Logs"],
    dependencies=[Depends(require_api_key)],
)
router.include_router(equipment_failure_router)

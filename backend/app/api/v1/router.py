from fastapi import APIRouter

from app.api.v1 import (
    agents,
    ai,
    asset_bridge,
    assets,
    audit,
    auth,
    copilot,
    credentials,
    dashboard,
    executions,
    file_transfer,
    health,
    itsm,
    knowledge,
    llm,
    mcp,
    notifications,
    observability,
    schedules,
    scripts,
    terminal,
    users,
    workflows,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(credentials.router)
api_router.include_router(assets.router)
api_router.include_router(scripts.router)
api_router.include_router(llm.router)
api_router.include_router(ai.router)
api_router.include_router(copilot.router)
api_router.include_router(executions.router)
api_router.include_router(workflows.router)
api_router.include_router(itsm.router)
api_router.include_router(audit.router)
api_router.include_router(dashboard.router)
api_router.include_router(mcp.router)
api_router.include_router(observability.router)
api_router.include_router(asset_bridge.router)
api_router.include_router(terminal.router)
api_router.include_router(file_transfer.router)
api_router.include_router(schedules.router)
api_router.include_router(knowledge.router)
api_router.include_router(agents.router)
api_router.include_router(notifications.router)

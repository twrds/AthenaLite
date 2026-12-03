"""Every API router, mounted under /api by app.py."""

from __future__ import annotations

from fastapi import APIRouter

from routes import (
    agent_routes,
    app_routes,
    calendar_routes,
    chat_routes,
    claude_routes,
    connection_routes,
    device_routes,
    egress_routes,
    endpoint_routes,
    home_routes,
    live_routes,
    mail_routes,
    memory_routes,
    notes_routes,
    prefs_routes,
    setup_routes,
    skill_routes,
    state_routes,
    update_routes,
    vault_routes,
    workflow_routes,
)

api_router = APIRouter(prefix="/api")
for _module in (state_routes, prefs_routes, setup_routes, egress_routes, live_routes, chat_routes, endpoint_routes, vault_routes, mail_routes,
                calendar_routes, update_routes, agent_routes, workflow_routes, home_routes, app_routes, connection_routes, skill_routes,
                claude_routes, memory_routes, notes_routes, device_routes):
    api_router.include_router(_module.router)

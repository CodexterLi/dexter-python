"""
Model Context Protocol endpoint

Exposes application capabilities to AI agents as MCP tools. It is an inbound
adapter like the HTTP routes: a tool calls a service on behalf of the
authenticated user and shapes the result; it holds no business rules.
"""

from services.auth.api.mcp.routes import MCP_PATH, build_router
from services.auth.api.mcp.server import TOOL_GET_CURRENT_USER, TOOL_LIST_API_KEYS

__all__ = ["MCP_PATH", "TOOL_GET_CURRENT_USER", "TOOL_LIST_API_KEYS", "build_router"]

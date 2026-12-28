"""
Model Context Protocol endpoint

Exposes application capabilities to AI agents as MCP tools, on the server
FastAPI provides (app.mcp(), which is FastMCP). It is an inbound adapter like
the HTTP routes: a tool calls a service on behalf of the authenticated user and
shapes the result; it holds no business rules.
"""

from services.auth.api.mcp.openapi import MCP_PATH
from services.auth.api.mcp.server import TOOL_GET_CURRENT_USER, TOOL_LIST_API_KEYS, add_mcp

__all__ = ["MCP_PATH", "TOOL_GET_CURRENT_USER", "TOOL_LIST_API_KEYS", "add_mcp"]

"""The store's catalogue, stock and offers as an MCP server at /mcp/.

Only read tools are exposed. Callers send the staff key in X-Staff-Key.
The shopper voice agent calls the same functions in process, to keep replies fast.
"""

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse

from app.backoffice import staff_only
from app.store import tools

READ_TOOLS = (
    tools.search_products,
    tools.get_product_details,
    tools.check_stock,
    tools.get_offers,
)


def build_server() -> FastMCP:
    """A server can only be started once, so each app start builds its own."""
    server = FastMCP(
        "salesassist-store",
        stateless_http=True,
        json_response=True,
        streamable_http_path="/",
        # The staff key guards this server; the Host check only allows localhost.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    for tool in READ_TOOLS:
        server.add_tool(tool)
    return server


class McpGate:
    """Checks the staff key, then hands the request to the running server."""

    def __init__(self) -> None:
        self.app = None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        key = dict(scope["headers"]).get(b"x-staff-key", b"").decode("latin-1")
        try:
            staff_only(key)
        except HTTPException as error:
            await PlainTextResponse(error.detail, error.status_code)(
                scope, receive, send
            )
            return
        await self.app(scope, receive, send)

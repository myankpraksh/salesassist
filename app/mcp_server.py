"""The store's catalogue, stock, offers and checkout as an MCP server at /mcp/.

Callers send the staff key in X-Staff-Key. The shopper voice agent calls the same functions
in process, to keep replies fast. The tools that need a session (directions, checkout, rep
call, outcome) take the display and session as plain arguments here.
"""

from typing import Any

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse

from app.backoffice import staff_only
from app.store import tools


async def get_directions(
    from_display: str, to_display: str = "", sku: str = ""
) -> dict:
    """Walking directions from one display to another display, or to where a product is displayed.

    Args:
        from_display: The display the shopper is at, for example "34".
        to_display: The display to walk to. Empty when you give a sku.
        sku: A product SKU, to be walked to the display that shows it.
    """
    return await tools.route(from_display, to_display, sku)


async def start_checkout(
    lines: list[dict[str, Any]],
    bank: str = "",
    display_id: str = "",
    session_id: str = "",
) -> dict:
    """Start a checkout: hold the stock and give a code to pay at the billing counter.

    Args:
        lines: Products to buy, each {"sku": "CB-ASTER14-8", "qty": 1}.
        bank: The card bank, for example HDFC, so the best offer is applied. Empty if none.
        display_id: The display the shopper is at. Optional.
        session_id: The shopper's session id. Optional.
    """
    return await tools.make_checkout(lines, bank, display_id, session_id)


async def call_rep(
    display_id: str, reason: str, brief: str, session_id: str = ""
) -> dict:
    """Ask a store sales rep to come to a display.

    Args:
        display_id: The display the shopper is at.
        reason: Short reason, for example "wants price match".
        brief: One or two English lines for the rep.
        session_id: The shopper's session id. Optional.
    """
    return await tools.send_rep_request(display_id, session_id, reason, brief)


async def record_outcome(
    display_id: str,
    outcome: str,
    shopper_wanted: str = "",
    reason: str = "",
    session_id: str = "",
) -> dict:
    """Note how a shopper's visit ended.

    Args:
        display_id: The display the shopper was at.
        outcome: One of bought_or_reserved, will_think, left_without_buying, handed_to_rep.
        shopper_wanted: One short English line on what they were looking for.
        reason: If they did not buy, why, in a few English words. Empty if not said.
        session_id: The shopper's session id.
    """
    return await tools.save_outcome(
        display_id, session_id, outcome, shopper_wanted, reason
    )


# The shopper tools, and the read-only helpers the staff agent uses.
SHOPPER_TOOLS = (
    tools.search_products,
    tools.get_product_details,
    tools.check_stock,
    tools.get_offers,
    get_directions,
    start_checkout,
    tools.check_order,
    call_rep,
    record_outcome,
    tools.search_store_knowledge,
)
STAFF_HELPERS = (
    tools.list_products_in_category,
    tools.find_orders,
)
READ_TOOLS = SHOPPER_TOOLS + STAFF_HELPERS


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

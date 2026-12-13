"""The key check for the MCP server (the staff agent calls the store tools with it).

The staff web app (sign in, requests, analytics) is in app/api/ and app/services/."""

import hmac
import os

from fastapi import Header, HTTPException


def staff_only(x_staff_key: str = Header("")) -> None:
    """The MCP endpoint shows shopper data, so the deployed app needs a key."""
    expected = os.getenv("STAFF_KEY", "")
    if expected:
        if not hmac.compare_digest(x_staff_key.encode(), expected.encode()):
            raise HTTPException(403, "Wrong or missing staff key")
    elif os.getenv("K_SERVICE"):  # Set by Cloud Run
        raise HTTPException(403, "STAFF_KEY is not set")

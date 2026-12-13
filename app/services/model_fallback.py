"""Text models that fall back to a second model when the first one stalls.

gemini-3.8-flash answers in about 2 seconds, but now and then a call runs into a 504
after 15 to 25 seconds. A short time limit plus a second model keeps the staff
assistant and the summary quick even then. The voice agent does not use this."""

import logging
import os

from google.adk.models import Gemini
from google.genai import types

log = logging.getLogger(__name__)

PRIMARY = "gemini-3.8-flash"
FALLBACK = "gemini-3.5-flash"
TIMEOUT_MS = 15000


def primary_model() -> str:
    return os.getenv("STAFF_MODEL", PRIMARY)


def fallback_model() -> str:
    return os.getenv("STAFF_FALLBACK_MODEL", FALLBACK)


class FallbackGemini(Gemini):
    """Gemini that retries a failed call, once, on `fallback_model`."""

    fallback_model: str = ""

    async def generate_content_async(self, llm_request, stream=False):
        started = False
        try:
            async for response in super().generate_content_async(llm_request, stream):
                started = True
                yield response
            return
        except Exception:
            if started or not self.fallback_model or llm_request.model == self.fallback_model:
                raise
            log.warning("%s failed, trying %s", llm_request.model, self.fallback_model, exc_info=True)
        llm_request.model = self.fallback_model
        async for response in super().generate_content_async(llm_request, stream):
            yield response


def build_model() -> FallbackGemini:
    return FallbackGemini(
        model=primary_model(),
        fallback_model=fallback_model(),
        client_kwargs={"enterprise": True, "location": "global"},
        retry_options=types.HttpRetryOptions(attempts=1),
    )


def fast_config() -> types.GenerateContentConfig:
    """Low thinking and a time limit per call, for the staff agent."""
    return types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(thinking_level="LOW"),
        http_options=types.HttpOptions(timeout=TIMEOUT_MS),
    )


def generate_text(prompt: str, model: str = "") -> str:
    """One answer from `model`, or from the fallback model if that call fails."""
    from google import genai

    client = genai.Client(enterprise=True, location="global")
    config = types.GenerateContentConfig(http_options=types.HttpOptions(timeout=TIMEOUT_MS))
    last: Exception | None = None
    for name in (model or primary_model(), fallback_model()):
        try:
            return client.models.generate_content(model=name, contents=prompt, config=config).text
        except Exception as error:
            last = error
            log.warning("Text model %s failed", name, exc_info=True)
    raise last  # type: ignore[misc]

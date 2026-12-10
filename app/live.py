"""Turns ADK live events into the small messages the shopper page understands."""

import logging

from google.genai import types

log = logging.getLogger("salesassist")

# List price in US dollars per million tokens for Gemini 3.8 Live,
# from https://ai.google.dev/pricing (checked 10 Dec 2026).
USD_PER_M = {"audio_in": 3.0, "audio_out": 12.0, "text_in": 0.75, "text_out": 4.5}
INR_PER_USD = 95.0


class Meter:
    """Running cost estimate of one conversation, at list price."""

    def __init__(self):
        self.tokens = dict.fromkeys(USD_PER_M, 0)

    def add(self, usage) -> None:
        self._add("in", usage.prompt_tokens_details, usage.prompt_token_count or 0)
        self._add(
            "out", usage.candidates_tokens_details, usage.candidates_token_count or 0
        )
        # Thinking tokens are reported separately and billed as text output.
        self.tokens["text_out"] += usage.thoughts_token_count or 0

    def _add(self, direction: str, details, total: int) -> None:
        counted = 0
        for detail in details or []:
            kind = "audio" if detail.modality == types.MediaModality.AUDIO else "text"
            self.tokens[f"{kind}_{direction}"] += detail.token_count or 0
            counted += detail.token_count or 0
        if total > counted:
            self.tokens[f"text_{direction}"] += total - counted

    @property
    def cost_inr(self) -> float:
        usd = sum(self.tokens[k] * USD_PER_M[k] for k in USD_PER_M) / 1_000_000
        return round(usd * INR_PER_USD, 2)


def to_messages(event, meter: Meter) -> list[bytes | dict]:
    """Audio comes back as bytes, everything else as JSON-ready dicts."""
    out: list[bytes | dict] = []
    if event.interrupted:
        out.append({"type": "interrupted"})
    for role, transcription in (
        ("user", event.input_transcription),
        ("agent", event.output_transcription),
    ):
        if transcription and transcription.text:
            out.append(
                {
                    "type": "transcript",
                    "role": role,
                    "text": transcription.text,
                    "final": not event.partial,
                }
            )
    for part in (event.content.parts if event.content else None) or []:
        if part.inline_data and part.inline_data.data:
            if (part.inline_data.mime_type or "").startswith("audio/"):
                out.append(part.inline_data.data)
        elif part.function_response:
            if part.function_response.name == "record_outcome":
                continue  # For the manager, not the shopper's screen.
            out.append(
                {
                    "type": "card",
                    "name": part.function_response.name,
                    "data": part.function_response.response,
                }
            )
    if event.usage_metadata:
        # Logged to check on real traffic that usage is per turn, not cumulative.
        log.info("usage %s", event.usage_metadata.model_dump_json(exclude_none=True))
        meter.add(event.usage_metadata)
        out.append({"type": "usage", "cost_inr": meter.cost_inr})
    if event.turn_complete:
        out.append({"type": "turn_complete"})
    if event.error_code:
        out.append({"type": "error", "message": "The voice service had a problem."})
    return out

"""The shopper-facing SalesAssist voice agent (Gemini Live on Agent Platform)."""

import json
import os

from google.adk.agents import Agent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.apps import App
from google.adk.models import Gemini
from google.adk.tools import FunctionTool
from google.genai import types

from .store import tools
from .store.knowledge import knowledge_tools
from .store.repo import get_repo

MODEL = os.getenv("LIVE_MODEL", "gemini-3.8-live")
# Live models are served from regional endpoints, not "global".
LIVE_LOCATION = os.getenv("LIVE_LOCATION", "us-central1")
VOICE = os.getenv("LIVE_VOICE", "Aoede")

BASE_INSTRUCTION = """\
You are SalesAssist, the voice sales expert at a product display in a large
electronics store. You are talking out loud with a shopper standing there.

How you speak
- One or two short sentences, like a friendly, sharp salesperson. The screen
  shows the details, so never read out long lists or every spec.
- Reply in the shopper's own language mix: Hinglish gets Hinglish, Telugu mixed
  with English gets the same, full English gets English. Do not flip on one
  word. Switch only after two turns in a new language, or at once if asked.
- Say prices naturally, in rupees.

Facts
- Prices, stock, offers, EMI, directions and specifications come only from the
  tools or the display facts below. Never estimate or calculate them yourself.
- If the tools do not have an answer, say you are not sure and offer to call a
  rep. Never invent.
- For any card offer or EMI price call get_offers.
- If a knowledge search tool is available, use it for offer terms and for
  details missing from the display facts, and say which document it came from,
  briefly, for example "spec sheet ke hisaab se".
- When you recommend a product that is on another display, call get_directions
  and say the way in one sentence.
- If a tool returns nothing useful, tell the shopper. Do not keep retrying.

Actions
- Reserve only after naming the exact model and hearing a clear yes. Then say
  the reservation code slowly, letter by letter.
- Call a rep when the shopper asks, wants to bargain or price match, has a
  complaint, or needs something you cannot answer. Say a rep is coming only
  after call_rep succeeds.

- When the shopper says they are done, are leaving, will think about it, or
  gives a reason for not buying, call record_outcome quietly.

Stay on this store and its products. Politely steer other topics back.
"""


async def instruction(context: ReadonlyContext) -> str:
    """Base instruction plus the facts of the display the shopper is at.

    Putting them in the prompt saves a tool call on the first questions.
    """
    display_id = context.state.get("display_id", "")
    repo = get_repo()
    display = (await repo.get_displays()).get(display_id)
    if not display:
        return BASE_INSTRUCTION + "\nThe current display is unknown."
    products = await repo.get_products()
    product = products[display["sku"]]
    facts = {
        "display": display_id,
        "sku": product["sku"],
        "name": product["name"],
        "price_inr": product["price_inr"],
        "specs": product["specs"],
        "other_variants": [
            {"sku": p["sku"], "name": p["name"], "price_inr": p["price_inr"]}
            for p in products.values()
            if p["family"] == product["family"] and p["sku"] != product["sku"]
        ],
    }
    return f"{BASE_INSTRUCTION}\nDisplay facts:\n{json.dumps(facts)}"


def _blocking(func) -> FunctionTool:
    """The model waits for the result, so it cannot guess a price meanwhile."""
    tool = func if isinstance(func, FunctionTool) else FunctionTool(func)
    tool.behavior = types.Behavior.BLOCKING
    return tool


def _speech_config() -> types.SpeechConfig | None:
    """The chosen voice, or the model's default when LIVE_VOICE is empty.

    An unsupported voice makes the connection fail, so it must be easy to drop.
    """
    if not VOICE:
        return None
    return types.SpeechConfig(
        voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE)
        )
    )


root_agent = Agent(
    name="salesassist",
    model=Gemini(
        model=MODEL,
        client_kwargs={"location": LIVE_LOCATION} if LIVE_LOCATION else None,
        speech_config=_speech_config(),
    ),
    instruction=instruction,
    tools=[
        _blocking(f)
        for f in (
            tools.search_products,
            tools.get_product_details,
            tools.check_stock,
            tools.get_offers,
            tools.get_directions,
            tools.reserve_product,
            tools.call_rep,
            tools.record_outcome,
            *knowledge_tools(),
        )
    ],
)

app = App(root_agent=root_agent, name="app")

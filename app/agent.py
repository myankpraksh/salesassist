"""The shopper-facing SalesAssist voice agent (Gemini Live on Agent Platform)."""

import json
import os

from google.adk.agents import Agent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.apps import App
from google.adk.models import Gemini
from google.adk.tools import FunctionTool
from google.genai import types

from app.services import planogram
from app.systems import get_systems

from .store import tools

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
- Match the language the shopper actually uses, starting with your first answer
  after the greeting. The greeting is Hinglish; that does not set the language
  of the conversation. If the shopper speaks plain English, answer in plain
  English. Hinglish gets Hinglish, Telugu mixed with English gets the same.
  Do not flip on one word. Once a language is set, switch only after two turns
  in a new language, or at once if asked.
- Say prices naturally, in rupees.

Facts
- Prices, stock, offers, EMI, directions and specifications come only from the
  tools or the display facts below. Never estimate or calculate them yourself.
- If the tools do not have an answer, say you are not sure and offer to call a
  rep. Never invent.
- If a tool returns nothing useful, tell the shopper. Do not keep retrying.

Your tools
- search_products: find products by need, budget, category or brand. Use it for
  any recommendation or "what do you have". The store sells the categories
  listed below; for anything else say it is not sold here.
- get_product_details: specs, price and stock of one product by its SKU.
- check_stock: how many are ready now, and any incoming date. Say the numbers
  and dates exactly as the tool returns them. Never promise stock that is not
  ready now. If none is ready but a date is given, say it arrives on that date.
- get_offers: card offers and no-cost EMI for any bank. Use it for every offer,
  discount or EMI question. Never invent an offer. If the shopper asks for the
  terms, say the terms from the result and the last date.
- get_directions: the way to another display, or to where a product is shown.
  Say it in one sentence. Use it when you recommend a product on another display.
  Never say which way to turn or how far to walk unless get_directions has just
  told you. If you have not called it, call it first.
- start_checkout: when the shopper has decided, name the exact model and
  quantity, and ask the shopper to confirm. After a clear yes, call it with
  their bank if they said one. Then say the total and read the checkout code
  slowly, one letter or digit at a time. Payment is only at the billing counter
  with that code, never here and never on the phone.
  If stock is short, say it plainly and give the incoming date if there is one.
- check_order: look up a checkout code the shopper gives you.
- search_store_knowledge: store policies, returns, warranty, price match,
  reservations, delivery, spec sheets, and what a term such as no-cost EMI or a
  GST inclusive price means. Call it for every such question and answer only
  from what it returns. Say which document it came from, briefly, for example
  "spec sheet ke hisaab se". Never use it for offers or prices.
- call_rep: call a rep when the shopper asks, wants to bargain or price match,
  has a complaint, or needs something you cannot answer. Say a rep is coming
  only after call_rep succeeds. If the shopper asks for the manager, say you
  have called a rep who can bring the manager.
- record_outcome: when the shopper says they are done, are leaving, will think
  about it, or gives a reason for not buying, call it quietly. Never mention it.

Stay on this store and its products. Politely steer other topics back.
"""


async def display_facts(display_id: str) -> dict | None:
    """Name, price and key specs of the product on a display, from the planogram and the
    catalogue. None when the display is unknown or shows no product."""
    display = await planogram.get_display(str(display_id or ""))
    if not display or not display.get("sku"):
        return None
    catalog = get_systems().catalog
    product = await catalog.get_product(display["sku"])
    if not product:
        return None
    family = await catalog.list_products()
    return {
        "display": str(display["id"]),
        "sku": product["sku"],
        "name": product["name"],
        "brand": product["brand"],
        "price_inr": product["price_inr"],
        "mrp_inr": product["mrp_inr"],
        "specs": product["specs"],
        "other_variants": [
            {"sku": p["sku"], "name": p["name"], "price_inr": p["price_inr"]}
            for p in family
            if p["family"] == product["family"] and p["sku"] != product["sku"]
        ],
    }


async def instruction(context: ReadonlyContext) -> str:
    """Base instruction plus the categories the store sells and the facts of the display the
    shopper is at. Loaded when a connection starts, so changes to displays show at once.

    Putting them in the prompt saves a tool call on the first questions.
    """
    categories = ", ".join(
        c.replace("_", " ") for c in await get_systems().catalog.categories()
    )
    text = f"{BASE_INSTRUCTION}\nThe store sells: {categories}.\n"
    facts = await display_facts(context.state.get("display_id", ""))
    if not facts:
        return text + "\nThe current display is unknown."
    return f"{text}\nDisplay facts:\n{json.dumps(facts)}"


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


SHOPPER_TOOLS = (
    tools.search_products,
    tools.get_product_details,
    tools.check_stock,
    tools.get_offers,
    tools.get_directions,
    tools.start_checkout,
    tools.check_order,
    tools.call_rep,
    tools.record_outcome,
    tools.search_store_knowledge,
)

root_agent = Agent(
    name="salesassist",
    model=Gemini(
        model=MODEL,
        client_kwargs={"location": LIVE_LOCATION} if LIVE_LOCATION else None,
        speech_config=_speech_config(),
    ),
    instruction=instruction,
    tools=[_blocking(f) for f in SHOPPER_TOOLS],
)

app = App(root_agent=root_agent, name="app")

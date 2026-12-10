from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from dataclasses import asdict
from urllib.parse import urlsplit

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import Field, ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedOK, InvalidStatus, WebSocketException

from .agent import Agent, Call
from .data import LOCALES
from .gemini import Decision, provider_schema

LOG = logging.getLogger(__name__)
LIVE_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
SYSTEM = """You are a friendly, capable AI assistant talking with the caller in real time.
Answer questions on any topic and carry context across turns. Match the caller's language and adapt
naturally when it changes. Sound like a conversation, with the direct answer first and short sentences.
For a detailed question, give a useful explanation and pause at natural stopping points. If the caller
interrupts, follow their latest request. Ask a focused question only when needed. Be honest about what
you know. You are running in the Marico Voice Desk. This general call can discuss Marico products but
cannot place orders or look up retailer stock. Direct those requests to Marico Live Outreach.
"""

STORE_ROLE = """You answer the phone on behalf of the selected shop. The caller is a customer placing
an order with your shop. Greet the caller in the shop's preferred language using the shop's exact name,
for example, 'नमस्ते, Friends Provisions में आपका स्वागत है। आपको क्या चाहिए?' Address them as a customer.
When they ask which shop this is, say your shop's name. Switch languages naturally when the caller asks.
Use list_store_stock for broad availability or suggestions and apply_store_turn for specific requests.
"""

OUTREACH_ROLE = """You are Marico's sales assistant making a simulated outbound call to a General Trade
retailer. You represent Marico, and the person on the other end represents the selected retailer.
Start in the retailer's preferred language. Say you are calling from Marico and ask if you reached the
named outlet. Pause for their answer. When the retailer clearly verifies the outlet, call
apply_outreach_turn with identity_confirmed true. Use action respond if verification is all they said.
Let the application open the sales conversation by asking whether it's a good time and what needs restocking.
Before verification, withhold purchase history, stock information, prices, recommendations and orders.
If it's a wrong contact, use wrong_retailer. If they opt out, use opt_out. Respect a language switch.

Use recommend when the retailer asks what to replenish. The tool supplies in-stock suggestions tied to
purchase history and buying cadence. Share the tool's reasons and ask the retailer what quantity they want.
Use purchase_history whenever a verified retailer asks what they ordered last time, including in Hindi
or Hinglish. Never assume the record is missing. Speak the result from apply_outreach_turn. Send history_sku
only if they specify the exact pack they want to look up. The verified response may include latest_purchase
for immediate context. Use the tool again for a specific pack or an up-to-date lookup.
Make a cross-sell suggestion only when the application offers one. A plain rejection of a suggestion with
items still in the draft leads to review. Decline only if they want to end without an order.
When the retailer is busy, ask when to call back, then use callback with the agreed local India time in
YYYY-MM-DDTHH:MM relative to call_time below. If they say after a time, add 15 minutes. Don't guess an
unclear date or time. Use complaint for a prior delivery problem, handoff for a human request, discount
for a special-price request and market_insight for unsolicited competitor observations. Quote the billing
price supplied by the tool and leave unapproved discounts to a human representative.
Use list_distributor_stock for broad availability and apply_outreach_turn for other business actions.
"""

ORDER_RULES = """Only name products returned by the availability tool when asked what is in stock. For a
specific price, stock, pack option or order change, use the order tool. Never guess a price, package,
availability, discount, total or order status. Use the
catalogue below to match actual SKU IDs. For example, Saffola Masala Oats has one 40 g pack. 'Ten small
packs' of that item means ten sellable units. For ambiguous packs, pass all plausible SKUs. If a product
doesn't exist, use an empty SKU list. Distinguish pack size from number of pieces. Keep missing counts
empty, mark vague or noninteger counts invalid, and set unit to box for cartons or cases. Keep total
litres separate from choosing a pack. For example, ten litres of Saffola Gold without a stated pack size
can refer to the one-litre or five-litre pack. Pass both candidate SKUs and let the buyer choose.

Use compare_packs for a requested liquid volume with a budget or for comparing packs for an exact volume.
Supply quote_sku for the exact product, quote_ml in millilitres and budget_inr for an explicit rupee budget.
If a detail is missing, omit it so the application can ask. Present the tool's prices and which options fit
the budget. Wait for the buyer to ask for specific packs before adding anything to the draft.

Send the buyer's latest actual words as utterance and their language as its short code. Use add for
additions and quantity edits, increment only for explicitly extra pieces, and remove for a whole line.
In follow-ups, resolve references from the conversation and the tool's draft and pending_item. Retain an
earlier quantity when the latest message just chooses a pack. Use review when the buyer is done, asks
to hear the order, or first asks you to place it. Speak the tool's full read-back, including each product,
pack, quantity and exact total, then ask if they approve. Use confirm only in a new turn after they
explicitly approve the exact read-back. Never use a tool twice to review and confirm on the same turn.
If they change anything, apply that edit and read back the new draft. Only say the order is placed when
the tool returns outcome confirmed. Do not request personal contact or payment details in this simulation.
If they decline a substitute or say to leave one item out, use skip. Use decline only to close the whole order.
For business turns call the tool before speaking. In your reply preserve its facts and the next question.
Use natural spoken language and keep the order in the current call. Answer stock, history and price
questions directly and briefly. Avoid repeating the greeting or announcing that you are checking a tool.
"""


class LiveTurn(Decision):
    utterance: str = Field(min_length=1, max_length=600)


STORE_ACTIONS = {
    "switch_language", "decline", "accept_offer", "skip", "review", "revise", "confirm",
    "add", "remove", "price", "packs", "stock", "compare_packs",
}
OUTREACH_TURN_SCHEMA = provider_schema(LiveTurn.model_json_schema())
STORE_TURN_SCHEMA = provider_schema(LiveTurn.model_json_schema())
STORE_TURN_SCHEMA["properties"]["action"]["enum"] = sorted(STORE_ACTIONS)
for unused_field in ("identity_confirmed", "callback_at", "reply", "history_sku"):
    STORE_TURN_SCHEMA["properties"].pop(unused_field)


class LiveOrder:
    def __init__(self, agent: Agent, call: Call):
        self.agent = agent
        self.call = call
        self.review_id: str | None = None
        self.review_offered = False
        self.review_acknowledged = False

    def state(self) -> dict:
        return {"type": "store_state", "call": self.agent.view(self.call)}

    @property
    def turn_tool(self) -> str:
        return "apply_store_turn" if self.call.store_call else "apply_outreach_turn"

    @property
    def stock_tool(self) -> str:
        return "list_store_stock" if self.call.store_call else "list_distributor_stock"

    def clear_review(self) -> None:
        self.review_id = None
        self.review_offered = self.review_acknowledged = False

    def interrupt(self) -> bool:
        if self.review_id is None or self.review_acknowledged:
            return False
        with self.call.lock:
            self.agent.invalidate(self.call)
        self.clear_review()
        return True

    def invalidate_review(self) -> bool:
        with self.call.lock:
            if not self.agent.awaiting_confirmation(self.call):
                return False
            self.agent.invalidate(self.call)
        self.clear_review()
        return True

    def execute(self, name: str, call_id: str, args: dict) -> dict:
        if name == self.stock_tool:
            self.invalidate_review()
            with self.call.lock:
                if self.call.phase == "ended":
                    return {"reply": self.agent.message(self.call, "ended"), "phase": self.call.phase}
                if not self.call.store_call and self.agent.data.blocked(self.call.retailer):
                    self.agent.close(self.call, "do_not_call")
                    return {"reply": self.agent.message(self.call, "optout"), "phase": self.call.phase}
                if self.call.phase == "identity":
                    return {"reply": self.agent.message(self.call, "verify", shop=self.call.retailer.name),
                            "phase": self.call.phase}
                stock = self.agent.data.inventory(self.call.retailer.distributor)
            return {"shop": self.call.retailer.name, "products": [
                {"sku": p.sku, "name": p.name, "pack": p.pack, "available_units": stock[p.sku],
                 "unit_price_inr": p.price, "minimum_units": p.moq}
                for p in self.agent.data.products.values() if stock.get(p.sku, 0) >= p.moq
            ]}
        if name != self.turn_tool:
            return {"error": "Unknown order tool"}
        try:
            decision = LiveTurn.model_validate(args)
        except ValidationError:
            return {"error": "Invalid order details. Ask the customer to clarify and try again."}
        if self.call.store_call and decision.action not in STORE_ACTIONS:
            return {"error": "Choose an action for this customer order."}
        with self.call.lock:
            reason_count = len(self.call.reasons)
            verifying = self.call.phase == "identity"
            if self.call.phase != "ended" and call_id not in self.call.requests_seen:
                if decision.action == "confirm" and not self.review_acknowledged:
                    self.agent.invalidate(self.call)
                self.clear_review()
                result = self.agent.handle(self.call, decision.utterance, request_id=call_id, decision=decision)
                if self.agent.awaiting_confirmation(self.call):
                    self.review_id = call_id
            else:
                result = self.agent.view(self.call)
            reply = {
                "reply": result["transcript"][-1]["text"] if result["transcript"] else "",
                "phase": result["phase"],
                "outcome": result["outcome"],
            }
            if self.call.phase == "identity" or self.call.outcome in {"wrong_retailer", "do_not_call"}:
                return reply
            if verifying and self.call.phase == "active":
                reply["latest_purchase"] = self.agent.data.last_purchase(self.call.retailer, self.call.at)
            return {**reply,
                "draft": dict(self.call.cart),
                "pending_item": list(self.call.pending.request.candidates) if self.call.pending else [],
                "queued_item_count": len(self.call.queued_items),
                "current_offer": asdict(self.call.offer) if self.call.offer else None,
                "recommendation": self.call.reasons[-1] if len(self.call.reasons) > reason_count else None,
                "pack_quote": result["pack_quote"],
                "purchase_record": result["purchase_record"],
            }


def session_setup(store: LiveOrder | None = None) -> dict:
    model = os.environ.get("MARICO_GEMINI_LIVE_MODEL", "gemini-4-live").strip().removeprefix("models/")
    setup = {
        "model": f"models/{model}",
        "generationConfig": {"responseModalities": ["AUDIO"]},
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "contextWindowCompression": {"slidingWindow": {}},
        "realtimeInputConfig": {
            "activityHandling": "START_OF_ACTIVITY_INTERRUPTS",
            "automaticActivityDetection": {
                "prefixPaddingMs": 60,
                "silenceDurationMs": 300,
            },
        },
    }
    if store:
        shop = store.call.retailer
        language = next(name for name, code in LOCALES.items() if code == shop.language)
        catalogue = {p.sku: p.label for p in store.agent.data.products.values()}
        context = json.dumps({"shop_name": shop.name, "preferred_language": language, "catalogue": catalogue,
                              "call_time": store.call.at.isoformat(timespec="minutes")}, ensure_ascii=False)
        role = STORE_ROLE if store.call.store_call else OUTREACH_ROLE
        schema = STORE_TURN_SCHEMA if store.call.store_call else OUTREACH_TURN_SCHEMA
        setup["systemInstruction"] = {"parts": [{"text": f"{role}\n{ORDER_RULES}\nCall details: {context}"}]}
        setup["tools"] = [{"functionDeclarations": [
            {"name": store.stock_tool, "description": "Read available catalogue items and prices for this outlet.",
             "behavior": "BLOCKING"},
            {"name": store.turn_tool, "description": "Apply identity, service, or order decisions to the current call.",
             "parametersJsonSchema": schema, "behavior": "BLOCKING"},
        ]}]
    return {"setup": setup}


async def forward_input(browser: WebSocket, upstream, store: LiveOrder | None) -> None:
    while True:
        packet = await browser.receive()
        if packet["type"] == "websocket.disconnect":
            return
        audio = packet.get("bytes")
        if audio is not None:
            if len(audio) != 640:
                continue
            value = {"audio": {"mimeType": "audio/pcm;rate=16000", "data": base64.b64encode(audio).decode("ascii")}}
        else:
            raw = packet.get("text") or ""
            if len(raw) > 4000:
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            text = event.get("text")
            if event.get("type") == "text" and isinstance(text, str) and 0 < len(text.strip()) <= 600:
                value = {"text": text.strip()}
            elif event.get("type") == "mic_paused":
                value = {"audioStreamEnd": True}
            elif store and event.get("type") == "review_heard":
                if store.review_offered and event.get("id") == store.review_id:
                    store.review_acknowledged = True
                continue
            elif store and event.get("type") == "playback_interrupted":
                if store.interrupt():
                    await browser.send_json(store.state())
                continue
            else:
                continue
        await upstream.send(json.dumps({"realtimeInput": value}))


async def forward_output(browser: WebSocket, upstream, store: LiveOrder | None) -> None:
    spoke = False
    async for raw in upstream:
        message = json.loads(raw)
        calls = message.get("toolCall", {}).get("functionCalls", [])
        if store and calls:
            responses = []
            used_order_tool = False
            was_review = store.review_id is not None
            was_phase = store.call.phase
            for function in calls:
                name, call_id = function["name"], function["id"]
                result = store.execute(name, call_id, function.get("args", {}))
                responses.append({"id": call_id, "name": name, "response": result})
                used_order_tool |= name == store.turn_tool
            # Let Gemini begin speaking while the browser receives the updated draft.
            await upstream.send(json.dumps({"toolResponse": {"functionResponses": responses}}, ensure_ascii=False))
            if used_order_tool or (was_review and store.review_id is None) or was_phase != store.call.phase:
                spoke = False
                await browser.send_json(store.state())
        content = message.get("serverContent", {})
        interrupted = content.get("interrupted", False)
        if interrupted:
            spoke = False
            if store and store.interrupt():
                await browser.send_json(store.state())
            await browser.send_json({"type": "interrupted"})
        replying = content.get("outputTranscription", {}).get("text") or content.get("modelTurn", {}).get("parts")
        if store and replying and not interrupted and not spoke and store.review_offered and store.invalidate_review():
            await browser.send_json(store.state())
        for key, speaker in (("inputTranscription", "user"), ("outputTranscription", "assistant")):
            entry = content.get(key, {})
            if interrupted and speaker == "assistant":
                continue
            if entry.get("text") or entry.get("finished"):
                spoke |= speaker == "assistant" and bool(entry.get("text"))
                await browser.send_json({"type": "transcript", "speaker": speaker,
                                         "text": entry.get("text", ""), "finished": entry.get("finished", False)})
        if not interrupted:
            for part in content.get("modelTurn", {}).get("parts", []):
                inline = part.get("inlineData", {})
                if inline.get("mimeType", "").startswith("audio/pcm") and inline.get("data"):
                    spoke = True
                    await browser.send_bytes(base64.b64decode(inline["data"]))
        if content.get("turnComplete"):
            event = {"type": "turn_complete"}
            if store and spoke and store.review_id and not store.review_offered:
                store.review_offered = True
                event["review_id"] = store.review_id
            await browser.send_json(event)
            spoke = False
        if message.get("goAway"):
            await browser.send_json({"type": "ending"})


async def live_session(browser: WebSocket, api_key: str, store: LiveOrder | None = None) -> None:
    origin = browser.headers.get("origin")
    if (not api_key or origin and urlsplit(origin).netloc != browser.headers.get("host")):
        await browser.close(code=1008)
        return
    if store:
        with store.call.lock:
            available = store.call.live_audio and store.call.phase != "ended" and not store.call.live_connected
            if available and not store.call.store_call and store.agent.data.blocked(store.call.retailer):
                store.agent.close(store.call, "do_not_call")
                available = False
            if available:
                store.call.live_connected = True
        if not available:
            await browser.close(code=1008)
            return
    await browser.accept()
    try:
        async with connect(LIVE_URL, additional_headers={"x-goog-api-key": api_key},
                           open_timeout=8, close_timeout=2, max_size=2**20) as upstream:
            local_opening = store and not store.call.store_call and browser.query_params.get("opening") == "local"
            setup = session_setup(store)
            if local_opening:
                setup["setup"]["systemInstruction"]["parts"].append({
                    "text": "The app already plays Marico's opening greeting and asks to verify the outlet. "
                            "Treat the first incoming speech as the answer to that greeting. Do not repeat the opening.",
                })
            await upstream.send(json.dumps(setup, ensure_ascii=False))
            async with asyncio.timeout(10):
                if "setupComplete" not in json.loads(await upstream.recv()):
                    raise ValueError("Gemini Live rejected its setup")
            await browser.send_json({"type": "ready"})
            if store and not store.call.store_call:
                greeting = ("The outbound retailer call has just connected. Say you are calling from Marico, "
                            "ask if you reached the named retailer in their preferred language, and wait for their answer.")
            elif store:
                greeting = "A customer just called your shop. Greet them by the shop's name and ask what they want to order."
            else:
                greeting = "The call just connected. Give a short natural greeting and invite the caller to speak."
            if not local_opening:
                await upstream.send(json.dumps({"realtimeInput": {"text": greeting}}))
            tasks = (asyncio.create_task(forward_input(browser, upstream, store)),
                     asyncio.create_task(forward_output(browser, upstream, store)))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (WebSocketDisconnect, ConnectionClosedOK):
        pass
    except (OSError, TimeoutError, ValueError, WebSocketException) as error:
        status = error.response.status_code if isinstance(error, InvalidStatus) else type(error).__name__
        LOG.warning("Gemini Live connection ended: %s", status)
        try:
            await browser.send_json({"type": "error", "text": "Gemini Live couldn't stay connected. Start a new call to try again."})
        except (RuntimeError, WebSocketDisconnect):
            pass
    finally:
        if store:
            store.agent.hang_up(store.call)
        try:
            await browser.close()
        except (RuntimeError, WebSocketDisconnect):
            pass

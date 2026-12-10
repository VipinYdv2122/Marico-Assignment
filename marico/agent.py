from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from threading import RLock
from uuid import uuid4

from .copy import say
from .data import BusinessError, Data, LOCALES, Retailer
from .gemini import Decision, Gemini
from .packs import VOLUME, compare_packs, millilitres
from .understanding import (
    NO, PACK_RE, Request, affirmative, bare, callback_time, canonical, confirmation, explicit_language, has,
    pick_language, requests, tag,
)


@dataclass
class Pending:
    request: Request
    action: str = "add"
    replaceable: bool = False


@dataclass
class Offer:
    sku: str
    kind: str


@dataclass
class Call:
    id: str
    retailer: Retailer
    at: datetime
    language: str
    lock: RLock = field(default_factory=RLock)
    phase: str = "identity"
    outcome: str = "active"
    cart: dict[str, int] = field(default_factory=dict)
    focus: str | None = None
    reviewed: tuple[tuple[str, int], ...] | None = None
    pending: Pending | None = None
    queued_items: list[Request] = field(default_factory=list)
    offer: Offer | None = None
    offer_made: bool = False
    human_offer: bool = False
    needs_callback_time: bool = False
    repair_count: int = 0
    transcript: list[dict] = field(default_factory=list)
    reasons: list[dict] = field(default_factory=list)
    order: dict | None = None
    task: dict | None = None
    requests_seen: set[str] = field(default_factory=set)
    store_call: bool = False
    live_audio: bool = False
    live_connected: bool = False
    pack_quote: dict | None = None
    purchase_record: dict | None = None


class Agent:
    def __init__(self, data: Data):
        self.data = data
        self.calls: dict[str, Call] = {}
        self.gemini = Gemini()

    def start(self, retailer: Retailer, at: datetime, *, store_call: bool = False, live_audio: bool = False) -> Call:
        call_id = uuid4().hex
        self.data.start(call_id, retailer, at, store_call=store_call)
        call = Call(call_id, retailer, at, retailer.language, store_call=store_call, live_audio=live_audio or store_call)
        self.calls[call_id] = call
        if store_call:
            call.phase = "active"
        else:
            self.reply(call, self.message(call, "greeting", shop=call.retailer.name))
        return call

    def message(self, call: Call, key: str, **values) -> str:
        return say(call.language, key, **values)

    def reply(self, call: Call, text: str) -> None:
        call.transcript.append(dict(speaker="agent", text=text, language=call.language))

    def view(self, call: Call) -> dict:
        with call.lock:
            lines = self.data.lines(call.cart)
            return {
                "id": call.id, "retailer_id": call.retailer.id, "language": call.language,
                "phase": call.phase, "outcome": call.outcome, "at": call.at.isoformat(),
                "transcript": call.transcript.copy(), "lines": lines, "reasons": call.reasons.copy(),
                "total_inr": sum(line["line_value_inr"] for line in lines), "order": call.order,
                "task": call.task,
                "store_call": call.store_call,
                "live_audio": call.live_audio,
                "pack_quote": call.pack_quote,
                "purchase_record": call.purchase_record,
            }

    def handle(self, call: Call, text: str, language: str | None = None, unclear=False,
               request_id: str | None = None, *, decision: Decision | None = None) -> dict:
        with call.lock:
            if call.phase == "ended" or request_id in call.requests_seen:
                return self.view(call)
            if request_id:
                call.requests_seen.add(request_id)
            if text:
                call.transcript.append(dict(speaker="retailer", text=text, language=language or call.language,
                                            unclear=bool(unclear)))
            if not call.store_call and self.data.blocked(call.retailer):
                self.close(call, "do_not_call")
                reply = self.message(call, "optout")
            elif unclear or not text.strip():
                # Any uncertainty after a read-back requires a fresh review.
                self.invalidate(call)
                reply = self.repair(call, "repeat", text)
            elif decision is not None:
                reply = self.apply_decision(call, text, decision)
            elif self.gemini.key:
                reply = self.gemini_turn(call, text, language)
            else:
                reply = self.turn(call, text, language)
            self.reply(call, reply)
            return self.view(call)

    def hang_up(self, call: Call) -> dict:
        with call.lock:
            if call.phase != "ended":
                self.close(call, "disconnected")
                self.reply(call, self.message(call, "ended"))
            return self.view(call)

    def close(self, call: Call, outcome: str) -> None:
        call.phase = "ended"
        call.outcome = outcome
        call.pack_quote = None
        call.purchase_record = None
        self.data.stop(call.id, outcome)

    def task(self, call: Call, kind: str, detail: str, *,
             at: datetime | None = None, message: str | None = None) -> str:
        try:
            call.task = self.data.task(call.id, call.retailer, kind, detail, call.at, at)
        except BusinessError:
            self.close(call, "do_not_call")
            return self.message(call, "optout")
        self.close(call, kind)
        if at:
            when = at.strftime("%d %B at %H:%M") if call.language == "en" else at.strftime("%d/%m, %H:%M")
            return self.message(call, "callback_saved", when=when)
        return self.message(call, message or kind)

    def invalidate(self, call: Call) -> None:
        call.reviewed = None
        if call.phase == "review":
            call.phase = "active"

    def repair(self, call: Call, key: str, detail: str, reply: str = "") -> str:
        call.repair_count += 1
        if call.repair_count >= 3:
            return self.task(call, "escalation", f"Agent could not resolve the request. Last turn: {detail}",
                             message="human")
        return reply or self.message(call, key)

    def awaiting_confirmation(self, call: Call) -> bool:
        return (call.phase == "review" and call.pending is None and not call.queued_items
                and call.reviewed == tuple(call.cart.items()))

    def gemini_turn(self, call: Call, original: str, recognised_language: str | None) -> str:
        products = self.data.products
        decision = self.gemini.decide({
            "intended_shop": call.retailer.name,
            "call_time": call.at.isoformat(timespec="minutes"),
            "language": call.language,
            "recognised_language": recognised_language,
            "supported_languages": LOCALES,
            "phase": call.phase,
            "awaiting_order_confirmation": self.awaiting_confirmation(call),
            "awaiting_callback_time": call.needs_callback_time,
            "offered_a_sales_rep_for_discount": call.human_offer,
            "draft_units_by_sku": call.cart,
            "focused_sku": call.focus,
            "pending_item": asdict(call.pending) if call.pending else None,
            "queued_item_count": len(call.queued_items),
            "current_offer": asdict(call.offer) if call.offer else None,
            "pack_quote": call.pack_quote,
            "catalogue": {sku: {"name": p.name, "pack": p.pack} for sku, p in products.items()},
            "recent_conversation": [
                {"speaker": entry["speaker"], "text": entry["text"][:1000]}
                for entry in call.transcript[-13:-1] if not entry.get("unclear")
            ],
            "retailer_message": original[:1000],
        })
        if decision is None:
            self.invalidate(call)
            return self.message(call, "service_retry")
        return self.apply_decision(call, original, decision)

    def apply_decision(self, call: Call, original: str, decision: Decision) -> str:
        if decision.language in LOCALES.values():
            call.language = decision.language
        action = decision.action
        if action == "switch_language":
            reply = self.message(call, "switch")
            if self.awaiting_confirmation(call):
                return f"{reply} {self.summary(call)}"
            if call.phase == "identity":
                if decision.identity_confirmed:
                    call.phase = "active"
                    call.repair_count = 0
                    return f"{reply} {self.message(call, 'welcome')}"
                return f"{reply} {self.message(call, 'verify', shop=call.retailer.name)}"
            return reply
        if action == "opt_out":
            return self.task(call, "do_not_call", original, message="optout")
        if action in {"wrong_retailer", "decline"}:
            self.close(call, "wrong_retailer" if action == "wrong_retailer" else "declined")
            return self.message(call, "wrong" if action == "wrong_retailer" else "decline")
        if action == "callback":
            self.invalidate(call)
            call.needs_callback_time = True
            try:
                local = datetime.strptime(decision.callback_at or "", "%Y-%m-%dT%H:%M")
                scheduled = local.replace(tzinfo=call.at.tzinfo)
            except ValueError:
                scheduled = None
            if scheduled is None or scheduled <= call.at:
                scheduled = callback_time(bare(original), call.at)
            if scheduled is None or scheduled <= call.at:
                return self.message(call, "callback_ask")
            return self.task(call, "callback", original, at=scheduled)
        if action in {"complaint", "handoff", "market_insight"}:
            kind, message = {"complaint": ("complaint", "complaint"), "handoff": ("escalation", "human"),
                             "market_insight": ("market_insight", "insight")}[action]
            return self.task(call, kind, original, message=message)

        if call.phase == "identity":
            if not decision.identity_confirmed:
                return self.repair(call, "verify", original, self.message(call, "verify", shop=call.retailer.name))
            call.phase = "active"
            call.repair_count = 0
            if action in {"respond", "clarify"}:
                return self.message(call, "welcome")

        if action == "confirm":
            if (decision.items or decision.replace_pending or decision.callback_at or decision.quote_sku
                    or decision.quote_ml or decision.budget_inr is not None or decision.history_sku):
                self.invalidate(call)
                return self.message(call, "revise")
            if self.awaiting_confirmation(call):
                return self.finalise(call)
        if action in {"review", "confirm"}:
            call.offer = None
            call.repair_count = 0
            return self.prepare_summary(call)

        was_review = call.phase == "review"
        self.invalidate(call)
        call.needs_callback_time = False
        call.human_offer = False
        if action == "compare_packs":
            return self.pack_comparison(call, decision.quote_sku, decision.quote_ml, decision.budget_inr)
        if action == "purchase_history":
            return self.purchase_history(call, decision.history_sku)
        if action == "clarify":
            return self.repair(call, "help", original, decision.reply.strip())
        call.repair_count = 0
        if action == "respond":
            return decision.reply.strip() or self.message(call, "help")
        if action == "revise":
            return self.message(call, "revise")
        if action == "discount":
            call.human_offer = True
            return self.message(call, "discount")
        if action == "recommend":
            return self.recommend(call)
        if action == "skip":
            return self.skip_item(call)
        if action == "accept_offer":
            if not call.offer:
                return self.prepare_summary(call)
            sku = call.offer.sku
            call.offer = None
            return self.apply(call, Request((sku,)), "add")

        products = self.data.products
        found = []
        for item in decision.items:
            candidates = tuple(sku for sku in dict.fromkeys(item.skus) if sku in products
                               and (item.pack is None or item.pack == products[sku].pack)
                               and (item.unit != "litres" or products[sku].pack.endswith(" litre")))
            found.append(Request(candidates, item.quantity, item.unit, family=True, pack=item.pack,
                                 invalid_number=item.invalid_number, increment=item.increment))
        if not found:
            return self.message(call, "choices_continued")

        pending = call.pending
        if pending and pending.action == action == "add" and not pending.replaceable and pending.request.candidates:
            if decision.replace_pending:
                call.pending = None
            elif set(found[0].candidates).isdisjoint(pending.request.candidates):
                return self.message(call, "pending_different") + " " + self.prepare_summary(call)
        return self.apply_requests(call, found, action, was_review)

    def turn(self, call: Call, original: str, language: str | None) -> str:
        text = bare(original)
        switch = explicit_language(text)
        if switch:
            call.language = switch
            msg = self.message(call, "switch")
            if call.phase == "review":
                return f"{msg} {self.summary(call)}"
            if call.phase == "identity":
                return f"{msg} {self.message(call, 'verify', shop=call.retailer.name)}"
            return msg
        call.language = pick_language(text, call.language, language)
        wants_quote = has(text, ("compare packs", "pack comparison", "budget", "within", "under", "बजट"))
        wants_history = has(text, ("what did i order", "what did we order", "last order details", "order history",
                                   "previous order details", "purchase history", "पिछली बार क्या ऑर्डर",
                                   "पिछली बार क्या मंगाया", "पिछला ऑर्डर क्या"))

        if tag(text, "optout"):
            return self.task(call, "do_not_call", original, message="optout")
        if tag(text, "wrong") or call.phase == "identity" and text in NO:
            self.close(call, "wrong_retailer")
            return self.message(call, "wrong")
        previous_issue = (has(text, ("last order", "previous order", "last delivery", "last time")) and
                          has(text, ("delivered less", "sent fewer", "missing", "damaged", "short", "wrong")))
        if tag(text, "complaint") or previous_issue:
            return self.task(call, "complaint", original)
        if tag(text, "human"):
            return self.task(call, "escalation", original, message="human")
        if tag(text, "callback") or call.needs_callback_time:
            if call.needs_callback_time and text in NO:
                self.close(call, "declined")
                return self.message(call, "decline")
            scheduled = callback_time(text, call.at)
            if scheduled:
                return self.task(call, "callback", original, at=scheduled)
            self.invalidate(call)
            call.needs_callback_time = True
            return self.message(call, "callback_ask")
        if tag(text, "insight") and (tag(text, "decline") or not tag(text, "add")):
            return self.task(call, "market_insight", original, message="insight")
        if call.phase == "active" and call.cart and text in {"no thanks", "no thank you"}:
            call.offer = None
            return self.prepare_summary(call)
        if tag(text, "decline") or has(text, ("cancel the order", "cancel my order", "ऑर्डर नहीं चाहिए")):
            self.close(call, "declined")
            return self.message(call, "decline")

        found = None
        if call.phase == "identity":
            is_yes = affirmative(text) or bool(re.match(r"^(?:yes|haan|हां|हाँ|हा|जी|speaking)(?:\s|,|।|$)", text))
            keeps_shop = bare(call.retailer.name) in text and not has(text, ("not", "nahi", "नहीं"))
            if not is_yes and not keeps_shop:
                return self.repair(call, "verify", text) if call.repair_count >= 2 else self.verify_again(call)
            call.phase = "active"
            call.repair_count = 0
            found = requests(text, self.data.products)
            if not found and not wants_quote and not wants_history and not any(tag(text, x) for x in ("recommend", "discount")):
                return self.message(call, "welcome")

        if wants_history:
            candidates = {sku for item in requests(text, self.data.products) for sku in item.candidates}
            return self.purchase_history(call, next(iter(candidates)) if len(candidates) == 1 else None)

        if wants_quote:
            comparison = self.offline_pack_comparison(call, text)
            if comparison is not None:
                return comparison

        if tag(text, "discount"):
            call.repair_count = 0
            self.invalidate(call)
            call.human_offer = True
            return self.message(call, "discount")
        if call.human_offer:
            call.human_offer = False
            if affirmative(text):
                return self.task(call, "escalation", "Retailer requested a representative about a special rate.",
                                 message="human")
        if call.pending and has(text, ("skip that item", "skip it", "leave that out", "इसे छोड़", "उसे छोड़")):
            return self.skip_item(call)
        if confirmation(text):
            call.repair_count = 0
            if self.awaiting_confirmation(call):
                return self.finalise(call)
            if call.offer:
                sku = call.offer.sku
                call.offer = None
                return self.apply(call, Request((sku,)), "add")
            return self.prepare_summary(call)
        if text in NO or tag(text, "finish"):
            call.repair_count = 0
            if call.phase == "review" and text in NO:
                self.invalidate(call)
                return self.message(call, "revise")
            if call.pending and text in NO:
                if call.queued_items:
                    return self.skip_item(call)
                call.pending = None
            call.offer = None
            return self.prepare_summary(call)

        if tag(text, "recommend"):
            call.repair_count = 0
            self.invalidate(call)
            return self.recommend(call)

        action = next((key for key in ("remove", "price", "packs", "stock") if tag(text, key)), None)
        if action is None:
            action = call.pending.action if call.pending else "add"
        if tag(text, "unclear_qty") and action == "add":
            self.invalidate(call)
            return self.message(call, "quantity_invalid")

        if call.pending and has(text, ("all available", "what you have", "whatever you have", "maximum available")):
            options = call.pending.request.candidates
            if len(options) == 1:
                stock = self.data.inventory(call.retailer.distributor).get(options[0], 0)
                return self.apply(call, Request(options, stock), call.pending.action)
        focus = call.focus
        candidates = call.pending.request.candidates if call.pending else ()
        if action == "add" and call.offer and has(text, ("yes", "haan", "हाँ", "हां")) and not tag(text, "replace"):
            focus = call.offer.sku
            candidates = ()
        found = found or requests(text, self.data.products, focus, candidates)
        if not found:
            if action in {"price", "packs", "stock", "remove"}:
                if focus:
                    found = [Request((focus,))]
                elif action == "packs":
                    return self.message(call, "choices_continued")
            if not found:
                self.invalidate(call)
                if has(text, ("low", "running out", "replenish", "stock kam", "स्टॉक कम", "खत्म")):
                    return self.recommend(call)
                return self.repair(call, "help", text)

        if (call.pending and call.pending.action == action == "add" and not call.pending.replaceable
                and found[0].family and found[0].candidates
                and set(found[0].candidates).isdisjoint(call.pending.request.candidates)
                and not tag(text, "replace")):
            return self.message(call, "pending_different") + " " + self.prepare_summary(call)

        return self.apply_requests(call, found, action, call.phase == "review")

    def purchase_history(self, call: Call, sku: str | None) -> str:
        self.invalidate(call)
        call.purchase_record = None
        if call.store_call or call.phase == "identity":
            return self.message(call, "help")
        record = self.data.last_purchase(call.retailer, call.at, sku)
        if record is None:
            return self.message(call, "history_empty")
        call.purchase_record = record
        lines = ". ".join(self.message(call, "line", qty=line["quantity_units"],
                                       product=f"{line['product_name']} {line['pack_size']}") for line in record["lines"])
        key = "history_saved" if record["source"] == "saved_order" else "history_workbook"
        date_format = "%d/%m/%Y" if call.language == "hi" else "%d %B %Y"
        return self.message(call, key, date=datetime.fromisoformat(record["date"]).strftime(date_format), lines=lines)

    def offline_pack_comparison(self, call: Call, text: str) -> str | None:
        amount = r"-?[0-9][0-9,]*(?:\.[0-9]+)?"
        money = re.search(rf"(?:₹|\brs\.?|\binr)\s*({amount})|({amount})\s*(?:rupees|रुपये|रुपए)", text)
        budget = None
        if money:
            value = (money[1] or money[2]).replace(",", "")
            if not value.isdecimal():
                self.invalidate(call)
                call.pack_quote = None
                return self.message(call, "quote_budget_invalid")
            budget = int(value)
        product_text = text[:money.start()] + " " + text[money.end():] if money else text
        volume = list(PACK_RE.finditer(canonical(product_text)))
        if not volume and not has(text, ("compare packs", "pack comparison", "budget", "बजट")):
            return None
        target_ml = None
        if len(volume) == 1 and volume[0][2] in ("ml", "litre"):
            target_ml = millilitres(*volume[0].groups())
        products = self.data.products
        candidates = {sku for request in requests(product_text, products) for sku in request.candidates}
        names = {products[sku].name for sku in candidates}
        anchor = min(candidates) if len(names) == 1 else None
        return self.pack_comparison(call, anchor, target_ml, budget)

    def pack_comparison(self, call: Call, sku: str | None, target_ml: int | None, budget: int | None) -> str:
        self.invalidate(call)
        call.pack_quote = None
        products = self.data.products
        product = products.get(sku or "")
        if not product or not target_ml or target_ml > 1000000:
            return self.message(call, "quote_details")
        stock = self.data.inventory(call.retailer.distributor)
        options = compare_packs(products, stock, product.name, target_ml)
        call.pack_quote = {"product": product.name, "volume_ml": target_ml, "budget_inr": budget, "options": [
            {"total_inr": option.price, "lines": self.data.lines(dict(option.quantities))} for option in options
        ]}
        if not options:
            return self.message(call, "quote_unavailable", product=product.name)
        descriptions = []
        for option in options:
            lines = " + ".join(f"{count} × {products[pack_sku].pack}" for pack_sku, count in option.quantities)
            descriptions.append(self.message(call, "quote_option", packs=lines, price=option.price))
        if budget is None:
            guidance = self.message(call, "quote_choose")
        elif options[0].price > budget:
            guidance = self.message(call, "quote_over", budget=budget)
        else:
            guidance = self.message(call, "quote_budget", budget=budget)
        return self.message(call, "quote_options", product=product.name, options=". ".join(descriptions)) + " " + guidance

    def skip_item(self, call: Call) -> str:
        self.invalidate(call)
        call.pending = None
        call.offer = None
        if call.queued_items:
            return self.message(call, "item_skipped") + " " + self.apply_requests(call, [], "add", False)
        return self.message(call, "skipped")

    def apply_requests(self, call: Call, found: list[Request], action: str, was_review: bool) -> str:
        self.invalidate(call)
        call.repair_count = 0
        if action in {"add", "remove"}:
            call.pack_quote = None
        if call.pending and call.pending.action == "add" and action in {"price", "packs", "stock", "remove"}:
            pending, focus = call.pending, call.focus
            reply = " ".join(self.apply(call, request, action, offer_alternative=False) for request in found)
            call.pending, call.focus = pending, focus
            return reply + " " + self.prepare_summary(call)
        if action == "add" and call.queued_items:
            found = found[:1] + call.queued_items + found[1:]
            call.queued_items = []
        messages = []
        for index, request in enumerate(found):
            last_pending = call.pending
            if last_pending and request.quantity is None and not request.invalid_number and request.unit == "pieces":
                previous = last_pending.request
                if not request.family or set(request.candidates) & set(previous.candidates):
                    request = replace(request, quantity=previous.quantity, unit=previous.unit)
            message = self.apply(call, request, action)
            messages.append(message)
            if call.pending or call.phase == "ended":
                if action == "add":
                    call.queued_items = found[index + 1:]
                    if call.queued_items:
                        messages.append(self.message(call, "queued_items"))
                break
        if call.phase != "ended" and not call.pending and action == "add" and call.cart:
            if was_review:
                messages.append(self.summary(call))
            elif not call.offer_made:
                offer_text = self.cross_sell(call)
                messages.append(offer_text or self.message(call, "added_more"))
            else:
                messages.append(self.message(call, "added_more"))
        elif action == "remove" and was_review and call.phase != "ended" and not call.pending and call.cart:
            messages.append(self.summary(call))
        return " ".join(messages)

    def verify_again(self, call: Call) -> str:
        call.repair_count += 1
        return self.message(call, "verify", shop=call.retailer.name)

    def prepare_summary(self, call: Call) -> str:
        if call.pending:
            pending = call.pending
            if len(pending.request.candidates) == 1:
                p = self.data.products[pending.request.candidates[0]]
                return self.message(call, "quantity", product=p.label)
            return self.message(call, "choices_continued")
        if not call.cart:
            return self.message(call, "empty")
        return self.summary(call)

    def summary(self, call: Call) -> str:
        call.phase = "review"
        call.reviewed = tuple(call.cart.items())
        lines = self.data.lines(call.cart)
        formatted = [self.message(call, "line", qty=line["quantity_units"],
                                  product=f"{line['product_name']} {line['pack_size']}") for line in lines]
        return self.message(call, "summary", lines="; ".join(formatted),
                            total=sum(line["line_value_inr"] for line in lines))

    def recommendation_for(self, call: Call, sku: str) -> str:
        stock = self.data.inventory(call.retailer.distributor).get(sku, 0)
        history = self.data.history[call.retailer.id].get(sku)
        p = self.data.products[sku]
        if call.store_call or not history or stock < p.moq:
            return self.message(call, "quantity", product=p.label)
        qty = min(stock, max(p.moq, math.ceil(history.monthly * call.retailer.cadence / 30)))
        call.reasons.append(dict(type="replenishment", sku_id=sku, last_quantity=history.last,
                                 product_label=p.label,
                                 average_monthly_units=history.monthly, days_since_last_order=history.age,
                                 buying_cadence_days=call.retailer.cadence, suggested_quantity=qty,
                                 distributor_available=stock))
        return self.message(call, "recommend", product=p.label, last=history.last, qty=qty)

    def recommend(self, call: Call) -> str:
        candidates = [sku for sku in self.data.ranked(call.retailer, call.at) if sku not in call.cart]
        if not candidates:
            return self.message(call, "recommend_empty")
        call.focus = candidates[0]
        return self.recommendation_for(call, candidates[0])

    def alternatives(self, call: Call, sku: str) -> str:
        p = self.data.products[sku]
        stock = self.data.inventory(call.retailer.distributor)
        candidates = [candidate for candidate in self.data.products.values()
                      if candidate.sku != sku and candidate.sku not in call.cart
                      and stock.get(candidate.sku, 0) >= candidate.moq
                      and (candidate.name == p.name or (candidate.category == p.category and candidate.pack == p.pack))]
        if not candidates:
            return ""
        candidate = min(candidates, key=lambda s: (s.name != p.name, s.brand != p.brand, s.price, s.sku))
        call.offer = Offer(candidate.sku, "alternative")
        return " " + self.message(call, "alternative", product=candidate.label)

    def cross_sell(self, call: Call) -> str:
        if call.store_call or call.offer:
            return ""
        stock = self.data.inventory(call.retailer.distributor)
        history = self.data.history[call.retailer.id]
        categories = {self.data.products[sku].category for sku in call.cart}
        hint = call.retailer.opportunity.casefold()
        candidates = []
        if "trade-up" in hint and "P002" in call.cart:
            candidates.append(("P001", "trade_up"))
        if "Coconut oil" in categories or "saffola gold" in hint:
            candidates.extend((sku, "cross") for sku in ("P006", "P007") if sku in history)
        if "oats" in hint:
            candidates.extend((sku, "cross" if sku in history else "trial") for sku in ("P009", "P010", "P011"))
        if "personal care" in hint:
            candidates.extend((sku, "cross" if sku in history else "trial")
                              for sku in ("P013", "P012", "P014", "P015"))
        eligible = [(sku, kind) for sku, kind in candidates if sku not in call.cart
                    and stock.get(sku, 0) >= self.data.products[sku].moq
                    and self.data.products[sku].price <= call.retailer.typical_order]
        if not eligible:
            return ""
        sku, kind = eligible[0]
        call.offer = Offer(sku, kind)
        call.offer_made = True
        call.reasons.append(dict(type=kind, sku_id=sku, previously_purchased=sku in history,
                                 product_label=self.data.products[sku].label,
                                 retailer_hint=call.retailer.opportunity, distributor_available=stock[sku]))
        return self.message(call, kind, product=self.data.products[sku].label)

    def apply(self, call: Call, request: Request, action: str, *, offer_alternative=True) -> str:
        products = self.data.products
        options = request.candidates
        if not options:
            if action == "add":
                call.pending = Pending(Request(()))
                call.focus = None
            return self.message(call, "unknown_sku")
        if action == "remove":
            options = tuple(sku for sku in options if sku in call.cart)
            if not options:
                call.pending = None
                return self.message(call, "missing_line")
        if action == "packs":
            call.pending = None
            return self.message(call, "choices", options=", ".join(products[sku].label for sku in options[:6]))
        if len(options) > 1:
            call.pending = Pending(request, action)
            return self.message(call, "choices", options=", ".join(products[sku].label for sku in options[:6]))

        sku = options[0]
        p = products[sku]
        stock = self.data.inventory(call.retailer.distributor).get(sku, 0)
        call.focus = sku
        call.pending = None
        if action == "price":
            return self.message(call, "price", product=p.label, price=p.price, mrp=p.mrp)
        if action == "remove":
            del call.cart[sku]
            return self.message(call, "removed", product=p.label)
        if action == "stock":
            if stock < p.moq:
                reply = self.message(call, "out", product=p.label)
                return reply + self.alternatives(call, sku) if offer_alternative else reply
            return self.message(call, "stock", qty=stock, product=p.label)
        if call.offer and sku == call.offer.sku:
            call.offer = None
        if stock < p.moq:
            call.pending = Pending(Request((sku,)), replaceable=True)
            return self.message(call, "out", product=p.label) + self.alternatives(call, sku)
        if request.unit == "box":
            call.pending = Pending(Request((sku,)))
            return self.message(call, "box")
        if request.invalid_number:
            call.pending = Pending(Request((sku,)))
            return self.message(call, "quantity_invalid")
        quantity = stock if request.unit == "available" else request.quantity
        if quantity is None:
            call.pending = Pending(Request((sku,)))
            return self.recommendation_for(call, sku)
        if request.unit == "litres":
            litres = int(p.pack.split()[0])
            if quantity % litres:
                call.pending = Pending(Request((sku,)))
                return self.message(call, "volume", product=p.label)
            quantity //= litres
        if request.increment:
            quantity += call.cart.get(sku, 0)
        try:
            self.data.validate(sku, quantity, {sku: stock})
        except BusinessError as error:
            call.pending = Pending(Request((sku,)))
            if error.code == "stock":
                return self.message(call, "limited", qty=stock, product=p.label)
            return self.message(call, "quantity_invalid")
        call.cart[sku] = quantity
        return self.message(call, "added", product=p.label, qty=quantity)

    def finalise(self, call: Call) -> str:
        try:
            call.order = self.data.submit(call.id, call.retailer, call.cart, call.at, store_call=call.store_call)
        except BusinessError as error:
            self.invalidate(call)
            if error.code == "do_not_call":
                self.close(call, "do_not_call")
                return self.message(call, "optout")
            if error.sku:
                call.cart.pop(error.sku, None)
                call.focus = error.sku
                call.pending = Pending(Request((error.sku,)))
                p = self.data.products[error.sku]
                if error.available == 0:
                    call.pending.replaceable = True
                    return self.message(call, "out", product=p.label) + self.alternatives(call, error.sku)
                return self.message(call, "limited", qty=error.available, product=p.label)
            return self.message(call, "empty")
        self.close(call, "confirmed")
        return self.message(call, "saved", total=call.order["order_value_inr"])

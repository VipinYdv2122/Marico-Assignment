from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from json import dumps, loads
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from marico.app import create_app
from marico.data import DEMO_TIME
from marico.voice import Speech, SpeechResult


class DemoSpeech(Speech):
    def __init__(self):
        super().__init__()
        self.result = SpeechResult("", "hi", True)

    def transcribe(self, audio, preferred="en", filename="turn.webm"):
        return self.result


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name in ("AZURE_SPEECH_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    speech = DemoSpeech()
    app = create_app(database=tmp_path / "orders.sqlite3", speech=speech)
    with TestClient(app) as test_client:
        test_client.speech = speech
        yield test_client


def begin(client, retailer="R003", at="16:00", verified=True):
    response = client.post("/api/calls", json={"retailer_id": retailer, "time": at})
    assert response.status_code == 201, response.text
    call = response.json()
    if verified:
        call = turn(client, call, "Haan")
        assert call["phase"] == "active"
    return call


def turn(client, call, message, **options):
    response = client.post(f"/api/calls/{call['id']}/turn", json={"text": message, **options})
    assert response.status_code == 200, response.text
    return response.json()


def voice(client, call, result):
    client.speech.result = result
    response = client.post(f"/api/calls/{call['id']}/voice", files={"audio": ("turn.wav", b"fixture")})
    assert response.status_code == 200, response.text
    return response.json()


def reply(call):
    return call["transcript"][-1]["text"]


def counts(call):
    return {line["sku_id"]: line["quantity_units"] for line in call["lines"]}


def test_cs01_main_order_and_distributor_ack(client):
    call = begin(client)
    call = turn(client, call, "पैराशूट 500 एमएल के दस पीस दे दीजिए।")
    assert counts(call) == {"P001": 10}
    call = turn(client, call, "Actually, make that 15 pieces.")
    call = turn(client, call, "Saffola Gold 10 litres")
    assert counts(call) == {"P001": 15}
    assert all(size in reply(call) for size in ["1 litre", "5 litre"])
    call = turn(client, call, "1 litre")
    assert counts(call) == {"P001": 15, "P006": 10}
    call = turn(client, call, "that's all")
    assert call["phase"] == "review" and call["order"] is None
    assert client.get("/api/results").json()["orders"] == []
    call = turn(client, call, "yes, place the order")
    assert call["order"]["order_value_inr"] == 4320
    assert call["outcome"] == "confirmed"
    assert call["order"] == client.get(f"/api/orders/{call['order']['order_id']}").json()
    assert counts(call) == {"P001": 15, "P006": 10}
    again = turn(client, call, "yes place the order")
    assert again["order"]["order_id"] == call["order"]["order_id"]
    catalog = client.get("/api/retailers/R003/catalogue").json()
    stock = {s["sku_id"]: s["available_units"] for s in catalog["rows"]}
    assert stock["P001"] == 119 and stock["P006"] == 3


def test_cs02_and_brief_callback(client):
    call = turn(client, begin(client), "I am busy, call after 5 PM")
    assert call["task"]["scheduled_at"] == "2026-11-20T17:15:00+05:30"
    assert call["outcome"] == "callback" and call["order"] is None
    callback = client.post("/api/calls", json={"retailer_id": "R003", "time": "17:15"})
    assert callback.status_code == 201
    assert client.get("/api/results").json()["tasks"][0]["status"] == "started"
    call = turn(client, begin(client), "No order today, but call me tomorrow at 5 PM")
    assert call["task"]["scheduled_at"] == "2026-11-21T17:00:00+05:30"
    assert call["order"] is None


def test_cs03_distributor_specific_out_of_stock_and_alternative(client):
    call = turn(client, begin(client), "Please send 10 pieces of Livon Serum 100 ml")
    assert "out of stock" in reply(call) and "50 ml" in reply(call)
    assert counts(call) == {}
    call = turn(client, call, "Yes")
    assert counts(call) == {}
    call = turn(client, call, "10 pieces")
    assert counts(call) == {"P013": 10}
    tamil = begin(client, "R051", "18:00")
    tamil = turn(client, tamil, "Send 10 Parachute 500 ml pieces")
    assert counts(tamil) == {}  # This distributor has zero P001 even though D001 has stock.


def test_cs04_edit_and_retry(client):
    call = turn(client, begin(client), "Add 10 Parachute 500 ml pieces")
    call = turn(client, call, "Actually make that 15")
    assert counts(call) == {"P001": 15}
    call = turn(client, call, "Add 5 more", request_id="same-id")
    call = turn(client, call, "Add 5 more", request_id="same-id")
    assert counts(call) == {"P001": 20}


def test_cs05_language_switch_preserves_cart(client):
    call = turn(client, begin(client), "पैराशूट 500 एमएल 10 पीस")
    call = voice(client, call, SpeechResult("Actually, make that fifteen pieces.", "en", False))
    assert call["language"] == "en"
    assert counts(call) == {"P001": 15}
    call = turn(client, call, "switch to Hindi")
    assert call["language"] == "hi" and counts(call) == {"P001": 15}


def test_cs06_previous_order_complaint(client):
    call = turn(client, begin(client), "The last delivery arrived with the wrong quantity.")
    assert call["outcome"] == "complaint"
    assert "wrong quantity" in call["task"]["detail"] and call["order"] is None


@pytest.mark.parametrize("number", [2, 10])
def test_cs07_boxes_are_clarified(client, number):
    call = turn(client, begin(client), f"Send {number} boxes of Parachute 500 ml")
    assert counts(call) == {} and call["order"] is None
    assert "बॉक्स" in reply(call)
    call = turn(client, call, "12 pieces")
    assert counts(call) == {"P001": 12}


def test_cs08_discount_no_order_and_representative(client):
    call = turn(client, begin(client), "Add 10 Parachute 500 ml pieces")
    call = turn(client, call, "Please give me an extra discount")
    assert call["total_inr"] == 1760 and call["order"] is None
    call = turn(client, call, "Yes please")
    assert call["outcome"] == "escalation"
    assert call["order"] is None


@pytest.mark.parametrize(("text", "outcome"), [
    ("I'm not interested", "declined"),
    ("Can I speak with a human sales representative?", "escalation"),
    ("I am stocked up and a competitor is running a promotion", "market_insight"),
])
def test_cs09_cs10_cs19_non_order_outcomes(client, text, outcome):
    call = turn(client, begin(client), text)
    assert call["phase"] == "ended" and call["order"] is None
    assert call["outcome"] == outcome


def test_cs11_indefinite_quantity(client):
    call = turn(client, begin(client), "Send Parachute 500 ml")
    assert "suggested_quantity" in call["reasons"][0]
    call = turn(client, call, "Send a few more than last time.")
    assert counts(call) == {} and call["order"] is None
    call = turn(client, call, "A dozen pieces please")
    assert counts(call) == {"P001": 12}


def test_cs12_sku_ambiguity(client):
    call = turn(client, begin(client), "Send 10 Parachute small bottles")
    assert counts(call) == {}
    call = turn(client, call, "Parachute Coconut Oil 200 ml")
    assert counts(call) == {"P002": 10}


@pytest.mark.parametrize("bad", ["20", "-5", "2.5", "0"])
def test_cs13_stock_and_quantity(client, bad):
    call = turn(client, begin(client), f"Saffola Gold 1 litre {bad} pieces")
    assert counts(call) == {}
    if bad == "20":
        assert "13" in reply(call)
    call = turn(client, call, "13 pieces")
    assert counts(call) == {"P006": 13}


def test_cs14_one_cross_sell_and_decline(client):
    call = turn(client, begin(client), "Add 10 Parachute 500 ml pieces")
    assert [x["sku_id"] for x in call["reasons"] if x["type"] == "cross"] == ["P006"]
    assert counts(call) == {"P001": 10}
    call = turn(client, call, "No thanks")
    assert call["phase"] == "review"
    assert counts(call) == {"P001": 10} and call["order"] is None


def test_cs15_privacy(client):
    call = begin(client, verified=False)
    call = turn(client, call, "Wrong number, this is a different shop")
    assert call["outcome"] == "wrong_retailer"
    assert call["reasons"] == [] and counts(call) == {}
    assert all("Saffola" not in line["text"] for line in call["transcript"])


def test_cs16_blocks_future_calls_and_cancels_callback(client):
    call = turn(client, begin(client), "Call me tomorrow at 5 PM")
    assert call["outcome"] == "callback"
    call = turn(client, begin(client), "Please do not call me again")
    assert call["outcome"] == "do_not_call"
    results = client.get("/api/results").json()
    assert next(t for t in results["tasks"] if t["kind"] == "callback")["status"] == "cancelled"
    assert client.post("/api/calls", json={"retailer_id": "R003"}).status_code == 409


def test_cs17_new_readback_after_correction(client):
    call = turn(client, begin(client), "Add 10 Parachute 500 ml pieces and 5 Saffola Gold 1 litre packs")
    assert counts(call) == {"P001": 10, "P006": 5}
    call = turn(client, call, "That's all")
    call = turn(client, call, "No, make Parachute 500 ml 15 pieces instead")
    assert call["phase"] == "review" and call["order"] is None
    assert "15" in reply(call) and "Saffola Gold 1 litre" in reply(call)
    call = turn(client, call, "yes place it")
    assert counts(call) == {"P001": 15, "P006": 5} and call["order"] is not None


def test_cs18_uncertain_voice_cannot_confirm(client):
    call = turn(client, begin(client), "Add 10 Parachute 500 ml pieces")
    call = turn(client, call, "That's all")
    call = voice(client, call, SpeechResult("Yes place the order", "en", True))
    assert call["order"] is None and call["phase"] == "active"
    call = turn(client, call, "yes place the order")
    assert call["order"] is None and call["phase"] == "review"
    call = turn(client, call, "yes place the order")
    assert call["order"] is not None


def test_calling_window_dnc_and_workbook_counts(client):
    setup = client.get("/api/setup").json()
    assert len(setup["retailers"]) == 100
    assert len(setup["scenarios"]) == 20
    assert len(client.get("/api/retailers/R003/catalogue").json()["rows"]) == 20
    assert client.post("/api/calls", json={"retailer_id": "R001"}).status_code == 409
    assert client.post("/api/calls", json={"retailer_id": "R003", "time": "13:00"}).status_code == 409
    rank = client.get("/api/queue?time=16:00").json()
    assert next(r for r in rank if r["retailer_id"] == "R003")["status"] == "due"


def test_stock_is_atomic_for_simultaneous_finalisation(client):
    calls = [turn(client, begin(client), "Add Saffola Gold 1 litre 10 packs") for _ in range(2)]
    calls = [turn(client, call, "That's all") for call in calls]
    with ThreadPoolExecutor(max_workers=2) as pool:
        after = list(pool.map(lambda call: turn(client, call, "Yes, place the order"), calls))
    assert sorted(call["order"] is not None for call in after) == [False, True]
    assert len(client.get("/api/results").json()["orders"]) == 1
    loser = next(call for call in after if call["order"] is None)
    assert "3" in reply(loser) and loser["phase"] == "active"


def test_catalogue_information_leaves_cart_untouched(client):
    call = turn(client, begin(client), "What is the price of Parachute 500 ml?")
    assert "176" in reply(call) and "220" in reply(call)
    assert counts(call) == {}
    call = turn(client, call, "Do you have Parachute 500 ml?")
    assert "134" in reply(call) and counts(call) == {}


def test_regional_greeting_and_order(client):
    call = begin(client, "R005", "18:00", verified=False)
    assert call["language"] == "gu" and "નમસ્તે" in reply(call)
    call = turn(client, call, "હા")
    call = turn(client, call, "પેરાશૂટ 500 ml પાંચ પીસ મોકલો")
    assert counts(call) == {"P001": 5}
    call = turn(client, call, "That's all")
    call = turn(client, call, "હા")
    assert call["order"]["order_value_inr"] == 880


def test_unknown_product_and_pack_cannot_create_a_catalogue_line(client):
    call = turn(client, begin(client), "Send 10 Fantasia nut spread 340 g packs")
    assert counts(call) == {}
    call = turn(client, call, "Yes place the order")
    assert call["order"] is None


def test_last_purchase_reuses_saved_outreach_orders_after_restart_and_excludes_shop_orders(client):
    call = turn(client, begin(client), "Add three packs of Saffola Masala Oats 40 g")
    call = turn(client, call, "That's all")
    saved = turn(client, call, "Yes, place the order")["order"]
    data = client.app.state.data
    retailer = data.retailers["R003"]
    data.start("customer-order", retailer, DEMO_TIME, store_call=True)
    data.submit("customer-order", retailer, {"P011": 2}, DEMO_TIME, store_call=True)
    with TestClient(create_app(database=data.database, speech=client.speech)) as restarted:
        heard = turn(restarted, begin(restarted), "मैंने पिछली बार क्या ऑर्डर किया था?")
        record = heard["purchase_record"]
        assert record["source"] == "saved_order" and record["order_id"] == saved["order_id"]
        assert counts(record) == {"P011": 3}
        assert not counts(heard) and heard["order"] is None


def test_an_unresolved_item_cannot_disappear_into_the_next_request(client):
    call = turn(client, begin(client), "Send 10 pieces of Parachute small bottle")
    call = turn(client, call, "Please add five Saffola Gold 1 litre packs")
    assert "previous item" in reply(call) and counts(call) == {}
    call = turn(client, call, "Skip that item")
    call = turn(client, call, "Please add five Saffola Gold 1 litre packs")
    assert counts(call) == {"P006": 5}


def test_pack_and_quantity_clarification_preserves_remaining_lines_through_a_lookup(client):
    call = turn(client, begin(client), "Please send 10 pieces of Saffola Gold and add five pieces of Parachute Coconut Oil 500 ml.")
    assert not counts(call) and "options" in reply(call)
    call = turn(client, call, "What is the price of Parachute Coconut Oil 500 ml?")
    assert not counts(call) and "176" in reply(call)
    call = turn(client, call, "Saffola Gold 1 litre")
    assert counts(call) == {"P006": 10, "P001": 5}


def test_a_missing_item_can_be_skipped_without_losing_other_requested_items(client):
    call = turn(client, begin(client), "Send ten pieces of Livon Serum 100 ml and five pieces of Parachute Coconut Oil 500 ml")
    assert not counts(call) and "50 ml" in reply(call)
    call = turn(client, call, "Skip that item")
    assert counts(call) == {"P001": 5}


def test_stock_depleted_during_review_is_removed_when_the_buyer_skips_it(client):
    calls = [turn(client, begin(client), "Add 13 Saffola Gold 1 litre packs") for _ in range(2)]
    calls = [turn(client, call, "That's all") for call in calls]
    assert turn(client, calls[0], "Yes, place the order")["outcome"] == "confirmed"
    rejected = turn(client, calls[1], "Yes, place the order")
    assert counts(rejected) == {} and rejected["order"] is None
    rejected = turn(client, rejected, "Skip that item")
    assert counts(rejected) == {} and rejected["phase"] == "active"
    assert len(client.get("/api/results").json()["orders"]) == 1


@pytest.mark.parametrize(("requirement", "volume", "budget", "expected"), [
    ("ten litres of Saffola Gold within ₹1,650", 10000, 1650, [(1640, {"P007": 2}), (1680, {"P006": 10})]),
    ("18 litres of Saffola Gold within ₹3,000", 18000, 3000, [(2964, {"P006": 3, "P007": 3})]),
    ("one litre of Saffola Gold within ₹0", 1000, 0, [(168, {"P006": 1})]),
    ("0.5 litre of Saffola Gold within ₹2,000", 500, 2000, []),
    ("100 litres of Saffola Gold within ₹1,000", 100000, 1000, []),
])
def test_pack_comparison_uses_exact_volume_and_stock_without_editing_the_draft(client, requirement, volume, budget, expected):
    call = turn(client, begin(client), "Add two packs of Saffola Honey 500 g")
    call = turn(client, call, "Can you compare packs for " + requirement + "?")
    quote = call["pack_quote"]
    assert quote["volume_ml"] == volume and quote["budget_inr"] == budget
    assert [(option["total_inr"], counts(option)) for option in quote["options"]] == expected
    assert counts(call) == {"P019": 2} and call["order"] is None


def test_comparison_rejects_a_negative_budget_and_leaves_the_draft_empty(client):
    call = turn(client, begin(client), "Compare packs for ten litres of Saffola Gold within ₹-500")
    assert call["pack_quote"] is None and not counts(call)


def test_a_quote_does_not_reserve_packs_for_a_later_selection(client):
    first = turn(client, begin(client), "Compare packs for ten litres of Saffola Gold within ₹1,650")
    assert first["pack_quote"]["options"][0]["total_inr"] == 1640
    second = turn(client, begin(client), "Please add seven Saffola Gold 5 litre packs")
    second = turn(client, second, "That's all")
    assert turn(client, second, "Yes, place the order")["outcome"] == "confirmed"
    first = turn(client, first, "Please add two Saffola Gold 5 litre packs")
    assert not counts(first) and first["order"] is None and first["pack_quote"] is None
    first = turn(client, first, "Compare packs for ten litres of Saffola Gold within ₹1,650")
    assert [option["total_inr"] for option in first["pack_quote"]["options"]] == [1680]


def test_a_spoken_sku_code_is_not_counted_as_an_order_quantity(client):
    call = turn(client, begin(client), "Please send P 006")
    assert not counts(call)
    call = turn(client, call, "Please send two packs of P 006")
    assert counts(call) == {"P006": 2}


def test_price_question_closes_the_confirmation_window_without_changing_the_draft(client):
    call = turn(client, begin(client), "Add ten pieces of Parachute Coconut Oil 500 ml")
    call = turn(client, call, "That's all")
    assert call["phase"] == "review"
    call = turn(client, call, "What is the price of Saffola Gold 1 litre?")
    assert call["phase"] == "active" and counts(call) == {"P001": 10}
    call = turn(client, call, "Yes")
    assert call["order"] is None and call["phase"] == "review"
    assert turn(client, call, "Yes, place the order")["outcome"] == "confirmed"


@pytest.fixture
def gemini(client, monkeypatch):
    client.app.state.agent.gemini.key = "test-gemini-key"
    responses, contexts = [], []

    def generate(url, *, headers, json, timeout):
        assert url.endswith(":generateContent")
        assert headers["x-goog-api-key"] == "test-gemini-key"
        assert json["generationConfig"]["responseMimeType"] == "application/json"
        contexts.append(loads(json["contents"][0]["parts"][0]["text"]))
        request = httpx.Request("POST", url)
        decision = responses.pop(0)
        if isinstance(decision, int):
            return httpx.Response(decision, request=request)
        return httpx.Response(200, request=request, json={"candidates": [{
            "finishReason": "STOP", "content": {"parts": [{"text": dumps(decision)}]},
        }]})

    monkeypatch.setattr("marico.gemini.httpx.post", generate)
    return responses, contexts


def test_gemini_drives_voice_and_text_with_call_context(client, gemini):
    responses, contexts = gemini
    responses.extend([
        {"action": "respond", "identity_confirmed": True, "language": "en"},
        {"action": "respond", "reply": "I'm Marico's automated sales assistant. I can check stock or help you order."},
        {"action": "add", "items": [{"skus": ["P001"], "quantity": 10}]},
        {"action": "add", "items": [{"skus": ["P001"], "quantity": 12}]},
        {"action": "review"},
        {"action": "add", "items": [{"skus": ["P001"], "quantity": 11}]},
        {"action": "confirm"},
    ])
    setup = client.get("/api/setup")
    assert setup.json()["interpreter"] == "Gemini" and "test-gemini-key" not in setup.text
    call = begin(client, verified=False)
    call = turn(client, call, "You've reached the owner of Friends Provisions.")
    call = turn(client, call, "Quick question. Who am I chatting with?")
    assert reply(call).startswith("I'm Marico's automated sales assistant.")
    speech = SpeechResult("I'll take ten of the half-litre coconut oil bottles from Parachute.", "en", False)
    call = voice(client, call, speech)
    assert counts(call) == {"P001": 10}
    call = turn(client, call, "A dozen would work better for me.")
    context = contexts[-1]
    assert context["draft_units_by_sku"] == {"P001": 10}
    assert "half-litre" in context["recent_conversation"][-2]["text"]
    assert context["retailer_message"] == "A dozen would work better for me."
    call = turn(client, call, "Could you tell me what's on the invoice so far?")
    assert call["phase"] == "review" and call["order"] is None and "2112" in reply(call)
    call = turn(client, call, "Actually one bottle fewer, then go ahead.")
    assert call["phase"] == "review" and call["order"] is None and counts(call) == {"P001": 11}
    call = turn(client, call, "Those eleven are right. Send that through, please.")
    assert contexts[-1]["awaiting_order_confirmation"]
    assert call["order"]["order_value_inr"] == 1936


def test_gemini_rejects_unknown_packs_and_preserves_pending_items(client, gemini):
    responses, _ = gemini
    responses.extend([
        {"action": "respond", "identity_confirmed": True, "language": "en"},
        {"action": "add", "items": [{"skus": ["P999", "P001"], "pack": "700 ml", "quantity": 10}]},
        {"action": "add", "items": [{"skus": ["P006", "P007"], "unit": "litres", "quantity": 10}]},
        {"action": "price", "items": [{"skus": ["P001"]}]},
        {"action": "add", "items": [{"skus": ["P006"], "pack": "1 litre"}]},
    ])
    call = begin(client)
    call = turn(client, call, "Send me ten 700 ml Parachute bottles.")
    assert counts(call) == {}
    call = turn(client, call, "I need ten litres of Saffola Gold.")
    assert counts(call) == {} and all(pack in reply(call) for pack in ("1 litre", "5 litre"))
    call = turn(client, call, "Would you tell me the rate for the half-litre Parachute too?")
    assert counts(call) == {} and "176" in reply(call)
    call = turn(client, call, "For the oil I wanted, make them the single-litre packs.")
    assert counts(call) == {"P006": 10}


def test_gemini_unavailable_and_uncertain_audio_require_fresh_review(client, gemini):
    responses, contexts = gemini
    responses.extend([
        {"action": "respond", "identity_confirmed": True, "language": "en"},
        {"action": "add", "items": [{"skus": ["P001"], "quantity": 10}]},
        {"action": "review"},
        503,
        {"action": "confirm"},
        {"action": "confirm"},
        {"action": "confirm"},
    ])
    call = turn(client, begin(client), "Add ten Parachute 500 ml pieces")
    call = turn(client, call, "What's on the draft?")
    call = turn(client, call, "Please place it.")
    assert call["phase"] == "active" and call["order"] is None and "try again" in reply(call)
    call = turn(client, call, "Please place it.")
    assert call["phase"] == "review" and call["order"] is None
    call = voice(client, call, SpeechResult("Please place it.", "en", True))
    assert call["phase"] == "active" and call["order"] is None and len(contexts) == 5
    call = turn(client, call, "Please place it.")
    call = turn(client, call, "Please place it.")
    assert call["order"] is not None

import asyncio
import base64
import json
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from marico.app import create_app
from marico.live import LiveOrder, session_setup


def test_live_relay_streams_audio_and_discards_interrupted_output(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    packets = []
    microphone = b"\x10\x00" * 320
    reply_audio = b"\x00\x10" * 240
    output_part = {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(reply_audio).decode()}}

    class Upstream:
        def __init__(self):
            self.responses = asyncio.Queue()

        async def send(self, raw):
            packet = json.loads(raw)
            packets.append(packet)
            if "setup" in packet:
                await self.responses.put({"setupComplete": {}})
            elif packet["realtimeInput"].get("text") == "Explain gravity":
                await self.responses.put({"serverContent": {"modelTurn": {"parts": [output_part]}}})
            elif "audio" in packet["realtimeInput"]:
                await self.responses.put({"serverContent": {
                    "interrupted": True,
                    "modelTurn": {"parts": [output_part]},
                    "inputTranscription": {"text": "Actually, explain tides."},
                }})

        async def recv(self):
            return json.dumps(await self.responses.get())

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.recv()

    @asynccontextmanager
    async def connect(url, **options):
        assert url.startswith("wss://generativelanguage.googleapis.com/")
        assert options["additional_headers"] == {"x-goog-api-key": "test-key"}
        yield Upstream()

    monkeypatch.setattr("marico.live.connect", connect)
    with TestClient(create_app(database=tmp_path / "calls.sqlite3")) as client:
        with client.websocket_connect("/api/live", headers={"origin": "http://testserver"}) as live:
            assert live.receive_json() == {"type": "ready"}
            live.send_json({"type": "text", "text": "Explain gravity"})
            assert live.receive_bytes() == reply_audio
            live.send_bytes(microphone)
            assert live.receive_json() == {"type": "interrupted"}
            assert live.receive_json() == {"type": "transcript", "speaker": "user", "text": "Actually, explain tides.",
                                           "finished": False}
    assert packets[0]["setup"]["realtimeInputConfig"]["activityHandling"] == "START_OF_ACTIVITY_INTERRUPTS"
    assert base64.b64decode(packets[-1]["realtimeInput"]["audio"]["data"]) == microphone


def test_live_rejects_cross_origin_connections(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    with TestClient(create_app(database=tmp_path / "calls.sqlite3")) as client:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect("/api/live", headers={"origin": "https://example.com"}):
                pass
    assert rejected.value.code == 1008


def test_live_marico_outreach_verifies_outlet_before_recommendations_and_orders(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    app = create_app(database=tmp_path / "calls.sqlite3")
    with TestClient(app) as client:
        assert client.post("/api/calls", json={"retailer_id": "R001", "live_audio": True}).status_code == 409
        assert client.post("/api/calls", json={"retailer_id": "R003", "live_audio": True, "time": "13:00"}).status_code == 409
        created = client.post("/api/calls", json={"retailer_id": "R003", "live_audio": True, "time": "16:00"}).json()
        assert created["phase"] == "identity" and created["live_audio"] and not created["store_call"]
        assert client.post(f"/api/calls/{created['id']}/turn", json={"text": "Yes"}).status_code == 409
        agent = app.state.agent
        call = agent.calls[created["id"]]
        live = LiveOrder(agent, call)
        setup = session_setup(live)["setup"]
        role = setup["systemInstruction"]["parts"][0]["text"]
        assert "Marico's sales assistant" in role and '"shop_name": "Friends Provisions"' in role
        assert {tool["name"] for tool in setup["tools"][0]["functionDeclarations"]} == {
            "list_distributor_stock", "apply_outreach_turn",
        }
        assert "products" not in live.execute(live.stock_tool, "stock", {})

        def say(number, action, utterance, **details):
            return live.execute(live.turn_tool, str(number), {"action": action, "utterance": utterance, **details})

        denied = say(1, "recommend", "Can you tell me what this shop usually orders?")
        assert denied["phase"] == "identity" and "recommendation" not in denied
        restricted = say("history-before", "purchase_history", "मैंने पिछली बार क्या ऑर्डर किया था?")
        assert restricted["phase"] == "identity" and "purchase_record" not in restricted
        verified = say(2, "respond", "Yes, this is Friends Provisions.", identity_confirmed=True, language="en")
        assert verified["phase"] == "active" and "running low" in verified["reply"]
        assert verified["latest_purchase"]["lines"][0]["sku_id"] == "P004"
        history = say("history", "purchase_history", "मैंने पिछली बार क्या ऑर्डर किया था?", language="hi")
        assert history["purchase_record"]["date"] == "2026-11-13" and "11" in history["reply"]
        recommended = say(3, "recommend", "What should I replenish?")
        assert recommended["recommendation"]["sku_id"] == "P009"
        assert recommended["recommendation"]["suggested_quantity"] == 7
        added = say(4, "add", "Fifteen Parachute 500 ml and ten one-litre Saffola Gold.",
                    items=[{"skus": ["P001"], "quantity": 15}, {"skus": ["P006"], "quantity": 10}])
        assert added["draft"] == {"P001": 15, "P006": 10}
        reviewed = say(5, "review", "Read back the whole order.")
        assert reviewed["phase"] == "review" and "4320" in reviewed["reply"]
        assert say(6, "confirm", "Place it.")["phase"] == "review"
        assert not client.get("/api/results").json()["orders"]
        live.review_offered = live.review_acknowledged = True  # The streaming relay tests cover delivery of this event.
        assert say(7, "confirm", "Yes, place that exact order.")["outcome"] == "confirmed"
        order = client.get("/api/results").json()["orders"][0]
        assert order["retailer_id"] == "R003" and order["distributor_id"] == "D001" and order["order_value_inr"] == 4320


def test_live_marico_outreach_can_save_a_spoken_callback_without_model_date(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    app = create_app(database=tmp_path / "calls.sqlite3")
    with TestClient(app) as client:
        created = client.post("/api/calls", json={"retailer_id": "R003", "live_audio": True, "time": "16:00"}).json()
        call = app.state.agent.calls[created["id"]]
        live = LiveOrder(app.state.agent, call)
        decision = live.execute(live.turn_tool, "callback", {
            "action": "callback", "utterance": "I am busy. Please call me tomorrow at 5 PM IST.",
        })
        assert decision["outcome"] == "callback"
        activity = client.get("/api/results").json()
        assert not activity["orders"]
        assert activity["tasks"][0]["scheduled_at"] == "2026-11-21T17:00:00+05:30"


def test_live_shop_takes_an_order_after_a_completed_readback(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    results = []
    turns = {
        "Food options?": ("list_store_stock", {}),
        "Ten litres of Saffola Gold under 1650 rupees": ("apply_store_turn", {
            "action": "compare_packs", "quote_sku": "P006", "quote_ml": 10000, "budget_inr": 1650,
        }),
        "Ten small packs of Saffola Masala Oats": ("apply_store_turn", {
            "action": "add", "language": "en", "items": [{"skus": ["P011"], "quantity": 10}],
        }),
        "Read it back": ("apply_store_turn", {"action": "review"}),
        "Please place the order": ("apply_store_turn", {"action": "confirm"}),
    }

    class Upstream:
        def __init__(self):
            self.queue = asyncio.Queue()
            self.turn = 0

        async def send(self, raw):
            packet = json.loads(raw)
            if "setup" in packet:
                setup = packet["setup"]
                assert '"shop_name": "Friends Provisions"' in setup["systemInstruction"]["parts"][0]["text"]
                self.queue.put_nowait({"setupComplete": {}})
            elif "toolResponse" in packet:
                result = packet["toolResponse"]["functionResponses"][0]["response"]
                results.append(result)
                self.queue.put_nowait({"serverContent": {
                    "outputTranscription": {"text": result.get("reply", "We have these foods.")}, "turnComplete": True,
                }})
            else:
                text = packet["realtimeInput"].get("text")
                if text == "What shop is this?":
                    self.queue.put_nowait({"serverContent": {
                        "outputTranscription": {"text": "This is Friends Provisions."}, "turnComplete": True,
                    }})
                elif text in turns:
                    name, args = turns[text]
                    self.turn += 1
                    self.queue.put_nowait({"toolCall": {"functionCalls": [
                        {"name": name, "id": str(self.turn), "args": dict(args, utterance=text)},
                    ]}})

        async def recv(self):
            return json.dumps(await self.queue.get())

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.recv()

    @asynccontextmanager
    async def connect(url, **options):
        yield Upstream()

    monkeypatch.setattr("marico.live.connect", connect)
    with TestClient(create_app(database=tmp_path / "calls.sqlite3")) as client:
        call = client.post("/api/calls", json={"retailer_id": "R003", "store_call": True, "time": "09:00"}).json()
        assert call["phase"] == "active"
        endpoint = f"/api/calls/{call['id']}"
        assert client.post(endpoint + "/turn", json={"text": "place it"}).status_code == 409

        def send(text, state=True):
            live.send_json({"type": "text", "text": text})
            result = live.receive_json()["call"] if state else None
            assert live.receive_json()["type"] == "transcript"
            completion = live.receive_json()
            assert completion["type"] == "turn_complete"
            return result, completion

        with client.websocket_connect(endpoint + "/live") as live:
            assert live.receive_json() == {"type": "ready"}
            send("Food options?", state=False)
            oats = next(product for product in results[0]["products"] if product["sku"] == "P011")
            assert oats["available_units"] == 115 and oats["unit_price_inr"] == 16
            quote, _ = send("Ten litres of Saffola Gold under 1650 rupees")
            assert [option["total_inr"] for option in quote["pack_quote"]["options"]] == [1640, 1680]
            assert not quote["lines"]
            draft, _ = send("Ten small packs of Saffola Masala Oats")
            assert draft["lines"][0]["quantity_units"] == 10 and draft["order"] is None
            draft, completion = send("Read it back")
            old_review = completion["review_id"]
            assert draft["phase"] == "review" and draft["total_inr"] == 160
            live.send_json({"type": "playback_interrupted"})
            assert live.receive_json()["call"]["phase"] == "active"
            live.send_json({"type": "review_heard", "id": old_review})
            draft, completion = send("Please place the order")
            assert draft["phase"] == "review" and draft["order"] is None
            live.send_json({"type": "review_heard", "id": completion["review_id"]})
            draft, _ = send("Food options?")
            assert draft["phase"] == "active" and draft["order"] is None
            draft, completion = send("Please place the order")
            assert draft["phase"] == "review" and draft["order"] is None
            live.send_json({"type": "review_heard", "id": completion["review_id"]})
            draft, _ = send("What shop is this?")
            assert draft["phase"] == "active" and draft["order"] is None
            draft, completion = send("Please place the order")
            assert draft["phase"] == "review" and draft["order"] is None
            live.send_json({"type": "review_heard", "id": completion["review_id"]})
            confirmed, _ = send("Please place the order")
            assert confirmed["outcome"] == "confirmed" and confirmed["order"]["retailer_id"] == "R003"
        assert len(client.get("/api/results").json()["orders"]) == 1
        stock = client.get("/api/retailers/R003/catalogue").json()["rows"]
        assert next(line for line in stock if line["sku_id"] == "P011")["available_units"] == 105
        recent = client.get("/api/queue?time=16:00").json()
        assert next(row for row in recent if row["retailer_id"] == "R003")["status"] == "due"

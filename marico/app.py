from __future__ import annotations

import os
from datetime import datetime, time as ClockTime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import Agent
from .data import BusinessError, DEMO_TIME, Data, IST, LOCALES, ROOT
from .live import LiveOrder, live_session
from .voice import Speech

STATIC = Path(__file__).parent / "static"


class StartCall(BaseModel):
    retailer_id: str
    time: ClockTime | None = None
    at: datetime | None = None
    store_call: bool = False
    live_audio: bool = False


class TextTurn(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    language: str | None = None
    request_id: str | None = Field(default=None, max_length=80)


def create_app(workbook: Path | None = None, database: Path | None = None, speech: Speech | None = None):
    data = Data(workbook or ROOT / "Marico_Synthetic_Data.xlsx",
                database or Path(os.environ.get("MARICO_DB", ROOT / ".runtime" / "calls.sqlite3")))
    agent = Agent(data)
    speech = speech or Speech()
    app = FastAPI(title="Marico GT Voice Desk", version="1.0")
    app.state.data = data
    app.state.agent = agent
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    voice_codes = set(LOCALES.values())
    audio_limit = 3 * 1024 * 1024

    def call_by_id(call_id):
        if call_id not in agent.calls:
            raise HTTPException(404, "Call session has ended or was not found.")
        return agent.calls[call_id]

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/setup")
    def setup():
        return {
            "retailers": data.outlet_list(),
            "demo_date": DEMO_TIME.date(),
            "languages": {code: name for name, code in LOCALES.items()},
            "scenarios": data.scenarios,
            "speech_input": "Azure Speech + Whisper" if speech.azure_key and speech.azure_resource else "Local Whisper",
            "speech_output": "Azure Speech + local voices" if speech.azure_key and speech.azure_region else "Local voices",
            "interpreter": "Gemini" if agent.gemini.key else "Local rules",
            "live_available": bool(agent.gemini.key),
        }

    @app.websocket("/api/live")
    async def live(websocket: WebSocket):
        await live_session(websocket, agent.gemini.key)

    @app.websocket("/api/calls/{call_id}/live")
    async def order_live(websocket: WebSocket, call_id: str):
        call = agent.calls.get(call_id)
        if call is None:
            await websocket.close(code=1008)
            return
        await live_session(websocket, agent.gemini.key, LiveOrder(agent, call))

    @app.get("/api/retailers/{retailer_id}/catalogue")
    def catalogue(retailer_id: str):
        if retailer_id not in data.retailers:
            raise HTTPException(404, "Retailer not found.")
        retailer = data.retailers[retailer_id]
        stock = data.inventory(retailer.distributor)
        return {"distributor_id": retailer.distributor, "rows": [
            {"sku_id": p.sku, "product_name": p.name, "pack_size": p.pack, "selling_unit": p.unit,
             "available_units": stock.get(p.sku, 0), "price_inr": p.price, "mrp_inr": p.mrp}
            for p in data.products.values()
        ]}

    @app.get("/api/queue")
    def queue(time: ClockTime | None = None):
        if time and time.tzinfo is not None:
            raise HTTPException(422, "Use the calling window in IST.")
        return data.queue(datetime.combine(DEMO_TIME.date(), time or DEMO_TIME.time(), IST))

    @app.post("/api/calls", status_code=201)
    def start(body: StartCall):
        retailer = data.retailers.get(body.retailer_id)
        if retailer is None:
            raise HTTPException(404, "Unknown retailer ID.")
        if (body.live_audio or body.store_call) and not agent.gemini.key:
            raise HTTPException(503, "Configure Gemini to start a live call.")
        if body.at:
            at = body.at.replace(tzinfo=IST) if body.at.tzinfo is None else body.at.astimezone(IST)
        else:
            if body.time and body.time.tzinfo is not None:
                raise HTTPException(422, "Use the calling window in IST.")
            at = datetime.combine(DEMO_TIME.date(), body.time or DEMO_TIME.time(), IST)
        try:
            return agent.view(agent.start(retailer, at, store_call=body.store_call, live_audio=body.live_audio))
        except BusinessError as error:
            detail = "This retailer is flagged do-not-call." if error.code == "do_not_call" else (
                f"Choose a time inside the retailer's {retailer.window} IST calling window."
            )
            raise HTTPException(409, detail) from error

    @app.get("/api/calls/{call_id}")
    def view(call_id: str):
        return agent.view(call_by_id(call_id))

    @app.post("/api/calls/{call_id}/turn")
    def turn(call_id: str, body: TextTurn):
        if body.language is not None and body.language not in voice_codes:
            raise HTTPException(422, "Unsupported locale.")
        call = call_by_id(call_id)
        if call.live_audio:
            raise HTTPException(409, "Send this reply through the live call.")
        return agent.handle(call, body.text, body.language, request_id=body.request_id)

    @app.post("/api/calls/{call_id}/voice")
    def voice_turn(call_id: str, audio: UploadFile = File(...), request_id: str | None = Form(default=None)):
        call = call_by_id(call_id)
        if call.live_audio:
            raise HTTPException(409, "Send this audio through the live call.")
        if request_id and len(request_id) > 80:
            raise HTTPException(422, "Invalid turn identifier.")
        with call.lock:
            if call.phase == "ended" or request_id in call.requests_seen:
                return agent.view(call)
            content = audio.file.read(audio_limit + 1)
            if not content or len(content) > audio_limit:
                raise HTTPException(413, "Provide a short audio recording under 3 MB.")
            try:
                result = speech.transcribe(content, call.language, audio.filename or "turn.webm")
            except Exception as error:
                import av
                if isinstance(error, (ValueError, av.error.FFmpegError)):
                    raise HTTPException(422, "Audio could not be read. Record a short audio turn and try again.") from error
                raise HTTPException(503, "Speech recognition is temporarily unavailable. Try again or type a reply.") from error
            return agent.handle(call, result.text, result.language, result.unclear, request_id)

    @app.get("/api/calls/{call_id}/audio/{index}")
    def audio_reply(call_id: str, index: int):
        call = call_by_id(call_id)
        with call.lock:
            if index < 0 or index >= len(call.transcript) or call.transcript[index]["speaker"] != "agent":
                raise HTTPException(404, "No spoken agent reply exists at this position.")
            reply = call.transcript[index]
        try:
            content, mime = speech.speak(reply["text"], reply["language"])
        except Exception as error:
            raise HTTPException(503, "Speech playback could not be generated.") from error
        return Response(content=content, media_type=mime, headers={"Cache-Control": "private, max-age=180"})

    @app.post("/api/calls/{call_id}/hangup")
    def hangup(call_id: str):
        return agent.hang_up(call_by_id(call_id))

    @app.get("/api/results")
    def results():
        return data.results()

    @app.get("/api/orders/{order_id}")
    def order(order_id: str):
        with data.connect() as db:
            import json
            row = db.execute("SELECT body FROM distributor_inbox WHERE order_id=?", (order_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No confirmed order with that ID.")
        return json.loads(row[0])

    return app

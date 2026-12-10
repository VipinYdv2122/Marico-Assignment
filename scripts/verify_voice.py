"""Run the speech pipeline through the API using reproducible synthetic audio turns."""
import io
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from piper_tts import SynthesisConfig

from marico.app import create_app
from marico.voice import Speech

TURNS = (
    ("hi", "हाँ, बोलिए।"),
    ("hi", "पैराशूट। 500 एम एल के 10 पीस।"),
    ("en", "Actually, make that fifteen pieces."),
    ("en", "Please add ten litres of Saffola Gold."),
    ("en", "One litre packs."),
    ("en", "That is all."),
    ("en", "Yes, place the order."),
)


def main():
    audio = Speech()
    with TemporaryDirectory() as temporary:
        server = create_app(database=Path(temporary) / "voice.sqlite3", speech=audio)
        with TestClient(server) as client:
            call = client.post("/api/calls", json={"retailer_id": "R003", "time": "16:00"}).raise_for_status().json()
            prefix = f"/api/calls/{call['id']}"
            greeting = client.get(prefix + "/audio/0").raise_for_status()
            assert greeting.headers["content-type"].startswith("audio/") and len(greeting.content) > 1000
            print("Agent greeting: audio generated", flush=True)
            for source_locale, utterance in TURNS:
                audio.warm_voice(source_locale)
                source_voice = audio.piper[source_locale]
                sample = io.BytesIO()
                with wave.open(sample, "wb") as wav:
                    source_voice.synthesize_wav(utterance, wav, SynthesisConfig(noise_scale=0, noise_w_scale=0))
                response = client.post(prefix + "/voice", files={"audio": ("turn.wav", sample.getvalue(), "audio/wav")})
                call = response.raise_for_status().json()
                retailer = next((e["text"] for e in reversed(call["transcript"]) if e["speaker"] == "retailer"), "")
                agent = call["transcript"][-1]["text"]
                print(f"{source_locale} → {call['language']} | {retailer} | {agent}", flush=True)
            assert call["outcome"] == "confirmed", call
            order = call["order"]
            assert {row["sku_id"]: row["quantity_units"] for row in order["lines"]} == {"P001": 15, "P006": 10}
            assert order["order_value_inr"] == 4320
            assert client.get(f"/api/orders/{order['order_id']}").raise_for_status().json() == order
            print("PASS: audio captured an acknowledged ₹4,320 order.", flush=True)


if __name__ == "__main__":
    main()

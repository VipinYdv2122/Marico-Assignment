# Marico GT Voice Desk

**Live Marico outreach** is the General Trade challenge prototype. The agent initiates a simulated call as Marico, verifies the selected retailer, asks what they need to restock and checks the workbook-backed catalogue and distributor inventory. It saves a structured order after the retailer approves the full read-back. Saved orders, callbacks, complaints and handoffs are visible in Activity.

## Run locally

Use Python 3.12 and Chrome or Edge on localhost. The retailer simulation uses a roughly 600 MB local speech-model download. On Linux, install `libespeak-ng1` for regional fallback voices.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m scripts.prepare_voice
```

Run `./run.sh` if a key is already configured. The script reads `GEMINI_API_KEY` from the environment or the local `.env`. Evaluators can use their own key by entering it at the hidden prompt. [Google AI Studio API keys](https://aistudio.google.com/api-keys)

```bash
read -rsp 'Gemini API key: ' GEMINI_API_KEY
printf '\n'
export GEMINI_API_KEY
./run.sh
```

Open GT Voice Desk and select a retailer such as **R003 Friends Provisions**. In **Live Marico outreach**, click **Call retailer** and allow microphone access. The agent speaks first and introduces itself as Marico. Answer as the retailer in the browser. You can interrupt the agent, switch languages or type in the same call. [GT Voice Desk](http://127.0.0.1:8765)

After verifying the outlet, ask “What did I order last time?” or “मैंने पिछली बार क्या ऑर्डर किया था?” The agent reads the last recorded purchase for that retailer, using the workbook and any later confirmed outreach orders in the local database.

**Turn-based outreach** is available as a fallback and works offline with local rules when a key is absent. Use the microphone button to start a reply and press it again to send. **Hands-free** listens after the agent speaks and sends the recording after a pause. The separate **Live shop orders** mode simulates a customer calling a shop.

For a fresh practice database use `MARICO_DB=.runtime/rehearsal.sqlite3 PORT=8766 ./run.sh`. Each database starts from the same workbook snapshot and persists changes independently. SQLite files are saved under `.runtime` by default. Confirmed calls deduct stock within that database so successive calls can exercise stock depletion. Use a fresh database for the worked example.

## Demo the Marico challenge

Choose **Live Marico outreach**, keep **R003 Friends Provisions** and the default **16:00 IST** on **20 November 2026**, then press **Call retailer**. Let Marico introduce itself first. Speak as the retailer and let the evaluator vary the words.

1. “हाँ, बोलिए।”
2. “पैराशूट पाँच सौ मिलीलीटर के दस पीस दे दीजिए।”
3. “Actually, make that fifteen pieces.”
4. “Please add ten litres of Saffola Gold.”
5. “One litre packs.”
6. “That is all.”
7. “Yes, place the order.”

The order should contain **P001 × 15 at ₹176** and **P006 × 10 at ₹168**, total **₹4,320**. Open **Activity** or download the acknowledged order JSON. If recognition displays an incorrect product or quantity, give the corrected details before confirming.

For a budget comparison after verifying the outlet, ask “I need ten litres of Saffola Gold within ₹1,650. Can you compare the packs?” With fresh R003 stock, **2 × 5 L costs ₹1,640** and **10 × 1 L costs ₹1,680**. Both options appear beside the draft. Ask for specific packs to add them to the order.

Open **Test scenarios** and choose **Draw three** for the live surprise draw. The list of all cases includes the 19 workbook rows and the additional callback case from the brief.

| Try this | Expected result in a fresh database |
| --- | --- |
| “Livon Serum 100 ml, 10 pieces” at R003 | 100 ml is unavailable. The agent can offer 50 ml and wait for agreement and a quantity. |
| “20 packs of Saffola Gold 1 litre” at R003 | Only 13 are available. The agent asks for a revised quantity. |
| Start two calls and draft 13 packs of Saffola Gold 1 litre in each, then finish the first order | The second approval fails at the stock recheck. The unavailable item drops out of the draft and the agent asks what to do next. |
| “10 pieces of Saffola Gold and 5 Parachute Coconut Oil 500 ml pieces,” then ask a price question before choosing the Saffola pack | Once you choose a Saffola pack, the draft includes both requested lines and retains the original quantities. |
| “Ten boxes of Parachute 500 ml” | The agent asks for sellable units because case conversion is missing. |
| “The last delivery arrived with the wrong quantity” | A complaint and human follow-up appear in Activity. |
| “No order today, but call me tomorrow at 5 PM” | A callback appears for the requested time, without an order. |
| Select R001 | The workbook's do-not-call flag blocks the simulated call. |

## Models and configuration

| Component | Default | Optional |
| --- | --- | --- |
| Speech recognition | Local multilingual Faster Whisper, CPU int8 | Azure Fast Transcription with `AZURE_SPEECH_KEY` and `AZURE_SPEECH_RESOURCE` containing the Speech resource name |
| Speech synthesis | Local Piper voices for Hindi and English, with eSpeak NG for other configured locales | Azure neural voices with `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` |
| Live Marico outreach | `gemini-4-live` streams two-way voice and calls the retailer, inventory and order tools with `GEMINI_API_KEY`. | Override with `MARICO_GEMINI_LIVE_MODEL`. |
| Turn-based outreach | Gemini with `GEMINI_API_KEY`. The default model is `gemini-3.5-flash-lite`. | Override with `MARICO_GEMINI_MODEL`, or omit the key to use the local rehearsal mode. |
| Orders | SQLite order record and simulated distributor inbox | `GET /api/orders/{order_id}` reads the mock acknowledgement and payload |

Settings are read at startup. A live call sends microphone audio or typed messages to Gemini while connected. The retailer simulation sends the retailer's transcribed or typed text and recent call context to Gemini when configured. Azure speech features send audio or reply text when enabled. Odia recognition in the retailer simulation requires a compatible cloud speech configuration. Regional response templates cover core simulation turns, with English fallback for some detailed prompts. Hindi and English are the primary rehearsed locales.

## Validation and submission

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest -q
env -u GEMINI_API_KEY -u AZURE_SPEECH_KEY .venv/bin/python -m scripts.verify_voice
```

- [Example confirmed order](submission/confirmed_order_example.json).
- [API explorer](http://127.0.0.1:8765/docs) while the app is running.

The repository includes the supplied synthetic workbook. The distributor inbox simulates order acknowledgement. The prototype uses synthetic contacts and has no connection to a telephone network or a live distributor.

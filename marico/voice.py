from __future__ import annotations

import ctypes as C
import ctypes.util
import io
import json
import logging
import os
import re
import wave
from dataclasses import dataclass
from threading import Lock
from xml.sax.saxutils import escape

import httpx

LOG = logging.getLogger(__name__)
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

PIPER_VOICES = {
    "hi": "hi/hi_IN/pratham/medium/hi_IN-pratham-medium",
    "en": "en/en_GB/alba/medium/en_GB-alba-medium",
}
AZURE_VOICES = {
    "en": "en-IN-NeerjaNeural", "hi": "hi-IN-SwaraNeural", "gu": "gu-IN-DhwaniNeural",
    "mr": "mr-IN-AarohiNeural", "ta": "ta-IN-PallaviNeural", "te": "te-IN-ShrutiNeural",
    "kn": "kn-IN-SapnaNeural", "ml": "ml-IN-SobhanaNeural", "bn": "bn-IN-TanishaaNeural",
    "or": "or-IN-SubhasiniNeural", "as": "as-IN-YashicaNeural",
}
HINDI_PRONUNCIATION = {
    "Friends Provisions": "फ्रेंड्स प्रोविज़न्स", "Marico": "मैरिको", "Parachute": "पैराशूट",
    "Coconut Oil": "नारियल तेल", "Saffola": "सफ़ोला", "Gold": "गोल्ड", "Livon": "लिवॉन",
    "Serum": "सीरम", "Set Wet": "सेट वेट", "Oats": "ओट्स", "Nihar": "निहार",
    "Naturals": "नैचुरल्स", "Active": "ऐक्टिव", "Jasmine": "जैस्मीन", "Advansed": "एडवांस्ड",
    "Aloe Vera": "एलो वेरा", "Honey": "हनी", "Masala": "मसाला", "Hair Gel": "हेयर जेल",
    "Deodorant": "डिओडरेंट", "Hair Cream": "हेयर क्रीम", "Peanut Butter": "पीनट बटर",
    "ml": "मिलीलीटर", "litre": "लीटर", "kg": "किलो", "g": "ग्राम",
}


@dataclass(frozen=True)
class SpeechResult:
    text: str
    language: str
    unclear: bool


class Speech:
    def __init__(self):
        self.model_name = os.environ.get("MARICO_WHISPER_MODEL", "small")
        self.model = None
        self.model_lock = Lock()
        self.piper: dict = {}
        self.output_lock = Lock()
        self.espeak = None
        self.azure_key = os.environ.get("AZURE_SPEECH_KEY", "")
        self.azure_region = os.environ.get("AZURE_SPEECH_REGION", "")
        self.azure_resource = os.environ.get("AZURE_SPEECH_RESOURCE", "")

    def warm_input(self):
        with self.model_lock:
            if self.model is None:
                from faster_whisper import WhisperModel
                self.model = WhisperModel(
                    self.model_name, device="cpu", compute_type="int8",
                    cpu_threads=min(4, os.cpu_count() or 2),
                )

    def transcribe(self, audio: bytes, preferred: str = "en", filename: str = "turn.webm") -> SpeechResult:
        from faster_whisper.audio import decode_audio
        waveform = decode_audio(io.BytesIO(audio), sampling_rate=16000)
        if len(waveform) > 16000 * 27:
            raise ValueError("A voice turn must be 27 seconds or less.")
        if len(waveform) < 16000 * 0.16 or abs(waveform).max() < 0.007:
            return SpeechResult("", preferred, True)
        if self.azure_key and self.azure_resource:
            try:
                locales = list(dict.fromkeys((AZURE_VOICES[preferred][:5], "en-IN", "hi-IN")))
                response = httpx.post(
                    f"https://{self.azure_resource}.cognitiveservices.azure.com/speechtotext/transcriptions:transcribe",
                    params={"api-version": "2025-10-15"}, headers={"Ocp-Apim-Subscription-Key": self.azure_key},
                    files={"audio": (filename, audio), "definition": (None, json.dumps({"locales": locales}))},
                    timeout=8,
                )
                response.raise_for_status()
                phrases = response.json().get("phrases", [])
                text = " ".join(p["text"] for p in phrases)
                language = phrases[0].get("locale", preferred).split("-")[0] if phrases else preferred
                weak = any(p.get("confidence", 1.0) < 0.40 for p in phrases)
                return SpeechResult(text, language, weak or not text)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                LOG.warning("Optional Azure transcription unavailable: %s", type(error).__name__)
        self.warm_input()

        def run(language=None):
            segments, info = self.model.transcribe(
                waveform, language=language, beam_size=3, temperature=0.0, vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 300, "speech_pad_ms": 200},
                condition_on_previous_text=False, word_timestamps=True,
            )
            return list(segments), info

        segments, info = run()
        if preferred in {"hi", "en", "gu", "mr", "ta", "te", "kn", "ml", "bn", "as"} and (
            not segments or info.language not in AZURE_VOICES or
            (info.language != preferred and info.language_probability < 0.45)
        ):
            segments, info = run(preferred)
        text = " ".join(s.text.strip() for s in segments if s.text.strip())
        words = [word for s in segments for word in (s.words or [])]
        confidence = sum(w.probability for w in words) / len(words) if words else 0.0
        weak_number = any(re.search(r"\d", w.word) and w.probability < 0.35 for w in words)
        hallucination = text.casefold().strip("!?. ") in {
            "thank you for watching", "thanks for watching", "subscribe", "you", "bye",
        }
        return SpeechResult(text, info.language, not text or confidence < 0.42 or weak_number or hallucination)

    def warm_voice(self, language: str, download: bool = False):
        with self.output_lock:
            self.load_voice(language, local=not download)

    def load_voice(self, language: str, local: bool = True):
        if language in self.piper:
            return self.piper[language]
        if language not in PIPER_VOICES:
            return None
        try:
            from huggingface_hub import hf_hub_download
            from piper_tts import PiperVoice
            voice_path = hf_hub_download("rhasspy/piper-voices", PIPER_VOICES[language] + ".onnx",
                                         local_files_only=local)
            config_path = hf_hub_download("rhasspy/piper-voices", PIPER_VOICES[language] + ".onnx.json",
                                          local_files_only=local)
            voice = PiperVoice.load(voice_path, config_path=config_path)
        except Exception as error:
            if not local:
                raise
            LOG.info("Local neural voice %s unavailable: %s", language, type(error).__name__)
            return None
        self.piper[language] = voice
        return voice

    def speak(self, text: str, language: str) -> tuple[bytes, str]:
        if self.azure_key and self.azure_region and language in AZURE_VOICES:
            voice = AZURE_VOICES[language]
            locale = voice[:5]
            ssml = (f'<speak version="1.0" xml:lang="{locale}">'
                    f'<voice name="{voice}">{escape(text)}</voice></speak>')
            try:
                result = httpx.post(
                    f"https://{self.azure_region}.tts.speech.microsoft.com/cognitiveservices/v1",
                    headers={"Ocp-Apim-Subscription-Key": self.azure_key,
                             "Content-Type": "application/ssml+xml",
                             "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3"},
                    content=ssml.encode(), timeout=5,
                )
                result.raise_for_status()
                return result.content, "audio/mpeg"
            except httpx.HTTPError as error:
                LOG.warning("Optional Azure voice unavailable: %s", type(error).__name__)
        if language == "hi":
            for source, target in HINDI_PRONUNCIATION.items():
                text = re.sub(r"(?<!\w)" + re.escape(source) + r"(?!\w)", target, text, flags=re.I)
        with self.output_lock:
            voice = self.load_voice(language)
            if voice:
                try:
                    buffer = io.BytesIO()
                    with wave.open(buffer, "wb") as wav:
                        voice.synthesize_wav(text, wav)
                    if len(buffer.getvalue()) > 44:
                        return buffer.getvalue(), "audio/wav"
                except Exception as error:
                    LOG.warning("Neural synthesis failed: %s", type(error).__name__)
            if self.espeak is None:
                self.espeak = Espeak()
            return self.espeak.speak(text, language), "audio/wav"


class Espeak:
    """Use eSpeak NG in synchronous retrieval mode, without audio-device access."""

    AUDIO_OUTPUT_SYNCHRONOUS = 2
    CHARS_UTF8 = 1
    CALLBACK = C.CFUNCTYPE(C.c_int, C.POINTER(C.c_short), C.c_int, C.c_void_p)

    def __init__(self):
        library = ctypes.util.find_library("espeak-ng")
        if not library:
            raise RuntimeError("Install libespeak-ng1 or enable a neural voice to synthesise this locale.")
        self.lib = C.CDLL(library)
        self.lib.espeak_Initialize.argtypes = [C.c_int, C.c_int, C.c_char_p, C.c_int]
        self.lib.espeak_Initialize.restype = C.c_int
        self.lib.espeak_SetVoiceByName.argtypes = [C.c_char_p]
        self.lib.espeak_SetParameter.argtypes = [C.c_int, C.c_int, C.c_int]
        self.lib.espeak_SetSynthCallback.argtypes = [self.CALLBACK]
        self.lib.espeak_Synth.argtypes = [
            C.c_char_p, C.c_size_t, C.c_uint, C.c_int, C.c_uint, C.c_uint, C.c_void_p, C.c_void_p,
        ]
        self.rate = self.lib.espeak_Initialize(self.AUDIO_OUTPUT_SYNCHRONOUS, 0, None, 0)
        if self.rate <= 0:
            raise RuntimeError("eSpeak NG could not initialise.")
        self.lib.espeak_SetParameter(1, 155, 0)
        self.frames: list[bytes] = []

        @self.CALLBACK
        def receive(samples, count, events):
            if samples and count:
                self.frames.append(C.string_at(samples, count * 2))
            return 0

        self.callback = receive
        self.lib.espeak_SetSynthCallback(receive)

    def speak(self, text: str, language: str) -> bytes:
        self.frames = []
        voice = "en-gb" if language == "en" else language
        if self.lib.espeak_SetVoiceByName(voice.encode()) != 0:
            self.lib.espeak_SetVoiceByName(b"en-gb")
        encoded = text.encode("utf-8")
        if self.lib.espeak_Synth(encoded, len(encoded) + 1, 0, 1, 0, self.CHARS_UTF8, None, None) != 0:
            raise RuntimeError("Audio generation failed.")
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(self.rate)
            wav.writeframes(b"".join(self.frames))
        return output.getvalue()

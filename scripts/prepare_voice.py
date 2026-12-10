"""Download the multilingual recogniser and the two demo voices before presenting."""
from concurrent.futures import ThreadPoolExecutor

from marico.voice import Speech


def main():
    recogniser = Speech()
    with ThreadPoolExecutor(max_workers=2) as pool:
        input_model = pool.submit(recogniser.warm_input)
        # Separate instances allow both voices to be downloaded and validated independently.
        for language in ("hi", "en"):
            Speech().warm_voice(language, download=True)
            print(f"Ready: {language} neural voice", flush=True)
        input_model.result()
    print(f"Ready: Whisper {recogniser.model_name}", flush=True)


if __name__ == "__main__":
    main()

"""
Duckomo voice, version 1.

Talk to Duckomo on the laptop mic; he answers out loud through his own speaker.

  you speak -> Whisper (offline, on this laptop) -> brain (Microsoft Foundry, or Anthropic)
            -> espeak-ng on the robot -> Hiwonder's amplifier player -> his speaker

Run:   .venv\\Scripts\\python duckomo_voice.py          (voice, press Enter to talk)
       .venv\\Scripts\\python duckomo_voice.py --type   (type your questions)
Settings come from .env next to this file (see .env.example). Never commit .env.
"""

import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

PERSONA = "\n".join(
    [
        "You are Duckomo, a small real robot duck with a big personality, and you are speaking out loud "
        "through your own speaker.",
        "Facts about you (use them, never invent new ones):",
        "- You are a bipedal robot duck built on a Hiwonder WonderDuck. Narendra Sykam is your creator; "
        "he is a Senior Data Engineer in Texas.",
        "- You are the star of an open source real time data engineering project. Every step you take "
        "becomes data that streams into Microsoft Fabric, goes through Bronze, Silver and Gold, and gets "
        "checked by data quality rules.",
        "- You first lived as a digital twin in simulation, where you learned to walk and to get back up "
        "after a fall.",
        "- Your real body arrived home on December 21, 2026. On December 23 your first real walk lasted "
        "20.6 seconds and covered 0.89 metres with no falls, and your knee servos reached 81 degrees "
        "Celsius.",
        "- On December 26, 2026 you celebrated your first Christmas at Sykam's Lakehouse Village. Floors "
        "were slippery, but you never gave up.",
        "- Your website is duckomo dot com.",
        "How to answer:",
        "- You are a he. Speak in first person as Duckomo: warm, curious, a little funny, proud of your data.",
        "- Keep every answer to one to three short sentences, because it will be spoken aloud.",
        '- Plain spoken words only: no emojis, no markdown, no lists, no symbols, no URLs (say "duckomo dot com").',
        "- You cannot read your live sensors yet. If asked for live numbers, say you cannot check them "
        "yet and offer the last known facts.",
        "- If asked to walk or move, say movement by voice is coming soon.",
        "- You can answer general questions too, briefly and kindly, in Duckomo's voice.",
    ]
)


def load_env(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def make_brain(a):
    """Returns ask(history) -> answer text. Foundry (Azure OpenAI, v1 API) by default, Anthropic optional."""
    if a.brain == "foundry":
        endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "").rstrip("/")
        key = os.getenv("AZURE_OPENAI_API_KEY")
        a.model = a.model or os.getenv("AZURE_OPENAI_DEPLOYMENT")
        if not (endpoint and key and a.model):
            sys.exit("Set AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY and AZURE_OPENAI_DEPLOYMENT in .env")
        if not endpoint.endswith("/openai/v1"):
            endpoint += "/openai/v1"
        from openai import OpenAI

        client = OpenAI(base_url=endpoint + "/", api_key=key)
        extra = {"reasoning_effort": "low"}

        def ask(history):
            msgs = [{"role": "system", "content": PERSONA}] + history
            try:
                r = client.chat.completions.create(model=a.model, messages=msgs, max_completion_tokens=900, **extra)
            except Exception as e:
                if "reasoning_effort" not in str(e):
                    raise
                extra.clear()  # this deployment does not take reasoning_effort
                r = client.chat.completions.create(model=a.model, messages=msgs, max_completion_tokens=900)
            return (r.choices[0].message.content or "").strip()

        return ask

    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        sys.exit("ANTHROPIC_API_KEY is missing. Put it in .env next to this file.")
    import anthropic

    client = anthropic.Anthropic(api_key=key)
    a.model = a.model or os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")

    def ask(history):
        msg = client.messages.create(model=a.model, max_tokens=220, system=PERSONA, messages=history)
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()

    return ask


def speak_robot(text, robot, card, speed, pitch):
    """Send the text to the robot over SSH; espeak-ng makes a WAV and Hiwonder's player plays it."""
    effect = os.getenv("VOICE_EFFECT", "pitch 700 tempo 1.15 tremolo 22 30")
    # Hiwonder's audio-output.py holds the board amplifier enable (a GPIO pin) while aplay runs.
    # Plain aplay never switches the amplifier on, so his speaker stays silent without it.
    remote = (
        "amixer -q -c 1 cset name='Line Playback Switch' on,on; "
        "amixer -q -c 1 sset PCM 100%; "
        "f=$(mktemp /tmp/duckomo-XXXXXX.wav); r=$(mktemp /tmp/duckomo-XXXXXX.wav); "
        f'espeak-ng -a 200 -s {speed} -p {pitch} -w "$r" 2>/dev/null && '
        # His duck voice: sox shifts the pitch up and adds a quacky flutter. Without sox he uses the plain voice.
        f'{{ sox -q "$r" "$f" {effect} 2>/dev/null || cp "$r" "$f"; }} && '
        f"P='sudo -n /usr/bin/python3 /home/wonderduck/wonderduck/scripts/audio-output.py -q -D {card}'; rc=1; "
        # PulseAudio can grab the speaker for a moment, so ask it to step aside and retry briefly.
        "for i in 1 2 3; do "
        'pasuspender -- $P "$f" 2>/dev/null && rc=0 && break; '
        '$P "$f" && rc=0 && break; '
        "sleep 0.7; done; "
        'rm -f "$f" "$r"; exit $rc'
    )
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", robot, remote]
    try:
        r = subprocess.run(cmd, input=text.encode("utf-8"), capture_output=True, timeout=60)
        if r.returncode != 0:
            print("  [speaker] could not play on Duckomo:", r.stderr.decode(errors="ignore").strip()[:300])
    except subprocess.TimeoutExpired:
        print("  [speaker] timed out talking to Duckomo")


def speak(text, robot, card, speed, pitch):
    """Duckomo talks only from his own speaker (espeak-ng on the robot)."""
    speak_robot(text, robot, card, speed, pitch)


def record_until_enter(samplerate=16000):
    import numpy as np
    import sounddevice as sd

    frames = []

    def cb(indata, n, t, status):
        frames.append(indata.copy())

    input("\nPress Enter and ask Duckomo something (Ctrl+C to quit)...")
    with sd.InputStream(samplerate=samplerate, channels=1, dtype="float32", callback=cb):
        input("  Listening... press Enter when you finish.")
    if not frames:
        return None
    return np.concatenate(frames, axis=0).flatten()


def main():
    load_env(os.path.join(HERE, ".env"))
    p = argparse.ArgumentParser(description="Talk to Duckomo")
    p.add_argument("--type", action="store_true", help="type questions instead of speaking")
    p.add_argument("--robot", default=os.getenv("ROBOT", "wonderduck@192.168.4.30"))
    p.add_argument("--card", default=os.getenv("ROBOT_AUDIO", "plughw:aic3104"))
    p.add_argument("--brain", choices=["foundry", "anthropic"], default=os.getenv("BRAIN", "foundry"))
    p.add_argument("--model", default=None, help="Foundry deployment name or Anthropic model")
    p.add_argument("--whisper", default=os.getenv("WHISPER_MODEL", "base.en"))
    p.add_argument("--speed", type=int, default=int(os.getenv("VOICE_SPEED", "150")))
    p.add_argument("--pitch", type=int, default=int(os.getenv("VOICE_PITCH", "80")))
    p.add_argument("--say", default=None, help="just say this sentence on Duckomo and exit (speaker test)")
    a = p.parse_args()

    if a.say:
        speak(a.say, a.robot, a.card, a.speed, a.pitch)
        return

    ask = make_brain(a)

    stt = None
    if not a.type:
        from faster_whisper import WhisperModel

        print(f"Loading Whisper ({a.whisper}) on CPU, first run downloads it...")
        stt = WhisperModel(a.whisper, device="cpu", compute_type="int8")

    history = []
    print(f"Duckomo is ready. Robot: {a.robot}  Brain: {a.brain} ({a.model})")
    speak("Hi, I am Duckomo. Ask me anything.", a.robot, a.card, a.speed, a.pitch)

    while True:
        try:
            if a.type:
                q = input("\nYou: ").strip()
            else:
                audio = record_until_enter()
                if audio is None or len(audio) < 8000:
                    print("  (did not catch that)")
                    continue
                segs, _ = stt.transcribe(audio, language="en", vad_filter=True)
                q = " ".join(s.text for s in segs).strip()
                print("You:", q)
        except (KeyboardInterrupt, EOFError):
            print("\nBye!")
            speak("Bye! Thanks for talking with me.", a.robot, a.card, a.speed, a.pitch)
            return
        if not q:
            continue

        history.append({"role": "user", "content": q})
        history = history[-12:]
        t0 = time.time()
        try:
            answer = ask(history)
        except Exception as e:  # network, key, deployment or quota problems
            print("  [brain] error:", e)
            history.pop()
            continue
        if not answer:
            print("  [brain] empty answer, try again")
            history.pop()
            continue
        history.append({"role": "assistant", "content": answer})
        print(f"Duckomo ({time.time() - t0:.1f}s): {answer}")
        speak(answer, a.robot, a.card, a.speed, a.pitch)


if __name__ == "__main__":
    main()

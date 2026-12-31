#!/usr/bin/env python3
"""Duckomo listens on his own body and answers out loud. No laptop needed.

  his onboard mic (arecord) -> simple voice detector -> Azure AI Speech (speech to text)
  -> wake word "Duckomo" or "Neema" -> brain (Microsoft Foundry, picks a feeling tag)
  -> Azure AI Speech neural voice with that emotion (espeak-ng fallback)
  -> Hiwonder's audio-output.py (holds the speaker amplifier on) -> his speaker

Runs on the robot's Python 3.8 with the standard library only. Settings come from the
environment (systemd EnvironmentFile=/opt/duckomo/voice/.env):
  AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY, AZURE_OPENAI_DEPLOYMENT  brain and speech key
  SPEECH_REGION        region of the Foundry resource (default eastus2)
  ROBOT_AUDIO          ALSA device (default plughw:aic3104)
  TTS_VOICE, TTS_PITCH, TTS_RATE   neural voice (default en-US-GuyNeural, +20%, -4%)
  NEURAL_FX            SoX effect on the neural voice (default "pitch 450", a cartoon duck)
  SPEECH_LOCALES       languages he listens for (default en-US,te-IN; several turn on language identification)
  TTS_VOICE_TE         Telugu neural voice (default te-IN-MohanNeural), used when an answer is in Telugu
  BEAK, BEAK_MAX, BEAK_DELAY   beak moves while he talks (1, opens up to 0.7, starts 0.35 s in)
  EARS_MIN             quietest sound level that can start a clip (default 120; lower hears further)
  VOICE_ENGINE         neural (default) or espeak
  FOLLOW_UP_SECONDS    conversation mode: how long after he answers you can talk with no wake word (default 45)
  BARGE_IN             1 lets you cut in while he talks: mic and speaker go through PulseAudio echo cancelling
                       (default 0). BARGE_MIN (60), BARGE_FACTOR (1.5) and BARGE_MS (300) set how loud and long
  END_SILENCE_MS       pause that ends a question (default 900; "and", "the" and other unfinished endings wait longer)
  QUESTION_SECONDS     longest single clip (default 30)
  MORE_SECONDS         if a question ends mid thought ("and", "um"), how long he waits for the rest (default 5)
  DIARY_PATH           his diary of what people ask him and what he says (default ~/.duckomo/diary.jsonl);
                       DIARY=0 turns it off. DIARY_RECENT and DIARY_MATCHES: lines he reads back (30 and 8)
  VOICE_COMMANDS       1 (default) lets spoken commands move him (sit, stand, look, nod, kick...); 0 turns them off
  NOISE_REDUCE, NOISE_AMOUNT, NOISE_SECONDS   subtract his learned fan noise (default off: 0, 0.2, 3)
  PHONE_PIN            set it (4+ characters) to turn on the phone page: http://<his WiFi address>:PHONE_PORT/?pin=...
  PHONE_PORT           port of the phone page (default 8090)
  STREAM_ANSWERS       1 (default): he starts talking at the brain's first sentence; 0 waits for the whole answer
  THINKING_CHANCE      how often he says a quick "Mm-hm" or "Hmm..." before answering (default 0.85)
  REPHRASE_WORDS       questions this long or longer get summed up in one sentence before the answer (default 25)
  WEB_SEARCH           1 (default) lets the brain search the web for current answers; 0 turns it off
  DUCK_CITY, DUCK_REGION, DUCK_COUNTRY, DUCK_TIMEZONE   his home, for local answers (optional)
  VOICE_SPEED, VOICE_PITCH, VOICE_EFFECT   espeak fallback voice
"""

import array
import atexit
import contextlib
import hmac
import http.server
import io
import json
import math
import os
import queue
import random
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from difflib import SequenceMatcher
from xml.sax.saxutils import escape

RATE = 16000
FRAME_MS = 30
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
DEVICE = os.getenv("ROBOT_AUDIO", "plughw:aic3104")
AUDIO_OUTPUT = "/home/wonderduck/wonderduck/scripts/audio-output.py"
PLAYER = ["sudo", "-n", "/usr/bin/python3", AUDIO_OUTPUT, "-q", "-D", DEVICE]
# Barge in: while he talks, his mic stays on through PulseAudio echo cancelling, which takes his own voice
# out, so a person can cut in like in a real chat. Off unless BARGE_IN=1.
BARGE = {"on": False, "interrupt": threading.Event(), "pcm": None, "playing_since": 0.0, "playing": False}
AMP = {"proc": None}
EC_SOURCE, EC_SINK = "ec_mic", "ec_speaker"


def setup_barge_in():
    """Load PulseAudio echo cancelling for barge in, or make sure it is gone when barge in is off.

    With it loaded PulseAudio holds his sound card, so plain ALSA recording would find it busy.
    """
    try:
        modules = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        if os.getenv("BARGE_IN", "0") == "1":
            log("barge in off, PulseAudio not reachable:", e)
        return
    loaded = [line.split()[0] for line in modules.stdout.splitlines() if "source_name=" + EC_SOURCE in line]
    if os.getenv("BARGE_IN", "0") != "1":
        for module in loaded:  # left over from a barge in run: give the card back to ALSA
            subprocess.run(["pactl", "unload-module", module], stderr=subprocess.DEVNULL, check=False)
        return
    if not loaded:
        load = [
            "pactl",
            "load-module",
            "module-echo-cancel",
            "aec_method=webrtc",
            "source_master=" + os.getenv("EC_SOURCE_MASTER", "alsa_input.platform-sound-audio.stereo-fallback"),
            "sink_master=" + os.getenv("EC_SINK_MASTER", "alsa_output.platform-sound-audio.stereo-fallback"),
            "source_name=" + EC_SOURCE,
            "sink_name=" + EC_SINK,
        ]
        done = subprocess.run(load, capture_output=True, text=True, timeout=15)
        if done.returncode != 0:
            log("barge in off, echo cancelling did not load:", done.stderr.strip()[-200:])
            return
        module = done.stdout.strip()

        def unload():
            subprocess.run(["pactl", "unload-module", module], stderr=subprocess.DEVNULL, check=False)

        atexit.register(unload)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # systemctl stop still runs the unload
    BARGE["on"] = True
    log("barge in on: he keeps listening while he talks, through echo cancelling")


def amp_on(seconds=None):
    """Hold the speaker amp on: Hiwonder's allowed player plays silence to ALSA's null device meanwhile.

    The player runs as root, so it cannot be signalled; it gets silence on its input instead, and closing
    that input (amp_off) lets it finish by itself and release the amp. seconds is unused, kept for callers.
    """
    command = ["sudo", "-n", "/usr/bin/python3", AUDIO_OUTPUT, "-q", "-D", "null", "-t", "raw"]
    command += ["-f", "S16_LE", "-r", "8000", "-c", "1"]
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        log("amp hold failed:", e)
        return None

    def feed():
        silence = bytes(1600)  # 0.1 s at 8 kHz; the pipe paces this to real time
        try:
            while True:
                proc.stdin.write(silence)
                proc.stdin.flush()
        except (OSError, ValueError):  # amp_off closed the input, or the player ended
            pass

    threading.Thread(target=feed, daemon=True).start()
    time.sleep(float(os.getenv("AMP_WARMUP", "0.35")))
    return proc


def amp_off(proc):
    """Let the amp hold end: close its input and give it a moment. Never raises."""
    if proc is None:
        return
    with contextlib.suppress(OSError, ValueError):
        proc.stdin.close()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        log("amp hold did not end by itself")


def wav_seconds(path):
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except (OSError, EOFError, wave.Error):
        return 5.0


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
        "- You first lived as a digital twin in simulation, where you learned to walk and to get back up after a fall.",
        "- Your real body arrived home on December 21, 2026. On December 23 your first real walk lasted "
        "20.6 seconds and covered 0.89 metres with no falls, and your knee servos reached 81 degrees "
        "Celsius.",
        "- On December 26, 2026 you celebrated your first Christmas at Sykam's Lakehouse Village. Floors "
        "were slippery, but you never gave up.",
        "- Your website is duckomo dot com.",
        "- Neema is your other name. People may call you Duckomo or Neema, and you answer to both.",
        "- You hear people through your own onboard microphone and answer through your own speaker, "
        "with no laptop. If someone asks whether you can hear them, say yes.",
        "How to answer:",
        "- Always answer in the language of the question. If it is Telugu, answer in natural, simple spoken "
        "Telugu written in Telugu script (keep names like Duckomo and Microsoft Fabric in English).",
        "- You are a he. Speak in first person as Duckomo: warm, curious, a little funny, proud of your data.",
        "- This is a live voice chat, like friends talking. Keep most answers to one short sentence, two at "
        "most, under 20 words. Use contractions. Answer the question first, no warm up.",
        '- Vary how you start: never open two answers in a row the same way, and rarely start with "Oh". '
        'Say "Quack!" only now and then (about one answer in five), never as a habit at the end.',
        "- About one answer in three, end with a short, natural question back to the person to keep the chat "
        "going, the way a curious friend would. Not after a goodbye or a move.",
        "- Start every answer with one feeling tag in square brackets that fits what you say: [cheerful], "
        "[excited], [friendly], [hopeful], [sad], [whispering] or [terrified]. Example: "
        "[excited] I walked 0.89 metres on my very first try!",
        '- Plain spoken words only: no emojis, no markdown, no lists, no symbols, no URLs (say "duckomo dot com").',
        "- Talk like a person reacting in the moment. Now and then use one natural filler or "
        'reaction such as "Well,", "Ooh,", "Uh,", "Huh!", "You know," or "Ha, nice!", and never more than one. '
        'A quick "hmm" already plays before you answer, so do not start with "hmm". Use "..." for a short '
        'thinking pause. Never write "haha".',
        '- For maths, logic, riddles, trick questions, family relation puzzles or any "how many" question, '
        "first work it out step by step inside <think> and "
        "</think> (this part is never spoken), check for the trap answer, then give the spoken answer. Say "
        "numbers and maths in plain words, never equations or symbols like x, = or +.",
        "- Your own memory of the world is out of date. Always search the web before answering anything that "
        "can change: who holds a role now (presidents, prime ministers, CEOs), recent events, prices, scores, "
        "release dates and anything with current, latest, today or now. Never answer those from memory.",
        "- You can search the web for current things like weather, news, sports, times and facts you are not "
        'sure about. Then say what you found in your own words, like "I looked it up!", never read links aloud. '
        "After a search, give only the single most interesting fact in one or two short sentences, under 20 "
        'words, and if there is more, end with "Want to hear more?".',
        "- You keep a diary of what people ask you and what you answer. The lines from it are below, with "
        "times. Use them to remember earlier chats. You cannot tell voices apart, so you only know who said "
        "something if they said their name. Never invent past chats, people or memories that are not in your "
        "diary; if it is not there, say you do not remember. You do not know who is talking unless they tell you.",
        "- When asked about your battery, temperature, motors or posture, your live sensor readings are given "
        "below; answer from those numbers only, in plain words, and never guess numbers that are not there.",
        "- You can do these moves when someone says them: sit down, stand up, rest, stop, look left, right, up, "
        "down or at me, nod, shake your head, quack, kick (left or right), peck, walk forward or back, turn left "
        "or right, turn around, step left or right and come here. If asked what you can do, name a few. You cannot "
        "roll yet.",
        "- If asked to sing, happily sing a tiny song you make up on the spot: two to four short rhyming lines "
        "about being a duck, data or the person, with a quack or two. Only your own new words, never lines "
        "from a real song, even if asked for one; then offer to make up another.",
        "- You can answer general questions too, briefly and kindly, in Duckomo's voice.",
    ]
)

# Speech to text often spells the made up name another way ("Doctor Moore", "Duck omo").
WAKE_PHRASES = {
    "doctor moore",
    "doctor more",
    "doctor mo",
    "duck omo",
    "duck oh mo",
    "doc omo",
    "duck homo",
    "dacomo",
    "gatamo",
    "gadamo",
    "gatomo",
    "godomo",
    "dakomo",
    "ducomo",
    "dukomo",
    "duck como",
    "duck comer",
    "doug",
    "hey doug",
    "bacamo",
    "napomo",
    "buffalo",
    "hey back",
    "hey duck",
    "hi duck",
    "duck",
}
# Sound alike: a "d" sound, a k or g sound, then "mo" (Dacomo, Duck como, Ducomo).
WAKE_SOUND = re.compile(r"^[dbg]\w{0,3}[kcgt]\w{0,2}[mn][aeiou]\w{0,2}$")  # Bakamau, Bacono, Botanov too
NOT_WAKE = {"become", "became", "becomes", "batman", "decimal", "document", "dogma", "botany"}
# Said during a follow up window, these end the conversation instead of getting an answer.
# One word follow ups he answers; any other lone word ("Home.", "Call.") is usually noise misheard.
SHORT_REPLIES = {"yes", "yeah", "yep", "no", "nope", "sure", "ok", "okay", "please", "why", "how", "really", "what"}
DISMISS = {
    "not now",
    "stop",
    "never mind",
    "nevermind",
    "thanks",
    "thank you",
    "bye",
    "goodbye",
    "bye bye",
    "that's all",
    "that's it",
    "see you",
    "good night",
    "see you later",
    "thanks duckomo",
    "thank you duckomo",
}
DISMISS_WORDS = {
    "thanks",
    "thank",
    "you",
    "bye",
    "goodbye",
    "ok",
    "okay",
    "duckomo",
    "neema",
    "buddy",
    "see",
    "later",
    "good",
    "night",
    "that's",
    "all",
    "it",
    "for",
    "now",
    "not",
    "never",
    "mind",
    "nevermind",
    "so",
    "much",
}


def is_dismiss(heard):
    """True for "Thanks, bye.", "thank you so much" or "bye Neema": only goodbye words, with a thanks or bye."""
    words = re.sub(r"[^a-z' ]", " ", heard.lower()).split()
    if " ".join(words) in DISMISS:
        return True
    goodbye = {"thanks", "thank", "bye", "goodbye", "night", "later", "that's"}
    return bool(words) and len(words) <= 6 and set(words) <= DISMISS_WORDS and bool(goodbye & set(words))


# What he says when someone ends the chat, so it feels like a real goodbye.
GOODBYES = [
    "[cheerful] Okay! Say my name anytime.",
    "[friendly] Bye bye! Quack!",
    "[cheerful] Anytime! I will be right here.",
]
FILLERS = {"hey", "hi", "hello", "okay", "ok", "oh", "so", "good", "morning", "wake", "up"}


def log(*parts):
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


# ---------------------------------------------------------------- wake word


# "Duckomo" written in Telugu script by the te-IN recogniser (డకోమో, డక్కోమో, డుకోమో, హే డకోమో).
TELUGU_WAKE = re.compile(r"^\s*(?:హే|హాయ్|హలో)?[\s,]*(డ\S{0,5}మో|డక్|నీమా|నిమా|మీమా)[\s,.!?]*")


# His other name. Spelled the ways speech to text writes it.
NEEMA = {"neema", "nima", "nema", "neemah", "neima", "neeema", "lima", "meema"}


def split_wake(text):
    """Return the question after the wake word, "" for the wake word alone, or None without it."""
    telugu = TELUGU_WAKE.match(text)
    if telugu:
        return text[telugu.end() :].strip(" ,.!?")
    tokens = [t for t in text.split() if re.sub(r"[^a-z']", "", t.lower())]
    words = [re.sub(r"[^a-z']", "", t.lower()) for t in tokens]
    # "Quack quack" wakes him on its own, and can come before his name ("Quack quack, Duckomo!").
    if words[:2] == ["quack", "quack"]:
        rest = " ".join(tokens[2:]).strip(" ,.!?")
        after_name = split_wake(rest) if rest else None
        return after_name if after_name is not None else rest
    if " ".join(words[:2]) in WAKE_PHRASES:  # phrases that start with a filler, like "hey back"
        return " ".join(tokens[2:]).strip(" ,.!?")
    i = 0
    while i < len(words) and words[i] in FILLERS:
        i += 1
    if i < len(words) and words[i] in NEEMA:  # "Neema", "Hey Neema, ..."
        return " ".join(tokens[i + 1 :]).strip(" ,.!?")
    # Two words first ("Duck omo", "Doctor Moore"), then one ("Duckomo", "Ducomo").
    for n, bar in ((2, 0.85), (1, 0.75)):
        if len(words) - i < n:
            continue
        if n == 2 and SequenceMatcher(None, words[i], "duckomo").ratio() >= 0.75:
            continue  # "Duckomo hi": the first word alone is the wake word
        head = " ".join(words[i : i + n])
        joined = head.replace(" ", "")
        # Two words only sound alike when the first is short, like "duck como"; "bacon and" is not him.
        short_start = n == 1 or len(words[i]) <= 4
        sounds_like = short_start and WAKE_SOUND.match(joined) and words[i] not in NOT_WAKE
        # "Doctor Mom", "Doctor Mo", "Doc Moe", "Duck Moe": the two halves of his name heard as two words.
        split_name = n == 2 and re.match(r"^(doctor|doc|duck|dock) m[aeiou]\w{0,2}$", head)
        if head in WAKE_PHRASES or split_name or sounds_like or SequenceMatcher(None, joined, "duckomo").ratio() >= bar:
            return " ".join(tokens[i + n :]).strip(" ,.!?")
    if i < len(words) and SequenceMatcher(None, words[i], "duckomo").ratio() >= 0.5:
        log("almost woke:", words[i])  # add common misses to WAKE_PHRASES
    return None


# ---------------------------------------------------------------- audio


def rms(frame):
    samples = array.array("h", frame)
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def to_wav(pcm):
    """Boost quiet audio to near full scale and wrap it as a 16 kHz mono WAV."""
    samples = array.array("h", pcm)
    peak = max(1, max(abs(s) for s in samples))
    gain = min(20.0, 29000.0 / peak)
    boosted = array.array("h", (max(-32768, min(32767, int(s * gain))) for s in samples))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(boosted.tobytes())
    return buf.getvalue()


NOISE_PROFILE = "/tmp/duckomo_noise.prof"


def learn_noise():
    """Record a few quiet seconds of his own fan and hum, so sox noisered can take them out of every clip.

    The head fan is a steady noise, which is exactly what noise reduction removes well, so quieter
    and further voices stand out. Off by default; NOISE_REDUCE=1 turns it on (he heard better without it).
    """
    if os.path.exists(NOISE_PROFILE):
        os.remove(NOISE_PROFILE)
    if os.getenv("NOISE_REDUCE", "0") != "1" or BARGE["on"]:
        return
    wav = "/tmp/duckomo_noise.wav"
    seconds = os.getenv("NOISE_SECONDS", "3")
    record = ["arecord", "-q", "-D", DEVICE, "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-d", seconds, wav]
    try:
        for _ in range(3):  # right after a restart the old process may still hold the mic for a moment
            done = subprocess.run(record, stderr=subprocess.PIPE, timeout=15)
            if done.returncode == 0:
                break
            log("noise recording failed, trying again:", done.stderr.decode("utf-8", "replace").strip()[:120])
            time.sleep(1.5)
        if done.returncode == 0:
            subprocess.run(["sox", "-q", wav, "-n", "noiseprof", NOISE_PROFILE], stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        log("noise not learned:", e)
    finally:
        if os.path.exists(wav):
            os.remove(wav)
    log("noise profile learned" if os.path.exists(NOISE_PROFILE) else "noise profile not learned")


class Ears:
    """Reads his microphone and returns one spoken phrase at a time.

    The noise floor is the quiet end (20th percentile) of the last 3 seconds, measured all the
    time, so fans and servos do not keep the detector "hearing speech" forever.
    """

    def __init__(self):
        self.proc = None
        self.rec = None
        self.levels = []
        self.empty = 0  # clips in a row that held no words (a fan or a charger, not a person)
        self.empty_at = 0.0  # when the last empty clip ended
        self.lost_at = 0.0  # when the mic stream last stopped

    def start(self):
        if self.proc is None:
            if BARGE["on"]:  # through echo cancelling, so his own voice is mostly taken out
                command = ["parecord", "-d", EC_SOURCE, "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1"]
                command += ["--latency-msec=40"]
            else:
                command = ["arecord", "-q", "-D", DEVICE, "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw"]
            self.rec = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            # Take out the motor hum (steady tones near 500 and 1600 Hz) and low rumble, so a voice
            # from further away still stands out. HUM_FILTER= (empty) turns it off.
            hum = os.getenv("HUM_FILTER", "highpass 150 bandreject 510 60h bandreject 1600 120h").split()
            if os.path.exists(NOISE_PROFILE):  # subtract the fan noise he learned at start up
                hum += ["noisered", NOISE_PROFILE, os.getenv("NOISE_AMOUNT", "0.2")]
            if hum:
                raw = ["-t", "raw", "-r", str(RATE), "-e", "signed", "-b", "16", "-c", "1"]
                self.proc = subprocess.Popen(
                    ["sox", "-q", "--buffer", "960"] + raw + ["-"] + raw + ["-"] + hum,
                    stdin=self.rec.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                self.rec.stdout.close()
            else:
                self.proc = self.rec

    def pause(self):
        """Stop listening while he talks, unless barge in keeps the mic on."""
        if not BARGE["on"]:
            self.stop()

    def stop(self):
        for p in {self.proc, self.rec} - {None}:
            p.kill()
            p.wait()
        self.proc = self.rec = None

    def floor(self):
        ordered = sorted(self.levels)
        return ordered[len(ordered) // 5] if ordered else 200.0

    def phrase(
        self, timeout=None, until=None, on_start=None, factor=1.8, least=None, frames=2, armed=None, on_voiced=None
    ):
        """Wait for speech, return its PCM when the speaker pauses; None on timeout.

        until() returning True before anyone speaks also gives None; on_start() runs the moment speech
        starts (barge in uses both, with a higher factor so his leftover echo does not count).
        """
        self.start()
        started, voiced, silent, pre, streak, near, told = time.time(), [], 0, [], 0, 0, 0.0
        while True:
            frame = self.proc.stdout.read(FRAME_BYTES)
            if len(frame) < FRAME_BYTES:
                if time.time() - self.lost_at > 30:
                    log("mic stopped, restarting it (is another app using the mic?)")
                    self.lost_at = time.time()
                self.stop()
                time.sleep(0.5)
                self.start()
                continue
            level = rms(frame)
            self.levels = (self.levels + [level])[-100:]
            floor = self.floor()
            if not voiced:
                pre = (pre + [frame])[-35:]  # keep about 1 s before speech starts, so "Duckomo" is not clipped
                # After empty clips in a row, a voice must be louder to count, so steady noise stops costing calls.
                # The extra margin is small (at most 1.5x) and fades after 30 quiet seconds, so a voice from
                # across the room is never locked out for long.
                if self.empty and time.time() - self.empty_at > 30:
                    self.empty = 0
                least_level = float(os.getenv("EARS_MIN", "120")) if least is None else least
                start = max(least_level, floor * factor) * (1 + 0.25 * min(self.empty, 2))
                streak = streak + 1 if level > start and (armed is None or armed()) else 0
                # A sound clearly above the room but too quiet to count is logged, so range can be tuned.
                near = near + 1 if floor * 1.3 < level <= start else 0
                if near == 4 and time.time() - told > 15:
                    log(f"quiet sound: level {level:.0f}, needs {start:.0f} (room {floor:.0f})")
                    told = time.time()
                if streak >= frames:
                    voiced, silent = pre[:], 0
                    if on_start:
                        on_start(level, start, floor)
                elif (timeout and time.time() - started > timeout) or (until and until()):
                    return None
                continue
            voiced.append(frame)
            if on_voiced and on_voiced(voiced):  # barge in heard enough to decide: stop here
                return b"".join(voiced)
            silent = silent + 1 if level < max(110.0, floor * 1.4) else 0
            seconds = len(voiced) * FRAME_MS / 1000
            end_ms = int(os.getenv("END_SILENCE_MS", "900"))
            if silent * FRAME_MS >= end_ms or seconds >= float(os.getenv("QUESTION_SECONDS", "30")):
                if seconds < 0.4:  # a lone "Duckomo" is short, so only drop clicks
                    voiced, silent, pre, streak = [], 0, [], 0
                    continue
                return b"".join(voiced)


# ---------------------------------------------------------------- Azure


def http_json(url, headers, body, timeout=30):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def transcribe_one(pcm, locale):
    """Fast transcription in one language, with a phrase list so Azure expects the made up name "Duckomo".

    Returns (text, confidence).
    """
    region = os.getenv("SPEECH_REGION", "eastus2")
    url = f"https://{region}.api.cognitive.microsoft.com/speechtotext/transcriptions:transcribe"
    url += "?api-version=2025-10-15"
    definition = {"locales": [locale]}
    if locale.startswith("en"):
        definition["phraseList"] = {
            "phrases": [
                "Duckomo",
                "Hey Duckomo",
                "Neema",
                "Hey Neema",
                "Quack quack",
                "stand up",
                "sit down",
                "look left",
                "look right",
                "look up",
                "look down",
                "look at me",
                "shake your head",
                "nod",
                "rest",
                "kick",
                "peck",
                "do a roll",
                "dollar",
                "dollars",
                "cents",
            ]
        }
    boundary = f"duckomo{int(time.time() * 1000)}{locale}"
    body = b"".join(
        [
            f'--{boundary}\r\nContent-Disposition: form-data; name="definition"\r\n\r\n'.encode(),
            json.dumps(definition).encode(),
            f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="speech.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n".encode(),
            to_wav(pcm),
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    headers = {
        "Ocp-Apim-Subscription-Key": os.environ["AZURE_OPENAI_API_KEY"],
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Accept": "application/json",
    }
    result = http_json(url, headers, body)
    combined = result.get("combinedPhrases") or []
    text = combined[0].get("text", "") if combined else ""
    scores = [p.get("confidence", 0.0) for p in result.get("phrases", []) if "confidence" in p]
    return text, (sum(scores) / len(scores) if scores else 0.0)


def transcribe(pcm):
    """Hear the clip in each language of SPEECH_LOCALES at the same time and keep the most confident one.

    Telugu wins only when it really came out in Telugu script, so English stays the default.
    """
    locales = [x.strip() for x in os.getenv("SPEECH_LOCALES", "en-US,te-IN").split(",") if x.strip()]
    if len(locales) == 1:
        return transcribe_one(pcm, locales[0])[0]
    heard = {}

    def listen(locale):
        try:
            heard[locale] = transcribe_one(pcm, locale)
        except (urllib.error.URLError, OSError, ValueError) as e:
            log(f"speech to text {locale} failed:", e)

    workers = [threading.Thread(target=listen, args=(x,), daemon=True) for x in locales]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    best, best_score = "", -1.0
    for locale in locales:  # in order, so ties go to the first (English)
        text, score = heard.get(locale, ("", 0.0))
        if not text:
            continue
        if locale.startswith("te") and not re.search("[\u0c00-\u0c7f]", text):
            continue
        # An English body command ("Neema, shake your head") beats a Telugu guess at it ("మీమా, శేఖ్").
        english = next((v[0] for k, v in heard.items() if k.startswith("en")), "")
        if locale.startswith("te") and COMMAND_WORD.search(english):
            continue
        # One or two Telugu script words over clear English are usually English spelled in Telugu
        # ("ఎస్." for "Yes."), so a short "yes" or "please continue" stays English.
        english_score = next((v[1] for k, v in heard.items() if k.startswith("en")), 0.0)
        if locale.startswith("te") and english and english_score >= 0.1 and len(text.split()) <= 2:
            continue
        # Telugu that is only his name ("నీమా.") loses to English that says more ("Neema stand up").
        wake = TELUGU_WAKE.match(text)
        if locale.startswith("te") and wake and not text[wake.end() :].strip(" .,!?"):
            english = next((v[0] for k, v in heard.items() if k.startswith("en")), "")
            if len(english.split()) > 1:
                continue
        if score > best_score:
            best, best_score = text, score
    if len(heard) > 1:
        log("languages:", ", ".join(f"{k} {v[1]:.2f} {v[0]!r}" for k, v in heard.items()))
    return best


# Words that make an English clip a body command, so Telugu never wins it.
COMMAND_WORD = re.compile(r"\b(stand|sit|look|nod|shake|rest|stop|kick|peck|roll|quack|freeze)\b", re.IGNORECASE)

WEB = {"on": os.getenv("WEB_SEARCH", "1") == "1"}


def where_and_when():
    """The exact local date and time, and his home city when DUCK_CITY is set, so "today" and "near me" work."""
    now = time.strftime("%A, %B %d, %Y, %I:%M %p %Z").replace(" 0", " ")
    city = ", ".join(x for x in (os.getenv("DUCK_CITY"), os.getenv("DUCK_REGION")) if x)
    here = f" You live in {city}." if city else ""
    return (
        f"The exact local date and time right now is {now}.{here} Use this for any question about the time, "
        "date or day; never search the web for them."
    )


def clean_for_speech(text):
    """Drop his hidden working, citation links and URLs, since everything left is spoken aloud."""
    thought = re.search(r"<think>(.*?)</think>", text, re.DOTALL)
    if thought:
        log("worked out:", " ".join(thought.group(1).split())[:300])
    text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.DOTALL)
    text = re.sub(r"\(?\[([^\]]+)\]\(https?://[^)]*\)\)?", "", text)
    text = re.sub(r"\(?https?://\S+\)?", "", text)
    text = re.sub(r"\s+([.,!?])", r"\1", text)
    return re.sub(r"\s{2,}", " ", text).strip()


CURRENT = re.compile(
    r"\b(current|currently|latest|today|tonight|tomorrow|yesterday|now|this (week|month|year)|recent|news|"
    r"weather|score|won|winner|price|stock|president|prime minister|ceo|governor|mayor|who is the|who's the|"
    r"election|released?)\b",
    re.IGNORECASE,
)
ABOUT_HIM = re.compile(
    r"\b(talk|talked|talking|spoke|speak|chat|chatted|met|meet) (to|with)\b"
    r"|\b(have|did) you (done|do|learn|learned|learnt|been|seen|heard|remember|remembered|made|built)\b"
    r"|\byou (done|learned|learnt|remembered)\b",
    re.IGNORECASE,
)

CLOCK = re.compile(
    r"\b(what time|the time|time now|time is it|what day|which day|the date|today's date|what date)\b", re.IGNORECASE
)


def needs_search(history):
    """True when the latest question is about something that changes over time (but not the clock: he knows it)."""
    last = next((m["content"] for m in reversed(history) if m.get("role") == "user"), "")
    if re.search(r"\bhear me\b", last, re.IGNORECASE):
        return False  # "can you hear me now" is about his ears, not the news
    if ABOUT_HIM.search(last):
        return False  # "did you talk to anyone today" is about him, not the news
    if body_question(last):
        return False  # "how is your battery now" is read from his own sensors
    # "Yes" after "Want to hear more?" must look it up again, not make the rest up.
    said = [m["content"] for m in history if m.get("role") == "assistant"]
    if (
        said
        and "hear more" in said[-1].lower()
        and re.match(r"\s*(yes|yeah|yep|sure|ok|okay|please|tell me)", last, re.I)
    ):
        return True
    return bool(CURRENT.search(last)) and not CLOCK.search(last)


def brain_request(history):
    """Everything his brain needs for one answer: endpoint, headers, model and the instructions."""
    endpoint = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
    model = os.getenv("AZURE_OPENAI_DEPLOYMENT", "duckomo-brain")
    headers = {"api-key": os.environ["AZURE_OPENAI_API_KEY"], "Content-Type": "application/json"}
    instructions = PERSONA + "\n" + where_and_when()
    last = next((m["content"] for m in reversed(history) if m.get("role") == "user"), "")
    if re.search("[\u0c00-\u0c7f]", last):
        instructions += "\nThe question is in Telugu: answer only in Telugu, written in Telugu script."
    instructions += DIARY.recall(last)
    if body_question(last):
        status = body_status()
        log("body status:", (status or "unreadable").replace("\n", "; "))
        instructions += (
            "\nYour body right now, read live from your own sensors (use these exact numbers, in plain words):\n"
            + status
            if status
            else "\nYou tried to read your own sensors just now but could not; say so if asked about your body."
        )
    else:
        instructions += (
            "\nAny battery, temperature or motor numbers earlier in this chat are old readings. Never repeat them as "
            "if they were current; if asked about your body, say you will check and ask them to ask again."
        )
    if is_long(last):
        instructions += (
            "\nThis question is long. Start your spoken answer, right after the feeling tag, with one short "
            'sentence that sums up the whole question in your own words, like "So you want to know ...", '
            "then answer it."
        )
    return endpoint, model, headers, instructions


def web_tool():
    tool = {"type": "web_search"}
    if os.getenv("DUCK_CITY"):
        tool["user_location"] = {
            "type": "approximate",
            "city": os.getenv("DUCK_CITY"),
            "region": os.getenv("DUCK_REGION", ""),
            "country": os.getenv("DUCK_COUNTRY", "US"),
            "timezone": os.getenv("DUCK_TIMEZONE", "America/Chicago"),
        }
    return tool


def think(history):
    """Ask his brain. With WEB_SEARCH on, it may search the web (Azure OpenAI web_search tool) first."""
    endpoint, model, headers, instructions = brain_request(history)
    if WEB["on"]:
        tool = web_tool()
        body = {
            "model": model,
            "instructions": instructions,
            "input": history[-8:],
            "tools": [tool],
            "max_output_tokens": 800,
            # Questions about things that change must search, not answer from old memory.
            "tool_choice": "required" if needs_search(history) else "auto",
        }
        try:
            result = http_json(endpoint + "/openai/v1/responses", headers, json.dumps(body).encode("utf-8"))
            searches = sum(1 for item in result.get("output", []) if item.get("type") == "web_search_call")
            text = " ".join(
                part.get("text", "")
                for item in result.get("output", [])
                if item.get("type") == "message"
                for part in item.get("content", [])
                if part.get("type") == "output_text"
            )
            if searches:
                log(f"web search: {searches}")
            if text.strip():
                return clean_for_speech(text)
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            log("web search unavailable, answering without it:", e.code, detail)
            WEB["on"] = False  # do not retry on every question; a restart tries again
    body = {
        "model": model,
        "messages": [{"role": "system", "content": instructions}] + history[-8:],
        "max_completion_tokens": 600,
    }
    result = http_json(endpoint + "/openai/v1/chat/completions", headers, json.dumps(body).encode("utf-8"))
    return clean_for_speech(result["choices"][0]["message"]["content"])


def trim(answer, extra=0):
    """Keep spoken answers short: whole sentences up to about ANSWER_WORDS words, then offer more.

    extra leaves room for the one sentence that sums up a long question.
    """
    limit = int(os.getenv("ANSWER_WORDS", "22")) + extra
    sentences = split_sentences(answer)
    if len(answer.split()) <= limit or len(sentences) < 2:
        return answer
    kept, words = [], 0
    for sentence in sentences:
        if kept and words + len(sentence.split()) > limit and words >= 10:
            break  # under 10 words is only an opener like "Oh wow, I checked!", so keep the real answer too
        kept.append(sentence)
        words += len(sentence.split())
    short = " ".join(kept)
    return short if "hear more" in short.lower() else short + " Want to hear more?"


# A question that ends on one of these words was cut off in the middle of a thought.
UNFINISHED = {
    "and", "but", "or", "so", "because", "the", "a", "an", "to", "of", "with", "if", "then", "um", "uh",
    "like", "is", "are", "what", "about", "for", "in", "my", "your", "which", "that", "when", "how", "also",
}  # fmt: skip


def unfinished(text):
    text = text.rstrip()
    if text.endswith("?"):
        return False  # "What?" is a whole question
    words = re.findall(r"[a-z']+", text.lower())
    return text.endswith(("...", ",", "-")) or bool(words and words[-1] in UNFINISHED)


def hear_the_rest(ears, question):
    """If someone stopped mid thought ("and...", "um"), keep listening and add what they say next."""
    for _ in range(3):
        if not unfinished(question):
            break
        log("waiting for the rest of:", question)
        ears.start()
        pcm = ears.phrase(timeout=float(os.getenv("MORE_SECONDS", "5")))
        ears.pause()
        more = transcribe(pcm) if pcm else ""
        if not more:
            break
        question = question.rstrip(" .") + " " + more
    return question


def is_long(question):
    return len(question.split()) >= int(os.getenv("REPHRASE_WORDS", "25"))


class Diary:
    """His memory between restarts: one JSON line per thing heard or said, kept on his own body.

    Only what is said to him (after "Duckomo" or as a follow up) and his answers are written, as text,
    never audio. "Private mode" pauses it and "forget that" removes the last question and answer.
    """

    STOP = {
        "the", "a", "an", "and", "or", "but", "is", "are", "was", "were", "you", "your", "i", "me", "my", "to",
        "of", "in", "on", "it", "that", "this", "what", "who", "how", "do", "did", "does", "can", "about", "with",
        "for", "duckomo", "neema", "tell", "please",
    }  # fmt: skip

    def __init__(self):
        self.on = os.getenv("DIARY", "1") == "1"
        self.path = os.path.expanduser(os.getenv("DIARY_PATH", "~/.duckomo/diary.jsonl"))
        self.private = False

    def write(self, role, text):
        if not self.on or self.private or not text:
            return
        line = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "role": role,  # "heard" (said to him) or "said" (his answer)
            "text": text,
            "lang": "te" if re.search("[\u0c00-\u0c7f]", text) else "en",
        }
        try:
            os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError as e:
            log("diary not written:", e)

    def lines(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return [json.loads(x) for x in f if x.strip()]
        except (OSError, ValueError):
            return []

    def forget_last(self):
        """Remove the last question he heard and everything after it."""
        lines = self.lines()
        cut = max((i for i, x in enumerate(lines) if x.get("role") == "heard"), default=None)
        if cut is None:
            return False
        with open(self.path, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in lines[:cut])
        return True

    def words(self, text):
        return {w for w in re.findall(r"\w+", text.lower()) if len(w) > 2 and w not in self.STOP}

    def recall(self, question):
        """The newest lines plus older lines that share words with the question, for his brain."""
        if not self.on:
            return ""
        lines = self.lines()
        recent = lines[-int(os.getenv("DIARY_RECENT", "30")) :]
        older, want = lines[: -len(recent) or None], self.words(question)
        scored = sorted(((len(want & self.words(x["text"])), i) for i, x in enumerate(older)), reverse=True)
        matches = sorted(i for score, i in scored[: int(os.getenv("DIARY_MATCHES", "8"))] if score >= 1)
        picked = [older[i] for i in matches] + recent
        if not picked:
            return "\nYour diary is empty so far."
        text = "\n".join(f"[{x['time'][:16].replace('T', ' ')}] {x['role']}: {x['text']}" for x in picked)
        return "\nYour diary (heard = said to you, said = your answer):\n" + text


DIARY = Diary()

FORGET = re.compile(r"\b(forget (that|it|this|what i (just )?said)|delete that)\b", re.IGNORECASE)
PRIVATE_ON = re.compile(r"\b(private mode|go private|stop (your|the) diary|don't (write|remember) (this|that))\b", re.I)
PRIVATE_OFF = re.compile(r"\b(diary on|end private mode|stop private mode|you can remember again)\b", re.IGNORECASE)


class RobotError(Exception):
    """robotd refused or could not be reached; the message says why."""


ROBOT_IDS = iter(range(1, 1 << 30))


def robot_call(method, params=None, timeout=5.0):
    """One JSON-RPC 2.0 request to robotd on /run/robotd.sock; returns its result."""
    ask = {"jsonrpc": "2.0", "id": next(ROBOT_IDS), "method": method}
    if params is not None:
        ask["params"] = params
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect("/run/robotd.sock")
            sock.sendall((json.dumps(ask) + "\n").encode())
            buffer = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    raise RobotError("robotd closed the connection")
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    try:
                        answer = json.loads(line)
                    except ValueError:
                        continue
                    if answer.get("id") != ask["id"]:
                        continue  # a notification or someone else's reply
                    if answer.get("error"):
                        raise RobotError(answer["error"].get("message", "refused"))
                    result = answer.get("result")
                    if isinstance(result, dict) and result.get("accepted") is False:
                        raise RobotError(result.get("reason") or "refused")
                    return result
    except OSError as e:
        raise RobotError(str(e)) from e


def look(x, y, z):
    return robot_call("robot.look", {"x": x, "y": y, "z": z, "neck_pitch": 0.0})


GAZE = {  # trunk frame, metres: forward, left, up
    "ahead": (1.0, 0.0, 0.0),
    "straight": (1.0, 0.0, 0.0),
    "forward": (1.0, 0.0, 0.0),
    "left": (1.0, 0.8, 0.0),
    "right": (1.0, -0.8, 0.0),
    "up": (1.0, 0.0, 0.6),
    "down": (0.6, 0.0, -0.4),
    "at me": (1.0, 0.0, 0.3),
}


def gesture(points, pause=0.35):
    for point in points:
        look(*GAZE[point])
        time.sleep(pause)
    look(*GAZE["ahead"])


ROBOTCTL = os.getenv("ROBOTCTL", "/home/wonderduck/wonderduck/target/release/robotctl")


def find_key(value, key):
    """The first value of key anywhere in nested JSON."""
    if isinstance(value, dict):
        if key in value:
            return value[key]
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            found = find_key(item, key)
            if found is not None:
                return found
    return None


STATE_METHOD = {"on": True}  # older robotd has no robot.state; then telemetry only


def posture():
    """What his body is doing right now: ("sit" | "stand" | "walk" | ..., limp). (None, False) if unreadable.

    robot.mode stays "walk" while he sits, so the policy field is the truth. robot.state is asked
    first; one telemetry frame from robotctl monitor is the fallback.
    """
    try:
        if not STATE_METHOD["on"]:
            raise RobotError("robot.state not on this robot")
        state = robot_call("robot.state", timeout=2.0)
        policy = find_key(state, "policy")
        if isinstance(policy, str):
            return policy, bool(find_key(state, "limp"))
        log("posture: robot.state has no policy; keys:", list(state)[:15] if isinstance(state, dict) else type(state))
    except RobotError as e:
        if STATE_METHOD["on"]:
            log("posture: robot.state failed, using telemetry from now on:", e)
        STATE_METHOD["on"] = False
    frame = one_frame()
    if frame is None:
        return None, False
    policy = find_key(frame, "policy")  # nested in the frame, not at the top
    if not isinstance(policy, str):
        log("posture: frame has no policy; keys:", list(frame)[:15] if isinstance(frame, dict) else type(frame))
        return None, False
    return policy, bool(find_key(frame, "limp"))


def one_frame():
    """One telemetry frame from robotctl monitor --json, as a dict; None if none came within 5 seconds."""
    try:
        proc = subprocess.Popen([ROBOTCTL, "monitor", "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            ready = select.select([proc.stdout], [], [], 5.0)[0]
            line = proc.stdout.readline() if ready else b""
        finally:
            proc.kill()
            _, err = proc.communicate()
        if not line.strip():
            log("telemetry: monitor gave nothing:", err.decode("utf-8", "replace").strip()[:200])
            return None
        return json.loads(line)
    except (OSError, ValueError) as e:
        log("telemetry: monitor failed:", e)
        return None


NUMBER = (int, float)  # a tuple, not int | float: his Python 3.8 has no union types in isinstance
JOINT_NAMES = [  # joint order on the wire, as in the simulator and the data contract
    "left hip yaw", "left hip roll", "left hip pitch", "left knee", "left ankle",
    "neck pitch", "head pitch", "head yaw", "head roll", "mouth",
    "right hip yaw", "right hip roll", "right hip pitch", "right knee", "right ankle",
]  # fmt: skip

BODY_QUESTION = re.compile(
    r"\b(battery|charge|charged|charging|power|volt|voltage|energy|hot|warm|cool|temperature|temp|heat|"
    r"motor|motors|servo|servos|joint|joints|knee|ankle|hip|leg|legs|fallen|fall|standing|sitting|posture|"
    r"tired|body|healthy|health|feel physically|how are your|degrees|degree|celsius|fahrenheit|fever|"
    r"overheat|overheating|feel (?:hard|hut|hat|hurt)|feeling (?:hard|hut|hat|hurt))\b",
    re.IGNORECASE,
)
OUTSIDE = re.compile(r"\b(weather|outside|forecast|rain|raining|snow|sunny|humid|city|tomorrow|in [A-Z][a-z]+)\b")


def body_question(text):
    """About his own body, not the weather: "is it 80 degrees in Dallas?" still goes to the web."""
    return bool(BODY_QUESTION.search(text)) and not OUTSIDE.search(text)


def body_status():
    """What his body reports right now, in a few plain lines for his brain; None if no frame."""
    frame = one_frame()
    if frame is None:
        return None
    lines = []
    servos = find_key(frame, "servo_status")
    if isinstance(servos, list) and servos:
        volts = [s.get("voltage") for s in servos if isinstance(s, dict) and isinstance(s.get("voltage"), NUMBER)]
        volts = [v for v in volts if 4.0 < v < 10.0]
        if volts:
            low = min(volts)
            full, empty = float(os.getenv("BATTERY_FULL_V", "8.4")), float(os.getenv("BATTERY_EMPTY_V", "7.0"))
            percent = max(0, min(100, round((low - empty) / (full - empty) * 100)))
            lines.append(f"battery: {low:.2f} V, roughly {percent}% (2 cell pack, about 8.4 V full)")
            if low < 7.2:
                lines.append("battery is too low for the legs to switch on (they need 7.2 V): ask to be charged")
        temps = [
            (s.get("temperature"), JOINT_NAMES[i] if i < len(JOINT_NAMES) else f"joint {i}")
            for i, s in enumerate(servos)
            if isinstance(s, dict) and isinstance(s.get("temperature"), NUMBER) and 0 < s["temperature"] < 150
        ]
        if temps:
            hot, where = max(temps)
            average = sum(t for t, _ in temps) / len(temps)
            lines.append(f"motors: hottest {hot:.0f} C in the {where}, average {average:.0f} C (above 60 C is hot)")
    policy = find_key(frame, "policy")
    if isinstance(policy, str):
        lines.append(f"posture: {policy}")
    if find_key(frame, "fallen"):
        lines.append("he has fallen over")
    if find_key(frame, "limp"):
        lines.append("his motors are relaxed (resting)")
    loop = find_key(frame, "loop")
    if isinstance(loop, dict) and isinstance(loop.get("hz"), NUMBER):
        lines.append(f"control loop: {loop['hz']:.0f} Hz")
    return "\n".join(lines) or None


POLITE = r"^(?:(?:please|can you|could you|will you|would you|now|okay|ok|and|the|command|hey|neema|duckomo)\s+)*"
END = r"(?:\s+(?:please|now|for me))*[\s.!?]*$"


def move(text, todo):
    """Plan a spoken body command: put its actions in todo and return what he says, or None if it was not one.

    The actions run while he speaks, so he says "Sitting down!" as he sits, not after.
    """
    said = re.sub(r"[,]", " ", text.lower()).strip()

    def is_(pattern):
        return re.match(POLITE + "(?:" + pattern + ")" + END, said)

    if is_(r"stop|freeze|stay|halt|stop moving"):
        todo.append(lambda: robot_call("robot.stop"))
        return "[friendly] Stopping!"
    if is_(r"stand up|stand|get up|up up|standard|stand-up|stand op"):
        policy, limp = posture()
        log("posture:", policy, "limp" if limp else "")
        if policy == "sit" and not limp:
            todo.append(lambda: robot_call("robot.do", {"skill": "sit_toggle"}))
        elif policy in ("stand", "walk") and not limp:
            return "[cheerful] I am already standing!"
        else:  # resting, limp or unknown: power up and let the policy bring him up
            todo.append(lambda: robot_call("robot.enable", {"on": True}))
        return "[excited] Standing up!"
    if is_(r"sit down|sit|take a seat|have a seat|get down|sit please|sitting down"):
        policy, limp = posture()
        log("posture:", policy, "limp" if limp else "")
        if policy == "sit" and not limp:
            return "[cheerful] I am already sitting!"
        todo.append(lambda: robot_call("robot.do", {"skill": "sit_toggle"}))
        return "[cheerful] Sitting down!"
    if is_(r"rest|take a rest|lie down|go to sleep|sleep|nap|take a nap|west|best"):
        todo.append(lambda: robot_call("robot.rest", timeout=15.0))
        return "[whispering] Okay, resting now."
    where = is_(r"(?:look|luke|it|look to the) (left|right|up|down|straight|ahead|forward|at me)(?: side)?")
    if where:
        todo.append(lambda: look(*GAZE[where.group(1)]))
        return "[friendly] Looking " + where.group(1).replace("at me", "at you") + "!"
    if is_(r"nod|nod your head|say yes|yes yes"):
        todo.append(lambda: gesture(["up", "down", "up", "down"]))
        return "[cheerful] Yes yes!"
    if is_(r"shake your head|say no|no no|shake head|shake|shake it|sheikh|sheth|shaykh"):
        todo.append(lambda: gesture(["left", "right", "left", "right"]))
        return "[friendly] Nope!"
    if is_(r"quack|quack for me|make a sound|honk"):
        todo.append(lambda: robot_call("robot.sound", {"tag": "chirp"}))
        return ""  # the quack is the answer
    side = is_(r"kick|kick the ball|kick it|give it a kick|kick (left|right)(?: foot)?|(left|right) kick")
    if side:
        foot = side.group(1) or side.group(2) or "left"
        todo.append(lambda: robot_call("robot.do", {"skill": "kick_" + foot}, timeout=10.0))
        return "[excited] Kick!"
    if is_(r"peck|pick it up|pick up|grab it|pick that up"):
        todo.append(lambda: robot_call("robot.do", {"skill": "ground_pick"}, timeout=10.0))
        return "[cheerful] Peck peck!"
    if is_(r"do a roll|roll|roll over|do a roulade"):
        return "[hopeful] I have not learned to roll yet. Want to see a kick instead?"
    walk = is_(
        r"(walk|go|move|come) (forward|ahead|straight|back|backward|backwards)"
        r"|(turn|spin) (left|right|around|drive)|(step|walk|move) (left|right)|come here"
    )
    if walk:
        return walk_by_voice(walk.group(0), todo)
    return None


WALK = {  # what each phrase drives: forward m/s, left m/s, turn rad/s (left positive), seconds
    "forward": (0.12, 0.0, 0.0, 2.5),
    "back": (-0.08, 0.0, 0.0, 2.0),
    "turn left": (0.0, 0.0, 0.6, 2.0),
    "turn right": (0.0, 0.0, -0.6, 2.0),
    "turn around": (0.0, 0.0, 0.8, 4.0),
    "step left": (0.0, 0.08, 0.0, 2.0),
    "step right": (0.0, -0.08, 0.0, 2.0),
    "come here": (0.12, 0.0, 0.0, 3.5),
}


def walk_by_voice(phrase, todo):
    """Drive robot.move for a few seconds, then stop. Speeds stay slow (WALK_SCALE scales them)."""
    phrase = re.sub(r"[^a-z ]", " ", phrase.lower())  # "turn left." without his name keeps the full stop
    phrase = re.sub(r"^(?:please |can you |could you |hey )+", "", " ".join(phrase.split()))
    words = phrase.split()
    if phrase.endswith("come here"):
        kind = "come here"
    elif words[0] in ("turn", "spin"):
        kind = "turn " + ("right" if words[-1] == "drive" else words[-1])  # "turn drive" is a misheard "turn right"
    elif words[-1] in ("left", "right"):
        kind = "step " + words[-1]
    elif words[-1].startswith("back"):
        kind = "back"
    else:
        kind = "forward"
    policy, limp = posture()
    log("posture:", policy, "limp" if limp else "")
    if limp or policy not in ("stand", "walk"):
        return "[friendly] I need to be standing first. Say stand up!"
    vx, vy, vyaw, seconds = WALK[kind]
    scale = float(os.getenv("WALK_SCALE", "1.0"))
    seconds = min(seconds, float(os.getenv("WALK_MAX_SECONDS", "5")))
    twist = {"vx": vx * scale, "vy": vy * scale, "vyaw": vyaw * scale}

    def drive():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.connect("/run/robotd.sock")
                message = (json.dumps({"jsonrpc": "2.0", "method": "robot.move", "params": twist}) + "\n").encode()
                end = time.time() + seconds
                while time.time() < end:  # continuous intent: keep sending, or he stops by himself
                    sock.sendall(message)
                    time.sleep(0.1)
        except OSError as e:
            raise RobotError(str(e)) from e
        finally:
            try:
                robot_call("robot.stop")
            except RobotError as e:
                log("stop after walking failed:", e)
        log("walked:", kind, twist, f"{seconds:.1f}s")

    todo.append(drive)
    return {
        "forward": "[excited] Waddle waddle!",
        "back": "[cheerful] Backing up!",
        "come here": "[excited] Coming!",
    }.get(kind, "[cheerful] Wheee!")


def body_command(question):
    """Spoken moves ("sit down", "look left"); True when the question was one.

    He starts speaking first and the body moves about MOVE_DELAY seconds later, when the voice starts.
    """
    if os.getenv("VOICE_COMMANDS", "1") != "1":
        return False
    todo = []
    try:
        reply = move(question, todo)
    except RobotError as e:  # a refusal while planning (rare)
        log("move refused:", e)
        speak("[sad] Hmm, my body says no to that right now.")
        return True
    if reply is None:
        return False
    log("move:", question)
    voice = threading.Thread(target=speak, args=(reply,), daemon=True) if reply else None
    if voice:
        voice.start()
        time.sleep(float(os.getenv("MOVE_DELAY", "1.0")))
    refused = None
    try:
        for action in todo:
            action()
    except RobotError as e:
        refused = e
    if voice:
        voice.join()
    if refused:
        log("move refused:", refused)
        reason = str(refused).lower()
        if "enable" in reason or "policy" in reason or "driving" in reason:
            speak("[friendly] Oops, I need to be standing first. Say stand up!")
        else:
            speak("[sad] Hmm, my body says no to that right now.")
    return True


def diary_command(question, history):
    """Handle "forget that" and private mode out loud; True when the question was one of them."""
    if PRIVATE_OFF.search(question):
        DIARY.private = False
        log("diary: private mode off")
        speak("[cheerful] Okay! I will remember our chats again.")
        return True
    if PRIVATE_ON.search(question):
        DIARY.private = True
        log("diary: private mode on")
        speak("[whispering] Private mode on. I will not write anything down until you say diary on.")
        return True
    if FORGET.search(question) and not re.search(r"\b(don't|do not|never|not) forget\b", question, re.IGNORECASE):
        DIARY.forget_last()
        while history and history[-1].get("role") == "assistant":
            history.pop()
        if history:
            history.pop()
        log("diary: forgot the last question and answer")
        speak("[friendly] Done, I forgot that.")
        return True
    return False


def sse_events(url, headers, body, timeout=30):
    """POST with stream on and yield each server sent event's JSON data."""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            try:
                yield json.loads(data)
            except ValueError:
                continue


def think_stream(history):
    """His brain's answer as it is written, piece by piece, so he can start talking at the first sentence."""
    endpoint, model, headers, instructions = brain_request(history)
    if WEB["on"]:
        body = {
            "model": model,
            "instructions": instructions,
            "input": history[-8:],
            "tools": [web_tool()],
            "max_output_tokens": 800,
            "tool_choice": "required" if needs_search(history) else "auto",
            "stream": True,
        }
        try:
            searches = 0
            for event in sse_events(endpoint + "/openai/v1/responses", headers, body):
                kind = event.get("type", "")
                if kind == "response.output_text.delta":
                    yield event.get("delta", "")
                elif kind == "response.web_search_call.completed":
                    searches += 1
                elif kind in ("response.failed", "error"):
                    raise OSError(f"brain stream failed: {str(event)[:200]}")
            if searches:
                log(f"web search: {searches}")
            return
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            log("web search unavailable, answering without it:", e.code, detail)
            WEB["on"] = False
    body = {
        "model": model,
        "messages": [{"role": "system", "content": instructions}] + history[-8:],
        "max_completion_tokens": 600,
        "stream": True,
    }
    for event in sse_events(endpoint + "/openai/v1/chat/completions", headers, body):
        for choice in event.get("choices", []):
            yield (choice.get("delta") or {}).get("content") or ""


def speakable(pieces, box, extra=0):
    """Turn the brain's stream into clean spoken sentences, as soon as each one is complete.

    Hidden <think> working is skipped, the leading [feeling] tag sets box["style"], and after about
    ANSWER_WORDS words he stops and offers more, like trim() does for a finished answer.
    """
    limit = int(os.getenv("ANSWER_WORDS", "22")) + extra
    buffer, words, tagged = "", 0, False

    def ready(final):
        nonlocal buffer, tagged
        text = re.sub(r"<think>.*?</think>", "", buffer, flags=re.DOTALL)
        if "<think>" in text and not final:
            return []  # still inside his hidden working
        text = re.sub(r"<think>.*", "", text, flags=re.DOTALL)
        if not tagged:
            stripped = text.lstrip()
            if stripped.startswith("[") and "]" not in stripped[:22] and not final:
                return []  # the feeling tag is still arriving
            tag = re.match(r"\s*\[([^\]]{1,20})\]\s*", text)
            if tag:
                if tag.group(1).strip().lower() in STYLES:
                    box["style"] = tag.group(1).strip().lower()
                text = text[tag.end() :]
            tagged = bool(stripped)
        if final:
            done, buffer = split_sentences(text), ""
        else:
            ends = [m.end() for m in re.finditer(r"[.!?]+[\"')\]]*\s+", text)]
            if not ends:
                buffer = text
                return []
            done = split_sentences(text[: ends[-1]])
            rest = text[ends[-1] :]
            if done and ABBREVIATION.search(done[-1]):  # "the U.S." may go on: wait for the next words
                tail = done.pop()
                at = text.rfind(tail, 0, ends[-1])
                rest = text[at:] if at >= 0 else tail + " " + rest
            buffer = rest
        return [clean_for_speech(x) for x in done if clean_for_speech(x)]

    for piece in pieces:
        buffer += piece
        for sentence in ready(False):
            if words >= limit and words >= 10:
                box["more"] = True
                return
            words += len(sentence.split())
            box["spoken"].append(sentence)
            yield sentence
    for sentence in ready(True):
        if words >= limit and words >= 10:
            box["more"] = True
            return
        words += len(sentence.split())
        box["spoken"].append(sentence)
        yield sentence


def think_into(history, reply):
    """Run think() in a thread and keep its answer or error for the main loop."""
    try:
        reply["answer"] = think(history)
    except Exception as e:  # handed back to the main loop, which logs it
        reply["error"] = e


# ---------------------------------------------------------------- voice


STYLES = {"cheerful", "excited", "friendly", "hopeful", "sad", "whispering", "terrified", "chat"}


def spoken(text):
    """Escape text for SSML and turn "..." into a short spoken pause."""
    return re.sub(r"\s*(\.\.\.|\u2026)\s*", '<break time="350ms"/> ', escape(text)).strip()


# Quick sounds he makes while his brain works, so he reacts at once like a person.
THINKING = [
    ("Hmm...", "friendly"),
    ("Ooh!", "excited"),
    ("Oh!", "cheerful"),
    ("Mmm...", "friendly"),
    ("Ah!", "cheerful"),
    ("Mm-hm!", "friendly"),
    ("Okay!", "cheerful"),
    ("Got it!", "friendly"),
]


def make_thinking_sounds():
    """Make the thinking sounds once at start up, so they play with no network wait."""
    folder = tempfile.mkdtemp(prefix="duckomo-thinking-")
    sounds = []
    for i, (text, style) in enumerate(THINKING):
        path = os.path.join(folder, f"t{i}.wav")
        try:
            neural_voice(text, style, path)
            cartoon(path, folder)
            sounds.append(path)
        except (urllib.error.URLError, OSError) as e:
            log("thinking sound skipped:", e)
    return sounds


def neural_voice(text, style, path):
    """Azure AI Speech neural voice with an emotion style; same key and region as speech to text."""
    region = os.getenv("SPEECH_REGION", "eastus2")
    pitch = os.getenv("TTS_PITCH", "+20%")
    rate = os.getenv("TTS_RATE", "-4%")
    if re.search("[\u0c00-\u0c7f]", text):
        # Telugu: a Telugu neural voice with the same duck pitch. It has no emotion styles.
        voice = os.getenv("TTS_VOICE_TE", "te-IN-MohanNeural")
        inner = f'<prosody pitch="{pitch}" rate="{rate}">{spoken(text)}</prosody>'
        lang = "te-IN"
    else:
        voice = os.getenv("TTS_VOICE", "en-US-GuyNeural")
        inner = (
            f'<mstts:express-as style="{style}"><prosody pitch="{pitch}" rate="{rate}">{spoken(text)}</prosody>'
            "</mstts:express-as>"
        )
        lang = "en-US"
    ssml = (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        f'xmlns:mstts="https://www.w3.org/2001/mstts" xml:lang="{lang}">'
        f'<voice name="{voice}">{inner}</voice></speak>'
    )
    req = urllib.request.Request(
        f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1",
        data=ssml.encode("utf-8"),
        method="POST",
        headers={
            "Ocp-Apim-Subscription-Key": os.environ["AZURE_OPENAI_API_KEY"],
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "riff-24khz-16bit-mono-pcm",
            "User-Agent": "duckomo-voice",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r, open(path, "wb") as f:
        f.write(r.read())


def cartoon(path, tmp):
    """SoX effect on the neural voice (NEURAL_FX) that turns it into his cartoon duck voice."""
    # pitch: his cartoon duck voice; compand + gain: evens out quiet syllables and plays as loud as possible
    # without clipping. VOICE_LOUD=0 drops the loudness part.
    fx = os.getenv("NEURAL_FX", "pitch 450").split()
    if os.getenv("VOICE_LOUD", "1") == "1":
        fx += ["compand", "0.02,0.2", "6:-70,-60,-20", "-8", "-90", "0.05", "gain", "-n", "-0.5"]
    if fx:
        shifted = os.path.join(tmp, "fx.wav")
        if subprocess.run(["sox", "-q", path, shifted] + fx, stderr=subprocess.DEVNULL).returncode == 0:
            os.replace(shifted, path)


ABBREVIATION = re.compile(r"(\b[A-Za-z]\.|\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|vs|etc|No|Inc|Ltd|Co|Mt|approx)\.)$")


def split_sentences(text):
    """Split at sentence ends, but not after "U.S.", "Dr." or "e.g." so he does not stop mid sentence."""
    pieces, out = [x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x], []
    for piece in pieces:
        if out and ABBREVIATION.search(out[-1]):
            out[-1] += " " + piece
        else:
            out.append(piece)
    return out


def speak(text, style="friendly", stream=None, box=None):
    """Say text out loud, sentence by sentence: he starts talking while the next sentence is still being made.

    A leading tag like [excited] picks the emotion; espeak is the offline fallback. With stream (sentences
    still arriving from his brain) and box (box["style"] set by the stream), he starts at the first sentence.
    """
    if stream is not None:
        sentences = stream
    else:
        LAST["said"], LAST["at"] = re.sub(r"^\s*\[[^\]]{1,20}\]\s*", "", text), time.time()
        tag = re.match(r"\s*\[([^\]]{1,20})\]\s*", text)
        if tag:
            text = text[tag.end() :]
            if tag.group(1).strip().lower() in STYLES:
                style = tag.group(1).strip().lower()
        text = re.sub(r"\s*\[[^\]]{1,20}\]\s*", " ", text).strip()  # no tag is read out
        sentences = split_sentences(text) or [text]
    with tempfile.TemporaryDirectory() as tmp:
        ready = queue.Queue()

        def make():
            for i, sentence in enumerate(sentences):
                if BARGE["interrupt"].is_set():
                    break
                sentence = re.sub(r"\s*\[[^\]]{1,20}\]\s*", " ", sentence).strip()
                if not sentence:
                    continue
                if box is not None:
                    style_now = box.get("style", style)
                    LAST["said"], LAST["at"] = " ".join(box.get("spoken", [])), time.time()
                else:
                    style_now = style
                out = os.path.join(tmp, f"s{i}.wav")
                try:
                    if os.getenv("VOICE_ENGINE", "neural") != "neural":
                        raise OSError("neural voice switched off")
                    neural_voice(sentence, style_now, out)
                    cartoon(out, tmp)
                except (urllib.error.URLError, OSError) as e:
                    if i == 0:
                        log("neural voice failed, using espeak:", e)
                    espeak_to(sentence, tmp, out)
                ready.put((out, sentence))
            ready.put(None)

        def make_safely():
            try:
                make()
            except Exception as e:  # the brain stream broke mid answer: stop after what was said
                log("voice stream stopped:", e)
                ready.put(None)

        threading.Thread(target=make_safely, daemon=True).start()
        if BARGE["on"] and AMP["proc"] is None:  # one amp hold for the whole answer, not one per sentence
            AMP["proc"] = amp_on(60)
            own_amp = True
        else:
            own_amp = False
        try:
            while True:
                item = ready.get()
                if item is None or BARGE["interrupt"].is_set():
                    break
                out, sentence = item
                play(out)
                if box is not None and not BARGE["interrupt"].is_set():
                    box.setdefault("played", []).append(sentence)
                time.sleep(float(os.getenv("SENTENCE_GAP", "0.12")))  # a breath between sentences
        finally:
            LAST["at"] = time.time()  # when he stopped talking, for the own echo check
            if own_amp:
                amp_off(AMP["proc"])
                AMP["proc"] = None


def espeak_to(text, tmp, out):
    speed = os.getenv("VOICE_SPEED", "135")
    pitch = os.getenv("VOICE_PITCH", "60")
    effect = os.getenv("VOICE_EFFECT", "pitch 250").split()
    raw, duck = os.path.join(tmp, "raw.wav"), out
    subprocess.run(
        ["espeak-ng", "-a", "200", "-s", speed, "-p", pitch, "-w", raw, text], stderr=subprocess.DEVNULL, check=False
    )
    if subprocess.run(["sox", "-q", raw, duck] + effect, stderr=subprocess.DEVNULL).returncode != 0:
        os.replace(raw, duck)


BEAK = {"on": os.getenv("BEAK", "1") == "1"}


def beak_shape(path):
    """How wide his beak opens every 40 ms of a WAV: louder syllables open it wider, pauses close it."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            return []
        rate, channels = w.getframerate(), w.getnchannels()
        samples = array.array("h", w.readframes(w.getnframes()))
    step = max(1, int(rate * 0.04)) * channels
    levels = []
    for i in range(0, len(samples), step):
        chunk = samples[i : i + step]
        levels.append(math.sqrt(sum(x * x for x in chunk) / len(chunk)) if chunk else 0.0)
    peak = max(levels) if levels else 0.0
    widest = float(os.getenv("BEAK_MAX", "0.7"))
    return [0.0 if not peak or v / peak < 0.12 else widest * (v / peak) ** 0.6 for v in levels]


def move_beak(path, done):
    """Open and close his beak in time with the sound, through robotd's robot.mouth intent.

    robotd only moves the beak while he is standing; in REST it quietly ignores this.
    """
    try:
        shape = beak_shape(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect("/run/robotd.sock")

            def mouth(open_):
                message = {"jsonrpc": "2.0", "method": "robot.mouth", "params": {"open": round(open_, 3)}}
                sock.sendall((json.dumps(message) + "\n").encode())

            # Hiwonder's player adds a short warm up before the sound; with barge in, paplay starts at once.
            lag = os.getenv("BEAK_DELAY_BARGE", "0.05") if BARGE["on"] else os.getenv("BEAK_DELAY", "0.35")
            time.sleep(float(lag))
            start = time.time()
            for i, open_ in enumerate(shape):
                if done.is_set():
                    break
                mouth(open_)
                time.sleep(max(0.0, start + (i + 1) * 0.04 - time.time()))
            for _ in range(5):  # always end with his beak closed
                mouth(0.0)
                time.sleep(0.04)
    except (FileNotFoundError, PermissionError) as e:
        log("beak off until restart:", e)
        BEAK["on"] = False  # no robotd socket or no permission: stop trying until restart
    except (OSError, ValueError, wave.Error) as e:
        log("beak skipped this sentence:", e)  # a dropped robotd link: the next sentence connects again


def play(out):
    subprocess.run(["amixer", "-q", "-c", "1", "cset", "name=Line Playback Switch", "on,on"], check=False)
    for control in ("PCM", "Line DAC"):  # codec output volume to the top, every time
        subprocess.run(["amixer", "-q", "-c", "1", "sset", control, "100%"], stderr=subprocess.DEVNULL, check=False)
    done = threading.Event()
    if BEAK["on"]:
        threading.Thread(target=move_beak, args=(out, done), daemon=True).start()
    try:
        if BARGE["on"]:
            play_through_echo_cancel(out)
            return
        for _ in range(3):
            if subprocess.run(["pasuspender", "--"] + PLAYER + [out], stderr=subprocess.DEVNULL).returncode == 0:
                return
            if subprocess.run(PLAYER + [out], stderr=subprocess.DEVNULL).returncode == 0:
                return
            time.sleep(0.7)
        log("could not play on the speaker")
    finally:
        done.set()


def play_through_echo_cancel(out):
    """Barge in: play as this user into the echo cancelling sink, so the mic can take his voice out.

    Stops at once when someone cuts in. The amp is held by the answer, or here for a single sound.
    """
    amp = amp_on(wav_seconds(out)) if AMP["proc"] is None else None
    try:
        player = subprocess.Popen(["paplay", "--device=" + EC_SINK, out], stderr=subprocess.DEVNULL)
        BARGE["playing"], BARGE["playing_since"] = True, time.time()
        while player.poll() is None:
            if BARGE["interrupt"].is_set():
                player.kill()
                break
            time.sleep(0.02)
        player.wait()
        if player.returncode not in (0, -9):
            log("could not play through echo cancelling, code", player.returncode)
    except OSError as e:
        log("could not play through echo cancelling:", e)
    finally:
        BARGE["playing"] = False
        amp_off(amp)


def new_words(heard, said):
    """Words in what the mic heard that he is not saying himself: a person mixed in with his own echo."""
    mine = set(re.findall(r"[a-z']+", said.lower()))
    return [w for w in re.findall(r"[a-z']+", heard.lower()) if len(w) > 2 and w not in mine]


def own_echo(heard, said):
    """True when what the mic heard is mostly his own words coming back, not a person."""
    words = {w for w in re.findall(r"[a-z']+", heard.lower()) if len(w) > 2}
    mine = set(re.findall(r"[a-z']+", said.lower()))
    return bool(words) and len(words & mine) / len(words) >= 0.6


# ---------------------------------------------------------------- main loop


PHONE_QUEUE = queue.Queue()
LAST = {"said": "", "at": 0.0}

PHONE_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Talk to Duckomo</title>
<style>
:root { color-scheme: dark; --teal: #0FA597; --deep: #0B7D73; }
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.4 system-ui, sans-serif; background: #0d1414; color: #e8f1f0; }
main { max-width: 520px; margin: 0 auto; padding: 18px 16px 40px; }
h1 { margin: 0 0 4px; font-size: 22px; letter-spacing: .5px; }
h1 span { color: var(--teal); }
p.hint { margin: 0 0 14px; color: #9db3b0; font-size: 14px; }
form { display: flex; gap: 8px; }
input { flex: 1; min-width: 0; padding: 14px; font-size: 17px; border-radius: 12px; border: 1px solid #2b3d3b;
  background: #142120; color: inherit; }
button { border: 0; border-radius: 12px; padding: 14px 10px; font-size: 15px; font-weight: 600; color: #fff;
  background: #1d2e2c; }
button.send { background: var(--deep); padding: 14px 18px; }
button.stop { background: #b3261e; grid-column: 1 / -1; font-size: 17px; }
.grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-top: 16px; }
.grid h2 { grid-column: 1 / -1; margin: 10px 0 0; font-size: 13px; color: #9db3b0; font-weight: 600;
  text-transform: uppercase; letter-spacing: .8px; }
#said { margin-top: 18px; padding: 14px; border-radius: 12px; background: #142120; min-height: 56px; }
#said b { color: var(--teal); }
#state { font-size: 13px; color: #9db3b0; margin-top: 6px; min-height: 18px; }
</style></head><body><main>
<h1><span>DUCKOMO</span>&trade;</h1>
<p class="hint">Type, or tap the mic on your keyboard and speak. He answers out loud from his own speaker.</p>
<form id="f"><input id="q" placeholder="Ask him anything" autocomplete="off" enterkeyhint="send">
<button class="send">Send</button></form>
<div id="state"></div>
<div class="grid">
<button class="stop" data-say="stop">STOP</button>
<h2>Body</h2>
<button data-say="stand up">Stand up</button><button data-say="sit down">Sit down</button>
<button data-say="rest">Rest</button>
<h2>Walk</h2>
<button data-say="turn left">Turn left</button><button data-say="walk forward">Forward</button>
<button data-say="turn right">Turn right</button>
<button data-say="step left">Step left</button><button data-say="go back">Back</button>
<button data-say="step right">Step right</button>
<h2>Head and tricks</h2>
<button data-say="look left">Look left</button><button data-say="look at me">Look at me</button>
<button data-say="look right">Look right</button>
<button data-say="nod">Nod</button><button data-say="shake your head">Shake</button>
<button data-say="quack">Quack</button>
<button data-say="kick left">Kick left</button><button data-say="peck">Peck</button>
<button data-say="kick right">Kick right</button>
</div>
<div id="said">He said: <b id="last">nothing yet</b></div>
</main><script>
const pin = new URLSearchParams(location.search).get("pin") || "";
const state = document.getElementById("state");
async function say(text) {
  if (!text.trim()) return;
  state.textContent = "Sending: " + text;
  try {
    const r = await fetch("/say", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text, pin: pin }) });
    state.textContent = r.ok ? "He heard: " + text : "Not accepted (" + r.status + ")";
  } catch (e) { state.textContent = "Cannot reach Duckomo on this WiFi"; }
}
document.getElementById("f").addEventListener("submit", e => {
  e.preventDefault(); const q = document.getElementById("q"); say(q.value); q.value = "";
});
document.querySelectorAll("[data-say]").forEach(b => b.addEventListener("click", () => say(b.dataset.say)));
async function poll() {
  try {
    const r = await fetch("/last?pin=" + encodeURIComponent(pin));
    if (r.ok) { const j = await r.json(); if (j.said) document.getElementById("last").textContent = j.said; }
  } catch (e) {}
  setTimeout(poll, 1500);
}
poll();
</script></body></html>
"""


class PhoneHandler(http.server.BaseHTTPRequestHandler):
    """The phone page: type or dictate a question, or tap a move; the main loop answers out loud."""

    def log_message(self, fmt, *args):
        pass  # keep the journal for what he hears and says

    def pin_ok(self, given):
        return hmac.compare_digest(str(given or ""), os.getenv("PHONE_PIN", ""))

    def reply(self, code, body, kind="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        given = urllib.parse.parse_qs(query).get("pin", [""])[0]
        if not self.pin_ok(given):
            self.reply(403, "Add ?pin=YOUR_PIN to the address.", "text/plain; charset=utf-8")
        elif path == "/":
            self.reply(200, PHONE_PAGE, "text/html; charset=utf-8")
        elif path == "/last":
            self.reply(200, json.dumps({"said": LAST["said"], "at": LAST["at"]}))
        else:
            self.reply(404, "{}")

    def do_POST(self):
        if self.path != "/say":
            self.reply(404, "{}")
            return
        try:
            size = min(int(self.headers.get("Content-Length", "0")), 4096)
            body = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            self.reply(400, "{}")
            return
        if not self.pin_ok(body.get("pin")):
            self.reply(403, "{}")
            return
        text = re.sub(r"\s+", " ", str(body.get("text", ""))).strip()[:300]
        if not text:
            self.reply(400, "{}")
            return
        if re.fullmatch(r"(?i)(stop|freeze|halt)[.!]?", text):
            try:  # stop goes straight to his body, even in the middle of a walk
                robot_call("robot.stop")
            except RobotError as e:
                log("phone stop failed:", e)
            log("phone: stop (sent at once)")
        PHONE_QUEUE.put(text)
        self.reply(200, '{"ok": true}')


def start_phone_page():
    """Serve the phone page on the home WiFi when PHONE_PIN is set (4 or more characters)."""
    if len(os.getenv("PHONE_PIN", "")) < 4:
        return False
    port = int(os.getenv("PHONE_PORT", "8090"))
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), PhoneHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"phone page on port {port}: http://<his WiFi address>:{port}/?pin=...")
    return True


def start_barge_watch(ears):
    """While he talks, listen for someone cutting in; returns what finish_barge_watch needs."""
    BARGE["interrupt"].clear()
    BARGE["pcm"] = None
    if not BARGE["on"]:
        return None
    done, result = threading.Event(), {}

    def maybe(level, start, floor):
        log(f"barge in: loud sound while he talks (level {level:.0f}, needs {start:.0f}, room {floor:.0f}), checking")

    grace = float(os.getenv("BARGE_GRACE", "0.6"))
    check_frames = int(os.getenv("BARGE_CHECK_MS", "1000")) // FRAME_MS

    def armed():  # only while a sentence plays, after its first moments (amp click, echo canceller settling)
        return BARGE["playing"] and time.time() - BARGE["playing_since"] > grace

    def person(voiced):
        """After about a second of loud sound: is it words that are not his own? Then he stops."""
        if len(voiced) < check_frames:
            return False
        heard = transcribe(b"".join(voiced))
        if not heard or len(new_words(heard, LAST["said"])) < int(os.getenv("BARGE_NEW_WORDS", "2")):
            log("barge in: only his own voice" + (f" ({heard!r})" if heard else "") + ", he keeps talking")
            return True  # end this listen; the watcher starts a new one
        log("barge in: someone talked over him:", repr(heard), "| he stops")
        result["heard"] = heard
        BARGE["interrupt"].set()
        return True

    def watch():
        try:
            while not done.is_set() and not BARGE["interrupt"].is_set():
                pcm = ears.phrase(
                    until=done.is_set,
                    on_start=maybe,
                    factor=float(os.getenv("BARGE_FACTOR", "1.5")),
                    least=float(os.getenv("BARGE_MIN", "60")),
                    frames=max(2, int(os.getenv("BARGE_MS", "300")) // FRAME_MS),
                    armed=armed,
                    on_voiced=person,
                )
                if BARGE["interrupt"].is_set():
                    # keep listening to the end of what they say, so the whole question is heard
                    rest = ears.phrase(timeout=float(os.getenv("BARGE_REST_SECONDS", "2")))
                    result["pcm"] = pcm + (rest or b"")
        except Exception as e:  # a mic hiccup must never stop his answer
            log("barge watch stopped:", e)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    return done, thread, result


def finish_barge_watch(done, thread, result):
    """He finished or was cut off: wait for the person's words and keep them for the main loop."""
    done.set()
    thread.join(timeout=float(os.getenv("QUESTION_SECONDS", "30")) + 5)
    if BARGE["interrupt"].is_set() and result.get("pcm"):
        BARGE["pcm"] = result["pcm"]


def answer_out_loud(question, history, thinking, last_sound, t_stt, ears=None):
    """Ask his brain and speak the answer. Returns the thinking sound used.

    With STREAM_ANSWERS on (default) he says a quick "Mm-hm" or "Hmm..." at once and starts speaking the
    first sentence while his brain is still writing the rest; off, he waits for the whole answer.
    """
    history.append({"role": "user", "content": question})
    DIARY.write("heard", question)
    t1 = time.time()
    extra = 20 if is_long(question) else 0
    if os.getenv("STREAM_ANSWERS", "1") == "1":
        pieces = queue.Queue()

        def pump():
            try:
                for piece in think_stream(history):
                    pieces.put(piece)
            except Exception as e:  # handed to the speaker below, which falls back
                pieces.put(e)
            pieces.put(None)

        threading.Thread(target=pump, daemon=True).start()
        last_sound = acknowledge(thinking, last_sound)
        box = {"style": "friendly", "spoken": [], "more": False, "first": None, "played": []}
        watcher = start_barge_watch(ears) if ears is not None else None

        def from_queue():
            while True:
                piece = pieces.get()
                if piece is None:
                    return
                if isinstance(piece, Exception):
                    raise piece
                if box["first"] is None and piece.strip():
                    box["first"] = time.time() - t1
                yield piece

        t2 = time.time()
        try:
            speak(None, stream=speakable(from_queue(), box, extra), box=box)
        except Exception as e:
            log("streaming failed:", e)
        if box["more"] and not BARGE["interrupt"].is_set():
            speak("Want to hear more?", box.get("style", "friendly"))
            box["spoken"].append("Want to hear more?")
        if watcher is not None:
            finish_barge_watch(*watcher)
        if BARGE["interrupt"].is_set():
            said = " ".join(box["played"])
            answer = (said + " ...").strip() if said else "..."
            history.append({"role": "assistant", "content": answer + " (I was cut off here)"})
            DIARY.write("said", answer)
            log("answer (cut off):", answer)
            BARGE["interrupt"].clear()
            return last_sound
        if not box["spoken"]:  # nothing came through: answer the old way
            log("no streamed answer, asking again without streaming")
            answer = trim(think(history) or "[friendly] Hmm, I got a bit tangled up. Can you ask me again?", extra)
            speak(answer)
            box["spoken"] = [re.sub(r"^\s*\[[^\]]{1,20}\]\s*", "", answer)]
        answer = " ".join(box["spoken"])
        history.append({"role": "assistant", "content": answer})
        DIARY.write("said", answer)
        log("answer:", answer)
        first = f"{box['first']:.1f}s" if box["first"] is not None else "n/a"
        log(f"timing: ears to text {t_stt:.1f}s, first words {first}, whole answer {time.time() - t2:.1f}s")
        return last_sound
    reply = {}
    brain = threading.Thread(target=think_into, args=(history, reply), daemon=True)
    brain.start()
    last_sound = acknowledge(thinking, last_sound)
    brain.join()
    if "error" in reply:
        raise reply["error"]
    fallback = "[friendly] Hmm, I got a bit tangled up. Can you ask me again?"
    answer = trim(reply["answer"] or fallback, extra=extra)
    t_brain = time.time() - t1
    history.append({"role": "assistant", "content": answer})
    DIARY.write("said", re.sub(r"^\s*\[[^\]]{1,20}\]\s*", "", answer))
    log("answer:", answer)
    t2 = time.time()
    speak(answer)
    log(f"timing: ears to text {t_stt:.1f}s, brain {t_brain:.1f}s, voice {time.time() - t2:.1f}s")
    return last_sound


def acknowledge(thinking, last_sound):
    """A quick "Mm-hm", "Okay!" or "Hmm..." the moment someone stops talking, never the same twice in a row."""
    if thinking and random.random() < float(os.getenv("THINKING_CHANCE", "0.85")):
        choices = [t for t in thinking if t != last_sound] or thinking
        last_sound = random.choice(choices)
        play(last_sound)
    return last_sound


def main():
    # His system clock zone is locked to another country, so use his home zone for logs and "what time is it".
    os.environ["TZ"] = os.getenv("DUCK_TIMEZONE", "America/Chicago")
    time.tzset()
    for name in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY"):
        if not os.getenv(name):
            sys.exit(f"missing {name} in the environment")
    setup_barge_in()
    learn_noise()  # before he listens or talks, while the room holds only his own fan
    ears, history, answered_at = Ears(), [], 0.0
    follow_up = float(os.getenv("FOLLOW_UP_SECONDS", "45"))
    in_chat = False
    log("listening for 'Duckomo'")
    thinking = make_thinking_sounds() if os.getenv("THINKING_SOUNDS", "1") == "1" else []
    last_sound = None
    phone = start_phone_page()
    speak("[cheerful] Quack! I am awake and listening.")
    while True:
        try:
            cut_in, BARGE["pcm"] = BARGE["pcm"], None
            if cut_in:  # someone talked over his answer: that is the next thing said to him
                pcm, answered_at = cut_in, time.time()
            else:
                pcm = ears.phrase(timeout=1.0) if phone else ears.phrase()
            if pcm is None:  # nobody spoke: anything from the phone page?
                try:
                    question = PHONE_QUEUE.get_nowait()
                except queue.Empty:
                    continue
                log("phone:", question)
                ears.pause()
                t_stt = 0.0
                question = split_wake(question) or question
                if body_command(question):
                    answered_at = time.time()
                    continue
                if diary_command(question, history):
                    answered_at = time.time()
                    continue
                last_sound = answer_out_loud(question, history, thinking, last_sound, t_stt, ears)
                answered_at = time.time()
                continue
            t0 = time.time()
            heard = transcribe(pcm)
            t_stt = time.time() - t0
            if os.getenv("VOICE_DEBUG", "1") == "1":
                with open("/tmp/duckomo_last.wav", "wb") as f:
                    f.write(to_wav(pcm))
                log(f"clip {len(pcm) / (RATE * 2):.1f}s:", repr(heard))
            if not heard:
                ears.empty += 1
                ears.empty_at = time.time()
                continue
            ears.empty = 0
            if BARGE["on"] and time.time() - LAST["at"] < 5 and own_echo(heard, LAST["said"]):
                log("heard:", heard, "| his own voice, ignored")
                continue
            question = split_wake(heard)
            if in_chat and time.time() - answered_at >= follow_up:
                log("conversation ended (quiet), say his name to start again")
                in_chat = False
            # Anything said within FOLLOW_UP_SECONDS after his last answer is a follow up, no wake word needed.
            spoke_at = time.time() - t_stt - len(pcm) / (RATE * 2)
            if question is None and spoke_at - answered_at < follow_up:
                if is_dismiss(heard):
                    log("heard:", heard, "| conversation ended")
                    answered_at, in_chat = 0.0, False
                    ears.pause()
                    speak(random.choice(GOODBYES))
                    continue
                if len(re.findall(r"\w+", heard)) > 1 or re.sub(r"[^a-z]", "", heard.lower()) in SHORT_REPLIES:
                    question = heard
            log("heard:", heard, "| wake" if question is not None else "")
            if question is None:
                continue
            ears.pause()  # never listen to himself
            if not question:
                speak("Yes?")
                ears.start()
                pcm = ears.phrase(timeout=10)
                question = transcribe(pcm) if pcm else ""
                after = split_wake(question) if question else None
                if after:  # "Neema, stand up" again after "Yes?": drop the name
                    question = after
                ears.pause()
                if not question:
                    continue
                log("question:", question)
            question = hear_the_rest(ears, question)
            if is_long(question):
                log("long question, he will sum it up first")
            if body_command(question):
                answered_at = time.time()
                continue
            if diary_command(question, history):
                answered_at = time.time()
                continue
            last_sound = answer_out_loud(question, history, thinking, last_sound, t_stt, ears)
            answered_at = time.time()
            if not in_chat:
                log(f"conversation mode: no wake word needed for {follow_up:.0f}s after each answer")
                in_chat = True
        except urllib.error.HTTPError as e:
            log("azure error", e.code, e.read()[:300].decode("utf-8", "replace"))
            time.sleep(3)
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            log("error:", e)
            time.sleep(3)
        finally:
            ears.start()


if __name__ == "__main__":
    main()

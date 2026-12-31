# Duckomo™ voice

Talk to Duckomo™ out loud and he answers from his own speaker.

```
your voice -> Whisper (offline, on the laptop) -> brain (Microsoft Foundry) -> espeak-ng on the robot -> his speaker
```

* **Ears:** [faster-whisper](https://github.com/SYSTRAN/faster-whisper) runs on the laptop, so your audio never leaves it.
* **Brain:** a model deployed in Microsoft Foundry (Azure OpenAI), called with the `openai` SDK. Anthropic is an optional alternative.
* **Voice:** [espeak-ng](https://github.com/espeak-ng/espeak-ng) on the robot, shifted up with [SoX](https://sourceforge.net/projects/sox/) into an original cartoon duck voice (`VOICE_EFFECT`). It is formant synthesis, not a recording of any real person, and it is not modelled on any existing duck character.

## Setup

**On the robot (once)**

```bash
sudo apt install -y espeak-ng sox
```

His speaker amplifier is switched on by a GPIO pin, and only Hiwonder's player
(`~/wonderduck/scripts/audio-output.py`) holds it on while sound plays. Plain `aplay` is silent.
The player needs root, so allow just that one program without a password:

```bash
echo 'wonderduck ALL=(root) NOPASSWD: /usr/bin/python3 /home/wonderduck/wonderduck/scripts/audio-output.py *' | sudo tee /etc/sudoers.d/duckomo-voice
sudo chmod 440 /etc/sudoers.d/duckomo-voice
sudo visudo -c
```

Anyone who can log in as `wonderduck` could edit that player to gain root, so keep the robot on your home network only.

**On the laptop (Windows PowerShell, once)**

```powershell
ssh-keygen -t ed25519
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh wonderduck@192.168.4.30 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
ssh -o BatchMode=yes wonderduck@192.168.4.30 "echo ok"

cd voice
copy .env.example .env      # fill in your Foundry endpoint and key; never commit .env
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## Run

```powershell
.venv\Scripts\python duckomo_voice.py --type   # type your questions
.venv\Scripts\python duckomo_voice.py          # press Enter, speak, press Enter
.venv\Scripts\python duckomo_voice.py --say "Hi, I am Duckomo"   # speaker test
```

## Talk without the laptop (on the robot)

`voice/robot/` lets Duckomo™ listen with his own onboard microphone and answer with no laptop at all.
It runs on the robot's Python 3.8 with the standard library only, as a systemd service that starts at boot.

```
his onboard mic -> voice detector -> Azure AI Speech (speech to text) -> wake word "Duckomo"
-> brain (Microsoft Foundry) -> Azure AI Speech neural voice with emotion -> his speaker
```

* **Mic:** on the standard `snd_soc_tlv320aic3x` driver his mic is the `Mic2R` input of the codec. The service
  switches the unused `Line1` inputs off, routes `Mic2R` into both capture channels and sets the mic gain to 75%.
  SoX filters out the motor hum (`HUM_FILTER`), so normal speech works from about a metre away.
* **Wake word:** say "Duckomo" (or "Hey Duckomo"), or his other name "Neema" ("Hey Neema"). Speech to text uses a phrase list for the name, and close
  spellings like "Doctor Mo", "Dacomo" or "Duck como" also count; "Hey Duck", "Hello Duckomo", "Good morning, Duckomo", "Wake up, Duckomo" and
  "Quack quack" (alone or before his name) work too. Near misses
  are logged as `almost woke`. Conversation mode: for 45 seconds after each answer (`FOLLOW_UP_SECONDS`) you can keep talking with no wake word,
  like a normal chat; "bye", "thanks", "that's all" or "not now" end it with a short goodbye, and a quiet spell ends it too.
* **Feelings:** the brain starts each answer with a tag such as `[excited]`, `[hopeful]` or `[sad]`, and the neural
  voice speaks it in that style, shifted up with SoX into an original cartoon duck voice (`NEURAL_FX`).
  He starts talking after the first sentence is ready.
* **Talks like a person:** while his brain works he usually says a short "Hmm...", "Ooh!" or "Ah!", never the same one twice in a row (made once at start up,
  `THINKING_SOUNDS=0` turns it off). About half his answers use one natural filler such as "Well," or "Oh wow!",
  and "..." becomes a short spoken pause.
* **Web answers:** for current things (weather, news, sports, facts he is unsure of) his brain can use the Azure
  OpenAI `web_search` tool, then answers in his own words without reading links aloud. Questions about anything that changes (who is president,
  news, scores, prices, "current" or "today") always search first, so he never answers them from old memory. Set his home with
  `DUCK_CITY`, `DUCK_REGION` and `DUCK_TIMEZONE` in `/opt/duckomo/voice/.env` for local answers.
  Searches are billed per Bing request (Grounding with Bing pricing), and search queries can leave the Azure
  compliance boundary, so don't ask him to look up anything private. `WEB_SEARCH=0` turns it off; if the tool
  is blocked on the subscription he answers without it and logs why.
* **Telugu:** every clip is transcribed in English and Telugu at the same time (`SPEECH_LOCALES`) and the more
  confident result wins (Telugu only when it comes out in Telugu script). He wakes on "Duckomo" in either, answers in the
  language of the question, and speaks Telugu with a Telugu neural voice (`TTS_VOICE_TE`) with his duck pitch.
  The Telugu voice has no emotion styles. `SPEECH_LOCALES=en-US` goes back to English only.
* **Beak:** while he speaks, his beak opens and closes with the loudness of his voice through robotd's
  `robot.mouth` intent on `/run/robotd.sock` (`BEAK`, `BEAK_MAX`, `BEAK_DELAY`). robotd only moves it while he is
  standing; in REST it is ignored. If the link to robotd drops, that sentence is skipped and the next one
  connects again; only a missing socket or no permission turns the beak off until a restart.
* **Lets you finish:** a question ends after a 1.5 second pause (`END_SILENCE_MS`) and can run up to 30 seconds
  (`QUESTION_SECONDS`). If it ends mid thought, on a word like "and", "um" or "because", he waits up to
  5 more seconds (`MORE_SECONDS`) and joins what you say next. A question of 25 words or more
  (`REPHRASE_WORDS`) gets summed up in one sentence ("So you want to know ...") before he answers.
* **Diary:** he remembers between restarts. Every question said to him and every answer he gives is written as
  one JSON line (time, heard or said, text, language) to `~/.duckomo/diary.jsonl` on his body (`DIARY_PATH`;
  `DIARY=0` turns it off). Text only, never audio, and nothing he was not asked. Before each answer his brain
  reads the newest 30 lines (`DIARY_RECENT`) plus up to 8 older lines that share words with the question
  (`DIARY_MATCHES`). He cannot tell voices apart, so he knows who said something only if they said their name.
  Say "Duckomo, forget that" to remove the last question and answer, "Duckomo, private mode" to pause the
  diary and "Duckomo, diary on" to start it again. Read it with `tail ~/.duckomo/diary.jsonl`.
* **Voice commands:** short spoken commands move him through robotd on `/run/robotd.sock` (`VOICE_COMMANDS=0`
  turns them off): "sit down", "stand up", "rest", "stop", "look left / right / up / down / at me", "nod",
  "shake your head", "quack", "kick" (left or right) and "peck". Walking: "walk forward", "go back",
  "turn left / right", "turn around", "step left / right" and "come here" send slow `robot.move` velocities for
  2 to 4 seconds and then `robot.stop` (`WALK_SCALE` scales the speeds, `WALK_MAX_SECONDS` caps the time, default 5). They are answered without the brain, so they are
  quick. Most need him standing with his walking policy on ("stand up" first). Walking by voice comes later.
* **Fan noise reduction:** at start up, before he greets you, he records 3 seconds of the room (his head fan and
  hum) and every clip after that goes through `sox noisered` with that profile (`NOISE_REDUCE=0` turns it off,
  `NOISE_AMOUNT` 0.2 sets how hard, higher removes more but can blur words). Keep the room quiet for the first
  seconds after a restart.
* **Talks like a person in a chat:** the moment you stop talking he says a quick "Mm-hm!", "Okay!", "Got it!" or "Hmm..."
  (`THINKING_CHANCE`, default 0.85), then starts speaking the first sentence of his answer while his brain is still
  writing the rest (`STREAM_ANSWERS=1`, the default). The log line `timing:` shows how long the first words took.
  If streaming fails he falls back to waiting for the whole answer. Interrupting him mid answer comes later, once the
  replacement head fan is in and echo cancelling can tell his own voice from yours.
* **Cut in while he talks (barge in, experimental):** add `BARGE_IN=1` to the .env and restart. His mic and speaker
  then go through PulseAudio echo cancelling, which takes most of his own voice out of what the mic hears, so when you
  start talking he stops mid sentence and answers what you said. Speak at a normal volume close to him. He only listens for a cut in while a
  sentence is playing, after its first 0.6 s, and you must talk for 0.3 s. The log shows the level at each cut in;
  if he stops for no reason, raise `BARGE_MIN` (default 250), and if he does not notice you, lower it. Remove the line to go back.
* **Phone page:** set `PHONE_PIN` (4 or more characters) in the .env and he serves a page on your home WiFi at
  `http://<his WiFi address>:8090/?pin=<PHONE_PIN>` (`PHONE_PORT` changes the port). Type a question, or tap the mic
  on the phone keyboard and speak, and he answers out loud from his own speaker. Buttons send the voice commands
  (stand, sit, walk, turn, look, nod, kick). STOP goes to his body at once, even mid walk. Anyone on the same WiFi
  who knows the PIN can use it, so pick one that is not easy to guess. It is off when `PHONE_PIN` is not set.
* **Answers from his own body:** questions about his battery, temperature, motors or posture ("How is your
  battery?", "Are you hot?", "How are your legs?") read one live telemetry frame from `robotctl monitor --json`
  and give his brain the numbers: lowest servo voltage as battery (with a rough percentage between
  `BATTERY_EMPTY_V` 7.0 and `BATTERY_FULL_V` 8.4), hottest and average motor temperature with the joint name,
  posture, fallen and resting flags, and the control loop rate. These questions never trigger a web search.
* **Fallback:** if the neural voice is unreachable he answers with the espeak-ng voice instead.

Install (laptop PowerShell, from the repo root):

```powershell
scp voice\robot\duckomo_listen.py voice\robot\duckomo-voice.service wonderduck@192.168.4.30:/tmp/
scp voice\.env wonderduck@192.168.4.30:/tmp/duckomo-voice.env
```

Then on the robot:

```bash
sudo mkdir -p /opt/duckomo/voice
sudo mv /tmp/duckomo_listen.py /opt/duckomo/voice/
sudo install -m 600 -o wonderduck /tmp/duckomo-voice.env /opt/duckomo/voice/.env && rm /tmp/duckomo-voice.env
sudo mv /tmp/duckomo-voice.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now duckomo-voice
journalctl -u duckomo-voice -f
```

The log shows each clip, what was heard, the answer and how long each step took. Stop him listening with
`sudo systemctl disable --now duckomo-voice`.

## Troubleshooting

| What you see | What it means |
| --- | --- |
| `[brain] error: Connection error` | `AZURE_OPENAI_ENDPOINT` in `.env` is wrong or still the placeholder. |
| `ssh: connect to host ... timed out` | The robot is off, or not on the same Wi‑Fi. |
| `Device or resource busy` | PulseAudio held the speaker for a moment. The script steps it aside and retries. |
| No sound and no error | Check the sudoers rule above, and that `ROBOT_AUDIO=plughw:aic3104`. |
| He never wakes, and `heard:` lines show noise | Check the mic routing: `amixer -c 1 sget 'Right PGA Mixer Mic2R'` should be on. |
| A follow up is ignored | It came more than `FOLLOW_UP_SECONDS` after his answer. Say "Duckomo" again. |
| Studio shows "Voltage detection or protection recovery" | His battery is low. Shut him down and charge him. |

## Licenses

espeak-ng is GPL v3 and SoX is GPL v2 or later. The script runs them as separate programs and does not include their code,
and the GPL does not cover the audio they produce.
faster-whisper is MIT, the `openai` SDK is Apache 2.0 and the `anthropic` SDK is MIT.
The neural voice is Azure AI Speech text to speech; follow Microsoft's transparency guidance and keep it clear the voice is synthetic.

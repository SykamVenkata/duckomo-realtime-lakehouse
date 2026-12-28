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

## Troubleshooting

| What you see | What it means |
| --- | --- |
| `[brain] error: Connection error` | `AZURE_OPENAI_ENDPOINT` in `.env` is wrong or still the placeholder. |
| `ssh: connect to host ... timed out` | The robot is off, or not on the same Wi‑Fi. |
| `Device or resource busy` | PulseAudio held the speaker for a moment. The script steps it aside and retries. |
| No sound and no error | Check the sudoers rule above, and that `ROBOT_AUDIO=plughw:aic3104`. |
| Studio shows "Voltage detection or protection recovery" | His battery is low. Shut him down and charge him. |

## Licenses

espeak-ng is GPL v3 and SoX is GPL v2 or later. The script runs them as separate programs and does not include their code,
and the GPL does not cover the audio they produce.
faster-whisper is MIT, the `openai` SDK is Apache 2.0 and the `anthropic` SDK is MIT.

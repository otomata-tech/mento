# mento

mento records your meetings (your microphone and the computer's sound, on two tracks, with
no bot joining the call) and transcribes them, live and again afterwards if needed. It stops
at the transcript: the minutes are written by the AI agent that knows the project, such as
Claude Code with the plugin shipped in this repo. Linux, macOS and Windows.

It is meant for people who spend much of their week in meetings and already work on their
projects with an AI agent: consultants, founders, project leads.

<!-- screenshot -->

## Why

- **Capture everything, every time.** The mic and the system audio are recorded on the
  computer, so the meeting app does not matter and nobody has to admit a bot. In a room, a
  phone on the table records through [mento.cc](https://mento.cc).
- **The audio is the source.** The live transcript is there to follow the meeting and work
  from it; when who said what matters, the whole audio is transcribed again afterwards with
  a heavier model (`mento refine`).
- **Know who speaks.** The mic track is you; diarization tells the other voices apart; the
  names of the participants go on the remote side.
- **Start with the context.** The project's vocabulary and the participants are given at
  start (`MENTO.md`, `--prompt`, `--with`), so the transcription knows its names and
  acronyms.
- **No AI summary without context.** A summary written without the project's history misses
  what matters. mento stops at the transcript; the project's agent writes the minutes where
  the project lives. The chain: audio → transcript → minutes → synthesis.

## Install

### Windows and macOS: installers

Download the installer from the [Releases](https://github.com/otomata-tech/mento/releases)
page. It bundles Python, ffmpeg and the local transcription engine; the Whisper model is
downloaded on first use.

- **Windows** (x64): `Mento-<version>-windows-x64-setup.exe`. It is not signed: SmartScreen
  warns about an unknown publisher, click *More info*, then *Run anyway*. The installer needs
  no admin rights. It puts `mento` and `mento-tray` in `%LOCALAPPDATA%\Programs\Mento`, adds
  that folder to your `PATH`, creates the Start Menu entry and starts the panel icon at login.
- **macOS** (Apple Silicon): `Mento-<version>-macos-arm64.dmg`, drag `Mento.app` to
  Applications. It is not notarized (ad hoc signature only): the first time, right-click the
  app, *Open*, then *Open* again, or *System Settings → Privacy & Security → Open Anyway*;
  from a terminal, `xattr -dr com.apple.quarantine /Applications/Mento.app`. macOS asks for
  the microphone on the first recording. The app is the menu bar icon; the command is inside
  it: `sudo ln -s /Applications/Mento.app/Contents/MacOS/mento /usr/local/bin/mento`, then
  `mento install` to start the icon at login.

### Linux, and developers: uv

```bash
uv tool install git+https://github.com/otomata-tech/mento
mento install   # panel icon at login, app menu entry, Claude Code plugin
mento login     # optional: your mento.cc account, and the settings it keeps
mento setup     # speaker name, tokens, transcription engine
```

This works on macOS (Intel included) and Windows too. ffmpeg comes with the package.

### Per platform

Recording is used daily on Linux; on macOS and Windows the CI builds and tests the apps and
runs a transcription, but capture has not been tried on real hardware yet.

- **Linux**: PulseAudio or PipeWire. The panel icon uses AppIndicator from the system
  Python (`gir1.2-ayatanaappindicator3-0.1`, built in on Ubuntu).
- **Windows**: the system audio is captured natively (WASAPI loopback).
- **macOS** 14.2 and later: Mento.app captures the system audio natively (Core Audio taps),
  with nothing else to install. macOS asks for the permission at the first recording. When no
  system audio comes through, mento keeps recording the mic and says so: allow Mento in
  *System Settings → Privacy & Security → Screen & System Audio Recording*. `mento` installed
  with `uv` uses the capture program of Mento.app, which has to be in Applications. Before
  14.2, or on Intel, install [BlackHole](https://github.com/ExistentialAudio/BlackHole) or
  Background Music, otherwise only the mic is recorded; when one of them is installed, mento
  uses it. Monochrome menu bar icons are not there yet.

## Usage

```bash
mento start --with "Camille Roux" --prompt "Acme, DSN"   # mic left, system audio right
mento pause / resume
mento stop      # the live transcript becomes transcript.txt
mento refine last --speakers 3   # full transcription, voices told apart
mento search "budget" -C 2
```

Or from the panel icon (`mento tray`): start, pause, stop, refine, recent recordings.

## Claude Code plugin

The repo is a Claude Code plugin (and its own marketplace) shipping the `mento` skill: a
session starts the meeting with the project's vocabulary and participants, follows the live
transcript, refines it when who said what matters, names the speakers, then writes the
minutes where the project lives. `mento install` enables it in every Claude Code config dir;
by hand:

```
/plugin marketplace add otomata-tech/mento
/plugin install mento@mento
```

## Transcription engines

Three engines, chosen with `--engine`, `mento engine <name>`, the panel icon's
*Transcription* menu, or `TRANSCRIBE_ENGINE`:

- **local** (nothing leaves the machine, ships with mento): Whisper in mento's own
  process — [mlx-whisper](https://pypi.org/project/mlx-whisper/) on the GPU of an Apple
  Silicon Mac, [faster-whisper](https://pypi.org/project/faster-whisper/) on the CPU
  (int8) elsewhere. Model `LOCAL_MODEL`, `large-v3-turbo` by default (~1.6 GB, downloaded
  from Hugging Face on first use). No diarization: the mic track gives `LOCAL_SPEAKER`,
  the rest is the remote side (`UNKNOWN` when no remote side played).
- **WhisperX** (local, diarized): install it apart, it brings PyTorch and pins its own
  Python — `uv tool install whisperx --python 3.12`. Diarization needs a HuggingFace
  token (`HF_TOKEN`) and the conditions of `pyannote/speaker-diarization-community-1`
  accepted. Fast with an NVIDIA GPU; `WHISPER_DEVICE=cpu` otherwise (slow).
- **Voxtral** (Mistral API, `MISTRAL_API_KEY`, diarized): no GPU needed; the audio is
  sent to Mistral.

Without `TRANSCRIBE_ENGINE`, mento uses WhisperX when it is installed and an NVIDIA GPU
is there (`nvidia-smi`), else `local`. An engine asked for and unavailable is an error,
never silently replaced.

## mento.cc

[mento.cc](https://mento.cc) is an optional online service: store and share recordings
(`mento push`), record from a phone, and give agents access through its MCP server. The CLI
works without it.

### MCP

The mento.cc MCP server is a custom connector on claude.ai (Settings → Connectors → Add custom
connector, URL `https://mento.cc/mcp`, authenticated via your mento.cc account, no client ID
needed). Claude Code receives it automatically from claude.ai. Without claude.ai, add it to
Claude Code manually: `claude mcp add --transport http mento https://mento.cc/mcp`

## Transcripts

On dual-track recordings, the local speaker (`LOCAL_SPEAKER`) is pinned from the mic
track; diarization only tells the remote speakers apart. Remote voices that are not told
apart are labelled `Interlocuteurs` (older transcripts say `OTHERS`) — or carry the name of
the meeting's only remote participant (see *Participants*).

**Loops**: Whisper sometimes repeats a phrase over and over. The same phrase at least three
times in a row, over at least eight words, is cut to its first occurrence, within a segment
or over consecutive segments of a speaker — live and in the final transcript, whatever the
engine (`oui, oui, oui` stays). Whisper's own guards are on (`compression_ratio_threshold`,
`log_prob_threshold`, `no_speech_threshold`), the text of a 30 s window is not carried
into the next one (`condition_on_previous_text` off), and faster-whisper never decodes the
same 10 tokens twice in a window (`no_repeat_ngram_size`; mlx-whisper has no such option).

**Started from a Claude session**: with the panel icon running and the computer connected
(`mento login`), a session that has the mento.cc connector can ask this computer to record
(`remote_start`). The icon looks for requests every 20 seconds, starts the recording with the
title, participants and context given, and always shows a notification.

**Live transcript**, with every recording (`LIVE=1`, the default; `mento start --no-live`
to skip it), and the recording's transcript once it stops: a process follows the tracks
and transcribes a piece every ~3-6 s, cut at a pause; `live.txt` grows in the recording folder (`mento live -f` follows it). Same engines:
`local` keeps its model loaded for the whole meeting and transcribes a piece every
~10-20 s; `whisperx` keeps a faster-whisper model (`LIVE_MODEL`, large-v3-turbo) loaded
on the GPU (the one shipped with the WhisperX tool), a piece every ~3-6 s; both give the
model the end of the text already transcribed, unless that piece looped, and nothing leaves
the machine. `voxtral`
sends pieces of ~10-20 s to Mistral. The context is read again before each piece (see below). With `LIVE_PUSH=1`, the
lines also go to the recording's page on [mento.cc](https://mento.cc), where the context can
be changed too, and the participants. Live lines tell `LOCAL_SPEAKER` from the remote side
only (its participant's name, or `Interlocuteurs`).

**At `stop`**, the live transcription goes on with what it had not transcribed yet (read
back from `audio.mp3`), then `live.txt` is written as `transcript.txt` — the same
`[mm:ss] SPEAKER: text` lines, the remote side named after the participants known at the
end — and `meta.json` says so (`transcription.source`: `live`, with its engine, model and
participants). `mento stop` waits for it, 10 minutes at most, and says so when the live
transcript failed or is not done. With `AUTO_PUSH=1`, the finished meeting
is sent to mento.cc right away, transcript and audio (as `mento push`): it is complete online with
no other step. `mento login` asks it, for each computer; the panel icon (*Finished meetings*) or
`mento auto-push on|off` changes it. Off, a meeting stays here until `mento push`. `LIVE_PUSH` only
concerns the lines sent during the meeting. Without an answer nothing goes by itself, except on a
computer connected before mento asked: there it goes on as `LIVE_PUSH` until answered. A failed send is reported, and the panel
icon sends the meeting again every 5 minutes, outside recordings, until it is there; `mento status`
shows what waits, `mento push --pending` sends it at once.
A meeting deleted from mento.cc does not go back by itself, only with `mento push`.

A renamed folder stays the same meeting on mento.cc: `meta.json` keeps its id there.

The live transcript is only as good as the context it gets while it runs: give the
mission's vocabulary and participants at start (`--prompt`, `--with`, a local `MENTO.md`).

**Refine**: `mento refine` (or `mento transcribe`, or *Refine transcript* in the panel
icon, on the last recording) transcribes the whole audio again, with diarization
(WhisperX, Voxtral), and replaces the live transcript (`transcription.source`: `audio`);
sent to mento.cc too with `AUTO_PUSH`. Worth it when who said what matters.

**Meetings recorded in the browser**: a meeting recorded on
[me.mento.cc/enregistrer](https://me.mento.cc/enregistrer) (a phone on the table) with
*Sur mon poste* waits on mento.cc for this computer. `mento pull` takes them one at a time:
claimed for this computer (renewed while it works, given back if interrupted; a computer
switched off lets the claim expire, the recording waits again), the mp3 assembled by the
server downloaded into a library folder named after it (`meta.json`: `source: "web"`,
`mento_id`, title, the participants typed on the page; the context typed there becomes the
injected context), transcribed by the configured engine, and the transcript sent back to its
page. A failure shows on the page, which can hand the recording to Mistral. The panel icon
runs it every 5 minutes while idle (`mento pull --auto`: nothing without `MENTO_API_TOKEN`,
nothing during a recording, a notification only when something was transcribed or failed).

## Dictation

`mento dictate --type` writes what you say into the active field of the desktop: a browser, an
editor, a chat, a terminal. Bind it to a keyboard shortcut. The first press starts; the text is
typed and corrected while you speak; the second press stops and types the final text. The audio
is transcribed on this computer and never leaves it. The words of the global `MENTO.md` are
known. Enter is never pressed: you read it again, then send.

Linux only for now. It needs [ydotool](https://github.com/ReimuNotMoe/ydotool) **1.0 or later**
(older packages have no such service), which presses keys through `/dev/uinput`, and libxkbcommon:

```bash
sudo apt install ydotool libxkbcommon0     # Debian, Ubuntu
# let the person logged in at this computer create a virtual keyboard
echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' \
  | sudo tee /etc/udev/rules.d/70-uinput-uaccess.rules
sudo udevadm control --reload && sudo udevadm trigger --name-match=uinput
systemctl --user enable --now ydotool      # the ydotoold service
mento install                              # says whether dictation is ready
```

That rule lets the programs you run press keys, as you would. On GNOME, the shortcut is added in
Settings → Keyboard → Custom Shortcuts, with the full path of the command (`which mento`).

- Keep the focus in the field until the end: the corrections are erased and typed again where
  the cursor is. Changing windows, typing or sending before the second press misplaces them.
- The keyboard layout is read from GNOME or X11; elsewhere, set `DICTATE_KEYBOARD` in the config
  (`us`, `fr+latin9`). A character the layout cannot give stops the dictation with a message:
  a US layout has no é.
- The whole recording is transcribed at each pass: comfortable with an NVIDIA GPU, slow to
  correct itself on a CPU. A dictation stops by itself after 5 minutes.

## Several computers, one account

`mento login` shows a code and opens a page of mento.cc, where you accept this computer: no
token to copy. What describes you then follows the account from one computer to the next: your
name in transcripts, the language, the live settings (`LIVE`, `LIVE_PUSH`), the Voxtral model
and the vocabulary (the global `MENTO.md`). A new computer takes them back; a setting both sides
hold with different values is asked, and nothing is overwritten without a yes or `--force`.
`HF_TOKEN` and `MISTRAL_API_KEY` can follow too: mento.cc keeps them encrypted, and one is sent
only if you say so. The recordings folder, the engine and its models stay on each computer. Run
it again to compare after a change; `mento setup` updates the account by itself. To disconnect a
computer, revoke its token on [me.mento.cc/jetons](https://me.mento.cc/jetons).

## Context

The words a meeting's transcription should know (names, products, acronyms), in three layers,
like `CLAUDE.md` files:

1. global `MENTO.md`, in the config dir (`~/.config/mento/MENTO.md` on Linux);
2. local `MENTO.md`, in the directory `mento start` is run from (a project's folder). Both
   are frozen into the recording folder at start;
3. injected during the meeting: `mento context "Acme, DSN, Marie Dupont"` (or `--prompt` at
   start), or the context field of the recording's page on mento.cc — the same place.

Terms are separated by commas or line breaks; `#` headings, list bullets and
`<!-- comments -->` are ignored. The live transcript and the final one both use it. With
faster-whisper (the `local` engine off Apple Silicon, the `whisperx` live), the vocabulary
goes as `hotwords`, kept in the prompt of every 30 s window of a long recording; mlx-whisper
has no such option: it is in the prompt of the first window only. Voxtral gets it as
`context_bias`, cut into single words. Give the mission's vocabulary at start (local `MENTO.md`, `--prompt`): the
live transcript only knows what is in the context while it runs.

## Participants

Apart from the vocabulary, a meeting has participants: those declared with
`mento start --with "Camille Roux"` (repeat it, or separate names with commas),
`mento live --with …` during the meeting, or the participants field of the recording's page
on mento.cc — kept in `meta.json` — then the names after `Participants :` (to the end of
the line) in any layer of the context: `mento context "Acme, DSN. Participants : Camille Roux"`.
Their names are vocabulary too; `LOCAL_SPEAKER` may be listed, it is left out.

- A recording started with participants and no name is named after the remote ones
  (`20261215_camille_roux`, as `mento rename` would).
- A single remote participant: the remote side carries their name, live and in the final
  transcript — unless diarization finds several remote voices, then the `SPEAKER_xx`
  labels stay.
- Several: the live transcript says `Interlocuteurs`, the final one keeps `SPEAKER_xx`;
  the list is kept in `meta.json` (`transcription.participants`, sent by `mento push`) for
  whoever attributes the labels.

## Commands

`rec` is a recording id (folder name), a unique prefix or part of it, or `last`.
Every read command takes `--json`; every command takes `--help`.

| Command | Description |
|---------|-------------|
| `start [--no-live] [--with NAME] [--prompt TEXT]` / `pause` / `resume` / `stop [--trim]` | Record in the background (pauses excluded); `stop` writes the live transcript as `transcript.txt` |
| `live [-f]` | Live transcript of the recording in progress (`--engine`, `--model`, `--prompt`, `--with`, `--language`) |
| `context [TEXT]` | Inject the context of the meeting in progress; without text, show its vocabulary and participants |
| `status [--json]` | State and duration, and the meetings waiting to be sent to mento.cc |
| `tray` | Panel icon: start, pause, stop, refine, recent recordings; fetches the web recordings every 5 min |
| `refine [rec\|file]` (`transcribe`) | `--engine`, `--prompt`, `--with NAME`, `--speakers N\|MIN-MAX`, `--language`, `--model` |
| `list [--since D] [--limit N]` | All recordings, newest first |
| `show [rec]` | Duration, transcription settings, talk time per speaker |
| `cat [rec] [--speaker S] [--from T] [--to T]` | Print a transcript |
| `search TEXT [--since D] [--speaker S] [-C N]` | Search every transcript (case and accents ignored) |
| `path` / `open` / `rename rec NAME` | Folder path, file manager, rename to `<date>_NAME` |
| `trim [rec]` | Detect the end of the conversation and cut |
| `push [rec] [--no-audio]` / `push --pending` | Store on [mento.cc](https://mento.cc) for sharing and agent access; `--pending`: send again the finished meetings that could not be |
| `pull [--auto]` | Transcribe here the meetings recorded in the browser for this computer, and send them back |
| `dictate --type` | Dictate into the active field; again to stop (Linux, see [Dictation](#dictation)) |
| `dictate FILE.wav [--prompt TERMS]` / `--warm` / `--stop` | Dictation: a short 16 kHz mono WAV transcribed here (whisperx or local, never sent away), its text on stdout, no newline when piped. A server keeps the model loaded (first call: a few seconds, then under one; exits after 30 min idle); `--warm` loads it ahead, when recording starts |
| `auto-push [on\|off]` | Finished meetings go to mento.cc by themselves, transcript and audio, or stay here |
| `engine [auto\|local\|whisperx\|voxtral]` | Show or set the transcription engine |
| `login [--poste NAME] [--force]` | Connect this computer to your mento.cc account from the browser, and compare their settings |
| `setup` / `install [--uninstall]` | Settings; desktop integration and Claude plugin |

## Output

```
~/Recordings/
└── 20261118_point_client/
    ├── audio.mp3          # stereo: mic left, system audio right
    ├── transcript.txt     # [mm:ss] SPEAKER: text (the live one, or refined)
    ├── live.txt           # live transcript, if any (LOCAL_SPEAKER / remote side)
    └── meta.json          # start, duration, participants, transcription settings
```

## Development

```bash
uv sync
uv run pytest -q
uv tool install -e .   # the installed command follows the checkout
```

Releases: the [Build workflow](.github/workflows/build.yml) builds the Windows installer and
the macOS disk image on every run; a tag `vX.Y.Z` matching the version of `pyproject.toml`
also publishes them as a GitHub Release.

## License

MIT

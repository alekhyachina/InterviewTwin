# Interview Twin: project notes

The assistant (`assistant\assistant.py`) reads this file at the start of every conversation. Keep it short and true:
when the project changes in a way a newcomer would need to know, update it.

## What it is

Interview Twin is a spoken practice interview, built for the Gradium x TensorTonic Voice Challenge ("Talk back"
theme). It reads the candidate's resume and the GitHub projects linked in it, plans questions for a role, asks them
aloud, listens to the answers, waits through thinking pauses, replies quickly, and ends with a coach's report.

- **Claude** (`claude-opus-5-5`, Anthropic API) plans the questions, judges whether an answer is finished, writes the
  interviewer's replies, and writes the report.
- **Gradium** does streaming speech-to-text (with a silence prediction every 80 ms), streaming text-to-speech (the
  interviewer's voice, Lydia), a pronunciation dictionary for technical words, and keyword boosting.

There are two versions. This folder holds the **laptop app**. The other is a notebook on the TensorTonic website
(the contest entry), where a simulated candidate answers; it is not in this folder and cannot be edited from here.

## Folder

| Path | What it is |
|---|---|
| `interview-twin-live\interview_twin_live.py` | The laptop app, one file (about 3,000 lines) |
| `interview-twin-live\speakable.py` | Rewrites numbers, units, abbreviations and code so the voice reads them correctly |
| `interview-twin-live\README.md` | How to run the app, its options, and troubleshooting |
| `interview-twin-live\run.ps1` | Launcher that creates the Python environment on a new computer |
| `interview-twin-live\sound_check.json` | The last sound check (reused for a day) |
| `interview-twin-live\interview_report.md`, `interview_session.wav`, `debug\` | Outputs of the last interview |
| `tests\` | Offline tests: fake microphone, speakers, Gradium and Claude |
| `assistant\` | The Claude API assistant for working on this project |

## Running

The Python environment is `%USERPROFILE%\.venvs\interview-twin` (Python 3.11; packages gradium, anthropic, numpy,
requests, sounddevice, pypdf, python-docx). In the assistant's commands, `python` is that environment's Python.

- The app: `cd interview-twin-live`, then `python interview_twin_live.py` (options: `--help`). It needs a microphone,
  speakers, and both keys, so it cannot run inside the assistant. The user runs it.
- API keys may be stored in the project-root `.env` as `GRADIUM_API_KEY` and `ANTHROPIC_API_KEY`; both Python entry
  points load it automatically, while existing shell environment variables take priority.
- The tests: `python tests\run_all.py --quick` (about 3 minutes) or `python tests\run_all.py` (about 8 minutes).
  Each passing test ends with "ALL OK". Run them after any change to `interview_twin_live.py`.
- A quick syntax check: `python -m py_compile interview-twin-live\interview_twin_live.py`.

## How the laptop app works (interview_twin_live.py, top to bottom)

1. **Keys and clients**: `key_from_env_or_ask` takes `GRADIUM_API_KEY` / `ANTHROPIC_API_KEY` from the environment or
   a masked prompt (`read_secret`: `*` per character, Ctrl+V pastes from the clipboard), and checks each key at once.
2. **Gradium REST helpers** (`Gradium.call`, `pick_voice`, `pronunciation_dictionary`).
3. **Resume and code knowledge**: `read_resume`, `github_repos`, `repo_chunks`, BM25 retrieval in `Knowledge`.
4. **The plan**: `plan_interview` asks Claude for the questions (structured output).
5. **Microphone and speaker** (`Microphone`, `Speaker`, sounddevice; 24 kHz in, 48 kHz out).
6. **Deciding when an answer is over**: `TurnTaker` combines Gradium's silence prediction (the `TURN` settings),
   whether the words end a sentence (`ends_open`), and Claude's verdict on its draft (`[WAIT]` or go).
   The prediction alone is not enough: it reached 0.97 to 1.00 inside thinking pauses in live runs.
7. **Your voice or its echo** (`BargeIn`, `choose_levels`, `answer_level`): cut-in detection while the interviewer
   talks. The user's laptop is half-duplex (its echo canceller mutes the microphone while the speakers play), so
   voice cut-in is off there (`NO_VOICE_CUT_IN`) and **Enter** interrupts or ends an answer.
8. **Listener**: one speech-to-text stream for the whole interview, with a reconnecting watchdog, flushes, and the
   rules that classify each word as the candidate's or the interviewer's echo.
9. **Talking back**: `Draft` (Claude's reply streaming in the background, written while the candidate pauses),
   `say` (sentences to Gradium's voice as they are written; always ends, with time limits), `Talk`.
   `stream_messages` reads Gradium's WebSocket directly, because the SDK's own loop spins forever on a dropped
   connection.
10. **The interview** (`Interview`): turns, Enter handling, cut-ins, stop and cleanup.
11. **Sound check** (`sound_check`, `describe_levels`), the report (`write_report`), and `main`.

Replies start with a tag: `[NEXT]`, `[FOLLOW]`, `[CLARIFY]` (answer a question or a cut-in), `[END]`, or `[WAIT]`
(only while the candidate pauses: they are not finished).

## Rules for changes

- Never put an API key in a file, a command or a message. Keys come only from the environment or the app's prompt.
- Gradium's plan allows 2 streaming sessions at once: open connections late, close them promptly.
- The app is real-time asyncio code. Never block the event loop; bound every wait (`asyncio.timeout`).
- Keep the files' line endings (the app uses Windows CRLF). The assistant's edit tool does this itself.
- After a change to the app: `py_compile`, then the tests. Update `interview-twin-live\README.md` when the user-visible
  behaviour changes.

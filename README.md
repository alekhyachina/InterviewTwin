# Interview Twin

| Folder or file | What it is |
|---|---|
| `interview-twin-live\` | The laptop app: a spoken practice interview. How to run it: `interview-twin-live\README.md` |
| `ask.cmd`, `assistant\` | An assistant for this project: Claude, through your own Anthropic API key |
| `tests\` | Offline tests of the app (no microphone, no keys, no credits) |
| `PROJECT_NOTES.md` | What the project is and how it works, for newcomers and for the assistant |

## API keys

Open [`.env`](/D:/Downloads/InterviewTwinSayan/InterviewTwin/.env) in the project folder and paste each key:

```dotenv
GRADIUM_API_KEY=your-gradium-key
ANTHROPIC_API_KEY=your-anthropic-key
```

The live app and assistant load this file automatically. Shell environment variables take priority.

## The assistant: questions and changes through the Claude API

It answers questions about the project and makes changes to it. It uses your own Anthropic API key, so it costs
Anthropic API credits from your Console account, not Claude Code usage. It runs on this computer: Claude reads,
searches and edits the files in this folder, and runs commands such as the tests, through tools that run here.

Open PowerShell (or the Claude app's Terminal panel) and run:

```powershell
cd D:\InterviewTwin
.\ask.cmd
```

Then type a question or a request and press Enter. For example:

- `How does the app decide that my answer is over?`
- `The interviewer sometimes talks over me after a short "yes". Find out why.`
- `Make the interviewer wait 6 seconds instead of 4.5 before ending an answer, and run the tests.`

For one question without a conversation: `.\ask.cmd "How does the sound check work?"`

**Your key:** it uses `ANTHROPIC_API_KEY`, the same key as the app. If it is not set, the assistant asks for it:
paste it with Ctrl+V (each character shows as `*`). It checks the key first, which costs nothing.

**You stay in control.** Every edit is shown as a change (red lines out, green lines in) and every command is shown
before it runs. Answer `y` to allow it, `n` to refuse it (you can say why, and Claude reads it), or `a` to allow
that kind (edits, or commands) for the rest of the session. Before its first change to a file, the assistant keeps
the original in `assistant\backups\<date and time>\`. Ctrl+C stops Claude at any moment.

**What it can't do:** it cannot run the interview app (that needs your microphone and keys), and it cannot reach the
TensorTonic notebook. Its tools only reach files inside `D:\InterviewTwin`. What Claude reads (files, command output)
is sent to Anthropic's API, as with any API call; commands run without your API keys in their environment.

**Commands inside the conversation:**

| Type | To |
|---|---|
| `/new` | Start a new conversation. Long conversations cost more per answer, because Claude rereads them |
| `/effort low`, `medium`, `high` | How hard Claude thinks. `high` is the default; lower is cheaper and faster |
| `/cost` | See what the session has cost |
| `/exit` | Stop |

For several lines of text (a pasted error, for example), type `"""` on a line of its own before and after it.

**Cost.** Each answer ends with its cost, estimated from Anthropic's list prices: for example
`(this answer $0.042 · this conversation $0.31 · since start $0.31)`. The Usage page of the Anthropic Console has
the exact amounts. Ways to spend less:
- `/new` when you change topic.
- `.\ask.cmd --effort medium` (or `low`) for simple questions.
- `.\ask.cmd --model claude-sonnet-5-5`: half the price of the default, Claude Opus 5.5.

**Details:**
- The model is Claude Opus 5.5 with adaptive thinking.
- Answers stream as they are written.
- The conversation is cached, so Claude rereads it at a twentieth of the price for 5 minutes.
- Server-side fallbacks are on. If Anthropic's safety checks decline a request, it is retried on Anthropic's
  recommended fallback model. If that also declines, the assistant says so.
- Every conversation is saved in `assistant\logs\`.
- Other options: `.\ask.cmd --help`.

## The tests

```powershell
& "$HOME\.venvs\interview-twin\Scripts\python.exe" tests\run_all.py --quick
```

`--quick` runs two tests (about 3 minutes); without it, all six run (about 8 minutes). The assistant runs them itself
after a change. The assistant has its own offline test: `assistant\test_assistant.py`.

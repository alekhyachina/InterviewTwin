# Interview Twin, live

A spoken practice interview through your laptop's microphone and speakers. It is the same interviewer as the
TensorTonic notebook:
- It reads your resume and the code of the GitHub projects linked in it.
- It plans questions for your role with Claude.
- It asks them in a Gradium voice and listens with Gradium streaming speech-to-text.
- It waits through your thinking pauses and replies quickly.
- You can interrupt the interviewer: press Enter and it stops at once. With earphones you can also just start talking.
- Press Enter when you have finished an answer, and the reply comes at once.
- At the end it writes a coach's report.

## Run it

Best in an ordinary PowerShell window, not the Claude app's Terminal panel. Inside the Claude app, all network
traffic goes through a proxy, and a stalled connection there once made the app miss a whole answer. The app now
recovers from that, but outside the proxy it does not happen. Open PowerShell from the Start menu, then:

```powershell
cd "<this folder>"
& "$HOME\.venvs\interview-twin\Scripts\python.exe" interview_twin_live.py
```

The packages are already installed in that environment. If PowerShell blocks `run.ps1` with an execution-policy error, use
the command-file launcher instead:

```powershell
.\run.cmd
```

On another computer, run `.\run.ps1`; it creates the environment the first time.

**Keys:** the app needs your Gradium key and your Anthropic key. Save both in the project-level [`.env`](/D:/Downloads/InterviewTwinSayan/InterviewTwin/.env):

```dotenv
GRADIUM_API_KEY=your-gradium-key
ANTHROPIC_API_KEY=your-anthropic-key
```

The app loads `.env` automatically on every run. If a key is missing or refused, the app asks for it. Paste it with Ctrl+V (or a right-click): each character shows as `*`, so you can see the paste arrived. The app checks each key with Gradium or Anthropic at once, says how many characters it received, and asks again if the key is refused. To set them for the current PowerShell window instead:

```powershell
$env:GRADIUM_API_KEY = Read-Host "Gradium key"
$env:ANTHROPIC_API_KEY = Read-Host "Anthropic key"
```

## Options

| Option | What it does |
| - | - |
| `--role "Software Engineer"` | The role: Software Engineer, Backend Engineer, ML Engineer, AI Scientist, Data Scientist, or any other. Without it, the app asks |
| `--resume C:\path\resume.pdf` | Your resume: `.pdf`, `.docx`, `.md` or `.txt`. Without it, a window opens to choose it; `--resume sample` uses a sample resume |
| `--questions 6` | Planned questions |
| `--max-turns 9` | Answers in the whole interview, follow-ups included |
| `--voice Lydia` | The interviewer's Gradium voice |
| `--no-github` | Do not read the GitHub projects in the resume |
| `--list-devices`, `--input-device N`, `--output-device N` | Choose a different microphone or speaker |
| `--sound-check` | Redo the sound check (it is reused for a day on the same microphone, speaker and voice) |
| `--skip-sound-check` | No sound check: default cut-in levels |
| `--sound-check-only` | Only the room measurement and the sound check (about 30 seconds, no interview): to check that cutting in will work |

## How a session goes

1. The app asks which role you are interviewing for (type a number, or any role name).
2. A window opens to choose your resume (PDF, Word or text). If it does not appear, look behind other windows, or paste the file's path instead.
   - If your resume has no GitHub links, the app asks for them, so it can question you about your code.
3. The app measures your room, then asks you to say one sentence. This tells it how loud your voice is compared with the background.
4. Sound check, about 20 seconds: the interviewer's voice plays twice.
   - Part 1: stay quiet. The app measures how much of its voice comes back through your microphone. Laptops cancel most of this echo, but short loud bursts get through, and speech-to-text turns them into words.
   - Part 2: talk over it ("Sorry, could you say that again?"). The app measures how loud you are while it plays.
   - From this it picks the loudness a cut-in needs. Many laptops mute the microphone while their own speakers play: yours does (in the sound check, your voice read about 6,900 normally but at most 186 over the interviewer). The app then turns off cutting in by voice and tells you to press Enter instead. Earphones avoid this.
5. It reads your resume and GitHub projects, and plans the questions. This takes about 30 seconds.
6. The interviewer greets you and asks the first question.
   - Your words appear as you speak.
   - Pause to think whenever you like. The interviewer waits while your sentence is unfinished, or when Claude judges that you have more to say.
7. To interrupt the interviewer, press Enter: it stops at once and listens. Then, a moment later, say what you want, as on a real call: "Sorry, could you repeat that?", or carry on with your answer. It responds to what you said.
   - On a laptop that mutes its microphone while the speakers play (yours), what you say over the interviewer is not heard at all. Press Enter first, or wait until it has finished. After Enter, the laptop takes a fraction of a second to unmute the microphone, so begin speaking a moment later.
   - An Enter in the first second of a reply is taken as the late end of your answer, and ignored; the app says so, and the next press interrupts.
   - With earphones you can also cut in just by talking. Keep talking for about a second. It tells your voice from the echo of its own voice: your voice must stay above the cut-in level for most of a second (echo bursts are shorter), and words alone never stop it. "Mm-hmm" or "okay" alone does not stop it either.
8. When you have finished an answer, press Enter: the reply comes at once, instead of after the pause it waits to be sure you are done. If Claude judges your answer unfinished ("There are two reasons." and a pause), it waits up to 9 seconds for you to go on, and says "(still listening: press Enter when you have finished)".
9. At the end, the app saves:
   - `interview_session.wav`: the whole call, both voices as they overlapped;
   - `interview_report.md`: scores, gaps, what to say next time, and the transcript;
   - `debug/`: what the microphone sent (`microphone.wav`), what you heard (`interviewer.wav`), and every word heard and decision taken (`events.jsonl`), to find out what went wrong if something does.

   Press Ctrl+C to stop early. The report still covers the answers so far. If the coach's report cannot be written, `interview_report.md` still holds the transcript.

## If it does not work

- **Pasting the key shows no `*`**: the terminal took the paste itself. Try a right-click, or Ctrl+Shift+V. If the app then says the key is invalid or expired (HTTP 401), copy it again from your Gradium or Anthropic account: a few characters may have been missed, or the key may have been replaced.
- **"The microphone gave only silence"**: Windows is not letting the app that started Python use the microphone. Open Settings > Privacy & security > Microphone and turn it on for that app. For the Claude app's Terminal panel, that is **Claude**. Check with `--mic-test`: it shows your loudness for 10 seconds.
- **"Connection timeout to host wss://api.gradium.ai"**, **"Gradium's speech-to-text did not connect within 20 s"** or **"the interviewer's voice did not connect within 12 s"**: Gradium could not be reached in time. The computer may reach the internet through a proxy: the app uses the proxy in `HTTPS_PROXY` for Gradium's streaming connections; check that variable is right. If the interviewer's voice fails, the app prints what it meant to say and carries on.
- **"The connection to Gradium had a problem ... Reconnecting"**: the connection stalled or dropped. The app opens a new one and sends again the audio not yet transcribed, so keep talking. If it happens often, run the app outside the Claude app (see Run it).
- **The interviewer does not stop when you talk over it**: your laptop mutes its microphone while its speakers play, so it cannot hear you. Press Enter to interrupt, or use earphones and run once with `--sound-check`.
- **The interviewer stops although you said nothing**: run with `--sound-check` and talk clearly over it in part 2. Earphones remove the echo altogether.

One full interview uses about 8,000 Gradium credits, less than the notebook because your own voice needs no text-to-speech, and roughly $1 to $2 of Claude usage.

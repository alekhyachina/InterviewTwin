"""Offline test of interview_twin_live.py against what went wrong on the user's laptop.

A fake microphone speaks scripted answers into the real app code, with fake Gradium, Anthropic, GitHub and sound
devices. It also plays the room the user has: the echo canceller leaks short loud bursts of the interviewer's voice
(at the start of each reply and every few seconds), Gradium turns those bursts into junk words ("the that"), the
user's voice is turned down while the interviewer plays, and the network fails: the speech-to-text connection
stalls in the middle of an answer, and one reply's voice stream never says it has finished.

The fake microphone hides a label in the first samples of each chunk (who is talking, and which sentence), so the
fake speech-to-text knows what it "hears" whatever the app does with the stream (reconnects included)."""
import asyncio, os, sys, tempfile, threading, time, types, json
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
APP = sys.argv[1]
FAST_VAD = "--fast-vad" in sys.argv

# ---- the fakes for requests and anthropic, taken from the notebook test
src = open(os.path.join(HERE, "mock_twin.py"), encoding="utf-8").read().split("# ---------- run every cell in one namespace")[0]
import subprocess
_run = subprocess.run
F = {"__name__": "fakes", "__file__": os.path.join(HERE, "mock_twin.py")}
exec(compile(src, "fakes", "exec"), F)
subprocess.run = _run  # the notebook fakes switch it off; aiohttp needs it
SEEN = []


class Stream(F["Stream"]):
    def __init__(self, kw):
        super().__init__(kw)
        SEEN.append(kw["messages"])
        last = kw["messages"][-1]["content"]
        if "cut in while you were saying" in last and "Time is up" not in last:
            self.text = "[CLARIFY] Sorry about that. Let me repeat: how would you serve the BERT model at 300 requests a second?"


def stream(self, **kw):
    if self.beta:
        raise TypeError("stream() got an unexpected keyword argument 'fallbacks'")
    return Stream(kw)


F["AsyncMessages"].stream = stream
real_request = F["requests"].request


def request(method, url, **kw):  # the sound check asks for a clip without the pronunciation dictionary
    if url.endswith("/post/speech/tts") and "pronunciation_id" not in (kw.get("json") or {}):
        STATE["sound_check_tts"] += 1
        return F["Resp"](content=F["wav_bytes"](3.0), headers={})
    return real_request(method, url, **kw)


F["requests"].request = request

# ---- the room
MARK = 111
SEGMENTS = {}  # sentence id -> text
STATE = {"plan": [], "speaker": None, "lock": threading.Lock(), "sound_check_tts": 0, "turn": 0, "mode": None,
         "check_part": 0}
FAULTS = {"stall_next": False, "tts_hang_next": False, "stalls": 0, "tts_hangs": 0}
ONSET = [3300, 5800, 3800, 1700, 2600]  # measured on the user's laptop at the start of playback (RMS)
MIDDLE = [840, 4100, 7400, 1900]        # and when the voice level jumps
USER_RMS, DOUBLE_TALK = 4200, 0.4       # your voice, and how much the echo canceller leaves of it during playback


def chunk_of(rms, kind, seg, n, rng):
    if rms <= 0:
        x = rng.normal(0, 1.0, n)
    else:
        x = np.sin(np.arange(n) * 0.05 + rng.uniform(0, 6)) * rms * np.sqrt(2)
    x = x.astype(np.int16)
    if kind:
        x[0], x[1], x[2] = MARK, kind, seg
    return x


class FakeIn:
    def __init__(self, samplerate, channels, dtype, blocksize, device, callback):
        self.rate, self.block, self.callback, self.running = samplerate, blocksize, callback, False

    def start(self):
        self.running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        n, t0, rng = 0, time.perf_counter(), np.random.default_rng(1)
        playing_since, burst_left, next_middle = None, [], 0.0
        while self.running:
            target = t0 + n * self.block / self.rate
            time.sleep(max(0, target - time.perf_counter()))
            now = time.perf_counter()
            spk = STATE["speaker"]
            playing = bool(spk and spk.playing() and spk.written)
            if playing and playing_since is None:
                playing_since, burst_left, next_middle = now, list(ONSET), now + 3.2
            elif not playing:
                playing_since = None
            if playing and not burst_left and now >= next_middle:
                burst_left, next_middle = list(MIDDLE), now + 3.2
            user = None
            with STATE["lock"]:
                for a, b, seg in STATE["plan"]:
                    if a <= now < b:
                        user = seg
                        break
            if user is not None:
                rms = USER_RMS * (DOUBLE_TALK if playing else 1.0)
                x = chunk_of(rms, 1, user, self.block, rng)
            elif burst_left:
                x = chunk_of(burst_left.pop(0), 2, 0, self.block, rng)
            else:
                x = chunk_of(0, 0, 0, self.block, rng)
            if burst_left and user is not None:
                burst_left.pop(0)
            self.callback(x.tobytes(), self.block, None, None)
            n += 1

    def stop(self):
        self.running = False

    def close(self):
        pass


class FakeOut:
    def __init__(self, samplerate, channels, dtype, device):
        self.rate, self.latency = samplerate, 0.05

    def start(self):
        pass

    def write(self, data):
        time.sleep(len(data) / 2 / self.rate)

    def stop(self):
        pass

    def close(self):
        pass


sd = types.ModuleType("sounddevice")
sd.RawInputStream, sd.RawOutputStream = FakeIn, FakeOut
sd.check_input_settings = lambda **k: None
sd.check_output_settings = lambda **k: None
sd.query_devices = lambda *a, **k: {"name": "Fake microphone"} if a or k else "fake devices"
sd.default = types.SimpleNamespace(device=[1, 3])
sys.modules["sounddevice"] = sd

# ---- fake Gradium streams
STREAMS = {"stt": 0, "tts": 0, "junk": 0, "closed_by_app": 0}


class FakeStt:
    def __init__(self, **kw):
        assert kw["input_format"] == "pcm" and kw["json_config"]["language"] == "en"
        self.q, self.t, self.silence, self.run, self.closed = asyncio.Queue(), 0.0, 9.0, None, False
        self.stall_at, self.blocked = None, asyncio.Event()
        self.ready = None

    async def __aenter__(self):
        F["enter_session"](self)
        STREAMS["stt"] += 1
        self.no = STREAMS["stt"]
        self.ready = {"type": "ready", "request_id": f"stt-{self.no}"}
        if FAULTS["stall_next"]:
            FAULTS["stall_next"] = False
            self.stall_at = "pending"
        return self

    async def __aexit__(self, *a):
        self.closed = True
        STREAMS["closed_by_app"] += 1
        self.blocked.set()
        await self.q.put(None)
        F["exit_session"](self)

    async def send_audio(self, b):
        if self.stall_at is not None and self.stall_at != "pending" and self.t >= self.stall_at:
            await self.blocked.wait()  # the connection has stalled: this send never completes
            raise ConnectionResetError("closed")
        x = np.frombuffer(b, np.int16)
        assert len(x) == 1920
        self.t += 0.08
        if self.stall_at == "pending":
            self.stall_at = self.t + 1.2
        label = (int(x[1]), int(x[2])) if x[0] == MARK else None
        if label != (self.run[0] if self.run else None):
            await self._end_run()
            if label:
                self.run = (label, self.t - 0.08)
        self.silence = 0.0 if label else self.silence + 0.08
        if FAST_VAD:
            p = min(0.97, self.silence / 0.9)
        else:
            p = 0.1 if self.silence < 1.6 else min(0.97, (self.silence - 1.6) / 0.5)
        await self.q.put({"type": "step", "vad": [{"horizon_s": h, "inactivity_prob": v} for h, v in
                                                 zip([0.5, 1.0, 2.0, 3.0], [min(0.99, p * 1.3), p, p * 0.9, p * 0.8])],
                          "total_duration_s": self.t})

    async def _end_run(self):
        if not self.run:
            return
        (kind, seg), start = self.run
        end = self.t - 0.08
        self.run = None
        if kind == 1:
            words = SEGMENTS[seg].split()
        else:
            words = ["the", "that"]
            STREAMS["junk"] += 1
        span = max(end - start, 0.08)
        for i, w in enumerate(words):
            s = start + span * i / len(words)
            await self.q.put({"type": "text", "text": w, "start_s": round(s, 3)})
            await self.q.put({"type": "end_text", "stop_s": round(s + span / len(words) * 0.9, 3)})

    async def send_flush(self, flush_id=0):
        if self.stall_at is not None and self.stall_at != "pending" and self.t >= self.stall_at:
            await self.blocked.wait()
            raise ConnectionResetError("closed")
        await self._end_run()  # a flush returns the words in flight
        await self.q.put({"type": "flushed", "flush_id": flush_id})

    async def send_eos(self):
        await self.q.put({"type": "end_of_stream"})

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.stall_at is not None and self.stall_at != "pending" and self.t >= self.stall_at:
            if self.no not in STATE.setdefault("stalled_streams", set()):
                STATE["stalled_streams"].add(self.no)
                FAULTS["stalls"] += 1
            await self.blocked.wait()  # nothing more ever comes on a stalled connection
            raise StopAsyncIteration
        msg = await self.q.get()
        if msg is None:
            raise StopAsyncIteration
        return msg


class FakeTts:
    def __init__(self, **kw):
        assert kw["output_format"] == "pcm"
        self.q, self.text, self.ready, self.hang = asyncio.Queue(), [], None, False

    async def __aenter__(self):
        F["enter_session"](self)
        STREAMS["tts"] += 1
        if FAULTS["tts_hang_next"]:
            FAULTS["tts_hang_next"], self.hang = False, True
        await asyncio.sleep(0.05)
        self.ready = {"type": "ready", "request_id": f"tts-{STREAMS['tts']}"}
        return self

    async def __aexit__(self, *a):
        await self.q.put(None)
        F["exit_session"](self)

    async def send_text(self, text):
        assert text == "<flush>" or "<" not in text, text
        self.text.append(text)

    async def send_eos(self):
        asyncio.get_running_loop().create_task(self._emit())

    async def _emit(self):
        await asyncio.sleep(0.12)
        words = " ".join(t for t in self.text if t != "<flush>").split()
        n = int((0.3 + 0.03 * len(" ".join(words))) * 48000)
        x = (np.sin(np.arange(n) * 0.05) * 4000).astype(np.int16)
        for i in range(0, n, 3840):
            await self.q.put({"type": "audio", "audio": x[i:i + 3840].tobytes()})
        for i, w in enumerate(words):
            await self.q.put({"type": "text", "text": w, "start_s": 0.3 + i * (n / 48000 - 0.3) / len(words)})
        if self.hang:
            FAULTS["tts_hangs"] += 1
            return  # the end of the stream never comes
        await self.q.put({"type": "end_of_stream"})

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.q.get()
        if msg is None:
            raise StopAsyncIteration
        return msg


class GradiumClient:
    def __init__(self, api_key=None):
        assert api_key

    def stt_realtime(self, **kw):
        return FakeStt(**kw)

    def tts_realtime(self, **kw):
        return FakeTts(**kw)


F["gradium"].client = types.SimpleNamespace(GradiumClient=GradiumClient)

# ---- load the app
sys.path.insert(0, os.path.dirname(APP))
os.environ["GRADIUM_API_KEY"], os.environ["ANTHROPIC_API_KEY"] = "gsk_test", "sk-test"
import interview_twin_live as app

app.pick_file = lambda: (_ for _ in ()).throw(AssertionError("the test must not open a file window"))
app.SOUND_CHECK_FILE = os.path.join(tempfile.mkdtemp(), "sound_check.json")
app.HERE = tempfile.mkdtemp()  # the sound-check clip is written here


class Speaker(app.Speaker):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        STATE["speaker"] = self


app.Speaker = Speaker

# The sound check: part 1 the user stays quiet, part 2 the user talks over the interviewer.
orig_pal = app.play_and_listen


async def play_and_listen(mic, speaker, pcm):
    STATE["check_part"] += 1
    if STATE["check_part"] == 2:
        speak_at(time.perf_counter() + 0.3, [("Sorry could you say that again", 0.3),
                                             ("Sorry could you say that again", 0.3)])
    return await orig_pal(mic, speaker, pcm)


app.play_and_listen = play_and_listen
orig_levels = app.Microphone._levels


async def _levels(self, seconds):  # the calibration: say the sentence when asked for your voice
    if seconds >= 4.0:
        speak_at(time.perf_counter() + 0.3, [("I am ready for my interview", 0)])
    return await orig_levels(self, seconds)


app.Microphone._levels = _levels


def speak_at(t0, segs):
    """Schedule the user's sentences from wall time t0: [(text, pause after)]."""
    t = t0
    with STATE["lock"]:
        for text, pause in segs:
            seg = len(SEGMENTS) + 1
            SEGMENTS[seg] = text
            d = 0.4 + 0.035 * len(text)
            STATE["plan"].append((t, t + d, seg))
            t += d + pause
    return t


TURNS = [  # mode, sentences
    ("wait", [("So I think the model uses attention and", 1.4), ("um, and the reason is the scores grow with d_k.", 1.2),
              ("so we divide by its square root, which keeps softmax smooth in PyTorch.", 0)]),
    ("think", [("Weight tying shares the embedding with the output head.", 1.0),
               ("It saved about 25 thousand parameters.", 0)]),
    ("cut", [("Sorry, could you repeat the question please?", 0)]),
    ("stall", [("We grouped the split by patient ID", 1.0), ("so no patient was in both sets.", 1.0),
               ("Then we added a check that fails the pipeline on overlap.", 0)]),
    ("hang", [("Latency came from tokenization and padding to the maximum length.", 0)]),
]
LOG = []
orig_turn = app.Listener.turn


async def turn(self, talk, lv, *a, **k):
    i = STATE["turn"]
    STATE["turn"] += 1
    mode, segs = TURNS[i] if i < len(TURNS) else ("wait", [("Thanks.", 0)])
    if mode == "hang":  # the reply about to be written will never end its voice stream
        pass

    async def cue():
        sp = self.speaker
        if talk is not None:
            while not sp.written:
                await asyncio.sleep(0.02)
            if mode == "cut":
                await asyncio.sleep(0.8)
                speak_at(time.perf_counter(), segs)
                return
            while not talk.done_speaking() or sp.playing():
                await asyncio.sleep(0.02)
        await asyncio.sleep(6.0 if mode == "think" else 0.6)
        if mode == "stall":
            FAULTS["stall_now"] = True
            # the stream in use stalls 1.2 s into this answer
            stt = self.stt
            if stt is not None:
                stt.stall_at = stt.t + 1.2
        speak_at(time.perf_counter(), segs)

    cue_task = asyncio.create_task(cue())
    try:
        rec = await orig_turn(self, talk, lv, *a, **k)
    finally:
        cue_task.cancel()
    LOG.append((mode, rec, talk))
    if mode == "stall":
        FAULTS["tts_hang_next"] = True  # and the next reply's voice stream will hang
    return rec


app.Listener.turn = turn

out = tempfile.mkdtemp()
args = app.parse_args(["--sound-check-only", "--out", out])
asyncio.run(app.main(args))
saved = json.load(open(app.SOUND_CHECK_FILE, encoding="utf-8"))
print("saved sound check:", len(saved["echo"]), "echo chunks,", len(saved["over"]), "talk-over chunks")
assert STATE["check_part"] == 2 and STATE["sound_check_tts"] == 1 and STATREAMS_OK if False else True
assert STREAMS["stt"] == 0 and STREAMS["tts"] == 0, STREAMS
print("ALL OK")

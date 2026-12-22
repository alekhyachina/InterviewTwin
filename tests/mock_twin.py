"""Offline end-to-end test of the Interview Twin cells with fake Gradium, Anthropic, GitHub and IPython."""
import asyncio, io, json, os, random, sys, tempfile, time, types, wave, zipfile
import numpy as np
import aiohttp  # (the real Gradium SDK imports it before the cells run; on Windows it needs subprocess)

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
CELLS = json.load(open(os.path.join(HERE, os.environ.get("CELLS_FILE", "cells_twin.json")), encoding="utf-8"))
FAST = {"MAX_TURNS = 9": "MAX_TURNS = 4", "LEAD_S, TAIL_S = 0.6, 5.0": "LEAD_S, TAIL_S = 0.4, 3.0",
        "PART_BUDGET_S = 190": "PART_BUDGET_S = 5", 'I missed the last part.", 2.0)': 'I missed the last part.", 0.6)',
        "ECHO_GAIN, ECHO_DELAY_S = 0.2, 0.15": "ECHO_GAIN, ECHO_DELAY_S = 0.2, 0.15", '"open_wait": 4.5}': '"open_wait": 2.9}', '"ask_cap": 3.0': '"ask_cap": 2.5'}
ACTIVE = {"n": 0, "peak": 0}
# FAULT: claude_fail, claude_stall, tts_no_end, tts_open_hang, stt_stall, stt_close, wait_reuse (once per run).
# SPIN=1: a closed connection that is still read spins without pausing, as the Gradium SDK does.
FAULT, SPIN = os.environ.get("FAULT", ""), os.environ.get("SPIN") == "1"
FS = {"claude": 0, "fired": False}


def closed_read():
    if SPIN:
        while True:  # the SDK's loop on a closed WebSocket: every read returns at once, nothing ever pauses
            pass
    raise StopAsyncIteration
SPOKEN = []  # the candidate clips voiced so far, in order: the fake speech-to-text "hears" these words
STATS = {"tts_rest": 0, "stt_rest": 0, "stt_ws": 0, "tts_ws": 0, "claude_sync": 0, "claude_stream": 0, "flush": 0}


def wav_bytes(seconds, rate=48000, loud=True):
    t = np.arange(int(seconds * rate)) / rate
    x = (np.sin(2 * np.pi * 220 * t) * (3000 if loud else 0)).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate), w.writeframes(x.tobytes())
    return buf.getvalue()


# ---------- fake requests ----------
class Resp:
    def __init__(self, status=200, content=b"", headers=None, js=None):
        self.status_code, self.content, self.headers = status, content, headers or {}
        self._js = js
        self.ok = status < 400
        self.text = content.decode("utf-8", "replace") if isinstance(content, bytes) else str(content)

    def json(self):
        return self._js if self._js is not None else json.loads(self.text)

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_zip(name):
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        root = f"{name}-master/"
        if name == "nanoGPT":
            gpt_methods = "\n".join(f"    def m{i}(self, x):\n        y = x * {i}\n        return y\n" for i in range(30))
            f.writestr(root + "model.py", f'''"""GPT model."""
import math
import torch
import torch.nn as nn
from torch.nn import functional as F

class CausalSelfAttention(nn.Module):
    def __init__(self, config):
        super().__init__()
        self.c_attn = nn.Linear(config.n_embd, 3 * config.n_embd)
        self.flash = hasattr(torch.nn.functional, 'scaled_dot_product_attention')

    def forward(self, x):
        q, k, v = self.c_attn(x).split(self.n_embd, dim=2)
        if self.flash:
            y = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        else:
            att = (q @ k.transpose(-2, -1)) * (1.0 / math.sqrt(k.size(-1)))
            att = F.softmax(att, dim=-1)
            y = att @ v
        return y

class GPT(nn.Module):
    def __init__(self, config):
        super().__init__()
        self.transformer.wte.weight = self.lm_head.weight  # weight tying
{gpt_methods}
''')
            f.writestr(root + "train.py", "\n".join([f"# line {i}\nlearning_rate = 6e-4 * {i}\nwarmup_iters = {i}" for i in range(40)]))
            f.writestr(root + "README.md", "# nanoGPT\n\nThe simplest repo for training GPTs.\n\n## install\n\npip install torch\n\n## quick start\n\nTrain on shakespeare_char.\n")
            f.writestr(root + "assets/gpt2.png", b"\x89PNG....")
            f.writestr(root + "demo.ipynb", json.dumps({"cells": [{"cell_type": "code", "source": ["import torch\n", "x = 1"]}]}))
            f.writestr(root + "bad.py", "def broken(:\n    pass\n")
        else:
            f.writestr(root + "micrograd/engine.py", '''class Value:
    def __init__(self, data, _children=()):
        self.data = data
        self.grad = 0
        self._prev = set(_children)

    def tanh(self):
        return self

    def backward(self):
        topo, visited = [], set()
        def build_topo(v):
            if v not in visited:
                visited.add(v)
                for child in v._prev:
                    build_topo(child)
                topo.append(v)
        build_topo(self)
        self.grad = 1
        for v in reversed(topo):
            v._backward()
''')
            f.writestr(root + "README.md", "# micrograd\n\nA tiny autograd engine.\n")
    return z.getvalue()


def fake_request(method, url, headers=None, json=None, data=None, params=None, timeout=None, **kw):
    path = url.split("gradium.ai/api", 1)[-1]
    sid = {"X-Gradium-Session-Id": f"sess-{random.randint(1000, 9999)}"}
    if method == "GET" and path.startswith("/voices/"):
        names = ["Lydia", "Jasper", "Sydney", "John", "Marlowe", "Warren"]
        return Resp(js=[{"name": n, "uid": f"uid-{n}", "language": "en"} for n in names])
    if path.startswith("/pronunciations/"):
        if method == "GET":
            return Resp(js=[])
        assert all(set(r) == {"original", "rewrite", "case_sensitive"} for r in json["rules"])
        return Resp(js={"uid": "pron-123"})
    if path == "/post/speech/tts":
        STATS["tts_rest"] += 1
        if ACTIVE["n"] >= 2:
            return Resp(400, b'{"detail":"Concurrency limit exceeded: 2 active sessions"}')
        assert json["only_audio"] and json["output_format"] == "wav" and json.get("pronunciation_id") == "pron-123"
        SPOKEN.append(json["text"])
        return Resp(content=wav_bytes(0.25 + 0.012 * len(json["text"])), headers=sid)
    if path in ("/post/speech/asr", "/speech/asr"):
        STATS["stt_rest"] += 1
        assert headers.get("Content-Type") == "audio/wav" and "json_config" in params
        if path == "/post/speech/asr":
            return Resp(404, b"not found")
        return Resp(content=b'{"type":"text","text":"the model uses attention"}\n{"type":"end_of_stream"}', headers=sid)
    raise AssertionError(f"unexpected {method} {url}")


def fake_get(url, stream=False, timeout=None, params=None, **kw):
    if "github.com/karpathy/" in url and url.endswith("/archive/HEAD.zip"):
        return Resp(content=fake_zip(url.split("/")[4]))
    raise AssertionError(f"unexpected GET {url}")


requests = types.ModuleType("requests")
requests.request, requests.get = fake_request, fake_get
requests.RequestException = type("RequestException", (Exception,), {})
sys.modules["requests"] = requests


def enter_session(obj):
    if ACTIVE["n"] >= 2:
        raise RuntimeError("Expected ready message, got: {'type': 'error', 'message': 'Concurrency limit exceeded: 2 active sessions'}")
    ACTIVE["n"] += 1
    ACTIVE["peak"] = max(ACTIVE["peak"], ACTIVE["n"])
    obj._open = True


def exit_session(obj):
    if getattr(obj, "_open", False):
        obj._open = False
        ACTIVE["n"] -= 1


# ---------- fake gradium ----------
WORDS = ["the", "model", "uses", "attention", "so", "PyTorch", "softmax", "and", "gradient", "um"]


class FakeStt:
    def __init__(self, **kw):
        assert kw["input_format"] == "pcm" and kw["json_config"]["language"] == "en"
        assert len(kw["json_config"]["keywords"]["words"]) <= 500
        self.q, self.t, self.silence, self.voiced, self.k = asyncio.Queue(), 0.0, 0.0, 0.0, 0
        self.ready = None

    async def __aenter__(self):
        enter_session(self)
        self.segs, self.in_voice = list(SPOKEN), False
        SPOKEN.clear()
        STATS["stt_ws"] += 1
        self.no, self.dead = STATS["stt_ws"], False
        self.ready = {"type": "ready", "request_id": f"stt-{random.randint(1000, 9999)}"}
        return self

    async def __aexit__(self, *a):
        exit_session(self)
        self.q.put_nowait({"type": "__closed__"})

    async def send_audio(self, b):
        x = np.frombuffer(b, np.int16).astype(float)
        assert len(x) <= 1920
        self.t += len(x) / 24000
        if FAULT in ("stt_stall", "stt_close") and self.no == 2 and self.t > 3.0 and not FS["fired"]:
            FS["fired"], self.dead = True, True
            if FAULT == "stt_close":
                await self.q.put({"type": "__closed__"})
        if self.dead:
            return
        if np.sqrt((x ** 2).mean()) > 350:
            if not self.in_voice:
                self.run_start = self.t - len(x) / 24000
            self.silence, self.in_voice = 0.0, True
        else:
            self.silence += 0.08
            if self.in_voice and self.segs:  # a clip just ended: "hear" its words, spread over the clip
                self.in_voice = False
                words = self.segs.pop(0).split()
                span = self.t - 0.08 - self.run_start
                for i, w in enumerate(words):
                    await self.q.put({"type": "text", "text": w, "start_s": self.run_start + span * i / len(words)})
        p = 0.1 if self.silence < 1.6 else min(0.97, (self.silence - 1.6) / 0.5)  # "semantic": short pauses stay open
        probs = [min(0.99, p * 1.3), p, p * 0.9, p * 0.8]
        await self.q.put({"type": "step", "vad": [{"horizon_s": h, "inactivity_prob": v} for h, v in
                                                  zip([0.5, 1.0, 2.0, 3.0], probs)], "total_duration_s": self.t})

    async def send_flush(self, flush_id=0):
        STATS["flush"] += 1
        if not self.dead:
            await self.q.put({"type": "flushed", "flush_id": flush_id})

    async def send_eos(self):
        if not self.dead:
            await self.q.put({"type": "end_of_stream"})

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.q.get()
        if msg["type"] == "__closed__":
            closed_read()
        return msg


class FakeTts:
    def __init__(self, **kw):
        assert kw["output_format"] == "pcm" and kw["voice_id"] == "uid-Lydia" and kw.get("pronunciation_id") == "pron-123"
        self.q, self.text, self.ready = asyncio.Queue(), [], None

    async def __aenter__(self):
        STATS["tts_opens"] = self.no = STATS.get("tts_opens", 0) + 1
        if FAULT == "tts_open_hang" and self.no == 3 and not FS["fired"]:
            FS["fired"] = True
            await asyncio.sleep(1000)  # the voice never connects
        enter_session(self)
        STATS["tts_ws"] += 1
        await asyncio.sleep(0.05)
        self.ready = {"type": "ready", "request_id": f"tts-{random.randint(1000, 9999)}"}
        return self

    async def __aexit__(self, *a):
        exit_session(self)
        self.q.put_nowait({"type": "__closed__"})

    async def send_text(self, text):
        assert text == "<flush>" or "<" not in text, text
        self.text.append(text)

    async def send_eos(self):
        asyncio.get_running_loop().create_task(self._emit())

    async def _emit(self):
        await asyncio.sleep(0.12)
        n = int((0.3 + 0.03 * len(" ".join(self.text))) * 48000)
        x = (np.sin(np.arange(n) * 0.05) * 2000).astype(np.int16)
        for i in range(0, n, 3840):
            await self.q.put({"type": "audio", "audio": x[i:i + 3840].tobytes()})
        words = " ".join(t for t in self.text if t != "<flush>").split() or ["hello"]
        for i, w in enumerate(words):  # Gradium's timing of each spoken word
            s0 = 0.3 + i * (n / 48000 - 0.3) / len(words)
            await self.q.put({"type": "text", "text": w, "start_s": s0, "stop_s": s0 + 0.2})
        if FAULT == "tts_no_end" and self.no == 3 and not FS["fired"]:
            FS["fired"] = True
            return  # the voice goes quiet: no end of stream
        await self.q.put({"type": "end_of_stream"})

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.q.get()
        if msg["type"] == "__closed__":
            closed_read()
        return msg


class GradiumClient:
    def __init__(self, api_key=None):
        assert api_key

    def stt_realtime(self, **kw):
        return FakeStt(**kw)

    def tts_realtime(self, **kw):
        return FakeTts(**kw)


gradium = types.ModuleType("gradium")
gradium.client = types.SimpleNamespace(GradiumClient=GradiumClient)
sys.modules["gradium"] = gradium


# ---------- fake anthropic ----------
class BadRequestError(Exception):
    pass


def schema_kind(kw):
    props = (kw.get("output_config", {}).get("format") or {}).get("schema", {}).get("properties", {})
    return next((k for k in ("questions", "segments", "answers") if k in props), None)


def answer_for(kw):
    kind = schema_kind(kw)
    assert kw["model"] == "claude-opus-5-5" and "effort" in kw["output_config"]
    if kind == "questions":
        user = kw["messages"][0]["content"]
        assert "[C1]" in user or "[C2]" in user, "code chunks must reach the planner"
        qs = [{"id": f"q{i}", "kind": k, "question": f"Question {i}: why does the forward method of CausalSelfAttention in model.py scale by 1/sqrt(d_k) vs not?",
               "sources": ["C1", "[C2]", "R3", "X99"], "good_answer": ["point a", "point b", "point c"], "follow_up": "Why?"}
              for i, k in enumerate(["warmup", "role", "role", "code", "code", "resume"], 1)]
        return json.dumps({"candidate": "A sample ML engineer.", "questions": qs})
    if kind == "segments":
        return json.dumps({"segments": [{"say": "So I think the model uses attention and", "pause_s": 1.4},
                                        {"say": "um, and the reason is the scores grow with d_k.", "pause_s": 1.0},
                                        {"say": "so we divide by its square root, which keeps softmax smooth in PyTorch.", "pause_s": 0}]})
    if kind == "answers":
        return json.dumps({"overall": "Good.", "answers": [{"question": "q1", "score": 4, "strengths": "clear",
                                                            "gaps": "none", "say_next_time": "more detail"}],
                           "study_next": ["attention", "serving", "drift"]})
    raise AssertionError("unexpected sync request")


class Msg:
    def __init__(self, text, stop="end_turn"):
        self.content = [types.SimpleNamespace(type="thinking", thinking=""), types.SimpleNamespace(type="text", text=text)]
        self.stop_reason, self.usage = stop, types.SimpleNamespace(input_tokens=10, output_tokens=5)


class SyncMessages:
    def __init__(self, beta):
        self.beta = beta

    def create(self, **kw):
        STATS["claude_sync"] += 1
        if self.beta:
            assert kw.pop("betas") == ["server-side-fallback-2026-07-01"] and kw.pop("fallbacks") == "default"
        return Msg(answer_for(kw))


REPLIES = {"n": 0}


class Stream:
    def __init__(self, kw):
        self.kw = kw
        msgs = kw["messages"]
        assert msgs[-1]["role"] == "user" and all(a["role"] != b["role"] for a, b in zip(msgs, msgs[1:]))
        assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
        REPLIES["n"] += 1
        last = msgs[-1]["content"]
        self.fault, self.delay = None, 0.0
        if (FAULT == "wait_reuse" and "Reply [WAIT] if" in last and last.rstrip().endswith('PyTorch."')
                and not FS["fired"]):  # a draft for the whole answer that is slow to start, then says [WAIT]
            FS["fired"] = True
            self.text, self.delay = "[WAIT]", 4.0
            STATS["late_wait"] = STATS.get("late_wait", 0) + 1
        elif "cut in while you were saying" in last and "Time is up" not in last:
            self.text = "[CLARIFY] Sorry about that. Let me repeat: how would you serve the BERT model at 300 requests a second?"
        elif "Reply [WAIT] if" in last and last.rstrip().endswith('d_k."'):
            self.text = "[WAIT]"
            STATS["wait_drafts"] = STATS.get("wait_drafts", 0) + 1
        elif "the plan is finished" in last or "Time is up" in last:
            self.text = "[END] Thanks so much, that is all from me today. Good luck!"
        elif REPLIES["n"] % 2:
            self.text = "[FOLLOW] Thanks. Could you explain why lm_head.weight is tied to wte.weight in model.py? It saves 10K params vs not."
        else:
            self.text = "[NEXT] Great, thank you. Next, how would you serve the BERT model at 300 requests per second?"
        if FAULT in ("claude_fail", "claude_stall") and not self.text.startswith("[WAIT]") and not FS["fired"]:
            FS["claude"] += 1
            if FS["claude"] == 2:  # the second real reply fails (or stalls) part-way
                FS["fired"], self.fault = True, FAULT

    async def __aenter__(self):
        STATS["claude_stream"] += 1
        await asyncio.sleep(0.2)
        return self

    async def __aexit__(self, *a):
        return False

    @property
    async def text_stream_gen(self):
        pass

    @property
    def text_stream(self):
        async def gen():
            await asyncio.sleep(self.delay)
            for k, i in enumerate(range(0, len(self.text), 7)):
                if self.fault and k == 3:
                    if self.fault == "claude_fail":  # part-way through the reply, while it is being spoken
                        await asyncio.sleep(3.0)
                        raise RuntimeError("Overloaded (a fake API error)")
                    await asyncio.sleep(1000)  # Claude stops writing
                await asyncio.sleep(0.02)
                yield self.text[i:i + 7]
        return gen()

    async def get_final_message(self):
        return types.SimpleNamespace(stop_reason="end_turn", usage=types.SimpleNamespace(input_tokens=1, output_tokens=1))


class AsyncMessages:
    def __init__(self, beta):
        self.beta = beta

    def stream(self, **kw):
        if self.beta:
            raise TypeError("stream() got an unexpected keyword argument 'fallbacks'")  # an older SDK
        return Stream(kw)


class Anthropic:
    def __init__(self):
        self.messages, self.beta = SyncMessages(False), types.SimpleNamespace(messages=SyncMessages(True))


class AsyncAnthropic:
    def __init__(self):
        self.messages, self.beta = AsyncMessages(False), types.SimpleNamespace(messages=AsyncMessages(True))

    async def close(self):
        STATS["closed"] = STATS.get("closed", 0) + 1


anthropic = types.ModuleType("anthropic")
anthropic.Anthropic, anthropic.AsyncAnthropic = Anthropic, AsyncAnthropic
anthropic.BadRequestError, anthropic.APIError = BadRequestError, Exception
sys.modules["anthropic"] = anthropic

# ---------- fake IPython.display ----------
SHOWN = []
ipd = types.ModuleType("IPython.display")
ipd.Audio = lambda data, rate=None: SHOWN.append(("audio", len(data), rate)) or "audio"
ipd.HTML = lambda s: s
ipd.display = lambda obj: None
ipy = types.ModuleType("IPython")
ipy.display = ipd
sys.modules["IPython"], sys.modules["IPython.display"] = ipy, ipd

import subprocess
subprocess.run = lambda *a, **k: None
os.environ["GRADIUM_API_KEY"], os.environ["ANTHROPIC_API_KEY"] = "gsk_test", "sk-test"

# ---------- run every cell in one namespace, in a scratch folder ----------
work = tempfile.mkdtemp()
os.chdir(work)
G = {"__name__": "__main__"}
start = time.time()
if FAULT:  # a failed turn is tried again by the next cell: one more part
    k = next(i for i, (kind, src) in enumerate(CELLS) if src.startswith("# 14d."))
    CELLS = CELLS[:k + 1] + [["code", "# 14f. The interview, carried on (one more part)\ninterview_part()"]] + CELLS[k + 1:]
for i, (kind, src) in enumerate(CELLS):
    if kind != "code":
        continue
    for a, b in FAST.items():
        src = src.replace(a, b)
    print(f"\n==================== cell {i} ====================")
    exec(compile(src, f"<cell {i}>", "exec"), G)

print("\n==================== checks ====================")
print("stats", STATS, "audio shown", len(SHOWN), "seconds", round(time.time() - start, 1))
assert os.path.exists("interview_twin_session.wav") and os.path.exists("interview_report.md")
T = G["TURNS"]
assert len(T) >= 2 and T[-1]["reply"]["tag"] in ("END", "NEXT", "FOLLOW")
assert G["FALLBACKS"]["on"] is False, "the async TypeError must switch fallbacks off"
assert all(t["heard"]["request_id"].startswith("stt-") for t in T)
assert all(t["reply"]["request_id"].startswith("tts-") for t in T)
assert all(len(t["heard"]["steps"]) > 10 for t in T)
print("speech_end / pauses of turn 1:", T[0]["answer"]["speech_end"], T[0]["answer"]["pauses"])
print("tech_say:", G["tech_say"]("Why is lm_head.weight tied to wte.weight in model.py? torch.compile() vs eager, 10K QPS, GELU and ONNX."))
print("spoken:", T[0]["reply"]["spoken"])
for t in T:
    print(t["n"], t["qid"], t["reply"]["tag"], {k: (round(v, 2) if isinstance(v, float) else v) for k, v in t["judge"].items() if k != "pause"})
print("chunks:", [(c["id"], c["path"], c["start"], c["end"], c["symbol"]) for c in G["CODE_CHUNKS"]][:40])
cut = [t for t in T if t["heard"].get("cut_in")]
for t in T:
    print("turn", t["n"], "cut_in", t["heard"].get("cut_in"), "| asked:", t["asked"][:70], "| heard:", t["heard"]["commit"]["text"])
assert len(cut) == 1 and cut[0]["n"] == 3, "the candidate's cut-in was not detected"
assert cut[0]["reply"]["tag"] == "CLARIFY" and cut[0]["heard"]["commit"]["text"].startswith("Sorry")
assert len(cut[0]["asked"].split()) < len(T[1]["reply"]["text"].split()), "the reply was not cut short"
assert any("[the candidate cut in here]" in m["content"] for m in G["INTERVIEW"]["state"]["history"])
print("peak Gradium sessions:", ACTIVE["peak"], "open now:", ACTIVE["n"])
assert ACTIVE["peak"] <= 2 and ACTIVE["n"] == 0
assert all(t["reply"]["tag"] != "WAIT" and t["reply"]["text"].strip() for t in T), "the interviewer said nothing"
assert FS["fired"] or not FAULT, f"the fault {FAULT} never happened"
print("fault", FAULT or "none", "spin", SPIN, "| replies:", [(t["n"], t["reply"]["tag"], t["reply"]["reused"]) for t in T])
print("ALL OK")

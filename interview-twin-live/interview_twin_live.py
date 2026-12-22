"""Interview Twin, live: a spoken practice interview through your microphone and speakers.

It reads your resume and the GitHub projects it links to, plans questions for the role, asks them out loud with a
Gradium voice, listens to your answers with Gradium streaming speech-to-text, waits through your thinking pauses,
and replies quickly with Claude. At the end it writes a coach's report.

    python interview_twin_live.py            (asks for your role, and opens a window to choose your resume)
    python interview_twin_live.py --role "ML Engineer" --resume C:\\path\\to\\resume.pdf

Keys: GRADIUM_API_KEY and ANTHROPIC_API_KEY. If one is not set, the app asks for it (each character shows as *).
"""
import argparse
import ast
import asyncio
import base64
import bisect
import contextlib

import difflib
import getpass
import io
import json
import math
import os
import queue
import re
import sys
import threading
import time
import unicodedata
import wave
import zipfile
from collections import Counter, defaultdict, deque

import aiohttp
import anthropic
import gradium
import numpy as np
import requests
import sounddevice as sd

from speakable import speakable

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def load_project_env():
    """Load KEY=VALUE entries from .env without overriding environment variables already set in PowerShell."""
    candidates = (
        os.path.join(os.path.dirname(__file__), "..", ".env"),
        os.path.join(os.path.dirname(__file__), ".env"),
    )
    for path in candidates:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                name = name.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if name and name not in os.environ:
                    os.environ[name] = value
        break


load_project_env()

API = "https://api.gradium.ai/api"
RATE = 48000      # Gradium text-to-speech audio: 48 kHz, 16-bit, mono
STT_RATE = 24000  # Gradium speech-to-text: 24 kHz, 16-bit, mono
MODEL = "claude-opus-5-5"
HERE = os.path.dirname(os.path.abspath(__file__))

ROLES = {
    "Software Engineer": "data structures and algorithms with time and space complexity, system design (APIs, databases, "
                         "caching, queues, scaling), concurrency, debugging, testing and code review",
    "Backend Engineer": "API design, databases and indexing, transactions, caching, message queues, reliability, "
                        "observability and scaling",
    "ML Engineer": "training pipelines, data quality and leakage, evaluation metrics, model serving and latency, "
                   "GPU memory and throughput, monitoring and drift, experiment tracking",
    "AI Scientist": "research design and ablations, statistics and significance, optimization and generalization, "
                    "attention and transformers, scaling laws, evaluating language models, reading papers critically",
    "Data Scientist": "statistics, experiment design and A/B tests, SQL, feature engineering, model choice and "
                      "validation, explaining results to people who are not experts",
}

SAMPLE_RESUME = """# Kavya Iyer
ML Engineer, Bengaluru. kavya.iyer@example.com. (A sample resume: Kavya is fictional.)

## Summary
ML engineer with 3 years of experience training and serving transformer models, from data pipelines to GPU serving.

## Experience
ML Engineer, Lumen Health AI (2024 to now)
- Built a PyTorch training pipeline for clinical-note classifiers on 4 A100 GPUs with mixed precision and gradient accumulation; training time fell from 14 hours to 5 hours.
- Served a distilled BERT model behind FastAPI with ONNX Runtime; p95 latency fell from 220 ms to 60 ms at 300 requests per second.
- Added data-drift monitoring with weekly PSI reports, and caught a label leak that had inflated validation F1 from 0.81 to 0.93.

Software Engineer, Finlytics (2022 to 2024)
- Wrote Python ETL jobs on Airflow and PostgreSQL that load 40 million rows a day.
- Cut a fraud model's false positives by 18% with better features and threshold tuning.

## Projects
- Character-level GPT, studied and extended from nanoGPT (github.com/karpathy/nanoGPT): trained the 10.7M-parameter Shakespeare model on one GPU, compared flash attention with the manual attention path, and tried weight tying and learning-rate warmup.
- Autograd engine, rebuilt from micrograd (github.com/karpathy/micrograd): reverse-mode autodiff with a topological sort, with tanh and ReLU gradients checked against PyTorch.

## Skills
Python, PyTorch, NumPy, Hugging Face Transformers, ONNX Runtime, FastAPI, Docker, Kubernetes, Airflow, PostgreSQL, Weights & Biases

## Education
B.Tech in Computer Science, 2022
"""


def say_line(text=""):
    print(text, flush=True)


# ------------------------------------------------------------------------------------------------ keys and clients
def clipboard_text():
    """The text on the Windows clipboard ("" if there is none, or this is not Windows)."""
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.OpenClipboard.argtypes, user32.GetClipboardData.argtypes = [wintypes.HWND], [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wintypes.HGLOBAL], ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        pointer = kernel32.GlobalLock(handle) if handle else None
        if not pointer:
            return ""
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def read_secret(prompt):
    """A key typed or pasted at a prompt. Each character shows as *, so you can see that a paste arrived. Some
    terminals pass Ctrl+V to the program as a key instead of pasting: then the key comes from the clipboard."""
    if os.name != "nt" or not sys.stdin.isatty():
        return getpass.getpass(prompt)
    import msvcrt
    sys.stdout.write(prompt)
    sys.stdout.flush()
    chars = []
    while True:
        c = msvcrt.getwch()
        if c == "\r" or (c == "\n" and chars):
            break
        if c == "\x03":
            sys.stdout.write("\n")
            raise KeyboardInterrupt
        if c in ("\x00", "\xe0"):  # an arrow or function key: its second code follows
            msvcrt.getwch()
            continue
        if c == "\x08":  # Backspace
            if chars:
                chars.pop()
                sys.stdout.write("\b \b")
                sys.stdout.flush()
            continue
        if c == "\x16":  # Ctrl+V reached the program instead of pasting: paste from the clipboard
            try:
                pasted = [ch for ch in clipboard_text().strip() if ch >= " "]
            except Exception:
                pasted = []
            chars.extend(pasted)
            sys.stdout.write("*" * len(pasted))
            sys.stdout.flush()
            continue
        if c < " ":  # any other control key, or the end of the line before
            continue
        chars.append(c)
        sys.stdout.write("*")
        sys.stdout.flush()
    sys.stdout.write("\n")
    sys.stdout.flush()
    return "".join(chars)


def gradium_key_problem(key):
    """Why Gradium refuses this key, or None (also when it cannot be checked now: the next call will say)."""
    if any(ch.isspace() or ch < " " for ch in key):
        return "it has spaces or hidden characters in it"
    try:
        r = requests.request("GET", API + "/voices/", headers={"x-api-key": key}, params={"limit": 1}, timeout=20)
    except Exception:
        return None
    if r.status_code in (401, 403):
        return f"Gradium says it is invalid or expired (HTTP {r.status_code})"
    return None


def anthropic_key_problem(key):
    """Why Anthropic refuses this key, or None (also when it cannot be checked now)."""
    if any(ch.isspace() or ch < " " for ch in key):
        return "it has spaces or hidden characters in it"
    refused = tuple(e for e in (getattr(anthropic, "AuthenticationError", None),
                                getattr(anthropic, "PermissionDeniedError", None)) if e)
    try:
        anthropic.Anthropic(api_key=key, max_retries=0, timeout=20).models.list(limit=1)
    except refused as e:
        return f"Anthropic says it is invalid (HTTP {getattr(e, 'status_code', '?')})"
    except Exception:
        return None
    return None


def key_from_env_or_ask(name, label, problem=None):
    """The key in the environment variable `name`, or one typed or pasted now. problem(key) says why a key is
    refused (None when it works): a refused key is asked for again, 3 times at most, before anything else starts."""
    value = os.environ.get(name, "").strip()
    why = problem(value) if value and problem else None
    if value and not why:
        return value
    if why:
        say_line(f"{name} is set, but {why}.")
    for _ in range(3):
        value = read_secret(f"{label} (each character shows as *; paste with Ctrl+V or a right-click; or set "
                            f"{name} first): ").strip()
        if not value:
            sys.exit(f"No {label}: set {name} and run again.")
        why = problem(value) if problem else None
        if not why:
            say_line(f"   {len(value)} characters received. The key works.")
            os.environ[name] = value  # for this run only
            return value
        say_line(f"   {len(value)} characters received, but {why}. Copy the key again and paste it here.")
    sys.exit(f"{label} was refused 3 times. Check it in your {label.split()[0]} account, then run again.")


# ------------------------------------------------------------------------------------------------ Gradium REST helpers
def https_proxy(host):
    """The HTTPS proxy this computer is set to use for `host`, if any."""
    import urllib.request
    if urllib.request.proxy_bypass(host):
        return None
    return urllib.request.getproxies().get("https")


class ProxyAwareGradiumClient(gradium.client.GradiumClient):
    """Gradium's client, with its WebSockets sent through the computer's HTTPS proxy when there is one.
    Its HTTP library does not use the proxy for WebSockets on its own, so behind a proxy they time out."""

    def ws(self, session, route):
        import urllib.parse
        url = urllib.parse.urljoin(self._base_url, route).replace("http", "ws")
        proxy = https_proxy(urllib.parse.urlparse(url).hostname)
        return session.ws_connect(url, proxy=proxy) if proxy else session.ws_connect(url)


class Gradium:
    def __init__(self, key):
        self.headers = {"x-api-key": key}
        self.client = ProxyAwareGradiumClient(api_key=key)

    def call(self, method, path, retries=2, **kwargs):
        """Call the Gradium REST API. Retry on network errors, 429, 5xx and the plan's limit of sessions at once."""
        kwargs.setdefault("timeout", 90)
        last = ""
        for attempt in range(retries + 1):
            try:
                r = requests.request(method, API + path, headers=self.headers, **kwargs)
            except requests.RequestException as e:
                last = f"network error: {e}"
            else:
                if r.ok:
                    return r
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code not in (429, 500, 502, 503, 504) and "Concurrency limit" not in r.text:
                    break
            time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Gradium {method} {path} failed. {last}")


def keywords(terms, limit=480):
    """Single-word keywords with and without accents and capitals, for Gradium keyword boosting (500 at most)."""
    strip = lambda s: "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    out = []
    for term in terms:
        for token in term.split():
            for v in (token, token.lower(), strip(token), strip(token).lower()):
                if v not in out and len(out) < limit:
                    out.append(v)
    return out


def pick_voice(g, preferred):
    voices = g.call("GET", "/voices/", params={"include_catalog": "true", "limit": 500}).json()
    if isinstance(voices, dict):
        voices = voices.get("voices") or voices.get("items") or []
    english = [v for v in voices if str(v.get("language", "")).lower().startswith("en")]
    by_name = {v["name"]: v["uid"] for v in english}
    for name in preferred:
        if name in by_name:
            return name, by_name[name]
    return english[0]["name"], english[0]["uid"]


SAY_FIRST = {  # rewritten before the speakable-script rules, which would otherwise spell these out
    "GELU": "Jeh-loo", "ONNX": "Onyx", "FAISS": "Face", "YAML": "Yamel", "QLoRA": "Q Lora", "W&B": "Weights and Biases",
    "C++": "C plus plus", "C#": "C sharp", "__init__": "dunder init", "kwargs": "keyword args", "PSI": "P S I",
    "BERT": "Bert", "RoBERTa": "Roberta", "LLaMA": "Llama", "NaN": "nan",
}
LEXICON = {  # Gradium pronunciation dictionary: words the speakable-script rules leave as they are
    "PyTorch": "Pie-torch", "NumPy": "Num-pie", "SciPy": "Sigh-pie", "nanoGPT": "nano G P T", "minGPT": "min G P T",
    "micrograd": "micro-grad", "tanh": "tanch", "logits": "lodge-its", "ReLU": "Ray-loo", "SiLU": "Sigh-loo",
    "kubectl": "cube-control", "nginx": "engine-X", "Kubernetes": "Koo-ber-net-eez", "wandb": "weights and biases",
    "regex": "rej-ex", "stdout": "standard out", "PostgreSQL": "Post-gres Q L", "Postgres": "Post-gres",
    "FastAPI": "Fast A P I", "LayerNorm": "Layer Norm", "softmax": "soft-max", "GitHub": "Git-hub", "Airflow": "Air-flow",
}
TECH_WORDS = ["softmax", "backprop", "autograd", "layernorm", "LayerNorm", "dropout", "tokenizer", "embeddings",
              "logits", "overfitting", "regularization", "quantization", "distillation", "throughput", "latency",
              "PyTorch", "NumPy", "CUDA", "GPU", "GPUs", "transformer", "transformers", "attention", "gradient",
              "gradients", "optimizer", "AdamW", "ReLU", "GELU", "tanh", "Kubernetes", "Docker", "Redis", "Kafka",
              "PostgreSQL", "SQL", "API", "APIs", "p95", "p99", "F1", "BERT", "GPT", "LoRA", "ONNX", "FastAPI"]


def respell(text):
    for k in sorted(LEXICON, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(k)}(?![\w-])", LEXICON[k], text)
    return text


def pronunciation_dictionary(g, name="Interview Twin technical words"):
    rules = [{"original": k, "rewrite": v, "case_sensitive": True} for k, v in LEXICON.items()]
    try:
        for d in g.call("GET", "/pronunciations/").json():
            if d.get("name") == name and len(d.get("rules", [])) == len(rules):
                return d["uid"]
    except (RuntimeError, ValueError, TypeError, AttributeError):
        pass
    body = {"name": name, "description": "Technical words that voices often get wrong in interviews",
            "language": "en", "rules": rules}
    return g.call("POST", "/pronunciations/", json=body).json()["uid"]


# ------------------------------------------------------------------------------------------------ resume and code
def read_resume(path):
    """Text of a PDF, Word or text resume, and the links hidden behind its words."""
    ext = os.path.splitext(path)[1].lower()
    links = []
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(path)
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        for page in reader.pages:
            for annot in page.get("/Annots") or []:
                uri = (annot.get_object().get("/A") or {}).get("/URI")
                if uri:
                    links.append(str(uri))
    elif ext == ".docx":
        import docx
        d = docx.Document(path)
        text = "\n".join(p.text for p in d.paragraphs)
        links = [r.target_ref for r in d.part.rels.values() if "hyperlink" in r.reltype]
    else:
        text = open(path, encoding="utf-8", errors="replace").read()
    return text, links


GH_REPO = re.compile(r"github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]+)", re.I)
GH_USER = re.compile(r"github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})(?![\w/-])", re.I)
NOT_USERS = {"orgs", "topics", "features", "about", "sponsors", "settings", "marketplace", "collections", "login"}


def github_repos(text, links=(), max_repos=3):
    """GitHub projects named in the resume. With only a profile link, the person's most-starred own projects."""
    blob = "\n".join([text, *links])
    found = []
    for owner, repo in GH_REPO.findall(blob):
        repo = re.sub(r"\.git$", "", repo).strip(".")
        if owner.lower() not in NOT_USERS and repo and (owner, repo) not in found:
            found.append((owner, repo))
    if not found:
        for user in dict.fromkeys(GH_USER.findall(blob)):
            if user.lower() in NOT_USERS:
                continue
            try:
                r = requests.get(f"https://api.github.com/users/{user}/repos",
                                 params={"per_page": 100, "sort": "pushed"}, timeout=20)
                own = [x for x in r.json() if not x.get("fork")] if r.ok else []
            except (requests.RequestException, ValueError):
                own = []
            for x in sorted(own, key=lambda x: -x.get("stargazers_count", 0))[:max_repos]:
                found.append((user, x["name"]))
    return found[:max_repos]


def resume_chunks(text):
    chunks, section = [], "Top"
    for line in text.splitlines():
        s = line.strip().lstrip("•*-–# ").strip()
        if not s:
            continue
        if line.lstrip().startswith("#") and chunks or (len(s) < 40 and (s.isupper() or s.endswith(":"))):
            section = s.rstrip(":")
            continue
        chunks.append({"id": f"R{len(chunks) + 1}", "kind": "resume", "section": section, "text": s})
    return chunks


CODE_EXT = {".py": "python", ".ipynb": "notebook", ".js": "javascript", ".jsx": "javascript", ".ts": "typescript",
            ".tsx": "typescript", ".go": "go", ".java": "java", ".kt": "kotlin", ".rs": "rust", ".c": "c", ".h": "c",
            ".cc": "c++", ".cpp": "c++", ".hpp": "c++", ".cs": "c#", ".rb": "ruby", ".swift": "swift",
            ".scala": "scala", ".sql": "sql", ".sh": "shell", ".md": "markdown", ".rst": "text",
            ".yaml": "yaml", ".yml": "yaml", ".toml": "toml"}
SKIP_DIRS = {".git", ".github", "node_modules", "venv", ".venv", "env", "dist", "build", "__pycache__",
             "site-packages", "vendor", "third_party", "data", "datasets", "assets", "images", "img", "checkpoints"}
MAX_ZIP_MB, MAX_FILE_KB, MAX_FILES, WINDOW = 40, 200, 400, 50


def download_repo(owner, repo):
    url = f"https://github.com/{owner}/{repo}/archive/HEAD.zip"  # no GitHub API call, so no rate limit
    with requests.get(url, stream=True, timeout=60) as r:
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        data = bytearray()
        for part in r.iter_content(1 << 16):
            data += part
            if len(data) > MAX_ZIP_MB * 1e6:
                raise RuntimeError(f"the project is bigger than {MAX_ZIP_MB} MB")
    return zipfile.ZipFile(io.BytesIO(bytes(data)))


def windows(lines, start=1, size=WINDOW):
    out, i = [], 0
    while i < len(lines):
        j = min(i + size, len(lines))
        if j < len(lines):
            blank = [k for k in range(i + size // 2, j) if not lines[k].strip()]
            if blank:
                j = blank[-1] + 1
        out.append((start + i, start + j - 1, "\n".join(lines[i:j])))
        i = j
    return out


def python_pieces(src):
    lines = src.splitlines()
    tree = ast.parse(src)
    first = lambda n: n.decorator_list[0].lineno if n.decorator_list else n.lineno
    spans, covered = [], set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            a, b = first(node), node.end_lineno
            methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))] \
                if isinstance(node, ast.ClassDef) else []
            if methods and b - a > 80:
                spans.append((a, first(methods[0]) - 1, node.name))
                spans += [(first(m), m.end_lineno, f"{node.name}.{m.name}") for m in methods]
            else:
                spans.append((a, b, node.name))
            covered.update(range(a, b + 1))
    out = []
    for a, b, name in spans:
        if b - a + 1 > 120:
            out += [(s, e, name, t) for s, e, t in windows(lines[a - 1:b], a)]
        elif b >= a:
            out.append((a, b, name, "\n".join(lines[a - 1:b])))
    run = []
    for k in range(1, len(lines) + 2):
        if k <= len(lines) and k not in covered:
            run.append(k)
            continue
        if run and sum(1 for i in run if lines[i - 1].strip()) >= 3:
            out += [(s, e, "", t) for s, e, t in windows([lines[i - 1] for i in run], run[0])]
        run = []
    return sorted(out)


def markdown_pieces(src):
    lines = src.splitlines()
    heads = [i for i, l in enumerate(lines) if re.match(r"#{1,4} ", l)]
    bounds = sorted(set([0] + heads + [len(lines)]))
    out = []
    for a, b in zip(bounds, bounds[1:]):
        title = lines[a].lstrip("# ").strip() if a in heads else ""
        out += [(s, e, title, t) for s, e, t in windows(lines[a:b], a + 1, 60)]
    return out


def notebook_source(raw):
    cells = [c.get("source", "") for c in json.loads(raw).get("cells", []) if c.get("cell_type") == "code"]
    return "\n\n".join(f"# [cell {i + 1}]\n" + ("".join(s) if isinstance(s, list) else s) for i, s in enumerate(cells))


def repo_chunks(owner, repo):
    z = download_repo(owner, repo)
    files = []
    for name in z.namelist():
        path = name.split("/", 1)[1] if "/" in name else name
        ext = os.path.splitext(path)[1].lower()
        if not path or name.endswith("/") or ext not in CODE_EXT:
            continue
        if any(p in SKIP_DIRS for p in path.lower().split("/")[:-1]) or z.getinfo(name).file_size > MAX_FILE_KB * 1000:
            continue
        files.append((path, name, ext))
    chunks = []
    for path, name, ext in sorted(files)[:MAX_FILES]:
        raw = z.read(name).decode("utf-8", errors="replace")
        try:
            if ext == ".ipynb":
                raw = notebook_source(raw)
            pieces = python_pieces(raw) if ext == ".py" else markdown_pieces(raw) if ext in (".md", ".rst") \
                else [(s, e, "", t) for s, e, t in windows(raw.splitlines())]
        except (SyntaxError, ValueError):
            pieces = [(s, e, "", t) for s, e, t in windows(raw.splitlines())]
        for s, e, sym, t in pieces:
            if t.strip():
                chunks.append({"id": "", "kind": "code", "repo": f"{owner}/{repo}", "path": path, "start": s,
                               "end": e, "symbol": sym, "lang": CODE_EXT[ext], "text": t[:4000]})
    return chunks


STOP = set("the a an and or of to in on for with is are was were be been it this that as at by from we i you he she "
           "they our your my not no but if then else so do does did can could would should will just into than also "
           "self def return import none true false".split())


def code_tokens(text):
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9]*|\d+", text):
        out.append(w.lower())
        parts = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", w)
        if len(parts) > 1:
            out += [p.lower() for p in parts]
    return [t for t in out if len(t) > 1 and t not in STOP]


class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs, self.k1, self.b = docs, k1, b
        self.tf = [Counter(code_tokens(" ".join([d.get("path", ""), d.get("symbol", ""), d.get("section", ""),
                                                 d["text"]]))) for d in docs]
        self.len = np.array([sum(t.values()) for t in self.tf], dtype=float)
        self.avg = float(self.len.mean()) if len(docs) else 1.0
        df = Counter(w for t in self.tf for w in t)
        self.idf = {w: math.log(1 + (len(docs) - f + 0.5) / (f + 0.5)) for w, f in df.items()}
        self.post = defaultdict(list)
        for i, t in enumerate(self.tf):
            for w, f in t.items():
                self.post[w].append((i, f))

    def search(self, query, k=5, kind=None, repos=None):
        scores = np.zeros(len(self.docs))
        for w in set(code_tokens(query)):
            for i, f in self.post.get(w, ()):
                scores[i] += self.idf[w] * f * (self.k1 + 1) / (
                    f + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
        hits = []
        for i in np.argsort(-scores):
            if scores[i] <= 0 or len(hits) >= k:
                break
            d = self.docs[i]
            if (kind and d["kind"] != kind) or (repos and d.get("repo") not in repos):
                continue
            hits.append(d)
        return hits


class Knowledge:
    """The resume and the code of its GitHub projects, cut into chunks and searchable."""

    def __init__(self, resume_text, links, use_github=True):
        self.resume_text = resume_text
        self.resume = resume_chunks(resume_text)
        self.code, self.repos = [], {}
        for owner, repo in (github_repos(resume_text, links) if use_github else []):
            try:
                cs = repo_chunks(owner, repo)
            except (RuntimeError, requests.RequestException, zipfile.BadZipFile) as e:
                say_line(f"   could not read github.com/{owner}/{repo}: {e}")
                continue
            self.code += cs
            self.repos[f"{owner}/{repo}"] = len({c["path"] for c in cs})
            say_line(f"   github.com/{owner}/{repo}: {self.repos[f'{owner}/{repo}']} files, {len(cs)} chunks")
        for i, c in enumerate(self.code, 1):
            c["id"] = f"C{i}"
        self.by_id = {c["id"]: c for c in self.resume + self.code}
        self.index = BM25(self.resume + self.code)
        self.search = self.index.search

    @staticmethod
    def where(c):
        if c["kind"] == "resume":
            return f"resume, {c['section']}"
        return f"{c['repo']} {c['path']} lines {c['start']}-{c['end']}" + (f" ({c['symbol']})" if c["symbol"] else "")

    def repo_map(self, repo, limit=2500):
        syms = defaultdict(list)
        for c in self.code:
            if c["repo"] == repo:
                syms[c["path"]] += [c["symbol"]] if c["symbol"] and c["symbol"] not in syms[c["path"]] else []
        return "\n".join(f"{p}: {', '.join(s[:12])}" if s else p for p, s in syms.items())[:limit]

    def code_context(self, repo, budget=14000):
        name = repo.split("/")[1].lower()
        queries = [c["text"] for c in self.resume if name in c["text"].lower()] or [name]
        queries += ["model forward pass", "training loop loss optimizer step", "main entry point"]
        picked = [c for c in self.code if c["repo"] == repo and c["path"].lower().startswith("readme")][:1]
        for q in queries:
            picked += [c for c in self.search(q, k=4, kind="code", repos=[repo]) if c not in picked]
        out, used = [f"### Project github.com/{repo}\nFiles and the functions in them:\n{self.repo_map(repo)}\n"], 0
        for c in picked:
            piece = f"[{c['id']}] {self.where(c)}\n{c['text'][:1800]}\n"
            if used + len(piece) > budget:
                break
            out.append(piece)
            used += len(piece)
        return "\n".join(out)

    def boost_terms(self):
        terms = []
        for w in re.findall(r"[A-Za-z][A-Za-z0-9+#.\-]*[A-Za-z0-9+#]", self.resume_text):
            w = w.rstrip(".")
            if re.search(r"[a-z][A-Z]|[A-Z]{2,}|\d", w) or w in LEXICON:
                terms.append(w)
        terms += [r.split("/")[1] for r in self.repos] + TECH_WORDS
        for c in self.code:
            terms += [p for p in re.findall(r"[A-Z][a-z]{3,}", c["symbol"]) if p.lower() not in STOP]
        return keywords(list(dict.fromkeys(terms)))


# ------------------------------------------------------------------------------------------------ Claude
FALLBACKS = {"on": True}  # Anthropic's server-side refusal fallback, switched off if this account does not have it


def ask_claude(claude, system, user, schema=None, effort="low", max_tokens=8000):
    """One Claude request. Returns the text, or the parsed JSON when a schema is given."""
    oc = {"effort": effort}
    if schema:
        oc["format"] = {"type": "json_schema", "schema": schema}
    kwargs = dict(model=MODEL, max_tokens=max_tokens, system=system, output_config=oc,
                  messages=[{"role": "user", "content": user}])
    resp = None
    if FALLBACKS["on"]:
        try:
            resp = claude.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except (anthropic.BadRequestError, TypeError):
            FALLBACKS["on"] = False
    if resp is None:
        resp = claude.messages.create(**kwargs)
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request.")
    text = "".join(b.text for b in resp.content if b.type == "text")
    return json.loads(text) if schema else text


PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "candidate": {"type": "string"},
        "questions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "kind": {"type": "string", "enum": ["warmup", "role", "code", "resume", "design"]},
                "question": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"}},
                "good_answer": {"type": "array", "items": {"type": "string"}},
                "follow_up": {"type": "string"},
            },
            "required": ["id", "kind", "question", "sources", "good_answer", "follow_up"],
            "additionalProperties": False}},
    },
    "required": ["candidate", "questions"],
    "additionalProperties": False,
}


def plan_interview(claude, kb, role, focus, n):
    prompt = f"""You plan a realistic spoken interview for a {role} role. The role's focus: {focus}.
Read the candidate's resume and the code from their GitHub projects, then write {n} questions, in this order:
1. warmup: one easy question about their background or a project on the resume.
2. role: two questions on the role's focus, tied to what the resume claims.
3. code: two questions about the actual code of their projects, grounded in the code chunks given. Ask why the code
   is written that way, what would break if something changed, a trade-off, or how they would extend it. Name files and
   functions the way a person says them aloud ("the forward method of the Block class in model dot py").
4. resume: one question that digs into a specific claim with a number on the resume.
If there is no code, ask design questions instead of code questions.

Every question is spoken aloud: one or two sentences, under 40 words, no symbols, no code formatting, no lists.
For each question: id ("q1" to "q{n}"), kind, the question, sources (the ids in square brackets of the resume
lines and code chunks it rests on), good_answer (three to five short points a strong answer covers), and follow_up
(one probing follow-up for a weak answer). "candidate" is two sentences about the candidate."""
    resume_lines = "\n".join(f"[{c['id']}] ({c['section']}) {c['text']}" for c in kb.resume)
    context = "\n\n".join(kb.code_context(repo) for repo in kb.repos) or "(no code: the resume links no GitHub projects)"
    plan = ask_claude(claude, prompt, f"Resume:\n{resume_lines}\n\nCode from the candidate's projects:\n{context}",
                      schema=PLAN_SCHEMA, effort="medium", max_tokens=16000)
    return plan["questions"][:n], plan["candidate"]


# ------------------------------------------------------------------------------------------------ microphone and speaker
INPUT_FORMATS = {8000: "pcm_8000", 16000: "pcm_16000", 22050: "pcm_22050", 24000: "pcm", 44100: "pcm_44100",
                 48000: "pcm_48000"}


def loudness(x):
    x = np.asarray(x, dtype=np.float64)
    return float(np.sqrt((x ** 2).mean())) if len(x) else 0.0


class Recording:
    """Audio kept with the time it was heard, so the interviewer and you can be mixed into one recording."""

    def __init__(self, rate):
        self.rate, self.runs, self.lock = rate, [], threading.Lock()

    def add(self, t_start, samples):
        with self.lock:
            run = self.runs[-1] if self.runs else None
            if run is None or abs(t_start - run["end"]) > 0.15:
                run = {"t": t_start, "end": t_start, "parts": []}
                self.runs.append(run)
            run["parts"].append(np.array(samples, dtype=np.int16))
            run["end"] += len(samples) / self.rate


def mix(recordings, rate=STT_RATE):
    """One track from several recordings, each piece placed at the time it was heard."""
    pieces = [(r["t"], resample(np.concatenate(r["parts"]), rec.rate, rate)) for rec in recordings for r in rec.runs]
    if not pieces:
        return np.zeros(0, dtype=np.int16)
    t0 = min(t for t, _ in pieces)
    out = np.zeros(max(int((t - t0) * rate) + len(x) for t, x in pieces) + 1)
    for t, x in pieces:
        i = int((t - t0) * rate)
        out[i:i + len(x)] += x
    return np.clip(out, -32768, 32767).astype(np.int16)


class Microphone:
    """Your microphone, in 80 ms chunks, kept while it is listening (the whole interview, the interviewer's turns too)."""

    def __init__(self, device=None):
        self.device, self.rate = device, None
        for rate in (24000, 48000, 16000, 44100):
            try:
                sd.check_input_settings(device=device, samplerate=rate, channels=1, dtype="int16")
                self.rate = rate
                break
            except Exception:
                continue
        if self.rate is None:
            sys.exit("Your microphone does not take 16-bit mono audio at 16, 24, 44.1 or 48 kHz.")
        self.chunk = int(self.rate * 0.08)
        self.input_format = INPUT_FORMATS[self.rate]
        self.on, self.q, self.loop, self.stream = False, None, None, None
        self.floor = 300.0  # loudness under which a chunk counts as silence; measured by calibrate()
        self.wall = 0.0     # when the chunk last read was captured
        self.recording = None  # a Recording, during the interview

    def start(self, loop):
        self.loop, self.q = loop, asyncio.Queue()

        def callback(indata, frames, t, status):
            if self.on:
                now, data = time.perf_counter(), bytes(indata)
                if self.recording is not None:
                    self.recording.add(now - frames / self.rate, np.frombuffer(data, dtype=np.int16))
                loop.call_soon_threadsafe(self.q.put_nowait, (now, data))

        self.stream = sd.RawInputStream(samplerate=self.rate, channels=1, dtype="int16", blocksize=self.chunk,
                                        device=self.device, callback=callback)
        self.stream.start()

    def listen(self):
        while not self.q.empty():
            self.q.get_nowait()
        self.on = True

    def pause(self):
        self.on = False

    async def read(self):
        self.wall, chunk = await self.q.get()
        return chunk

    @staticmethod
    def loudness(chunk):
        return loudness(np.frombuffer(chunk, dtype=np.int16))

    async def _levels(self, seconds):
        self.listen()
        levels, end = [], time.perf_counter() + seconds
        while time.perf_counter() < end:
            levels.append(self.loudness(await self.read()))
        self.pause()
        return levels

    async def calibrate(self, ask):
        """Measure the room's quiet and your voice, and set the loudness that separates the two."""
        ask("Stay quiet for a moment while I measure the room...")
        quiet = float(np.median(await self._levels(1.5)) or 1.0)
        ask('Now say, at your normal interview volume: "I am ready for my interview."')
        voice = float(np.percentile(await self._levels(4.0), 90))
        for _ in range(2):  # perhaps you spoke a moment too late: ask again before giving up
            if voice >= 5:
                break
            ask('   I did not hear anything. Say it now: "I am ready for my interview."')
            voice = float(np.percentile(await self._levels(4.0), 90))
        if voice < 5:  # pure silence: Windows is not letting this program hear the microphone
            sys.exit("\nThe microphone gave only silence, so the interview cannot hear you. In Windows Settings > "
                     "Privacy & security > Microphone, turn on access for the app you started this from (a terminal "
                     "inside another app, such as Claude, needs that app's permission), check the microphone is not "
                     "muted, then run again. To test it: python interview_twin_live.py --mic-test")
        if voice < 4 * quiet or voice < 40:
            self.floor = max(60.0, 4 * quiet)
            ask("   I could barely hear you. Check that the microphone is not muted and that Windows lets apps use it "
                "(Settings > Privacy & security > Microphone), or choose another with --input-device.")
        else:
            self.floor = max(30.0, min(0.25 * voice, math.sqrt(max(quiet, 1.0) * voice)))
        return quiet, voice

    def close(self):
        if self.stream:
            self.stream.stop()
            self.stream.close()


class Speaker:
    """Plays audio as it arrives from Gradium, on a background thread, in 40 ms blocks so it can stop at once."""
    BLOCK_S = 0.04
    PRE_SILENCE_S = 0.24  # silent lead-in after idle so Windows/hardware audio wakes up before the first phoneme

    def __init__(self, device=None, src_rate=RATE):
        self.src_rate, self.rate = src_rate, None
        for rate in (src_rate, 48000, 44100, 24000):
            try:
                sd.check_output_settings(device=device, samplerate=rate, channels=1, dtype="int16")
                self.rate = rate
                break
            except Exception:
                continue
        if self.rate is None:
            sys.exit("Your speakers do not take 16-bit mono audio at 24, 44.1 or 48 kHz.")
        self.stream = sd.RawOutputStream(samplerate=self.rate, channels=1, dtype="int16", device=device)
        self.stream.start()
        self.latency = float(self.stream.latency)
        self.q, self.busy, self.epoch, self.lock = queue.Queue(), threading.Event(), 0, threading.Lock()
        self.levels = deque(maxlen=3000)  # (when a block is heard, its loudness): what the microphone may echo
        self.heard_until, self.written, self.first_heard = 0.0, 0, None
        self.need_prime = True
        zeros = np.zeros(int(self.src_rate * self.BLOCK_S), dtype=np.int16)
        self._silence_bytes = (zeros if self.rate == self.src_rate else resample(zeros, self.src_rate, self.rate)).tobytes()
        self.recording = None  # a Recording, during the interview
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        n = int(self.src_rate * self.BLOCK_S)
        lead_blocks = max(1, round(self.PRE_SILENCE_S / self.BLOCK_S))
        while True:
            item = self.q.get()
            if item is None:
                return
            epoch, x = item
            with self.lock:
                if epoch != self.epoch:
                    continue
                prime = self.need_prime
                self.need_prime = False
            if prime:
                for _ in range(lead_blocks):
                    if epoch != self.epoch:
                        break
                    self.stream.write(self._silence_bytes)
            for i in range(0, len(x), n):
                if epoch != self.epoch:  # stopped: drop the rest
                    break
                blk = x[i:i + n]
                out = blk if self.rate == self.src_rate else resample(blk, self.src_rate, self.rate)
                self.stream.write(out.tobytes())
                heard = time.perf_counter() + self.latency  # the block plays once the buffer ahead of it has
                with self.lock:
                    if self.first_heard is None:
                        self.first_heard = heard - len(blk) / self.src_rate
                    self.levels.append((heard, loudness(blk)))
                    self.heard_until = heard
                    self.written += len(blk)
                if self.recording is not None:
                    self.recording.add(heard - len(blk) / self.src_rate, blk)
            if self.q.empty():
                self.busy.clear()

    def play(self, pcm_bytes):
        self.busy.set()
        self.q.put((self.epoch, np.frombuffer(pcm_bytes, dtype=np.int16)))

    def begin(self):
        """A new thing to say: count what is played from here."""
        with self.lock:
            self.written, self.first_heard, self.need_prime = 0, None, True

    def stop(self):
        """Stop talking now: drop everything not yet in the sound card's buffer (at most its latency is left)."""
        with self.lock:
            self.epoch += 1
            self.need_prime = True
        with contextlib.suppress(queue.Empty):
            while True:
                self.q.get_nowait()
        self.busy.clear()

    def playing(self):
        return self.busy.is_set() or not self.q.empty() or time.perf_counter() < self.heard_until

    def heard_s(self):
        """Seconds of audio you have heard since begin() (all of it once the sound card has played it)."""
        return max(0.0, self.written / self.src_rate - (self.latency if self.playing() else 0.0))

    def level_at(self, wall, before=0.5, after=0.1):
        """How loud the interviewer was around a moment: what the microphone could be hearing as echo."""
        with self.lock:
            items = list(self.levels)
        level = 0.0
        for t, v in reversed(items):
            if t < wall - before:
                break
            if t <= wall + after:
                level = max(level, v)
        return level

    async def drained(self):
        """Wait until everything sent has been played."""
        while self.playing():
            await asyncio.sleep(0.03)

    def close(self):
        self.q.put(None)
        self.stream.stop()
        self.stream.close()


def resample(x, src, dst):
    x = np.asarray(x, dtype=np.float64)
    if src == dst or len(x) == 0:
        return x.astype(np.int16)
    if dst < src:
        k = int(round(src / dst))
        if k > 1:
            x = np.convolve(x, np.ones(k) / k, mode="same")
    n = int(len(x) * dst / src)
    return np.interp(np.arange(n) * src / dst, np.arange(len(x)), x).astype(np.int16)


def to_wav(samples, rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.asarray(samples, dtype=np.int16).tobytes())
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ deciding when you are done
STT_DELAY = 6  # Gradium looks this many 80 ms frames ahead before writing words (6 to 56): low is fast
CHUNK_S = 0.08  # one microphone chunk, and one Gradium step
TURN = {"horizon": 2,     # which Gradium prediction to use: 0 is 0.5 s ahead, 1 is 1 s, 2 is 2 s, 3 is 3 s
        "draft": 0.35,    # above this, while quiet, Claude starts drafting (and judging) the reply
        "commit": 0.60,   # above this for `steps` steps in a row after a finished sentence, ask Claude's draft
        "steps": 3,
        "soft_wait": 1.2,  # a sentence with no full stop (speech-to-text often leaves it out): ask after this silence
        "ask_cap": 3.0,   # if Claude has not judged the answer after this much silence, end the turn anyway
        "open_wait": 4.5,  # silence that ends an answer whatever the words, unless...
        "think_wait": 9.0,  # ... Claude judged it unfinished, or it stops mid-sentence: then wait this long
        "max_answer": 240.0}  # an answer longer than this many seconds ends anyway
OPEN_ENDINGS = set("um uh er erm hmm so and but because like the a an to of which that then or if with for is was "
                   "in on as my our we i it its this these those than when where while since what how".split())


def words_of(text):
    return re.findall(r"[a-z0-9']+", text.lower())


def open_kind(text):
    """How the transcript ends: "hard" when it stops mid-sentence (a joining word, a filler, a trailing comma or
    "..."), "soft" when only the full stop is missing, "" when the sentence is finished."""
    t = text.strip()
    if not t:
        return ""
    w = words_of(t)
    if t.endswith(("...", ",", ";", ":", "-")):
        return "hard"
    if (w[-1] if w else "") in OPEN_ENDINGS:
        # "... and the reason is." can be a thinking pause that speech-to-text gave a full stop; "... with that."
        # is a finished sentence. With a full stop, Claude judges which; without one, keep waiting.
        return "soft" if t.endswith((".", "?", "!")) else "hard"
    return "" if t.endswith((".", "?", "!")) else "soft"


def ends_open(text):
    """True when the transcript stops mid-sentence, or has no full stop yet."""
    return open_kind(text) != ""


class TurnTaker:
    """Every 80 ms: are you still talking, pausing to think, or done?"""

    def __init__(self, cfg=TURN):
        self.cfg, self.high, self.drafted = cfg, 0, None

    def step(self, probs, text, silence_s, unfinished=False):
        """unfinished: Claude has judged these very words an unfinished answer (a thinking pause)."""
        c = self.cfg
        p = probs[c["horizon"]]
        self.high = self.high + 1 if p >= c["commit"] else 0
        if not text:
            return None
        if silence_s >= (c.get("think_wait", c["open_wait"]) if unfinished else c["open_wait"]):
            return "commit"
        if p >= c["draft"] and silence_s >= 0.24 and self.drafted != text:
            self.drafted = text
            return "draft"
        kind = open_kind(text)
        if self.high >= c["steps"] and (kind == "" or (kind == "soft" and silence_s >= c["soft_wait"])):
            return "ask"
        return None


async def close_quietly(cm):
    with contextlib.suppress(BaseException):
        await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=3.0)


async def open_stream(make, tries=4):
    """Open a Gradium WebSocket stream. If the plan's limit of sessions at once is reached, wait and retry. If this
    is cancelled half-way (a reply cut short while its voice connects), the connection is still closed: the plan
    allows only 2 sessions at once."""
    for attempt in range(tries):
        cm = make()
        try:
            return cm, await cm.__aenter__()
        except asyncio.CancelledError:
            asyncio.get_running_loop().create_task(close_quietly(cm))
            raise
        except Exception as e:
            with contextlib.suppress(Exception):
                await cm.__aexit__(None, None, None)
            if "Concurrency" not in str(e) or attempt == tries - 1:
                raise
            await asyncio.sleep(1.0 + attempt)


# ------------------------------------------------------------------------------------------------ your voice, or its echo?
BACKCHANNEL = set("mm mhm hmm uh um er erm huh ah oh yeah yes yep ok okay right sure".split())
LEVELS = [300, 450, 600, 800, 1000, 1300, 1800, 2500, 3500, 5000]  # cut-in levels the sound check chooses from
NO_VOICE_CUT_IN = 1e9  # the cut-in level when the microphone is muted while the interviewer plays: Enter only


def plain(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def content_word(word):
    """A word that carries meaning. Speech-to-text invents short function words ("the", "that", "of") out of
    noise and echo, so those never count as evidence that you are talking."""
    w = plain(word)
    return len(w) >= 3 and w not in STOP and w not in BACKCHANNEL


def is_echo(word, said):
    """True when a word heard while the interviewer talks is the interviewer's own word coming back through the
    microphone: the same word, or one that sounds alike, among the words it was saying around then."""
    w = plain(word)
    if not w or w in said:
        return True
    return len(w) >= 5 and any(s[:1] == w[:1] and difflib.SequenceMatcher(None, w, s).ratio() >= 0.8 for s in said)


def worst_window(levels, threshold, size=13):
    """The most chunks above `threshold` in any `size` chunks in a row (13 chunks is about one second)."""
    loud = [int(lv > threshold) for lv in levels]
    if len(loud) <= size:
        return sum(loud)
    run = sum(loud[:size])
    best = run
    for i in range(size, len(loud)):
        run += loud[i] - loud[i - size]
        best = max(best, run)
    return best


class BargeIn:
    """While the interviewer talks: are you talking over it?

    The laptop's echo canceller lets short bursts of the interviewer's voice through (measured on this laptop:
    up to 0.56 s long, sometimes louder than your own voice), and speech-to-text turns them into words. So a
    cut-in needs your voice held for most of a second: 8 of the last 13 chunks above the cut-in level, or 7 of
    13 together with a real word (not a filler or short function word) that is not the interviewer's own.
    Words alone never count. The sound check picks a level the echo reaches in at most 5 chunks of a second."""

    def __init__(self, threshold, gate):
        self.threshold, self.gate = threshold, gate  # with the interviewer audible, and without
        self.reset()

    def reset(self):
        self.loud, self.words = deque(maxlen=13), []

    def chunk(self, level, interviewer_audible):
        loud = level > (self.threshold if interviewer_audible else self.gate)
        self.loud.append(loud)
        return loud

    def word(self, start_s):
        self.words.append(start_s)

    def decide(self, now_s):
        loud = sum(self.loud)
        if loud >= 8:
            return "your voice, for most of a second"
        if loud >= 7 and any(s >= now_s - 1.5 for s in self.words):
            return "your voice and your words"
        return None


QUICK_ANSWERS = set("yes yeah yep no nope sure right okay ok correct exactly maybe".split())


def answer_level(lv):
    """The loudness a sound needs to count as your answer while the interviewer is quiet: a twelfth of your normal
    voice (550 for a 6,874 voice), so a TV or another person in the room is not taken for you."""
    return max(lv["gate"], 0.08 * float(lv.get("voice") or 0.0))


def default_levels(quiet, voice, floor):
    """Cut-in levels without a sound check. 1,000 is above all but 5 chunks a second of the echo measured on this
    laptop, and far below a normal voice (a soft voice may not reach it: Enter always interrupts)."""
    gate = max(150.0, 2 * floor, 4 * quiet)
    return {"gate": gate, "threshold": max(gate, 1000.0), "voice": float(voice), "source": "default"}


def talk_over_reach(over, level, gate):
    """In how many of 13 chunks (about a second) you typically reached `level` while talking over the interviewer:
    the median over the seconds in which you were talking. Not the best second, which an echo burst can make."""
    counts = [sum(v > level for v in over[i:i + 13]) for i in range(max(1, len(over) - 12))
              if sum(v > gate for v in over[i:i + 13]) >= 10]
    return float(np.median(counts)) if counts else 0.0


def estimate_echo_delay(echo):
    """From a sound check saved without it: about when the first echo burst came after the voice became audible."""
    k = next((i for i, v in enumerate(echo or []) if v > 150), None)
    return round(max(0.0, 0.08 * k - 0.02), 2) if k is not None else 0.0


def choose_levels(quiet, voice, floor, echo, over, after=None):
    """Cut-in levels from the sound check.

    echo: the microphone's loudness, chunk by chunk, while the interviewer's voice played and you were quiet.
    over: the same while you talked over it. after: the same just after it stopped, while you were still talking.
    The cut-in level is the lowest one that the echo reaches in at most 5 chunks of any second (a cut-in needs 8, or
    7 with a real word), checked against your voice while you talk over the interviewer. The same data always gives
    the same levels, whether the check is new or reused."""
    lv = default_levels(quiet, voice, floor)
    gate = lv["gate"]
    lv["echoes"] = max(echo or [0.0]) > gate  # the speakers reach the microphone (no earphones)
    # With echo about, never below 1,000 (or 0.3 of a soft voice): a burst plus an "mm-hmm" must not cut in.
    lowest = ((1000.0 if voice >= 3333 else float(max([c for c in LEVELS if c <= 0.3 * voice] or [LEVELS[0]])))
              if lv["echoes"] else gate)
    safe = [c for c in LEVELS if c >= lowest and worst_window(echo, c) <= 5] or [LEVELS[-1]]
    threshold = float(safe[0])
    fifth = float(max([c for c in LEVELS if c <= 0.2 * voice] or [LEVELS[0]]))
    if over and talk_over_reach(over, threshold, gate) >= 9:
        # The echo changes from moment to moment (a quiet check can be lucky), so go as high as your voice allows:
        # up to half of your voice while you talk over the interviewer.
        user = [v for v in over if v > threshold]
        typical = float(np.median(user)) if user else 0.0
        higher = [c for c in LEVELS if threshold <= c <= 0.5 * typical and talk_over_reach(over, c, gate) >= 9]
        threshold = float(higher[-1]) if higher else threshold
    else:  # not measured, or your voice did not come through clearly: stay well above the echo
        threshold = max(threshold, fifth)
    lv.update(threshold=threshold, source="sound check",
              echo_p98=round(float(np.percentile(echo, 98)), 1) if len(echo) else 0.0)
    if over:
        lv.update(over_p75=round(float(np.percentile(over, 75)), 1), over_p90=round(float(np.percentile(over, 90)), 1),
                  over_max=round(float(max(over)), 1))
        quiet_over = lv["over_p90"] < max(gate, 0.05 * voice)
        heard_after = after is not None and sum(v > 0.2 * voice for v in after) >= 2
        if quiet_over and not lv["echoes"] and after is not None and not heard_after:
            lv["not_heard"] = True  # nothing of you during part 2 nor just after it: perhaps you did not talk
        # Almost nothing of you came through while the interviewer played: the laptop's echo canceller mutes the
        # microphone while its speakers play (measured on the user's laptop: your voice 6,874, over it at most 186).
        # Taken as that even when you were not heard at all (not_heard: then you are only told how to check).
        lv["half_duplex"] = quiet_over
        if lv["half_duplex"]:  # your voice never comes through over it: only echo could reach any level
            lv["threshold"] = NO_VOICE_CUT_IN
        lv["over_reach"] = talk_over_reach(over, min(lv["threshold"], float(LEVELS[-1])), gate)
        lv["over_ok"] = not lv["half_duplex"] and lv["over_reach"] >= 8
    if lv["threshold"] < NO_VOICE_CUT_IN:
        lv["echo_worst"] = worst_window(echo, lv["threshold"])
    return lv


class DebugLog:
    """What the app heard and decided, one JSON object per line, to find out what went wrong."""

    def __init__(self, path):
        self.t0 = time.perf_counter()
        self.f = open(path, "w", encoding="utf-8") if path else None

    def __call__(self, event, **fields):
        if self.f is None:
            return
        rec = {"t": round(time.perf_counter() - self.t0, 3), "event": event}
        rec.update(fields)
        with contextlib.suppress(Exception):
            self.f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            self.f.flush()

    def close(self):
        if self.f:
            self.f.close()
            self.f = None


class StreamTrouble(Exception):
    pass


class Listener:
    """Gradium speech-to-text for the whole interview, on one stream that the microphone feeds without pause.

    The microphone loop never waits for the network: another task sends the audio. If Gradium stops answering (a
    stalled connection) or the stream closes, a new stream is opened and the audio it had not finished with is sent
    again, so what you say is not lost. Every 80 ms chunk is kept with its loudness and the interviewer's loudness at
    that moment, and every word with its start and stop time, so each turn can check that a word had your voice
    behind it."""

    STALL_S = 2.5  # no word from Gradium for this long while audio goes out: the stream has stalled

    def __init__(self, g, mic, speaker, boost, log):
        self.g, self.mic, self.speaker, self.boost, self.log = g, mic, speaker, boost, log
        self.pcm, self.walls, self.levels, self.voice = [], [], [], []
        self.words, self.steps = [], []
        self.sent, self.offset, self.progress = 0, 0, 0.0
        self.cm = self.stt = None
        self.gen, self.stream_no, self.request_id = 0, 0, ""
        self.last_msg, self.reopening, self.fatal = time.perf_counter(), False, None
        self.progress_wall = time.perf_counter()  # when Gradium's processed point last moved
        self.flush_q = []  # flush requests not answered yet: {'upto': chunks, 'fut': future, 'fid': id or None}
        self.flushes, self.next_fid = {}, 0
        self.dedupe_before, self.keep_text = 0.0, False
        self.changed, self.more_audio = asyncio.Event(), asyncio.Event()
        self.tasks, self.feeder_task, self.reader_task, self.reopen_task = [], None, None, None
        self.closed = False
        self.turn_chunk = self.turn_word = self.turn_step = 0  # where the next turn starts reading
        self.keys = []  # when you pressed Enter (chunk index): interrupt the interviewer, or end your answer now
        self.request_ids_all = []

    # ------------------------------------------------------------------ running
    async def start(self):
        self.mic.listen()  # before the stream opens: audio waits in the queue, nothing is lost
        self.tasks = [asyncio.create_task(self._pump()), asyncio.create_task(self._watchdog())]
        await self._open(0)

    async def close(self):
        self.closed = True  # no reconnect from now on
        if self.reopen_task and not self.reopen_task.done():
            self.reopen_task.cancel()  # a stream it is opening is closed by open_stream
            await asyncio.wait([self.reopen_task], timeout=1.5)
        for task in self.tasks + [self.feeder_task, self.reader_task]:
            if task:
                task.cancel()
        self.mic.pause()
        if self.cm is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.cm.__aexit__(None, None, None), timeout=2.0)

    async def _pump(self):
        """Microphone to memory, chunk by chunk. Never waits for anything but the microphone."""
        while True:
            chunk = await self.mic.read()
            wall = self.mic.wall
            self.pcm.append(chunk)
            self.walls.append(wall)
            self.levels.append(self.mic.loudness(chunk))
            self.voice.append(self.speaker.level_at(wall))
            self.more_audio.set()
            self.changed.set()

    async def _open(self, start):
        cfg = {"language": "en", "delay_in_frames": STT_DELAY}
        if self.boost:
            cfg["keywords"] = {"words": self.boost, "boost": 3}
        try:
            async with asyncio.timeout(20):  # a cancelled open still closes its connection (open_stream)
                cm, stt = await open_stream(lambda: self.g.client.stt_realtime(
                    model_name="default", input_format=self.mic.input_format, json_config=cfg, log_level="warning",
                    wait_for_ready_on_start=True))
        except TimeoutError:
            raise RuntimeError("Gradium's speech-to-text did not connect within 20 s") from None
        self.gen += 1
        self.stream_no += 1
        self.cm, self.stt = cm, stt
        self.offset = self.sent = start
        self.progress = start * CHUNK_S
        self.last_msg = self.progress_wall = time.perf_counter()
        self.request_id = (stt.ready or {}).get("request_id", "")
        self.request_ids_all.append(self.request_id)
        self.feeder_task = asyncio.create_task(self._feeder(stt, self.gen))
        self.reader_task = asyncio.create_task(self._reader(stt, self.gen))
        self.log("stt_open", stream=self.stream_no, request_id=self.request_id, from_chunk=start)

    async def _feeder(self, stt, gen):
        """Memory to Gradium, in order. A send that hangs means the connection has stalled."""
        while gen == self.gen:
            for req in [r for r in self.flush_q if r["fid"] is None and r["upto"] <= self.sent
                        and not r["fut"].done()]:
                self.next_fid += 1
                req["fid"] = self.next_fid
                self.flushes[req["fid"]] = req
                try:
                    await asyncio.wait_for(stt.send_flush(flush_id=req["fid"]), timeout=self.STALL_S)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self._trouble(gen, f"asking Gradium for its last words failed: {type(e).__name__}: {e}")
                    return
                if gen != self.gen:
                    return
            if self.sent >= len(self.pcm):
                self.more_audio.clear()
                if self.sent >= len(self.pcm):
                    await self.more_audio.wait()
                continue
            try:
                await asyncio.wait_for(stt.send_audio(self.pcm[self.sent]), timeout=self.STALL_S)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                self._trouble(gen, "sending audio to Gradium stalled")
                return
            except Exception as e:
                self._trouble(gen, f"sending audio failed: {type(e).__name__}: {e}")
                return
            if gen == self.gen:
                self.sent += 1

    async def _reader(self, stt, gen):
        try:
            async for msg in stream_messages(stt):
                if gen != self.gen:
                    return
                self.last_msg = time.perf_counter()
                self._on_message(msg)
        except asyncio.CancelledError:
            raise
        except StreamTrouble as e:
            self._trouble(gen, str(e))
            return
        except Exception as e:
            text = f"{type(e).__name__}: {e}"
            if re.search(r"(?i)auth|api key|unauthori|forbidden|credit|quota", text):
                self.fatal = RuntimeError(f"Gradium refused the speech-to-text stream: {text}")
                self.changed.set()
                return
            self._trouble(gen, f"Gradium error: {text}")
            return
        self._trouble(gen, "Gradium closed the stream")

    def _on_message(self, msg):
        kind = msg.get("type")
        base = self.offset * CHUNK_S
        if kind == "text":
            start = base + float(msg.get("start_s") or 0.0)
            self.keep_text = start >= self.dedupe_before  # after a reconnect: words the old stream already gave
            if self.keep_text:
                self.words.append({"text": msg.get("text", ""), "start": start, "stop": None,
                                   "stream": self.stream_no})
        elif kind == "end_text":
            if self.keep_text and self.words and self.words[-1]["stop"] is None:
                self.words[-1]["stop"] = base + float(msg.get("stop_s") or 0.0)
        elif kind == "step":
            t = base + float(msg.get("total_duration_s") or 0.0)
            if t > self.progress:
                self.progress, self.progress_wall = t, time.perf_counter()
            probs = [v.get("inactivity_prob", 0.0) for v in msg.get("vad") or []]
            if len(probs) >= 4:
                self.steps.append((t, probs))
        elif kind == "flushed":
            req = self.flushes.pop(msg.get("flush_id"), None)
            if req is not None:
                if req in self.flush_q:
                    self.flush_q.remove(req)
                if not req["fut"].done():
                    req["fut"].set_result(True)
        elif kind == "end_of_stream":
            raise StreamTrouble("Gradium ended the stream")
        self.changed.set()

    async def _watchdog(self):
        while True:
            await asyncio.sleep(0.25)
            if self.stt is None or self.reopening:
                continue
            now = time.perf_counter()
            quiet_for = now - self.last_msg
            stuck_for = now - self.progress_wall  # Gradium's processed point has not moved for this long
            waiting = self.sent * CHUNK_S - self.progress  # audio sent that Gradium has not processed yet
            if self.sent - self.offset > 12 and waiting > 0.5 and (quiet_for > self.STALL_S or
                                                                   stuck_for > self.STALL_S):
                self._trouble(self.gen, f"Gradium stopped answering ({quiet_for:.1f} s without a message, "
                                        f"{waiting:.1f} s of audio waiting)")

    def _trouble(self, gen, why):
        if gen != self.gen or self.reopening or self.closed:
            return
        self.reopening = True
        self.reopen_task = asyncio.get_running_loop().create_task(self._reopen(why))

    async def _reopen(self, why):
        say_line(f"\n   (the connection to Gradium had a problem: {why}. Reconnecting; keep talking.)")
        self.log("stt_trouble", why=why, stream=self.stream_no, sent=self.sent, progress=round(self.progress, 2))
        self.gen += 1  # the old stream's tasks stop
        for task in (self.feeder_task, self.reader_task):
            if task:
                task.cancel()
        if self.cm is not None:
            with contextlib.suppress(Exception):  # not BaseException: close() may cancel this reconnect
                async with asyncio.timeout(2.0):  # (not wait_for: on Python 3.11 it can swallow that cancel)
                    await self.cm.__aexit__(None, None, None)
        self.cm = self.stt = None
        self.flushes.clear()  # the old stream will never answer these: the new stream is asked again, after
        self.flush_q = [r for r in self.flush_q if not r["fut"].done()]  # the audio they cover is sent again
        for req in self.flush_q:
            req["fid"] = None
        # Send again the audio from a second before what Gradium had processed; drop words it already gave.
        resume = min(len(self.pcm), max(self.offset, int(max(0.0, self.progress - 1.0) / CHUNK_S)))
        self.dedupe_before = (self.words[-1]["start"] + 0.05) if self.words else 0.0
        wait = 1.0
        while not self.closed:  # (the interview may have ended meanwhile: then open nothing)
            try:
                await self._open(resume)
                break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.log("stt_reopen_failed", error=f"{type(e).__name__}: {e}")
                if re.search(r"(?i)auth|api key|unauthori|forbidden|credit|quota", str(e)):
                    self.fatal = RuntimeError(f"Gradium refused the speech-to-text stream: {e}")
                    self.changed.set()
                    break
                await asyncio.sleep(wait)
                wait = min(wait * 2, 8.0)
        self.reopening = False
        self.changed.set()

    def key(self):
        """You pressed Enter (called from the keyboard thread through the event loop)."""
        self.keys.append(len(self.levels))
        self.log("enter", chunk=len(self.levels))
        self.changed.set()

    def flush(self, upto=None):
        """Ask Gradium for its words up to audio chunk `upto` (default: everything heard so far). A future: True when
        they are in. The feeder sends it after that audio; after a reconnect the new stream is asked again."""
        fut = asyncio.get_running_loop().create_future()
        self.flush_q = [r for r in self.flush_q if not r["fut"].done()]  # requests the turn gave up on
        self.flush_q.append({"upto": len(self.pcm) if upto is None else upto, "fut": fut, "fid": None})
        self.more_audio.set()  # wake the feeder: it sends the flush after the audio up to now
        return fut

    # ------------------------------------------------------------------ time and loudness
    def chunk_at(self, t):
        return min(max(int(t / CHUNK_S), 0), max(len(self.levels) - 1, 0))

    def energy(self, start, stop):
        """The loudest chunk of your microphone during a word (with a little margin)."""
        if not self.levels:
            return 0.0
        a = self.chunk_at(start - 0.12)
        b = self.chunk_at((stop if stop is not None else start + 0.5) + 0.12)
        return max(self.levels[a:b + 1])

    def run_bounds(self, t, need):
        """The run of chunks above `need` around time t (one quiet chunk inside a run is allowed): a burst of echo is
        short, your voice runs on. (first, last) chunk indices, or None."""
        n = len(self.levels)
        if not n:
            return None
        i = self.chunk_at(t)
        near = [j for j in range(max(0, i - 2), min(n, i + 3)) if self.levels[j] > need]
        if not near:
            return None
        a = b = min(near, key=lambda j: abs(j - i))
        loud = lambda j: 0 <= j < n and self.levels[j] > need
        while loud(a - 1) or loud(a - 2):
            a -= 1
        while loud(b + 1) or loud(b + 2):
            b += 1
        return a, b

    def voice_near(self, t):
        """How loud the interviewer was around time t (what the microphone could be echoing)."""
        if not self.voice:
            return 0.0
        a, b = self.chunk_at(t - 0.3), self.chunk_at(t + 0.3)
        return max(self.voice[a:b + 1])

    def t_of_wall(self, wall):
        """Stream time of a moment given by the clock."""
        i = bisect.bisect_left(self.walls, wall)
        if i >= len(self.walls):
            return len(self.walls) * CHUNK_S + (wall - (self.walls[-1] if self.walls else wall))
        return (i + 1) * CHUNK_S - (self.walls[i] - wall)

    def said_near(self, talk, t):
        """The interviewer's words spoken around stream time t, from Gradium's timing of each word it spoke."""
        if talk is None:
            return set()
        timed = talk.timed_words()
        if not timed:  # no timings from Gradium (yet): everything it has said
            return talk.said_words()
        return {w for w, wall in timed if t - 2.5 <= self.t_of_wall(wall) <= t + 1.0}

    # ------------------------------------------------------------------ one turn
    async def turn(self, talk, lv, on_draft, verdict, on_switch=None, show_words=True):
        """One turn. While the interviewer talks (`talk`), watch for you cutting in; then take your answer, and
        return once it is judged over. `lv` holds the loudness levels from the sound check."""
        gate, threshold = lv["gate"], lv["threshold"]
        voice_lv = float(lv.get("voice") or 0.0)
        # Your answer, with the interviewer quiet: a sound must reach answer_gate to count, so a TV or another person
        # in the room is not taken for you. A cut-in while it pauses mid-reply needs a quarter of your voice.
        answer_gate = answer_level(lv)
        barge = BargeIn(threshold, max(gate, 0.25 * voice_lv))
        pre_loud = deque(maxlen=10)  # before any of the reply has sounded: you went on talking?
        half = threshold >= NO_VOICE_CUT_IN  # the microphone is muted while the interviewer plays: no echo to fear
        mic_lat = float(getattr(getattr(self.mic, "stream", None), "latency", 0.0) or 0.0)
        # How long after the interviewer's last loud sound its echo can still reach the microphone. Earphones (no
        # echo in the sound check, and your voice came through over the interviewer): almost none.
        echo_delay = min(float(lv.get("echo_delay") or 0.0), 0.6)
        if not lv.get("echoes", True) and lv.get("over_ok"):
            tail = max(mic_lat, 0.05) + 0.1
        else:
            tail = max(echo_delay, 0.35) + 0.1
        rec = {"words": [], "holds": [], "commit": None, "request_id": self.request_id, "pauses": [],
               "speech_end": None, "speech_end_wall": None, "drafts": 0, "cut_in": None, "switch_t": None,
               "echo": [], "noise": [], "early": [], "streams": [self.stream_no]}
        ph = {"talking": talk is not None, "from": None, "closing": False}
        hinted = False  # "still listening" was shown
        ci, wi, si = self.turn_chunk, self.turn_word, self.turn_step
        talk_from = ci
        if talk is None:  # nothing to wait for: your answer starts now
            ph["from"], rec["switch_t"] = ci, ci * CHUNK_S
        kept, early = [], []  # your words: (text, start, stop)
        qr = {}  # chunk index -> silent chunks in a row, during your answer
        taker, pending = TurnTaker(), []  # pending flushes: (future, act, asked at, text when asked)
        voiced = 0  # chunks of your voice since your answer began (above answer_gate)
        heard = 0  # chunks of any voice (above the room's gate): a soft one-word answer still lets the turn end
        key_i = len(self.keys)  # Enter presses before this turn do not count
        pause_start, last_word_end = None, None
        text_now = lambda: re.sub(r"\s+", " ", " ".join(w for w, _, _ in kept)).strip()

        def keep(word, start, stop, show=True):
            nonlocal last_word_end
            kept.append((word, start, stop))
            last_word_end = max(last_word_end or 0.0, stop if stop is not None else start + 0.3)
            if show and show_words and not ph["talking"]:
                print(word, end=" ", flush=True)

        async def switch(k, reason):
            """The interviewer has finished (no reason) or you cut in: your answer starts here."""
            ph["talking"], ph["from"] = False, k + 1
            rec["switch_t"] = s = (k + 1) * CHUNK_S
            loud_at_switch = sum(barge.loud)
            if reason:
                rec["cut_in"] = {"t": round(s, 2), "why": reason, "wall": time.perf_counter()}
                await talk.stop()
                if show_words and talk.printed:  # the screen shows only what you heard, then where you cut in
                    print("[you cut in]", end="", flush=True)
            echo_worst = worst_window([self.levels[j] for j in range(talk_from, min(k + 1, len(self.levels)))
                                       if self.voice[j] > 300], threshold)
            self.log("switch", reason=reason, t=round(s, 2), loud=loud_at_switch, threshold=threshold,
                     echo_worst=echo_worst)  # 6 or 7 with no cut-in: the echo came close to the cut-in rule
            # Your words from just before: on a cut-in, the last 3 s; on a natural end, only if you were already
            # clearly talking (otherwise they are echo bursts turned into words).
            keep_from = s - 3.0 if reason else (s - 1.0 if loud_at_switch >= 6 else s)
            for word, start, stop in early:
                if start >= keep_from:
                    keep(word, start, stop, show=False)
            if reason or loud_at_switch >= 6:  # you were already talking: that voice counts for your answer
                nonlocal voiced, heard
                voiced = max(voiced, loud_at_switch)
                heard = max(heard, loud_at_switch)
            if not reason:
                talk.print_rest()
            if on_switch:  # records what you heard (and says so at once if the interviewer's voice failed)
                on_switch(talk, reason)
            if not reason and talk.tag == "END":
                ph["closing"] = True
                return
            if show_words:
                print("\nYOU: " + " ".join(w for w, _, _ in kept), end=" " if kept else "", flush=True)

        def mid(w):
            return (w["start"] + (w["stop"] if w["stop"] is not None else w["start"] + 0.3)) / 2

        def loud_in(run, need):
            return sum(1 for j in range(run[0], run[1] + 1) if self.levels[j] > need)

        def last_loud():
            """When the interviewer's last loud sound was heard (the clock)."""
            with self.speaker.lock:
                return next((h for h, v in reversed(self.speaker.levels) if v > 300), 0.0)

        def echo_end():
            """Stream time after which the interviewer's echo can no longer reach the microphone."""
            return self.t_of_wall(last_loud() + tail)

        def line_at(t):
            """Once the interviewer has stopped (finished, or cut off): "quiet" when stream time t comes after its
            last echo, so your words there count as on a quiet line, first words included; "tail" just before that
            with a muted microphone (half duplex), from its last loud sound on, where a last echo burst can still
            come through, but so can a quick answer; None while it talks, or before it stopped."""
            if ph["talking"] or rec["switch_t"] is None:
                return None
            if t >= echo_end():
                return "quiet"
            if half and t >= min(rec["switch_t"], self.t_of_wall(last_loud())) - 0.1:
                return "tail"
            return None

        def voice_end(w):
            """The last chunk of the unbroken run of your voice (above answer_gate) under this word, or None."""
            n, i = len(self.levels), self.chunk_at(mid(w))
            near = [j for j in range(max(0, i - 1), min(n, i + 2)) if self.levels[j] > answer_gate]
            if not near:
                return None
            b = max(near)
            while b + 1 < n and self.levels[b + 1] > answer_gate:
                b += 1
            return b

        def goes_on(w):
            """Your voice behind this word goes on past the interviewer's last echo: a burst of echo stops before."""
            b = voice_end(w)
            return b is not None and (b + 1) * CHUNK_S >= echo_end() + CHUNK_S

        def quick_answer(w):
            """"Yes.", "No.", "Sure.": said at once, it can end before the last echo could. Yours, unless the
            interviewer had just said that word itself."""
            return plain(w["text"]) in QUICK_ANSWERS and not is_echo(w["text"], self.said_near(talk, w["start"]))

        def classify(w):
            """Is this word yours, the interviewer's echo, or noise with no voice behind it?
            With the interviewer quiet, any word with your voice behind it is yours. While it is audible (or just
            after), the word must sit in at least 8 loud chunks (0.64 s): the echo canceller's bursts are shorter,
            and speech-to-text turns them into words. And it must not be the interviewer's own word."""
            start, stop = w["start"], w["stop"]
            e = self.energy(start, stop)
            line = line_at(start)
            if line == "quiet":
                end = echo_end()
                if start < end + 0.3:  # just after the last echo: that echo's loudness must not count for this word
                    lo = end + 0.12  # (energy() looks 0.12 s around the word)
                    e = self.energy(max(start, lo), max(stop if stop is not None else start + 0.3, lo))
                return ("yours" if e >= answer_gate else "noise"), e
            if self.voice_near(start) <= 300:
                return ("yours" if e >= answer_gate else "noise"), e
            if line == "tail":  # a quick answer, or the last echo burst? yours if your voice goes on, or "Yes."
                return ("yours" if e >= answer_gate and (goes_on(w) or quick_answer(w)) else "noise"), e
            if e < threshold:
                return "noise", e
            run = self.run_bounds(mid(w), threshold)
            if run is None or loud_in(run, threshold) < 8:
                return "noise", e
            if rec["cut_in"] is None and sum(barge.loud) < 6 and is_echo(w["text"], self.said_near(talk, start)):
                return "echo", e
            return "yours", e

        def undecided(w):
            """A word heard over the interviewer whose run of voice is still growing: decide when it is known."""
            line = line_at(w["start"])
            if line == "quiet" or self.voice_near(w["start"]) <= 300:
                return False
            if line == "tail":  # wait until your voice has gone on past the last echo, or stopped before it
                if quick_answer(w):
                    return False
                b = voice_end(w)
                return bool(b is not None and b >= len(self.levels) - 2 and not goes_on(w))
            run = self.run_bounds(mid(w), threshold)
            return bool(run and run[1] >= len(self.levels) - 2 and loud_in(run, threshold) < 8)

        while True:
            self.changed.clear()
            if self.fatal:
                raise self.fatal
            # ---- Enter: while the interviewer talks, stop it; during your answer, it is over now
            if len(self.keys) > key_i:
                key_i = len(self.keys)
                cut = rec["cut_in"]
                if ph["talking"]:
                    first, now_w = self.speaker.first_heard, time.perf_counter()
                    if ph.get("noted") or (first is not None and now_w > first + 1.0):
                        await switch(max(ci - 1, talk_from), "you pressed Enter")
                    else:  # the reply has not been heard for a second: this Enter meant "I have finished"
                        self.log("enter_ignored", why="the reply had only just started", chunk=ci)
                        if first is not None and now_w > first:  # once said, the next press does interrupt
                            ph["noted"] = True
                            if show_words:
                                print("\n   (Enter: the reply had only just started. Press it again to interrupt.)",
                                      flush=True)
                elif cut and cut["why"] == "you pressed Enter" and time.perf_counter() - cut["wall"] < 1.0:
                    self.log("enter_ignored", why="pressed twice", chunk=ci)
                elif not rec["commit"] and not any(a == "now" for _, a, _, _ in pending):
                    # your answer is over: Gradium gives its last words at once (also any still on their way)
                    t_now = ci * CHUNK_S
                    pending.append((self.flush(), "now", time.perf_counter(), {"t": t_now, "p": [], "silence": 0.0}))
            # ---- new microphone chunks
            while ci < len(self.levels):
                level, audible = self.levels[ci], self.voice[ci] > 300
                if ph["talking"]:
                    barge.chunk(level, audible)
                    reason = barge.decide((ci + 1) * CHUNK_S)
                    if getattr(talk, "kind", "reply") == "reply" and self.speaker.first_heard is None:
                        # none of the reply has sounded yet, so no echo is possible: you went on talking?
                        pre_loud.append(level > answer_gate)
                        if not reason and sum(pre_loud) >= 7:  # (0.56 s of voice: not a cough)
                            reason = "you went on talking"
                    if reason:
                        await switch(ci, reason)
                    elif talk.done_speaking() and not self.speaker.playing():
                        await switch(ci, None)
                    ci += 1
                    if ph["closing"]:
                        self.turn_chunk, self.turn_word, self.turn_step = ci, len(self.words), len(self.steps)
                        return {**rec, "commit": None}
                    continue
                if ph["from"] is None:
                    ph["from"] = ci
                near = audible and line_at(ci * CHUNK_S) is None  # the interviewer may still be echoing
                speech = level > (threshold if near else answer_gate)
                if level > (threshold if near else gate):
                    heard += 1
                now = (ci + 1 - ph["from"]) * CHUNK_S  # seconds into your answer
                if speech:
                    voiced += 1
                    if pause_start is not None and voiced > 3 and now - pause_start >= 0.9:
                        rec["pauses"].append((round(pause_start, 2), round(now, 2)))
                    pause_start = None
                    rec["speech_end"], rec["speech_end_wall"] = now, self.walls[ci]
                elif pause_start is None and voiced:
                    pause_start = now
                qr[ci] = 0 if speech else qr.get(ci - 1, 0) + 1
                ci += 1
                if now > TURN["max_answer"]:
                    rec["commit"] = {"t": (ci) * CHUNK_S, "wall": time.perf_counter(), "p": [], "silence": 0,
                                     "by": "time limit", "text": text_now()}
            # ---- new words
            while wi < len(self.words):
                w = self.words[wi]
                if w["stop"] is None and wi == len(self.words) - 1 and self.progress < w["start"] + 0.6 and \
                        not rec["commit"] and not any(a == "now" and f.done() for f, a, _, _ in pending):
                    break  # wait a moment for its end time (not after your Enter: Gradium has given all it has)
                if not rec["commit"] and undecided(w):
                    break
                wi += 1
                cls, e = classify(w)
                entry = {"text": w["text"], "start": round(w["start"], 2), "class": cls, "level": round(e)}
                self.log("word", **entry)
                if cls == "noise":
                    rec["noise"].append(w["text"])
                    continue
                if cls == "echo":
                    rec["echo"].append((w["text"], w["start"]))
                    continue
                if ph["talking"]:
                    early.append((w["text"], w["start"], w["stop"]))
                    if content_word(w["text"]):
                        barge.word(w["start"])
                    continue
                if w["start"] < rec["switch_t"] - (3.0 if rec["cut_in"] else 1.0):
                    continue
                keep(w["text"], w["start"], w["stop"])
            if ph["talking"]:
                reason = barge.decide(ci * CHUNK_S)  # a word may have completed the evidence
                if reason:
                    await switch(max(ci - 1, 0), reason)
            # ---- turn-taking, on Gradium's steps
            while si < len(self.steps) and not rec["commit"]:
                t, probs = self.steps[si]
                si += 1
                if ph["talking"] or ph["from"] is None:
                    continue
                k = min(int(round(t / CHUNK_S)) - 1, ci - 1)
                if k < ph["from"]:
                    continue
                silence = qr.get(k, 0) * CHUNK_S
                if last_word_end is not None:  # words still arriving mean speech, however quiet the microphone is
                    silence = min(silence, max(0.0, t - last_word_end - 0.3))
                text = text_now()
                if heard < 3:  # no real voice yet: junk words alone never end your turn
                    continue
                unfinished = bool(rec["holds"]) and rec["holds"][-1]["text"] == text[-70:] and \
                    rec["holds"][-1]["why"].startswith("Claude")
                act = taker.step(probs, text, silence, unfinished)
                if show_words and not hinted and unfinished and silence >= TURN["open_wait"]:
                    hinted = True  # a long thinking pause: say how to end the answer now
                    print("\n   (still listening: press Enter when you have finished)", flush=True)
                if act == "ask":
                    v = verdict(text)
                    if v == "GO":
                        rec["commit"] = {"t": t, "wall": time.perf_counter(), "p": probs, "silence": silence,
                                         "by": "Claude", "text": text}
                        break
                    if v == "WAIT" and (not rec["holds"] or rec["holds"][-1]["text"] != text[-70:]):
                        rec["holds"].append({"t": t, "p": probs, "text": text[-70:],
                                             "why": "Claude judged the answer unfinished"})
                    act = "commit" if v is None and silence >= TURN["ask_cap"] else None
                if act and not (act == "commit" and any(a == "commit" for _, a, _, _ in pending)):
                    pending.append((self.flush(upto=self.sent), act, time.perf_counter(),
                                    {"t": t, "p": probs, "silence": silence}))
            # ---- flushes answered (or given up on after 1.5 s)
            for item in list(pending):
                fut, act, asked, info = item
                if not fut.done() and time.perf_counter() - asked < (8.0 if act == "now" else 1.5):
                    if act == "now" and show_words and not info.get("told") and time.perf_counter() - asked > 1.5:
                        info["told"] = True  # the connection is slow or reconnecting: say why nothing happens
                        print("\n   (waiting for the last of your words from Gradium...)", flush=True)
                    continue
                fut.cancel()  # given up on (or already answered): the listener stops asking for it
                pending.remove(item)
                text = text_now()
                if act == "draft":
                    taker.drafted = text
                    if text and open_kind(text) != "hard":
                        rec["drafts"] += 1
                        on_draft(text)
                elif act == "now" and not rec["commit"]:  # you pressed Enter: your answer is over
                    if text:
                        rec["commit"] = {**info, "wall": time.perf_counter(), "by": "you (Enter)", "text": text}
                    elif show_words:
                        print("\n   (I have not heard an answer yet: say it, then press Enter)", flush=True)
                elif act == "commit" and not rec["commit"]:
                    if open_kind(text) == "hard" and info["silence"] < TURN["open_wait"]:
                        rec["holds"].append({"t": info["t"], "p": info["p"], "text": text[-70:],
                                             "why": "the words stopped mid-sentence"})
                        continue
                    rec["commit"] = {**info, "wall": time.perf_counter(), "by": "silence", "text": text}
            if rec["commit"]:
                break
            with contextlib.suppress(TimeoutError):  # not wait_for: on Python 3.11 it can swallow Ctrl+C
                async with asyncio.timeout(0.1):
                    await self.changed.wait()
        for fut, _, _, _ in pending:  # flushes nobody waits for any more
            fut.cancel()
        # The next turn starts where this answer was judged over; later words are the next turn's.
        end_t = rec["commit"].get("t") or ci * CHUNK_S
        # (never what this answer already took in: words said while an Enter waited for Gradium are in it)
        self.turn_chunk = min(ci, max(self.chunk_at(end_t), self.chunk_at(last_word_end or 0.0)) + 1)
        self.turn_word = max(wi, next((i for i in range(self.turn_word, len(self.words))
                                       if self.words[i]["start"] >= end_t), len(self.words)))
        self.turn_step = si
        rec["words"] = [w for w, _, _ in kept]
        rec["request_id"] = self.request_id
        rec["streams"] = sorted(set(rec["streams"] + [self.stream_no]))
        if show_words:
            print(flush=True)
        self.log("commit", by=rec["commit"]["by"], text=rec["commit"]["text"], noise=rec["noise"],
                 echo=[w for w, _ in rec["echo"]], cut_in=rec["cut_in"])
        return rec


# ------------------------------------------------------------------------------------------------ talking back
SENTENCE_END = re.compile(r"(?<![ap]\.m)(?<!\b\w)[.?!] ")
FILE_EXT = {"py", "md", "js", "ts", "json", "txt", "yaml", "yml", "ipynb", "cpp", "h", "rs", "go", "java", "sh", "toml"}


def tech_say(text, have_dictionary):
    """Code written for the eye, rewritten for the ear, before the speakable-script rules."""
    text = re.sub(r"\b(\w+)\(\)", r"\1", text)
    text = re.sub(r"\bvs\.?(?=\s)", "versus", text)
    text = re.sub(r"\b(\d+(?:\.\d+)?)[kK]\b", r"\1 thousand", text)
    text = re.sub(r"\b([A-Z]\d{2,4})s\b", r"\1 GPUs", text)

    def dotted(m):
        parts = m.group(0).split(".")
        if all(len(p) <= 1 for p in parts) or parts[-1].lower() in FILE_EXT:
            return m.group(0)
        return " dot ".join(parts)

    text = re.sub(r"(?<![\w.])[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?![\w(])", dotted, text)
    for k, v in SAY_FIRST.items():
        text = re.sub(rf"(?<![\w-]){re.escape(k)}(?![\w-])", v, text)
    return text if have_dictionary else respell(text)


class Draft:
    """A Claude reply streaming in the background. It is used only if the transcript it was written for is final."""

    def __init__(self, aclaude, system, key, messages):
        self.aclaude, self.system = aclaude, system
        self.key, self.messages, self.parts, self.done, self.error = key, messages, [], False, None
        self.stop_reason, self.new = None, asyncio.Event()
        self.t_start, self.t_first = time.perf_counter(), None
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        kwargs = dict(model=MODEL, max_tokens=2000, system=self.system, messages=self.messages,
                      output_config={"effort": "low"})
        try:
            if FALLBACKS["on"]:
                try:
                    async with self.aclaude.beta.messages.stream(betas=["server-side-fallback-2026-07-01"],
                                                                 fallbacks="default", **kwargs) as stream:
                        await self._pump(stream)
                    return
                except (anthropic.BadRequestError, TypeError):
                    if self.parts:
                        raise
                    FALLBACKS["on"] = False
            async with self.aclaude.messages.stream(**kwargs) as stream:
                await self._pump(stream)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.error = e
        finally:
            self.done = True
            self.new.set()

    async def _pump(self, stream):
        async for text in stream.text_stream:
            if self.t_first is None:
                self.t_first = time.perf_counter()
            self.parts.append(text)
            self.new.set()
        final = await stream.get_final_message()
        self.stop_reason = final.stop_reason

    async def chunks(self):
        i = 0
        while True:
            while i < len(self.parts):
                yield self.parts[i]
                i += 1
            if self.done:
                if self.error:
                    raise self.error
                return
            self.new.clear()
            if i >= len(self.parts) and not self.done:
                await self.new.wait()

    def tag(self):
        head = "".join(self.parts)
        m = re.search(r"\[(FOLLOW|NEXT|CLARIFY|END|WAIT)\]", head)
        return m.group(1) if m else ("NEXT" if len(head) > 30 or (self.done and head) else None)

    def cancel(self):
        self.task.cancel()


class Voice:
    """A Gradium text-to-speech WebSocket, opened before it is needed."""

    def __init__(self, g, voice_id, pron_id):
        self.g, self.voice_id, self.pron_id = g, voice_id, pron_id

    async def open(self):
        extra = {"pronunciation_id": self.pron_id} if self.pron_id else {}
        self.cm, self.tts = await open_stream(lambda: self.g.client.tts_realtime(
            model_name="default", voice_id=self.voice_id, output_format="pcm", wait_for_ready_on_start=True, **extra))
        self.opened = time.perf_counter()
        self.request_id = (self.tts.ready or {}).get("request_id", "")
        return self

    async def close(self):
        with contextlib.suppress(Exception):
            await self.cm.__aexit__(None, None, None)


def key_of(text):
    return " ".join(words_of(text))


TAGS = re.compile(r"\[(FOLLOW|NEXT|CLARIFY|END|WAIT)\][*\s]*")
CLOSED = {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR}


async def stream_messages(stream):
    """Messages from a Gradium stream until it ends.

    The SDK's own receive loop skips every message that is not text. When a connection drops, aiohttp answers
    every receive at once with a "closed" message, so that loop spins forever without ever pausing and freezes the
    whole program (microphone, cut-ins, turn-taking). This one stops instead."""
    ws = getattr(stream, "_ws", None)
    if ws is None:  # not the SDK's stream (for example a test double)
        async for msg in stream:
            yield msg
        return
    while True:
        msg = await ws.receive()
        if msg.type in CLOSED:
            return
        if msg.type != aiohttp.WSMsgType.TEXT:
            await asyncio.sleep(0)
            continue
        data = json.loads(msg.data)
        kind = data.get("type")
        if kind == "error":
            raise RuntimeError(f"Error from server: {data}")
        if kind == "audio" and isinstance(data.get("audio"), str):
            data["audio"] = base64.b64decode(data["audio"])
        yield data


PREBUFFER_S = 0.48       # initial TTS audio to buffer before playback, absorbing early network/stream jitter
PREBUFFER_WAIT_S = 0.75  # cap on how long to hold the very first chunk waiting for PREBUFFER_S


async def say(pieces, voice, speaker, have_dictionary, domain=None, out=None, hold=None):
    """Send text to Gradium a sentence at a time and play the audio as it arrives. Fills `out` as it goes, so a
    reply stopped part-way still says what was sent and heard. It always ends: if Claude's stream fails, the
    sentences already complete are spoken and then the error is raised; if Claude stops writing for 20 s, or the
    voice stops coming for 3 s after the last words were sent, it stops (a stalled connection must not leave the
    interviewer "talking" forever). hold(): you are talking, so the reply's first sound waits (at most 1.5 s)."""
    out = out if out is not None else {}
    began = time.perf_counter()
    out.update({"tag": None, "script": [], "sent_at": [], "words_before": [], "tts_words": 0, "timings": [],
                "received": 0, "t_first_audio": None, "request_id": voice.request_id, "eos_sent": False,
                "ended": False, "last_msg": began, "last_piece": began, "error": None})
    buf, buffered_s, flushed, release_at = [], 0.0, False, None

    def flush_buf():
        nonlocal flushed
        if flushed:
            return
        flushed = True
        for chunk in buf:
            speaker.play(chunk)
        buf.clear()

    async def send(text):
        text = text.replace("*", "").replace("`", "").strip()
        if text:
            spoken = speakable(tech_say(text, have_dictionary), domain)
            out["script"].append(text)
            out["sent_at"].append(out["received"])  # this sentence's audio starts after what has arrived so far
            out["words_before"].append(out["tts_words"])  # ... and after this many of the words Gradium times
            out["tts_words"] += len(words_of(spoken))
            await voice.tts.send_text(spoken)

    async def sender():
        head, buf = "", ""
        try:
            async for piece in pieces:
                out["last_piece"] = time.perf_counter()
                if out["tag"] is None:
                    head += piece
                    m = TAGS.search(head)
                    if m:
                        out["tag"], buf = m.group(1), head[m.end():]
                    elif len(head) > 30:
                        out["tag"], buf = "NEXT", head
                    continue
                buf += piece
                ends = [m.end() for m in SENTENCE_END.finditer(buf)]
                if not ends and not out["script"] and len(buf.split()) >= 5:  # start speaking at the first clause
                    ends = [m.end() for m in re.finditer(r"[,;:] ", buf)][:1]
                if ends:
                    await send(buf[:ends[-1]])
                    buf = buf[ends[-1]:]
            if out["tag"] is None:
                out["tag"], buf = "NEXT", head
        except asyncio.CancelledError:
            raise
        except Exception as e:  # Claude's stream failed: say the sentences already complete, never half of one
            out["error"], buf = e, ""
            out["tag"] = out["tag"] or "NEXT"
        await send(buf)
        await voice.tts.send_text("<flush>")
        await voice.tts.send_eos()
        out["eos_sent"], out["last_msg"] = True, time.perf_counter()

    async def receiver():
        nonlocal buffered_s, release_at
        async for msg in stream_messages(voice.tts):
            out["last_msg"] = time.perf_counter()
            if msg["type"] == "audio":
                if out["t_first_audio"] is None:
                    out["t_first_audio"] = time.perf_counter()
                    if hold is not None:  # you are still talking: the reply's first sound waits a moment
                        until = time.perf_counter() + 1.5
                        while hold() and time.perf_counter() < until:
                            await asyncio.sleep(0.04)
                            out["last_msg"] = time.perf_counter()
                    release_at = time.perf_counter() + PREBUFFER_WAIT_S
                pcm = msg["audio"]
                out["received"] += len(pcm) // 2
                if not flushed:
                    buf.append(pcm)
                    buffered_s += (len(pcm) // 2) / RATE
                    if buffered_s >= PREBUFFER_S or (release_at is not None and time.perf_counter() >= release_at):
                        flush_buf()
                else:
                    speaker.play(pcm)
            elif msg["type"] == "text":  # Gradium's timing of each word it speaks
                out["timings"].append((msg.get("text", ""), msg.get("start_s")))
            elif msg["type"] == "end_of_stream":
                flush_buf()
                out["ended"] = True
                break
        flush_buf()

    async def watchdog():
        while True:
            await asyncio.sleep(0.1 if not flushed else 0.25)
            now = time.perf_counter()
            if not flushed and release_at is not None and now >= release_at:
                flush_buf()
            if out["eos_sent"]:
                if now - out["last_msg"] > 3.0:
                    flush_buf()
                    out["stalled"] = True
                    return
            elif now - max(out["last_msg"], out["last_piece"]) > 20.0:
                out["stalled"] = True
                raise RuntimeError("Claude stopped writing the reply")

    tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver()), asyncio.create_task(watchdog())]
    try:
        waiting = set(tasks)
        while True:  # until the voice has ended (or stalled); a failure anywhere ends it at once
            done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if not task.cancelled() and task.exception():
                    raise task.exception()
            if tasks[1] in done or tasks[2] in done:
                break
        if out["error"]:
            raise out["error"]
        heard_words = sum(len(words_of(text)) for text, _ in out["timings"])
        if not out["ended"] and out["timings"] and heard_words < 0.6 * out["tts_words"]:
            raise RuntimeError("the voice connection ended before the reply was spoken")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        background(voice.close())  # a dead connection takes up to 10 s to close: the verdict must not wait for it
    return out


BACKGROUND = set()


def background(coro):
    """Run a coroutine on its own (kept referenced until it ends)."""
    task = asyncio.get_running_loop().create_task(coro)
    BACKGROUND.add(task)
    task.add_done_callback(BACKGROUND.discard)
    return task


async def one_piece(text):
    yield text


class Talk:
    """The interviewer speaking: Claude's words go to Gradium's voice sentence by sentence and out of the speaker,
    while the microphone listens. stop() ends it at once when you cut in."""

    def __init__(self, iv, pieces, domain, voice_ready, kind, draft=None, user=None, text=None, after_wall=None):
        self.iv, self.kind, self.draft, self.user, self.text = iv, kind, draft, user, text
        self.after_wall, self.out = after_wall, {"tag": None, "script": [], "sent_at": [], "words_before": [],
                                                 "tts_words": 0, "timings": [], "received": 0, "t_first_audio": None,
                                                 "request_id": "", "eos_sent": False, "ended": False,
                                                 "last_msg": time.perf_counter(), "error": None}
        self.interrupted, self.applied, self.error, self.heard_at_stop = False, False, None, None
        self.printed, self.reused, self.announced = 0, False, False
        iv.speaker.begin()
        self.task = asyncio.create_task(self._run(pieces, domain, voice_ready))
        self.printer = asyncio.create_task(self._print())

    async def _run(self, pieces, domain, voice_ready):
        try:
            try:
                async with asyncio.timeout(12):  # a voice that never connects must not leave it "talking" forever
                    voice = await voice_ready
            except TimeoutError:
                raise RuntimeError("the interviewer's voice did not connect within 12 s") from None
            hold = self.iv.user_talking if self.kind == "reply" else None
            await say(pieces, voice, self.iv.speaker, bool(self.iv.pron_id), domain, self.out, hold=hold)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.error = e
            if self.draft is not None and not self.draft.done:  # so that what it meant to say is shown whole
                await asyncio.wait([self.draft.task], timeout=5.0)
        finally:
            d, first = self.draft, self.out.get("t_first_audio")
            self.iv.log("talk_end", talk=self.kind, error=str(self.error) if self.error else None,
                        interrupted=self.interrupted, stalled=bool(self.out.get("stalled")),
                        sentences=len(self.out["script"]), audio_s=round(self.out["received"] / RATE, 2),
                        reused_draft=self.reused,
                        claude_first_s=round(d.t_first - d.t_start, 2) if d is not None and d.t_first else None,
                        voice_after_text_s=round(first - d.t_first, 2) if d is not None and d.t_first and first
                        else None, voice_after_you_s=round(first - self.after_wall, 2) if first and self.after_wall
                        else None)

    def heard_words(self):
        """How many of the words sent to Gradium you have heard so far, from its timing of each word."""
        heard = self.heard_s()
        return sum(len(words_of(text)) for text, s in self.out["timings"] if s is not None and s <= heard)

    def _print_upto(self, everything=False):
        """Print each sentence once you have heard its first word (Gradium times every word), so the screen keeps
        pace with the sound and stops where you cut in. Without timings: once its audio has started."""
        sp, script = self.iv.speaker, self.out["script"]
        n_heard = None
        while not self.interrupted and self.printed < len(script):
            k = self.printed
            if not everything:
                if not sp.written:
                    break
                if self.out["timings"] and k < len(self.out["words_before"]):
                    n_heard = self.heard_words() if n_heard is None else n_heard
                    if n_heard <= self.out["words_before"][k]:
                        break
                elif sp.heard_s() * RATE < self.out["sent_at"][k]:
                    break
            if k == 0:
                after = ""
                if self.after_wall:
                    after = f" ({time.perf_counter() - self.after_wall:.1f} s after you)"
                print(f"\nINTERVIEWER{after}: ", end="", flush=True)
            print(script[k], end=" ", flush=True)
            self.printed += 1

    async def _print(self):
        while not self.interrupted:
            done = self.task.done() and not self.iv.speaker.playing()
            self._print_upto(everything=done and self.complete())
            if done:
                return
            await asyncio.sleep(0.1)

    def complete(self):
        """The reply played to its end as Gradium sent it (no failure, no stall, no timings missing)."""
        return self.error is None and (self.out.get("ended") or not self.out["timings"])

    def print_rest(self):
        """The interviewer has finished: print what is left (only what you heard, if its voice failed or stalled)."""
        self._print_upto(everything=self.complete())

    @property
    def tag(self):
        return self.out["tag"]

    def finished(self):
        return self.task.done()

    def done_speaking(self):
        """True once the reply is over: everything spoken, or the voice stopped coming (say() then ends within 3 s
        and has judged whether the reply failed, so a failure is announced before your turn)."""
        return self.task.done()

    def said_words(self):
        return set(words_of(" ".join(self.out["script"])))

    def timed_words(self):
        """The interviewer's spoken words with the moment each was heard, from Gradium's timing of each word."""
        start = self.iv.speaker.first_heard
        if start is None:
            return []
        return [(w, start + s) for text, s in self.out["timings"] if s is not None for w in words_of(text)]

    async def stop(self):
        self.interrupted = True
        self.heard_at_stop = self.iv.speaker.heard_s()
        self.iv.speaker.stop()
        if self.draft:
            self.draft.cancel()
        self.task.cancel()
        await asyncio.wait([self.task], timeout=2.0)

    async def wait(self):
        await asyncio.wait([self.task])
        with contextlib.suppress(Exception):  # not wait_for: on Python 3.11 it can swallow Ctrl+C
            async with asyncio.timeout(1.0):
                await self.printer

    def heard_s(self):
        return self.heard_at_stop if self.interrupted else self.iv.speaker.heard_s()

    def spoken(self):
        """What you actually heard: all of it, or up to where you cut in or the voice stopped, sentence by sentence
        from Gradium's timing of each word."""
        script = self.out["script"]
        if not script:
            return ""
        if not self.interrupted and self.error is None and self.out.get("ended"):
            return " ".join(script)
        wb = self.out.get("words_before") or []
        if self.out["timings"] and len(wb) == len(script):
            h, parts = self.heard_words(), []
            for k, sentence in enumerate(script):
                end = wb[k + 1] if k + 1 < len(wb) else self.out["tts_words"]
                if h >= end:
                    parts.append(sentence)
                    continue
                if h > wb[k]:  # part of this sentence
                    words = sentence.split()
                    parts.append(" ".join(words[:max(1, round((h - wb[k]) / max(end - wb[k], 1) * len(words)))]))
                break
            return " ".join(parts)
        words = " ".join(script).split()
        total = self.out["received"] / RATE
        frac = min(1.0, self.heard_s() / total) if total else 0.0
        return " ".join(words[:round(frac * len(words))])

    def written(self):
        """Everything Claude wrote for this reply, tag included."""
        return self.text or ("".join(self.draft.parts).strip() if self.draft else "")

    def result(self):
        return {"tag": self.tag or "NEXT", "text": self.spoken(), "full": " ".join(self.out["script"]),
                "interrupted": self.interrupted, "heard_s": self.heard_s(), "request_id": self.out["request_id"],
                "t_first_audio": self.out["t_first_audio"], "reused": self.reused, "error": self.error}


# ------------------------------------------------------------------------------------------------ the interview
class Interview:
    def __init__(self, g, aclaude, kb, questions, role, focus, voice_id, pron_id, mic, speaker, boost, max_turns,
                 listener=None, lv=None, log=None):
        self.g, self.aclaude, self.kb, self.questions, self.role = g, aclaude, kb, questions, role
        self.voice_id, self.pron_id, self.mic, self.speaker, self.boost = voice_id, pron_id, mic, speaker, boost
        self.max_turns, self.listener, self.log = max_turns, listener, log or DebugLog(None)
        self.lv = lv or default_levels(1.0, 0.0, mic.floor)
        self.state = {"history": [], "q": 0, "followups": 0, "draft": None, "voice": None, "last_turn": False,
                      "cut_in": None}
        self.turns, self.talk = [], None  # the answers so far; the interviewer's reply in progress
        prompt = f"""You are Interview Twin, a warm but rigorous interviewer for a {role} role, on a voice call.
The candidate only hears you: they cannot see any text. They can cut in while you talk, and you stop at once.

After each answer, reply in one of these ways, starting with the tag:
[FOLLOW] a few words of acknowledgment, then one probing follow-up, when the answer was vague, partly wrong, or missed
a key point of the plan. At most one follow-up per question.
[NEXT] a few words of acknowledgment, then the next question of the plan, in your own words.
[CLARIFY] when the candidate asked you something, asked you to repeat or explain, or objected: answer briefly and
honestly, then put the current question to them again, more simply if they were confused. Not a follow-up.
[END] a short, warm closing, when the plan has no questions left.
[WAIT] and nothing else, only when the note allows it and the candidate is clearly not finished: their last sentence
is a lead-in ("there are two reasons."), they announced more points than they gave, or they are mid-calculation.

When the note says the candidate cut in, your earlier words ended where they cut in. If they were still answering,
say only a few words such as "Sorry, please go on." with [CLARIFY]. If they asked something, answer with [CLARIFY].

How to speak: after the tag, at most two short sentences and 45 words. Plain spoken English: no lists, markdown,
symbols or code formatting. Say code names as a person would, for example "the forward method of the Block class in
model dot py". Never give away the expected answer. If the candidate seems cut off mid-sentence, invite them to finish.

Role focus: {focus}

The plan:
{json.dumps(questions, indent=1)}

The candidate's resume:
{kb.resume_text}"""
        self.system = [{"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}}]

    def domain_for(self, q):
        return "code" if q["kind"] == "code" else None

    def turn_message(self, answer, may_wait):
        state, qs = self.state, self.questions
        q = qs[min(state["q"], len(qs) - 1)]
        nxt = qs[state["q"] + 1]["id"] if state["q"] + 1 < len(qs) else "none: the plan is finished"
        repos = list({self.kb.by_id[s.strip("[] ")]["repo"] for s in q["sources"]
                      if s.strip("[] ") in self.kb.by_id and self.kb.by_id[s.strip("[] ")]["kind"] == "code"}) or None
        hits = self.kb.search(q["question"] + " " + answer, k=3, kind="code", repos=repos) if self.kb.code else []
        code = "\n\n".join(f"{self.kb.where(c)}\n{c['text'][:1200]}" for c in hits)
        note = (f"[Current question {q['id']} ({q['kind']}). Follow-ups already asked on it: {state['followups']}"
                f"{' (no more allowed: move on)' if state['followups'] >= 1 else ''}. Next planned question: {nxt}.]")
        if code:
            note += f"\n[Code that may help a follow-up:\n{code}]"
        if state.get("cut_in") is not None:
            note += (f'\n[The candidate cut in while you were saying: "{state["cut_in"] or "(nothing yet)"}". '
                     "Respond to what they said.]")
        if state.get("last_turn") or state["q"] >= len(qs):
            note += "\n[Time is up: reply [END] with a warm closing.]"
        note += ("\n[The candidate has paused. Reply [WAIT] if they are clearly not finished.]" if may_wait else
                 "\n[The candidate has stopped talking: reply now. [WAIT] is not allowed.]")
        return note + f'\nCandidate (transcribed live): "{answer}"'

    def new_draft(self, text, may_wait):
        user = self.turn_message(text, may_wait)
        d = Draft(self.aclaude, self.system, key_of(text), self.state["history"] + [{"role": "user", "content": user}])
        d.user = user
        return d

    def start_draft(self, text):
        """Called while you pause: Claude drafts a reply to what you have said so far."""
        state = self.state
        if not text:
            return
        old = state.get("draft")
        if old and old.key == key_of(text):
            return
        if old:
            old.cancel()
        state["draft"] = self.new_draft(text, may_wait=True)
        if state.get("voice") is None:  # open the voice connection now, so it is ready when you finish
            state["voice"] = asyncio.create_task(Voice(self.g, self.voice_id, self.pron_id).open())

    def verdict(self, text):
        d = self.state.get("draft")
        if not d or d.key != key_of(text) or (d.done and d.error):
            return None
        tag = d.tag()
        return None if tag is None else ("WAIT" if tag == "WAIT" else "GO")

    def respond(self, heard, domain):
        """Your answer is over: start the reply (the draft, if it was written for these exact words) and return it
        as a Talk that is already under way."""
        state = self.state
        final = heard["commit"]["text"]
        d = state.get("draft")
        reused = bool(d and d.key == key_of(final) and not (d.done and d.error) and d.tag() != "WAIT")
        if not reused:
            if d:
                d.cancel()
            d = self.new_draft(final, may_wait=False)
        vt = state.get("voice")
        state["draft"], state["voice"] = None, None

        async def voice_ready():
            voice = None
            if vt is not None:
                try:
                    voice = await vt
                    if time.perf_counter() - voice.opened > 20:  # too old to trust: a fresh one
                        background(voice.close())
                        voice = None
                except Exception:
                    voice = None
            return voice or await Voice(self.g, self.voice_id, self.pron_id).open()

        holder = {}
        if reused and d.tag() is None:  # the request for a replacement is written now, as things stand now
            holder["user"], holder["history"] = self.turn_message(final, may_wait=False), list(state["history"])
            pieces = self.guarded(d, final, holder)
        else:
            pieces = d.chunks()
        talk = Talk(self, pieces, domain, voice_ready(), "reply", draft=d, user=d.user,
                    after_wall=heard.get("speech_end_wall"))
        holder["talk"] = talk
        talk.reused = reused
        return talk

    async def guarded(self, d, final, holder):
        """A reused draft whose tag is not known yet. It was written while you paused, so it may say [WAIT], but your
        answer is over (you pressed Enter, or the silence ran long): if it says [WAIT], Claude writes a new reply
        that may not wait. The interviewer never stays silent after your answer."""
        held, decided = [], False
        async for p in d.chunks():
            if decided:
                yield p
                continue
            held.append(p)
            tag = d.tag()
            if tag is None:
                continue
            if tag == "WAIT":
                d.cancel()
                nd = Draft(self.aclaude, self.system, key_of(final),
                           holder["history"] + [{"role": "user", "content": holder["user"]}])
                nd.user = holder["user"]
                talk = holder.get("talk")
                if talk is not None:  # so that stopping the reply stops this draft, and the history records it
                    talk.draft, talk.user = nd, nd.user
                async for q in nd.chunks():
                    yield q
                return
            decided = True
            for q in held:
                yield q
            held = []
        for q in held:
            yield q

    def user_talking(self):
        """True while your voice is on the microphone now: the reply's first sound waits for you a moment."""
        levels = self.listener.levels if self.listener else []
        if len(levels) < 8:
            return False
        bar = answer_level(self.lv)  # (speech dips between words: some voice in the last 0.64 s)
        return sum(1 for v in levels[-8:] if v > bar) >= 2

    def announce_failure(self, talk):
        """Say at once that the interviewer's reply failed, before you are asked to speak."""
        if talk.announced or talk.error is None:
            return
        talk.announced = True
        e = talk.error
        written = TAGS.sub("", talk.written()).strip()
        say_line(f"\n   (the interviewer's voice failed: {type(e).__name__}: {e}"
                 + (f". It meant to say: {written})" if written else ")"))
        self.log("talk_failed", error=f"{type(e).__name__}: {e}")

    async def stop_all(self):
        """Stop the reply in progress and Claude's draft, and close a voice opened in advance (Ctrl+C, an error)."""
        talk = getattr(self, "talk", None)
        if talk is not None and not talk.interrupted and (not talk.task.done() or self.speaker.playing()):
            await talk.stop()  # (its audio may have all arrived and still be playing)
        d, v = self.state.get("draft"), self.state.get("voice")
        if d is not None:
            d.cancel()
        if v is not None:
            if not v.done():
                v.cancel()
            elif not v.cancelled() and v.exception() is None:
                await v.result().close()

    def settle(self, talk, cut_in_reason):
        """When the interviewer has finished, or been cut off: record what you heard, and move through the plan."""
        if talk is None or talk.applied:
            return
        talk.applied = True
        state = self.state
        failed = talk.error is not None and not cut_in_reason
        if failed:
            self.announce_failure(talk)
        if cut_in_reason or failed:
            spoken, heard_s = talk.spoken(), talk.heard_s()
            if cut_in_reason:
                content = (f"[{talk.tag or 'NEXT'}] {spoken} [the candidate cut in here]" if spoken else
                           "[the candidate cut in before you said anything]")
                state["cut_in"] = spoken
            else:  # the candidate heard part of it, and read it all on screen ("It meant to say: ...")
                written = TAGS.sub("", talk.written()).strip()
                content = (f"[{talk.tag or 'NEXT'}] {written} [your voice failed after \"{spoken}\": the candidate read "
                           "the rest on screen]" if written else
                           "[your voice failed: the candidate heard nothing of this reply]")
                state["cut_in"] = None
            # cut off at once: you were still answering, so stay on the same question
            moves = heard_s >= 1.5 if cut_in_reason else bool(TAGS.sub("", talk.written()).strip())
        else:
            content, moves = talk.written() or "[NEXT]", True
            state["cut_in"] = None
        if talk.kind == "opening":
            state["history"] = [{"role": "user", "content": "[The call starts.]"},
                                {"role": "assistant", "content": content}]
            return
        state["history"] += [{"role": "user", "content": talk.user}, {"role": "assistant", "content": content}]
        if not moves or talk.tag in ("CLARIFY", "END", "WAIT", None):
            return
        if talk.tag == "FOLLOW" and state["followups"] < 1:
            state["followups"] += 1
        else:
            state["q"] += 1
            state["followups"] = 0

    async def run(self, first_name):
        state, qs = self.state, self.questions
        about = (f"with about {len(qs)} questions" + (", some about the code in your GitHub projects"
                                                      if self.kb.code else ""))
        opening = (f"Hi {first_name}, thanks for joining. This is a practice interview for the {self.role} role, "
                   f"{about}. Take your time: pauses are fine, and you can cut in whenever you like. "
                   f"{qs[0]['question']}")
        talk = self.talk = Talk(self, one_piece("[NEXT] " + opening), self.domain_for(qs[0]),
                                Voice(self.g, self.voice_id, self.pron_id).open(), "opening", text="[NEXT] " + opening)
        pending, asked, n, failures, fresh = None, opening, 0, 0, None
        try:
            while True:
                state["last_turn"] = n + 1 >= self.max_turns  # the answer about to be given is the last one
                heard = await self.listener.turn(talk, self.lv, self.start_draft, self.verdict, on_switch=self.settle)
                fresh = heard if heard["commit"] and heard["commit"].get("text") else None  # not recorded yet
                if talk is not None:
                    await talk.wait()
                    self.settle(talk, None)
                    said = talk.result()
                    if said["error"] and not said["interrupted"]:  # the voice or Claude failed: say so, carry on
                        failures += 1
                        self.announce_failure(talk)  # (already said when its voice ended, as a rule)
                        if failures >= 3:
                            raise said["error"]
                    else:
                        failures = 0
                    if pending:
                        self.turns.append({**pending, "reply": said})
                        pending = None
                    asked = said["text"]
                    if said["tag"] == "END" and not said["interrupted"]:
                        break
                if not heard["commit"] or not heard["commit"].get("text"):
                    if talk is not None and talk.tag == "END":
                        break
                    say_line("   (I did not hear anything: go ahead whenever you are ready.)")
                    talk = self.talk = None
                    continue
                n += 1
                q = qs[min(state["q"], len(qs) - 1)]
                self.show_heard(heard)
                pending, fresh = {"n": n, "qid": q["id"], "asked": asked, "heard": heard}, None
                if n > self.max_turns + 3:  # cut-ins kept the interview going: stop here
                    break
                talk = self.talk = self.respond(heard, self.domain_for(q))
        finally:  # whatever ended it (Ctrl+C, an error), your last answers go into the report
            if pending:
                self.turns.append({**pending, "reply": None})
            if fresh:  # stopped in the moment after this answer was heard
                q = qs[min(state["q"], len(qs) - 1)]
                self.turns.append({"n": n + 1, "qid": q["id"], "asked": asked, "heard": fresh, "reply": None})
        await self.speaker.drained()

    def show_heard(self, heard):
        c = heard["commit"]
        for h in heard["holds"]:
            say_line(f"   kept listening: Gradium predicted silence at {h['p'][2]:.2f}, but {h['why']} "
                     f"(...{h['text'][-40:]})")
        if heard["pauses"]:
            say_line("   thinking pauses waited out: " + ", ".join(f"{b - a:.1f} s" for a, b in heard["pauses"]))
        ignored = []
        if heard["echo"]:
            ignored.append(f"{len(heard['echo'])} of the interviewer's own words heard back")
        if heard["noise"]:
            ignored.append(f"{len(heard['noise'])} words of noise or echo")
        note = f"; ignored {' and '.join(ignored)}" if ignored else ""
        say_line(f"   end of answer decided by {c.get('by', '?')} (Gradium request {heard['request_id']}){note}")


# ------------------------------------------------------------------------------------------------ sound check
CHECK_TEXT = ("This is a quick sound check before your interview. I am talking so that I can hear how much of my "
              "voice comes back through your microphone, and how well I can hear you over it.")
SOUND_CHECK_FILE = os.path.join(HERE, "sound_check.json")


def pcm_of(wav_bytes):
    """16-bit samples and sample rate of a WAV file, even when its header gives no length (streamed WAV)."""
    fmt = wav_bytes.find(b"fmt ")
    channels = int.from_bytes(wav_bytes[fmt + 10:fmt + 12], "little")
    rate = int.from_bytes(wav_bytes[fmt + 12:fmt + 16], "little")
    data = wav_bytes[wav_bytes.find(b"data", fmt) + 8:]
    x = np.frombuffer(data[: len(data) // 2 * 2], dtype=np.int16)
    if channels == 2:
        x = x[: len(x) // 2 * 2].reshape(-1, 2).mean(axis=1).astype(np.int16)
    return x, rate


async def play_and_listen(mic, speaker, pcm_bytes, after_s=0.8):
    """Play the interviewer's voice. Returns the microphone's loudness for each 80 ms chunk while it was heard, the
    same for `after_s` seconds after it stopped, and how long after a loud block was heard its echo reached the
    microphone (None if no echo came)."""
    mic.listen()
    speaker.begin()
    t0 = time.perf_counter()
    speaker.play(pcm_bytes)
    levels, after, started, quiet_since, first_echo = [], [], False, None, None
    try:
        while True:
            async with asyncio.timeout(2.0):  # not wait_for: on Python 3.11 it can swallow Ctrl+C
                chunk = await mic.read()
            level = mic.loudness(chunk)
            audible = speaker.level_at(mic.wall) > 300
            started = started or speaker.written > 0
            if audible:
                levels.append(level)
                if first_echo is None and level > 150:
                    first_echo = mic.wall
            if quiet_since is not None:
                after.append(level)
            if started and not speaker.playing():
                quiet_since = quiet_since or time.perf_counter()
                if time.perf_counter() - quiet_since > after_s:
                    break
    finally:
        mic.pause()
    with speaker.lock:
        first_loud = next((t for t, v in speaker.levels if t > t0 and v > 300), None)
    delay = (round(max(0.0, first_echo - first_loud), 2)
             if first_echo is not None and first_loud is not None else None)
    return levels, after, delay


async def sound_check(g, mic, speaker, voice_id, quiet, voice, floor, devices, redo=False):
    """Measure, with the interviewer's real voice, how much of it your microphone hears back and how loud you are
    when you talk over it, and choose the cut-in levels from that. Saved, and reused for a day on the same devices."""
    saved = {}
    with contextlib.suppress(Exception):
        saved = json.load(open(SOUND_CHECK_FILE, encoding="utf-8"))
    fresh = saved.get("devices") == devices and time.time() - saved.get("when", 0) < 24 * 3600
    if fresh and not redo:
        lv = choose_levels(quiet, voice, floor, saved["echo"], saved.get("over") or [], saved.get("after"))
        lv["echo_delay"] = (saved["echo_delay"] if saved.get("echo_delay") is not None
                            else estimate_echo_delay(saved["echo"]))
        lv["source"] = "the sound check from " + time.strftime("%H:%M", time.localtime(saved["when"]))
        return lv
    clip = os.path.join(HERE, f"sound_check_{voice_id}.wav")
    if not os.path.exists(clip):
        body = {"text": CHECK_TEXT, "voice_id": voice_id, "output_format": "wav", "only_audio": True}
        r = await asyncio.to_thread(g.call, "POST", "/post/speech/tts", json=body)
        open(clip, "wb").write(r.content)
    x, rate = pcm_of(open(clip, "rb").read())
    pcm = resample(x, rate, RATE).tobytes()
    say_line("\nSound check (about 20 seconds), so you can cut in on the interviewer without it hearing itself.")
    say_line("   Part 1: stay quiet while the interviewer's voice plays.")
    echo, _, delay = await play_and_listen(mic, speaker, pcm)
    say_line('   Part 2: now talk over it. Keep saying "Sorry, could you say that again?" until it stops.')
    await asyncio.sleep(1.5)
    over, after, _ = await play_and_listen(mic, speaker, pcm)
    if delay is None:
        delay = estimate_echo_delay(echo)
    lv = choose_levels(quiet, voice, floor, echo, over, after)
    lv["echo_delay"] = delay
    with contextlib.suppress(Exception):
        json.dump({"devices": devices, "when": time.time(), "echo": [round(v, 1) for v in echo],
                   "over": [round(v, 1) for v in over], "after": [round(v, 1) for v in after],
                   "echo_delay": delay}, open(SOUND_CHECK_FILE, "w", encoding="utf-8"))
    return lv


def describe_levels(lv):
    if lv["threshold"] >= NO_VOICE_CUT_IN:
        line = (f"   cutting in by voice: off while the interviewer talks; your answer counts from loudness "
                f"{answer_level(lv):.0f} ({lv['source']})")
    else:
        line = (f"   cut-in level {lv['threshold']:.0f} while the interviewer talks; your answer counts from loudness "
                f"{answer_level(lv):.0f} ({lv['source']})")
    if "echo_worst" in lv and lv["threshold"] < NO_VOICE_CUT_IN:
        line += f"; its echo reaches that level in at most {lv['echo_worst']} chunks of a second"
    if lv.get("half_duplex"):
        line += ("\n   While the interviewer's voice plays through your speakers, your laptop mutes your microphone "
                 f"(your voice read about {lv.get('voice', 0):,.0f} normally, and at most {lv.get('over_max', 0):,.0f} "
                 "over it: that is Windows' echo cancellation, inside the sound chip). So to interrupt the "
                 "interviewer, press Enter, then speak a moment later. With earphones you can interrupt just by "
                 "talking: run with --sound-check to check them. Otherwise, answer when it has finished.")
        if lv.get("not_heard"):
            line += ("\n   (I did not hear you at all in part 2. If you wear earphones, run with --sound-check and keep "
                     "talking until the voice stops.)")
    elif lv.get("over_ok") is False:
        line += ("\n   I could not hear you clearly over the interviewer: your laptop's echo canceller turns your "
                 "voice down while it plays. To interrupt it, press Enter, or use earphones. You can always answer "
                 "normally when it has finished.")
    elif "over_reach" in lv:
        line += (f"; talking over it, you typically reached it in {lv['over_reach']:.0f} of 13 chunks: cutting in "
                 "by voice works")
    return line


REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "overall": {"type": "string"},
        "answers": {"type": "array", "items": {
            "type": "object",
            "properties": {"question": {"type": "string"}, "score": {"type": "integer"},
                           "strengths": {"type": "string"}, "gaps": {"type": "string"},
                           "say_next_time": {"type": "string"}},
            "required": ["question", "score", "strengths", "gaps", "say_next_time"], "additionalProperties": False}},
        "study_next": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["overall", "answers", "study_next"],
    "additionalProperties": False,
}


def cut_note(t):
    return " (cutting in while the interviewer talked)" if t["heard"].get("cut_in") else ""


def transcript_lines(iv):
    lines = ["## Transcript", ""]
    for t in iv.turns:
        lines += [f"**Interviewer:** {t['asked']}", "",
                  f"**You**{cut_note(t)} (Gradium request {t['heard']['request_id']}): {t['heard']['commit']['text']}",
                  ""]
    return lines


def write_report(claude, iv, role, name, out_dir):
    transcript = "\n\n".join(f"Interviewer: {t['asked']}\nCandidate (as heard){cut_note(t)}: "
                             f"{t['heard']['commit']['text']}" for t in iv.turns)
    report = ask_claude(
        claude,
        f"You are an honest, encouraging interview coach for a {role} role. Score every answer from 1 (poor) to 5 "
        "(excellent) against the plan's points for a strong answer. Be specific: name what was missing. 'say_next_time' "
        "is one or two sentences the candidate could say. 'study_next' lists three topics to study, most useful first.",
        f"The plan:\n{json.dumps(iv.questions, indent=1)}\n\nThe interview:\n{transcript}", schema=REPORT_SCHEMA,
        effort="medium", max_tokens=12000)
    lines = [f"# Interview Twin report: {name}, {role}", "", report["overall"], ""]
    for a in report["answers"]:
        lines += [f"## {a['score']}/5: {a['question']}", f"- Strengths: {a['strengths']}", f"- Gaps: {a['gaps']}",
                  f"- Next time, say: {a['say_next_time']}", ""]
    lines += ["## Study next"] + [f"{i}. {s}" for i, s in enumerate(report["study_next"], 1)]
    lines += [""] + transcript_lines(iv)
    path = os.path.join(out_dir, "interview_report.md")
    open(path, "w", encoding="utf-8").write("\n".join(lines))
    return path, "\n".join(lines[:4 + 5 * len(report["answers"])])


# ------------------------------------------------------------------------------------------------ main
def resume_name(text):
    """The candidate's name: the first short line of the resume made only of words, not "Resume" or "CV"."""
    for line in text.splitlines()[:15]:
        s = line.strip().strip("#*").strip()
        words = s.split()
        if 1 <= len(words) <= 4 and all(re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", w) for w in words) and \
                not re.search(r"(?i)\b(resume|résumé|curriculum|vitae|cv)\b", s):
            return s.title() if s.isupper() else s
    return "there"


def start_keyboard(loop, on_enter):
    """Each Enter you press calls on_enter in the event loop (a thread waits for the keyboard). Keys typed before the
    interview started (still waiting in the console) are dropped: they must not cut off the opening."""
    if os.name == "nt":
        with contextlib.suppress(Exception):
            import msvcrt
            while msvcrt.kbhit():
                msvcrt.getwch()
    armed = time.perf_counter() + 0.3  # lines typed earlier come back at once; a real press comes later

    def run():
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                return
            if not line:  # no keyboard (input closed)
                say_line("   (this window gives the program no keyboard input, so Enter does nothing here)")
                return
            if time.perf_counter() < armed:
                continue
            loop.call_soon_threadsafe(on_enter)
    threading.Thread(target=run, daemon=True).start()


def pick_file():
    """A window to choose the resume file. Empty when the window cannot open or nothing is chosen."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        path = filedialog.askopenfilename(parent=root, title="Choose your resume (PDF, Word or text)",
                                          filetypes=[("Resumes", "*.pdf *.docx *.txt *.md"), ("All files", "*.*")])
        root.destroy()
        return path or ""
    except Exception:
        return ""


def ask(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def choose_role(given):
    if given:
        return given
    names = list(ROLES)
    say_line("Which role are you interviewing for?")
    for i, r in enumerate(names, 1):
        say_line(f"  {i}. {r}")
    answer = ask(f"Type a number, or the name of another role, then Enter [{names.index('ML Engineer') + 1}]: ")
    if not answer:
        return "ML Engineer"
    if answer.isdigit() and 1 <= int(answer) <= len(names):
        return names[int(answer) - 1]
    return answer


def choose_resume(given):
    """Your resume: from --resume, or a file window, or a typed path. Returns (text, links, where it came from)."""
    if given and given.lower() != "sample":
        path = given
    elif given:
        path = ""
    else:
        say_line("\nYour resume: choose the file in the window that has just opened (PDF, Word or text).")
        path = pick_file()
        if not path:
            path = ask("No file chosen. Paste the path to your resume (or drag the file here), "
                       "or press Enter to use a sample resume: ")
    while True:
        path = path.strip().strip('"').strip("'").strip()
        if not path:
            return SAMPLE_RESUME, [], "the sample resume of a fictional candidate"
        if os.path.isfile(path):
            try:
                text, links = read_resume(path)
            except Exception as e:
                text, links = "", []
                say_line(f"   Could not read it: {type(e).__name__}: {e}")
            if len(text.split()) >= 30:
                return text, links, path
            say_line("   That file has (almost) no text I can read: a scanned image, perhaps. Try a PDF exported "
                     "from Word or Google Docs.")
        else:
            say_line(f"   There is no file at {path}")
        path = ask("Path to your resume, or Enter for the sample resume: ")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Interview Twin, live: a spoken practice interview.")
    p.add_argument("--role", default="", help=f"one of: {', '.join(ROLES)}; or any role name (default: asks)")
    p.add_argument("--resume", default="", help="your resume: .pdf, .docx, .md or .txt; 'sample' for the sample "
                                                "resume (default: a window opens to choose it)")
    p.add_argument("--questions", type=int, default=6, help="planned questions (default 6)")
    p.add_argument("--max-turns", type=int, default=9, help="answers in the whole interview, follow-ups included")
    p.add_argument("--voice", default="Lydia", help="interviewer voice name in Gradium's catalog (default Lydia)")
    p.add_argument("--no-github", action="store_true", help="do not read the GitHub projects in the resume")
    p.add_argument("--input-device", type=int, default=None, help="microphone number from --list-devices")
    p.add_argument("--output-device", type=int, default=None, help="speaker number from --list-devices")
    p.add_argument("--list-devices", action="store_true", help="list microphones and speakers, then stop")
    p.add_argument("--mic-test", action="store_true", help="show your microphone's loudness for 10 seconds, then stop")
    p.add_argument("--sound-check", action="store_true", help="redo the sound check (it is reused for a day)")
    p.add_argument("--skip-sound-check", action="store_true", help="no sound check: default cut-in levels")
    p.add_argument("--sound-check-only", action="store_true",
                   help="only measure the room and do the sound check (about 30 seconds), then stop")
    p.add_argument("--out", default=HERE, help="folder for the report and the recording (default: this folder)")
    return p.parse_args(argv)


async def main(args):
    if args.list_devices:
        print(sd.query_devices())
        print("Default microphone and speaker:", sd.default.device)
        return
    if args.mic_test:
        mic = Microphone(args.input_device)
        mic.start(asyncio.get_running_loop())
        say_line("Talk for 10 seconds. Each line shows how loud the microphone hears you (silence is near 0):")
        mic.listen()
        end, levels = time.perf_counter() + 10, []
        while time.perf_counter() < end:
            levels.append(mic.loudness(await mic.read()))
            if len(levels) % 4 == 0:  # about three lines a second
                level = max(levels[-4:])
                say_line(f"{level:7.0f} " + "#" * min(60, int(level / 50)))
        mic.close()
        loudest = max(levels) if levels else 0
        say_line("\nThe microphone works." if loudest > 200 else
                 "\nThe microphone gave (almost) only silence. In Windows Settings > Privacy & security > Microphone, "
                 "turn on access for the app you started this from, and check the microphone is not muted.")
        return
    say_line("Interview Twin, live\n")
    g = Gradium(key_from_env_or_ask("GRADIUM_API_KEY", "Gradium API key", gradium_key_problem))
    if not args.sound_check_only:  # the sound check needs no Claude
        key_from_env_or_ask("ANTHROPIC_API_KEY", "Anthropic API key", anthropic_key_problem)
        claude, aclaude = anthropic.Anthropic(), anthropic.AsyncAnthropic()

    if args.sound_check_only:
        args.sound_check = True
        role, text, links, source, name = "", "", [], "", "there"
    else:
        role = choose_role(args.role)
        text, links, source = choose_resume(args.resume)
        name = resume_name(text)
    if not args.sound_check_only:
        say_line(f"Role: {role}. Resume: {source} ({len(text.split())} words), for {name}.")
        if not args.no_github and not github_repos(text, links):
            extra = ask("I found no GitHub links in it. Paste links to your GitHub projects or profile to be asked "
                        "about your code (or press Enter to skip): ")
            links = list(links) + extra.replace(",", " ").split()

    mic, speaker = Microphone(args.input_device), Speaker(args.output_device)
    mic.start(asyncio.get_running_loop())
    say_line(f"\nMicrophone: {sd.query_devices(mic.device if mic.device is not None else sd.default.device[0])['name']}"
             f" at {mic.rate} Hz. Speaker at {speaker.rate} Hz.")
    quiet, voice = await mic.calibrate(say_line)
    say_line(f"   room {quiet:.0f}, your voice {voice:.0f}: sound above {mic.floor:.0f} counts as speech")

    voice_name, voice_id = await asyncio.to_thread(pick_voice, g, [args.voice, "Lydia", "Sydney", "Marlowe"])
    try:
        pron_id = await asyncio.to_thread(pronunciation_dictionary, g)
    except (RuntimeError, KeyError, ValueError):
        pron_id = None
    say_line(f"Interviewer voice: {voice_name}.")
    devices = [str(sd.query_devices(mic.device if mic.device is not None else sd.default.device[0])["name"]),
               str(sd.query_devices(args.output_device if args.output_device is not None
                                    else sd.default.device[1])["name"]), voice_id]
    if args.skip_sound_check:
        lv = default_levels(quiet, voice, mic.floor)
    else:
        try:
            lv = await sound_check(g, mic, speaker, voice_id, quiet, voice, mic.floor, devices, args.sound_check)
        except Exception as e:  # the interview still works with the default levels
            say_line(f"   (the sound check failed: {type(e).__name__}: {e}; using default levels)")
            lv = default_levels(quiet, voice, mic.floor)
    say_line(describe_levels(lv))
    if args.sound_check_only:
        mic.close()
        speaker.close()
        return
    say_line("\nReading the GitHub projects in your resume..." if not args.no_github else "Skipping GitHub.")
    kb = await asyncio.to_thread(Knowledge, text, links, not args.no_github)
    focus = ROLES.get(role, "the core skills of this role")
    say_line(f"Planning {args.questions} questions for the {role} role with Claude...")
    questions, about = await asyncio.to_thread(plan_interview, claude, kb, role, focus, args.questions)
    say_line(f"   {about}")
    say_line("\nThe interview starts now. Answer out loud; pauses to think are fine. Press Enter to interrupt the "
             "interviewer" + (" (or just start talking)" if not lv.get("half_duplex") and lv.get("over_ok") else "") +
             ", and press Enter when you have finished an answer to hear the reply at once. Ctrl+C ends early.")

    debug_dir = os.path.join(args.out, "debug")
    os.makedirs(debug_dir, exist_ok=True)
    log = DebugLog(os.path.join(debug_dir, "events.jsonl"))
    log("start", role=role, levels=lv, mic_rate=mic.rate, floor=mic.floor, quiet=quiet, voice=voice,
        proxy=bool(https_proxy("api.gradium.ai")))
    boost = kb.boost_terms()
    listener = Listener(g, mic, speaker, boost, log)
    iv = Interview(g, aclaude, kb, questions, role, focus, voice_id, pron_id, mic, speaker, boost, args.max_turns,
                   listener=listener, lv=lv, log=log)
    mic.recording, speaker.recording = Recording(mic.rate), Recording(RATE)
    try:
        await listener.start()
        start_keyboard(asyncio.get_running_loop(), listener.key)
        await iv.run(name.split()[0] if name != "there" else "there")
    except (KeyboardInterrupt, asyncio.CancelledError):
        say_line("\nStopped.")
    except Exception as e:  # keep the answers so far: the report and recording are still written
        say_line(f"\nThe interview stopped: {type(e).__name__}: {e}")
        log("stopped", error=f"{type(e).__name__}: {e}")
    finally:
        with contextlib.suppress(BaseException):  # the reply in progress stops too (not after "Stopped.")
            async with asyncio.timeout(3):
                await iv.stop_all()
        speaker.stop()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(listener.close(), timeout=5)
        mic.close()
    session = mix([mic.recording, speaker.recording])
    if len(session):
        rec_path = os.path.join(args.out, "interview_session.wav")
        open(rec_path, "wb").write(to_wav(session, STT_RATE))
        say_line(f"\nThe whole call is saved as {rec_path} ({len(session) / STT_RATE / 60:.1f} minutes)")
    with contextlib.suppress(Exception):  # for finding problems: what the microphone sent, and what you heard
        if listener.pcm:
            open(os.path.join(debug_dir, "microphone.wav"), "wb").write(
                to_wav(np.frombuffer(b"".join(listener.pcm), dtype=np.int16), mic.rate))
        voice_track = mix([speaker.recording])
        if len(voice_track):
            open(os.path.join(debug_dir, "interviewer.wav"), "wb").write(to_wav(voice_track, STT_RATE))
        log("end", turns=len(iv.turns), streams=listener.stream_no, request_ids=listener.request_ids_all)
        log.close()
        say_line(f"Details for finding problems: {debug_dir}")
    if iv.turns:
        say_line("Writing the coach's report...")
        try:
            path, summary = await asyncio.to_thread(write_report, claude, iv, role, name, args.out)
            say_line("\n" + summary + f"\n\nFull report and transcript: {path}")
        except Exception as e:  # the transcript of your answers is still kept
            path = os.path.join(args.out, "interview_report.md")
            with contextlib.suppress(Exception):
                open(path, "w", encoding="utf-8").write("\n".join(
                    [f"# Interview Twin transcript: {name}, {role}", "", "(The coach's report could not be written.)",
                     ""] + transcript_lines(iv)))
            say_line(f"   (the coach's report failed: {type(e).__name__}: {e}. Your transcript is saved in {path})")
    speaker.close()


if __name__ == "__main__":
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        print("\nStopped.")

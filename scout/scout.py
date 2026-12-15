"""Model scout: monthly check for better open-weight MLX models.

  python scout.py discover            list new MLX models that fit, no downloads
  python scout.py run [--force]       full run now: discover, test, score, scorecard
  python scout.py try <name|repo>...  test named models against your current ones now
                                      (evals/try-<date>/: scorecard.md and a blind answers.md)
  python scout.py auto                what launchd calls every 30 min: runs once a month,
                                      overnight, or when the Mac is idle on power; pauses
                                      and resumes later if you come back mid-run;
                                      never starts on Saturday or Sunday
  python scout.py gen <repo> <out>    (internal) generate answers for one model with mlx-lm
  python scout.py gen-omlx <repo> <out>  (internal) same, through oMLX (oQ and newer formats)
  python scout.py rescore <month>     re-judge and rebuild a scorecard (e.g. 2026-12)

Everything it writes goes to ~/.local-ai/evals/<YYYY-MM>/, outside the repo.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from itertools import zip_longest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIG = json.loads((REPO / "config" / "scout.json").read_text())
sys.path.insert(0, str(Path(__file__).resolve().parent))
from models import current as _current_models  # noqa: E402

CONFIG["champions"] = _current_models()  # your picks in ~/.local-ai/models.json win over the repo's
_TASKFILE = json.loads((REPO / "evals" / "tasks.json").read_text())
TASKS = _TASKFILE["tasks"]
TASKS_VERSION = _TASKFILE.get("version", 1)
HOME = Path(os.environ.get("LOCAL_AI_HOME", Path.home() / ".local-ai")).expanduser()
EVALS = HOME / "evals"
OMLX = Path("/opt/homebrew/opt/omlx/bin/omlx")  # a real Homebrew install wins; else the oMLX app's CLI shim
if not OMLX.exists():
    OMLX = Path.home() / ".omlx" / "bin" / "omlx"
OMLX_SETTINGS = Path.home() / ".omlx" / "settings.json"
OMLX_URL = "http://127.0.0.1:8000"
HF_API = "https://huggingface.co/api"
os.environ.setdefault("HF_HUB_VERBOSITY", "error")  # no "unauthenticated requests" nag; no token needed
SYSTEM = ("You are a knowledgeable, practical assistant for an enterprise architect. "
          "Be accurate and complete; go into detail where it helps. Use plain language.")
# quality over speed: models think before answering and get a generous budget
THINKING = CONFIG.get("thinking", True)
TEMPERATURE = CONFIG.get("temperature", 0.6)
GEN_SETTINGS = {"thinking": THINKING, "max_tokens": CONFIG["max_tokens"], "temperature": TEMPERATURE,
                "system": SYSTEM}


def log(msg: str) -> None:
    print(f"{dt.datetime.now():%H:%M:%S} {msg}", flush=True)


def notify(msg: str, title: str = "Model scout") -> None:
    if sys.platform == "darwin":
        msg = msg.replace('"', "'")
        subprocess.run(["/usr/bin/osascript", "-e", f'display notification "{msg}" with title "{title}"'],
                       capture_output=True)


def month_dir(month: str | None = None) -> Path:
    return EVALS / (month or f"{dt.date.today():%Y-%m}")


# ---------------------------------------------------------------- discover
def _get(url: str, params: dict | None = None):
    import httpx

    r = httpx.get(url, params=params, timeout=30, follow_redirects=True)
    r.raise_for_status()
    return r.json()


def model_size_gb(repo: str) -> float | None:
    try:
        info = _get(f"{HF_API}/models/{repo}", {"blobs": "true"})
    except Exception:
        return None
    total = sum(s.get("size") or 0 for s in info.get("siblings", [])
                if s.get("rfilename", "").endswith(".safetensors"))
    return round(total / 1e9, 1) if total else None


KNOWN_QUANT_MODES = {"affine", "mxfp4", "mxfp8", "nvfp4"}


def preflight(repo: str) -> tuple[str | None, str]:
    """Which runtime can test this model: "mlx" (plain mlx-lm), "omlx", or None (skip, with why).

    Checked from config.json before any download. Catches the ways challengers failed
    in past runs: custom Python code (trust_remote_code), oMLX's own oQ quantisation
    (oMLX runs it, plain mlx-lm can't), other unknown formats, and model types the
    installed mlx-lm doesn't know yet (oMLX often ships support sooner).
    """
    try:
        import httpx

        r = httpx.get(f"https://huggingface.co/{repo}/resolve/main/config.json", timeout=20,
                      follow_redirects=True)
        r.raise_for_status()
        cfg = r.json()
    except Exception:
        return "mlx", ""  # can't tell; gen will find out
    if cfg.get("auto_map"):
        return None, "needs custom model code"
    q = cfg.get("quantization") or cfg.get("quantization_config") or {}
    if re.search(r"(^|[-_])oq[\d.]+", repo.split("/")[-1], re.I) or "oq" in json.dumps(q).lower():
        return "omlx", "oMLX oQ format"
    if isinstance(q, dict):
        mode = q.get("mode", "affine")
        method = q.get("quant_method")
        if mode not in KNOWN_QUANT_MODES or (method and method not in KNOWN_QUANT_MODES):
            return None, f"non-standard quantisation ({method or mode})"
    mt = cfg.get("model_type", "")
    try:
        import importlib
        import importlib.util

        importlib.invalidate_caches()
        import mlx_lm  # noqa: F401
    except Exception:
        return "mlx", ""  # not on the Mac; gen will find out
    try:
        from mlx_lm.utils import MODEL_REMAPPING
        mt = MODEL_REMAPPING.get(mt, mt)
    except Exception:
        pass
    if importlib.util.find_spec(f"mlx_lm.models.{mt.replace('-', '_')}") is None:
        if not omlx_supports(mt):
            return None, f"neither mlx-lm nor oMLX can run '{mt}' models yet"
        return "omlx", f"new model type '{mt}'"
    return "mlx", ""


OMLX_APP = Path("/Applications/oMLX.app")
OMLX_BREW = Path("/opt/homebrew/opt/omlx/libexec")  # Homebrew install


def omlx_supports(model_type: str) -> bool:
    """Does the mlx-lm bundled with oMLX (app or Homebrew) know this model type? True if we can't tell."""
    dirs = list(OMLX_APP.glob("Contents/**/site-packages/mlx_lm/models")) if OMLX_APP.exists() else []
    dirs += list(OMLX_BREW.glob("lib/python*/site-packages/mlx_lm/models")) if OMLX_BREW.exists() else []
    if not dirs:
        return True
    name = model_type.replace("-", "_")
    if any((d / f"{name}.py").exists() or (d / name).is_dir() for d in dirs):
        return True
    # oMLX also maps some new types onto other mlx-lm code itself (qwen4_moe -> qwen4_exp in 0.8.5+),
    # so look for the type's name in oMLX's own model lists too
    for d in dirs:
        pkg = d.parent.parent / "omlx"  # site-packages/omlx
        for f in ("model_settings.py", "model_discovery.py"):
            try:
                if f'"{model_type}"' in (pkg / f).read_text(errors="ignore"):
                    return True
            except OSError:
                pass
    return False


def upgrade_mlx_lm() -> None:
    """New model types land in mlx-lm every few weeks; update it before looking."""
    import shutil

    py = sys.executable
    uv = shutil.which("uv") or next((u for u in ("/opt/homebrew/bin/uv", "/usr/local/bin/uv")
                                      if Path(u).exists()), None)
    cmd = ([uv, "pip", "install", "--python", py, "-q", "--upgrade", "mlx-lm"] if uv
           else [py, "-m", "pip", "install", "-q", "--upgrade", "mlx-lm"])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        log("mlx-lm is up to date" if r.returncode == 0 else
            f"mlx-lm upgrade skipped: {(r.stderr or r.stdout).strip()[-200:]}")
    except Exception as e:
        log(f"mlx-lm upgrade skipped: {e}")


def family(repo: str) -> str:
    """'mlx-community/flint-oQ4e' and 'mlx-community/flint-oQ5e' are one model at two sizes."""
    name = repo.split("/")[-1].lower()
    name = re.sub(r"[-_.](mlx|ud|instruct|it|chat)(?=[-_.]|$)", "", name)
    name = re.sub(r"[-_.](\d+(\.\d+)?bit|q\d\w*|oq[\d.]+\w*|w\d+a\d+|affine\d*|g\d+|optiq)(?=[-_.]|$)",
                  "", name)
    return name.strip("-_.")


def role_of(repo: str) -> str:
    return "code" if re.search(r"coder|code", repo, re.I) else "chat"


def seen_models() -> set[str]:
    """Models already tested. A new test set (tasks.json version) makes them all worth testing again."""
    f, v = EVALS / "seen.json", EVALS / "seen-version"
    try:
        if int(v.read_text().strip()) != TASKS_VERSION:
            return set()
    except (OSError, ValueError):
        if TASKS_VERSION != 1:
            return set()
    return set(json.loads(f.read_text())) if f.exists() else set()


SKIPPED: list[dict] = []  # models passed over this run, with why (shown in the brief)


def note_skip(d: Path, repo: str, reason: str) -> None:
    f = d / "skipped.json"
    items = json.loads(f.read_text()) if f.exists() else []
    if not any(x["repo"] == repo for x in items):
        items.append({"repo": repo, "reason": reason})
    f.write_text(json.dumps(items, indent=2))


def llmfit_terms() -> list[str]:
    """Model names llmfit (open source, MIT) recommends for this Mac, per workload.

    llmfit knows which models fit the hardware and ranks them on quality, speed and
    context; the scout then finds an MLX build and actually tests it. Optional: if
    llmfit isn't installed (brew install llmfit), this returns nothing.
    """
    import shutil

    exe = shutil.which("llmfit") or next((x for x in ("/opt/homebrew/bin/llmfit", "/usr/local/bin/llmfit")
                                          if Path(x).exists()), None)
    lf = CONFIG.get("llmfit", {})
    if not exe or not lf.get("enabled", True):
        return []
    ok_fit = set(lf.get("fit_levels", ["perfect", "good"]))
    terms: list[str] = []
    for use in lf.get("use_cases", ["coding", "chat", "reasoning"]):
        try:
            r = subprocess.run([exe, "recommend", "--json", "--use-case", use, "--limit", str(lf.get("limit", 8))],
                               capture_output=True, text=True, timeout=120)
            data = json.loads(r.stdout)
        except Exception as e:
            log(f"llmfit {use}: {type(e).__name__}: {e}")
            continue
        models = data.get("models", []) if isinstance(data, dict) else data
        for m in models or []:
            if not isinstance(m, dict):
                continue
            fit = str(m.get("fit_level", "")).lower().replace(" ", "_")
            if fit and fit not in ok_fit:
                continue
            name = str(m.get("name") or m.get("id") or "").split("/")[-1]
            # "Qwen3-8B-MLX-4bit" -> "Qwen3-8B": search the model, then pick the MLX build
            name = re.sub(r"(?i)[-_.](mlx|gguf|instruct|it|\d+bit|q\d\w*|awq|gptq|fp\d+|bf16)(?=[-_.]|$).*", "", name)
            if name and name.lower() not in {t.lower() for t in terms}:
                terms.append(name)
    if terms:
        log(f"llmfit suggests: {', '.join(terms)}")
    return terms


def search_mlx(term: str, why: str, skip: set[str] = frozenset(), prefer: str = "") -> dict | None:
    """The most downloaded MLX build of <term> from the trusted sources (names with <prefer> first)."""
    exclude_re = [re.compile(x, re.I) for x in CONFIG.get("exclude_regex", [])]
    best = None
    for author in CONFIG["sources"]:
        try:
            items = _get(f"{HF_API}/models", {"author": author, "search": term, "sort": "downloads",
                                              "direction": "-1", "limit": "30"})
        except Exception:
            continue
        for m in items:
            repo = m.get("id", "")
            name = repo.lower()
            if (not repo or repo in skip or "mlx" not in name + " ".join(m.get("tags", [])).lower()
                    or any(x in name for x in CONFIG["exclude"]) or any(r.search(name) for r in exclude_re)):
                continue
            rank = (bool(prefer) and prefer in name, m.get("downloads", 0))
            if best is None or rank > best[0]:
                best = (rank, m)
    if not best:
        return None
    best = best[1]
    return {"repo": best["id"], "created": (best.get("createdAt") or "")[:10],
            "downloads": best.get("downloads", 0), "likes": best.get("likes", 0),
            "role": role_of(best["id"]), "source": why}


def discover() -> list[dict]:
    """New MLX models from the trusted sources, best first, that plain mlx-lm can run."""
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=CONFIG["lookback_days"])
    skip = seen_models() | set(CONFIG["champions"].values())
    exclude_re = [re.compile(x, re.I) for x in CONFIG.get("exclude_regex", [])]
    found, errors, queries = {}, 0, 0
    for author in CONFIG["sources"]:
        # newest uploads, plus this month's most downloaded, so a big release that is
        # a few weeks old isn't pushed out by hundreds of small re-uploads
        for sort, limit in (("createdAt", 500), ("downloads", 200)):
            queries += 1
            try:
                items = _get(f"{HF_API}/models", {"author": author, "sort": sort, "direction": "-1",
                                                  "limit": str(limit), "full": "false"})
            except Exception as e:
                log(f"discover {author} ({sort}): {e}")
                errors += 1
                continue
            for m in items:
                repo = m.get("id") or m.get("modelId", "")
                name = repo.lower()
                created = m.get("createdAt")
                if not repo or repo in skip or repo in found or not created:
                    continue
                if dt.datetime.fromisoformat(created.replace("Z", "+00:00")) < since:
                    continue
                if "mlx" not in name and "mlx" not in [t.lower() for t in m.get("tags", [])]:
                    continue
                if any(x in name for x in CONFIG["exclude"]) or any(r.search(name) for r in exclude_re):
                    continue
                if m.get("pipeline_tag") not in (None, "text-generation"):
                    continue
                found[repo] = {"repo": repo, "created": created[:10], "downloads": m.get("downloads", 0),
                               "likes": m.get("likes", 0), "role": role_of(repo)}
    if errors == queries:
        raise RuntimeError("Hugging Face unreachable; will try again next night")
    ranked = sorted(found.values(), key=lambda x: (x["downloads"] + 50 * x["likes"]), reverse=True)
    # models you asked for by name in config "also_test", whatever their age, go first;
    # then llmfit's picks for your hardware and fresh uploads take turns
    picks: list[dict] = []
    for term in CONFIG.get("also_test", []):
        m = search_mlx(term, f"also_test '{term}'", skip)
        if m:
            picks.append(m)
        else:
            log(f"  also_test '{term}': no MLX build found (or already tested)")
    suggested = [m for t in llmfit_terms() if (m := search_mlx(t, f"llmfit '{t}'", skip))]
    taken = {m["repo"] for m in picks}
    for a, b in zip_longest(suggested, ranked):
        for m in (a, b):
            if m and m["repo"] not in taken:
                picks.append(m)
                taken.add(m["repo"])
    ranked = picks
    fits = []
    families = {family(c) for c in CONFIG["champions"].values()}  # another build of a champion isn't new
    want = CONFIG["max_challengers"] + CONFIG.get("backup_challengers", 3)
    for m in ranked[:40]:
        if len(fits) >= want:
            break
        fam = family(m["repo"])
        if fam in families:
            continue  # already have the most popular size of this model
        gb = model_size_gb(m["repo"])
        if gb is None or gb > CONFIG["max_model_gb"]:
            continue
        if gb < CONFIG.get("min_model_gb", 0):
            log(f"  skip {m['repo']}: {gb} GB is too small to challenge your champions")
            SKIPPED.append({"repo": m["repo"], "reason": f"too small ({gb} GB)"})
            continue
        runtime, why = preflight(m["repo"])
        if not runtime:
            log(f"  skip {m['repo']}: {why}")
            SKIPPED.append({"repo": m["repo"], "reason": why})
            continue
        m["size_gb"] = gb
        m["runtime"] = runtime
        families.add(fam)
        fits.append(m)
    return fits


# ---------------------------------------------------------------- generate (one model per process)
def strip_think(text: str) -> str:
    """The answer without its reasoning. Templates often put <think> in the prompt,
    so the output can start mid-thought and only show the closing tag."""
    text = text or ""
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    return re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.S).strip()


def gen(repo: str, out: Path) -> int:
    import mlx.core as mx
    from mlx_lm import load, stream_generate
    from mlx_lm.sample_utils import make_sampler

    t0 = time.time()
    model, tok = load(repo)
    load_s = round(time.time() - t0, 1)
    results, tps = [], []
    for task in TASKS:
        msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task["prompt"]}]
        extra = {"tools": task["tools"]} if task.get("tools") else {}
        try:
            prompt = tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False,
                                             enable_thinking=THINKING, **extra)
        except TypeError:
            try:
                prompt = tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False, **extra)
            except TypeError:  # template without tool support: describe the tools in the system prompt
                if extra:
                    msgs[0]["content"] += ("\n\nTools you can call (reply with JSON {\"name\": ..., \"arguments\": ...}): "
                                           + json.dumps(task["tools"]))
                prompt = tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False)
        text, last = "", None
        start = time.time()
        sampler = make_sampler(temp=TEMPERATURE, top_p=0.95)
        for resp in stream_generate(model, tok, prompt, max_tokens=CONFIG["max_tokens"], sampler=sampler):
            text += resp.text
            last = resp
        results.append({"id": task["id"], "output": strip_think(text),
                        "seconds": round(time.time() - start, 1),
                        "tps": round(getattr(last, "generation_tps", 0.0), 1)})
        tps.append(results[-1]["tps"])
        log(f"  {task['id']}: {results[-1]['seconds']}s")
    out.write_text(json.dumps({
        "repo": repo, "load_seconds": load_s,
        "peak_memory_gb": round(mx.get_peak_memory() / 1e9, 1),
        "median_tps": sorted(tps)[len(tps) // 2] if tps else 0,
        "settings": GEN_SETTINGS, "results": results}, indent=2))
    return 0


def gen_omlx(repo: str, out: Path) -> int:
    """Same tasks as gen(), through the oMLX server (for formats only oMLX can load).

    Downloads into the Hugging Face cache, which oMLX reads, then starts oMLX with
    nothing else loaded. Leaves oMLX stopped again for the next model.
    """
    import signal

    import httpx
    from huggingface_hub import snapshot_download

    # a pause (SIGTERM from run()) still runs the finally below and stops oMLX
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(3))
    snapshot_download(repo)
    subprocess.run([str(OMLX), "start"], capture_output=True)
    try:
        for _ in range(120):
            if omlx_ready():
                break
            time.sleep(2)
        else:
            print("RuntimeError: oMLX did not start", file=sys.stderr)
            return 1
        key, mid = omlx_key(), omlx_id(repo)
        hdr = {"Authorization": f"Bearer {key}"} if key else {}
        ids = [m["id"] for m in httpx.get(f"{OMLX_URL}/v1/models", headers=hdr, timeout=10).json().get("data", [])]
        if mid not in ids:
            print(f"RuntimeError: oMLX does not list {mid} after download", file=sys.stderr)
            return 1
        results, tps, load_s = [], [], None
        for task in TASKS:
            start = time.time()
            req = {"model": mid, "max_tokens": CONFIG["max_tokens"], "temperature": TEMPERATURE, "top_p": 0.95,
                   "chat_template_kwargs": {"enable_thinking": THINKING},
                   "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task["prompt"]}]}
            if task.get("tools"):
                req["tools"] = task["tools"]
            r = httpx.post(f"{OMLX_URL}/v1/chat/completions", headers=hdr, timeout=3600, json=req)
            if r.status_code >= 400:
                # oMLX says why in the body (e.g. "Model type flint not supported")
                print(f"RuntimeError: oMLX {r.status_code}: {r.text[:1000]}", file=sys.stderr)
                return 1
            secs = time.time() - start
            body = r.json()
            n = (body.get("usage") or {}).get("completion_tokens", 0)
            if load_s is None:
                load_s = round(secs, 1)  # first call includes loading the model
            msg = body["choices"][0]["message"]
            calls = json.dumps([c.get("function", c) for c in msg.get("tool_calls") or []])
            results.append({"id": task["id"], "seconds": round(secs, 1),
                            "output": (calls + "\n" if calls != "[]" else "") + strip_think(msg.get("content") or ""),
                            "tps": round(n / secs, 1) if secs else 0.0})
            tps.append(results[-1]["tps"])
            log(f"  {task['id']}: {results[-1]['seconds']}s (oMLX)")
        gb = model_size_gb(repo) or 0
        out.write_text(json.dumps({
            "repo": repo, "runtime": "omlx", "load_seconds": load_s or 0,
            "peak_memory_gb": gb,  # model size; oMLX doesn't report peak memory
            "median_tps": sorted(tps[1:] or tps)[len(tps[1:] or tps) // 2] if tps else 0,
            "settings": GEN_SETTINGS, "results": results}, indent=2))
        return 0
    finally:
        subprocess.run([str(OMLX), "stop"], capture_output=True)


# ---------------------------------------------------------------- scoring
BANNED_NOTE = "buzzwords"


def _norm(s: str) -> str:
    return re.sub(r"[\s,]", "", s.lower())


def _has(text: str, term) -> bool:
    alts = term if isinstance(term, list) else [term]
    return any(_norm(a) in _norm(text) for a in alts)


def extract_code(text: str) -> str:
    m = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    return max(m, key=len) if m else text


def run_tests(code: str, tests: str) -> float:
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "t.py"
        f.write_text(code + "\n\n" + tests + "\n")
        try:
            r = subprocess.run([sys.executable, "-I", str(f)], cwd=td, capture_output=True, timeout=20)
            return 1.0 if r.returncode == 0 else 0.0
        except subprocess.TimeoutExpired:
            return 0.0


def parse_score(txt: str) -> int | None:
    """The 1-5 score from a judge reply, whatever wraps it (JSON, prose, fences)."""
    m = (re.search(r'"?score"?\s*[:=]\s*["<]?([1-5])\b(?!\s*-)', txt, re.I)
         or re.search(r"\b([1-5])\s*(?:/|out of)\s*5\b", txt)
         or re.fullmatch(r"\s*([1-5])\s*", txt))
    return int(m.group(1)) if m else None


def judge(task: dict, answer: str, judge_model: str, key: str) -> float | None:
    import httpx

    prompt = (
        "You are grading an answer for an experienced enterprise architect audience.\n"
        "Score it from 1 to 5 for accuracy, depth, practical usefulness, structure and plain language, "
        "and for following any length or format the task asks for "
        "(5 = excellent, would send as is; 1 = wrong or unusable). Length on its own is not a fault.\n"
        'Reply with one line of JSON and nothing else, for example: {"score": 4, "reason": "clear but misses costs"}\n\n'
        f"TASK:\n{task['prompt']}\n\nANSWER:\n{answer[:24000]}"
    )
    txt = ""
    for attempt in (1, 2):
        try:
            r = httpx.post(f"{OMLX_URL}/v1/chat/completions", timeout=1800,
                           headers={"Authorization": f"Bearer {key}"} if key else {},
                           json={"model": judge_model, "temperature": 0, "max_tokens": 4096 * attempt,
                                 "chat_template_kwargs": {"enable_thinking": THINKING},
                                 "messages": [{"role": "user", "content": prompt if attempt == 1 else
                                               prompt + "\n\nAnswer with only the score, a digit from 1 to 5."}]})
            r.raise_for_status()
            txt = strip_think(r.json()["choices"][0]["message"]["content"] or "")
        except Exception as e:
            log(f"judge call failed on {task['id']}: {type(e).__name__}: {e}")
            return None
        s = parse_score(txt)
        if s is not None:
            return (s - 1) / 4
    log(f"judge unreadable on {task['id']}: {txt[:120]!r}")
    return None


def score_task(task: dict, out: str, judge_fn=None) -> float:
    c = task["check"]
    t = c["type"]
    if t == "python_tests":
        return run_tests(extract_code(out), c["tests"])
    if t == "must_include":
        return sum(_has(out, x) for x in c["terms"]) / len(c["terms"])
    if t == "json_equals":
        body = re.sub(r"^```\w*\s*|\s*```$", "", out.strip())
        try:
            return 1.0 if json.loads(body) == c["expected"] else 0.0
        except Exception:
            return 0.0
    if t == "final_answer":
        lines = [x for x in out.splitlines() if re.match(r"\s*\**answer\**\s*:", x, re.I)]
        if not lines:
            return 0.0
        ans = re.sub(r"[\s$*`]|\.$", "", lines[-1].split(":", 1)[1].lower()).rstrip(".")
        ok = [any(re.search(rf"(?<![\d.]){re.escape(a.lower())}(?!\d)", ans) for a in group)
              for group in c["answers"]]
        return sum(ok) / len(ok)
    if t == "tool_call":
        names = [x["function"]["name"] for x in task.get("tools", [])]
        called = [n for n in names if re.search(rf"\b{n}\b", out)]
        if c["tool"] is None:  # should just answer
            ans = sum(_has(out, x) for x in c["answer_terms"]) / len(c["answer_terms"]) if c["answer_terms"] else 1.0
            return (0.5 if not called else 0.0) + 0.5 * ans
        if c["tool"] not in called:
            return 0.0
        args = sum(_has(out, x) for x in c["args_terms"]) / len(c["args_terms"]) if c["args_terms"] else 1.0
        return 0.5 + 0.5 * args
    if t == "exact_bullets":
        lines = [x for x in out.strip().splitlines() if x.strip()]
        return 1.0 if len(lines) == c["count"] and all(x.startswith("- ") for x in lines) else 0.0
    if t == "rubric":
        words = len(out.split())
        parts = [sum(_has(out, x) for x in c["terms"]) / len(c["terms"]),
                 0.0 if any(b in out.lower() for b in c["banned"]) else 1.0]
        if c.get("max_words"):  # only where the task itself asks for a length
            parts.append(1.0 if words <= c["max_words"] else (0.5 if words <= 1.3 * c["max_words"] else 0.0))
        checks = sum(parts) / len(parts)
        j = judge_fn(task, out) if judge_fn else None
        return checks if j is None else 0.5 * checks + 0.5 * j
    raise ValueError(t)


GENERAL = ("reasoning", "knowledge", "research", "tools", "architecture")  # what "general" averages


def score_model(gen_json: dict, judge_fn=None) -> dict:
    by_id = {r["id"]: r for r in gen_json["results"]}
    missed = []
    if judge_fn:
        inner = judge_fn

        def judge_fn(task, out):  # noqa: F811  counts tasks the judge couldn't score
            j = inner(task, out)
            if j is None:
                missed.append(task["id"])
            return j
    cats: dict[str, list[float]] = {}
    per = {}
    for task in TASKS:
        s = score_task(task, by_id.get(task["id"], {}).get("output", ""), judge_fn)
        per[task["id"]] = round(s, 2)
        cats.setdefault(task["category"], []).append(s)
    cat_scores = {k: round(100 * sum(v) / len(v), 1) for k, v in cats.items()}
    # the all-round assistant score a chat model is judged on
    gen_cats = [cat_scores[k] for k in GENERAL if k in cat_scores]
    if gen_cats:
        cat_scores["general"] = round(sum(gen_cats) / len(gen_cats), 1)
    overall = round(100 * sum(sum(v) for v in cats.values()) / len(TASKS), 1)
    return {"repo": gen_json["repo"], "overall": overall, "categories": cat_scores, "tasks": per,
            "median_tps": gen_json["median_tps"], "peak_memory_gb": gen_json["peak_memory_gb"],
            "load_seconds": gen_json["load_seconds"], "unjudged": missed}


ROLE_CATEGORY = {"code": "coding", "chat": "general"}


def verdict(ch: dict, champ: dict, role: str) -> tuple[bool, str]:
    w = CONFIG["win_rules"]
    cat = ROLE_CATEGORY[role]
    gain = ch["categories"].get(cat, 0) - champ["categories"].get(cat, 0)
    drop = champ["overall"] - ch["overall"]
    speed = ch["median_tps"] / champ["median_tps"] if champ["median_tps"] else 1.0
    # quality decides; speed is shown for information only
    why = f"{cat} {gain:+.1f}, overall {ch['overall'] - champ['overall']:+.1f}, speed x{speed:.2f}"
    if gain >= w["role_score_gain"] and drop <= w["max_overall_drop"]:
        return True, why
    return False, why


def omlx_id(repo: str) -> str:
    return repo.replace("/", "--")


def omlx_key() -> str:
    try:
        return json.loads(OMLX_SETTINGS.read_text())["auth"]["api_key"]
    except Exception:
        return os.environ.get("OMLX_API_KEY", "")


def omlx_ready() -> bool:
    import httpx

    try:
        httpx.get(f"{OMLX_URL}/v1/models", headers={"Authorization": f"Bearer {omlx_key()}"},
                  timeout=3).raise_for_status()
        return True
    except Exception:
        return False


def write_scorecard(d: Path, candidates: list[dict], scores: dict, judged: bool) -> list[str]:
    champs = CONFIG["champions"]
    lines = [f"# Model scout: {d.name}", ""]
    if not candidates:
        lines += ["No new MLX models that fit this month.", ""]
    wins = []
    rows, win_items = [], []
    lines += ["| Model | Role | Overall | General | Coding | Reasoning | Knowledge | Research | Tools | Writing | Format "
              "| tok/s | Peak GB | Verdict |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for repo, s in scores.items():
        role = next((r for r, c in champs.items() if c == repo), None)
        tag = f"champion ({role})" if role else ""
        v = ""
        if role == "chat" and champs["code"] != repo and scores.get(champs["code"]):
            # your chat model may now out-code the dedicated coder (both are on disk already)
            won, why = verdict(s, scores[champs["code"]], "code")
            v = f"{'WIN ' if won else ''}vs code champion: {why}"
            if won:
                wins.append(f"{repo} beats the code champion ({why})")
                win_items.append({"repo": repo, "role": "code", "why": why, "id": omlx_id(repo)})
        if not role:
            m = next((c for c in candidates if c["repo"] == repo), {"role": role_of(repo)})
            # coder models compete for coding; general models for both jobs
            vs = ["code"] if m["role"] == "code" else ["chat", "code"]
            parts = []
            for r in vs:
                champ = scores.get(champs[r])
                if not champ:
                    continue
                won, why = verdict(s, champ, r)
                parts.append(f"{'WIN ' if won else ''}vs {r} champion: {why}")
                if won:
                    wins.append(f"{repo} beats the {r} champion ({why})")
                    win_items.append({"repo": repo, "role": r, "why": why, "id": omlx_id(repo)})
            v = "; ".join(parts)
            tag = m["role"]
        if s.get("unjudged"):
            v = (v + "; " if v else "") + f"judge could not score {len(s['unjudged'])} task(s)"
        c = s["categories"]
        rows.append({"repo": repo, "tag": tag, "overall": s["overall"], "categories": c,
                     "tps": s["median_tps"], "memory_gb": s["peak_memory_gb"], "verdict": v})
        cols = " | ".join(str(c.get(k, "")) for k in ("general", "coding", "reasoning", "knowledge", "research",
                                                       "tools", "architecture", "format"))
        lines.append(f"| {repo} | {tag} | {s['overall']} | {cols} | {s['median_tps']} | {s['peak_memory_gb']} | {v} |")
    lines += ["", "Scores are 0-100. General = the average of reasoning, knowledge, research, tools and "
              "writing, which decides the chat model. Coding = unit tests pass; reasoning = exact answers; "
              "knowledge = facts; research = answers from passages, including conflicting sources; tools = picks "
              "the right tool (or none) with the right arguments; writing = rubric checks" +
              (" + a judge score from the chat champion" if judged else " only (judge unavailable)") +
              "; format = exact output shape.", ""]
    if wins:
        lines += ["## Recommended switch", ""] + [f"- {w}" for w in wins] + [
            "", "To switch, press Switch in the brief's Model check card, or run "
                "`local-ai models switch code|chat <repo>` (undo: `local-ai models undo code|chat`)."]
    (d / "scorecard.md").write_text("\n".join(lines) + "\n")
    skipped = json.loads((d / "skipped.json").read_text()) if (d / "skipped.json").exists() else []
    (d / "summary.json").write_text(json.dumps(
        {"month": d.name, "wins": win_items, "rows": rows, "skipped": skipped, "judged": judged,
         "candidates": len(candidates)}, indent=2))
    return wins


IDLE_START_S = 15 * 60   # start when idle this long (outside the night window)
IDLE_BACK_S = 60          # treat activity in the last minute as "you're back"
LOCK = EVALS / ".scout.lock"


def in_night() -> bool:
    return dt.datetime.now().hour < 6


def idle_seconds() -> float:
    """Seconds since the last keyboard/mouse input (macOS). 0 if unknown."""
    try:
        out = subprocess.run(["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True,
                             text=True, timeout=10).stdout
        m = re.search(r'"HIDIdleTime" = (\d+)', out)
        return int(m.group(1)) / 1e9 if m else 0.0
    except Exception:
        return 0.0


def on_ac_power() -> bool:
    try:
        out = subprocess.run(["/usr/bin/pmset", "-g", "batt"], capture_output=True, text=True,
                             timeout=10).stdout
        return "AC Power" in out
    except Exception:
        return False


def user_back(watch: bool) -> bool:
    return watch and not in_night() and idle_seconds() < IDLE_BACK_S


def gen_complete(f: Path) -> bool:
    """Answers exist for every task in the current test set, made with the current settings."""
    try:
        g = json.loads(f.read_text())
        have = {r["id"] for r in g["results"]}
    except (OSError, ValueError, KeyError):
        return False
    return have >= {t["id"] for t in TASKS} and g.get("settings") == GEN_SETTINGS


def skipped_list(d: Path) -> list[dict]:
    f = d / "skipped.json"
    return json.loads(f.read_text()) if f.exists() else []


def failure_reason(rc: int, errf: Path) -> str:
    """A short, plain reason for the brief, from the gen process's exit and stderr."""
    try:
        err = errf.read_text(errors="replace")
    except Exception:
        err = ""
    if err:
        sys.stderr.write(err[-4000:])  # keep the detail in scout.log
    if rc in (-9, 137):
        return "ran out of memory"
    if "trust_remote_code" in err:
        return "needs custom model code"
    if "parameters not in model" in err or "Missing parameters" in err:
        return "non-standard weight format"
    m = re.search(r"Model type (\S+) not supported", err)
    if m:
        return f"mlx-lm can't run '{m.group(1)}' models yet"
    last = [x for x in err.splitlines() if re.match(r"^\w*(Error|Exception)\b", x)]
    return f"failed to load or run ({last[-1][:100]})" if last else "failed to load or run"


def gen_one(d: Path, repo: str, runtime: str = "mlx", watch: bool = False) -> str:
    """Answer the test set with one model in its own process: "ok", "failed" or "interrupted"."""
    out = d / f"gen-{omlx_id(repo)}.json"
    log(f"Generating with {repo}")
    errf = d / ".gen-stderr.txt"
    with errf.open("w") as ef:
        cmd = "gen-omlx" if runtime == "omlx" else "gen"
        proc = subprocess.Popen([sys.executable, __file__, cmd, repo, str(out)], stderr=ef)
    while proc.poll() is None:
        time.sleep(20)
        if user_back(watch):
            log("You're back: pausing the scout, it will resume when the Mac is idle again")
            proc.terminate()
            try:
                proc.wait(30)
            except subprocess.TimeoutExpired:
                proc.kill()
            out.unlink(missing_ok=True)
            errf.unlink(missing_ok=True)
            return "interrupted"
    status = "ok"
    if proc.returncode != 0:
        why = failure_reason(proc.returncode, errf)
        log(f"  failed: {repo}: {why}")
        note_skip(d, repo, why)
        status = "failed"
    errf.unlink(missing_ok=True)
    return status


def run(force_now: bool = False, watch: bool = False) -> int:
    """watch=True: started because the Mac was idle; stop cleanly if the user returns."""
    d = month_dir()
    if (d / "scorecard.md").exists() and not force_now:
        log(f"Already done this month: {d / 'scorecard.md'}")
        return 0
    d.mkdir(parents=True, exist_ok=True)
    if (d / "candidates.json").exists() and not force_now:
        cands = json.loads((d / "candidates.json").read_text())
        log("Resuming this month's run")
    else:
        upgrade_mlx_lm()
        log("Discovering new MLX models")
        try:
            cands = discover()
        except RuntimeError as e:
            log(str(e))
            return 1
        (d / "candidates.json").write_text(json.dumps(cands, indent=2))
        for x in SKIPPED:
            note_skip(d, x["repo"], x["reason"])
    for c in cands:
        log(f"  candidate {c['repo']} ({c['role']}, {c['size_gb']} GB, runs on {c.get('runtime', 'mlx')})")
    if not cands:
        write_scorecard(d, [], {}, False)
        log("No new candidates")
        return 0

    # both champions every time: a general model can also beat the coder at coding.
    # Challengers are tried best first until max_challengers have run; one that fails
    # to load makes room for the next instead of wasting the month.
    champions = list(dict.fromkeys(CONFIG["champions"].values()))
    models = champions + [c["repo"] for c in cands]
    need = CONFIG["max_challengers"]
    runtime_of = {c["repo"]: c.get("runtime", "mlx") for c in cands}

    from huggingface_hub import scan_cache_dir

    cached_before = {r.repo_id for r in scan_cache_dir().repos}
    was_running = omlx_ready()
    if was_running:
        log("Stopping oMLX to free memory")
        subprocess.run([str(OMLX), "stop"], capture_output=True)
    interrupted = False
    try:
        for repo in models:
            out = d / f"gen-{omlx_id(repo)}.json"
            done = sum(gen_complete(d / f"gen-{omlx_id(c['repo'])}.json") for c in cands)
            if repo not in champions and done >= need:
                break
            if out.exists():
                if gen_complete(out):
                    continue
                log(f"  {repo}: answers are from an older test set, running again")
                out.unlink()
            if any(x["repo"] == repo for x in skipped_list(d)):
                continue  # failed earlier in this month's run
            if user_back(watch):
                interrupted = True
                break
            if gen_one(d, repo, runtime_of.get(repo, "mlx"), watch) == "interrupted":
                interrupted = True
                break
    finally:
        if was_running:
            subprocess.run([str(OMLX), "start"], capture_output=True)
            for _ in range(120):
                if omlx_ready():
                    break
                time.sleep(2)
    if interrupted:
        return 3
    wins = rescore(d.name)
    # free disk: remove challengers we downloaded that did not win
    winners = {w.split(" ")[0] for w in wins}
    try:
        cache = scan_cache_dir()
        drop = [rev.commit_hash for repo in cache.repos
                if repo.repo_id in {c["repo"] for c in cands} - cached_before - winners
                for rev in repo.revisions]
        if drop:
            cache.delete_revisions(*drop).execute()
            log(f"Removed {len(drop)} downloaded challenger(s) that did not win")
    except Exception as e:
        log(f"cleanup skipped: {e}")
    # only challengers that actually ran or failed; untested backups get another chance
    failed = {x["repo"] for x in skipped_list(d)}
    seen = seen_models() | {c["repo"] for c in cands
                            if (d / f"gen-{omlx_id(c['repo'])}.json").exists() or c["repo"] in failed}
    (EVALS / "seen.json").write_text(json.dumps(sorted(seen), indent=2))
    (EVALS / "seen-version").write_text(str(TASKS_VERSION))
    return 0


def rescore(month: str) -> list[str]:
    d = month_dir(month)
    cands = json.loads((d / "candidates.json").read_text()) if (d / "candidates.json").exists() else []
    key = omlx_key()
    judged = omlx_ready()
    jmodel = omlx_id(CONFIG["champions"]["chat"])
    jfn = (lambda task, ans: judge(task, ans, jmodel, key)) if judged else None
    scores = {}
    for f in sorted(d.glob("gen-*.json")):
        if not gen_complete(f):
            log(f"Not scoring {f.name}: it's from an older test set")
            continue
        g = json.loads(f.read_text())
        log(f"Scoring {g['repo']}")
        scores[g["repo"]] = score_model(g, jfn)
    (d / "scores.json").write_text(json.dumps(scores, indent=2))
    wins = write_scorecard(d, cands, scores, judged)
    log(f"Scorecard: {d / 'scorecard.md'}")
    if wins:
        notify(f"A new model beats your champion. See ~/.local-ai/evals/{month}/scorecard.md")
    return wins


# ---------------------------------------------------------------- head-to-head on demand
READ_TASKS = ("synthesis", "conflict-sources")  # plus every writing task, for side-by-side reading


def side_by_side(d: Path, repos: list[str]) -> Path:
    """answers.md: each model's answers to the writing tasks, blind (Model A, B, ...), key at the end."""
    import random

    gens = {}
    for r in repos:
        f = d / f"gen-{omlx_id(r)}.json"
        if gen_complete(f):
            gens[r] = {x["id"]: x["output"] for x in json.loads(f.read_text())["results"]}
    order = list(gens)
    random.Random(d.name).shuffle(order)
    label = {r: f"Model {chr(65 + i)}" for i, r in enumerate(order)}
    lines = [f"# Side by side: {d.name}", "",
             "Read these blind and note which model you would rather get answers from. "
             "The key is at the bottom.", ""]
    for t in TASKS:
        if t["category"] != "architecture" and t["id"] not in READ_TASKS:
            continue
        lines += [f"## {t['id']}", "", "> " + t["prompt"].replace("\n", "\n> "), ""]
        for r in order:
            lines += [f"### {label[r]}", "", gens[r].get(t["id"], "(no answer)").strip(), ""]
    lines += ["---", "", "## Key", ""] + [f"- {label[r]}: {r}" for r in order]
    out = d / "answers.md"
    out.write_text("\n".join(lines) + "\n")
    return out


def try_models(terms: list[str]) -> int:
    """Test named models against your current ones now, in evals/try-<date>/ (not the monthly run)."""
    d = EVALS / f"try-{dt.date.today()}"
    d.mkdir(parents=True, exist_ok=True)
    upgrade_mlx_lm()
    champions = list(dict.fromkeys(CONFIG["champions"].values()))
    cands = []
    for term in terms:
        m = ({"repo": term, "role": role_of(term), "source": "named"} if "/" in term
             else search_mlx(term, f"try '{term}'", prefer="4bit"))
        if not m:
            log(f"No MLX build of '{term}' from {', '.join(CONFIG['sources'])}. Pass the full repo name instead.")
            continue
        gb = model_size_gb(m["repo"])
        # you named it, so the monthly size cap doesn't apply; only what this Mac can load does
        cap = CONFIG.get("try_max_gb", 36)
        if gb and gb > cap:
            log(f"Skip {m['repo']}: {gb} GB is more than try_max_gb ({cap}), too big to load safely")
            continue
        if gb and gb > CONFIG["max_model_gb"]:
            log(f"Note: {m['repo']} is {gb} GB, above the monthly limit ({CONFIG['max_model_gb']} GB). "
                "It can be tested, but it can't sit in memory next to your coding model.")
        runtime, why = preflight(m["repo"])
        if not runtime:
            log(f"Skip {m['repo']}: {why}")
            continue
        m.update(size_gb=gb or 0, runtime=runtime)
        log(f"Testing {m['repo']} ({gb} GB, runs on {runtime}) against {', '.join(champions)}")
        cands.append(m)
    if not cands:
        return 1
    (d / "candidates.json").write_text(json.dumps(cands, indent=2))
    EVALS.mkdir(parents=True, exist_ok=True)
    try:
        if LOCK.exists():
            os.kill(int(LOCK.read_text() or 0), 0)
            log("The monthly scout is running right now; try again when it has finished")
            return 1
    except (ProcessLookupError, ValueError):
        pass
    LOCK.write_text(str(os.getpid()))  # the brief and the monthly run wait while this holds
    awake = None
    try:
        awake = subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())])
    except OSError:
        pass
    was_running = omlx_ready()
    if was_running:
        log("Stopping oMLX to free memory (your chat and coding models are offline until this finishes)")
        subprocess.run([str(OMLX), "stop"], capture_output=True)
    try:
        for repo in champions + [c["repo"] for c in cands]:
            if gen_complete(d / f"gen-{omlx_id(repo)}.json"):
                continue  # done in an earlier try today
            gen_one(d, repo, next((c["runtime"] for c in cands if c["repo"] == repo), "mlx"))
    finally:
        subprocess.run([str(OMLX), "start"], capture_output=True)
        for _ in range(120):
            if omlx_ready():
                break
            time.sleep(2)
        if awake:
            awake.terminate()
        LOCK.unlink(missing_ok=True)
    rescore(d.name)
    side_by_side(d, champions + [c["repo"] for c in cands])
    return 0


ASK_TIMEOUT_S = 600  # no answer in 10 minutes means "go ahead"
DEFER = EVALS / ".deferred"


def ask() -> str:
    """Ask before starting. Returns "run", "skip" or "timeout"."""
    script = (
        'display dialog "The monthly model scout wants to run now. It stops your '
        'local models for a few hours. If you don\'t answer within 10 minutes '
        'it runs anyway." with title "Model scout" buttons {"Not today", "Run now"} '
        f'default button "Run now" giving up after {ASK_TIMEOUT_S}'
    )
    try:
        out = subprocess.run(["osascript", "-e", script], capture_output=True,
                             text=True, timeout=ASK_TIMEOUT_S + 60).stdout
    except Exception:
        return "timeout"
    if "gave up:true" in out:
        return "timeout"
    if "Run now" in out:
        return "run"
    return "skip"  # "Not today" (osascript also exits non-zero on cancel)


def auto() -> int:
    if dt.date.today().weekday() >= 5:
        return 0  # weekend: wait for Monday; `run` still works by hand
    if (month_dir() / "scorecard.md").exists():
        return 0
    if DEFER.exists() and DEFER.read_text().strip() == f"{dt.date.today()}":
        return 0  # you said "Not today"
    night = in_night()
    if not night and not (on_ac_power() and idle_seconds() >= IDLE_START_S):
        return 0  # not a good moment; launchd checks again in 30 minutes
    EVALS.mkdir(parents=True, exist_ok=True)
    # a failed attempt waits 6 hours before retrying (e.g. Hugging Face down)
    fail = EVALS / ".last-failure"
    if fail.exists() and time.time() - fail.stat().st_mtime < 6 * 3600:
        return 0
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        try:
            os.kill(int(LOCK.read_text() or 0), 0)
            return 0  # another run is in progress
        except (ProcessLookupError, ValueError):
            LOCK.unlink(missing_ok=True)
            return auto()
    # keep the Mac awake (idle and system sleep) from the prompt until the run
    # ends; -w ties it to this process, so it can never outlive us
    awake = None
    try:
        awake = subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())])
    except OSError:
        pass
    try:
        answer = ask()
        log(f"asked before running: {answer}")
        if answer == "skip":
            DEFER.write_text(f"{dt.date.today()}")
            return 0
        # if you chose "Run now", don't stop just because you're at the keyboard
        rc = run(watch=(answer == "timeout" and not night))
        if rc == 1:
            fail.touch()
        return 0 if rc in (0, 3) else rc
    finally:
        if awake:
            awake.terminate()
        LOCK.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "help"
    if cmd == "discover":
        for m in discover():
            print(f"{m['repo']:70} {m['role']:5} {m['size_gb']:5} GB  {m['created']}  dl={m['downloads']}")
        return 0
    if cmd == "run":
        rc = run(force_now="--force" in argv)
        card = month_dir() / "scorecard.md"
        if rc == 0 and card.exists():
            print("\n" + card.read_text())  # show the result right here, not only in tomorrow's brief
        return rc
    if cmd == "try" and len(argv) > 1:
        rc = try_models(argv[1:])
        d = EVALS / f"try-{dt.date.today()}"
        if rc == 0:
            print("\n" + (d / "scorecard.md").read_text())
            print(f"Read the answers side by side (blind): {d / 'answers.md'}")
        return rc
    if cmd == "auto":
        return auto()
    if cmd == "gen":
        return gen(argv[1], Path(argv[2]))
    if cmd == "gen-omlx":
        return gen_omlx(argv[1], Path(argv[2]))
    if cmd == "rescore":
        rescore(argv[1] if len(argv) > 1 else f"{dt.date.today():%Y-%m}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

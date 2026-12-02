#!/usr/bin/env python3
"""
devrembg - local, offline background remover
Author: devenci.cd

Removes image backgrounds 100% on your own PC (CPU only, no uploads) using rembg + onnxruntime.
The UI (ui.html) runs in your browser at http://127.0.0.1:5858 and talks to this small Flask server.

Setup:   pip install flask rembg onnxruntime pillow pystray
Run:     python devrembg.py          (or start it from devrem_launcher.pyw, which installs everything)
Models:  stored in ./models (u2netp ~5 MB, u2net ~176 MB). They download once on first use,
         then everything works offline. `python devrembg.py --prefetch` downloads both up front.

Only process images you own or have permission to edit.
"""
import atexit, json, os, queue, re, shutil, subprocess, sys, tempfile, threading, time, uuid, webbrowser
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent

# Keep the AI models next to the app so the folder is portable. Must be set BEFORE importing rembg.
os.environ.setdefault("U2NET_HOME", str(APP_DIR / "models"))
MODELS_DIR = Path(os.environ["U2NET_HOME"])

try:
    from flask import Flask, jsonify, request, send_file, Response
    from PIL import Image, ImageOps
    from rembg import new_session, remove
except ImportError as exc:  # friendly message instead of a raw traceback
    sys.exit(f"Missing component: {exc}\nRun: pip install flask rembg onnxruntime pillow")

CONFIG = APP_DIR / "config.json"
ASSETS = APP_DIR / "assets"
PORT = 5858
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp"}
PREVIEW_MAX = 1400            # on-screen previews are downscaled; exports always use the full-res result
KEEP_JOBS = 6                 # how many finished jobs keep their files on disk

MODELS = {
    "u2netp": "Fast (u2netp)",
    "u2net": "Accurate (u2net)",
}
PRESETS = {
    "original": {"label": "Original (Lossless PNG)", "ext": ".png"},
    "high": {"label": "High (Compressed WebP)", "ext": ".webp"},
    "medium": {"label": "Medium (720p PNG)", "ext": ".png"},
}

WORK_DIR = Path(tempfile.gettempdir()) / f"devrembg-{uuid.uuid4().hex}"
WORK_DIR.mkdir(parents=True, exist_ok=True)
atexit.register(lambda: shutil.rmtree(WORK_DIR, ignore_errors=True))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 120 * 1024 * 1024   # 120 MB upload cap

jobs, job_order = {}, []
jobs_lock = threading.Lock()
work_queue = queue.Queue()
worker_started = False
worker_lock = threading.Lock()

# ---------------------------------------------------------------- model sessions
sessions, warming, model_errors = {}, set(), {}
session_lock = threading.Lock()


def clean(e):
    return re.sub(r"\x1b\[[0-9;]*m", "", str(e)).strip()[:300] or e.__class__.__name__


def make_session(name):
    """Create a CPU-only onnxruntime session (tuned thread count for older CPUs)."""
    providers = ["CPUExecutionProvider"]
    try:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, os.cpu_count() or 2)
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        return new_session(name, sess_opts=opts, providers=providers)
    except TypeError:          # older/newer rembg versions with a different signature
        pass
    try:
        return new_session(name, providers=providers)
    except TypeError:
        return new_session(name)


def get_session(name):
    """Return a cached session, loading (and if needed downloading) the model only once."""
    if name not in MODELS:
        raise ValueError("Unknown model.")
    with session_lock:
        s = sessions.get(name)
        if s is None:
            warming.add(name)
            try:
                s = make_session(name)
                sessions[name] = s
                model_errors.pop(name, None)
            except Exception as e:
                model_errors[name] = clean(e)
                raise RuntimeError(
                    f"Could not load model '{name}'. It must be downloaded once (internet needed) "
                    f"or placed in {MODELS_DIR}. Details: {clean(e)}")
            finally:
                warming.discard(name)
        return s


def warm_async(name):
    if name in sessions or name in warming or name not in MODELS:
        return
    warming.add(name)

    def run():
        try:
            get_session(name)
        except Exception as e:
            print(f"Model preload failed ({name}): {e}")
    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- jobs
def job_dir(jid):
    return WORK_DIR / jid


def public(job):
    keys = ("id", "state", "stage", "name", "model", "matting", "width", "height", "took", "error")
    return {k: job.get(k) for k in keys}


def set_job(jid, **kw):
    with jobs_lock:
        if jid in jobs:
            jobs[jid].update(kw)


def process(jid):
    job = jobs[jid]
    t0 = time.perf_counter()
    set_job(jid, state="running", stage="Loading model")
    session = get_session(job["model"])
    set_job(jid, stage="Removing background")
    with Image.open(job["src"]) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
    out = remove(im, session=session, alpha_matting=bool(job["matting"]))
    if out.mode != "RGBA":
        out = out.convert("RGBA")
    set_job(jid, stage="Saving result")
    out.save(job_dir(jid) / "result.png", "PNG", compress_level=3)
    prev = out.copy()
    prev.thumbnail((PREVIEW_MAX, PREVIEW_MAX), Image.LANCZOS)
    prev.save(job_dir(jid) / "preview.png", "PNG", compress_level=1)
    set_job(jid, state="done", stage="Done", took=round(time.perf_counter() - t0, 1))


def worker():
    """One background thread processes jobs one at a time so the GUI/server never blocks."""
    while True:
        jid = work_queue.get()
        try:
            process(jid)
        except Exception as e:
            set_job(jid, state="error", stage="Failed", error=clean(e))
        finally:
            work_queue.task_done()


def ensure_worker():
    global worker_started
    with worker_lock:
        if not worker_started:
            threading.Thread(target=worker, daemon=True).start()
            worker_started = True


def prune_jobs():
    with jobs_lock:
        finished = [j for j in job_order if jobs.get(j, {}).get("state") in ("done", "error")]
        for jid in finished[:-KEEP_JOBS]:
            jobs.pop(jid, None)
            job_order.remove(jid)
            shutil.rmtree(job_dir(jid), ignore_errors=True)


def ready_job(jid):
    with jobs_lock:
        job = jobs.get(jid)
        return dict(job) if job and job.get("state") == "done" else None


# ---------------------------------------------------------------- export
def export_to(jid, preset, dest):
    """Render the full-resolution result into the chosen quality preset."""
    with Image.open(job_dir(jid) / "result.png") as src:
        img = src.convert("RGBA")
    dest = str(dest)
    if preset == "original":                       # full size, lossless PNG
        img.save(dest, "PNG", compress_level=6)
    elif preset == "high":                         # full size, WebP 90%, alpha kept
        img.save(dest, "WEBP", quality=90, method=4)
    else:                                          # medium: fit in 1280x1280, never upscale
        img.thumbnail((1280, 1280), Image.LANCZOS)
        img.save(dest, "PNG", compress_level=6)
    return dest


def export_name(job, preset):
    stem = re.sub(r"[^\w\-. ]+", "_", Path(job.get("name") or "image").stem).strip() or "image"
    return f"{stem}-nobg{PRESETS[preset]['ext']}"


def cfg():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cfg(**kw):
    c = cfg()
    c.update(kw)
    try:
        CONFIG.write_text(json.dumps(c, indent=2), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------- routes
@app.get("/")
def index():
    try:
        page = (APP_DIR / "ui.html").read_text(encoding="utf-8")
    except OSError:
        return Response("ui.html not found next to devrembg.py", status=500)
    return Response(page, mimetype="text/html")


@app.get("/favicon.ico")
@app.get("/assets/devrembg.png")
def favicon():
    p = ASSETS / "devrembg.png"
    return send_file(p, mimetype="image/png", conditional=True) if p.exists() else ("", 404)


@app.get("/api/status")
def status():
    models = {}
    for name, label in MODELS.items():
        models[name] = {"label": label, "downloaded": (MODELS_DIR / f"{name}.onnx").exists(),
                        "loaded": name in sessions, "loading": name in warming,
                        "error": model_errors.get(name, "")}
    return jsonify(models=models, presets={k: v["label"] for k, v in PRESETS.items()})


@app.post("/api/warm")
def warm():
    name = (request.json or {}).get("model")
    if name not in MODELS:
        return jsonify(error="Unknown model."), 400
    warm_async(name)
    return jsonify(ok=True)


@app.post("/api/process")
def start_process():
    f = request.files.get("image")
    model = request.form.get("model", "u2netp")
    matting = request.form.get("matting", "0") in ("1", "true", "on")
    if not f or not f.filename:
        return jsonify(error="Choose an image first."), 400
    if model not in MODELS:
        return jsonify(error="Unknown model."), 400
    ext = Path(f.filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        return jsonify(error="Unsupported file type. Use JPG, PNG or WEBP."), 400
    jid = uuid.uuid4().hex[:8]
    d = job_dir(jid)
    d.mkdir(parents=True, exist_ok=True)
    src = d / f"source{ext}"
    f.save(src)
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            width, height = im.size
    except Exception:
        shutil.rmtree(d, ignore_errors=True)
        return jsonify(error="That file could not be read as an image."), 400
    ensure_worker()
    with jobs_lock:
        jobs[jid] = {"id": jid, "state": "queued", "stage": "Waiting", "name": Path(f.filename).name,
                     "model": model, "matting": matting, "width": width, "height": height,
                     "src": str(src), "took": None, "error": ""}
        job_order.append(jid)
    work_queue.put(jid)
    prune_jobs()
    return jsonify(id=jid)


@app.get("/api/jobs/<jid>")
def job_status(jid):
    with jobs_lock:
        job = jobs.get(jid)
        data = public(job) if job else None
    return jsonify(data) if data else (jsonify(error="Unknown job."), 404)


@app.get("/api/preview/<jid>")
def preview(jid):
    if not ready_job(jid):
        return "Not ready", 404
    return send_file(job_dir(jid) / "preview.png", mimetype="image/png", max_age=0)


@app.get("/api/download/<jid>")
def download(jid):
    job = ready_job(jid)
    preset = request.args.get("preset", "original")
    if not job:
        return "Not ready", 404
    if preset not in PRESETS:
        return "Unknown preset", 400
    try:
        dest = export_to(jid, preset, job_dir(jid) / f"export-{preset}{PRESETS[preset]['ext']}")
    except Exception as e:
        return f"Export failed: {clean(e)}", 500
    return send_file(dest, as_attachment=True, download_name=export_name(job, preset))


@app.post("/api/save")
def save_dialog():
    """Open a native 'Save as' dialog (proper extension pre-selected) and write the export there."""
    b = request.json or {}
    jid, preset = b.get("id", ""), b.get("preset", "original")
    job = ready_job(jid)
    if not job:
        return jsonify(error="Nothing to save yet."), 404
    if preset not in PRESETS:
        return jsonify(error="Unknown preset."), 400
    ext = PRESETS[preset]["ext"]
    kind = "WebP image" if ext == ".webp" else "PNG image"
    start_dir = cfg().get("save_dir") or str(Path.home())
    if not Path(start_dir).is_dir():
        start_dir = str(Path.home())
    code = ("import sys,tkinter as tk;from tkinter import filedialog as f;r=tk.Tk();r.withdraw();"
            "r.attributes('-topmost',True);"
            "print(f.asksaveasfilename(title='Save image',initialfile=sys.argv[1],defaultextension=sys.argv[2],"
            "filetypes=[(sys.argv[3],'*'+sys.argv[2])],initialdir=sys.argv[4]))")
    try:
        r = subprocess.run([sys.executable, "-c", code, export_name(job, preset), ext, kind, start_dir],
                           capture_output=True, text=True, creationflags=NOWIN, timeout=600)
    except Exception as e:
        return jsonify(error=f"Save dialog unavailable ({clean(e)}). Use Download via browser."), 500
    if r.returncode != 0:
        return jsonify(error="Save dialog unavailable. Use Download via browser."), 500
    p = r.stdout.strip()
    if not p:
        return jsonify(cancelled=True)
    if not p.lower().endswith(ext):
        p += ext
    try:
        export_to(jid, preset, p)
    except Exception as e:
        return jsonify(error=f"Could not save: {clean(e)}"), 500
    save_cfg(save_dir=str(Path(p).resolve().parent))
    return jsonify(saved=p)


# ---------------------------------------------------------------- entry point
def prefetch():
    """Download/load both models once so the app works fully offline afterwards."""
    ok = True
    for name, label in MODELS.items():
        print(f"Preparing {label} ...", flush=True)
        try:
            get_session(name)
            print(f"  {name} ready.", flush=True)
        except Exception as e:
            ok = False
            print(f"  {name} failed: {e}", flush=True)
    return ok


if __name__ == "__main__":
    if "--prefetch" in sys.argv:
        sys.exit(0 if prefetch() else 1)
    print(f"\n  devrembg  |  by devenci.cd\n  Open http://127.0.0.1:{PORT}")
    print(f"  Models folder: {MODELS_DIR}", flush=True)
    warm_async("u2netp")        # pre-load the fast model once at startup
    if not os.environ.get("DEVREMBG_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
"""
devrembg Launcher - desktop launcher
Author: devenci.cd

Double-click this file (.pyw = no console window) or run:  python devrem_launcher.pyw
It installs missing components (Flask, rembg, onnxruntime, Pillow, pystray), downloads the AI models
once (u2netp + u2net, ~180 MB total), starts/stops the background remover and gives you a clickable
link. Once started it hides to the system tray; use the tray menu to reopen the launcher or exit.
Keep it next to devrembg.py and ui.html.
Tip: Python 3.10 - 3.12 is the safest choice for rembg / onnxruntime.
"""
import base64, ctypes, importlib, importlib.util, io, json, math, os, queue, random, re, socket, struct
import subprocess, sys, threading, time, webbrowser, zlib
import tkinter as tk
from pathlib import Path

APP = Path(__file__).resolve().parent
SCRIPT = APP / "devrembg.py"
CONFIG = APP / "config.json"
ASSETS = APP / "assets"
MODELS = APP / "models"
PORT = 5858
URL = f"http://127.0.0.1:{PORT}"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
W, H = 480, 620
UI_ICON_SIZE = 48
URLRE = re.compile(r"https?://[^\s]+")
MODEL_FILES = ("u2netp.onnx", "u2net.onnx")

# (import name, pip name)
DEPS = [("flask", "flask"), ("rembg", "rembg"), ("onnxruntime", "onnxruntime"),
        ("PIL", "pillow"), ("pystray", "pystray")]
CRITICAL = ("flask", "rembg", "onnxruntime", "PIL")

THEMES = {
    "light": dict(bg="#fffaf0", card="#ffffff", field="#fff4da", line="#f0d9a8", text="#2a2012", sub="#7b6a4e",
                  a="#f59e0b", a2="#d98706", b="#b45309", ok="#14a67a", err="#e0364a", warn="#d98a00",
                  btn="#fdebc2", btnh="#fbdd99", on="#2b1a00", c1="#f7c860", c2="#fbd9a0"),
    "dark":  dict(bg="#17120a", card="#241d10", field="#0d0a05", line="#5a4620", text="#fdf3df", sub="#b5a283",
                  a="#fbbf24", a2="#fcd34d", b="#f59e0b", ok="#2fd39a", err="#ff5a6a", warn="#ffb020",
                  btn="#33280f", btnh="#47381a", on="#2b1a00", c1="#8a6414", c2="#6b4a10"),
}


# ---------- config ----------
def cfg():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cfg(**kw):
    c = cfg()
    c.update(kw)
    CONFIG.write_text(json.dumps(c, indent=2), encoding="utf-8")


# ---------- app icon (generated, saved to ./assets/devrembg.png) ----------
def make_png(size=128):
    """Amber rounded square with a white 'subject' cut-out (head + shoulders)."""
    ss, r = 2, 0.22
    ga, gb = (251, 191, 36), (234, 88, 12)

    def in_round(x, y):
        cx, cy = min(max(x, r), 1 - r), min(max(y, r), 1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r

    def subject(x, y):
        if (x - 0.5) ** 2 + (y - 0.37) ** 2 <= 0.15 ** 2:
            return True
        return y <= 0.88 and ((x - 0.5) / 0.30) ** 2 + ((y - 0.84) / 0.22) ** 2 <= 1

    raw = bytearray()
    for py in range(size):
        raw.append(0)
        for px in range(size):
            cov = arr = 0
            for sy in range(ss):
                for sx in range(ss):
                    x, y = (px + (sx + .5) / ss) / size, (py + (sy + .5) / ss) / size
                    if in_round(x, y):
                        cov += 1
                        if subject(x, y):
                            arr += 1
            if not cov:
                raw += b"\x00\x00\x00\x00"
                continue
            tt = (px + py) / (2 * size)
            af = arr / cov
            rgb = [int((ga[i] + (gb[i] - ga[i]) * tt) * (1 - af) + 255 * af) for i in range(3)]
            raw += bytes(rgb) + bytes([int(255 * cov / (ss * ss))])

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xffffffff)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def ensure_icon():
    png_path = ASSETS / "devrembg.png"
    try:
        ASSETS.mkdir(exist_ok=True)
        if png_path.exists():
            return png_path.read_bytes()
        png = make_png(128)
        png_path.write_bytes(png)
        return png
    except Exception:
        return make_png(128)


# ---------- helpers ----------
def python_exe():
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


def models_ready():
    return all((MODELS / f).exists() for f in MODEL_FILES)


class Launcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("devrembg Launcher")
        self.geometry(f"{W}x{H}")
        self.resizable(False, False)
        self.icon = tk.PhotoImage(data=base64.b64encode(ensure_icon()))
        self.iconphoto(True, self.icon)
        self.logo = tk.PhotoImage(data=base64.b64encode(make_png(UI_ICON_SIZE)))
        self.theme = cfg().get("theme", "light")
        self.auto = True
        self.proc = None
        self.tray = None
        self.busy = False
        self.stopping = False
        self.n = 0
        self.last = None
        self.q = queue.Queue()
        self.cubes = [[random.uniform(0, W), random.uniform(0, H), random.uniform(10, 26),
                       random.uniform(0, 6.28), random.uniform(10, 26), random.uniform(-.6, .6)] for _ in range(16)]
        self.canvas = tk.Canvas(self, width=W, height=H, highlightthickness=0, bd=0)
        self.canvas.place(x=0, y=0)
        self.log = tk.Text(self, font=("Consolas", 9), bd=0, highlightthickness=0, wrap="word",
                           state="disabled", padx=4, pady=4, cursor="arrow")
        self.log.tag_configure("link", underline=True)
        self.log.tag_bind("link", "<Enter>", lambda e: self.log.config(cursor="hand2"))
        self.log.tag_bind("link", "<Leave>", lambda e: self.log.config(cursor="arrow"))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.render()
        self.write("Welcome. devrembg will be available at " + URL)
        self.animate()
        self.poll()
        self.after(400, self.start)

    @property
    def t(self):
        return THEMES[self.theme]

    # ---------- drawing ----------
    def rr(self, x1, y1, x2, y2, r, fill, outline="", tags="ui"):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
               x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.canvas.create_polygon(pts, smooth=True, fill=fill, outline=outline, tags=tags)

    def button(self, key, x, y, w, h, text, cmd, kind="soft", size=10):
        t, c = self.t, self.canvas
        fill, hov, fg = {"primary": (t["a"], t["a2"], t["on"]), "danger": (t["err"], "#c42a3c", "#ffffff")}.get(
            kind, (t["btn"], t["btnh"], t["text"]))
        tag = "b_" + key
        shape = self.rr(x, y, x + w, y + h, 12, fill, tags=("ui", tag))
        c.create_text(x + w / 2, y + h / 2, text=text, fill=fg, font=("Segoe UI", size, "bold"), tags=("ui", tag))
        c.tag_bind(tag, "<Enter>", lambda e: (c.itemconfig(shape, fill=hov), c.config(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda e: (c.itemconfig(shape, fill=fill), c.config(cursor="")))
        c.tag_bind(tag, "<Button-1>", lambda e: cmd())

    def render(self):
        t, c = self.t, self.canvas
        c.delete("ui")
        c.configure(bg=t["bg"])
        run = self.proc is not None and self.proc.poll() is None

        c.create_image(28, 22, image=self.logo, anchor="nw", tags="ui")
        c.create_text(88, 24, text="devrembg", anchor="nw", fill=t["text"], font=("Segoe UI", 17, "bold"), tags="ui")
        c.create_text(88, 54, text="Offline background remover", anchor="nw", fill=t["b"],
                      font=("Segoe UI", 10, "bold"), tags="ui")
        self.button("theme", W - 28 - 84, 28, 84, 34, "Dark" if self.theme == "light" else "Light", self.toggle_theme)

        # status card
        self.rr(24, 88, W - 24, 196, 18, t["card"], t["line"])
        col, label = (t["warn"], "Setting up...") if self.busy else (t["ok"], "Server running") if run else (t["err"], "Server stopped")
        c.create_oval(44, 108, 58, 122, fill=col, outline="", tags="ui")
        c.create_text(70, 105, text=label, anchor="nw", fill=t["text"], font=("Segoe UI", 12, "bold"), tags="ui")
        c.create_text(70, 130, text=URL, anchor="nw", fill=t["b"], font=("Segoe UI", 10, "underline"), tags=("ui", "ulink"))
        c.tag_bind("ulink", "<Button-1>", lambda e: webbrowser.open(URL))
        c.tag_bind("ulink", "<Enter>", lambda e: c.config(cursor="hand2"))
        c.tag_bind("ulink", "<Leave>", lambda e: c.config(cursor=""))
        ok = models_ready()
        c.create_text(44, 160, text="AI models ready (u2netp + u2net, offline)" if ok else "AI models download once on start (~180 MB)",
                      anchor="nw", fill=t["ok"] if ok else t["warn"], font=("Segoe UI", 9), tags="ui")

        # actions
        if self.busy:
            self.button("main", 24, 212, W - 48, 52, "Setting up...", lambda: None, "primary", 12)
        elif run:
            self.button("main", 24, 212, W - 48, 52, "Stop server", self.stop, "danger", 12)
        else:
            self.button("main", 24, 212, W - 48, 52, "Start server", self.start, "primary", 12)
        self.button("open", 24, 276, 212, 40, "Open in browser", lambda: webbrowser.open(URL))
        self.button("models", 244, 276, 212, 40, "Open models folder", self.open_models)

        # activity
        c.create_text(28, 336, text="Activity", anchor="nw", fill=t["text"], font=("Segoe UI", 11, "bold"), tags="ui")
        self.button("auto", 120, 330, 104, 28, "Auto-open: " + ("On" if self.auto else "Off"), self.toggle_auto, size=9)
        self.button("upd", 232, 330, 100, 28, "Update rembg", self.update_rembg, size=9)
        self.button("restart", 340, 330, 116, 28, "Restart launcher", self.restart, size=9)
        self.rr(24, 368, W - 24, H - 24, 14, t["field"], t["line"])
        c.create_window(34, 376, window=self.log, anchor="nw", width=W - 68, height=H - 24 - 368 - 16, tags="ui")
        self.log.configure(bg=t["field"], fg=t["sub"], insertbackground=t["text"])
        self.log.tag_configure("link", foreground=t["b"])
        c.tag_lower("cube")
        self.last = self.state_key()

    def state_key(self):
        run = self.proc is not None and self.proc.poll() is None
        return (run, self.busy, self.theme, self.auto, models_ready())

    def refresh_logo(self):
        """Use a smooth Pillow-resized logo when Pillow is available."""
        try:
            image_module = importlib.import_module("PIL.Image")
            image_tk = importlib.import_module("PIL.ImageTk")
        except ImportError:
            return
        resampling = getattr(image_module, "Resampling", image_module)
        image = image_module.open(io.BytesIO(ensure_icon())).convert("RGBA")
        image = image.resize((UI_ICON_SIZE, UI_ICON_SIZE), resampling.LANCZOS)
        self.logo = image_tk.PhotoImage(image)
        self.render()

    def animate(self):
        t, c = self.t, self.canvas
        c.delete("cube")
        for cb in self.cubes:
            cb[1] -= cb[4] * 0.03
            cb[3] += cb[5] * 0.03
            if cb[1] < -30:
                cb[1], cb[0] = H + 30, random.uniform(0, W)
            pts = []
            for k in range(4):
                a = cb[3] + k * math.pi / 2 + math.pi / 4
                pts += [cb[0] + math.cos(a) * cb[2], cb[1] + math.sin(a) * cb[2]]
            c.create_polygon(pts, outline=t["c1"] if cb[2] > 18 else t["c2"], fill="", width=1.2, tags="cube")
        c.tag_lower("cube")
        self.after(33, self.animate)

    # ---------- log ----------
    def write(self, text):
        lg = self.log
        lg.configure(state="normal")
        pos = 0
        for m in URLRE.finditer(text):
            lg.insert("end", text[pos:m.start()])
            tag = f"u{self.n}"
            self.n += 1
            lg.insert("end", m.group(0), ("link", tag))
            lg.tag_bind(tag, "<Button-1>", lambda e, u=m.group(0): webbrowser.open(u))
            pos = m.end()
        lg.insert("end", text[pos:].rstrip("\r\n") + "\n")
        lg.see("end")
        lg.configure(state="disabled")

    def poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                item() if callable(item) else self.write(item)
        except queue.Empty:
            pass
        if self.state_key() != self.last:
            self.render()
        self.after(250, self.poll)

    # ---------- actions ----------
    def run_cmd(self, args, done=None):
        def work():
            try:
                p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     cwd=str(APP), creationflags=NOWIN)
                for line in p.stdout:
                    self.q.put(line)
                p.wait()
            except OSError as exc:
                self.q.put(f"Could not run command: {exc}")
            if done:
                self.q.put(done)
        threading.Thread(target=work, daemon=True).start()

    def missing(self):
        return [(mod, pip) for mod, pip in DEPS if importlib.util.find_spec(mod) is None]

    def start(self):
        if self.busy or (self.proc and self.proc.poll() is None):
            return
        if not SCRIPT.exists():
            self.write(f"{SCRIPT.name} not found next to the launcher.")
            return
        if not (APP / "ui.html").exists():
            self.write("ui.html not found next to the launcher.")
            return
        miss = self.missing()
        if miss:
            self.busy = True
            self.write("First run setup. Installing: " + ", ".join(p for _, p in miss))
            self.run_cmd([python_exe(), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                          "--upgrade", *[p for _, p in miss]], done=self.after_setup)
        else:
            self.ensure_models()

    def after_setup(self):
        importlib.invalidate_caches()
        failed = [m for m, _ in self.missing() if m in CRITICAL]
        if failed:
            self.busy = False
            self.write("Setup failed (" + ", ".join(failed) + "). Check your internet connection and Python "
                       "version (3.10 - 3.12 recommended), then try again.")
            return
        self.write("Setup complete.")
        self.ensure_models()

    def ensure_models(self):
        """Download the AI models once so the app can run fully offline afterwards."""
        if models_ready():
            self.busy = False
            self.launch()
            return
        self.busy = True
        self.write("Downloading AI models (one-time, needs internet) ...")
        self.run_cmd([python_exe(), "-u", str(SCRIPT), "--prefetch"], done=self.after_models)

    def after_models(self):
        self.busy = False
        if models_ready():
            self.write("Models ready. devrembg now works offline.")
        else:
            self.write("Some models could not be downloaded. The app will still start; "
                       "missing models download on first use (internet needed once).")
        self.launch()

    def start_tray(self):
        if self.tray is not None:
            return True
        try:
            pystray = importlib.import_module("pystray")
            Image = importlib.import_module("PIL.Image")
            menu = pystray.Menu(
                pystray.MenuItem("Show launcher", self.show_from_tray, default=True),
                pystray.MenuItem("Restart launcher", self.restart_from_tray),
                pystray.MenuItem("Exit", self.exit_from_tray),
            )
            image = Image.open(io.BytesIO(ensure_icon())).copy()
            self.tray = pystray.Icon("devrembg", image, "devrembg", menu)
            self.tray.run_detached()
            return True
        except Exception as exc:  # tray is optional; the launcher still works without it
            self.tray = None
            self.write(f"System tray unavailable ({exc}). The window will stay open instead.")
            return False

    def show_from_tray(self, *_):
        self.q.put(self.show_window)

    def exit_from_tray(self, *_):
        self.q.put(self.quit_app)

    def restart_from_tray(self, *_):
        self.q.put(self.restart)

    def show_window(self):
        self.deiconify()
        self.state("normal")
        self.lift()

    def hide_to_tray(self):
        if self.tray:
            self.withdraw()

    def on_close(self):
        if self.tray:
            self.withdraw()
        else:
            self.quit_app()

    def launch(self):
        self.refresh_logo()
        self.start_tray()
        self.stopping = False
        self.proc = subprocess.Popen([python_exe(), "-u", str(SCRIPT)], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, cwd=str(APP), creationflags=NOWIN,
                                     env={**os.environ, "DEVREMBG_NO_BROWSER": "1"})
        proc = self.proc

        def reader():
            for line in proc.stdout:
                self.q.put(line)
            if not self.stopping:
                self.q.put("Server exited. See the messages above for the reason.")

        def wait_ready():
            for _ in range(80):
                try:
                    socket.create_connection(("127.0.0.1", PORT), 0.3).close()
                    break
                except OSError:
                    if proc.poll() is not None:
                        return
                    time.sleep(0.25)
            else:
                self.q.put("The server is not responding yet. Click the link above to try opening it.")
                return
            self.q.put(f"Ready. Click to open: {URL}")
            self.q.put(self.hide_to_tray)
            if self.auto:
                webbrowser.open(URL)

        threading.Thread(target=reader, daemon=True).start()
        threading.Thread(target=wait_ready, daemon=True).start()
        self.write(f"Starting server... open it any time at {URL}")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.stopping = True
            self.proc.terminate()
            self.write("Server stopped.")

    def restart(self):
        if self.busy:
            self.show_window()
            self.write("Please wait for setup to finish before restarting.")
            return
        proc = self.proc
        if proc and proc.poll() is None:
            self.stop()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        try:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve())], cwd=str(APP), creationflags=NOWIN)
        except OSError as exc:
            self.write(f"Could not restart the launcher: {exc}")
            return
        if self.tray:
            self.tray.stop()
            self.tray = None
        self.destroy()

    def toggle_theme(self):
        self.theme = "dark" if self.theme == "light" else "light"
        save_cfg(theme=self.theme)
        self.render()

    def toggle_auto(self):
        self.auto = not self.auto
        self.render()

    def open_models(self):
        MODELS.mkdir(exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(MODELS)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(MODELS)])

    def update_rembg(self):
        self.write("Updating rembg and onnxruntime...")
        self.run_cmd([python_exe(), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-U",
                      "rembg", "onnxruntime"],
                     done=lambda: self.write("Update finished. Stop and start the server to apply it."))

    def quit_app(self):
        self.stop()
        if self.tray:
            self.tray.stop()
            self.tray = None
        self.destroy()


if __name__ == "__main__":
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("devrembg.launcher")
    except Exception:
        pass
    Launcher().mainloop()
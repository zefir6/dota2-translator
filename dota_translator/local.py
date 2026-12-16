"""A translation model run on this PC: what the hardware allows next to Dota, downloading it, running it.

The model runs in llama.cpp's llama-server, downloaded from its GitHub releases (the Vulkan build, which drives
NVIDIA, AMD and Intel cards on Windows and Linux, or the CPU build when there is no Vulkan; on a Mac, the Metal
build). The model file comes from Hugging Face. Both are checked against the SHA-256 their sites publish, and kept in
DATA_DIR.

The server runs only while the app does, at low priority, so Dota wins any contest for the processor.
It goes on the graphics card only when the model fits beside what Dota itself needs there.
"""
import ctypes
import ctypes.util
import json
import logging
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import gsi, update
from .config import DATA_DIR
from .translate import TranslationError, _request

log = logging.getLogger(__name__)
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
MB = 1 << 20

LLAMA_REPO = "ggml-org/llama.cpp"
LLAMA_TAG = "b13372"  # tried first; the newest release is used if this one is gone
LLAMA_API = f"https://api.github.com/repos/{LLAMA_REPO}/releases"
LLAMA_DOWNLOADS = f"https://github.com/{LLAMA_REPO}/releases/download/"
HF = "https://huggingface.co"
GEMMA_TERMS = "https://ai.google.dev/gemma/terms"
CONTEXT = 2048  # tokens: the prompt, six lines of context and the answer fit with room to spare


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    repo: str        # on Hugging Face
    file: str
    size_mb: int     # the download
    vram_mb: int     # on the graphics card, with its context
    ram_mb: int      # total memory the PC should have to run it on the processor next to Dota
    note: str


MODELS = {
    "gemma3-4b": Model("gemma3-4b", "Gemma 3 4B", "ggml-org/gemma-3-4b-it-GGUF", "gemma-3-4b-it-Q4_K_M.gguf",
                       2490, 3500, 12 * 1024, "good with slang"),
    "gemma3-12b": Model("gemma3-12b", "Gemma 3 12B", "ggml-org/gemma-3-12b-it-GGUF", "gemma-3-12b-it-Q4_K_M.gguf",
                        7300, 9000, 24 * 1024, "better, for big graphics cards"),
}
SMALL = "gemma3-4b"


# ---- hardware --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Gpu:
    name: str
    vram_mb: int
    device: str = ""  # llama.cpp's name for it, such as Vulkan0, once known


@dataclass(frozen=True)
class Hardware:
    gpus: tuple = ()
    ram_mb: int = 0
    cpus: int = 1

    @property
    def gpu(self) -> Gpu | None:
        """The card with the most memory of its own."""
        return max(self.gpus, key=lambda g: g.vram_mb, default=None)


_INTEGRATED = re.compile(r"\b(UHD|Iris|HD Graphics|Xe Graphics|Integrated|Radeon(\(TM\))? Graphics|"
                         r"Radeon Vega \d+|Vega \d+ Graphics|\d{3}M\b|llvmpipe|lavapipe|Basic Render|Microsoft|"
                         r"Parsec|Virtual)", re.I)


def dedicated(gpu: Gpu) -> bool:
    """Integrated graphics share the PC's memory: no room of their own to spare."""
    return gpu.vram_mb >= 2048 and not _INTEGRATED.search(gpu.name)


def linux_gpus(drm: Path = Path("/sys/class/drm"), run=subprocess.run) -> list[Gpu]:
    gpus = []
    for card in sorted(drm.glob("card*")):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        try:  # amdgpu reports its memory; the others do not here
            vram = int((card / "device/mem_info_vram_total").read_text()) // MB
        except (OSError, ValueError):
            continue
        name = ""
        for source in ("device/product_name", "device/label"):
            try:
                name = (card / source).read_text().strip()
            except OSError:
                pass
            if name:
                break
        gpus.append(Gpu(name or "AMD graphics card", vram))
    if shutil.which("nvidia-smi"):
        try:
            out = run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                      capture_output=True, text=True, timeout=10).stdout
            gpus += parse_nvidia_smi(out)
        except (OSError, subprocess.SubprocessError):
            pass
    return gpus


def parse_nvidia_smi(text: str) -> list[Gpu]:
    found = (re.fullmatch(r"\s*(.+?),\s*(\d+)\s*", line) for line in text.splitlines())
    return [Gpu(m.group(1), int(m.group(2))) for m in found if m]


def windows_gpus() -> list[Gpu]:
    """From the display adapters' registry keys; the QWORD value is right above 4 GB, unlike WMI."""
    import winreg
    gpus = []
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return gpus
    with root:
        for i in range(64):
            try:
                with winreg.OpenKey(root, f"{i:04d}") as key:
                    name = str(winreg.QueryValueEx(key, "DriverDesc")[0])
                    size = 0
                    for value in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                        try:
                            raw = winreg.QueryValueEx(key, value)[0]
                            size = int.from_bytes(raw, "little") if isinstance(raw, bytes) else int(raw)
                            break
                        except OSError:
                            pass
            except OSError:
                continue
            if size:
                gpus.append(Gpu(name, size // MB))
    return gpus


MACOS_MB = 6 * 1024  # what macOS, Steam and Dota's ordinary memory take


def mac_gpus() -> list[Gpu]:
    """Apple's chips have no graphics memory of their own: a model may use what the system and the game leave."""
    if platform.machine() != "arm64":
        return []
    chip = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                          text=True).stdout.strip()
    total = ram_mb()
    name = f"{chip or 'Apple chip'} ({total / 1024:.0f} GB less {MACOS_MB // 1024} GB for macOS)"
    return [Gpu(name, total - MACOS_MB)]


def ram_mb() -> int:
    if WINDOWS:
        from . import win32
        return win32.total_ram_mb()
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // MB


def parse_devices(text: str) -> list[Gpu]:
    """llama-server --list-devices: '  Vulkan0: NVIDIA GeForce RTX 3060 (12288 MiB, 11000 MiB free)'."""
    found = (re.match(r"\s*(\S+): (.+) \((\d+) MiB, \d+ MiB free\)", line) for line in text.splitlines())
    return [Gpu(m.group(2), int(m.group(3)), m.group(1)) for m in found if m]


def merge(system: list[Gpu], seen: list[Gpu]) -> list[Gpu]:
    """The system's figures, with llama.cpp's device names. A card only llama.cpp saw counts too."""
    seen = [g for g in seen if dedicated(g)]
    out = []
    for gpu in system:
        words = set(re.findall(r"\w{3,}", gpu.name.lower())) - {"graphics", "card", "nvidia", "amd", "intel"}
        match = next((s for s in seen if words & set(re.findall(r"\w{3,}", s.name.lower()))), None)
        if match is None and len(seen) == 1 and len([g for g in system if dedicated(g)]) == 1 and dedicated(gpu):
            match = seen[0]  # one card each side: the same card, named differently
        if match:
            seen.remove(match)
        out.append(Gpu(match.name if match and gpu.name == "AMD graphics card" else gpu.name, gpu.vram_mb,
                       match.device if match else ""))
    return out + seen


def detect(devices: list[Gpu] = ()) -> Hardware:
    system = windows_gpus() if WINDOWS else mac_gpus() if MAC else linux_gpus()
    gpus = merge([g for g in system if dedicated(g)], list(devices))
    return Hardware(tuple(gpus), ram_mb(), os.cpu_count() or 1)


# ---- what fits beside Dota ---------------------------------------------------------------------

def dota_height(dota: Path | None) -> int:
    """The height of Dota's picture, from its video settings, or 0."""
    if not dota:
        return 0
    try:
        text = (dota / "cfg/video.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    match = re.search(r'"setting\.defaultresheight"\s+"(\d+)"', text)
    return int(match.group(1)) if match else 0


def dota_vram_mb(height: int) -> int:
    """What Dota keeps on the graphics card at its best settings, with a margin for the desktop."""
    if not height:
        return 4500
    return (3000 if height <= 1080 else 4000 if height <= 1440 else 5000) + 512


@dataclass(frozen=True)
class Advice:
    model: str | None   # None: this PC had better use a free online engine
    device: str | None  # "gpu" or "cpu"
    reason: str
    fits: dict = field(default_factory=dict)  # model id -> {"gpu": bool, "cpu": bool}


def recommend(hw: Hardware, dota_mb: int) -> Advice:
    gpu = hw.gpu
    spare = gpu.vram_mb - dota_mb if gpu else 0
    fits = {m.id: {"gpu": bool(gpu) and spare >= m.vram_mb, "cpu": hw.ram_mb >= m.ram_mb} for m in MODELS.values()}
    card = f"{gpu.name}, {gpu.vram_mb / 1024:.0f} GB" if gpu else "No graphics card with memory of its own"
    dota = f"Dota needs about {dota_mb / 1024:.1f} GB of it"
    for model in sorted(MODELS.values(), key=lambda m: -m.vram_mb):
        if fits[model.id]["gpu"]:
            return Advice(model.id, "gpu", f"{card}. {dota}, so {model.name} fits on the graphics card.", fits)
    small = MODELS[SMALL]
    where = f"{card}. {dota}, which leaves too little for a model" if gpu else card
    if fits[SMALL]["cpu"]:
        return Advice(SMALL, "cpu", f"{where}. {small.name} runs on the processor instead: "
                                    f"a few seconds a line, without slowing Dota.", fits)
    return Advice(None, None, f"{where}, and {hw.ram_mb / 1024:.0f} GB of memory is too little to run one on the "
                              f"processor beside Dota. Google Gemini or Groq, free online, will work better.", fits)


# ---- files ---------------------------------------------------------------------------------------

def vulkan_present() -> bool:
    if WINDOWS:
        return (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/vulkan-1.dll").exists()
    return bool(ctypes.util.find_library("vulkan"))


def runtime_asset_suffix(vulkan: bool) -> str:
    if WINDOWS:
        return "-bin-win-vulkan-x64.zip" if vulkan else "-bin-win-cpu-x64.zip"
    if MAC:
        return f"-bin-macos-{'arm64' if platform.machine() == 'arm64' else 'x64'}.tar.gz"
    return "-bin-ubuntu-vulkan-x64.tar.gz" if vulkan else "-bin-ubuntu-x64.tar.gz"


def pick_asset(release: dict, suffix: str) -> dict:
    asset = next((a for a in release.get("assets", []) if str(a.get("name", "")).endswith(suffix)), None)
    if not asset:
        raise TranslationError(f"llama.cpp {release.get('tag_name')} has no {suffix.strip('-')} download")
    if not str(asset.get("browser_download_url", "")).startswith(LLAMA_DOWNLOADS):
        raise TranslationError("unexpected llama.cpp download address")
    return asset


def llama_release(suffix: str) -> dict:
    """The pinned release, else the newest with this download. GitHub's "latest" can be one without any builds."""
    accept = {"Accept": "application/vnd.github+json"}
    try:
        return _request(f"{LLAMA_API}/tags/{LLAMA_TAG}", accept)
    except TranslationError as e:
        if e.code != 404:
            raise
    for release in _request(f"{LLAMA_API}?per_page=20", accept):
        if any(str(a.get("name", "")).endswith(suffix) for a in release.get("assets", [])):
            return release
    raise TranslationError(f"llama.cpp has no recent {suffix.strip('-')} download")


def model_file_info(model: Model) -> tuple[str, str, int]:
    """(address, "sha256:…", bytes) of a model file, from Hugging Face's own listing."""
    listing = _request(f"{HF}/api/models/{model.repo}/tree/main")
    entry = next((e for e in listing if isinstance(e, dict) and e.get("path") == model.file), None)
    lfs = (entry or {}).get("lfs") or {}
    if not re.fullmatch(r"[0-9a-f]{64}", str(lfs.get("oid", ""))):
        raise TranslationError(f"{model.file} was not found on Hugging Face")
    url = f"{HF}/{model.repo}/resolve/main/{urllib.parse.quote(model.file)}"
    return url, f"sha256:{lfs['oid']}", int(lfs.get("size") or entry.get("size") or 0)


def extract(archive: Path, into: Path):
    shutil.rmtree(into, ignore_errors=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(into)
    else:
        with tarfile.open(archive) as t:
            t.extractall(into, filter="data")


def find_server(folder: Path) -> Path | None:
    name = "llama-server.exe" if WINDOWS else "llama-server"
    return next(iter(sorted(folder.rglob(name))), None) if folder.is_dir() else None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def threads(cpus: int) -> int:
    """Half the logical processors, at most 8: Dota keeps the rest."""
    return max(2, min(8, cpus // 2))


def server_command(server: Path, model: Path, port: int, device: str, gpu: Gpu | None, cpus: int) -> list[str]:
    command = [str(server), "-m", str(model), "--host", "127.0.0.1", "--port", str(port), "-c", str(CONTEXT),
               "-np", "1", "-t", str(threads(cpus)),
               "--swa-full"]  # Gemma's sliding-window cache cannot keep the instructions between lines without it
    if device == "gpu":
        return command + (["--device", gpu.device] if gpu and gpu.device else []) + ["-ngl", "99"]
    return command + ["--device", "none", "-ngl", "0"]


_PACKAGES = {"libgomp.so.1": ("libgomp", "libgomp1"), "libvulkan.so.1": ("vulkan-loader", "libvulkan1"),
             "libssl.so.3": ("openssl-libs", "libssl3"), "libcrypto.so.3": ("openssl-libs", "libssl3")}


def failure(log_text: str, code) -> str:
    """Why llama-server stopped, in words that say what to do when it is a missing system library."""
    missing = re.search(r"error while loading shared libraries: (\S+?):", log_text)
    if missing:
        lib = missing.group(1)
        fedora, debian = _PACKAGES.get(lib, (lib, lib))
        return (f"llama.cpp needs {lib}, which this system lacks. Install it (Fedora, Bazzite: "
                f"sudo dnf install {fedora} or rpm-ostree install {fedora}; Debian, Ubuntu: sudo apt install "
                f"{debian}), then press Start again.")
    tail = log_text.strip().splitlines()[-3:]
    return "llama-server stopped: " + (" / ".join(tail) or f"code {code}")


def _below_dota():
    """In the child, before llama-server starts: low priority, and gone when the app is."""
    os.nice(10)
    try:
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


class Stopped(Exception):
    """stop() was called while the server was starting."""


# ---- the running model -----------------------------------------------------------------------------

class LocalModel:
    """Owns the download and the server. Every method may be called from any thread; windows read .status()."""

    def __init__(self, config, folder: Path = DATA_DIR):
        self.config, self.folder = config, folder
        self.state = "idle"  # idle, downloading, starting, running, failed
        self.text = ""       # what is happening, for the settings window
        self.progress = None  # 0..1 while downloading
        self.url = ""
        self.device = ""     # where it runs now
        self._hardware = None
        self._advice = (0.0, None)  # (when, Advice): finding Dota's settings is not free
        self._process = self._guard = None
        self._cancel = threading.Event()
        self._lock = threading.RLock()
        self._busy = threading.Lock()  # one download or start at a time

    # -- settings
    @property
    def settings(self) -> dict:
        return {"model": "", "device": "auto", **(self.config["local"] or {})}

    def choose(self, **changes):
        self.config["local"] = {**self.settings, **changes}
        self.config.save()

    # -- what this PC has
    def hardware(self, refresh: bool = False) -> Hardware:
        with self._lock:
            if self._hardware is None or refresh:
                self._hardware = detect(self._devices())
                self._advice = (0.0, None)
            return self._hardware

    @property
    def detected(self) -> bool:
        """Whether hardware() returns at once. The first call takes a few seconds: make it on a worker thread."""
        return self._hardware is not None

    def _devices(self) -> list[Gpu]:
        server = find_server(self.folder / "llama.cpp")
        if not server:
            return []
        cache = self.folder / "devices.json"
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            if saved.get("server") == str(server):
                return [Gpu(*g) for g in saved["devices"]]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            out = subprocess.run([str(server), "--list-devices"], capture_output=True, text=True, timeout=30,
                                 creationflags=0x08000000 if WINDOWS else 0).stdout  # no console window
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("llama-server --list-devices failed: %s", e)
            return []
        devices = parse_devices(out)
        try:
            cache.write_text(json.dumps({"server": str(server), "devices": [list(vars(g).values()) for g in devices]}),
                             encoding="utf-8")
        except OSError:
            pass
        return devices

    def advice(self) -> Advice:
        hardware = self.hardware()
        when, advice = self._advice
        if advice is None or time.monotonic() - when > 30:
            dota = gsi.find_dota(self.config["dota_dir"])
            advice = recommend(hardware, dota_vram_mb(dota_height(dota)))
            self._advice = (time.monotonic(), advice)
        return advice

    def chosen(self) -> tuple[str | None, str]:
        """The model and the device it should run on now: the user's choice, else the advice."""
        advice, settings = self.advice(), self.settings
        model = settings["model"] if settings["model"] in MODELS else advice.model
        device = settings["device"]
        if model and device not in ("gpu", "cpu"):
            device = "gpu" if advice.fits[model]["gpu"] else "cpu"
        return model, device

    def model_path(self, model_id: str) -> Path:
        return self.folder / "models" / MODELS[model_id].file

    def installed(self, model_id: str | None) -> bool:
        return bool(model_id) and self.model_path(model_id).exists() and bool(find_server(self.folder / "llama.cpp"))

    # -- doing it
    def status(self) -> str:
        return self.text

    def _say(self, state, text, progress=None):
        self.state, self.text, self.progress = state, text, progress
        if state == "failed":
            log.warning("local model: %s", text)

    def setup(self):
        """Download what is missing, then start. Blocks: call it on a worker thread."""
        if not self._busy.acquire(blocking=False):
            return
        try:
            self._cancel.clear()
            model_id, device = self.chosen()
            if not model_id:
                return self._say("failed", "No model fits this PC well. Choose one by hand, or an online engine.")
            self._install_runtime()
            self._install_model(MODELS[model_id])
            self.hardware(refresh=True)  # llama.cpp now names the cards
            self._start()
        except update.Cancelled:
            self._say("idle", "Download stopped. It continues where it left off next time.")
        except Stopped:
            self._say("idle", "Stopped.")
        except Exception as e:
            self._say("failed", f"Failed: {e}")
        finally:
            self._busy.release()

    def cancel(self):
        self._cancel.set()

    def _fetch(self, label, url, target, digest, size):
        def progress(done, total):
            total = total or size
            self._say("downloading", f"Downloading {label}: {done / MB:,.0f} of {total / MB:,.0f} MB",
                      done / total if total else None)
        update.download(url, target, digest, max(size, 1) * 2 + (64 << 20), progress, self._cancel.is_set)

    def _install_runtime(self):
        home = self.folder / "llama.cpp"
        if find_server(home):
            return
        self._say("downloading", "Looking up llama.cpp…")
        suffix = runtime_asset_suffix(vulkan_present())
        asset = pick_asset(llama_release(suffix), suffix)
        archive = self.folder / "downloads" / asset["name"]
        self._fetch("llama.cpp", asset["browser_download_url"], archive, str(asset.get("digest")),
                    int(asset.get("size") or 0))
        extract(archive, home)
        archive.unlink(missing_ok=True)
        if not find_server(home):
            raise TranslationError("the llama.cpp download has no llama-server")

    def _install_model(self, model: Model):
        target = self.model_path(model.id)
        if target.exists():
            return
        self._say("downloading", f"Looking up {model.name}…")
        url, digest, size = model_file_info(model)
        self._fetch(model.name, url, target, digest, size)

    def start(self):
        """Start the chosen model if it is downloaded. Blocks: call it on a worker thread."""
        if not self._busy.acquire(blocking=False):
            return
        try:
            if self.installed(self.chosen()[0]):
                self._start()
        except Stopped:
            self._say("idle", "Stopped.")
        except Exception as e:
            self._say("failed", f"Failed: {e}")
        finally:
            self._busy.release()

    def _start(self):
        self.stop()
        model_id, device = self.chosen()
        hw, advice = self.hardware(), self.advice()
        note = ""
        if device == "gpu" and not advice.fits[model_id]["gpu"] and self.settings["device"] != "gpu":
            device, note = "cpu", " The graphics card has too little room beside Dota, so it runs on the processor."
        if device == "gpu" and not hw.gpu:
            device, note = "cpu", " No graphics card was found, so it runs on the processor."
        try:
            self._run(model_id, device, hw)
        except TranslationError:
            if device != "gpu":
                raise
            log.warning("the graphics card did not work, trying the processor")
            device, note = "cpu", " The graphics card did not work, so it runs on the processor."
            self._run(model_id, device, hw)
        where = "graphics card" if device == "gpu" else "processor"
        self._say("running", f"{MODELS[model_id].name} is running on the {where}.{note}")

    def _run(self, model_id, device, hw):
        server = find_server(self.folder / "llama.cpp")
        port = free_port()
        command = server_command(server, self.model_path(model_id), port, device, hw.gpu, hw.cpus)
        self._say("starting", f"Starting {MODELS[model_id].name}…")
        logfile = self.folder / "llama.log"
        with open(logfile, "wb") as out:
            if WINDOWS:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                           creationflags=0x00004000 | 0x08000000)  # below normal, no window
                from . import win32
                win32.end_with_us(int(process._handle))
            else:
                if MAC:  # no Python between fork and exec there: it is not safe in a program with windows
                    command = ["/usr/bin/nice", "-n", "10", *command]
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                           preexec_fn=None if MAC else _below_dota, cwd=server.parent)
                if MAC:  # its input closes when this app ends in any way, and then it ends the server
                    self._guard = subprocess.Popen(["/bin/sh", "-c", f"read _; kill {process.pid}"],
                                                   stdin=subprocess.PIPE)
        with self._lock:
            self._process, self.device = process, device
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 180  # a 7 GB model from a hard disk
        while time.monotonic() < deadline:
            if self._process is not process:
                raise Stopped()
            if process.poll() is not None:
                self._drop_guard()
                raise TranslationError(failure(logfile.read_text(encoding="utf-8", errors="replace"),
                                               process.returncode))
            try:
                if _request(f"{url}/health", timeout=2).get("status") == "ok":
                    self.url = f"{url}/v1"
                    return
            except TranslationError:
                pass
            time.sleep(0.5)
        self.stop()
        raise TranslationError("llama-server did not get ready in three minutes")

    def _drop_guard(self):
        """Once its server is gone, before the number it would end belongs to another program."""
        guard, self._guard = self._guard, None
        if guard:
            guard.kill()
            guard.communicate()

    def stop(self):
        with self._lock:
            process, self._process, self.url = self._process, None, ""
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
        self._drop_guard()
        if self.state in ("running", "starting"):
            self._say("idle", "Stopped.")

    def remove(self, model_id: str):
        self.stop()
        self.model_path(model_id).unlink(missing_ok=True)
        self.model_path(model_id).with_name(MODELS[model_id].file + ".part").unlink(missing_ok=True)
        self._say("idle", f"{MODELS[model_id].name} removed.")

    def wait_ready(self, timeout: float = 60) -> str:
        """The server's address, waiting while it starts."""
        deadline = time.monotonic() + timeout
        while True:
            if self.url and self._process and self._process.poll() is None:
                return self.url
            if self.state not in ("starting", "downloading") or time.monotonic() > deadline:
                raise TranslationError(self.text if self.state == "failed" else
                                       "The model on this PC is not running. Start it in the settings.")
            time.sleep(0.2)


# ---- words for the settings windows --------------------------------------------------------------

def model_labels(advice: Advice) -> dict:
    labels = {}
    for m in MODELS.values():
        label = f"{m.name}, {m.note} ({m.size_mb / 1024:.1f} GB)"
        if m.id == advice.model:
            label += " (recommended)"
        elif not advice.fits[m.id]["gpu"] and not advice.fits[m.id]["cpu"]:
            label += " (may slow Dota down)"
        labels[m.id] = label
    return labels


def device_labels(advice: Advice, model_id: str | None) -> dict:
    fits = advice.fits.get(model_id, {"gpu": False, "cpu": False})
    return {"auto": f"Automatically: the {'graphics card' if fits['gpu'] else 'processor'} for this PC",
            "gpu": "Graphics card: fastest" + ("" if fits["gpu"] else " (may slow Dota down)"),
            "cpu": "Processor: a few seconds a line" + ("" if fits["cpu"] else " (may slow Dota down)")}


def action(model: LocalModel) -> tuple[str, bool]:
    """The label of the main button, and whether it can be pressed."""
    if model.state == "downloading":
        return "Stop downloading", True
    if model.state == "starting":
        return "Starting…", False
    if model.state == "running":
        return "Stop the model", True
    model_id = model.chosen()[0]
    if model.installed(model_id):
        return "Start the model", True
    size = MODELS[model_id].size_mb / 1024 if model_id else 0
    return f"Download ({size:.1f} GB) and start", bool(model_id)


def press(model: LocalModel):
    """What the main button does. Runs on a worker thread when it has to wait."""
    if model.state == "downloading":
        return model.cancel()
    if model.state == "running":
        work = model.stop
    elif model.installed(model.chosen()[0]):
        work = model.start
    else:
        work = model.setup
    threading.Thread(target=work, daemon=True).start()


def restart_if_running(model: LocalModel):
    """After the model or device changed."""
    if model.state in ("running", "failed") and model.installed(model.chosen()[0]):
        threading.Thread(target=model.start, daemon=True).start()

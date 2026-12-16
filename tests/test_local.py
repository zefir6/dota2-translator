import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from dota_translator import gsi, local, translate, update
from dota_translator.config import Config

FAKE_SERVER = r'''#!/usr/bin/env python3
"""Stands in for llama-server: --list-devices, /health and /v1/chat/completions."""
import json, os, sys
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer  # HTTPServer looks up its own name, which can take half a minute on a Mac
args = sys.argv[1:]
if "--list-devices" in args:
    print("Available devices:\n  Vulkan0: NVIDIA GeForce RTX 3060 (12288 MiB, 11000 MiB free)")
    sys.exit(0)
if os.environ.get("FAKE_LLAMA_FAIL") and "-ngl" in args and args[args.index("-ngl") + 1] != "0":
    print("ggml_vulkan: device lost", file=sys.stderr)
    sys.exit(1)
with open(os.environ["FAKE_LLAMA_ARGS"], "a") as f:
    f.write(json.dumps({"args": args, "nice": os.nice(0)}) + "\n")
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send({"status": "ok"})
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send({"choices": [{"message": {"content": '{"lang": "ru", "text": "go rosh"}'}}]})
    def send(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
TCPServer(("127.0.0.1", int(args[args.index("--port") + 1])), H).serve_forever()
'''


def hardware(vram=0, ram=16, name="NVIDIA GeForce RTX 3060", cpus=16):
    gpus = (local.Gpu(name, vram * 1024, "Vulkan0"),) if vram else ()
    return local.Hardware(gpus, ram * 1024, cpus)


class Detection(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(local.parse_nvidia_smi("NVIDIA GeForce RTX 4070, 12282\n\nbad line\n"),
                         [local.Gpu("NVIDIA GeForce RTX 4070", 12282)])
        text = ("load_backend: loaded Vulkan backend\nAvailable devices:\n"
                "  Vulkan0: AMD Radeon RX 7800 XT (RADV NAVI32) (16368 MiB, 15200 MiB free)\n"
                "  Vulkan1: AMD Radeon Graphics (RADV RAPHAEL_MENDOCINO) (15000 MiB, 14000 MiB free)\n")
        self.assertEqual(local.parse_devices(text), [
            local.Gpu("AMD Radeon RX 7800 XT (RADV NAVI32)", 16368, "Vulkan0"),
            local.Gpu("AMD Radeon Graphics (RADV RAPHAEL_MENDOCINO)", 15000, "Vulkan1")])
        self.assertEqual(local.parse_devices("Available devices:\n  (none)\n"), [])

    def test_integrated_graphics_do_not_count(self):
        for name, vram in (("Intel(R) UHD Graphics 770", 4096), ("AMD Radeon(TM) Graphics", 4096),
                           ("AMD Radeon 780M", 8192), ("Microsoft Basic Render Driver", 4096),
                           ("NVIDIA GeForce GTX 1050", 1024)):
            self.assertFalse(local.dedicated(local.Gpu(name, vram)), name)
        self.assertTrue(local.dedicated(local.Gpu("NVIDIA GeForce RTX 3060", 12288)))
        self.assertTrue(local.dedicated(local.Gpu("AMD Radeon RX 6600", 8176)))

    def test_linux_sysfs_and_nvidia_smi(self):
        with tempfile.TemporaryDirectory() as tmp:
            drm = Path(tmp)
            for card, vram, name in (("card0", 512 << 20, ""), ("card1", 8 << 30, "AMD Radeon RX 6600")):
                (drm / card / "device").mkdir(parents=True)
                (drm / card / "device/mem_info_vram_total").write_text(str(vram))
                if name:
                    (drm / card / "device/product_name").write_text(name + "\n")
            (drm / "card1-DP-1").mkdir()
            (drm / "card2/device").mkdir(parents=True)  # no memory figure: not amdgpu
            run = mock.Mock(return_value=mock.Mock(stdout="NVIDIA GeForce RTX 3080, 10240\n"))
            with mock.patch("shutil.which", return_value="/usr/bin/nvidia-smi"):
                gpus = local.linux_gpus(drm, run)
        self.assertEqual(gpus, [local.Gpu("AMD graphics card", 512), local.Gpu("AMD Radeon RX 6600", 8192),
                                local.Gpu("NVIDIA GeForce RTX 3080", 10240)])

    def test_llama_cpp_names_the_cards(self):
        seen = [local.Gpu("NVIDIA GeForce RTX 3060", 12288, "Vulkan0"),
                local.Gpu("Intel(R) UHD Graphics 770", 15000, "Vulkan1")]
        self.assertEqual(local.merge([local.Gpu("NVIDIA GeForce RTX 3060", 12288)], seen),
                         [local.Gpu("NVIDIA GeForce RTX 3060", 12288, "Vulkan0")])
        # One card each side, named differently by the driver and by Vulkan
        self.assertEqual(local.merge([local.Gpu("AMD graphics card", 8192)],
                                     [local.Gpu("AMD Radeon RX 6600 (RADV NAVI23)", 8176, "Vulkan0")]),
                         [local.Gpu("AMD Radeon RX 6600 (RADV NAVI23)", 8192, "Vulkan0")])
        # Only llama.cpp saw it (an Intel Arc card, say)
        self.assertEqual(local.merge([], [local.Gpu("Intel(R) Arc(TM) A770", 16256, "Vulkan0")]),
                         [local.Gpu("Intel(R) Arc(TM) A770", 16256, "Vulkan0")])

    def test_dota_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            dota = Path(tmp)
            self.assertEqual(local.dota_height(dota), 0)
            (dota / "cfg").mkdir()
            (dota / "cfg/video.txt").write_text('"config"\n{\n\t"setting.defaultres"\t\t"2560"\n'
                                                '\t"setting.defaultresheight"\t\t"1440"\n}\n')
            self.assertEqual(local.dota_height(dota), 1440)
        self.assertEqual([local.dota_vram_mb(h) for h in (0, 1080, 1440, 2160)], [4500, 3512, 4512, 5512])


class Release(unittest.TestCase):
    def test_pinned_release_gone(self):
        builds = {"tag_name": "b2", "assets": [{"name": "llama-b2-bin-win-cpu-x64.zip"}]}
        listing = [{"tag_name": "v1.2.0", "assets": [{"name": "nightly-tag.txt"}]}, builds]

        def request(url, *_args):
            if "/tags/" in url:
                error = translate.TranslationError("HTTP 404")
                error.code = 404
                raise error
            return listing
        with mock.patch.object(local, "_request", request):
            self.assertIs(local.llama_release("-bin-win-cpu-x64.zip"), builds)
            with self.assertRaisesRegex(translate.TranslationError, "no recent"):
                local.llama_release("-bin-none.zip")


class Advice(unittest.TestCase):
    def test_table(self):
        cases = {  # (VRAM GB, RAM GB, Dota height) -> (model, device)
            (24, 32, 2160): ("gemma3-12b", "gpu"),
            (16, 32, 1440): ("gemma3-12b", "gpu"),
            (12, 16, 1440): ("gemma3-4b", "gpu"),
            (8, 16, 1080): ("gemma3-4b", "gpu"),
            (8, 16, 2160): ("gemma3-4b", "cpu"),
            (6, 16, 1080): ("gemma3-4b", "cpu"),
            (4, 16, 1080): ("gemma3-4b", "cpu"),
            (0, 16, 1080): ("gemma3-4b", "cpu"),
            (6, 8, 1080): (None, None),
            (0, 8, 0): (None, None),
        }
        for (vram, ram, height), expected in cases.items():
            advice = local.recommend(hardware(vram, ram), local.dota_vram_mb(height))
            self.assertEqual((advice.model, advice.device), expected, (vram, ram, height))

    def test_reasons_and_fits(self):
        advice = local.recommend(hardware(12), local.dota_vram_mb(1440))
        self.assertEqual(advice.reason, "NVIDIA GeForce RTX 3060, 12 GB. Dota needs about 4.4 GB of it, "
                                        "so Gemma 3 4B fits on the graphics card.")
        self.assertEqual(advice.fits["gemma3-12b"], {"gpu": False, "cpu": False})
        self.assertIn("runs on the processor", local.recommend(hardware(6), 3512).reason)
        self.assertIn("Gemini or Groq", local.recommend(hardware(0, 8), 4500).reason)

    def test_server_command(self):
        server, model = Path("/x/llama-server"), Path("/m/a.gguf")
        gpu = local.Gpu("RTX", 12288, "Vulkan1")
        self.assertEqual(local.server_command(server, model, 5000, "gpu", gpu, 16)[-4:],
                         ["--device", "Vulkan1", "-ngl", "99"])
        cpu = local.server_command(server, model, 5000, "cpu", gpu, 16)
        self.assertEqual(cpu[-4:], ["--device", "none", "-ngl", "0"])
        self.assertEqual(cpu[cpu.index("-t") + 1], "8")
        self.assertIn("--swa-full", cpu)  # or llama.cpp reads the whole prompt again for every line
        self.assertEqual([local.threads(n) for n in (1, 4, 12, 64)], [2, 2, 6, 8])

    def test_missing_library_is_named(self):
        text = ("./llama-server: error while loading shared libraries: libgomp.so.1: "
                "cannot open shared object file: No such file or directory\n")
        self.assertIn("sudo dnf install libgomp", local.failure(text, 127))
        self.assertEqual(local.failure("a\nb\nc\nd\n", 1), "llama-server stopped: b / c / d")


class Files(BaseHTTPRequestHandler):
    """Serves test.files, honouring Range; counts requests."""
    files: dict = {}
    requests: list = []

    def do_GET(self):
        Files.requests.append((self.path, self.headers.get("Range")))
        if self.path.startswith("/api/"):
            return self.reply(200, json.dumps(self.files[self.path]).encode(), "application/json")
        body = self.files.get(self.path)
        if body is None:
            return self.reply(404, b"")
        start = int(self.headers["Range"].split("=")[1].rstrip("-")) if self.headers.get("Range") else 0
        self.reply(206 if start else 200, body[start:])

    def reply(self, code, body, kind="application/octet-stream"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class WithFiles(unittest.TestCase):
    def setUp(self):
        Files.files, Files.requests = {}, []
        server = gsi._Server(("127.0.0.1", 0), Files)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class Download(WithFiles):
    def test_resumes_and_checks(self):
        data = bytes(range(256)) * 4096
        Files.files["/f"] = data
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        target = self.tmp / "out/f.bin"
        stops, seen = iter([False] * 3 + [True]), []
        with self.assertRaises(update.Cancelled):
            update.download(f"{self.base}/f", target, digest, 1 << 30, lambda d, t: seen.append(t),
                            lambda: next(stops))
        self.assertTrue(target.with_name("f.bin.part").exists())
        self.assertEqual(seen[0], len(data))
        update.download(f"{self.base}/f", target, digest, 1 << 30)
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(target.with_name("f.bin.part").exists())
        self.assertEqual(Files.requests[-1], ("/f", f"bytes={4 * 65536}-"))

    def test_rejects_bad_files(self):
        Files.files["/f"] = b"x" * 1000
        with self.assertRaisesRegex(ValueError, "checksum"):
            update.download(f"{self.base}/f", self.tmp / "f", "sha256:" + "0" * 64, 1 << 20)
        self.assertEqual(list(self.tmp.iterdir()), [])
        with self.assertRaisesRegex(ValueError, "too large"):
            update.download(f"{self.base}/f", self.tmp / "f", "sha256:" + "0" * 64, 100)
        with self.assertRaisesRegex(ValueError, "no checksum"):
            update.download(f"{self.base}/f", self.tmp / "f", "", 1 << 20)
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=10)), \
                self.assertRaisesRegex(OSError, "disk space"):
            update.download(f"{self.base}/f", self.tmp / "f", "sha256:" + "0" * 64, 1 << 20)


SYSTEM_GPUS = "mac_gpus" if sys.platform == "darwin" else "linux_gpus"


@unittest.skipIf(sys.platform == "win32", "the stand-in llama-server is a script")
class Running(WithFiles):
    """Download, start, translate and stop, against stand-ins for GitHub, Hugging Face and llama-server."""

    def setUp(self):
        super().setUp()
        self.config = Config(self.tmp / "config.json")
        self.config["engine"] = "local"
        self.args = self.tmp / "args.jsonl"
        env = mock.patch.dict("os.environ", {"FAKE_LLAMA_ARGS": str(self.args)})
        env.start()
        self.addCleanup(env.stop)
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as t:
            script = FAKE_SERVER.encode()
            info = tarfile.TarInfo("llama-b1/llama-server")
            info.size, info.mode = len(script), 0o755
            t.addfile(info, io.BytesIO(script))
        self.archive, self.weights = archive.getvalue(), b"GGUF" + b"\0" * 5000
        Files.files["/llama.tar.gz"] = self.archive
        Files.files["/model.gguf"] = self.weights
        model = local.MODELS["gemma3-4b"]
        self.release = {"tag_name": "b1", "assets": [{
            "name": "llama-b1" + local.runtime_asset_suffix(True), "size": len(self.archive),
            "browser_download_url": f"{self.base}/llama.tar.gz",
            "digest": "sha256:" + hashlib.sha256(self.archive).hexdigest()}]}
        info = (f"{self.base}/model.gguf", "sha256:" + hashlib.sha256(self.weights).hexdigest(), len(self.weights))
        for target, value in (("llama_release", lambda suffix: self.release), ("model_file_info", lambda m: info),
                              ("LLAMA_DOWNLOADS", self.base), ("vulkan_present", lambda: True),
                              (SYSTEM_GPUS, lambda: [local.Gpu("NVIDIA GeForce RTX 3060", 12288)]),
                              ("ram_mb", lambda: 16384)):
            patch = mock.patch.object(local, target, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.local = local.LocalModel(self.config, self.tmp / "data")
        self.addCleanup(self.local.stop)
        self.assertEqual(model.id, self.local.chosen()[0])

    def runs(self):
        return [json.loads(line) for line in self.args.read_text().splitlines()]

    def test_download_start_translate_stop(self):
        self.assertFalse(self.local.installed("gemma3-4b"))
        self.local.setup()
        self.assertEqual(self.local.state, "running", self.local.text)
        self.assertEqual(self.local.text, "Gemma 3 4B is running on the graphics card.")
        self.assertTrue(self.local.installed("gemma3-4b"))
        self.assertEqual(self.local.hardware().gpu.device, "Vulkan0")  # named by --list-devices
        run = self.runs()[0]
        self.assertEqual(run["args"][-4:], ["--device", "Vulkan0", "-ngl", "99"])
        self.assertGreaterEqual(run["nice"], min(os.nice(0) + 10, 19))  # CI may run us at another priority than 0
        translator = translate.Translator(self.config, self.local)
        self.assertEqual(translator.translate("го рошан", "en"), translate.Translation("go rosh", "ru", "local"))
        self.assertEqual(translator.connect("local").model, "gemma3-4b")
        process = self.local._process
        self.local.stop()
        self.assertIsNotNone(process.poll())
        self.config["google_fallback"] = False
        with self.assertRaisesRegex(translate.TranslationError, "not running"):
            translator.translate("го мид", "en")

    def test_choices_and_fallback_to_the_processor(self):
        self.local.setup()
        self.local.choose(device="cpu")
        self.local.start()
        self.assertEqual(self.runs()[-1]["args"][-4:], ["--device", "none", "-ngl", "0"])
        self.assertIn("on the processor", self.local.text)
        self.local.choose(device="auto")
        guards, drop = [], self.local._drop_guard
        with mock.patch.dict("os.environ", {"FAKE_LLAMA_FAIL": "1"}), \
                mock.patch.object(self.local, "_drop_guard", lambda: (guards.append(self.local._guard), drop())):
            self.local.start()
        # On a Mac: none left that would later end whatever program got the failed server's number
        self.assertTrue(all(g.returncode is not None for g in guards if g))
        self.assertEqual(any(guards), sys.platform == "darwin")
        self.assertEqual(self.local.state, "running")
        self.assertIn("graphics card did not work", self.local.text)

    def test_dota_takes_the_room(self):
        self.local.setup()
        dota = self.tmp / "dota"
        (dota / "cfg").mkdir(parents=True)
        (dota / "cfg/video.txt").write_text('"setting.defaultresheight" "2160"')
        self.config["dota_dir"] = str(dota)
        with mock.patch.object(local, SYSTEM_GPUS, lambda: [local.Gpu("NVIDIA GeForce RTX 3060", 8192)]):
            self.local.hardware(refresh=True)
            self.local.start()
        self.assertEqual(self.local.device, "cpu")

    def test_cancel_and_resume(self):
        self.local._cancel.set()
        with mock.patch.object(self.local._cancel, "clear"):
            self.local.setup()
        self.assertEqual(self.local.state, "idle")
        self.assertIn("continues where it left off", self.local.text)
        self.local.setup()
        self.assertEqual(self.local.state, "running")
        self.local.remove("gemma3-4b")
        self.assertFalse(self.local.installed("gemma3-4b"))
        self.assertIsNone(self.local._process)

    def test_core_runs_it_only_while_chosen(self):
        from dota_translator import core
        self.local.setup()
        self.local.stop()
        app = core.Core(self.config, lambda fn, *a: fn(*a), mock.Mock(), mock.Mock())
        app.local = self.local
        app.engine_changed()
        deadline = time.monotonic() + 10
        while self.local.state != "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.local.state, "running")
        self.config["engine"] = "google"
        app.engine_changed()
        while self.local.url and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.local.url, "")


if __name__ == "__main__":
    unittest.main()

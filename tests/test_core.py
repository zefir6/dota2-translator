import json
import stat
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from dota_translator import app, core, gsi, hud, kde, shortcuts, translate
from dota_translator.config import Config


def chat(text, time=10, player=3, channel=12):
    return {"event_type": "chat_message", "game_time": time, "player_id": player,
            "channel_type": channel, "message": text}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.config = Config(self.tmp / "config.json")


class Feed(Base):
    def test_each_event_once(self):
        reader = gsi.ChatReader()
        payload = {"map": {"matchid": "1"}, "events": [chat("го мид"), chat("gg", channel=11)]}
        self.assertEqual([(m.text, m.channel) for m in reader.read(payload)], [("го мид", "team"), ("gg", "all")])
        self.assertEqual(reader.read(payload), [])
        payload["events"].append(chat("го мид", time=20))  # said again later
        self.assertEqual(len(reader.read(payload)), 1)
        payload["map"]["matchid"] = "2"
        self.assertEqual(len(reader.read(payload)), 3)

    def test_odd_payloads(self):
        read = gsi.ChatReader().read
        self.assertEqual(read({}), [])
        self.assertEqual(read({"map": None, "events": None}), [])
        self.assertEqual(read({"events": ["x", {"event_type": "tip"}, chat(None), chat("")]}), [])
        self.assertEqual(read({"events": [chat("привет", player=None)]})[0].speaker[0], "Player")

    def test_server_requires_token(self):
        got, commands = [], []
        with mock.patch("socket.getfqdn", side_effect=AssertionError("a name lookup can take half a minute")):
            server = gsi.GSIServer(0, "secret", got.append, commands.append)
        self.addCleanup(server.stop)

        def post(body):
            request = urllib.request.Request(f"http://127.0.0.1:{server.port}/", json.dumps(body).encode())
            try:
                return urllib.request.urlopen(request, timeout=5).status
            except urllib.error.HTTPError as e:
                e.close()
                return e.code
        body = {"map": {"matchid": "1"}, "events": [chat("привет")]}
        self.assertEqual(post(body), 403)
        self.assertEqual(post({**body, "auth": {"token": "wrong"}}), 403)
        self.assertEqual(post([]), 403)
        self.assertEqual(got, [])
        self.assertEqual(post({**body, "auth": {"token": "secret"}}), 200)
        for _ in range(100):
            if got:
                break
            threading.Event().wait(0.01)
        self.assertEqual(got[0].text, "привет")
        self.assertIn("In a match", server.status())
        self.assertEqual(post({"command": "quit"}), 403)
        self.assertEqual(post({"command": "demo", "auth": {"token": "secret"}}), 200)
        self.assertEqual(commands, ["demo"])

    def test_find_and_install(self):
        library = self.tmp / "games"
        dota = library / "steamapps/common/dota 2 beta/game/dota"
        (dota / "cfg").mkdir(parents=True)
        steam = self.tmp / ".local/share/Steam/steamapps"
        steam.mkdir(parents=True)
        escaped = str(library).replace("\\", "\\\\")  # as Steam writes it
        (steam / "libraryfolders.vdf").write_text(f'"0" {{ "path"\t\t"{escaped}" }}')
        with mock.patch.object(gsi, "steam_roots", return_value=[steam.parent]):
            self.assertEqual(gsi.find_dota(), dota)
        self.assertEqual(gsi.find_dota(str(library / "steamapps/common/dota 2 beta")), dota)
        self.assertTrue(gsi.install(dota, 1, "t"))
        self.assertFalse(gsi.install(dota, 1, "t"))
        self.assertTrue(gsi.uninstall(dota))
        self.assertFalse(gsi.uninstall(dota))


class CoreFlow(Base):
    """Lines in and replies out, with stand-in windows."""

    def setUp(self):
        super().setUp()
        self.overlay = mock.Mock()
        self.overlay.line.side_effect = lambda row, *a, **k: 7 if row is None else row
        self.delivered = []
        self.config.update(known=["en", "pl"])
        self.core = core.Core(self.config, lambda fn, *a: fn(*a), self.overlay,
                              lambda text, channel: self.delivered.append((text, channel)) or "copied")
        self.core.pool = mock.Mock(submit=lambda fn, *a: fn(*a))

    def say(self, text, out, lang):
        with mock.patch.object(self.core.translator, "translate", return_value=translate.Translation(out, lang, "x")):
            self.core.incoming(gsi.ChatMessage(text, 0, "team"))

    def test_an_update_never_restarts_a_match(self):
        self.core.updater, restart = mock.Mock(ready="", text="ready"), mock.Mock()
        self.core.updater.busy.return_value = False
        with mock.patch.object(core, "can_install", return_value=True), \
                mock.patch.object(core.threading, "Thread", lambda target, daemon: mock.Mock(start=target)):
            for in_match in (True, False):
                restart.assert_not_called()
                self.core.server = mock.Mock(in_match=in_match)
                self.core.update(restart)
        restart.assert_called_once_with()

    def test_foreign_line_is_shown_then_replaced(self):
        self.say("го мид", "go mid", "ru")
        first, second = self.overlay.line.call_args_list
        self.assertTrue(first.kwargs["pending"])
        self.assertEqual(second.args[0], 7)
        self.assertEqual(second.args[3:], ("go mid", "Russian: го мид"))

    def test_note(self):
        self.assertEqual(self.core.note("x", "zh"), "Chinese: x")
        self.assertEqual(self.core.note("x", "??"), "x")
        self.config["show_original"] = False
        self.assertEqual(self.core.note("x", "ru"), "Russian")
        self.config["show_language"] = False
        self.assertEqual(self.core.note("x", "ru"), "")

    def test_known_languages_stay_out(self):
        self.say("gdzie idziesz", "where are you going", "pl")
        self.say("gg wp", "gg wp", "en")
        self.overlay.line.assert_not_called()

    def test_reply_follows_their_language_and_is_not_echoed(self):
        self.say("tem ward", "there is a ward", "pt")
        self.assertEqual(self.core.reply_language(), "pt")
        with mock.patch.object(self.core.translator, "translate",
                               return_value=translate.Translation("vamos\nmid", "en", "x")):
            self.core.reply("go mid", "all", "pt")
        self.assertEqual(self.delivered, [("vamos mid", "all")])
        self.overlay.reset_mock()
        self.say("vamos mid", "go mid", "pt")
        self.overlay.line.assert_not_called()

    def test_history_keeps_their_lines_and_ours(self):
        self.say("го мид", "go mid", "ru")
        self.say("gg wp", "gg wp", "en")  # not translated, so not kept
        with mock.patch.object(self.core.translator, "translate",
                               return_value=translate.Translation("иду", "en", "x")):
            self.core.reply("coming", "team", "ru")
        (_t1, speaker, channel, text, note), (_t2, ours, our_channel, sent, typed) = self.core.history
        self.assertEqual((channel, text, note), ("team", "go mid", "Russian: го мид"))
        self.assertIsNotNone(speaker)
        self.assertEqual((ours, our_channel, sent, typed), (None, "team", "иду", "coming"))

    def test_history_toggles(self):
        self.overlay.showing_history = False
        self.core.toggle_history()
        self.overlay.notice.assert_called_once_with("No translated messages yet.")
        for n in range(20):
            self.say(f"привет {n}", f"hi {n}", "ru")
        self.core.toggle_history()
        shown = self.overlay.history.call_args.args[0]
        self.assertEqual(len(shown), core.Core.HISTORY_SHOWN)
        self.assertEqual(shown[-1][3], "hi 19")
        self.overlay.showing_history = True
        self.core.toggle_history()
        self.overlay.hide_history.assert_called_once()

    def test_status_says_when_google_stands_in(self):
        self.core.server = mock.Mock(status=lambda: "listening")
        self.config["engine"] = "gemini"
        self.core.translator.fallback = "Gemini refused the API key."
        with mock.patch.object(self.core.translator, "translate",
                               return_value=translate.Translation("go mid", "ru", "google")):
            self.core.incoming(gsi.ChatMessage("го мид", 0, "team"))
        self.assertEqual(self.core.status(), "Google Translate is standing in. Gemini refused the API key.")
        self.core.translator.fallback = ""
        self.say("го топ", "go top", "ru")
        self.assertEqual(self.core.status(), "listening")

    def test_waits_for_dota_to_be_installed(self):
        self.core.DOTA_POLL = 0.01
        dota = self.tmp / "dota 2 beta/game/dota"
        found = threading.Event()
        self.core.call = lambda fn, *a: (fn(*a), fn == self.core._dota_found and found.set())
        server = mock.Mock(status=lambda: "listening")
        with mock.patch.object(gsi, "GSIServer", return_value=server), mock.patch.object(hud, "find_chat"), \
                mock.patch.object(gsi, "steam_roots", return_value=[]):
            self.config["dota_dir"] = str(dota)
            self.core.connect()
            self.assertEqual(self.core.status(), core.Core.NO_DOTA)
            (dota / "cfg").mkdir(parents=True)
            self.assertTrue(found.wait(5))
        self.core.close()
        self.assertEqual(self.core.status(), "listening")
        self.assertTrue((dota / "cfg/gamestate_integration" / gsi.CFG_NAME).exists())

    def test_dota_folder_chosen_by_hand(self):
        dota = self.tmp / "dota 2 beta/game/dota"
        (dota / "cfg").mkdir(parents=True)
        self.core.problem = core.Core.NO_DOTA
        with mock.patch.object(hud, "find_chat"):
            self.assertIsNone(self.core.set_dota_dir(str(self.tmp)))
            self.assertIn("not a Dota 2 folder", self.core.dota_text())
            self.assertEqual(self.core.set_dota_dir(str(self.tmp / "dota 2 beta")), dota)
        self.assertEqual((self.core.problem, self.core.dota), ("", dota))
        self.assertEqual(Config(self.config.path)["dota_dir"], str(self.tmp / "dota 2 beta"))
        self.assertTrue((dota / "cfg/gamestate_integration" / gsi.CFG_NAME).exists())
        self.assertEqual(self.core.dota_text(), f"Dota 2 is in {dota}")
        self.config["dota_dir"] = str(self.tmp / "elsewhere")
        self.assertIn(f"Still using {dota}", self.core.dota_text())


class ChatPosition(Base):
    STYLE = ("junk\x01DOTAChat{width:1px;}DOTAChat#HudChat{vertical-align: bottom;y: -200px;width: 700px;height: 460px;}"
             "DOTAChat#HudChat.Channeling{y: -320px;}"
             "DOTAChat#HudChat #ChatLinesContainer,DOTAChat#HudChat #X{border: 0px;height: 150px;}")

    def package(self, style):
        data = style.encode("latin-1")
        tree = (b"txt\0a\0b\0" + struct.pack("<IHHIIH", 0, 2, 0, 0, 0, 0xFFFF) + b"zz" + b"\0\0"
                + b"vcss_c\0panorama/styles\0chat\0" + struct.pack("<IHHIIH", 0, 0, 3, 4, len(data), 0xFFFF)
                + b"\0\0\0")
        (self.tmp / "pak01_dir.vpk").write_bytes(struct.pack("<III4I", 0x55AA1234, 2, len(tree), 0, 0, 0, 0) + tree)
        (self.tmp / "pak01_003.vpk").write_bytes(b"skip" + data)

    def test_read_from_the_game(self):
        self.package(self.STYLE)
        self.assertEqual(hud.find_chat(self.tmp), hud.ChatBox(700, 200, 150))

    def test_unreadable_files_fall_back(self):
        self.assertEqual(hud.find_chat(None), hud.ChatBox())
        for style in ("nothing here", self.STYLE.replace("700px", "9000px")):
            self.package(style)
            with self.assertLogs("dota_translator.hud", "WARNING"):
                self.assertEqual(hud.find_chat(self.tmp), hud.ChatBox())

    def test_time_on_screen(self):
        self.assertEqual(hud.find_fade(None, []), 7)
        (self.tmp / "cfg").mkdir()
        saved = self.tmp / "userdata/1/570/remote/user_convars.vcfg"
        launch = self.tmp / "userdata/1/config/localconfig.vdf"
        for path in (saved, launch):
            path.parent.mkdir(parents=True)

        def fade():
            return hud.find_fade(self.tmp, [self.tmp])
        self.assertEqual(fade(), 7)
        saved.write_text('"convars"\n{\n\t"dota_hud_chat_fade_time"\t\t"9.000000"\n}')
        self.assertEqual(fade(), 9)
        (self.tmp / "cfg/autoexec.cfg").write_text("// dota_hud_chat_fade_time 30\ndota_hud_chat_fade_time 12\n")
        self.assertEqual(fade(), 12)
        launch.write_text('"LaunchOptions" "-novid +dota_hud_chat_fade_time 20"')
        self.assertEqual(fade(), 20)
        self.assertEqual(hud.seconds_on_screen(self.config, hud.ChatBox(fade=20)), 36)
        self.assertEqual(hud.seconds_on_screen(self.config, hud.ChatBox(fade=7)), 12.6)
        self.assertEqual(hud.seconds_on_screen(self.config, hud.ChatBox(fade=200)), 300)
        self.config["auto_duration"] = False
        self.assertEqual(hud.seconds_on_screen(self.config, hud.ChatBox(fade=20)), 14)

    def test_typed_values_are_kept_in_range(self):
        self.assertEqual(hud.clamp("x", 27.34), 27.3)
        self.assertEqual(hud.clamp("font_size", 500), 48)
        self.assertIsInstance(hud.clamp("duration", 12.0), int)
        self.assertEqual(hud.clamp("duration", -4), 2)

    def test_scales_with_the_screen(self):
        box = hud.ChatBox()
        self.assertEqual(hud.overlay_place(self.config, box, 1920, 1080), (560, 419, 800))
        self.assertEqual(hud.overlay_place(self.config, box, 3840, 2160), (1120, 838, 1600))
        self.assertEqual(hud.overlay_place(self.config, box, 3440, 1440)[0], 1187)  # ultrawide: still centred
        self.assertEqual(hud.reply_place(self.config, box, 1920, 1080), (560, 220))
        self.config["auto_position"] = False
        self.assertEqual(hud.overlay_place(self.config, box, 1000, 1000), (270, 360, 450))


class Text(Base):
    def test_skips_universal_lines(self):
        for line in ("gg wp", "?", "123", "GG", "ss mid"):
            self.assertFalse(translate.needs_translation(line), line)
        for line in ("го мид", "tem ward", "他有BKB"):
            self.assertTrue(translate.needs_translation(line), line)

    def test_scripts(self):
        for line, lang in (("иди мид", "ru"), ("зачекай її", "uk"), ("别进去", "zh"), ("hola", None)):
            self.assertEqual(translate.script_language(line), lang)

    def test_glossary_round_trip(self):
        glossary = translate.Glossary()
        text, terms = glossary.protect("го на мид", "ru")
        self.assertNotIn("мид", text)
        self.assertTrue(terms)
        self.assertNotIn("{", glossary.restore(text, terms))
        self.assertIsNone(glossary.restore("mark lost", terms))

    def test_parse_reply(self):
        self.assertEqual(translate.parse_reply('<think>{"text": "no"}</think>```json\n{"lang":"ru","text":"go"}\n```'),
                         ("go", "ru"))
        for bad in ("", "sure!", '{"lang":"ru"}', '{"text": ""}'):
            with self.assertRaises(translate.TranslationError):
                translate.parse_reply(bad)


class Suggestions(unittest.TestCase):
    def test_short_menu(self):
        suggest = translate.suggest_models
        ids = ["big-model", "gpt-6-luna", "x-mini", "minimax-m4", "gpt-image-mini", "a-flash:batch"]
        self.assertEqual(suggest("openai", ids), ["gpt-6-luna", "x-mini"])
        self.assertEqual(suggest("custom", ids), ["gpt-6-luna", "x-mini", "big-model", "minimax-m4"])
        self.assertEqual(suggest("groq", ["big"]), ["big"])
        self.assertEqual(suggest("custom", ["qwen3:8b", "gemma3:4b", "nomic-embed-text"]), ["gemma3:4b", "qwen3:8b"])
        self.assertEqual(len(suggest("groq", [f"m{i}-mini" for i in range(50)])), 10)
        catalogue = ["openai/gpt-6-luna"] + [f"m{i}-mini" for i in range(200)]
        self.assertEqual(suggest("openrouter", catalogue), ["openai/gpt-6-luna"])

    def test_the_rest_on_request(self):
        menu = ["openai/gpt-6-luna"]
        more = translate.more_models(menu, ["openai/gpt-6-luna", "Zeta", "alpha", "x/gpt-image-mini"])
        self.assertEqual(more, ["alpha", "Zeta"])
        found = translate.Connected("m", "", menu, None, 0, more=more)
        self.assertEqual(found.offered, [*menu, translate.MORE_MODELS])
        self.assertEqual(translate.Connected("m", "", menu, None, 0).offered, menu)


class Keys(unittest.TestCase):
    def test_pasted_keys_are_cleaned(self):
        for pasted in ("sk-abc", "  sk-abc\n", '"sk-abc"', "Bearer sk-abc", "Authorization: Bearer sk-abc",
                       "OPENAI_API_KEY=sk-abc", "export OPENAI_API_KEY='sk-abc'", "sk-a\nbc"):
            self.assertEqual(translate.clean_key(pasted.removeprefix("export ")), "sk-abc", pasted)
        self.assertEqual(translate.clean_key("AIzaSyX-1_2"), "AIzaSyX-1_2")

    def test_key_for_another_engine(self):
        self.assertEqual(translate.key_engine("sk-ant-api03-x"), "anthropic")
        self.assertEqual(translate.key_engine("sk-or-v1-x"), "openrouter")
        self.assertEqual(translate.key_engine("AIzaSy"), "gemini")
        self.assertIsNone(translate.key_engine("sk-0123"))  # DeepSeek and old OpenAI keys look alike
        self.assertIn("a key for Anthropic Claude", translate.wrong_key("openai", "sk-ant-api03-x"))
        self.assertEqual(translate.wrong_key("anthropic", "sk-ant-api03-x"), "")
        self.assertEqual(translate.wrong_key("deepseek", "sk-0123"), "")


class Engines(Base):
    """Against a real HTTP server standing in for the API."""

    def setUp(self):
        super().setUp()
        self.calls, self.reject_extras, self.mandatory_reasoning, self.code = [], False, False, 200
        self.listed = [{"id": "models/b"}, {"id": "a"}]
        test = self

        class Api(BaseHTTPRequestHandler):
            def do_GET(self):
                test.calls.append((self.path, self.headers, None))
                if test.code != 200:
                    return self.answer(test.code, {"error": {"message": "API key not valid"}})
                self.answer(200, {"data": test.listed})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.calls.append((self.path, self.headers, body))
                if test.code != 200:
                    return self.answer(test.code, {"error": {"message": "API key not valid"}})
                if test.mandatory_reasoning and body.get("reasoning") == {"effort": "none"}:
                    return self.answer(400, {"error": {"message": "reasoning is mandatory"}})
                if test.reject_extras and "response_format" in body:
                    return self.answer(400, {"error": {"message": "unknown field"}})
                text = '{"lang": "ru", "text": "lets rosh"}'
                if self.path.endswith("/messages"):
                    return self.answer(200, {"content": [{"type": "text", "text": text}]})
                self.answer(200, {"choices": [{"message": {"content": text}}]})

            def answer(self, code, data):
                data = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = gsi._Server(("127.0.0.1", 0), Api)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1/"

    def use(self, engine):
        self.config["engine"] = engine
        self.config.engine(engine).update(key="k", model="m", base_url=self.url)
        return translate.Translator(self.config)

    def test_openai_compatible(self):
        translator = self.use("custom")
        self.assertEqual(translator.translate("го рошан", "en"), translate.Translation("lets rosh", "ru", "custom"))
        translator.translate("го рошан", "en")
        self.assertEqual(len(self.calls), 1)  # cached
        path, headers, _body = self.calls[0]
        self.assertEqual((path, headers["Authorization"]), ("/v1/chat/completions", "Bearer k"))
        self.assertEqual(translator.models("custom"), ["a", "b"])

    def test_optional_parameters_dropped_once(self):
        self.reject_extras = True
        translator = self.use("openai")
        translator.translate("раз", "en")
        translator.translate("два", "en")
        self.assertEqual(len(self.calls), 3)

    def test_openrouter_keeps_thinking_short(self):
        self.mandatory_reasoning = True
        translator = self.use("openrouter")
        translator.translate("раз", "en")
        translator.translate("два", "en")
        self.assertEqual([c[2]["reasoning"]["effort"] for c in self.calls], ["none", "low", "low"])

    def test_privatemode_glm_does_not_think(self):
        translator = self.use("privatemode")
        self.config.engine("privatemode")["model"] = "glm-flash-latest"
        translator.translate("раз", "en")
        self.assertEqual(self.calls[0][2]["reasoning_effort"], "none")

    def test_anthropic(self):
        self.assertEqual(self.use("anthropic").translate("го рошан", "en").text, "lets rosh")
        path, headers, _body = self.calls[0]
        self.assertEqual((path, headers["x-api-key"]), ("/v1/messages", "k"))

    def test_fallback_is_optional_and_not_cached(self):
        self.code = 401
        translator = self.use("openai")
        with mock.patch.object(translate, "_google", return_value=("g", "ru")) as google:
            with self.assertLogs("dota_translator.translate", "WARNING"):
                self.assertEqual(translator.translate("привет", "en").engine, "google")
            self.assertIn("OpenAI refused the API key", translator.fallback)
            self.config["google_fallback"] = False
            with self.assertRaisesRegex(translate.TranslationError, "refused the API key.*401: API key not valid"):
                translator.translate("привет", "en")
            self.assertEqual(google.call_count, 1)

    def test_google_refusal_moves_to_mymemory(self):
        refused = translate.TranslationError("HTTP 429")
        with mock.patch.object(translate, "_google", side_effect=refused) as google, \
                mock.patch.object(translate, "_mymemory", return_value=("hi", "ru")):
            translator = translate.Translator(self.config)
            with self.assertLogs("dota_translator.translate", "WARNING"):
                self.assertEqual(translator.translate("привет", "en").text, "hi")
            translator.translate("привет всем", "en")
            self.assertEqual(google.call_count, 1)  # left alone for a while

    def test_missing_key(self):
        self.config["google_fallback"] = False
        self.config["engine"] = "groq"
        with self.assertRaisesRegex(translate.TranslationError, "No API key for Groq yet"):
            translate.Translator(self.config).translate("привет", "en")

    def test_model_chosen_when_none_is_set(self):
        translator = self.use("groq")
        self.config.engine("groq")["model"] = ""
        translator.translate("раз", "en")
        translator.translate("два", "en")
        self.assertEqual([(c[0], c[2] and c[2]["model"]) for c in self.calls],
                         [("/v1/models", None), ("/v1/chat/completions", "a"), ("/v1/chat/completions", "a")])

    def test_errors_say_what_to_do(self):
        translator = self.use("openai")
        self.config["google_fallback"] = False
        for code, words in ((429, "too many requests"), (400, "refused the API key"),
                            (404, 'does not know the model "m"'),
                            (503, "having problems")):
            self.code = code
            with self.assertRaisesRegex(translate.TranslationError, words):
                translator.translate(f"привет {code}", "en")
        self.config.engine("custom").update(base_url="http://127.0.0.1:9/v1")  # nothing listens there
        self.config["engine"] = "custom"
        with self.assertRaisesRegex(translate.TranslationError, "Nothing answers at http://127.0.0.1:9/v1"):
            translator.translate("привет", "en")

    def test_connect_picks_a_model_and_stores_nothing(self):
        translator = self.use("groq")
        self.config.engine("groq")["model"] = ""
        found = translator.connect("groq")
        self.assertEqual((found.model, found.menu, found.translation.text), ("a", ["a", "b"], "lets rosh"))
        self.assertEqual(self.config.engine("groq")["model"], "")
        self.listed = [{"id": "x"}]
        self.config.engine("groq")["model"] = "m"
        self.assertIn('"m" is not in the server\'s list', translator.connect("groq").describe())

    def test_connect_rejects_another_engines_key(self):
        translator = self.use("openai")
        self.config.engine("openai")["key"] = "sk-ant-api03-x"
        with self.assertRaisesRegex(translate.TranslationError, "Choose Anthropic Claude"):
            translator.connect("openai")
        self.assertEqual(self.calls, [])

    def test_connect_finds_a_local_server(self):
        translator = self.use("custom")
        self.config.engine("custom").update(base_url="", model="")
        with mock.patch.object(translate, "ENGINES", {**translate.ENGINES, "custom": translate.Engine(
                "Custom", "http://127.0.0.1:9/v1", needs_key=False)}), \
                mock.patch.object(translate, "LOCAL_SERVERS", (("Nothing", "http://127.0.0.1:9/v1"),
                                                               ("Ollama", self.url.rstrip("/")))):
            found = translator.connect("custom")
            self.assertEqual((found.base_url, found.model), (self.url.rstrip("/"), "a"))
            self.listed = []
            with self.assertRaisesRegex(translate.TranslationError, "lists no models"):
                translator.connect("custom")
            with mock.patch.object(translate, "LOCAL_SERVERS", ()):
                with self.assertRaisesRegex(translate.TranslationError, "No local server found.*ollama pull"):
                    translator.connect("custom")
        self.assertIn("ollama pull gemma3:4b", translate.no_models_help("http://localhost:11434/v1"))


class Settings(Base):
    def test_saved_privately(self):
        self.config.engine("groq")["key"] = "k"
        self.config.save()
        if sys.platform != "win32":  # there %APPDATA% itself is private to the user
            self.assertEqual(stat.S_IMODE(self.config.path.stat().st_mode), 0o600)
        again = Config(self.config.path)
        self.assertEqual(again, self.config)


class KdeShortcuts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "applications").mkdir()

    def bindings(self, text):
        (self.dir / "kglobalshortcutsrc").write_text(text, encoding="utf-8")
        return kde.bindings(app.APP_ID, self.dir, self.dir)

    def test_menu_entry_actions(self):
        self.assertEqual(self.bindings(
            "[kwin]\nOverview=Meta+W,Meta+W,Toggle Overview\n\n"
            f"[services][{app.APP_ID}.desktop]\nreply=Ctrl+Return\\tMeta+R\nreply-all=none\nhistory=Ctrl+Shift+H\n"
            "\n[services][org.kde.konsole.desktop]\nreply=Ctrl+K\n"),
            {"reply": ["Ctrl+Return", "Meta+R"], "history": ["Ctrl+Shift+H"]})

    def test_defaults_until_changed_or_cleared(self):
        (self.dir / f"applications/{app.APP_ID}.desktop").write_text(app.menu_entry(), encoding="utf-8")
        self.assertEqual(self.bindings(""), {a: [k] for a, k in kde.DEFAULTS.items()})
        self.assertEqual(self.bindings(f"[services][{app.APP_ID}.desktop]\nreply=F8\n"),
                         {"reply": ["F8"], "history": ["Ctrl+Shift+H"]})
        self.assertEqual(self.bindings(f"[services][{app.APP_ID}.desktop]\nhistory=F9\n"), {"history": ["F9"]})
        self.assertEqual(self.bindings(f"[services][{app.APP_ID}.desktop]\nhistory=none\n"), {})

    def test_custom_commands(self):
        for name, command in (("a", '"/opt/my apps/dota-translator" reply --all'), ("b", "/usr/bin/other history")):
            (self.dir / f"applications/net.local.{name}.desktop").write_text(
                f"[Desktop Entry]\nName={name}\nExec={command}\n", encoding="utf-8")
        self.assertEqual(self.bindings("[services][net.local.a.desktop]\n_launch=F9\n"
                                       "[services][net.local.b.desktop]\n_launch=F10\n"
                                       "[services][net.local.gone.desktop]\n_launch=F11\n"), {"reply_all": ["F9"]})

    def test_no_file(self):
        self.assertEqual(kde.bindings(app.APP_ID, self.dir, self.dir), {})

    def test_update_adds_new_menu_actions(self):
        path = self.dir / "entry.desktop"
        with mock.patch.object(app, "desktop_file", return_value=path), mock.patch.object(app, "reload_menu"):
            app.refresh_menu_entry()
            self.assertFalse(path.exists())
            path.write_text("[Desktop Entry]\nExec=/another/copy\n")
            app.refresh_menu_entry()
            self.assertIn("/another/copy", path.read_text())
            path.write_text(f"[Desktop Entry]\nExec={app.launch_command()}\n")
            app.refresh_menu_entry()
            self.assertEqual(path.read_text(encoding="utf-8"), app.menu_entry())


class Shortcuts(Base):
    def test_parse(self):
        self.assertEqual(shortcuts.parse("Ctrl+Shift+H"), (0x4006, 0x48))
        self.assertEqual(shortcuts.parse("ctrl+return"), (0x4002, 0x0D))
        self.assertEqual(shortcuts.parse("F5"), (0x4000, 0x74))
        self.assertEqual(shortcuts.normalize("shift + ctrl + pgdn"), "Ctrl+Shift+PgDn")
        for bad in ("H", "Shift+", "Ctrl+Foo", "Ctrl+Ctrl+A", "Hyper+A", "", "Ctrl++"):
            self.assertIsNone(shortcuts.parse(bad), bad)

    def test_defaults_fill_in_old_settings(self):
        self.assertEqual(self.config["shortcuts"], shortcuts.DEFAULTS)
        self.config["shortcuts"] = {"history": "alt+h", "reply": "nonsense"}
        self.config.save()
        stored = Config(self.config.path)["shortcuts"]
        self.assertEqual(stored, {**shortcuts.DEFAULTS, "history": "Alt+H"})


if __name__ == "__main__":
    unittest.main()

"""翻译程序的测试,不花任何额度:翻译请求全部发给本机的假模型。

    .venv\\Scripts\\python.exe tests\\test_translate.py          全部,约 1 分钟
    .venv\\Scripts\\python.exe tests\\test_translate.py Units    只测小函数,几秒
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pymupdf

import mathfuse
import refs
import translate

PUBLIC = (ROOT / "languages.json").exists()  # 公开版可以选语言
REFS = ["[1] A. Author and B. Writer, \"A low-noise oscillator,\" IEEE J.",
        "      Solid-State Circuits, vol. 44, no. 12, pp. 3253-3263, 2009.",
        "[2] C. Person, \"Phase noise in rings,\" IEEE Trans. Circuits, 2011.",
        "[3] D. Someone, \"Jitter of a digital loop,\" in Proc. ISSCC, 2015.",
        "[4] E. Nobody, \"A wideband synthesizer,\" IEEE Trans. Circuits, 2018."]


def paper(path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "A Test Paper on Oscillators", fontsize=18, fontname="tibo")
    body = ("This paper presents a voltage controlled oscillator (VCO) used in a phase locked loop (PLL). "
            "The measured phase noise is low and the power consumption is small. ") * 4
    page.insert_textbox((72, 120, 520, 330), body, fontsize=11, fontname="tiro")
    page = doc.new_page()
    page.insert_textbox((72, 72, 520, 200), body, fontsize=11, fontname="tiro")
    page.insert_text((72, 230), "REFERENCES", fontsize=11, fontname="tibo")
    for i, line in enumerate(REFS):
        x = 72 + (16 if line.startswith(" ") else 0)
        page.insert_text((x, 250 + 12 * i), line.strip(), fontsize=9, fontname="tiro")
    doc.save(path)
    return path


class FakeModel:
    """OpenAI 兼容的假模型。mode: ok 正常 / reject 全部拒绝 / slow_refs 参考文献一直不回"""

    def __init__(self, mode="ok"):
        self.requests, outer = [], self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                text = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"][-1]["content"]
                outer.requests.append(text)
                is_refs = "bibliography entry" in text
                if mode == "slow_refs" and is_refs:
                    time.sleep(40)
                status, body = 200, {"id": "x", "object": "chat.completion", "created": 1, "model": "fake", "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": outer.answer(text, is_refs)}}]}
                if mode == "reject" or (mode == "slow_refs" and not is_refs):
                    status, body = 401, {"error": {"message": "bad key"}}
                data = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # 翻译程序已经退出

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    @staticmethod
    def answer(text, is_refs):
        if is_refs:
            entries = json.loads(text[text.index("{\n"):])
            return json.dumps({k: "译文条目 " + v for k, v in entries.items()}, ensure_ascii=False)
        items = re.findall(r'"id":\s*(\d+)', text)
        if items:
            return json.dumps([{"id": int(i), "output": "这是一段用来测试的中文译文。"} for i in dict.fromkeys(items)], ensure_ascii=False)
        return "这是一段用来测试的中文译文。"


class EndToEnd(unittest.TestCase):
    """在临时文件夹里跑一份完整的翻译程序,不用也不改真正的 config.json"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="zt_test_"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name in ("translate.py", "refs.py", "mathfuse.py", "languages.json"):
            if (ROOT / name).exists():
                shutil.copy(ROOT / name, self.dir)
        self.pdf = paper(self.dir / "paper one.pdf")
        self.model = uuid.uuid4().hex  # 每次用新的名字,不会读到以前的缓存

    def translate(self, fake, *args, **cfg):
        self.addCleanup(fake.server.shutdown)
        (self.dir / "config.json").write_text(json.dumps({
            "engine": "openai", "openai_base_url": fake.url, "openai_api_key": "test", "openai_model": self.model, **cfg}))
        started = time.time()
        r = subprocess.run([sys.executable, "-u", str(self.dir / "translate.py"), str(self.pdf), "-o", str(self.dir / "out"), *args],
                           capture_output=True, timeout=240, env={**os.environ, "PYTHONUTF8": "1"})
        events = [json.loads(line) for line in r.stdout.splitlines()]  # 混进别的文字就会在这里报错
        return r.returncode, events, time.time() - started

    def test_full(self):
        fake = FakeModel()
        code, events, _ = self.translate(fake)
        self.assertEqual((code, events[-1]["type"]), (0, "done"), events[-1])
        percents = [e["percent"] for e in events if e["type"] == "progress"]
        self.assertEqual(percents, sorted(percents))
        out = Path(events[-1]["path"])
        self.assertEqual(out.name, "paper one_zh-CN_dual.pdf")
        with pymupdf.open(out) as doc, pymupdf.open(self.pdf) as original:
            self.assertEqual(len(doc), len(original))
            self.assertAlmostEqual(doc[0].rect.width, 2 * original[0].rect.width, delta=2)
            half = original[0].rect.width
            text = lambda n, x0, x1: re.sub(r"\s+", "", unicodedata.normalize(
                "NFKC", doc[n].get_text(clip=pymupdf.Rect(x0, 0, x1, 2000))))
            self.assertIn("ThispaperpresentsaVoltage".lower(), text(0, 0, half).lower())
            self.assertIn("中文译文", text(0, half, 2 * half))
            for n in range(1, 5):  # 参考文献:左边原文、右边译文,一条不少
                self.assertIn(f"[{n}]", text(1, 0, half))
                self.assertIn(f"[{n}]译文条目", text(1, half, 2 * half))
        self.assertTrue(any("VCO = voltage controlled oscillator" in r for r in fake.requests))

    def test_reject(self):
        """接口全部拒绝:要报失败,不能交出一份没翻译的 PDF"""
        code, events, _ = self.translate(FakeModel("reject"))
        self.assertEqual((code, events[-1]["type"]), (1, "error"), events[-1])

    @unittest.skipUnless(PUBLIC, "只有公开版能选语言")
    def test_language(self):
        code, events, _ = self.translate(FakeModel(), "--lang", "de")
        self.assertEqual(events[-1]["type"], "done", events[-1])
        self.assertTrue(events[-1]["path"].endswith("paper one_de_dual.pdf"))

    def test_missing_file(self):
        self.pdf = self.dir / "没有.pdf"
        code, events, _ = self.translate(FakeModel())
        self.assertEqual((code, events[-1]["type"]), (1, "error"))
        self.assertIn("文件不存在", events[-1]["message"])


class Exit(unittest.TestCase):
    def test_failure_is_reported_at_once(self):
        """正文失败时参考文献线程还在等:要马上退出,不能让插件一直显示“翻译中”"""
        code = ("import asyncio, sys, time, pathlib; sys.path.insert(0, sys.argv.pop(1)); import translate as t\n"
                "t.HERE = pathlib.Path(sys.argv[2])\n"
                "async def run(*a, **k):\n"
                "    asyncio.create_task(asyncio.to_thread(time.sleep, 15)); await asyncio.sleep(0.2)\n"
                "    raise t.TranslateError('坏了')\n"
                "t.run = run; sys.argv = ['x', sys.argv[1]]; t.main()")
        with tempfile.TemporaryDirectory() as d:
            started = time.time()
            r = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT), __file__, d], capture_output=True, timeout=60)
            took = time.time() - started
        self.assertEqual((r.returncode, json.loads(r.stdout)["message"]), (1, "坏了"), r.stderr)
        self.assertLess(took, 8)


class Units(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="zt_test_"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def engine(self, once):
        class Fake(translate.Engine):
            name = "fake"
            command = lambda self: ["x"]
        e = Fake({"concurrency": 2, "fake_model": "m", "fake_effort": "low"}, self.dir)
        self.addCleanup(translate.OPEN.remove, e)
        e.once = once
        return e

    def test_engine_counts_every_failure(self):
        def missing(prompt):
            raise FileNotFoundError("claude.exe")
        e = self.engine(missing)
        real, translate.time.sleep = translate.time.sleep, lambda s: None
        try:
            self.assertRaises(translate.TranslateError, e.ask, "x")
        finally:
            translate.time.sleep = real
        self.assertEqual((e.ok, e.failed, e.last_error), (0, 1, "claude.exe"))

    def test_engine_stops(self):
        e = self.engine(lambda prompt: "好")
        self.assertEqual((e.ask("x"), e.ok), ("好", 1))
        e.stopped = True
        self.assertRaises(translate.TranslateError, e.ask, "x")

    def test_read(self):
        read = lambda cls, events: cls.read(object.__new__(cls), events)
        self.assertEqual(read(translate.Claude, [{"result": " 好 "}]), ("好", None))
        self.assertIn("auth login", read(translate.Claude, [{"is_error": True, "result": "Please login"}])[1])
        self.assertEqual(read(translate.Codex, [{"type": "item.completed", "item": {"type": "agent_message", "text": "好"}}]), ("好", None))
        self.assertEqual(read(translate.Codex, [{"type": "turn.failed", "error": {"message": "额度"}}]), (None, "额度"))

    def test_abbreviations(self):
        found = translate.abbreviations(paper(self.dir / "p.pdf"))
        self.assertEqual(found, {"VCO": "voltage controlled oscillator", "PLL": "phase locked loop"})

    def test_refs_find(self):
        with pymupdf.open(paper(self.dir / "p.pdf")) as doc:
            entries = refs.find(doc)
        self.assertEqual([e.number for e in entries], [1, 2, 3, 4])
        self.assertEqual(len(entries[0].lines), 2)
        self.assertIn("IEEE J. Solid-State Circuits", entries[0].text)

    def test_refs_erase_keeps_body(self):
        path = paper(self.dir / "p.pdf")
        with pymupdf.open(path) as doc:
            entries = refs.find(doc)
        refs.erase(path, entries)
        with pymupdf.open(path) as doc:
            text = doc[1].get_text()
        self.assertNotIn("ISSCC", text)
        self.assertIn("phase noise is low", text)

    def test_selected(self):
        self.assertEqual(refs.selected(None, 3), {0, 1, 2})
        self.assertEqual(refs.selected("1-2, 5", 9), {0, 1, 4})
        self.assertEqual(refs.selected("3-", 5), {2, 3, 4})

    def test_mathfuse_leaves_plain_text(self):
        path = paper(self.dir / "p.pdf")
        n = mathfuse.fuse(str(path), str(self.dir / "q.pdf"))
        with pymupdf.open(self.dir / "q.pdf" if n else path) as a, pymupdf.open(path) as b:
            self.assertEqual([p.get_pixmap().samples for p in a], [p.get_pixmap().samples for p in b])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)

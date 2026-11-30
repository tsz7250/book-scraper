"""不連網、不載入模型的流程與生命週期回歸測試。"""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace

import requests
from gradio import route_utils

from webapp import app, pipeline
import cli_interface
from scrape_to_markdown import scrape_to_markdown
from cli_interface import (
    detect_multi_book_volumes, detect_single_book_chapters, detect_volume_chapters,
)


def jobs():
    return [{
        "book": {"book_id": 1, "book_name": "書甲", "kind": "multi",
                 "volumes": [{"vol": 1, "label": "冊 1", "range": (1, 2),
                              "chapters": [(n, f"https://ezoe.work/books/1/1-1-{n}.html")
                                           for n in (1, 2)]}]},
        "volumes": [{"vol": 1, "label": "冊 1", "start": 1, "end": 2}],
    }]


class RequestTests(unittest.TestCase):
    def test_session_rejects_foreign_url_before_send(self):
        with pipeline._web_session() as session, patch.object(
            requests.Session, "send"
        ) as send:
            with self.assertRaises(pipeline.ProbeError):
                session.get("https://evil.test/books/1/1-1.html")
            send.assert_not_called()

    def test_session_rejects_redirect_and_http_error(self):
        for status in (302, 404):
            response = requests.Response()
            response.status_code = status
            response.url = "https://ezoe.work/books/1/1.html"
            response.raw = Mock()
            with self.subTest(status=status), pipeline._web_session() as session:
                with patch.object(requests.Session, "send", return_value=response) as send:
                    with self.assertRaises(requests.HTTPError):
                        session.get(response.url)
                    self.assertFalse(send.call_args.kwargs["allow_redirects"])

    def test_foreign_chapter_link_is_not_accepted(self):
        response = Mock(status_code=200, text='<a class="brandtitle">書甲</a>')
        with patch.object(pipeline, "_web_session") as factory:
            factory.return_value.__enter__.return_value.get.return_value = response
            with patch.object(pipeline, "detect_single_book_chapters",
                              return_value=(1, 1, ["https://evil.test/books/1/1-1.html"])):
                with self.assertRaises(pipeline.ProbeError):
                    pipeline.probe_book("https://ezoe.work/books/1/1-1.html")

    @staticmethod
    def _page(brand, links):
        return (f'<a class="brandtitle">{brand}</a>'
                + "".join(f'<a href="{u}">x</a>' for u in links))

    def test_two_level_url_of_multi_volume_book_probes_all_volumes(self):
        # 二級網址（B-V.html）頁內含三級連結 → 分冊頁，應探測整本多冊書
        pages = {
            "https://ezoe.work/books/1/1.html": self._page("書甲", ["/books/1/1-1.html", "/books/1/1-2.html"]),
            "https://ezoe.work/books/1/1-1.html": self._page("書甲", ["/books/1/1-1-1.html", "/books/1/1-1-2.html"]),
            "https://ezoe.work/books/1/1-2.html": self._page("書甲", ["/books/1/1-2-1.html"]),
        }
        with patch.object(pipeline, "_web_session") as factory:
            factory.return_value.__enter__.return_value.get.side_effect = \
                lambda u, **kw: Mock(status_code=200, text=pages[u])
            book = pipeline.probe_book("https://ezoe.work/books/1/1-1.html")
        self.assertEqual(book["kind"], "multi")
        self.assertEqual([(v["vol"], v["range"]) for v in book["volumes"]],
                         [(1, (1, 2)), (2, (1, 1))])

    def test_two_level_url_of_single_book_stays_single(self):
        # 章節頁僅含二級導覽連結，不應誤判為分冊頁
        pages = {
            "https://ezoe.work/books/2/2.html": self._page("書乙", ["/books/2/2-1.html", "/books/2/2-2.html"]),
            "https://ezoe.work/books/2/2-1.html": self._page("書乙", ["/books/2/2-2.html"]),
        }
        with patch.object(pipeline, "_web_session") as factory:
            factory.return_value.__enter__.return_value.get.side_effect = \
                lambda u, **kw: Mock(status_code=200, text=pages[u])
            book = pipeline.probe_book("https://ezoe.work/books/2/2-1.html")
        self.assertEqual(book["kind"], "single")
        self.assertEqual([c for c, _ in book["volumes"][0]["chapters"]], [1, 2])

    def test_multi_intent_with_no_volumes_fails_probe(self):
        # 分冊頁嗅探為真但首頁解析不到冊：不得回退單冊（冊連結會被誤當章節）
        pages = {
            "https://ezoe.work/books/1/1.html": self._page("書甲", []),
            "https://ezoe.work/books/1/1-1.html": self._page("書甲", ["/books/1/1-1-1.html"]),
        }
        with patch.object(pipeline, "_web_session") as factory:
            factory.return_value.__enter__.return_value.get.side_effect = \
                lambda u, **kw: Mock(status_code=200, text=pages[u])
            with self.assertRaises(pipeline.ProbeError):
                pipeline.probe_book("https://ezoe.work/books/1/1-1.html")

    def test_scraper_does_not_write_error_page(self):
        response = requests.Response()
        response.status_code = 404
        response.url = "https://ezoe.work/books/1/1-1.html"
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "bad.md"
            with self.assertRaises(requests.HTTPError):
                scrape_to_markdown(response.url, str(path),
                                   session=Mock(get=Mock(return_value=response)))
            self.assertFalse(path.exists())

    def test_detect_functions_use_injected_session_and_keep_cli_default(self):
        html = '<a href="/books/1/1-1.html">冊一</a><a href="/books/1/1-1-1.html">章一</a>'
        response = Mock(status_code=200, text=html)
        cases = [
            (detect_single_book_chapters, ("https://ezoe.work/books/1/1.html", 1)),
            (detect_multi_book_volumes, ("https://ezoe.work/books/1/1.html", 1)),
            (detect_volume_chapters, ("https://ezoe.work/books/1/1-1.html", 1, 1)),
        ]
        for detect, args in cases:
            with self.subTest(detect=detect.__name__):
                client = Mock(get=Mock(return_value=response))
                self.assertIsNotNone(detect(*args, session=client))
                client.get.assert_called_once()
                with patch("cli_interface.requests.get", return_value=response) as get:
                    self.assertIsNotNone(detect(*args))
                    get.assert_called_once()

    def test_web_output_rejects_path_in_source_title(self):
        response = Mock(text='<a class="brandtitle">../書甲</a><div class="main">正文</div>')
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                scrape_to_markdown("https://ezoe.work/books/1/1-1.html",
                                   session=Mock(get=Mock(return_value=response)), output_dir=root)
            self.assertEqual(list(Path(root).iterdir()), [])


class CliRoutingTests(unittest.TestCase):
    """process_single_book 二級網址路由（全自動路徑，無互動提示）。"""

    CONFIG = {"automation_mode": "2", "default_crawl_multi_volume": "n"}

    @staticmethod
    def _page(brand, links):
        return (f'<a class="brandtitle">{brand}</a>'
                + "".join(f'<a href="{u}">x</a>' for u in links))

    def test_two_level_volume_url_routes_to_multi(self):
        # 二級分冊網址（4063-1.html）→ 多冊結構，僅爬當前冊的篇章
        pages = {
            "https://ezoe.work/books/4/4063-1.html": self._page(
                "新約總論", [f"/books/4/4063-1-{n}.html" for n in (1, 2, 3)]),
        }
        with patch.object(cli_interface.requests, "get",
                          side_effect=lambda u, **kw: Mock(status_code=200, text=pages[u])):
            urls, triggered = cli_interface.process_single_book(
                "https://ezoe.work/books/4/4063-1.html", dict(self.CONFIG))
        self.assertEqual(urls, [f"https://ezoe.work/books/4/4063-1-{n}.html" for n in (1, 2, 3)])
        self.assertFalse(triggered)

    def test_two_level_chapter_url_routes_to_single(self):
        # 章節頁僅含二級導覽連結，應維持單冊探測
        pages = {
            "https://ezoe.work/books/4/4086.html": self._page(
                "羅馬書結晶讀經", [f"/books/4/4086-{n}.html" for n in (1, 2, 3)]),
            "https://ezoe.work/books/4/4086-1.html": self._page(
                "羅馬書結晶讀經", ["/books/4/4086-2.html"]),
        }
        with patch.object(cli_interface.requests, "get",
                          side_effect=lambda u, **kw: Mock(status_code=200, text=pages[u])):
            urls, _ = cli_interface.process_single_book(
                "https://ezoe.work/books/4/4086-1.html", dict(self.CONFIG))
        self.assertEqual(urls, [f"https://ezoe.work/books/4/4086-{n}.html" for n in (1, 2, 3)])

    def test_volume_sniff_failure_skips_book(self):
        # 嗅探請求失敗：明確跳過，不回退單冊探測（避免冊連結被誤當章節）
        with patch.object(cli_interface.requests, "get",
                          side_effect=requests.ConnectionError("探測失敗")):
            urls, triggered = cli_interface.process_single_book(
                "https://ezoe.work/books/4/4063-1.html", dict(self.CONFIG))
        self.assertEqual(urls, [])
        self.assertFalse(triggered)

    def test_parse_range_accepts_single_number(self):
        self.assertEqual(cli_interface.parse_range("1"), (1, 1))
        self.assertEqual(cli_interface.parse_range(" 5 "), (5, 5))
        self.assertEqual(cli_interface.parse_range("2-4"), (2, 4))
        for bad in ("0", "5-2", "abc", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cli_interface.parse_range(bad)


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 使用真正的檔名解析／排序；僅替換模型、抓取及外部轉檔程序。
        cls.convert = pipeline._load_convert()

    def fetch(self, url, session=None, output_dir=None):
        chapter = url.rsplit("-", 1)[1].split(".")[0]
        path = Path(output_dir) / f"書甲_卷一 徵文_{chapter}.md"
        path.write_text(f"# 第{chapter}章\n正文", encoding="utf-8")
        return str(path)

    def docx(self, text, path):
        Path(path).write_text(text, encoding="utf-8")
        return True

    def test_grouping_sort_zip_and_cwd(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", side_effect=self.fetch), \
                 patch.object(self.convert, "convert_to_docx", side_effect=self.docx):
                result = pipeline.run_pipeline(jobs(), s2t=False, want_pdf=False, workdir=root)
            self.assertEqual(os.getcwd(), cwd)
            self.assertEqual(len(result["files"]), 1)
            self.assertEqual([Path(p).name for p in result["paths"]], result["files"])
            with zipfile.ZipFile(result["zip"]) as archive:
                self.assertEqual(archive.namelist(), result["files"])
                text = archive.read(result["files"][0]).decode("utf-8")
                self.assertLess(text.index("第1章"), text.index("第2章"))

    def test_volume_names_convert_in_one_batch(self):
        # 冊名轉換一次合批：不逐冊呼叫 convert（每冊會多觸發一次 ZeroGPU 配置）
        calls = []

        class FakeConverter:
            uses_zero_gpu = True

            def convert_many(self, texts, progress_state=None):
                calls.append(list(texts))
                return [t.upper() for t in texts]

        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", side_effect=self.fetch), \
                 patch.object(pipeline, "_get_converter", return_value=FakeConverter()), \
                 patch.object(self.convert, "convert_to_docx", side_effect=self.docx):
                result = pipeline.run_pipeline(jobs(), s2t=True, want_pdf=False, workdir=root)
        self.assertEqual(calls[0], ["書甲_卷一 徵文"])
        self.assertEqual(len(calls), 2)  # 冊名 + 內文，共兩次批次
        self.assertEqual(result["files"], ["書甲 卷一 徵文.docx"])

    def test_single_book_filename_contract(self):
        def fetch(url, output_dir=None, **kwargs):
            chapter = url.rsplit("-", 1)[1].split(".")[0]
            path = Path(output_dir) / f"書甲_{chapter}.md"
            path.write_text(f"# 第{chapter}章\n正文", encoding="utf-8")
            return str(path)

        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", side_effect=fetch), \
                 patch.object(self.convert, "convert_to_docx", side_effect=self.docx):
                result = pipeline.run_pipeline(jobs(), s2t=False, want_pdf=False, workdir=root)
            self.assertEqual(result["files"], ["書甲.docx"])

    def test_docx_failure_does_not_prevent_later_group(self):
        selected = jobs()
        selected[0]["book"]["volumes"].append(
            {"vol": 2, "label": "冊 2", "chapters": [(1, "https://ezoe.work/books/1/1-2-1.html")]})
        selected[0]["volumes"].append({"vol": 2, "label": "冊 2", "start": 1, "end": 1})

        def fetch(url, output_dir=None, **kwargs):
            volume, chapter = url.rsplit("-", 2)[1:]
            path = Path(output_dir) / f"書甲_卷{volume}_{chapter.replace('.html', '')}.md"
            path.write_text("# 正文", encoding="utf-8")
            return str(path)

        def convert(text, path):
            return False if "卷1" in path else self.docx(text, path)

        events = []
        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", side_effect=fetch), \
                 patch.object(self.convert, "convert_to_docx", side_effect=convert):
                result = pipeline.run_pipeline(selected, s2t=False, want_pdf=False,
                                               progress=events.append, workdir=root)
            self.assertEqual(result["files"], ["書甲 卷2.docx"])
            self.assertEqual(len(result["failures"]), 1)
            self.assertTrue(any(e["stage"] == 3 and e["state"] == "warn" for e in events))

    def test_merge_exception_restores_cwd(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", side_effect=self.fetch), \
                 patch.object(self.convert, "merge_markdown_files",
                              side_effect=RuntimeError("合併失敗")):
                with self.assertRaisesRegex(RuntimeError, "合併失敗"):
                    pipeline.run_pipeline(jobs(), s2t=False, want_pdf=False, workdir=root)
        self.assertEqual(os.getcwd(), cwd)

    def test_missing_markdown_is_failure_not_silent_success(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", return_value=None):
                result = pipeline.run_pipeline(jobs(), s2t=False, want_pdf=False, workdir=root)
            self.assertIsNone(result["zip"])
            self.assertEqual(len(result["failures"]), 2)

    def test_bad_filename_is_reported_not_silently_skipped(self):
        def fetch(url, output_dir, **kwargs):
            # 每章獨立檔名：兩執行緒寫同檔會互相截斷，偶發誤報「未產生 Markdown」
            ch = url.rsplit("-", 1)[-1].split(".")[0]
            path = Path(output_dir) / f"無章號{ch}.md"
            path.write_text("正文", encoding="utf-8")
            return str(path)

        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", side_effect=fetch):
                result = pipeline.run_pipeline(jobs(), s2t=False, want_pdf=False, workdir=root)
            self.assertEqual(len(result["failures"]), 2)
            self.assertTrue(all("檔名不符合" in failure for failure in result["failures"]))

    def test_pdf_no_output_is_reported_at_pdf_stage(self):
        cwd = os.getcwd()
        events = []
        with tempfile.TemporaryDirectory() as root:
            with patch.object(pipeline, "scrape_to_markdown", side_effect=self.fetch), \
                 patch.object(self.convert, "convert_to_docx", side_effect=self.docx), \
                 patch.object(pipeline.subprocess, "run"):
                result = pipeline.run_pipeline(jobs(), s2t=False, want_pdf=True,
                                               progress=events.append, workdir=root)
            self.assertEqual(len(result["files"]), 1)
            self.assertEqual(len(result["failures"]), 1)
            warnings = [event for event in events if event["state"] == "warn"]
            self.assertEqual(warnings[-1]["stage"], 4)
            self.assertEqual(os.getcwd(), cwd)

    def test_apply_docx_formatting_sets_serif_font_and_clears_themes(self):
        from docx import Document
        from docx.enum.style import WD_STYLE_TYPE
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sample.docx"
            doc = Document()
            rpr = doc.styles["Normal"].element.get_or_add_rPr()
            rf = OxmlElement("w:rFonts")
            rf.set(qn("w:eastAsiaTheme"), "minorEastAsia")
            rpr.append(rf)
            code_style = doc.styles.add_style("Source Code", WD_STYLE_TYPE.PARAGRAPH)
            code_style.font.name = "Consolas"
            doc.add_heading("測試標題", level=1)
            doc.add_paragraph("測試正文")
            doc.save(path)

            self.assertTrue(self.convert.apply_docx_formatting(
                str(path), line_spacing=1.5, font_name="Noto Serif CJK TC"))

            out = Document(path)
            self.assertEqual(out.styles["Normal"].paragraph_format.line_spacing, 1.5)
            for name in ("Normal", "Heading 1"):
                rfonts = out.styles[name].element.find(qn("w:rPr")).find(qn("w:rFonts"))
                for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
                    self.assertEqual(rfonts.get(qn(attr)), "Noto Serif CJK TC")
                for theme in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
                    self.assertIsNone(rfonts.get(qn(theme)))
            # 程式碼樣式保持等寬字型，不被覆寫
            code_rfonts = out.styles["Source Code"].element.find(qn("w:rPr")).find(qn("w:rFonts"))
            self.assertEqual(code_rfonts.get(qn("w:ascii")), "Consolas")

    def test_convert_docx_to_pdf_prefers_libreoffice_when_installed(self):
        with tempfile.TemporaryDirectory() as root:
            docx_path = Path(root) / "book.docx"
            pdf_path = Path(root) / "book.pdf"
            docx_path.write_bytes(b"docx")
            pdf_path.write_bytes(b"%PDF-1.4")
            with patch.object(self.convert, "find_soffice", return_value="/usr/bin/soffice"), \
                 patch.object(self.convert, "convert_docx_to_pdf_libreoffice",
                              return_value=str(pdf_path)) as lo:
                self.assertTrue(self.convert.convert_docx_to_pdf(str(docx_path)))
            lo.assert_called_once_with(str(docx_path), soffice="/usr/bin/soffice")

    def test_cancel_restores_cwd(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(pipeline.PipelineCancelled):
                pipeline.run_pipeline(jobs(), cancel=lambda: True, workdir=root)
        self.assertEqual(os.getcwd(), cwd)


class AppLifecycleTests(unittest.TestCase):
    def run_args(self):
        return [jobs()[0]["book"]], [["1", "書甲", "冊 1", "1-2", "2"]], False, False

    def test_later_success_does_not_erase_stage_failure(self):
        def run(*args, progress, **kwargs):
            progress({"stage": 3, "state": "warn", "msg": "DOCX 失敗"})
            progress({"stage": 3, "state": "doing", "msg": "下一冊"})
            progress({"stage": 3, "state": "done", "msg": "DOCX 完成"})
            return {"zip": None, "files": ["成功.docx"], "failures": ["失敗"]}

        with patch.object(pipeline, "run_pipeline", side_effect=run):
            outputs = list(app.run_fn(*self.run_args()))
        self.assertIn('class="stage warn"', outputs[-1][0])
        self.assertIn("部分完成", outputs[-1][0])
        self.assertIn("DOCX", outputs[-1][0])

    def test_worker_cleans_directory_after_cache_transfer(self):
        workdirs = []
        with tempfile.TemporaryDirectory() as cache:
            def run(*args, workdir, **kwargs):
                workdirs.append(workdir)
                zip_path = Path(workdir) / "result.zip"
                doc_path = Path(workdir) / "書.docx"
                zip_path.write_bytes(b"zip")
                doc_path.write_bytes(b"docx")
                return {"zip": str(zip_path), "paths": [str(doc_path)],
                        "files": ["書.docx"], "failures": []}

            def transfer(source):
                dest = Path(cache) / Path(source).name
                dest.write_bytes(Path(source).read_bytes())
                return str(dest)

            with patch.object(pipeline, "run_pipeline", side_effect=run), \
                 patch.object(app.result_file, "move_resource_to_block_cache",
                              side_effect=transfer), \
                 patch.object(app.individual_files, "move_resource_to_block_cache",
                              side_effect=transfer):
                outputs = list(app.run_fn(*self.run_args()))
            self.assertEqual((Path(cache) / "result.zip").read_bytes(), b"zip")
            self.assertEqual((Path(cache) / "書.docx").read_bytes(), b"docx")
            self.assertEqual(outputs[-1][1]["value"], str(Path(cache) / "result.zip"))
            self.assertEqual(outputs[-1][5]["value"], [str(Path(cache) / "書.docx")])
            self.assertFalse(Path(workdirs[0]).exists())

    def test_worker_cleans_directory_after_error(self):
        workdirs = []

        def run(*args, workdir, **kwargs):
            workdirs.append(workdir)
            raise RuntimeError("失敗")

        with patch.object(pipeline, "run_pipeline", side_effect=run):
            outputs = list(app.run_fn(*self.run_args()))
        self.assertIn("執行失敗", outputs[-1][0])
        self.assertFalse(Path(workdirs[0]).exists())

    def test_real_cache_survives_cleanup_then_expires(self):
        workdirs = []
        cached = None
        with tempfile.TemporaryDirectory() as root:
            unrelated = Path(root) / "other.zip"
            unrelated.write_bytes(b"keep")

            def run(*args, workdir, **kwargs):
                workdirs.append(workdir)
                path = Path(workdir) / "result.zip"
                path.write_bytes(b"real cache")
                return {"zip": str(path), "files": ["書.docx"], "failures": []}

            try:
                with patch.object(pipeline, "run_pipeline", side_effect=run), \
                     patch.object(app.result_file, "GRADIO_CACHE", str(Path(root) / "cache")):
                    outputs = list(app.run_fn(*self.run_args()))
                cached = outputs[-1][1]["value"]
                self.assertFalse(Path(workdirs[0]).exists())
                self.assertEqual(Path(cached).read_bytes(), b"real cache")
                owned = SimpleNamespace(blocks={}, temp_file_sets=[{cached}])
                route_utils.delete_files_created_by_app(owned, age=3600)
                self.assertTrue(Path(cached).exists())
                with patch.object(route_utils, "datetime", wraps=datetime) as clock:
                    clock.now.return_value = datetime.now() + timedelta(seconds=3602)
                    route_utils.delete_files_created_by_app(owned, age=3600)
                self.assertFalse(Path(cached).exists())
                self.assertEqual(unrelated.read_bytes(), b"keep")
                self.assertEqual(app.demo.delete_cache, (60, 3600))
            finally:
                if cached:
                    app.result_file.temp_files.discard(cached)

    def test_cancel_keeps_lock_until_worker_cleanup(self):
        waiting = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        workdirs = []

        def run(*args, workdir, progress, cancel, **kwargs):
            workdirs.append(workdir)
            progress({"stage": 0, "state": "doing"})
            waiting.set()
            try:
                if not release.wait(5):
                    raise RuntimeError("測試逾時")
                pipeline._check_cancel(cancel)
            finally:
                finished.set()

        with patch.object(pipeline, "run_pipeline", side_effect=run):
            stream = app.run_fn(*self.run_args())
            try:
                next(stream)
                self.assertTrue(waiting.wait(5))
                stream.close()
                self.assertTrue(app._RUN_LOCK.locked())
            finally:
                release.set()
            self.assertTrue(finished.wait(5))
            # 取得鎖代表 worker 的 TemporaryDirectory 收尾也已完成。
            acquired = app._RUN_LOCK.acquire(timeout=5)
            self.assertTrue(acquired)
            if acquired:
                app._RUN_LOCK.release()
            self.assertFalse(Path(workdirs[0]).exists())


if __name__ == "__main__":
    unittest.main()

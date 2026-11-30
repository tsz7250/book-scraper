"""網頁邊界與事件輸出的離線回歸測試。"""
import unittest
from unittest.mock import patch
import requests

from webapp import app, pipeline


class WebappTests(unittest.TestCase):
    def test_probe_does_not_follow_redirects(self):
        response = requests.Response()
        response.status_code = 302
        response.raw = unittest.mock.Mock()
        with patch.object(requests.Session, "send", return_value=response) as request:
            with self.assertRaises(pipeline.ProbeError):
                pipeline.probe_book("https://ezoe.work/books/3/3061-1.html")
        self.assertFalse(request.call_args.kwargs["allow_redirects"])

    def test_reject_untrusted_urls_before_network(self):
        urls = [
            "http://ezoe.work/books/3/3061-1.html",
            "https://localhost/books/3/3061-1.html",
            "https://ezoe.work.evil.test/books/3/3061-1.html",
            "https://ezoe.work@127.0.0.1/books/3/3061-1.html",
            "https://ezoe.work/books/3/3061-1.html?redirect=1",
            "https://ezoe.work/other/books/3/3061-1.html",
        ]
        with patch.object(requests.Session, "send") as request:
            for url in urls:
                with self.subTest(url=url), self.assertRaises(pipeline.ProbeError):
                    pipeline.probe_book(url)
            request.assert_not_called()

    def test_status_and_stage_escape_external_text(self):
        payload = '<img src=x onerror="alert(1)">'
        for markup in (
            app._status_html([payload]), app._status_html(warn=payload),
            app._stage_html(app._empty_states(), msg=payload),
        ):
            self.assertNotIn("<img", markup)
            self.assertIn("&lt;img", markup)

    def test_range_validation(self):
        self.assertEqual(app._parse_range("", 1, 5), (1, 5))
        self.assertEqual(app._parse_range(" 1 - 3 ", 1, 5), (1, 3))
        self.assertEqual(app._parse_range("3", 1, 5), (3, 3))
        self.assertEqual(app._parse_range(" 1 ", 1, 5), (1, 1))
        for value in ("0", "6", "0-9", "9-10", "5-2", "abc"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                app._parse_range(value, 1, 5)

    def selection_books(self):
        return [
            {"book_id": 1, "book_name": "多冊書", "kind": "multi", "volumes": [
                {"vol": 1, "label": "冊 1", "range": (1, 3),
                 "chapters": [(1, "a"), (3, "b")]},
                {"vol": 3, "label": "冊 3", "range": (10, 12),
                 "chapters": [(10, "c"), (12, "d")]},
            ]},
            {"book_id": 2, "book_name": "單冊書", "kind": "single", "volumes": [
                {"vol": None, "label": "全一冊", "range": (5, 7),
                 "chapters": [(5, "e"), (7, "f")]},
            ]},
        ]

    def test_reprobe_same_books_resets_controls_and_old_results(self):
        books = self.selection_books()
        with patch.object(pipeline, "probe_urls", return_value=(books, [])):
            first = app.probe_fn("url")
            second = app.probe_fn("url")
        self.assertEqual(len(second), 16)
        self.assertEqual(first[3], second[3])
        self.assertNotEqual(first[7], second[7])
        self.assertEqual(second[5], {"value": None, "visible": False, "__type__": "update"})
        self.assertFalse(second[6]["visible"])
        self.assertEqual(second[8], {"value": None, "visible": False, "__type__": "update"})
        self.assertEqual(second[11]["selected"], "step2")
        self.assertTrue(second[12]["interactive"])
        self.assertFalse(second[13]["interactive"])
        self.assertFalse(second[14]["interactive"])  # 含多冊書：按「套用冊數」前鎖定開始轉檔
        self.assertEqual(second[15], {"value": "", "visible": False, "__type__": "update"})

        # 僅單冊書：無需套用冊數，直接允許開始轉檔
        with patch.object(pipeline, "probe_urls", return_value=(books[1:], [])):
            single_only = app.probe_fn("single")
        self.assertTrue(single_only[14]["interactive"])

        with patch.object(pipeline, "probe_urls", side_effect=pipeline.ProbeError("無效網址")):
            failed = app.probe_fn("bad")
        self.assertEqual(failed[11]["selected"], "step1")
        self.assertFalse(failed[12]["interactive"])
        self.assertFalse(failed[13]["interactive"])
        self.assertFalse(failed[14]["interactive"])

    def test_selection_uses_readonly_metadata_and_actual_chapter_counts(self):
        books = self.selection_books()
        values = ["1-3", "1-3", "1-3", "10-12", "1-1", "1-1", "5-7"]
        rows = app._selection_rows(books, values)
        self.assertEqual([row[0] for row in rows], ["1", "1", "2"])
        self.assertEqual([row[4] for row in rows], ["2", "2", "2"])
        summary = app._selection_summary(books, *values)
        self.assertIn("2 本", summary)
        self.assertIn("3 冊", summary)
        self.assertIn("6 篇", summary)

    def test_only_selected_volumes_are_validated(self):
        values = ["3-3", "3-3", "bad but hidden", "10-10"]
        rows = app._selection_rows(self.selection_books()[:1], values)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2:5], ["冊 3", "10-10", "1"])

    def test_selection_rejects_unapplied_volume_range(self):
        for values in (["3-3", "1-3", "1-3", "10-12"],
                       ["1-3", None, "1-3", "10-12"],
                       ["1-3", "", "1-3", "10-12"]):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "套用冊數"):
                app._selection_rows(self.selection_books()[:1], values)

        # 初次未套用：摘要為中性引導（非紅框錯誤）且鎖定開始轉檔；套用後解鎖
        hint_html, btn_before = app._selection_feedback(
            self.selection_books()[:1], "1-3", None, "1-3", "10-12")
        self.assertIn("selection-summary", hint_html)
        self.assertNotIn("status-err", hint_html)
        self.assertFalse(btn_before["interactive"])

        ok_html, btn_after = app._selection_feedback(
            self.selection_books()[:1], "1-3", "1-3", "1-3", "10-12")
        self.assertIn("1 本", ok_html)
        self.assertTrue(btn_after["interactive"])

    def test_selection_rejects_missing_volume_or_chapter(self):
        for values in (["2-2", "2-2", "", ""], ["1-1", "1-1", "2-2", ""]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                app._selection_rows(self.selection_books()[:1], values)

    def test_selection_rejects_missing_or_extra_fields(self):
        for values in ([], ["1-3"] * 5):
            with self.subTest(values=values), self.assertRaises(ValueError):
                app._selection_rows(self.selection_books()[:1], values)

    def test_volume_apply_changes_visibility_without_replacing_chapter_values(self):
        update = app._apply_volumes(self.selection_books()[0], "3")
        self.assertEqual(update[0], "3-3")
        self.assertEqual(update[1]["visible"], True)   # 展開篇數網格容器
        self.assertEqual(update[2]["visible"], False)
        self.assertEqual(update[3]["visible"], True)
        self.assertNotIn("value", update[2])
        invalid = app._apply_volumes(self.selection_books()[0], "0-9")
        self.assertNotIn("value", invalid[0])
        self.assertNotIn("visible", invalid[1])        # 錯誤輸入維持原展開狀態
        self.assertIn("範圍", invalid[-1])

    def test_toggles_stay_interactive_without_page_load_input_role(self):
        checkboxes = [c for c in app.demo.config["components"] if c["type"] == "checkbox"]
        self.assertEqual(len(checkboxes), 2)
        self.assertTrue(all(c["props"].get("interactive") for c in checkboxes))

    def test_progress_is_textual_and_skipped_steps_stay_skipped(self):
        markup = app._stage_html(["pending", "doing", "done", "warn", "skip"])
        for label in ("等待中", "處理中", "已完成", "部分失敗", "已略過"):
            self.assertIn(label, markup)
        self.assertNotIn("√", markup)
        self.assertNotIn("⌃", markup)
        self.assertFalse(any(c["type"] == "dataframe" for c in app.demo.config["components"]))

    def test_disabled_stage_is_not_overwritten_by_pipeline_done_event(self):
        book = self.selection_books()[1]
        rows = [["2", "單冊書", "全一冊", "5-7", "2"]]

        def run(*args, progress, **kwargs):
            progress({"stage": 2, "state": "done", "msg": "保留原文"})
            return {"zip": None, "files": [], "failures": []}

        with patch.object(pipeline, "run_pipeline", side_effect=run):
            outputs = list(app.run_fn([book], rows, False, False))
        self.assertEqual(outputs[-1][0].count('class="stage skip"'), 2)

    def test_invalid_form_never_starts_pipeline(self):
        with patch.object(pipeline, "run_pipeline") as run:
            outputs = list(app.run_selection(
                self.selection_books()[:1], True, True, "0-9", "1-3", "", ""))
        run.assert_not_called()
        self.assertEqual(len(outputs[-1]), 12)
        self.assertIn("請確認範圍設定", outputs[-1][0])
        self.assertEqual(outputs[-1][6]["selected"], "step2")
        self.assertIn("範圍", outputs[-1][10])

    def test_conversion_preserves_headings_and_code_blocks(self):
        from convert_md_to_docx import convert_markdown_text
        converter = unittest.mock.Mock()
        converter.convert_many.side_effect = (
            lambda texts, progress_state=None: [t.replace("书", "書") for t in texts])
        text = "# 书名\n正文书\n```python\n书 = 1\n```\n## 书章"
        result = convert_markdown_text(text, converter)
        self.assertEqual(result, "# 書名\n正文書\n```python\n书 = 1\n```\n## 書章")

    def test_cpu_convert_many_accumulates_processed(self):
        from convert_md_to_docx import ContextAwareChineseConverter
        fake = unittest.mock.Mock()
        fake.convert.side_effect = lambda text, **kwargs: text.upper()
        state = {"total": 5, "processed": 0, "progress": None, "task": None}
        result = ContextAwareChineseConverter.convert_many(fake, ["ab", "c"], state)
        self.assertEqual(result, ["AB", "C"])
        self.assertEqual(state["processed"], 3)

    def test_progress_shim_throttles_and_flushes_final_batch(self):
        events = []
        shim = pipeline._ProgressShim("書", 5000, lambda evt: events.append(evt))
        shim.update(None, completed=1000)
        shim.update(None, completed=1500)
        self.assertEqual(events, [])
        shim.update(None, completed=3500)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["stage"], 2)
        self.assertIn("3500 / 5000", events[0]["qty"])
        shim.update(None, completed=5000)
        self.assertEqual(len(events), 2)

    def test_book_group_highlight_and_escaping(self):
        books = [
            {"book_name": name, "kind": "multi", "volumes": []}
            for name in ("書甲", "書乙", "<script>")
        ]
        markup = app._books_html(books, active="書甲_卷一")
        self.assertEqual(markup.count('class="book active"'), 1)
        self.assertEqual(markup.count('class="book dim"'), 2)
        self.assertNotIn("<script>", markup)
        self.assertNotIn('class="vol-chips"', markup)

    def test_display_book_name_traditional_and_highlight_match(self):
        self.assertEqual(app._display_book_name("新约总论"), "新約總論")
        books = [{"book_name": "新约总论", "kind": "multi", "volumes": []}]
        markup = app._books_html(books, active="新约总论_第一册")
        self.assertIn("新約總論", markup)
        self.assertIn('class="book active"', markup)

    def test_books_html_chips_and_selected_jobs_filter(self):
        books = self.selection_books()
        jobs = [{
            "book": books[0],
            "volumes": [{"vol": 3, "label": "冊 3", "start": 10, "end": 10}],
        }]
        markup = app._books_html(books, jobs=jobs)
        self.assertIn("已選 1/2 冊 · 共 1 篇", markup)
        self.assertIn("冊 3", markup)
        self.assertNotIn("冊 1", markup)
        self.assertNotIn("單冊書", markup)

    def test_individual_files_html_pdf_preview_docx_download_and_no_delete_button(self):
        markup = app._individual_files_html(
            [
                "/tmp/cache/新約總論 冊 1.docx",
                "/tmp/cache/新約總論 冊 1.pdf",
                '/tmp/cache/<script>"bad".pdf',
            ],
            zip_path="/tmp/cache/書報爬蟲_20261129.zip",
            file_count=3,
        )
        self.assertIn("打包下載 ZIP（3 檔）", markup)
        self.assertIn('href="gradio_api/file=/tmp/cache/%E6%9B%B8%E5%A0%B1%E7%88%AC%E8%9F%B2_20261129.zip"', markup)
        self.assertEqual(markup.count('class="dl-box"'), 2)
        self.assertIn("單獨下載各冊（3 檔）", markup)
        self.assertNotIn("Remove", markup)
        self.assertNotIn("clear-button", markup)
        self.assertNotIn("<script>", markup)
        # .docx 直接下載（不走預覽）；.pdf 走 data-pdf-preview 並附頁內預覽框與直接下載
        self.assertIn('href="gradio_api/file=/tmp/cache/%E6%96%B0%E7%B4%84%E7%B8%BD%E8%AB%96%20%E5%86%8A%201.docx"', markup)
        self.assertIn('data-pdf-preview="gradio_api/file=/tmp/cache/%E6%96%B0%E7%B4%84%E7%B8%BD%E8%AB%96%20%E5%86%8A%201.pdf"', markup)
        self.assertIn('data-pdf-box hidden', markup)
        # 純 docx 時不輸出 PDF 預覽框
        docx_only = app._individual_files_html(["/tmp/cache/a.docx"])
        self.assertNotIn("data-pdf-box", docx_only)
        # File 元件均為非互動，避免顯示 X 刪除鈕
        files = [c for c in app.demo.config["components"] if c["type"] == "file"]
        self.assertTrue(files and all(c["props"].get("interactive") is False for c in files))

    def test_stream_outputs_keep_twelve_components_and_tab_locking(self):
        book = {"book_id": 1, "book_name": "書甲", "kind": "single",
                "volumes": [{"vol": None, "label": "全一冊",
                             "range": (1, 2), "chapters": []}]}
        table = [["1", "書甲", "全一冊", "1-2", "2"]]

        def run(*args, progress, **kwargs):
            progress({"stage": 2, "state": "doing", "book": "書甲_卷一",
                      "msg": "簡轉繁"})
            return {"files": [], "failures": [], "zip": None, "paths": []}

        with patch.object(pipeline, "run_pipeline", side_effect=run):
            outputs = list(app.run_fn([book], table, False, False))
        self.assertEqual(len(outputs), 2)
        for output in outputs:
            self.assertEqual(len(output), 12)
        # 執行中鎖定前兩頁並切至第 3 頁；結束後解鎖前兩頁
        self.assertEqual(outputs[0][6]["selected"], "step3")
        self.assertFalse(outputs[0][7]["interactive"])
        self.assertFalse(outputs[0][8]["interactive"])
        self.assertTrue(outputs[0][9]["interactive"])
        self.assertTrue(outputs[-1][7]["interactive"])
        self.assertTrue(outputs[-1][8]["interactive"])
        for args in ((None, [], False, False),
                     ([book], [["1", "書甲", "全一冊", "bad"]], False, False)):
            self.assertEqual(len(next(app.run_fn(*args))), 12)


if __name__ == "__main__":
    unittest.main()

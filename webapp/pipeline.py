"""書報爬蟲・線上版 — 流程編排

探測（cli_interface.detect_*）→ 爬取（scrape_to_markdown 自動命名）→ 按書/冊分組合併
→ 簡轉繁（convert_md_to_docx.ContextAwareChineseConverter，可關）→ DOCX（pandoc）
→ PDF（LibreOffice headless）→ 打包 zip。

headless 可跑；模型權重延遲載入（關閉簡轉繁時零權重成本；torch import 仍需數秒）。
進度以 dict 回呼回報，UI 層（app.py）轉成畫面。
"""
from __future__ import annotations

import glob
import os
import re
import subprocess
import time
import zipfile
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests
from bs4 import BeautifulSoup

from cli_interface import (
    HEADERS,
    detect_multi_book_volumes,
    detect_single_book_chapters,
    detect_volume_chapters,
    is_volume_page,
)
from scrape_to_markdown import extract_chapter_number, get_default_session, scrape_to_markdown

SCRAPER_CONCURRENCY = 3
BOOK_URL_RE = re.compile(r"/books/\d+/(\d+)(?:-(\d+))?(?:-(\d+))?\.html$", re.I)


class ProbeError(ValueError):
    """探測失敗：網址格式錯誤、站點請求失敗或解析不到章節"""


class PipelineCancelled(RuntimeError):
    """使用者取消（關閉頁面/重整）：worker 執行緒盡快收尾退出"""


# ==================== 探測 ====================

def _validate_book_url(url):
    try:
        parts = urlsplit(url)
        match = BOOK_URL_RE.fullmatch(parts.path)
    except ValueError as e:
        raise ProbeError("書籍網址格式錯誤") from e
    if (parts.scheme != "https" or parts.netloc != "ezoe.work"
            or parts.query or parts.fragment or not match):
        raise ProbeError(f"只接受 https://ezoe.work/books/ 下的書籍網址：{url}")
    return match


class _EzoeSession(requests.Session):
    """在實際送出前驗證每次請求，包含補查書名的共用路徑。"""

    def send(self, request, **kwargs):
        _validate_book_url(request.url)
        kwargs["allow_redirects"] = False
        response = super().send(request, **kwargs)
        if 300 <= response.status_code < 400:
            response.close()
            raise requests.HTTPError("書報網站重新導向，已停止請求", response=response)
        response.raise_for_status()
        return response


def _web_session():
    return get_default_session(_EzoeSession())


def probe_book(url: str) -> dict:
    """由任一章網址（或書籍首頁）探測整本書結構。

    回傳 {"book_id", "book_name", "kind": "single"|"multi", "volumes": [
        {"vol", "label", "url", "chapters": [(章號, 網址)...], "range": (min, max)}]}
    判別規則與桌面版一致：三級網址（B-V-C）、書籍首頁，或頁內含三級連結的
    二級網址（B-V 分冊頁）先試多冊探測；分冊頁探測不到冊即失敗，僅書籍首頁
    解析不到冊時回退單冊探測。
    """
    url = url.strip()
    _validate_book_url(url)
    with _web_session() as session:
        return _probe_book(url, session)


def _probe_book(url, session):
    m = _validate_book_url(url)
    book_str, a, b = m.group(1), m.group(2), m.group(3)
    book_id = int(book_str)
    book_base_url = re.sub(rf"/{book_str}(?:-\d+)*/?\.html$", f"/{book_str}.html", url)

    try:
        resp = session.get(book_base_url, headers=HEADERS, timeout=15)
    except requests.RequestException as e:
        raise ProbeError(f"書籍首頁請求失敗：{book_base_url}（{e}）")
    resp.encoding = "utf-8"
    if resp.status_code != 200:
        raise ProbeError(f"書籍首頁請求失敗（HTTP {resp.status_code}）：{book_base_url}")
    soup = BeautifulSoup(resp.text, "html.parser")
    brand = soup.find("a", class_="brandtitle")
    book_name = brand.get_text(strip=True) if brand else f"書籍 {book_id}"

    info: dict = {
        "input_url": url, "book_id": book_id, "book_base_url": book_base_url,
        "book_name": book_name, "kind": None, "volumes": [],
    }

    # 二級網址可能是多冊書的分冊頁：頁內含三級連結（書號-冊-篇）即為分冊
    is_vol_page = False
    if a is not None and b is None:
        try:
            is_vol_page = is_volume_page(url, book_id, a, session=session)
        except requests.RequestException as e:
            raise ProbeError(f"分冊頁探測失敗：{url}（{e}）")
    if b is not None or a is None or is_vol_page:
        vols = detect_multi_book_volumes(book_base_url, book_id, session=session)
        for v in (vols[2] if vols else []):
            vol_url = re.sub(rf"/{book_str}\.html$", f"/{book_str}-{v}.html", book_base_url)
            chs = detect_volume_chapters(vol_url, book_id, v, session=session)
            if chs:
                for chapter_url in chs[2]:
                    _validate_book_url(chapter_url)
                info["volumes"].append({
                    "vol": v, "label": f"冊 {v}", "url": vol_url,
                    # [(章號, 網址)]；extract_chapter_number 取尾端數字，兩級/三級一致
                    "chapters": [(int(extract_chapter_number(u)), u) for u in chs[2]],
                    "range": (chs[0], chs[1]),
                })
        if info["volumes"]:
            info["kind"] = "multi"
            return info
        # 網址形狀已表明多冊（三級網址或分冊頁），解析不到冊即失敗，不回退單冊
        # （回退會把冊連結誤當章節）；書籍首頁輸入仍回退，單冊書首頁本就走單冊
        if b is not None or is_vol_page:
            raise ProbeError(f"偵測為多冊結構但解析不到任何冊：{book_name}（{url}）")

    chs = detect_single_book_chapters(book_base_url, book_id, session=session)
    if not chs:
        raise ProbeError(f"探測不到任何章節：{book_name}（{url}）")
    for chapter_url in chs[2]:
        _validate_book_url(chapter_url)
    info["kind"] = "single"
    info["volumes"] = [{
        "vol": None, "label": "全一冊", "url": book_base_url,
        "chapters": [(int(extract_chapter_number(u)), u) for u in chs[2]],
        "range": (chs[0], chs[1]),
    }]
    return info


def probe_urls(lines: str):
    """解析多行網址，逐本探測。回傳 (books, errors)；全部失敗則拋 ProbeError。"""
    urls = [ln.strip() for ln in (lines or "").splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    if not urls:
        raise ProbeError("請先貼上至少一個網址")
    books, seen, errors = [], set(), []
    for u in urls:
        try:
            book = probe_book(u)
        except ProbeError as e:
            errors.append(str(e))
            continue
        if book["book_id"] not in seen:
            seen.add(book["book_id"])
            books.append(book)
    if not books:
        raise ProbeError("；".join(errors) or "沒有可用的書籍網址")
    return books, errors


# ==================== 執行 ====================

_convert_mod = None
_converter = None


def _load_convert():
    """延遲載入轉換模組（torch import 數秒）；全程序僅一次。"""
    global _convert_mod
    if _convert_mod is None:
        import convert_md_to_docx as mod
        _convert_mod = mod
    return _convert_mod


def _get_converter():
    """簡轉繁模型單例：只在建置任務實際需要時載入 400MB 權重。"""
    global _converter
    if _converter is None:
        mod = _load_convert()
        _converter = mod.ContextAwareChineseConverter(mod.ConversionConfig())
    return _converter


def initialize_zerogpu():
    """僅供 HF 入口在 launch 前載入 CUDA 模型；一般 CLI／Docker 不走此路徑。"""
    global _converter
    from webapp.zerogpu import converter
    _converter = converter


def _emit(progress, **kw):
    # [reason] 回呼例外（含 PipelineCancelled）必須穿透，取消機制依賴它
    if progress:
        kw["ts"] = time.time()
        progress(kw)


def _check_cancel(cancel):
    if cancel and cancel():
        raise PipelineCancelled()


def _docx_to_pdf(docx_path: str, outdir: str):
    """與 CLI 共用 LibreOffice headless 轉 PDF（含獨立暫存 profile 與標題大綱書籤）。"""
    conv = _load_convert()
    conv.convert_docx_to_pdf_libreoffice(docx_path, outdir, runner=subprocess.run)


class _ProgressShim:
    """假 rich Progress：把 convert() 內部 BERT 批次進度轉成回呼（節流 2000 字）。
    [reason] 單篇極長時 flush 層零回呼，唯有進 convert() 內部才能即時回報。"""

    def __init__(self, group_name, total, progress):
        self.group_name, self.total, self.progress, self.last = group_name, total, progress, 0

    def update(self, task, completed=0, **kw):
        if completed - self.last >= 2000 or (completed >= self.total and self.last != completed):
            self.last = completed
            _emit(self.progress, stage=2, state="doing", book=self.group_name,
                  msg=f"簡轉繁：{self.group_name}", qty=f"{completed} / {self.total} 字")


def _s2t_progress_state(content: str, group_name: str, progress):
    """假 rich Progress 的 progress_state：把 convert() 內部批次進度轉成回呼。"""
    return {"total": len(content), "processed": 0,
            "progress": _ProgressShim(group_name, len(content), progress), "task": None}


def run_pipeline(jobs, s2t=True, want_pdf=True, progress=None, cancel=None, *, workdir) -> dict:
    """執行完整流程，回傳 {"zip", "files", "failures", "elapsed"}。

    jobs: [{"book": probe_book 結構, "volumes": [{"vol", "label", "start", "end"}]}]
    progress: callable(dict)，dict 帶 stage(0-4)/state(doing|done|warn|fail)/msg/qty/book。
    cancel: callable()->bool，取消失用；檢查點在回呼與階段邊界，拋 PipelineCancelled。

    [reason] 爬取自動命名與 pandoc 暫存檔都落在 cwd；app.py 以模組層
    run-lock + Gradio 佇列併發=1 保證同時間僅一個任務，故 chdir 進暫存
    目錄、finally 還原。產物收集／排序走絕對路徑 + basename，防 cwd 漂移。
    workdir 由呼叫端持有，ZIP 移交下載快取後連同中間檔清理。
    """
    prev_cwd = os.getcwd()
    tmpdir = os.path.abspath(workdir)
    outdir = os.path.join(tmpdir, "out")
    os.makedirs(outdir, exist_ok=True)
    started = time.time()
    failures: list[str] = []
    outputs: list[str] = []
    zip_path = None
    session = None

    try:
        os.chdir(tmpdir)
        _check_cancel(cancel)

        # --- 階段 0：爬取 ---
        tasks = []  # (book_name, url, ch)
        for job in jobs:
            book = job["book"]
            for vsel in job["volumes"]:
                vol = next((v for v in book["volumes"] if v["vol"] == vsel["vol"]), None)
                if not vol:
                    continue
                for ch, url in vol["chapters"]:
                    if vsel["start"] <= ch <= vsel["end"]:
                        tasks.append((book["book_name"], url, ch))
        total = len(tasks)
        if not total:
            raise ProbeError("選取的章節範圍內沒有任何篇章")
        session = _web_session()
        _emit(progress, stage=0, state="doing", msg=f"爬取 {total} 篇", qty=f"0 / {total} 篇")

        done = 0

        def _fetch(t):
            _, url, _ = t
            try:
                path = scrape_to_markdown(url, session=session, output_dir=tmpdir)
                if not path or not os.path.isfile(path) or os.path.getsize(path) == 0:
                    raise RuntimeError("未產生 Markdown")
                if not re.fullmatch(r".+_\d+\.md", os.path.basename(path)):
                    raise RuntimeError("Markdown 檔名不符合書名／卷名／章號格式")
                return path, None
            except Exception as e:
                return None, f"{url}：{e}"

        md_files = []
        with ThreadPoolExecutor(max_workers=SCRAPER_CONCURRENCY) as ex:
            futs = [ex.submit(_fetch, t) for t in tasks]
            for fut in as_completed(futs):
                path, err = fut.result()
                done += 1
                if err:
                    failures.append(err)
                else:
                    md_files.append(path)
                _emit(progress, stage=0, state="doing",
                      msg=f"爬取中（失敗 {len(failures)}）", qty=f"{done} / {total} 篇")
        _emit(progress, stage=0, state="done" if not failures else "warn",
              msg="爬取完成", qty=f"{total - len(failures)} / {total} 篇")

        # --- 階段 1：分組合併 ---
        _check_cancel(cancel)
        _emit(progress, stage=1, state="doing", msg="準備合併")
        conv = _load_convert()
        groups: dict[str, list] = {}
        for p in md_files:
            base = os.path.basename(p)
            groups.setdefault(conv.extract_book_and_volume_name(base), []).append(p)
        for g in groups.values():
            g.sort(key=lambda p: conv.extract_sort_key(os.path.basename(p)))
        _emit(progress, stage=1, state="doing", msg=f"合併 {len(groups)} 冊",
              qty=f"{len(md_files)} 檔")
        merged_map = {}
        for group_name, files in groups.items():
            merged = conv.merge_markdown_files(files)
            merged_map[group_name] = merged
        _emit(progress, stage=1, state="done",
              msg="合併完成", qty=f"{len(groups)} 冊")

        # --- 階段 2-4：逐冊 簡轉繁 → DOCX → PDF ---
        _check_cancel(cancel)
        converter = _get_converter() if s2t else None
        # 冊名一次合批轉換：逐冊 convert 會讓每冊多觸發一次（60 秒）ZeroGPU 配置
        names = list(merged_map)
        final_names = dict(zip(names, converter.convert_many(names))) if converter and names else {}
        gi = 0
        for group_name, merged in merged_map.items():
            _check_cancel(cancel)
            gi += 1
            stage = 1
            if not merged:
                failures.append(f"{group_name}：無法讀取合併內容")
                _emit(progress, stage=stage, state="warn", book=group_name,
                      msg=f"{group_name}：無法讀取合併內容")
                continue
            try:
                stage = 2
                final_name = final_names.get(group_name, group_name)
                if converter:
                    label = "等待 GPU／簡轉繁" if getattr(converter, "uses_zero_gpu", False) else "簡轉繁"
                    _emit(progress, stage=2, state="doing", book=group_name,
                          msg=f"{label}：{group_name}（{gi}/{len(merged_map)}）", qty="0 字")
                    merged = conv.convert_markdown_text(
                        merged, converter, _s2t_progress_state(merged, group_name, progress))
                _emit(progress, stage=2, state="done", book=group_name,
                      msg="簡轉繁完成" if converter else "保留原文", qty=f"{len(merged)} 字")

                stage = 3
                _emit(progress, stage=3, state="doing", book=group_name,
                      msg=f"轉 DOCX：{final_name}", qty=f"{gi} / {len(merged_map)} 冊")
                docx_path = os.path.join(outdir, f"{final_name.replace('_', ' ')}.docx")
                if (not conv.convert_to_docx(merged, docx_path)
                        or not os.path.isfile(docx_path) or os.path.getsize(docx_path) == 0):
                    raise RuntimeError("pandoc 轉換失敗")
                outputs.append(docx_path)
                _emit(progress, stage=3, state="done" if gi == len(merged_map) else "doing",
                      book=group_name, msg=f"DOCX 完成（{gi}/{len(merged_map)} 冊）",
                      qty=f"{os.path.getsize(docx_path) // 1024} KB")

                if want_pdf:
                    stage = 4
                    _emit(progress, stage=4, state="doing", book=group_name,
                          msg=f"轉 PDF：{final_name}", qty=f"{gi} / {len(merged_map)} 冊")
                    _docx_to_pdf(docx_path, outdir)
                    outputs.append(os.path.splitext(docx_path)[0] + ".pdf")
                    _emit(progress, stage=4, state="done" if gi == len(merged_map) else "doing",
                          book=group_name, msg=f"PDF 完成（{gi}/{len(merged_map)} 冊）")
            except PipelineCancelled:
                raise
            except Exception as e:
                # [reason] 對齊桌面版語意：單冊失敗不中止整個流程
                failures.append(f"{group_name}：{e}")
                _emit(progress, stage=stage, state="warn", book=group_name,
                      msg=f"{group_name} 失敗，跳過", qty="")

        # --- 打包 ---
        _check_cancel(cancel)
        if outputs:
            zip_path = os.path.join(tmpdir, f"書報爬蟲_{datetime.now():%Y%m%d_%H%M%S}.zip")
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in outputs:
                    zf.write(p, os.path.basename(p))
    finally:
        os.chdir(prev_cwd)
        if session is not None:
            session.close()

    return {
        "zip": zip_path,
        "paths": outputs,
        "files": [os.path.basename(p) for p in outputs],
        "failures": failures,
        "elapsed": round(time.time() - started, 1),
    }

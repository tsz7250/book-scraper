"""書報爬蟲・線上版 — Gradio 網頁介面

視覺方向「校對毛樣」（surface brief: .impeccable/surfaces/webapp-app-py.md）：
紙白地、髮線規線、對位十字、校對紅單強調色、等寬 token、校對符號狀態系統。

流程：貼網址 → 探測目錄（預填冊／篇區間欄位，書籍資料只讀）→ 開始轉檔
（分段進度：爬取→合併→簡轉繁→DOCX→PDF）→ 下載 zip。
"""
from __future__ import annotations

import os
import queue
import re
import sys
import threading
import tempfile
import uuid
from html import escape
from functools import partial
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import gradio as gr

from webapp import pipeline

MAX_CHARS_INPUT = 20000

CSS = """
@import url('https://fonts.googleapis.com/css2?family=Noto+Serif+TC:wght@600;900&family=Noto+Sans+TC:wght@400;500;700&family=JetBrains+Mono:wght@400;700&display=swap');
:root{
  --paper:#FAF8F4; --ink:#1A1714; --red:#C03A2B; --line:#C9C4BA; --dim:#6E675C;
}
/* [reason] 文件層捲軸/底色也入紙白世界：390px 窄屏右緣的 OS 深色捲軸是畫面噪音 */
html{background:var(--paper);}
::-webkit-scrollbar{width:10px;height:10px;background:var(--paper);}
::-webkit-scrollbar-thumb{background:var(--line);border:2px solid var(--paper);}
::-webkit-scrollbar-thumb:hover{background:var(--red);}
.gradio-container{background:var(--paper) !important; color:var(--ink);
  font-family:'Noto Sans TC',sans-serif;}
footer{visibility:hidden}
main,.main{max-width:980px !important; margin:0 auto;}
/* [reason] 校對毛樣＝方角世界：全域歸零圓角，輸入邊改墨線 */
.gradio-container *{border-radius:0 !important;}
.gradio-container textarea,.gradio-container input[type=text]{
  border:1px solid var(--ink) !important;}
.gradio-container .block{overflow-x:hidden !important;}
/* 瀏覽器表面入世界：選取/游標/焦點 */
.gradio-container ::selection{background:var(--red);color:#fff;}
.gradio-container textarea,.gradio-container input{caret-color:var(--red);}
.gradio-container :focus-visible{outline:2px solid var(--red) !important;outline-offset:1px;}
/* ---- 頂部規線 token 列 ---- */
.masthead{display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;
  gap:8px;padding:18px 4px 14px;border-bottom:1px solid var(--line);}
.masthead .brand{display:flex;align-items:baseline;gap:14px;}
.masthead h1{font-family:'Noto Serif TC',serif;font-weight:900;font-size:25px;
  letter-spacing:.06em;color:var(--ink);margin:0;line-height:1.2;}
.masthead .sub{color:var(--dim);font-size:13px;letter-spacing:.3em;}
.masthead .tokens{font-family:'JetBrains Mono',monospace;font-size:11px;
  letter-spacing:.14em;color:var(--dim);text-transform:uppercase;}
.masthead .tokens b{color:var(--red);font-weight:700;}
/* ---- 步驟分頁列（校對毛樣） ---- */
.step-tabs > .tab-nav{border-bottom:1px solid var(--line) !important;
  background:transparent !important;gap:6px !important;margin-top:20px;padding:0 2px !important;}
.step-tabs > .tab-nav button{font-family:'JetBrains Mono','Noto Sans TC',sans-serif !important;
  font-size:13px !important;font-weight:700 !important;letter-spacing:.08em;
  color:var(--dim) !important;border:none !important;border-bottom:2px solid transparent !important;
  padding:10px 18px !important;background:transparent !important;}
.step-tabs > .tab-nav button:hover:not(:disabled){color:var(--ink) !important;}
.step-tabs > .tab-nav button.selected{color:var(--ink) !important;
  border-bottom:2px solid var(--red) !important;background:transparent !important;}
.step-tabs > .tab-nav button:disabled{opacity:.38 !important;cursor:not-allowed !important;}
.step-tabs > .tabitem{border:none !important;padding:18px 0 0 !important;background:transparent !important;}
/* ---- 版心輸入板：對位十字 ---- */
.plate{position:relative;background:#fff;border:1px solid var(--line);
  padding:26px 30px 22px;margin-top:8px;}
.plate::before,.plate::after,.crossb::before,.crossb::after{
  content:"";position:absolute;width:15px;height:15px;
  background:
    linear-gradient(var(--dim),var(--dim)) center/1px 15px no-repeat,
    linear-gradient(var(--dim),var(--dim)) center/15px 1px no-repeat;}
.plate::before{left:-8px;top:-8px}.plate::after{right:-8px;top:-8px}
/* [reason] 下角十字：elem_classes 掛在 block 本身（.plate 直層），滿版覆蓋後
   偽元素才能以 bottom 落到下角；內層 wrapper 會搶走定位基準，故不用巢狀 div */
.gradio-container .crossb{position:absolute !important;inset:0;pointer-events:none;
  background:none !important;overflow:visible !important;}
.crossb::before{left:-8px;bottom:-8px}.crossb::after{right:-8px;bottom:-8px}
.plate h2{font-family:'Noto Serif TC',serif;font-weight:900;font-size:42px;
  letter-spacing:.03em;color:var(--ink);margin:0 0 6px;line-height:1.3;}
.plate .lede{color:var(--dim);font-size:14.5px;margin-bottom:14px;}
/* ---- 表單元件覆寫 ---- */
textarea,.gradio-container input[type=text]{font-family:'JetBrains Mono',monospace !important;
  font-size:13.5px !important;background:var(--paper) !important;
  white-space:pre-wrap;overflow-wrap:anywhere;}
.gradio-container textarea{overflow-x:hidden !important;}
textarea::placeholder{color:#B5AEA1;}
button.primary{background:var(--red) !important;border:none !important;color:#fff !important;
  font-weight:700 !important;letter-spacing:.18em;font-size:16px !important;
  padding:12px 34px !important;border-radius:0 !important;}
button.primary:hover{background:#A93325 !important}
button.secondary{background:transparent !important;border:1px solid var(--ink) !important;
  color:var(--ink) !important;font-weight:700;letter-spacing:.14em;border-radius:0 !important;}
button:disabled{opacity:.45}
label span{color:var(--ink)}
.gradio-container .checkbox>label{gap:8px}
/* ---- 階段線與明確文字狀態 ---- */
.stages{display:flex;margin-top:26px;font-family:'JetBrains Mono',monospace;
  font-size:12px;letter-spacing:.06em;gap:12px;}
.stage{flex:1;padding:10px 0 0;border-top:2px solid var(--line);
  color:var(--dim);min-width:0;}
.stage .state{display:block;margin-top:5px;font-family:'Noto Sans TC',sans-serif;}
.stage .qty{display:block;margin-top:5px;font-size:11px;letter-spacing:0;}
.stage.done{border-top-color:var(--ink);color:var(--ink)}
.stage.doing{border-top-color:var(--red);color:var(--red)}
.stage.fail,.stage.warn{border-top-color:var(--red);color:var(--red)}
.stage.skip{border-top-style:dashed;}
/* [reason] 失敗態＝校訂紅圈（世界最高工藝記號），非裸 ✗ */
.markcircle{display:inline-block;width:13px;height:13px;border:2.5px solid var(--red);
  border-radius:50% !important;vertical-align:-2px;}
.stagemsg{margin-top:12px;font-family:'JetBrains Mono',monospace;font-size:11.5px;
  letter-spacing:.06em;color:var(--dim);min-height:18px;white-space:pre-wrap;}
.stagemsg b{color:var(--red)}
/* ---- 書目卡（第 3 頁：總覽＋等寬晶片格線） ---- */
.books{margin-top:4px;border-top:1px solid var(--line);}
.book{display:flex;flex-direction:column;gap:10px;padding:14px 12px;
  border-bottom:1px solid var(--line);}
.book-head{display:flex;align-items:baseline;justify-content:space-between;
  gap:8px 16px;flex-wrap:wrap;}
.book .t{font-family:'Noto Serif TC',serif;font-weight:600;font-size:18px;}
.book .m{font-family:'JetBrains Mono',monospace;font-size:12px;letter-spacing:.06em;
  color:var(--dim);font-variant-numeric:tabular-nums;}
.book .m b{color:var(--red)}
.vol-chips{display:grid;grid-template-columns:repeat(auto-fill,minmax(112px,1fr));gap:6px;}
.vol-chip{display:flex;align-items:baseline;justify-content:space-between;gap:6px;
  padding:4px 8px;border:1px solid var(--line);background:var(--paper);
  font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1.4;
  white-space:nowrap;font-variant-numeric:tabular-nums;}
.vol-chip .vc-l{color:var(--ink);font-weight:500;}
.vol-chip .vc-n{color:var(--dim);}
.status-err{border:1px solid var(--red);color:var(--red);padding:10px 14px;margin-top:14px;
  font-size:13.5px;line-height:1.7;}
.status-warn{border:1px solid var(--red);color:var(--ink);
  padding:10px 14px;margin-top:14px;font-size:13px;line-height:1.8;}
.status-warn .markcircle{width:11px;height:11px;border-width:2px;margin-right:6px;}
/* 書目明暗戲：活動書目最亮、其餘轉暗 */
.book.dim .t,.book.dim .m,.book.dim .vol-chips{opacity:.38;}
.book.active{background:#fff;box-shadow:0 0 0 1px var(--line);}
/* ---- 區間表單與結果（第 2 頁多欄緊湊網格） ---- */
.range-heading{margin:0 0 6px;font-family:'Noto Serif TC',serif;font-size:24px;font-weight:900;}
.range-lede{color:var(--dim);font-size:13.5px;margin:0 0 14px;}
.selection-book{border-top:1px solid var(--line);padding-top:16px;margin-top:16px;}
.sel-head{display:flex;align-items:baseline;justify-content:space-between;
  gap:8px 16px;flex-wrap:wrap;margin-bottom:10px;}
.sel-head h3{font-family:'Noto Serif TC',serif;font-size:20px;font-weight:700;margin:0;}
.sel-head .sel-meta{font-family:'JetBrains Mono',monospace;font-size:12px;
  letter-spacing:.06em;color:var(--dim);font-variant-numeric:tabular-nums;}
.vol-range-bar{align-items:flex-end !important;justify-content:flex-start !important;
  gap:12px !important;flex-wrap:wrap !important;margin-bottom:8px;}
/* [reason] Gradio 5 會將 Row 內 Textbox 包在 .form 內；同步去除 .form 與 .block 外框及內距，
   讓黑線輸入框底緣與「套用冊數」按鈕等高齊平 */
.vol-range-bar > .form,.vol-range-bar > .block{flex:0 1 260px !important;min-width:200px !important;
  padding:0 !important;border:none !important;background:transparent !important;
  box-shadow:none !important;}
.vol-range-bar .block{padding:0 !important;border:none !important;
  background:transparent !important;box-shadow:none !important;}
.vol-range-bar label{margin-bottom:0 !important;}
.vol-range-bar input[type=text],.vol-range-bar textarea{
  height:42px !important;line-height:22px !important;padding:9px 10px !important;
  box-sizing:border-box !important;}
.vol-range-bar button.secondary{flex:0 0 auto !important;min-width:124px !important;
  height:42px !important;padding:0 20px !important;margin:0 !important;
  box-sizing:border-box !important;}
.vol-grid{display:grid !important;grid-template-columns:repeat(auto-fill,minmax(170px,1fr)) !important;
  gap:10px !important;align-items:start !important;}
.vol-grid-scroll{max-height:360px;overflow-y:auto !important;overflow-x:hidden !important;
  padding:4px 8px 4px 4px !important;border:1px solid var(--line);background:var(--paper);}
.vol-cell{min-width:0 !important;padding:0 !important;gap:0 !important;}
.vol-cell .block{padding:8px 10px !important;border:1px solid var(--line) !important;
  background:#fff !important;}
.vol-cell label span{font-size:12.5px !important;font-weight:700 !important;}
.vol-cell .info{font-family:'JetBrains Mono',monospace !important;font-size:11px !important;
  color:var(--dim) !important;}
.vol-single{max-width:340px;}
.selection-summary{padding:14px 0 8px;border-top:1px solid var(--line);margin-top:16px;
  font-family:'JetBrains Mono','Noto Sans TC',sans-serif;font-size:14px;
  font-variant-numeric:tabular-nums;}
.results{margin-top:16px;}
.results-individual{margin-top:10px;}
/* [reason] 防呆隱藏 Gradio File 元件可能出現的移除/清除 X 按鈕 */
.results button[aria-label*="Remove"],.results button[aria-label*="Clear"],
.results .clear-button{display:none !important;}
/* ---- 單獨下載各冊清單與頁內 PDF 預覽（校對毛樣） ---- */
.dl-box{border:1px solid var(--line);background:#fff;margin-top:4px;}
.dl-box + .dl-box{margin-top:14px;}
.dl-head{display:flex;align-items:baseline;justify-content:space-between;gap:8px 16px;
  flex-wrap:wrap;padding:10px 14px;border-bottom:1px solid var(--line);background:var(--paper);}
.dl-head .dl-title{font-family:'Noto Sans TC',sans-serif;font-weight:700;font-size:13.5px;color:var(--ink);}
.dl-head .dl-hint{font-family:'JetBrains Mono','Noto Sans TC',sans-serif;font-size:11.5px;color:var(--dim);}
.dl-row{display:flex;align-items:center;justify-content:space-between;gap:10px 14px;
  flex-wrap:wrap;padding:10px 14px;border-bottom:1px solid var(--line);}
.dl-row:last-of-type{border-bottom:none;}
.dl-row.is-previewing{background:var(--paper);}
.dl-name{flex:1 1 220px;min-width:0;text-align:left;background:none;border:none;padding:2px 0;
  font-family:'Noto Sans TC',sans-serif;font-size:14px;font-weight:500;color:var(--ink);
  text-decoration:none;overflow-wrap:anywhere;cursor:pointer;}
.dl-name:hover{color:var(--red);text-decoration:underline;text-underline-offset:3px;}
.dl-actions{display:flex !important;align-items:center !important;gap:8px;flex-wrap:wrap;flex:0 0 auto;}
.dl-size{font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1;color:var(--dim);
  font-variant-numeric:tabular-nums;margin-right:2px;}
.dl-btn{display:inline-flex !important;align-items:center !important;justify-content:center !important;
  box-sizing:border-box !important;height:34px !important;padding:0 12px !important;margin:0 !important;
  border:1px solid var(--ink) !important;background:transparent !important;color:var(--ink) !important;
  font-family:'Noto Sans TC',sans-serif !important;font-size:12.5px !important;font-weight:700 !important;
  line-height:1 !important;letter-spacing:.06em;vertical-align:middle !important;
  text-decoration:none !important;cursor:pointer;white-space:nowrap;}
.dl-btn:hover:not(:disabled){background:var(--ink) !important;color:#fff !important;}
.dl-btn:disabled{opacity:.38;cursor:not-allowed;}
.dl-btn-preview,.dl-btn-dl{border-color:var(--red) !important;color:var(--red) !important;}
.dl-btn-preview:hover:not(:disabled),.dl-btn-dl:hover:not(:disabled){
  background:var(--red) !important;color:#fff !important;}
.pdf-preview{border-top:2px solid var(--ink);background:var(--paper);}
.pdf-bar{display:flex;align-items:center;justify-content:space-between;gap:8px 12px;
  flex-wrap:wrap;padding:10px 14px;border-bottom:1px solid var(--line);background:#fff;}
.pdf-title{font-family:'Noto Sans TC',sans-serif;font-size:13.5px;font-weight:700;
  color:var(--ink);overflow-wrap:anywhere;}
.pdf-ctrl{display:flex;align-items:center;gap:6px;flex-wrap:wrap;}
.pdf-page{font-family:'JetBrains Mono',monospace;font-size:12px;color:var(--dim);
  padding:0 6px;font-variant-numeric:tabular-nums;}
.pdf-msg{font-family:'JetBrains Mono','Noto Sans TC',sans-serif;font-size:12px;
  color:var(--dim);padding:8px 14px 0;}
.pdf-msg:empty{display:none;}
.pdf-msg.is-err{color:var(--red);}
.pdf-stage{padding:12px;display:flex;justify-content:center;overflow-x:auto;}
.pdf-stage canvas{display:block;max-width:100%;height:auto !important;
  border:1px solid var(--line);background:#fff;}
.failbox{border:1px solid var(--red);padding:12px 16px;margin-top:14px;
  font-family:'JetBrains Mono',monospace;font-size:12px;line-height:1.9;color:var(--red);}
.sitefoot{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;
  border-top:1px solid var(--line);margin-top:44px;padding:14px 4px 26px;
  color:var(--dim);font-family:'JetBrains Mono',monospace;font-size:11px;letter-spacing:.08em;}
@media (max-width:640px){
  .plate h2{font-size:26px}
  .stages{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px 12px;}
  .masthead .tokens{width:100%}
  .step-tabs > .tab-nav button{padding:8px 10px !important;font-size:12px !important;}
  .vol-chips{grid-template-columns:repeat(2,minmax(0,1fr));}
  .vol-grid{grid-template-columns:repeat(2,minmax(0,1fr)) !important;}
  .vol-range-bar > .form,.vol-range-bar > .block,.vol-range-bar button.secondary{flex:1 1 100% !important;}
  .dl-row{padding:10px 12px;}
  .dl-actions{width:100%;justify-content:flex-end;}
  .dl-btn{height:36px !important;padding:0 12px !important;}
  .pdf-stage{padding:8px;}
}
"""

STAGES = ["爬取", "合併", "簡轉繁", "DOCX", "PDF"]
STAGE_LABEL = {"pending": "等待中", "doing": "處理中", "done": "已完成",
               "warn": "部分失敗", "fail": "失敗", "skip": "已略過"}

# [reason] pipeline 的 chdir 是程序全域；此鎖保證任何時刻僅一個 run（含取消收尾）在跑
_RUN_LOCK = threading.Lock()
_DISPLAY_S2T = None


def _display_book_name(name: str) -> str:
    """介面顯示用書名簡轉繁（純 OpenCC 詞庫，零 GPU 成本）；不改動內部 book_name 鍵值。"""
    global _DISPLAY_S2T
    if not name:
        return ""
    if _DISPLAY_S2T is None:
        try:
            import opencc
            _DISPLAY_S2T = opencc.OpenCC("s2tw")
        except Exception:
            _DISPLAY_S2T = False
    return _DISPLAY_S2T.convert(name) if _DISPLAY_S2T else name


def _stage_html(states, msg="", qty=""):
    cells = []
    for i, name in enumerate(STAGES):
        st = states[i]
        q = f'<span class="qty">{escape(str(qty[i]))}</span>' if qty and qty.get(i) else ""
        cells.append(f'<div class="stage {st}">{name}<span class="state">{STAGE_LABEL[st]}</span>{q}</div>')
    msg_html = f'<div class="stagemsg" role="status" aria-live="polite">{escape(str(msg))}</div>'
    return f'<div class="stages">{"".join(cells)}</div>{msg_html}'


def _empty_states():
    return ["pending"] * len(STAGES)


def _status_html(errs=None, warn=None):
    def _flat(items):
        if isinstance(items, str):
            return escape(items)
        return "<br>".join(escape(str(i)) for i in items)
    if errs:
        return f'<div class="status-err"><span class="markcircle"></span> {_flat(errs)}</div>'
    if warn:
        return f'<div class="status-warn"><span class="markcircle"></span> {_flat(warn)}</div>'
    return ""


def _books_html(books, active=None, jobs=None):
    """書目卡列（第 3 頁）。active=None＝全部亮；active=書名＝該書最亮、其餘轉暗。
    傳入 jobs 時僅顯示本次選取的冊別與實際選取篇數。"""
    job_map = {j["book"].get("book_id"): j for j in jobs} if jobs is not None else None
    rows = []
    for b in books:
        # [reason] pipeline 的 evt.book 是「書名_卷名」（group_name），前綴比對書名
        name = b["book_name"]
        job = job_map.get(b.get("book_id")) if job_map is not None else None
        if job_map is not None and job is None:
            continue
        lit = active is None or active == name or str(active).startswith(f"{name}_")
        cls = "book active" if lit else "book dim"
        total_vols = len(b["volumes"])
        if job is not None:
            items = []
            for vsel in job["volumes"]:
                vol = next((v for v in b["volumes"] if v["label"] == vsel["label"]), None)
                if not vol:
                    continue
                cnt = sum(vsel["start"] <= num <= vsel["end"] for num, _ in vol["chapters"])
                items.append((vol["label"], cnt))
        else:
            items = [(v["label"], len(v["chapters"])) for v in b["volumes"]]
        total_ch = sum(c for _, c in items)
        if b["kind"] == "multi":
            vol_summary = (f"已選 {len(items)}/{total_vols} 冊"
                           if job is not None and len(items) < total_vols
                           else f"{total_vols} 冊")
            meta = f"多冊 · {vol_summary} · 共 {total_ch} 篇"
        else:
            meta = f"單冊 · 共 {total_ch} 篇"
        chips_html = ""
        if b["kind"] == "multi" and items:
            chips = "".join(
                f'<span class="vol-chip"><span class="vc-l">{escape(lbl)}</span>'
                f'<span class="vc-n">{cnt} 篇</span></span>'
                for lbl, cnt in items
            )
            chips_html = f'<div class="vol-chips">{chips}</div>'
        rows.append(
            f'<div class="{cls}">'
            f'<div class="book-head"><span class="t">{escape(_display_book_name(name))}</span>'
            f'<span class="m">{meta}</span></div>'
            f'{chips_html}</div>'
        )
    return f'<div class="books">{"".join(rows)}</div>' if rows else '<div class="books"></div>'


def _format_file_size(path):
    try:
        sz = os.path.getsize(path)
        return f"{sz / 1048576:.1f} MB" if sz >= 1048576 else f"{max(1, round(sz / 1024))} KB"
    except OSError:
        return ""


def _render_dl_row(path, *, allow_pdf_preview=False):
    name = os.path.basename(path)
    url = f"gradio_api/file={quote(path, safe='/:')}"
    size_str = _format_file_size(path)
    e_name = escape(name, quote=True)
    e_url = escape(url, quote=True)
    size_html = f'<span class="dl-size">{size_str}</span>' if size_str else ""
    if allow_pdf_preview and name.lower().endswith(".pdf"):
        return (
            f'<div class="dl-row">'
            f'<button type="button" class="dl-name dl-name-pdf" '
            f'data-pdf-preview="{e_url}" data-pdf-name="{e_name}">{e_name}</button>'
            f'<div class="dl-actions">{size_html}'
            f'<button type="button" class="dl-btn dl-btn-preview" '
            f'data-pdf-preview="{e_url}" data-pdf-name="{e_name}">預覽</button>'
            f'<a class="dl-btn" href="{e_url}" download="{e_name}">下載</a>'
            f'</div></div>'
        )
    return (
        f'<div class="dl-row">'
        f'<a class="dl-name" href="{e_url}" download="{e_name}">{e_name}</a>'
        f'<div class="dl-actions">{size_html}'
        f'<a class="dl-btn" href="{e_url}" download="{e_name}">下載</a>'
        f'</div></div>'
    )


def _individual_files_html(paths, zip_path=None, file_count=None):
    """成果下載清單（無刪除 X 鈕）：上方打包 ZIP、下方單獨各冊（.pdf 預覽／.docx 直接下載）。"""
    sections = []
    if zip_path:
        z_title = f"打包下載 ZIP（{file_count} 檔）" if file_count else "打包下載 ZIP"
        sections.append(
            f'<div class="dl-box">'
            f'<div class="dl-head"><span class="dl-title">{z_title}</span>'
            f'<span class="dl-hint">一次下載全部檔案</span></div>'
            f'{_render_dl_row(zip_path)}</div>'
        )
    if paths:
        has_pdf = any(os.path.basename(p).lower().endswith(".pdf") for p in paths)
        rows = [_render_dl_row(p, allow_pdf_preview=True) for p in paths]
        hint = "點 .pdf 先預覽 · 點 .docx 直接下載" if has_pdf else "點選檔案直接下載"
        preview_box = (
            '<div class="pdf-preview" data-pdf-box hidden>'
            '<div class="pdf-bar">'
            '<span class="pdf-title" data-pdf-title></span>'
            '<div class="pdf-ctrl">'
            '<button type="button" class="dl-btn" data-pdf-prev disabled>上一頁</button>'
            '<span class="pdf-page" data-pdf-page>—</span>'
            '<button type="button" class="dl-btn" data-pdf-next disabled>下一頁</button>'
            '<a class="dl-btn dl-btn-dl" data-pdf-dl href="#" download>下載 PDF</a>'
            '<button type="button" class="dl-btn" data-pdf-close>關閉</button>'
            '</div></div>'
            '<div class="pdf-msg" data-pdf-msg role="status" aria-live="polite"></div>'
            '<div class="pdf-stage"><canvas data-pdf-canvas></canvas></div>'
            '</div>'
            if has_pdf else ""
        )
        sections.append(
            f'<div class="dl-box">'
            f'<div class="dl-head"><span class="dl-title">單獨下載各冊（{len(paths)} 檔）</span>'
            f'<span class="dl-hint">{hint}</span></div>'
            f'{"".join(rows)}{preview_box}</div>'
        )
    return "".join(sections)


def probe_fn(urls):
    """探測目錄並重置區間／成果；成功自動切至第 2 頁，失敗停留第 1 頁。"""
    reset_file = gr.update(value=None, visible=False)
    reset_html = gr.update(value="", visible=False)
    try:
        books, errors = pipeline.probe_urls(urls)
    except pipeline.ProbeError as e:
        return (_status_html([str(e)]), _books_html([]), gr.update(visible=False),
                None, _stage_html(_empty_states()), reset_file,
                reset_html, uuid.uuid4().hex,
                reset_file, "", "", gr.update(selected="step1"),
                gr.update(interactive=False), gr.update(interactive=False),
                gr.update(interactive=False), reset_html)
    except Exception as e:  # 站點異常等
        return (_status_html([f"探測失敗：{e}"]), _books_html([]),
                gr.update(visible=False), None, _stage_html(_empty_states()),
                reset_file, reset_html, uuid.uuid4().hex,
                reset_file, "", "", gr.update(selected="step1"),
                gr.update(interactive=False), gr.update(interactive=False),
                gr.update(interactive=False), reset_html)

    has_multi = any(b["kind"] == "multi" for b in books)
    warn = _status_html(warn=errors) if errors else ""
    hint = ("多冊書請先確認冊數區間並按「套用冊數」展開篇數。"
            if has_multi else "篇數區間已預填全部；可直接開始轉檔或調整範圍。")
    range_msg = f'{warn}<div class="stagemsg">探測完成：<b>{len(books)}</b> 本書。{hint}</div>'
    return ("", _books_html(books), gr.update(visible=True),
            books, _stage_html(_empty_states()), reset_file,
            reset_html, uuid.uuid4().hex,
            reset_file, range_msg, "", gr.update(selected="step2"),
            gr.update(interactive=True), gr.update(interactive=False),
            gr.update(interactive=not has_multi), reset_html)


def _parse_range(text, lo, hi):
    t = (text or "").strip()
    if not t:
        return lo, hi
    single = re.match(r"^(\d+)$", t)
    if single:
        s = e = int(single.group(1))
    else:
        m = re.match(r"^(\d+)\s*-\s*(\d+)$", t)
        if not m:
            raise ValueError(f"範圍格式錯誤：「{t}」（應為 起始-結束 或單一數字）")
        s, e = int(m.group(1)), int(m.group(2))
    if s < lo or e > hi or s > e:
        raise ValueError(f"範圍「{t}」不在有效區間（{lo}-{hi}）內")
    return s, e


def _rows_of(table):
    """內部選擇資料，不接受使用者編輯書籍欄位。"""
    return list(table) if isinstance(table, (list, tuple)) else []


def _volume_bounds(book):
    numbers = [v["vol"] if v["vol"] is not None else 1 for v in book["volumes"]]
    return min(numbers), max(numbers)


def _volume_selection(book, text):
    """解析冊數區間一次，回傳 (start, end, 所選冊)；套用與執行驗證共用。"""
    start, end = _parse_range(text, *_volume_bounds(book))
    selected = [v for v in book["volumes"]
                if start <= (v["vol"] if v["vol"] is not None else 1) <= end]
    if not selected:
        raise ValueError("冊數範圍內沒有已探測到的冊")
    return start, end, selected


class _UnappliedVolumeError(ValueError):
    """多冊書尚未初次按「套用冊數」展開篇數；摘要區以中性引導呈現而非紅框錯誤。"""


def _apply_volumes(book, text):
    try:
        start, end, selected = _volume_selection(book, text)
        return (f"{start}-{end}", gr.update(visible=True),
                *(gr.update(visible=v in selected) for v in book["volumes"]), "")
    except ValueError as e:
        return (gr.update(), gr.update(), *(gr.update() for _ in book["volumes"]),
                _status_html([str(e)]))


def _selection_rows(books, values):
    """每本書的值為冊數輸入、已套用冊數、各冊篇數；識別資料只取自伺服器。"""
    if not books or len(values) != sum(2 + len(b["volumes"]) for b in books):
        raise ValueError("範圍設定不完整，請重新探測")
    rows, offset = [], 0
    for book in books:
        try:
            raw, applied = values[offset:offset + 2]
            if book["kind"] == "multi" and not (applied or "").strip():
                raise _UnappliedVolumeError("請先按「套用冊數」，再確認各冊篇數")
            start, end, selected = _volume_selection(book, raw)
            if (start, end) != _parse_range(applied, *_volume_bounds(book)):
                raise ValueError("請先按「套用冊數」，再確認各冊篇數")
            for index, vol in enumerate(book["volumes"]):
                if vol not in selected:
                    continue
                try:
                    start, end = _parse_range(values[offset + 2 + index], *vol["range"])
                except ValueError as e:
                    raise ValueError(f'{vol["label"]}：{e}') from e
                count = sum(start <= number <= end for number, _ in vol["chapters"])
                if not count:
                    raise ValueError(f'{vol["label"]}的範圍內沒有已探測到的篇')
                rows.append([str(book["book_id"]), book["book_name"], vol["label"],
                             f"{start}-{end}", str(count)])
        except _UnappliedVolumeError as e:
            raise _UnappliedVolumeError(f'{_display_book_name(book["book_name"])}：{e}') from e
        except ValueError as e:
            raise ValueError(f'{_display_book_name(book["book_name"])}：{e}') from e
        offset += 2 + len(book["volumes"])
    return rows


def _selection_feedback(books, *values):
    try:
        rows = _selection_rows(books, values)
        count = sum(int(row[4]) for row in rows)
        html = (f'<div class="selection-summary">已選 {len({row[0] for row in rows})} 本'
                f'／{len(rows)} 冊／{count} 篇</div>')
        return html, gr.update(interactive=True)
    except _UnappliedVolumeError:
        return ('<div class="selection-summary">請先按「套用冊數」展開各冊篇數範圍後再開始轉檔</div>',
                gr.update(interactive=False))
    except ValueError as e:
        return _status_html([str(e)]), gr.update(interactive=False)


def _selection_summary(books, *values):
    return _selection_feedback(books, *values)[0]


def run_selection(books, s2t, pdf, *values):
    try:
        rows = _selection_rows(books, values)
    except ValueError as e:
        yield (_stage_html(_empty_states(), msg="請確認範圍設定"),
               gr.update(), gr.update(visible=False), "",
               _books_html(books or []), gr.update(),
               gr.update(selected="step2"), gr.update(interactive=True),
               gr.update(interactive=True), gr.update(), _status_html([str(e)]),
               gr.update())
        return
    yield from run_fn(books, rows, s2t, pdf)


def run_fn(books, table, s2t, pdf):
    """開始轉檔：鎖住前兩頁並切至第 3 頁串流進度，結束回傳 zip、單檔清單與失敗清單並解鎖。"""
    if not books:
        yield (_stage_html(_empty_states(), msg="請先探測目錄"), gr.update(),
               gr.update(value="", visible=False), _status_html(["請先探測目錄"]),
               _books_html([]), gr.update(), gr.update(selected="step1"),
               gr.update(interactive=True), gr.update(interactive=False),
               gr.update(interactive=False), "", gr.update(value="", visible=False))
        return
    try:
        jobs = []
        for row in _rows_of(table):
            try:
                book_id = int(str(row[0]).strip())
            except (TypeError, ValueError):
                continue
            book = next((b for b in books if b["book_id"] == book_id), None)
            if not book:
                continue
            label = str(row[2]) if len(row) > 2 else ""
            rng = str(row[3]) if len(row) > 3 else ""
            vol = next((v for v in book["volumes"] if v["label"] == label), None)
            if not vol:
                continue
            lo, hi = vol["range"]
            s, e = _parse_range(rng, lo, hi)
            job = next((j for j in jobs if j["book"] is book), None)
            if job is None:
                job = {"book": book, "volumes": []}
                jobs.append(job)
            job["volumes"].append({"vol": vol["vol"], "label": label, "start": s, "end": e})
        if not jobs:
            raise ValueError("範圍設定沒有對應到任何書目，請重新探測")
    except ValueError as e:
        err_html = _status_html([str(e)])
        yield (_stage_html(_empty_states(), msg=""), gr.update(),
               gr.update(value="", visible=False), err_html,
               _books_html(books), gr.update(), gr.update(),
               gr.update(interactive=True), gr.update(interactive=True),
               gr.update(), err_html, gr.update())
        return

    states = _empty_states()
    skipped = {i for i, enabled in ((2, s2t), (4, pdf)) if not enabled}
    for i in skipped:
        states[i] = "skip"
    failed_states = {}
    current_stage = 0
    qty = {}
    q: queue.Queue = queue.Queue()
    holder = {}
    cancel_event = threading.Event()

    def cb(evt):
        if cancel_event.is_set():
            raise pipeline.PipelineCancelled()
        q.put(evt)

    def worker():
        try:
            # [reason] run-lock 覆蓋含取消收尾的完整生命週期：被取消的任務仍佔鎖，
            # 下一任務等鎖才開跑，杜絕兩任務共用 cwd 的檔案汙染
            with _RUN_LOCK:
                pipeline._check_cancel(cancel_event.is_set)
                with tempfile.TemporaryDirectory(prefix="scraper_web_") as workdir:
                    result = pipeline.run_pipeline(
                        jobs, s2t=bool(s2t), want_pdf=bool(pdf), progress=cb,
                        cancel=cancel_event.is_set, workdir=workdir)
                    pipeline._check_cancel(cancel_event.is_set)
                    if result.get("zip"):
                        # 先交給 Gradio 管理下載檔，再刪除 worker 中間檔。
                        cached = result_file.move_resource_to_block_cache(result["zip"])
                        if not cached or not os.path.isfile(cached):
                            raise RuntimeError("下載檔移交快取失敗")
                        os.utime(cached, None)
                        result["zip"] = cached
                    cached_paths = []
                    for path in result.get("paths") or []:
                        cached_p = individual_files.move_resource_to_block_cache(path)
                        if not cached_p or not os.path.isfile(cached_p):
                            raise RuntimeError("單獨下載檔移交快取失敗")
                        os.utime(cached_p, None)
                        cached_paths.append(cached_p)
                    result["paths"] = cached_paths
                    holder["result"] = result
        except Exception as e:  # 模型載入失敗、記憶體不足等
            holder["error"] = e
        finally:
            q.put(None)

    threading.Thread(target=worker, daemon=True).start()

    first_event = True
    try:
        while True:
            evt = q.get()
            if evt is None:
                break
            st, i = evt.get("state"), evt.get("stage", 0)
            current_stage = i
            if st in ("warn", "fail"):
                failed_states[i] = st
            if st in ("doing", "done", "warn", "fail"):
                states[i] = "skip" if i in skipped else failed_states.get(i, st)
            if evt.get("qty") is not None:
                qty[i] = evt["qty"]
            msg = evt.get("msg", "")
            # 爬取階段全體皆動；逐冊階段以 evt.book 點亮活動書目
            cur_books = _books_html(books, active=(evt.get("book") if i >= 2 else None), jobs=jobs)
            if first_event:
                first_event = False
                yield (_stage_html(states, msg=msg, qty=qty),
                       gr.update(value=None, visible=False),
                       gr.update(value="", visible=False), "", cur_books,
                       gr.update(value=None, visible=False),
                       gr.update(selected="step3"), gr.update(interactive=False),
                       gr.update(interactive=False), gr.update(interactive=True), "",
                       gr.update(value="", visible=False))
            else:
                yield (_stage_html(states, msg=msg, qty=qty),
                       gr.update(), gr.update(), "", cur_books, gr.update(),
                       gr.update(), gr.update(), gr.update(), gr.update(), gr.update(),
                       gr.update())
    finally:
        # 使用者關頁/重整關閉 generator：通知 worker 盡快收尾退出
        cancel_event.set()

    err = holder.get("error")
    if err is not None:
        if isinstance(err, pipeline.PipelineCancelled):
            yield (_stage_html(_empty_states(), msg="已取消"), gr.update(),
                   gr.update(value="", visible=False), "",
                   _books_html(books, jobs=jobs), gr.update(),
                   gr.update(selected="step3"), gr.update(interactive=True),
                   gr.update(interactive=True), gr.update(interactive=True), "",
                   gr.update())
            return
        states[current_stage] = "fail"
        yield (_stage_html(states, msg=f"執行失敗：{err}"), gr.update(),
               gr.update(value="", visible=False), _status_html([f"執行失敗：{err}"]),
               _books_html(books, jobs=jobs), gr.update(),
               gr.update(selected="step3"), gr.update(interactive=True),
               gr.update(interactive=True), gr.update(interactive=True), "",
               gr.update())
        return

    r = holder.get("result") or {}
    fails = r.get("failures") or []
    files = r.get("files") or []
    indiv_paths = r.get("paths") or []
    tail = f' —— 耗時 {r.get("elapsed", 0)} 秒' if r.get("elapsed") else ""
    if not files:
        msg = f"沒有產出檔案{tail}，請查看失敗清單後重試"
    elif fails:
        msg = f"部分完成：{len(files)} 個檔案，失敗 {len(fails)} 筆{tail}"
    else:
        msg = f"已完成：{len(files)} 個檔案{tail}"
    if fails:
        states = [s if s != "doing" else "warn" for s in states]
    fail_html = ""
    if fails:
        listing = "<br>".join(escape(str(item)) for item in fails[:30]) + (f"<br>… 共 {len(fails)} 筆" if len(fails) > 30 else "")
        fail_html = (f'<div class="failbox"><span class="markcircle"></span> '
                     f'失敗清單（可切回「01 貼上網址」重貼這些網址重試）：<br>{listing}</div>')
    # [reason] result_file 與 individual_files 維持隱藏僅作快取與到期清理載體；
    # 實際下載清單統一由無 X 鈕的 individual_html 以「校對毛樣」樣式呈現
    file_update = gr.update(value=r.get("zip"), visible=False)
    indiv_update = gr.update(value=indiv_paths or None, visible=False)
    indiv_html_update = gr.update(
        value=_individual_files_html(indiv_paths, zip_path=r.get("zip"), file_count=len(files)),
        visible=bool(r.get("zip") or indiv_paths),
    )
    yield (_stage_html(states, msg=msg, qty=qty), file_update,
           gr.update(value=fail_html, visible=bool(fail_html)), "",
           _books_html(books, jobs=jobs), indiv_update,
           gr.update(selected="step3"), gr.update(interactive=True),
           gr.update(interactive=True), gr.update(interactive=True), "",
           indiv_html_update)


# [reason] 視覺方向「校對毛樣」為紙白：移除 Gradio 依系統偏好加上的 .dark，
# 並註冊單次委派監聽器提供 PDF.js 頁內預覽（繞過 Gradio attachment 標頭）
FORCE_LIGHT_JS = """() => {
  const f = () => {
    document.body.classList.remove('dark');
    document.documentElement.classList.remove('dark');
  };
  f();
  new MutationObserver(f).observe(document.body, {attributes: true, attributeFilter: ['class']});

  if (window.__pdfPreviewInit) return;
  window.__pdfPreviewInit = true;
  const PDFJS_CDN = 'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/';
  let pdfjsPromise = null;
  let doc = null, pageNum = 1, renderTask = null, seq = 0, activeBox = null;

  const loadPdfJs = () => {
    if (!pdfjsPromise) {
      pdfjsPromise = Promise.all([
        import(PDFJS_CDN + 'build/pdf.min.mjs'),
        fetch(PDFJS_CDN + 'build/pdf.worker.min.mjs').then(r => {
          if (!r.ok) throw new Error('worker HTTP ' + r.status);
          return r.blob();
        }),
      ]).then(([lib, workerBlob]) => {
        lib.GlobalWorkerOptions.workerSrc = URL.createObjectURL(
          new Blob([workerBlob], {type: 'application/javascript'})
        );
        return lib;
      }).catch(err => { pdfjsPromise = null; throw err; });
    }
    return pdfjsPromise;
  };

  const renderPage = async (box, num, mySeq) => {
    if (!doc || mySeq !== seq) return;
    const canvas = box.querySelector('[data-pdf-canvas]');
    const stage = canvas.parentElement;
    const pageEl = box.querySelector('[data-pdf-page]');
    const prevBtn = box.querySelector('[data-pdf-prev]');
    const nextBtn = box.querySelector('[data-pdf-next]');
    const msgEl = box.querySelector('[data-pdf-msg]');
    if (renderTask) { try { renderTask.cancel(); } catch (_) {} renderTask = null; }
    pageNum = num;
    pageEl.textContent = '第 ' + num + ' / ' + doc.numPages + ' 頁';
    prevBtn.disabled = num <= 1;
    nextBtn.disabled = num >= doc.numPages;
    const page = await doc.getPage(num);
    if (mySeq !== seq) return;
    const baseVp = page.getViewport({scale: 1});
    const availW = Math.max(260, (stage.clientWidth || 320) - 24);
    const cssScale = Math.min(availW / baseVp.width, 1.8);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const vp = page.getViewport({scale: cssScale * dpr});
    canvas.width = Math.floor(vp.width);
    canvas.height = Math.floor(vp.height);
    canvas.style.width = Math.floor(baseVp.width * cssScale) + 'px';
    const ctx = canvas.getContext('2d');
    renderTask = page.render({canvasContext: ctx, viewport: vp});
    try {
      await renderTask.promise;
      if (mySeq === seq) { msgEl.textContent = ''; msgEl.classList.remove('is-err'); }
    } catch (e) {
      if (e && e.name !== 'RenderingCancelledException' && mySeq === seq) {
        msgEl.textContent = '頁面渲染失敗，請點右上角「下載 PDF」取得檔案。';
        msgEl.classList.add('is-err');
      }
    }
  };

  const clearPdfState = () => {
    if (renderTask) { try { renderTask.cancel(); } catch (_) {} renderTask = null; }
    if (doc) { try { doc.destroy(); } catch (_) {} doc = null; }
  };

  const closePreview = () => {
    seq++;
    clearPdfState();
    if (activeBox) {
      activeBox.hidden = true;
      const dlBox = activeBox.closest('.dl-box');
      if (dlBox) dlBox.querySelectorAll('.dl-row.is-previewing').forEach(r => r.classList.remove('is-previewing'));
      activeBox = null;
    }
  };

  document.addEventListener('click', async (ev) => {
    const trigger = ev.target.closest('[data-pdf-preview]');
    if (trigger) {
      const url = trigger.getAttribute('data-pdf-preview') || '';
      const name = trigger.getAttribute('data-pdf-name') || '預覽.pdf';
      if (!url.startsWith('gradio_api/file=')) return;
      const dlBox = trigger.closest('.dl-box');
      const box = dlBox && dlBox.querySelector('[data-pdf-box]');
      if (!box) return;
      const mySeq = ++seq;
      clearPdfState();
      dlBox.querySelectorAll('.dl-row.is-previewing').forEach(r => r.classList.remove('is-previewing'));
      const row = trigger.closest('.dl-row');
      if (row) row.classList.add('is-previewing');
      activeBox = box;
      box.hidden = false;
      box.querySelector('[data-pdf-title]').textContent = name;
      const dl = box.querySelector('[data-pdf-dl]');
      dl.href = url;
      dl.setAttribute('download', name);
      box.querySelector('[data-pdf-page]').textContent = '—';
      box.querySelector('[data-pdf-prev]').disabled = true;
      box.querySelector('[data-pdf-next]').disabled = true;
      const msgEl = box.querySelector('[data-pdf-msg]');
      msgEl.textContent = '載入預覽中…';
      msgEl.classList.remove('is-err');
      box.scrollIntoView({behavior: 'smooth', block: 'nearest'});
      try {
        const [lib, resp] = await Promise.all([loadPdfJs(), fetch(url)]);
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const data = await resp.arrayBuffer();
        if (mySeq !== seq) return;
        doc = await lib.getDocument({
          data,
          cMapUrl: PDFJS_CDN + 'cmaps/',
          cMapPacked: true,
        }).promise;
        if (mySeq !== seq) { doc.destroy(); doc = null; return; }
        await renderPage(box, 1, mySeq);
      } catch (_) {
        if (mySeq === seq) {
          msgEl.textContent = '無法載入預覽（可能離線或連結已過期），請直接點「下載 PDF」。';
          msgEl.classList.add('is-err');
        }
      }
      return;
    }
    if (ev.target.closest('[data-pdf-prev]') && activeBox && doc && pageNum > 1) {
      renderPage(activeBox, pageNum - 1, seq);
      return;
    }
    if (ev.target.closest('[data-pdf-next]') && activeBox && doc && pageNum < doc.numPages) {
      renderPage(activeBox, pageNum + 1, seq);
      return;
    }
    if (ev.target.closest('[data-pdf-close]')) {
      closePreview();
    }
  });
}"""

THEME = gr.themes.Default(primary_hue=gr.themes.colors.red, neutral_hue="stone")


def launch():
    """佇列與伺服器設定；webapp/app.py 與 webapp/hf_app.py 兩入口共用。"""
    demo.queue(default_concurrency_limit=1, max_size=16)
    demo.launch(server_name="0.0.0.0", server_port=int(os.getenv("PORT", "7860")),
                show_api=False, show_error=True)

with gr.Blocks(title="書報爬蟲・線上版", theme=THEME, css=CSS, js=FORCE_LIGHT_JS,
               delete_cache=(60, 3600)) as demo:
    gr.HTML(
        '<div class="masthead">'
        '<div class="brand"><h1>書報爬蟲</h1><span class="sub">線上版</span></div>'
        '<div class="tokens">免費・免註冊 <b>・</b> DOCX / PDF</div>'
        "</div>"
    )

    books_state = gr.State(None)
    probe_revision = gr.State("")

    with gr.Tabs(selected="step1", elem_classes=["step-tabs"]) as tabs:
        with gr.Tab("01 貼上網址", id="step1", interactive=True) as tab_step1:
            with gr.Column(elem_classes=["plate"]):
                gr.HTML('<h2>貼上書籍網址，整本爬成 DOCX / PDF</h2>'
                        '<div class="lede">貼上任一章的網址（可多本書一次多行），自動探測整本書'
                        '章節與冊數，簡轉繁後成書。</div>')
                urls_box = gr.Textbox(
                    label="書籍網址（每行一個）",
                    placeholder="https://ezoe.work/books/3/3061-1.html\nhttps://ezoe.work/books/1/1046-1.html",
                    lines=3, max_lines=8, max_length=MAX_CHARS_INPUT,
                )
                with gr.Row(equal_height=True):
                    # [reason] 兩者僅在探測後的 render 內擔任 input；無明確 interactive 時
                    # Gradio 會把「載入時無 input 角色」的元件渲染成 disabled
                    s2t_opt = gr.Checkbox(value=True, label="簡轉繁", scale=1, interactive=True)
                    pdf_opt = gr.Checkbox(value=True, label="輸出 PDF", scale=1, interactive=True)
                    probe_btn = gr.Button("探測目錄", variant="primary", scale=1)
                gr.HTML("", elem_classes=["crossb"])
            probe_status = gr.HTML(_status_html())

        with gr.Tab("02 設定範圍", id="step2", interactive=False) as tab_step2:
            range_status = gr.HTML()
            with gr.Column(visible=False) as range_panel:
                gr.HTML('<h2 class="range-heading">設定冊與篇的範圍</h2>'
                        '<div class="range-lede">區間已預填全部，可輸入 1-5 或單一數字 1，留空代表全部。'
                        '多冊書請先按「套用冊數」展開各冊篇數後再開始轉檔。</div>')

                @gr.render(inputs=[books_state, probe_revision])
                def selection_form(books, _revision):
                    if not books:
                        return
                    fields, chapter_fields, apply_events = [], [], []
                    for book in books:
                        low, high = _volume_bounds(book)
                        full_range = f"{low}-{high}"
                        with gr.Column(elem_classes=["selection-book"]):
                            count = sum(len(v["chapters"]) for v in book["volumes"])
                            meta = (f'{len(book["volumes"])} 冊 · 共 {count} 篇'
                                    if book["kind"] == "multi" else f"單冊 · 共 {count} 篇")
                            gr.HTML(f'<div class="sel-head"><h3>{escape(_display_book_name(book["book_name"]))}</h3>'
                                    f'<span class="sel-meta">{meta}</span></div>')
                            applied = gr.State(None if book["kind"] == "multi" else full_range)
                            if book["kind"] == "multi":
                                with gr.Row(elem_classes=["vol-range-bar"]):
                                    volume_input = gr.Textbox(
                                        value=full_range, label="冊數區間", lines=1,
                                        scale=0, min_width=220,
                                        info=f"可用 {full_range}，如 1-3 或 1",
                                    )
                                    apply_button = gr.Button(
                                        "套用冊數", variant="secondary", scale=0, min_width=124,
                                    )
                                volume_status = gr.HTML()
                            else:
                                volume_input = gr.State(full_range)
                            fields.extend([volume_input, applied])
                            groups = []
                            if book["kind"] == "multi":
                                grid_classes = (["vol-grid", "vol-grid-scroll"]
                                                if len(book["volumes"]) > 12 else ["vol-grid"])
                                with gr.Column(elem_classes=grid_classes, visible=False) as chapters_wrap:
                                    for vol in book["volumes"]:
                                        with gr.Column(elem_classes=["vol-cell"]) as group:
                                            start, end = vol["range"]
                                            field = gr.Textbox(
                                                value=f"{start}-{end}",
                                                label=f'{vol["label"]} · {len(vol["chapters"])} 篇',
                                                lines=1, info=f"可用 {start}-{end}",
                                            )
                                        groups.append(group)
                                        fields.append(field)
                                        chapter_fields.append(field)
                            else:
                                with gr.Column(elem_classes=["vol-single"]):
                                    for vol in book["volumes"]:
                                        with gr.Column(elem_classes=["vol-cell"]) as group:
                                            start, end = vol["range"]
                                            field = gr.Textbox(
                                                value=f"{start}-{end}",
                                                label=f'篇數區間 · 共 {len(vol["chapters"])} 篇',
                                                lines=1, info=f"可用 {start}-{end}，如 1-5 或 1",
                                            )
                                        groups.append(group)
                                        fields.append(field)
                                        chapter_fields.append(field)
                            if book["kind"] == "multi":
                                apply_events.append((book, apply_button, volume_input,
                                                     [applied, chapters_wrap, *groups, volume_status]))
                    inputs = [books_state, *fields]
                    summary = gr.HTML(_selection_summary(books, *(field.value for field in fields)))
                    for book, button, volume_input, outputs in apply_events:
                        button.click(partial(_apply_volumes, book), inputs=volume_input,
                                     outputs=outputs, api_name=False).then(
                            _selection_feedback, inputs=inputs,
                            outputs=[summary, run_btn], api_name=False)
                        volume_input.input(_selection_feedback, inputs=inputs,
                                           outputs=[summary, run_btn], api_name=False)
                    for field in chapter_fields:
                        field.blur(_selection_feedback, inputs=inputs,
                                   outputs=[summary, run_btn], api_name=False)
                    # 動態元件的 listener 隨本次 render 註冊／移除，重新探測不保留舊欄位。
                    run_btn.click(
                        run_selection, inputs=[books_state, s2t_opt, pdf_opt, *fields],
                        outputs=[stage_html, result_file, fail_html, run_status, books_html,
                                 individual_files, tabs, tab_step1, tab_step2, tab_step3,
                                 range_status, individual_html],
                        api_name="run_selection",
                    )

                with gr.Row():
                    run_btn = gr.Button("開始轉檔", variant="primary", interactive=False)
            range_panel.visible = False

        with gr.Tab("03 轉檔與下載", id="step3", interactive=False) as tab_step3:
            books_html = gr.HTML(_books_html([]))
            stage_html = gr.HTML(_stage_html(_empty_states()))
            run_status = gr.HTML()
            result_file = gr.File(
                visible=False, interactive=False,
                label="打包下載（.zip）", elem_classes=["results"],
            )
            individual_files = gr.File(
                visible=False, interactive=False, file_count="multiple",
            )
            individual_html = gr.HTML(
                visible=False, elem_classes=["results", "results-individual"],
            )
            fail_html = gr.HTML(visible=False)

    gr.HTML(
        '<div class="sitefoot">'
        "<span>內容版權屬原權利人</span>"
        "<span>免費層：閒置後首次使用需等待喚醒 ・ 任務逐一排隊處理</span>"
        + ("<span>簡轉繁使用 ZeroGPU，可能排隊或受每日 GPU 額度限制</span>"
           if getattr(pipeline._converter, "uses_zero_gpu", False) else "")
        + "<span>下載檔保留 1 小時；已下載的檔案不受影響</span>"
        "</div>"
    )

    probe_btn.click(
        probe_fn,
        inputs=[urls_box],
        outputs=[probe_status, books_html, range_panel, books_state, stage_html,
                 result_file, fail_html, probe_revision, individual_files,
                 range_status, run_status, tabs, tab_step2, tab_step3, run_btn,
                 individual_html],
    )

if __name__ == "__main__":
    launch()

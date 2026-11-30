import os
import sys
import re
import json
import subprocess
import urllib.parse
import requests
from bs4 import BeautifulSoup
from ui import ok, err, warn, info, plain, banner, panel, debug, console, select, text, url_input, Choice, set_verbose
from rich.table import Table
from rich import box

CONFIG_FILE = "config.json"

class TaskAbort(Exception):
    """任務流程中使用者按 ESC / Ctrl-C 中止，返回主選單"""
DEFAULT_CONFIG = {
    "default_mode": "2",                  # 1: scrape, 2: scrape+convert
    "default_crawl_multi_volume": "n",    # y / n
    "convert_to_traditional": True,       # True: 繁體, False: 保持原文
    "automation_mode": "1",               # 1: 互動確認模式, 2: 全自動一鍵模式
    "crawler_concurrency": 3,             # 併發執行緒數
    "verbose_mode": False                 # 詳細輸出模式
}

def clear_screen():
    """清除終端畫面，保持在單一畫面切換"""
    os.system('cls' if os.name == 'nt' else 'clear')

def load_config():
    """載入設定檔，若不存在或損壞則使用預設值"""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                config = DEFAULT_CONFIG.copy()
                config.update(data)
                return config
        except Exception:
            pass
    return DEFAULT_CONFIG.copy()

def save_config(config):
    """保存設定檔"""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
        return True
    except Exception as e:
        err(f"保存設定檔失敗: {e}")
        return False

def parse_range(range_str):
    """解析區間字串，如 '1-10' 或單一數字 '1'。若輸入不符則拋出 ValueError"""
    s = range_str.strip()
    single = re.match(r'^(\d+)$', s)
    if single:
        start = end = int(single.group(1))
    else:
        match = re.match(r'^(\d+)\s*-\s*(\d+)$', s)
        if not match:
            raise ValueError("格式錯誤，請輸入 '起始-結束' 或單一數字（例如: 1-10 或 1）")
        start = int(match.group(1))
        end = int(match.group(2))
    if start > end or start < 1:
        raise ValueError("區間數值不合法（起始需 >= 1 且 <= 結束）")
    return start, end

def prompt_range_with_default(prompt_msg, default_range=None, allow_apply_all=False, apply_all_hint="A: 套用後續所有"):
    """
    提示輸入區間，若有 default_range (tuple: (start, end))，直接按 Enter 採用。
    若 allow_apply_all 為 True，使用者輸入 'a' 或 'A' 時返回 (default_range, True) 表示觸發後續全套用。
    返回: (range_tuple, apply_all_flag)
    """
    default_str = f"{default_range[0]}-{default_range[1]}" if default_range else None
    hint_parts = []
    if default_str:
        hint_parts.append(f"預設: {default_str}")
        hint_parts.append("Enter 採用")
    if allow_apply_all:
        hint_parts.append(apply_all_hint)
    
    hint_text = f" ({'，'.join(hint_parts)})" if hint_parts else " (格式: 起始-結束 或單一數字，例如 1-10 或 1)"

    while True:
        user_input = text(f"{prompt_msg}{hint_text}")
        if user_input is None:
            raise TaskAbort  # ESC / Ctrl-C 中止，返回主選單

        if allow_apply_all and user_input.lower() in ('a', 'all'):
            if default_range:
                info(f"已啟用「套用後續所有」：當前採用預設 {default_str}，後續項目將自動採納！")
                return default_range, True
            else:
                err("無系統預設區間可套用，請手動輸入區間。")
                continue

        if not user_input:
            if default_range:
                return default_range, False
            else:
                err("無預設區間，請依照 '起始-結束' 格式輸入。")
                continue

        try:
            return parse_range(user_input), False
        except ValueError as e:
            err(f"{e}，請重新輸入。")

# ==================== HTML 目錄探測與解析 ====================

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

def detect_single_book_chapters(book_base_url, book_id, session=None):
    """探測單冊書籍的所有章節。回傳 (min_ch, max_ch, all_urls) 或 None"""
    try:
        resp = (session or requests).get(book_base_url, headers=HEADERS, timeout=10)
        resp.encoding = 'utf-8'
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, 'html.parser')
        pattern = rf'/{book_id}-(\d+)\.html$'
        chapters = []
        url_map = {}
        for a in soup.find_all('a', href=True):
            full_url = urllib.parse.urljoin(book_base_url, a['href'].strip())
            m = re.search(pattern, full_url)
            if m:
                ch = int(m.group(1))
                if ch not in url_map:
                    chapters.append(ch)
                    url_map[ch] = full_url
        if chapters:
            chapters.sort()
            sorted_urls = [url_map[c] for c in chapters]
            return min(chapters), max(chapters), sorted_urls
    except Exception:
        pass
    return None

def detect_multi_book_volumes(book_base_url, book_id, session=None):
    """探測多冊書籍共有哪幾冊。回傳 (min_vol, max_vol, vol_list) 或 None"""
    try:
        resp = (session or requests).get(book_base_url, headers=HEADERS, timeout=10)
        resp.encoding = 'utf-8'
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, 'html.parser')
        pattern = rf'/{book_id}-(\d+)\.html$'
        volumes = set()
        for a in soup.find_all('a', href=True):
            full_url = urllib.parse.urljoin(book_base_url, a['href'].strip())
            m = re.search(pattern, full_url)
            if m:
                volumes.add(int(m.group(1)))
        if volumes:
            vol_list = sorted(list(volumes))
            return min(vol_list), max(vol_list), vol_list
    except Exception:
        pass
    return None

def detect_volume_chapters(vol_url, book_id, vol, session=None):
    """探測某分冊頁面的所有篇章。回傳 (min_ch, max_ch, all_urls) 或 None"""
    try:
        resp = (session or requests).get(vol_url, headers=HEADERS, timeout=10)
        resp.encoding = 'utf-8'
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, 'html.parser')
        pattern = rf'/{book_id}-{vol}-(\d+)\.html$'
        chapters = []
        url_map = {}
        for a in soup.find_all('a', href=True):
            full_url = urllib.parse.urljoin(vol_url, a['href'].strip())
            m = re.search(pattern, full_url)
            if m:
                ch = int(m.group(1))
                if ch not in url_map:
                    chapters.append(ch)
                    url_map[ch] = full_url
        if chapters:
            chapters.sort()
            sorted_urls = [url_map[c] for c in chapters]
            return min(chapters), max(chapters), sorted_urls
    except Exception:
        pass
    return None

def is_volume_page(url, book_id, vol, session=None):
    """判斷二級網址（書號-冊.html）頁面是否為多冊書的分冊頁。

    頁內含三級連結（書號-冊-篇.html）即為分冊頁，回傳 True，否則 False。
    頁面請求失敗時拋 requests.RequestException，由呼叫端決定失敗語意，
    不與「頁內無三級連結」混同。每個二級網址的探測固定多這一次請求
    （真正的單冊書也是）。
    """
    resp = (session or requests).get(url, headers=HEADERS, timeout=10)
    resp.encoding = 'utf-8'
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, 'html.parser')
    pattern = rf'/{book_id}-{vol}-(\d+)\.html$'
    for a in soup.find_all('a', href=True):
        full_url = urllib.parse.urljoin(url, a['href'].strip())
        if re.search(pattern, full_url):
            return True
    return False

# ==================== 互動設定處理 ====================

def process_single_book(url, config, force_auto=False, is_last_book=False):
    """
    處理單一本書的設定並返回 (章節 URL 清單, 是否觸發後續書籍全自動)
    """
    url = url.strip()
    if not url:
        return [], False

    m_multi = re.search(r'^(https?://.*?/books/\d+/(\d+))-(\d+)-(\d+)\.html$', url)
    m_single = re.search(r'^(https?://.*?/books/\d+/(\d+))-(\d+)\.html$', url)

    if not m_multi and not m_single:
        warn(f"網址格式無法識別：{url}，跳過。")
        return [], False

    is_full_auto = force_auto or (config.get("automation_mode") == "2")
    def_multi_vol = config.get("default_crawl_multi_volume", "n").lower()
    trigger_apply_all_books = False

    base_prefix = book_id = current_vol = None
    if m_multi:
        base_prefix = m_multi.group(1)
        book_id = m_multi.group(2)
        current_vol = int(m_multi.group(3))
    elif m_single:
        base_prefix = m_single.group(1)
        book_id = m_single.group(2)
        # 二級網址可能是多冊書的分冊頁：頁內含三級連結（書號-冊-篇）即為分冊
        try:
            vol_page = is_volume_page(url, int(book_id), int(m_single.group(3)))
        except requests.RequestException:
            warn(f"分冊頁探測失敗：{url}，跳過。")
            return [], False
        if vol_page:
            current_vol = int(m_single.group(3))

    if current_vol is not None:
        book_base_url = f"{base_prefix}.html"

        info(f"書號: {book_id} (偵測為多冊結構)")

        if is_full_auto:
            crawl_all_volumes = (def_multi_vol == 'y')
            vol_choice_text = "爬取多冊" if crawl_all_volumes else "僅爬當前冊"
            info(f"[自動] 依偏好設定預設：{vol_choice_text}")
        else:
            vol_choices = [
                Choice("爬取多冊 (y)", value="y"),
                Choice("僅爬當前冊 (n)", value="n"),
            ]
            if not is_last_book:
                vol_choices.append(Choice("A: 採用並套用後續所有書", value="a"))
            user_choice = select(
                f"是否要爬取多冊？(預設: {def_multi_vol.upper()})",
                vol_choices, default=def_multi_vol if def_multi_vol in ('y', 'n') else "n",
            )
            if user_choice is None:
                raise TaskAbort  # ESC 中止，返回主選單

            if user_choice.lower() in ('a', 'all') and not is_last_book:
                info("已啟用「套用到後面所有」：當前及後續書籍將全自動採用預設值！")
                trigger_apply_all_books = True
                is_full_auto = True
                crawl_all_volumes = (def_multi_vol == 'y')
            elif not user_choice:
                crawl_all_volumes = (def_multi_vol == 'y')
            else:
                crawl_all_volumes = (user_choice.lower() == 'y')

        book_urls = []
        if crawl_all_volumes:
            info("正在自動探測本書冊數區間...")
            with console.status("探測中...", spinner="dots"):
                vol_detected = detect_multi_book_volumes(book_base_url, book_id)
            default_vol_range = (vol_detected[0], vol_detected[1]) if vol_detected else None

            if is_full_auto and default_vol_range:
                vol_start, vol_end = default_vol_range
                info(f"[自動] 探測到共 {len(vol_detected[2])} 冊，已自動採納冊數區間: {vol_start}-{vol_end}")
            else:
                if default_vol_range:
                    info(f"[系統偵測] 本書共有 {len(vol_detected[2])} 冊（區間: {default_vol_range[0]}-{default_vol_range[1]}）")
                # 冊數區間也可按 A 觸發後續書籍全自動
                allow_a = not is_last_book and not is_full_auto
                vol_res, apply_books = prompt_range_with_default(
                    "請輸入冊數區間", default_vol_range,
                    allow_apply_all=allow_a, apply_all_hint="A: 採納並套用後續所有書"
                )
                vol_start, vol_end = vol_res
                if apply_books:
                    trigger_apply_all_books = True
                    is_full_auto = True

            apply_all_volumes = is_full_auto
            for v in range(vol_start, vol_end + 1):
                vol_url = f"{base_prefix}-{v}.html"
                with console.status("探測中...", spinner="dots"):
                    ch_detected = detect_volume_chapters(vol_url, book_id, v)
                default_ch_range = (ch_detected[0], ch_detected[1]) if ch_detected else None

                if apply_all_volumes and default_ch_range:
                    ch_start, ch_end = default_ch_range
                    info(f"[自動] 第 {v} 冊共 {len(ch_detected[2])} 篇，已自動採納篇數區間: {ch_start}-{ch_end}")
                else:
                    if default_ch_range:
                        info(f"[系統偵測] 第 {v} 冊共 {len(ch_detected[2])} 篇（區間: {default_ch_range[0]}-{default_ch_range[1]}）")
                    # 分冊按 A：套用該書後續所有分冊
                    ch_res, apply_vols = prompt_range_with_default(
                        f"請輸入第 {v} 冊篇數區間", default_ch_range,
                        allow_apply_all=(v < vol_end), apply_all_hint="A: 套用後續所有冊"
                    )
                    ch_start, ch_end = ch_res
                    if apply_vols:
                        apply_all_volumes = True

                for c in range(ch_start, ch_end + 1):
                    book_urls.append(f"{base_prefix}-{v}-{c}.html")
        else:
            vol_url = f"{base_prefix}-{current_vol}.html"
            with console.status("探測中...", spinner="dots"):
                ch_detected = detect_volume_chapters(vol_url, book_id, current_vol)
            default_ch_range = (ch_detected[0], ch_detected[1]) if ch_detected else None

            if is_full_auto and default_ch_range:
                ch_start, ch_end = default_ch_range
                info(f"[自動] 第 {current_vol} 冊共 {len(ch_detected[2])} 篇，已自動採納篇數區間: {ch_start}-{ch_end}")
            else:
                if default_ch_range:
                    info(f"[系統偵測] 第 {current_vol} 冊共 {len(ch_detected[2])} 篇（區間: {default_ch_range[0]}-{default_ch_range[1]}）")
                allow_a = not is_last_book and not is_full_auto
                ch_res, apply_books = prompt_range_with_default(
                    f"請輸入第 {current_vol} 冊篇數區間", default_ch_range,
                    allow_apply_all=allow_a, apply_all_hint="A: 採納並套用後續所有書"
                )
                ch_start, ch_end = ch_res
                if apply_books:
                    trigger_apply_all_books = True

            for c in range(ch_start, ch_end + 1):
                book_urls.append(f"{base_prefix}-{current_vol}-{c}.html")

        return book_urls, trigger_apply_all_books

    else:
        # 單冊結構
        book_base_url = f"{base_prefix}.html"

        info(f"書號: {book_id} (偵測為單冊結構)")
        info("正在自動探測本書章節區間...")
        with console.status("探測中...", spinner="dots"):
            single_detected = detect_single_book_chapters(book_base_url, book_id)
        default_ch_range = (single_detected[0], single_detected[1]) if single_detected else None

        if is_full_auto and default_ch_range:
            ch_start, ch_end = default_ch_range
            info(f"[自動] 本書共 {len(single_detected[2])} 篇，已自動採納篇數區間: {ch_start}-{ch_end}")
        else:
            if default_ch_range:
                info(f"[系統偵測] 本書共 {len(single_detected[2])} 篇（區間: {default_ch_range[0]}-{default_ch_range[1]}）")
            allow_a = not is_last_book and not is_full_auto
            ch_res, apply_books = prompt_range_with_default(
                "請輸入篇數區間", default_ch_range,
                allow_apply_all=allow_a, apply_all_hint="A: 採納並套用後續所有書"
            )
            ch_start, ch_end = ch_res
            if apply_books:
                trigger_apply_all_books = True

        book_urls = [f"{base_prefix}-{c}.html" for c in range(ch_start, ch_end + 1)]
        return book_urls, trigger_apply_all_books

def run_task(config):
    """執行爬取或轉換任務流程"""
    clear_screen()
    banner("開始新任務")
    raw = url_input(
        "請輸入或貼上書本第一篇網址（可多行）：\n"
        "Enter 結束｜Ctrl+Enter 手動換行｜ESC 返回主選單\n"
    )
    if raw is None:
        warn("已取消任務，返回主選單。")
        raise TaskAbort
    book_lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not book_lines:
        warn("未輸入任何網址，返回主選單。")
        raise TaskAbort

    total_urls = []
    apply_all_books = False
    for idx, raw_url in enumerate(book_lines, 1):
        banner(f"設定第 {idx}/{len(book_lines)} 本書")
        is_last = (idx == len(book_lines))
        urls, triggered = process_single_book(raw_url, config, force_auto=apply_all_books, is_last_book=is_last)
        total_urls.extend(urls)
        if triggered:
            apply_all_books = True

    if not total_urls:
        err("未生成任何有效網址，放棄執行。")
        return

    # 運作模式選擇
    def_mode = config.get("default_mode", "2")
    is_full_auto = apply_all_books or (config.get("automation_mode") == "2")

    if is_full_auto:
        mode = def_mode
        mode_text = "爬取並轉換 (2)" if mode == "2" else "僅爬取 (1)"
        info(f"[自動] 依偏好設定採用運作模式: {mode_text}")
    else:
        mode = select(
            "請選擇運作模式：",
            [
                Choice("scrape（僅爬取產生 Markdown）", value="1"),
                Choice("scrape+convert（爬取並轉換 DOCX/PDF）", value="2"),
            ],
            default=def_mode,
        )
        if mode is None:
            raise TaskAbort  # ESC 中止，返回主選單
        if mode not in ('1', '2'):
            mode = def_mode

    panel(
        [
            f"網址總數：[bold]{len(total_urls)}[/bold]",
            f"運作模式：{mode_text if is_full_auto else ('爬取並轉換 (2)' if mode == '2' else '僅爬取 (1)')}",
            f"簡轉繁：{'啟用' if config.get('convert_to_traditional', True) else '關閉'}",
            f"詳細輸出：{'開' if config.get('verbose_mode', False) or '--verbose' in sys.argv else '關'}",
        ],
        title="任務摘要",
    )

    # 寫入 urls.txt
    urls_file = "urls.txt"
    with open(urls_file, "w", encoding="utf-8") as f:
        for u in total_urls:
            f.write(u + "\n")

    ok(f"已將 {len(total_urls)} 個網址寫入 {urls_file}。")

    # 設定環境變數傳遞簡轉繁開關與確保 UTF-8 輸出
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["CONVERT_TO_TRADITIONAL"] = "1" if config.get("convert_to_traditional", True) else "0"
    env["SCRAPER_VERBOSE"] = "1" if ("--verbose" in sys.argv or config.get("verbose_mode", False)) else "0"

    python_exe = sys.executable
    if mode == '1':
        info("開始執行：僅爬取產生 Markdown...")
        cmd = [python_exe, "scrape_to_markdown.py", urls_file]
    else:
        info("開始執行：爬取並轉換為 DOCX/PDF...")
        cmd = [python_exe, "main.py"]

    subprocess.call(cmd, env=env)

def settings_menu(config):
    """偏好設定頁面（同畫面切換）"""
    while True:
        clear_screen()
        mode_desc = "爬取並轉換 (2)" if config.get("default_mode") == "2" else "僅爬取 (1)"
        multi_desc = "爬取多冊 (y)" if config.get("default_crawl_multi_volume") == "y" else "僅爬當前冊 (n)"
        trad_desc = "啟用 (轉為繁體)" if config.get("convert_to_traditional", True) else "關閉 (保持原文)"
        auto_desc = "全自動一鍵模式 (2)" if config.get("automation_mode") == "2" else "互動確認模式 (1)"
        verbose_desc = "開" if config.get("verbose_mode", False) else "關"

        banner("偏好設定")
        table = Table(box=box.ROUNDED, border_style="cyan", show_header=False, padding=(0, 2))
        table.add_column(style="bold", justify="right")
        table.add_column()
        table.add_row("預設運作模式", mode_desc)
        table.add_row("多冊爬取偏好", multi_desc)
        table.add_row("簡轉繁開關", trad_desc)
        table.add_row("自動化程度", auto_desc)
        table.add_row("詳細輸出 (verbose)", verbose_desc)
        console.print(table)
        plain()
        choice = select(
            "請選擇欲修改的項目（ESC 返回主選單）：",
            [
                Choice(f"預設運作模式：{mode_desc}", value="1"),
                Choice(f"預設多冊爬取偏好：{multi_desc}", value="2"),
                Choice(f"簡轉繁開關：{trad_desc}", value="3"),
                Choice(f"自動化程度：{auto_desc}", value="4"),
                Choice(f"詳細輸出模式：{verbose_desc}", value="5"),
                Choice("返回主選單", value="0"),
            ],
            default="0",
        )
        if choice in (None, "", "0"):
            break

        if choice == "1":
            val = select(
                "設定預設運作模式：",
                [
                    Choice("scrape（僅爬取產生 Markdown）", value="1"),
                    Choice("scrape+convert（爬取並轉換 DOCX/PDF）", value="2"),
                ],
                default=config.get("default_mode", "2"),
            )
            if val in ("1", "2"):
                config["default_mode"] = val
                save_config(config)

        elif choice == "2":
            val = select(
                "設定預設多冊爬取偏好：",
                [
                    Choice("預設爬取多冊", value="y"),
                    Choice("預設僅爬當前冊", value="n"),
                ],
                default=config.get("default_crawl_multi_volume", "n"),
            )
            if val in ("y", "n"):
                config["default_crawl_multi_volume"] = val
                save_config(config)

        elif choice == "3":
            val = select(
                "設定簡轉繁開關：",
                [
                    Choice("啟用簡轉繁（使用語境 BERT 模型）", value="y"),
                    Choice("關閉簡轉繁（保持簡體/原文，大幅加速轉換）", value="n"),
                ],
                default="y" if config.get("convert_to_traditional", True) else "n",
            )
            if val in ("y", "n"):
                config["convert_to_traditional"] = (val == "y")
                save_config(config)

        elif choice == "4":
            val = select(
                "設定自動化程度：",
                [
                    Choice("互動確認模式（每步顯示預設值，按 Enter 確認或手動修改）", value="1"),
                    Choice("全自動一鍵模式（貼上網址後完全不詢問，直接自動下載轉換）", value="2"),
                ],
                default=config.get("automation_mode", "1"),
            )
            if val in ("1", "2"):
                config["automation_mode"] = val
                save_config(config)

        elif choice == "5":
            # 開關直接切換：即時生效，並影響後續子程序
            config["verbose_mode"] = not config.get("verbose_mode", False)
            set_verbose(config["verbose_mode"])
            save_config(config)

def main():
    config = load_config()
    # --verbose 命令列參數：本次執行覆蓋偏好設定，不寫入 config
    set_verbose("--verbose" in sys.argv or bool(config.get("verbose_mode", False)))

    while True:
        clear_screen()
        banner("書報爬蟲 - 主選單")
        mode_desc = "爬取並轉換 (2)" if config.get("default_mode") == "2" else "僅爬取 (1)"
        auto_desc = "全自動一鍵" if config.get("automation_mode") == "2" else "互動確認"
        verbose_desc = "開" if config.get("verbose_mode", False) else "關"
        plain(f"目前設定：{mode_desc}｜{auto_desc}｜詳細輸出 {verbose_desc}")
        plain()
        choice = select(
            "請選擇功能：",
            [
                Choice("開始新任務（輸入書籍網址）", value="1"),
                Choice("偏好設定（更改預設值與簡轉繁開關）", value="2"),
                Choice("離開程式", value="0"),
            ],
            default="1",
        )
        if choice is None:
            debug("主選單取消（ESC/Ctrl-C），留在主選單")
            continue  # 主選單 ESC 不離開程式

        if choice == "1":
            try:
                run_task(config)
            except TaskAbort:
                continue  # 已中止：跳過完成面板，直接回主選單
            plain()
            panel([f"輸出資料夾：{os.getcwd()}"], title="任務完成")
            while True:
                post = select(
                    "任務結束，請選擇下一步：",
                    [
                        Choice("繼續新任務", value="1"),
                        Choice("開啟輸出資料夾", value="2"),
                        Choice("回到主選單", value="3"),
                        Choice("離開程式", value="0"),
                    ],
                    default="3",
                )
                if post in (None, "", "3"):
                    break  # ESC 視同預設：回到主選單
                if post == "1":
                    try:
                        run_task(config)
                    except TaskAbort:
                        break  # 已中止：回主選單
                    plain()
                    panel([f"輸出資料夾：{os.getcwd()}"], title="任務完成")
                elif post == "2":
                    subprocess.Popen(f'explorer "{os.getcwd()}"')
                elif post == "0":
                    plain("感謝使用，再見！")
                    return 0
        elif choice == "2":
            settings_menu(config)
        elif choice == "0":
            plain("感謝使用，再見！")
            break
        else:
            warn("無效的選項，請重新輸入。")

    return 0

if __name__ == '__main__':
    sys.exit(main())

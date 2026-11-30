import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup, NavigableString
import re
import os
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn, TimeElapsedColumn
from ui import ok, err, warn, info, plain, debug, console

# [reason] 全域首頁書名快取，避免三級結構重複請求首頁
_book_name_cache = {}

def get_default_session(session=None):
    """建立具備瀏覽器偽裝標頭與 429/50x 自動退避重試的 Session"""
    session = session if session is not None else requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7',
    })
    # [reason] 自動退避重試：遇 429 (限流) 或 50x (臨時中斷) 自動延遲重試
    retry_strategy = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        raise_on_status=False
    )
    adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=10, pool_maxsize=10)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session

def fullwidth_to_halfwidth(text):
    """
    將全型英文字母和數字轉換為半型
    """
    result = []
    for char in text:
        code = ord(char)
        # 全型英文字母和數字的範圍是 0xFF01-0xFF5E
        # 對應的半型是 0x0021-0x007E
        if 0xFF01 <= code <= 0xFF5E:
            # 轉換為半型
            result.append(chr(code - 0xFEE0))
        else:
            result.append(char)
    return ''.join(result)

def convert_quotes(text):
    """
    將各種英文引號轉換為中文引號
    "" → 「」
    "" → 「」 (彎引號)
    '' → 『』 (單引號)
    """
    # 處理各種類型的雙引號
    result = []
    in_quote = False
    for i, char in enumerate(text):
        char_code = ord(char)
        
        # ASCII 雙引號 " (U+0022)
        if char_code == 0x0022:
            if in_quote:
                result.append('」')
                in_quote = False
            else:
                result.append('「')
                in_quote = True
        # 左雙引號 " (U+201C)
        elif char_code == 0x201C:
            result.append('「')
        # 右雙引號 " (U+201D)
        elif char_code == 0x201D:
            result.append('」')
        # 左單引號 ' (U+2018)
        elif char_code == 0x2018:
            result.append('『')
        # 右單引號 ' (U+2019)
        elif char_code == 0x2019:
            result.append('』')
        # ASCII 單引號 ' (U+0027)
        elif char_code == 0x0027:
            # 簡單處理：如果前後都是字母，可能是所有格，保留
            if i > 0 and i < len(text) - 1 and text[i-1].isalpha() and text[i+1].isalpha():
                result.append(char)
            else:
                result.append('『' if i == 0 or not text[i-1].isalpha() else '』')
        else:
            result.append(char)
    return ''.join(result)

# [reason] 標題中文數字綱號判斷：排除量詞與成詞素，防止「一個XX」等數量/固定詞被誤切
_CHINESE_NON_ORDINAL_FOLLOWING_CHARS = frozenset(
    # 常見量詞（名量詞、動量詞、度量衡，繁簡）
    "個个位隻只條条種种件處处段面門门部本冊册篇章節节句字樣样類类項项"
    "名座束柄口頭头匹顆颗粒排群幫帮層层步代期次回番遍陣阵場场輪轮棟栋"
    "間间宗款幅具堂雙双副支套臺台把包袋瓶箱盒桶車车輛辆道卷首筆笔點点"
    "尊塊块份串滴片張张縷缕艘"
    # 與小寫數字（尤指「一」）構成固定詞、副詞或連詞之成詞素
    "切般同致生再心體体概律起直齊齐併并向貫贯旦準准時时定統统覽览如"
)

_CHINESE_NUMERAL_PATTERN = re.compile(
    r'^([零〇一二三四五六七八九十百千壹贰貳叁參肆伍陆陸柒捌玖拾佰仟]+)(.*)$'
)

_UPPER_CHINESE_NUMERALS = frozenset("壹贰貳叁參肆伍陆陸柒捌玖拾佰仟")
_SPECIAL_COMPOUND_PREFIXES = ("三一神",)

def format_heading_title(element):
    """格式化標題文字：大綱序號後補全形空格，排除數量詞（如「一個」）與固定詞彙（如「一切」）"""
    raw_text = element.get_text(strip=True) if hasattr(element, 'get_text') else str(element).strip()
    title_text = fullwidth_to_halfwidth(raw_text)

    if title_text.startswith(_SPECIAL_COMPOUND_PREFIXES):
        return title_text

    match = _CHINESE_NUMERAL_PATTERN.match(title_text)
    if not match:
        return title_text

    numeral, remainder = match.group(1), match.group(2)
    if not remainder:
        return title_text

    first_char = remainder[0]

    # 已有空格或標點符號，不重複添加
    if first_char in " \t\u3000、，,。；;：:·-—()（）[]【】":
        return title_text

    # 若為大寫中文數字綱號（如「壹神聖三一」），一律補全形空格
    if any(c in _UPPER_CHINESE_NUMERALS for c in numeral):
        return f"{numeral}　{remainder}"

    # 小寫中文數字：若接量詞或固定片語成詞素，判定非綱號序數，保持原貌
    if first_char in _CHINESE_NON_ORDINAL_FOLLOWING_CHARS:
        return title_text

    # 其餘視為綱號（如「一神聖的啟示」），補全形空格
    return f"{numeral}　{remainder}"

def extract_content_text(container):
    for modal in container.find_all('div', class_='modal'):
        modal.decompose()

    for a_tag in container.find_all('a'):
        a_tag.replace_with(a_tag.get_text())

    ordinal_pattern = re.compile(r'[零〇一二三四五六七八九十百千壹贰貳叁參肆伍陆陸柒捌玖拾佰仟]+')
    for l2 in container.find_all('div', class_='l2'):
        columns = l2.find_all('div', recursive=False)
        if len(columns) != 2:
            continue

        ordinal = re.sub(r'[ \t\r\n\f\v]+', ' ', columns[0].get_text()).strip()
        body = re.sub(r'[ \t\r\n\f\v]+', ' ', columns[1].get_text()).strip()
        if ordinal_pattern.fullmatch(ordinal) and body:
            l2.replace_with(NavigableString(f'{ordinal}　{body}'))

    return container.get_text(strip=True)

def extract_book_name(soup, url=None, session=None):
    """
    從網頁中提取書名
    從 <a class="brandtitle header__link"> 元素中提取
    對於三級結構（X-Y-Z.html），會嘗試從書籍首頁（X.html）獲取真正的書名（具備記憶體快取）
    """
    brandtitle = soup.find('a', class_='brandtitle')
    if brandtitle:
        book_name = brandtitle.get_text(strip=True)
        
        # 檢測是否為三級結構（brandtitle 包含卷/冊等關鍵字）
        if url and re.search(r'(卷[一二三四五六七八九十百]+|第\d+[册冊]|第[一二三四五六七八九十]+[册冊])', book_name):
            # 嘗試從 URL 提取書號並獲取書籍首頁的書名
            match = re.search(r'/books/\d+/(\d+)-\d+-\d+\.html', url)
            if match:
                book_id = match.group(1)
                book_base_url = re.sub(r'/(\d+)-\d+-\d+\.html', f'/{book_id}.html', url)
                if book_base_url in _book_name_cache:
                    return _book_name_cache[book_base_url]

                try:
                    client = session or requests
                    response = client.get(book_base_url, timeout=10)
                    response.encoding = 'utf-8'
                    try:
                        base_soup = BeautifulSoup(response.text, 'lxml')
                    except Exception:
                        base_soup = BeautifulSoup(response.text, 'html.parser')
                    base_brandtitle = base_soup.find('a', class_='brandtitle')
                    if base_brandtitle:
                        book_name = base_brandtitle.get_text(strip=True)
                        _book_name_cache[book_base_url] = book_name
                except Exception:
                    # 如果獲取失敗，移除卷/冊等前綴
                    book_name = re.sub(r'^(卷[一二三四五六七八九十百]+|第\d+[册冊]|第[一二三四五六七八九十]+[册冊])\s+', '', book_name)
        
        return book_name
    return None

def extract_volume_name(soup):
    """
    從網頁中提取卷名（用於三級結構）
    從 <a class="brandtitle"> 元素中提取，只有當包含卷/冊關鍵字時才返回
    """
    brandtitle = soup.find('a', class_='brandtitle')
    if brandtitle:
        volume_name = brandtitle.get_text(strip=True)
        # 如果包含卷/冊關鍵字，這就是卷名
        if re.search(r'(卷[一二三四五六七八九十百]+|第\d+[册冊]|第[一二三四五六七八九十]+[册冊])', volume_name):
            return volume_name
    return None

def extract_chapter_number(url):
    """
    從 URL 提取章號（只取最後一個數字）
    例如：從 "https://ezoe.work/books/2/2022-1-1.html" 提取 "1"（只要章號）
    例如：從 "https://ezoe.work/books/1/1046-1.html" 提取 "1"
    """
    # 三級結構：2022-1-1.html → "1"（返回第二個數字，即章號）
    match = re.search(r'-(\d+)-(\d+)\.html', url)
    if match:
        return match.group(2)  # 返回章號
    
    # 兩級結構：1046-1.html → "1"
    match = re.search(r'-(\d+)\.html', url)
    if match:
        return match.group(1)
    return None

def extract_article_number_from_url(url):
    """
    從 URL 中提取篇數（保留用於向後兼容）
    例如：從 "https://ezoe.work/books/3/3061-11.html" 提取 "11"
    例如：從 "https://ezoe.work/books/2/2022-1-1.html" 提取 "1-1"（三級結構）
    """
    # 先嘗試匹配三級結構（X-Y-Z.html）
    match = re.search(r'-(\d+)-(\d+)\.html', url)
    if match:
        return f"{match.group(1)}-{match.group(2)}"
    
    # 再匹配兩級結構（X-Y.html）
    match = re.search(r'-(\d+)\.html', url)
    if match:
        return match.group(1)
    return None

def scrape_to_markdown(url, output_file=None, session=None, output_dir=None):
    """
    從指定網頁抓取內容並轉換為 Markdown 格式
    移除所有超連結及其內部文字，保持原有排版和分段
    """
    client = session or requests
    debug(f"請求開始：{url}")
    response = client.get(url, timeout=15)
    response.raise_for_status()
    response.encoding = 'utf-8'
    try:
        soup = BeautifulSoup(response.text, 'lxml')
    except Exception:
        soup = BeautifulSoup(response.text, 'html.parser')
    
    # 如果沒有指定輸出檔案名，自動生成
    if output_file is None:
        book_name = extract_book_name(soup, url, session=session)
        volume_name = extract_volume_name(soup)
        chapter_num = extract_chapter_number(url)
        
        # 三級結構：書名_卷名_章號.md
        if book_name and volume_name and chapter_num:
            output_file = f"{book_name}_{volume_name}_{chapter_num}.md"
        # 兩級結構：書名_章號.md
        elif book_name and chapter_num:
            output_file = f"{book_name}_{chapter_num}.md"
        elif book_name:
            output_file = f"{book_name}.md"
        elif chapter_num:
            output_file = f"第{chapter_num}篇.md"
        else:
            output_file = "output.md"
    
    if output_dir is not None:
        # 網頁輸出只准落在 worker 目錄，來源書名不能形成路徑。
        if re.search(r'[<>:"/\\|?*\x00-\x1f]', output_file) or output_file in ('.', '..'):
            raise ValueError("書名含無法用作檔名的字元")
        output_file = os.path.join(output_dir, output_file)

    markdown_lines = []
    
    # 1. 提取主標題（feature 區域）
    feature = soup.find('header', class_='feature')
    if feature:
        chap_titles = feature.find_all('div', id='chap1')
        for title in chap_titles:
            title_text = title.get_text(strip=True)
            markdown_lines.append(f"# {title_text}\n")
    
    # 2. 提取主要內容區域（使用多層級備用選擇器）
    main = None
    selectors = [
        ('div', {'class': 'main'}),
        ('div', {'class': 'content'}),
        ('div', {'class': 'container'}),
        ('article', {}),
        ('main', {}),
        ('body', {})  # 最後備用方案
    ]
    
    for tag_name, attrs in selectors:
        main = soup.find(tag_name, attrs) if attrs else soup.find(tag_name)
        if main:
            selector_desc = f"<{tag_name} class='{attrs.get('class')}'>" if attrs.get('class') else f"<{tag_name}>"
            if tag_name != 'div' or attrs.get('class') != 'main':
                debug(f"使用備用選擇器 {selector_desc}")
            break
    
    if not main:
        warn("找不到主要內容區域")
        plain("除錯資訊：網頁的前幾層標籤：")
        for tag in soup.find_all(limit=10):
            plain(f"  <{tag.name}> class={tag.get('class')}, id={tag.get('id')}")
        return
    
    # 遍歷主要內容區域的所有直接子元素
    for element in main.find_all(recursive=False):
        # 處理 cn1 層級標題（二級標題）
        if element.get('class') and 'cn1' in element.get('class'):
            title_text = format_heading_title(element)
            markdown_lines.append(f"\n## {title_text}\n")
        
        # 處理 cn2 層級標題（三級標題）
        elif element.get('class') and 'cn2' in element.get('class'):
            title_text = format_heading_title(element)
            markdown_lines.append(f"\n### {title_text}\n")
        
        # 處理 cn3 層級標題（四級標題）
        elif element.get('class') and 'cn3' in element.get('class'):
            title_text = format_heading_title(element)
            markdown_lines.append(f"\n#### {title_text}\n")
        
        # 處理 cn4 層級標題（五級標題）
        elif element.get('class') and 'cn4' in element.get('class'):
            title_text = format_heading_title(element)
            markdown_lines.append(f"\n##### {title_text}\n")
        
        # 處理內容區域（id='c' 的 div）
        elif element.get('id') == 'c':
            # 先嘗試尋找所有 cont 類的段落
            cont_divs = element.find_all('div', class_='cont')
            
            if cont_divs:
                # 如果有 cont 子元素，處理每個 cont
                for cont in cont_divs:
                    text = extract_content_text(cont)
                    if text:
                        markdown_lines.append(f"\n{text}\n")
            else:
                text = extract_content_text(element)
                if text:
                    markdown_lines.append(f"\n{text}\n")
    
    # 3. 轉換英文引號為中文引號
    content = ''.join(markdown_lines)
    content = convert_quotes(content)
    
    # 4. 寫入 Markdown 文件
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(content)
    
    debug(f"成功生成 Markdown 文件：{output_file} (行數：{len(markdown_lines)})")
    return output_file

def process_urls_from_file(txt_file, concurrency=None):
    """
    從 txt 檔案讀取 URL 列表並批次處理
    每行一個 URL，支援安全溫和多執行緒平行爬取
    """
    try:
        with open(txt_file, 'r', encoding='utf-8') as f:
            urls = [line.strip() for line in f if line.strip() and not line.strip().startswith('#')]
        
        total = len(urls)
        info(f"讀取到 {total} 個 URL")
        
        if concurrency is None:
            # [reason] 從 config.json 讀取併發設定，預設為安全溫和的 3 執行緒
            try:
                config_path = os.path.join(os.path.dirname(__file__), "config.json")
                if os.path.exists(config_path):
                    with open(config_path, "r", encoding="utf-8") as cf:
                        cfg = json.load(cf)
                        concurrency = int(cfg.get("crawler_concurrency", 3))
                else:
                    concurrency = 3
            except Exception:
                concurrency = 3
        
        concurrency = max(1, concurrency)
        session = get_default_session()
        debug(f"爬蟲併發執行緒數：{concurrency}")
        
        success_count = 0
        fail_count = 0
        failures = []
        
        # [reason] Live 原地重繪依賴單一 Console：Progress 必須與訊息輸出共用同一實例，
        # 否則跨 Console 寫入使游標位置失準，每次重繪疊一行
        progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
        )
        with progress:
            task = progress.add_task("爬取中...", total=total)
            if concurrency == 1 or total <= 1:
                for idx, url in enumerate(urls, 1):
                    try:
                        scrape_to_markdown(url, session=session)
                        success_count += 1
                    except Exception as e:
                        failures.append((idx, url, str(e)))
                        fail_count += 1
                    progress.advance(task)
            else:
                def fetch_single(idx, u):
                    try:
                        scrape_to_markdown(u, session=session)
                        return idx, u, True, None
                    except Exception as err_msg:
                        return idx, u, False, str(err_msg)
                
                with ThreadPoolExecutor(max_workers=concurrency) as executor:
                    futures = [executor.submit(fetch_single, idx, u) for idx, u in enumerate(urls, 1)]
                    for future in as_completed(futures):
                        idx, u, ok_flag, err_msg = future.result()
                        if ok_flag:
                            success_count += 1
                        else:
                            failures.append((idx, u, err_msg))
                            fail_count += 1
                        progress.advance(task)
        
        for idx, u, err_msg in failures:
            warn(f"[{idx}/{total}] 失敗：{u} ({err_msg})")
        
        if fail_count:
            err(f"完成！成功：{success_count}，失敗：{fail_count}")
        else:
            ok(f"完成！成功：{success_count}，失敗：{fail_count}")
        
    except FileNotFoundError:
        err(f"找不到檔案 {txt_file}")
        err("請創建一個 urls.txt 檔案，每行一個 URL")

if __name__ == '__main__':
    import sys
    
    # 檢查是否有命令列參數
    if len(sys.argv) > 1:
        txt_file = sys.argv[1]
    else:
        txt_file = "urls.txt"
    
    info(f"從檔案讀取 URL：{txt_file}")
    process_urls_from_file(txt_file)

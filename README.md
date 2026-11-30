# 書報爬蟲

針對書報網站抓取文章，提供語境式簡轉繁並輸出統一思源宋體的 DOCX 與含書籤 PDF，同時支援免安裝網頁版與本機桌面 CLI 版。

## 網頁版（免安裝）

公開線上版：https://huggingface.co/spaces/Tsz7250/book-scraper

![網頁版介面](assets/screenshots/web.png)

### 操作流程

網頁版採三步分頁切換，依流程自動跳頁並鎖定防呆：

1. **01 貼上網址**：貼上書籍首頁、二級分冊頁（如 `4063-1.html`）或任一章網址（可多行一次多書），勾選是否「簡轉繁」與「輸出 PDF」，點「探測目錄」。
2. **02 設定範圍**：以繁體中文顯示書名；區間支援 `起始-結束`（如 `1-5`）、單一數字（如 `1`）或留空代表全部。多冊書請先確認「冊數區間」並按「套用冊數」展開所選冊篇數網格後再點「開始轉檔」；單冊書可直接開始轉檔。
3. **03 轉檔與下載**：顯示本次選取冊摘要與五階段文字進度（爬取 → 合併 → 簡轉繁 → DOCX → PDF）；完成後提供「打包下載 ZIP」與「單獨下載各冊」——點 `.docx` 直接下載，點 `.pdf` 可先在頁內逐頁預覽再下載。

> 免費公開站閒置後首次開啟需等待喚醒，任務逐一排隊處理；下載檔（ZIP 與各冊檔案）保留 1 小時，過期需重新轉檔，已下載至裝置的檔案不受影響。

## 核心功能

- **雙層目錄探測**：自動辨識多冊書籍（書首頁、分冊頁與篇章頁皆可正確偵測）與單冊書籍。
- **語境式簡轉繁**：以 OpenCC `s2tw` 詞庫為基準，BertCC 依上下文裁定多義字（信心門檻 0.92），並自動剪枝罕見異體字；可關閉保留原文。
- **統一排版與書籤**：DOCX 與 PDF 統一採用思源宋體（`Noto Serif TC`／`Noto Serif CJK TC`）與 1.5 倍行距，PDF 依 Markdown 標題層級產生目錄書籤。
- **跨平台 PDF 引擎**：CLI 與網頁版優先共用 LibreOffice 轉 PDF；Windows 未安裝 LibreOffice 時自動退回 Microsoft Word COM。

## 桌面版（CLI）

![桌面版介面](assets/screenshots/main.png)

### 環境需求與安裝

- Python 3.x
- 套件安裝：

```bash
pip install -r requirements.txt
```

- 選用：Pandoc（若未安裝，`pypandoc` 可自動下載）
- 選用：LibreOffice＋思源宋體（推薦，與網頁版 PDF 排版一致），或 Windows + Microsoft Word（備援用於 PDF 輸出）

### 使用方式

1. **一鍵互動介面（推薦）**：在 Windows 雙擊執行 `start.bat`。
   - **同畫面清屏切換**：各畫面自動清屏（`cls`），不往下堆疊。
   - **智能區間探測**：自動預抓真實冊數與篇數，按 Enter 直接採納；支援 `起始-結束`、單一數字，並可輸入 `A` 一鍵套用後續所有冊或書。
   - **多書批次貼上**：支援一次多行貼上多書網址，貼上後按 Enter 送出（手動換行按 `Ctrl+Enter`，按 `ESC` 中止返回主選單）。
   - **偏好設定與自動化**：可儲存預設運作模式、多冊偏好、簡轉繁開關，以及互動確認／全自動兩種模式。

2. **命令列執行**（搭配每行一個網址的 `urls.txt`）：
   - 完整流程（爬取 → 合併簡轉繁轉 DOCX/PDF → 清理中間 Markdown）：
     ```bash
     python main.py
     ```
   - 僅爬取（產生 `書名_篇數.md`）：
     ```bash
     python scrape_to_markdown.py
     ```
     或指定網址清單檔：`python scrape_to_markdown.py 你的網址列表.txt`
   - 僅轉換（將當前目錄的 `書名_數字.md` 依書名合併轉 DOCX/PDF）：
     ```bash
     python convert_md_to_docx.py
     ```

## 自行架設網頁版（Docker／本機）

### Docker（推薦）

`Dockerfile` 已包含 Pandoc、LibreOffice、思源中文字型，並於建置期預載簡轉繁模型：

```bash
docker build -t book-scraper .
docker run --rm -p 7860:7860 book-scraper
```

啟動後開啟 `http://localhost:7860`。

### 本機 Python 執行

1. 安裝系統工具：Pandoc、LibreOffice 與中文字型（思源宋體）。
2. 安裝 CPU 版 PyTorch 與網頁版依賴：
   ```bash
   pip install "torch>=2.2" --index-url https://download.pytorch.org/whl/cpu
   pip install -r webapp/requirements-web.txt
   ```
3. 啟動介面（預設監聽 `7860`）：
   ```bash
   python webapp/app.py
   ```
4. 離線回歸測試：
   ```bash
   python -m unittest discover -s webapp -p "test_*.py"
   ```

## 專案檔案說明

| 檔案／目錄 | 說明 |
|---|---|
| `start.bat` | Windows 桌面版一鍵啟動入口 |
| `cli_interface.py` | 桌面版互動設定、網址解析、雙層目錄探測與分冊頁辨識 |
| `ui.py` | 桌面版終端樣式與互動輸入元件 |
| `scrape_to_markdown.py` | 網頁文章抓取與 Markdown 輸出（單一 URL 或批次清單） |
| `convert_md_to_docx.py` | Markdown 合併、語境式簡轉繁、思源宋體 DOCX 格式化與 LibreOffice／Word PDF 轉換 |
| `main.py` | 桌面版一鍵流程（讀取 `urls.txt` → 爬取 → 轉檔 → 清理中間檔） |
| `urls.txt` | 命令列模式預設 URL 清單（每行一個網址） |
| `webapp/` | Gradio 網頁版介面（`app.py`）、流程編排（`pipeline.py`）、依賴與離線測試 |
| `Dockerfile` / `packages.txt` | 容器建置檔與 Linux 系統依賴（Pandoc、LibreOffice、Noto CJK 字型） |

## 注意事項

- **著作權**：本工具僅供個人備份自己已可合法閱覽的內容，內容著作權屬原權利人；請自行確認網站授權條款，輸出檔案請勿散布或公開分享。
- **首次模型下載**：BertCC 首次載入會從 Hugging Face 下載約 400 MB 的 `bert-base-chinese` 權重，下載後可離線執行簡轉繁。
- **簡轉繁限制**：轉換以字形對應為主，不套用地區慣用語改寫；BertCC 仍可能偶有誤判，重要輸出建議目視抽檢。
- **PDF**：優先使用本機 LibreOffice（跨平台皆支援，與網頁版同源）；若未安裝 LibreOffice，Windows 上會自動退回 Microsoft Word COM，其他平台則略過 PDF 輸出。
- **pywin32**：僅在 Windows 未安裝 LibreOffice、需退回 Microsoft Word COM 輸出 PDF 時需要。

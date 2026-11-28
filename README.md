# 書報爬蟲

針對書報網站抓取文章，並輸出為格式化的 DOCX 與 PDF。

![User Interface](assets/screenshots/main.png)

## 功能摘要

- **批次爬取**：從 `urls.txt` 或指定 txt 檔案讀取 URL，每篇產生 `書名_篇數.md`
- **合併轉換**：依書名合併多篇 Markdown，轉成一本 DOCX（可設定行距、標題樣式）
- **簡轉繁**：使用新同文堂通用詞典修正已知多義詞，再由 BertCC 依語境選擇其餘繁體字形
- **PDF**：Windows 上可用 Microsoft Word 將 DOCX 轉成 PDF；其他平台會略過 PDF
- **一鍵流程**：執行 `main.py` 可依序完成「爬取 → 轉 DOCX/PDF → 刪除中間 Markdown」

## 環境需求

- Python 3.x
- 依賴套件：`pip install -r requirements.txt`
- 首次簡轉繁：需連線下載約 400 MB 的 `bert-base-chinese` 模型；下載後可離線轉換
- 選用：Pandoc（若未安裝，pypandoc 可代為下載）
- 選用：Windows + Microsoft Word（用於 PDF 輸出）

## 安裝

```bash
pip install -r requirements.txt
```

## 使用方式

1. **一鍵互動介面（推薦）**：
   在 Windows 上直接雙擊執行 `start.bat`。
   - **同畫面清屏切換**：各頁面切換自動清屏（`cls`），畫面乾淨整潔不往下堆疊。
   - **智能區間探測**：自動預抓書籍真實冊數與篇數區間，直接按 Enter 即可採納全區間，免去多餘選單。
   - **雙層目錄解析**：完美支援多冊書籍（書籍總頁面解析分冊、分冊頁面解析章節篇數）與單冊書籍。
   - **主選單循環**：任務執行完畢後按 Enter 鍵返回主選單，不會自動關閉視窗。
   - **偏好設定頁面**：可在選單中自訂並儲存預設值（運作模式、多冊爬取偏好、簡轉繁開關、**自動化程度**）。
   - **自動化二檔調節**：
     - `1. 互動確認模式 (預設)`：每步顯示預設值，按 Enter 快速通過或自訂修改；**支援輸入 `A` 一鍵套用後續所有分冊或書籍**。
     - `2. 全自動一鍵模式`：貼上網址後完全不詢問，自動全選區間並依設定直接開跑。
   - **多書批次貼上**：支援一次多行貼上多本書首篇網址；**貼上後按 Enter 一次即送出**（不需空行收尾），手動換行請按 `Ctrl+Enter`，任何輸入提示按 `ESC` 中止返回主選單。
   - **簡轉繁開關**：若關閉簡轉繁，可免載入重型模型直接產出原文 DOCX/PDF，大幅提升速度。

2. **手動編輯 URL 列表**：在 `urls.txt` 中每行填入一個文章 URL。例如：

   ```
   https://ezoe.work/books/3/3061-1.html
   https://ezoe.work/books/3/3061-2.html
   ```

3. **完整流程**（爬取 → 轉 DOCX/PDF ）：
   ```bash
   python main.py
   ```
   需先存在 `urls.txt`。

---

**分開執行**：

- **僅爬取**（只產生 Markdown）：
  ```bash
  python scrape_to_markdown.py
  ```
  或指定 URL 檔案：`python scrape_to_markdown.py 你的網址列表.txt`

- **僅轉換**（已有 `書名_數字.md` 時，合併並轉 DOCX/PDF）：
  ```bash
  python convert_md_to_docx.py
  ```
  會掃描當前目錄下符合 `書名_數字.md` 的檔案，按書名分組後各產生一本 DOCX（與可選的 PDF）。

## 專案檔案說明

| 檔案 | 說明 |
|------|------|
| `start.bat` | Windows 一鍵啟動入口，自動調用 Python 前端互動介面 |
| `cli_interface.py` | 前端互動設定介面，處理多書網址解析、目錄抓取與模式調度 |
| `scrape_to_markdown.py` | 從網頁抓取內容並轉成 Markdown，可單一 URL 或從 txt 批次處理 |
| `convert_md_to_docx.py` | 將當前目錄的 `書名_數字.md` 依書名合併，以語境模型簡轉繁後轉成 DOCX，並可選轉 PDF |
| `main.py` | 一鍵執行：讀取 `urls.txt` 爬取 → 呼叫轉換 → 刪除產生的 Markdown |
| `urls.txt` | 預設的 URL 列表，每行一個文章網址 |

## 注意事項

- **著作權**：本工具僅供個人備份自己已可合法閱覽的內容，內容著作權屬原權利人；請自行確認網站授權條款，輸出檔案請勿散布或公開分享。
- **首次模型下載**：BertCC 首次載入時會從 Hugging Face 下載約 400 MB 的 `bert-base-chinese` 權重；安裝 PyTorch 也會增加約 124 MB 套件，下載後可離線執行簡轉繁。
- **簡轉繁限制**：新同文堂詞典只套用字形對應，不採用地區用詞改寫；BertCC 仍可能判錯，須以實文檢查重要輸出。詞典授權與來源見 `data/TONGWEN_LICENSE.txt`。
- **PDF**：需在 **Windows** 上且已安裝 Microsoft Word；macOS/Linux 會略過 PDF 輸出，簡轉繁仍可執行。
- **pywin32**：僅在 Windows 上且要輸出 PDF 時需要。

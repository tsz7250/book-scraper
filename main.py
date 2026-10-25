"""
自動化爬蟲與轉換主程式
依序執行：
1. 爬取 URL 並生成 Markdown 檔案
2. 將 Markdown 檔案合併轉換為 DOCX/PDF
3. 刪除中間生成的 Markdown 檔案
"""

import sys
import os
import glob
from scrape_to_markdown import process_urls_from_file
from ui import ok, err, banner

def cleanup_markdown_files():
    """刪除所有生成的 Markdown 檔案"""
    md_files = [f for f in glob.glob("*_*.md") if f.endswith('.md')]
    
    if not md_files:
        return
    
    deleted_count = 0
    for file in md_files:
        try:
            os.remove(file)
            deleted_count += 1
        except Exception:
            pass
    
    ok(f"步驟 3: 清理完成，已刪除 {deleted_count} 個中間 Markdown 檔案")

def main():
    """主程式：自動執行爬蟲和轉換流程"""
    # 檢查 urls.txt 是否存在
    txt_file = "urls.txt"
    if not os.path.exists(txt_file):
        err(f"找不到檔案 {txt_file}")
        err("請創建一個 urls.txt 檔案，每行一個 URL")
        return 1
    
    # 步驟 1: 爬取 URL 並生成 Markdown 檔案
    try:
        process_urls_from_file(txt_file)
    except Exception as e:
        err(f"爬取過程發生錯誤: {e}")
        return 1
    
    # 步驟 2: 將 Markdown 檔案合併轉換為 DOCX/PDF
    banner("步驟 2: 合併轉換為 DOCX/PDF")
    try:
        from convert_md_to_docx import main as convert_main
        result = convert_main()
        
        # 如果轉換成功，刪除中間生成的 Markdown 檔案
        if result == 0:
            cleanup_markdown_files()
        
        return result
    except Exception as e:
        err(f"轉換過程發生錯誤: {e}")
        return 1

if __name__ == '__main__':
    _code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    # [reason] 正常結束時 interpreter 收尾會對殘留的 Word COM proxy 做解構與
    # ole32 rundown，可拖住程序數秒至數十秒；TerminateProcess 跳過所有收尾，
    # 由 OS 直接終結（Word 已於 main() 內終結，此處僅確保自身即時退場）
    import ctypes
    ctypes.windll.kernel32.TerminateProcess(
        ctypes.windll.kernel32.GetCurrentProcess(), _code)

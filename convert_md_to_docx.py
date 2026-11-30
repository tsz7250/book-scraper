#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Markdown 轉 DOCX/PDF 合併轉換工具
將所有 Markdown 檔案合併並轉換為 DOCX 和 PDF 檔案
"""

import os
import re
import glob
import sys
import json
import shutil
import subprocess
import tempfile
import time
from functools import lru_cache
from pathlib import Path
import pypandoc
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
import torch
import torch.nn.functional as F
import bertcc.utils.constants
from bertcc.converter import ChineseConverter, ConversionConfig
from bertcc.utils.constants import scp_set
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn, TimeElapsedColumn
from ui import ok, err, warn, info, plain, debug, banner, console, VERBOSE

# [reason] 罕見異體字自動剪枝：剔除現代非獨立常用之異體字，避免均等 Softmax 誤選
_rare_variants = frozenset("懞衕閤寀鈡栝儁脩囌賙曏闂紥")
_clean_sc_dict = dict(bertcc.utils.constants.sc_dict)
for _char, _candidates in list(_clean_sc_dict.items()):
    _cleaned = [c for c in _candidates if c not in _rare_variants]
    if _cleaned:
        _clean_sc_dict[_char] = _cleaned
bertcc.utils.constants.sc_dict = _clean_sc_dict
sc_dict = _clean_sc_dict

# [reason] BERT 模型與 Word COM proxy 的解構(main() 返回時 frame 清除觸發)耗約
# 2.3 秒且發生在總結訊息之後；把參考移入 keepalive 防解構，程序隨即由 __main__
# 的 TerminateProcess 結束，改由 OS 直接回收，使用者零等待
_KEEPALIVE = []
# 自有 Word 實例的 PID；取不到時退回 Quit 慢速路徑
_WORD_PID = []


class ContextAwareChineseConverter(ChineseConverter):
    """修正 BertCC 0.1.0 候選字評分錯誤，融合 OpenCC 權威詞庫與罕字自動剪枝。"""

    def _load_model(self):
        """載入本地快取 BERT 模型，優先使用 GPU (CUDA)，若無 GPU 則以 CPU 動態量化加速。"""
        from transformers import AutoTokenizer, AutoModelForMaskedLM

        # ConversionConfig 預設自動選裝置；明確指定時須尊重它，供 ZeroGPU 啟動載入。
        device = torch.device(self.config.device)
        self.device = device
        device_name = ""
        if device.type == "cuda":
            try:
                device_name = f" ({torch.cuda.get_device_name(0)})"
            except Exception:
                pass
        info(f"簡轉繁推論裝置：{device}" + (device_name if device.type == "cuda" else " (CPU 動態量化模式)"))

        try:
            tokenizer = AutoTokenizer.from_pretrained(
                self.config.model_name, local_files_only=True
            )
            model = AutoModelForMaskedLM.from_pretrained(
                self.config.model_name, local_files_only=True, low_cpu_mem_usage=True
            )
        except Exception:
            tokenizer = AutoTokenizer.from_pretrained(self.config.model_name)
            model = AutoModelForMaskedLM.from_pretrained(self.config.model_name)

        if device.type == "cuda":
            model = model.to(device)
            model.eval()
        else:
            # [reason] CPU 模式啟用 int8 動態量化加速
            try:
                model = torch.quantization.quantize_dynamic(
                    model, {torch.nn.Linear}, dtype=torch.qint8
                )
            except Exception:
                pass
            model.eval()

        return model, tokenizer

    def __init__(self, config):
        super().__init__(config)
        import opencc
        self.opencc = opencc.OpenCC("s2tw")

    def convert(self, input_str, show_details=False, progress_state=None):
        if not input_str:
            return ""

        # [reason] OpenCC 10 萬詞庫優先作為確定性基準
        baseline_converted = list(self.opencc.convert(input_str))
        if len(baseline_converted) != len(input_str):
            return "".join(baseline_converted)

        batches = self._split_into_batches(input_str)
        confident_choices = {}

        half_overlap = self.config.overlap_size // 2
        total_batches = len(batches)
        start_time = time.time()
        for batch_id, batch_text in enumerate(batches):
            if progress_state and progress_state.get("total", 0) > 0:
                current_chars = progress_state.get("processed", 0) + min(len(input_str), (batch_id + 1) * self.config.batch_size)
                total_c = progress_state["total"]
                # [reason] 進度由呼叫端建立的 rich Progress 任務呈現（與其他階段同一 console）
                if progress_state.get("progress") is not None:
                    progress_state["progress"].update(progress_state["task"], completed=current_chars)
            elif total_batches > 1 and not progress_state:
                # 無 Progress 環境（非主流程呼叫）：僅 verbose 顯示批次資訊
                debug(f"[簡轉繁] 批次 {batch_id + 1}/{total_batches} 完成")

            batch_start = batch_id * self.config.batch_size
            if batch_id:
                batch_start -= self.config.overlap_size

            left_trim = half_overlap if batch_id else 0
            right_trim = half_overlap if batch_id != len(batches) - 1 else 0

            # [reason] 提速跳過：若保留區間內無任何多義字，跳過 BERT 模型推論
            retained_text = batch_text[left_trim:len(batch_text) - right_trim or None]
            if not any(len(sc_dict.get(c, ())) > 1 for c in retained_text):
                continue

            predictions, converted_text = self._process_batch(batch_text)

            prediction_index = 0
            for local_index, character in enumerate(batch_text):
                if len(sc_dict.get(character, ())) <= 1:
                    continue
                prediction = predictions[prediction_index]
                prediction_index += 1
                if left_trim <= local_index < len(batch_text) - right_trim:
                    confident_choices[batch_start + local_index] = prediction[0]

        if total_batches > 1 and not progress_state:
            elapsed = time.time() - start_time
            debug(f"[簡轉繁] 全部 {total_batches} 批次完成，耗時 {elapsed:.2f} 秒")

        # [reason] 融合 OpenCC 與 BERT：以 OpenCC 為基底，僅在 BERT 具備高信心 (>= 0.92) 時進行真多義字語意微調
        converted = baseline_converted
        for position, prediction in confident_choices.items():
            if position >= len(converted):
                continue
            pred_char, confidence = prediction
            if confidence >= 0.92 and pred_char != converted[position]:
                converted[position] = pred_char

        return "".join(converted)

    def convert_many(self, texts, progress_state=None):
        """依序轉換多個文字區塊；progress_state 的 processed 由本方法累加。"""
        converted = []
        for text in texts:
            converted.append(self.convert(text, progress_state=progress_state))
            if progress_state is not None:
                progress_state["processed"] += len(text)
        return converted

    def _get_predictions(self, text, candidates_list, prefix_len):
        results = []
        inputs = self.tokenizer(text, return_tensors="pt")
        inputs = {key: value.to(self.device) for key, value in inputs.items()}
        mask_positions = torch.where(
            inputs["input_ids"][0] == self.tokenizer.mask_token_id
        )[0]
        if len(mask_positions) != len(candidates_list):
            raise ValueError("BertCC 遮罩數量與候選字數量不符")

        # [reason] 支援 GPU 推論，若遭遇顯存不足 (OOM) 則清空快取並降級執行保底
        try:
            with torch.inference_mode():
                outputs = self.model(**inputs)
                all_predictions = outputs.logits[0, mask_positions]
        except torch.cuda.OutOfMemoryError:
            torch.cuda.empty_cache()
            cpu_inputs = {k: v.cpu() for k, v in inputs.items()}
            self.model.cpu()
            with torch.inference_mode():
                outputs = self.model(**cpu_inputs)
                all_predictions = outputs.logits[0, mask_positions.cpu()]
            self.model.to(self.device)

        for index, candidates in enumerate(candidates_list):
            if not candidates:
                results.append([("[MASK]", 1.0)])
                continue

            traditional_candidates = candidates[1:]
            candidate_ids = torch.tensor(
                [
                    self.tokenizer.encode(candidate, add_special_tokens=False)[0]
                    for candidate in traditional_candidates
                ],
                device=self.device,
            )
            probabilities = F.softmax(
                all_predictions[index][candidate_ids], dim=0
            )
            candidate_results = list(
                zip(traditional_candidates, probabilities.cpu().tolist())
            )
            selected_index = int(probabilities.argmax().item())
            inputs["input_ids"][:, mask_positions[index]] = candidate_ids[selected_index]

            if (
                index < len(mask_positions) - 1
                and mask_positions[index].item() == mask_positions[index + 1].item() - 1
            ):
                key = candidates[0] + (
                    "" if not candidates_list[index + 1]
                    else candidates_list[index + 1][0]
                )
                if key in scp_set:
                    with torch.inference_mode():
                        outputs = self.model(**inputs)
                    all_predictions = outputs.logits[0, mask_positions]

            candidate_results.sort(key=lambda item: item[1], reverse=True)
            results.append(candidate_results)

        if prefix_len:
            text = text[prefix_len:]
        converted = self._replace_matches(
            text, r"\[MASK\]", [result[0][0] for result in results]
        )
        return results, converted


def convert_markdown_text(content, converter, progress_state=None):
    """轉換 Markdown 文字區塊，保留標題標記與程式碼區塊。
    文字區塊交給 converter.convert_many 批次轉換（HF 上一次 GPU 配置可轉多塊）。"""
    blocks: list[tuple[list, str]] = []  # (每行前綴, 區塊原文)
    pieces: list = []  # 直通行字串或區塊在 blocks 的索引
    prefixes = []
    block_lines = []
    in_code_block = False

    def flush_text_block():
        if not block_lines:
            return
        pieces.append(len(blocks))
        blocks.append((prefixes[:], "\n".join(block_lines)))
        block_lines.clear()
        prefixes.clear()

    for line in content.split("\n"):
        if line.lstrip().startswith("```"):
            flush_text_block()
            pieces.append(line)
            in_code_block = not in_code_block
        elif in_code_block:
            pieces.append(line)
        else:
            heading = re.match(r"^(#{1,6}\s+)(.*)$", line)
            prefixes.append(heading.group(1) if heading else "")
            block_lines.append(heading.group(2) if heading else line)

    flush_text_block()

    converted = converter.convert_many([source for _, source in blocks], progress_state)

    output = []
    for piece in pieces:
        if isinstance(piece, int):
            prefix_list = blocks[piece][0]
            converted_lines = converted[piece].split("\n")
            output.extend(prefix + line for prefix, line in zip(prefix_list, converted_lines))
        else:
            output.append(piece)
    return "\n".join(output)

def get_article_number(filename):
    """從檔案名提取文章編號"""
    match = re.search(r'_(\d+)\.md$', filename)
    if match:
        return int(match.group(1))
    return 0

def extract_book_name(filename):
    """從檔案名提取書名（只取第一個底線前的部分）
    範例：
        - 属灵人_卷一 灵魂体的总论_1.md → "属灵人"
        - 神经纶的福音_1.md → "神经纶的福音"
    """
    # 移除 .md 後綴
    name = filename.replace('.md', '')
    
    # 只提取第一個底線前的內容作為書名
    if '_' in name:
        return name.split('_')[0]
    
    return name

def extract_book_and_volume_name(filename):
    """從檔案名提取書名和卷名的組合（用於分組）
    範例：
        - 属灵人_卷一 灵魂体的总论_1.md → "属灵人_卷一 灵魂体的总论"
        - 神经纶的福音_1.md → "神经纶的福音"
    """
    # 移除 .md 後綴
    name = filename.replace('.md', '')
    
    # 分割檔案名
    parts = name.split('_')
    
    if len(parts) >= 3:
        # 三級結構：返回「書名_卷名」
        return f"{parts[0]}_{parts[1]}"
    elif len(parts) == 2:
        # 兩級結構：返回書名
        return parts[0]
    else:
        return name

def chinese_to_number(chinese_str):
    """將中文數字轉換為阿拉伯數字"""
    mapping = {
        '一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
        '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
        '百': 100
    }
    
    # 處理簡單情況
    if chinese_str in mapping:
        return mapping[chinese_str]
    
    # 處理十位數（如「十一」、「二十」等）
    result = 0
    temp = 0
    for char in chinese_str:
        if char in mapping:
            if mapping[char] >= 10:
                if temp == 0:
                    temp = 1
                result += temp * mapping[char]
                temp = 0
            else:
                temp = mapping[char]
        else:
            if temp > 0:
                result += temp
                temp = 0
    
    if temp > 0:
        result += temp
    
    return result if result > 0 else 0

def extract_sort_key(filename):
    """提取排序鍵，確保正確排序
    範例：
        - 属灵人_卷一 灵魂体的总论_1.md → (1, 1)
        - 属灵人_卷一 灵魂体的总论_2.md → (1, 2)
        - 属灵人_卷二 肉体_1.md → (2, 1)
        - 神经纶的福音_1.md → (0, 1)
    """
    name = filename.replace('.md', '')
    parts = name.split('_')
    
    if len(parts) >= 3:
        # 三級結構：提取卷號和章號
        volume_text = parts[1]
        chapter_num = int(parts[2]) if parts[2].isdigit() else 0
        
        # 嘗試從卷名中提取數字
        volume_match = re.search(r'卷([一二三四五六七八九十百]+)|第(\d+)[册冊]|第([一二三四五六七八九十]+)[册冊]', volume_text)
        
        if volume_match:
            if volume_match.group(1):  # 中文數字
                volume_num = chinese_to_number(volume_match.group(1))
            elif volume_match.group(2):  # 阿拉伯數字
                volume_num = int(volume_match.group(2))
            elif volume_match.group(3):  # 中文數字（冊）
                volume_num = chinese_to_number(volume_match.group(3))
            else:
                volume_num = 0
            return (volume_num, chapter_num)
        else:
            return (0, chapter_num)
    
    elif len(parts) == 2:
        # 兩級結構：只有章號
        chapter_num = int(parts[1]) if parts[1].isdigit() else 0
        return (0, chapter_num)
    
    return (0, 0)

def collect_markdown_files_by_book():
    """收集所有 Markdown 檔案並按書名和卷名分組（一卷一個 docx）"""
    # 找出所有 *_數字.md 格式的檔案
    all_files = glob.glob("*_*.md")
    
    # 過濾出符合格式的檔案（書名_數字.md 或 書名_卷名_數字.md）
    valid_files = [f for f in all_files if re.match(r'^.+_\d+\.md$', f)]
    
    if not valid_files:
        return {}
    
    # 按「書名_卷名」分組並排序
    books = {}
    for file in valid_files:
        book_and_volume = extract_book_and_volume_name(file)
        if book_and_volume:
            if book_and_volume not in books:
                books[book_and_volume] = []
            books[book_and_volume].append(file)
    
    # 每個分組的檔案按排序鍵排序（支援三級結構）
    for book_and_volume in books:
        books[book_and_volume].sort(key=extract_sort_key)
    
    return books

def process_markdown_headings(content, article_num):
    """處理 Markdown 標題：
    將連續的一級標題合併為一個標題
    保留其他級別標題的原有格式（保持視覺差異）
    """
    lines = content.split('\n')
    processed_lines = []
    i = 0
    
    while i < len(lines):
        line = lines[i]
        
        # 處理一級標題
        if line.strip().startswith('# '):
            # 收集所有連續的一級標題（包括中間有空行的情況）
            h1_titles = []
            j = i
            
            # 收集連續的一級標題
            while j < len(lines):
                current_line = lines[j].strip()
                if current_line.startswith('# '):
                    title_text = current_line[2:].strip()
                    h1_titles.append(title_text)
                    j += 1
                elif current_line == '':
                    # 空行，繼續檢查下一行是否是一級標題
                    j += 1
                    continue
                else:
                    # 遇到非空行且非一級標題，停止收集
                    break
            
            # 處理收集到的一級標題：簡單合併所有標題
            if h1_titles:
                merged_title = ' '.join(h1_titles)
                processed_lines.append(f"# {merged_title}")
            else:
                # 不應該發生，但安全處理
                processed_lines.append(line)
            
            # 跳過已處理的行（包括空行）
            i = j
        else:
            # 保留其他所有內容（包括其他級別標題）不變
            processed_lines.append(line)
            i += 1
    
    return '\n'.join(processed_lines)

def merge_markdown_files(files, progress=None, task=None):
    """合併所有 Markdown 檔案內容（progress/task：外部 rich Progress 呈現讀取進度）"""
    merged_content = []
    total = len(files)
    
    for i, file in enumerate(files):
        if progress is not None:
            progress.update(task, completed=i, description=f"讀取檔案 {i + 1}/{total}")
        else:
            debug(f"[讀取檔案] [{i + 1}/{total}] {file}")
        
        try:
            with open(file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
                
                # 將波浪號轉義
                content = content.replace('~', r'\~')
                
                # 獲取文章編號
                article_num = get_article_number(file)
                
                # 處理標題
                content = process_markdown_headings(content, article_num)
                
                merged_content.append(content)
                
                # 在每篇文章之間添加分頁符號（除了最後一篇）
                if i < len(files) - 1:
                    merged_content.append('\n\n```{=openxml}\n<w:p><w:r><w:br w:type="page"/></w:r></w:p>\n```\n\n')
        
        except Exception as e:
            warn(f"無法讀取檔案 {file}: {e}")
            continue
    
    if progress is not None:
        progress.update(task, completed=total, description=f"讀取完成 {total} 篇")
    debug(f"讀取完成：{total} 篇，共 {sum(len(c) for c in merged_content)} 字元")
    return '\n\n'.join(merged_content)

_SERIF_FONT_CANDIDATES = ("Noto Serif CJK TC", "Noto Serif TC")
_CODE_STYLE_TOKENS = ("code", "verbatim", "preformatted")


@lru_cache(maxsize=1)
def resolve_cjk_serif_font():
    """跨平台偵測已安裝的思源宋體繁中字型名稱。

    Debian/HF（fonts-noto-cjk）為 'Noto Serif CJK TC'，
    Windows Google Fonts 版為 'Noto Serif TC'，兩者為同一套思源宋體字形。
    """
    if os.name == "nt":
        try:
            import winreg
            installed = set()
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as key:
                        idx = 0
                        while True:
                            try:
                                name, _, _ = winreg.EnumValue(key, idx)
                                idx += 1
                                installed.add(name.lower())
                            except OSError:
                                break
                except OSError:
                    continue
            for candidate in _SERIF_FONT_CANDIDATES:
                low = candidate.lower()
                if any(name.startswith(low) for name in installed):
                    return candidate
        except Exception:
            pass
        return _SERIF_FONT_CANDIDATES[0]

    # Linux / macOS：優先向 fontconfig 確認，避免 macOS 裝 Google Fonts 版時不匹配
    try:
        res = subprocess.run(
            ["fc-list", ":", "family"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if res.returncode == 0 and res.stdout:
            families = {part.strip() for line in res.stdout.splitlines() for part in line.split(",")}
            for candidate in _SERIF_FONT_CANDIDATES:
                if candidate in families:
                    return candidate
    except Exception:
        pass
    return _SERIF_FONT_CANDIDATES[0]


def _get_or_add(parent, tag, prepend=False):
    child = parent.find(qn(tag))
    if child is None:
        child = OxmlElement(tag)
        if prepend:
            parent.insert(0, child)
        else:
            parent.append(child)
    return child


def _apply_rfonts(rpr, font_name):
    """將 OOXML rPr 的字型設為 font_name，並移除會覆蓋中文字型的 Theme 屬性。"""
    rfonts = _get_or_add(rpr, "w:rFonts", prepend=True)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        rfonts.attrib.pop(qn(attr), None)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), font_name)


def apply_docx_formatting(docx_file, line_spacing=1.5, font_name=None):
    """單次讀寫同時設定 DOCX 行距與統一思源宋體（含 docDefaults 與標題／內文樣式）。"""
    try:
        font = font_name or resolve_cjk_serif_font()
        debug(f"設定行距 {line_spacing} 與統一字型 {font}...")
        doc = Document(docx_file)
        if 'Normal' in doc.styles:
            doc.styles['Normal'].paragraph_format.line_spacing = line_spacing

        # 1. styles.xml 的 docDefaults：確保未覆寫字型的段落與編號一律繼承思源宋體
        doc_defaults = _get_or_add(doc.styles.element, "w:docDefaults", prepend=True)
        rpr_default = _get_or_add(doc_defaults, "w:rPrDefault", prepend=True)
        _apply_rfonts(_get_or_add(rpr_default, "w:rPr"), font)

        # 2. 各段落／字元樣式（略過程式碼等寬樣式）：移除 Pandoc 預設 Calibri／Theme 覆寫
        for style in doc.styles:
            if style.type not in (WD_STYLE_TYPE.PARAGRAPH, WD_STYLE_TYPE.CHARACTER):
                continue
            low_name = (style.name or "").lower()
            if any(tok in low_name for tok in _CODE_STYLE_TOKENS):
                continue
            _apply_rfonts(_get_or_add(style.element, "w:rPr"), font)

        doc.save(docx_file)
        debug("行距與字型設定完成")
        return True
    except Exception as e:
        warn(f"設定行距與字型時發生錯誤: {e}")
        return False

def process_docx_headings(docx_file):
    """處理 DOCX 檔案中的標題樣式：
    只保留一級標題（Heading 1）作為標題樣式，其他級別的標題改為自訂格式
    保持視覺差異（字體大小、粗體等），但不會成為 PDF 書籤
    """
    try:
        debug("處理標題樣式，確保只有一級標題用於 PDF 書籤...")
        doc = Document(docx_file)
        
        def get_heading_format(style_name):
            """從標題樣式中獲取格式資訊（字體大小、是否粗體）"""
            try:
                style = doc.styles[style_name]
                # 獲取字體大小（如果有的話）
                font_size = None
                is_bold = False
                
                if hasattr(style, 'font') and style.font.size:
                    font_size = style.font.size
                if hasattr(style, 'font') and style.font.bold is not None:
                    is_bold = style.font.bold
                
                # 如果沒有從樣式獲取到，使用預設值
                if font_size is None:
                    # 根據標題級別設定預設字體大小
                    if '2' in style_name or '二' in style_name:
                        font_size = Pt(18)
                    elif '3' in style_name or '三' in style_name:
                        font_size = Pt(16)
                    elif '4' in style_name or '四' in style_name:
                        font_size = Pt(14)
                    elif '5' in style_name or '五' in style_name:
                        font_size = Pt(12)
                    else:
                        font_size = Pt(14)  # 預設值
                
                # 預設標題為粗體
                if is_bold is False and style_name.startswith(('Heading', '標題')):
                    is_bold = True
                
                return font_size, is_bold
            except:
                # 如果無法獲取樣式，使用預設值
                return Pt(14), True
        
        def apply_custom_format(paragraph, original_style_name):
            """將段落改為 Normal 樣式，但保留原有的視覺格式"""
            # 先獲取原樣式的格式資訊
            font_size, is_bold = get_heading_format(original_style_name)
            
            # 改為 Normal 樣式（不會成為 PDF 書籤）
            paragraph.style = doc.styles['Normal']
            
            # 應用原樣式的格式到所有 runs
            for run in paragraph.runs:
                if font_size:
                    run.font.size = font_size
                run.font.bold = is_bold
        
        # 需要處理的非一級標題樣式
        heading_styles_to_process = [
            'Heading 2', 'Heading 3', 'Heading 4', 'Heading 5',
            '標題 2', '標題 3', '標題 4', '標題 5'
        ]
        
        # 遍歷所有段落
        for paragraph in doc.paragraphs:
            style_name = paragraph.style.name if paragraph.style else None
            
            # 如果段落使用的是非一級標題樣式，改為自訂格式
            if style_name in heading_styles_to_process:
                apply_custom_format(paragraph, style_name)
        
        # 遍歷所有表格中的段落
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        style_name = paragraph.style.name if paragraph.style else None
                        if style_name in heading_styles_to_process:
                            apply_custom_format(paragraph, style_name)
        
        # 儲存修改
        doc.save(docx_file)
        debug("標題樣式處理完成")
        return True
        
    except Exception as e:
        warn(f"處理標題樣式時發生錯誤: {e}")
        if VERBOSE:
            console.print_exception()
        return False

def convert_to_docx(markdown_content, output_file):
    """使用 pypandoc 將 Markdown 轉換為 DOCX"""
    temp_md = "temp_merged.md"
    output_directory = os.path.dirname(os.path.abspath(output_file))
    temp_docx = os.path.join(output_directory, "pandoc_output.docx")
    try:
        # 檢查 pandoc 是否已安裝
        try:
            pypandoc.get_pandoc_version()
        except OSError:
            info("未檢測到 Pandoc，正在下載並安裝...")
            pypandoc.download_pandoc()
        
        debug("開始轉換為 DOCX 格式...")
        
        # 先將內容寫入臨時 Markdown 檔案，避免編碼問題
        with open(temp_md, 'w', encoding='utf-8') as f:
            f.write(markdown_content)
        
        # 設定轉換選項
        extra_args = [
            '--standalone',  # 產生獨立的文件
        ]
        
        try:
            pypandoc.convert_file(
                temp_md,
                'docx',
                outputfile=temp_docx,
                extra_args=extra_args
            )
        except RuntimeError as error:
            if 'Pandoc output was not utf-8' not in str(error):
                raise

            pandoc_path = pypandoc.get_pandoc_path()
            result = subprocess.run(
                [pandoc_path, '--from=markdown', '--to=docx', temp_md,
                 '--output', temp_docx, '--standalone'],
                capture_output=True,
                check=False
            )
            if result.returncode != 0:
                diagnostics = result.stderr.decode('utf-8', errors='replace').strip()
                raise RuntimeError(
                    f'Pandoc conversion failed (exit code {result.returncode}): {diagnostics}'
                ) from error

        os.replace(temp_docx, output_file)
        
        ok(f"成功生成 DOCX 檔案：{output_file}")
        debug(f"檔案大小：{os.path.getsize(output_file) / 1024:.2f} KB")
        
        # 設定行距為 1.5 與統一思源宋體
        apply_docx_formatting(output_file, line_spacing=1.5)
        
        # 處理標題樣式：註解掉此行以保留所有級別的標題作為 PDF 書籤
        # process_docx_headings(output_file)
        
        return True
        
    except Exception as e:
        err(f"轉換過程發生錯誤: {e}")
        return False
    finally:
        for temporary_file in (temp_md, temp_docx):
            if os.path.exists(temporary_file):
                os.remove(temporary_file)

def find_soffice():
    """尋找本機 LibreOffice（soffice）執行檔；找不到回傳 None。"""
    found = shutil.which("soffice")
    if found:
        if os.name == "nt" and found.lower().endswith(".com"):
            exe = os.path.splitext(found)[0] + ".exe"
            if os.path.isfile(exe):
                return exe
        return found
    if os.name == "nt":
        for candidate in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if os.path.isfile(candidate):
                return candidate
    return None


def convert_docx_to_pdf_libreoffice(docx_file, outdir=None, *, soffice=None, runner=None):
    """以 LibreOffice headless 將 DOCX 轉為 PDF（保留標題大綱書籤），CLI 與網頁版共用。

    使用獨立暫存 UserInstallation profile，避免本機開著 LibreOffice 視窗或並發時鎖死。
    """
    abs_docx = os.path.abspath(docx_file)
    target_dir = os.path.abspath(outdir) if outdir else os.path.dirname(abs_docx)
    cmd_bin = soffice or find_soffice() or "soffice"
    run = runner or subprocess.run
    with tempfile.TemporaryDirectory(prefix="lo_profile_") as profile_dir:
        profile_uri = Path(profile_dir).as_uri()
        run(
            [cmd_bin, f"-env:UserInstallation={profile_uri}", "--headless", "--norestore",
             "--convert-to", "pdf:writer_pdf_Export", "--outdir", target_dir, abs_docx],
            check=True, timeout=600,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    pdf_path = os.path.join(target_dir, os.path.splitext(os.path.basename(abs_docx))[0] + ".pdf")
    if not os.path.isfile(pdf_path) or os.path.getsize(pdf_path) == 0:
        raise RuntimeError("LibreOffice 未產生有效 PDF")
    return pdf_path


def convert_docx_to_pdf(docx_file, word_app=None):
    """將 DOCX 檔案轉換為 PDF（保留標題書籤）：優先使用 LibreOffice，找不到才退回 Word COM。"""
    if word_app is None:
        soffice = find_soffice()
        if soffice:
            try:
                debug(f"使用 LibreOffice 轉換 PDF：{os.path.basename(docx_file)}")
                pdf_file = convert_docx_to_pdf_libreoffice(docx_file, soffice=soffice)
                ok(f"成功生成 PDF 檔案：{os.path.basename(pdf_file)}")
                debug(f"檔案大小：{os.path.getsize(pdf_file) / 1024:.2f} KB")
                return True
            except Exception as e:
                warn(f"LibreOffice 轉換 PDF 時發生錯誤: {e}")
                if VERBOSE:
                    console.print_exception()
                return False

    doc = None
    own_word = False
    word = word_app
    try:
        import win32com.client
        import pythoncom
        
        abs_docx = os.path.abspath(docx_file)
        pdf_file = f"{os.path.splitext(abs_docx)[0]}.pdf"
        debug(f"開始轉換為 PDF 格式：{os.path.basename(pdf_file)}")
        
        if word is None:
            own_word = True
            pythoncom.CoInitialize()
            word = win32com.client.DispatchEx('Word.Application')
            word.Visible = False
            word.DisplayAlerts = 0
            word.ScreenUpdating = False
            try:
                # [reason] 關閉拼字與語法檢查，避免開啟長文本時後台卡頓
                word.Options.CheckSpellingAsYouType = False
                word.Options.CheckGrammarAsYouType = False
                word.Options.Pagination = False
            except Exception:
                pass
        
        # 開啟文檔
        doc = word.Documents.Open(abs_docx, ReadOnly=True)
        
        # 記下自有 Word 實例的 PID，供結束時直接終結（見 main() finally）
        if not _WORD_PID:
            try:
                import ctypes
                import ctypes.wintypes
                _pid = ctypes.wintypes.DWORD()
                ctypes.windll.user32.GetWindowThreadProcessId(
                    doc.ActiveWindow.Hwnd, ctypes.byref(_pid))
                if _pid.value:
                    _WORD_PID.append(_pid.value)
            except Exception:
                pass
        
        # 參數定義 (來自 Word VBA)
        # WdExportFormat 17 = wdExportFormatPDF
        # WdExportCreateBookmarks 1 = wdExportCreateHeadingBookmarks (用標題建立書籤)
        
        doc.ExportAsFixedFormat(
            OutputFileName=pdf_file,
            ExportFormat=17,
            OpenAfterExport=False,
            OptimizeFor=0,  # wdExportOptimizeForPrint (維持高清晰與完整目錄書籤)
            CreateBookmarks=1  # wdExportCreateHeadingBookmarks
        )
        
        doc.Close(SaveChanges=False)
        doc = None
        
        if own_word:
            try:
                word.NormalTemplate.Saved = True
            except Exception:
                pass
            word.Quit()
            word = None
            pythoncom.CoUninitialize()
        
        # 等待檔案完全寫入落盤 (最長 10 秒，0.1s 輪詢立返)
        with console.status("等待 PDF 寫入...", spinner="dots"):
            timeout = 10
            start_time = time.time()
            while True:
                if os.path.exists(pdf_file) and os.path.getsize(pdf_file) > 0:
                    break
                if time.time() - start_time > timeout:
                    raise TimeoutError(f"PDF 生成逾時：{pdf_file}")
                time.sleep(0.1)
        
        ok(f"成功生成 PDF 檔案：{os.path.basename(pdf_file)}")
        debug(f"檔案大小：{os.path.getsize(pdf_file) / 1024:.2f} KB")
        
        return True
        
    except Exception as e:
        warn(f"轉換 PDF 時發生錯誤: {e}")
        if VERBOSE:
            console.print_exception()
        
        if doc is not None:
            try:
                doc.Close(SaveChanges=False)
            except Exception:
                pass
        if own_word and word is not None:
            try:
                word.Quit()
            except Exception:
                pass
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
            
        return False

def main():
    """主程式"""
    banner("Markdown 轉 DOCX/PDF 合併轉換工具")
    
    # 1. 收集 Markdown 檔案並按書名分組
    info("步驟 1: 收集 Markdown 檔案...")
    books = collect_markdown_files_by_book()
    
    if not books:
        err("未找到任何符合 書名_數字.md 格式的 Markdown 檔案")
        return 1

    enable_traditional = os.getenv("CONVERT_TO_TRADITIONAL", "1").strip().lower() not in ("0", "false", "no", "n")
    context_converter = None
    if enable_traditional:
        try:
            info("載入上下文式簡轉繁模型...")
            context_converter = ContextAwareChineseConverter(ConversionConfig())
        except Exception as e:
            err(f"無法載入簡轉繁模型：{e}")
            return 1
    else:
        info("依設定跳過簡轉繁模型載入，保留原文。")
    
    info(f"找到 {len(books)} 本書，共 {sum(len(files) for files in books.values())} 個檔案：")
    for book_name, files in books.items():
        console.print(f"\n[bold]【{book_name}】：{len(files)} 篇[/bold]")
        for i, file in enumerate(files, 1):
            article_num = get_article_number(file)
            debug(f"  {i}. {file} (第 {article_num} 篇)")
    
    # 優先使用 LibreOffice（與網頁版一致）；僅在找不到 LibreOffice 時預先啟動 Word COM 備援
    shared_word = None
    if find_soffice():
        debug("已偵測到 LibreOffice，PDF 轉換將與網頁版採用相同引擎。")
    else:
        try:
            import win32com.client
            import pythoncom
            pythoncom.CoInitialize()
            shared_word = win32com.client.DispatchEx('Word.Application')
            shared_word.Visible = False
            shared_word.DisplayAlerts = 0
            shared_word.ScreenUpdating = False
            try:
                shared_word.Options.CheckSpellingAsYouType = False
                shared_word.Options.CheckGrammarAsYouType = False
                shared_word.Options.Pagination = False
            except Exception:
                pass
        except Exception:
            shared_word = None

    # 2. 處理每本書
    plain()
    banner("開始逐書轉換")
    success_count = 0
    fail_count = 0
    
    try:
        progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
        )
        with progress:
            for book_idx, (book_name, files) in enumerate(books.items(), 1):
                task = progress.add_task(f"[cyan]{book_name}[/cyan]", total=4)
                debug(f"[{book_idx}/{len(books)}] 處理：{book_name}")

                # 合併檔案內容
                progress.update(task, description=f"[cyan]{book_name}[/cyan] 合併中")
                merge_task = progress.add_task("讀取檔案", total=len(files))
                merged_content = merge_markdown_files(files, progress=progress, task=merge_task)
                progress.remove_task(merge_task)
                progress.advance(task)

                if not merged_content:
                    progress.update(task, description=f"[red]✘ {book_name} 無法讀取[/red]")
                    warn(f"無法讀取 {book_name} 的內容")
                    fail_count += 1
                    continue

                debug(f"合併完成，總字數：{len(merged_content)} 字元")

                if enable_traditional and context_converter:
                    progress.update(task, description=f"[cyan]{book_name}[/cyan] 簡轉繁中")
                    s2t_task = progress.add_task("簡轉繁", total=len(merged_content))
                    try:
                        t_trans_start = time.time()
                        progress_state = {
                            "total": len(merged_content), "processed": 0,
                            "progress": progress, "task": s2t_task,
                        }
                        merged_content = convert_markdown_text(merged_content, context_converter, progress_state)
                        final_book_name = context_converter.convert(book_name)
                        debug(f"步驟 3 完成，簡轉繁耗時：{time.time() - t_trans_start:.2f} 秒")
                    except Exception as e:
                        progress.update(task, description=f"[red]✘ {book_name} 簡轉繁失敗[/red]")
                        err(f"簡轉繁失敗：{e}")
                        fail_count += 1
                        continue
                    finally:
                        progress.remove_task(s2t_task)
                    progress.advance(task)
                else:
                    final_book_name = book_name
                    progress.advance(task)

                # 轉換為 DOCX
                progress.update(task, description=f"[cyan]{book_name}[/cyan] 轉換 DOCX 中")
                debug("步驟 4: 轉換為 DOCX 格式...")
                output_file = f"{final_book_name.replace('_', ' ')}.docx"

                if convert_to_docx(merged_content, output_file):
                    progress.advance(task)
                    # PDF 由已轉繁的 .docx 產生
                    progress.update(task, description=f"[cyan]{book_name}[/cyan] 轉換 PDF 中")
                    debug("步驟 5: 轉換為 PDF 格式...")
                    convert_docx_to_pdf(output_file, word_app=shared_word)
                    progress.advance(task)
                    progress.update(task, description=f"[green]✔ {book_name} 完成[/green]")
                    success_count += 1
                else:
                    progress.update(task, description=f"[red]✘ {book_name} DOCX 轉換失敗[/red]")
                    fail_count += 1
    finally:
        if _WORD_PID:
            # [reason] Word 收到 Quit 後仍需 2~25 秒收尾，期間 COM RPC 通道執行緒會拖
            # 住本程序無法終結；此時 Word 已閒置（doc 已 Close），直接終結毫秒級完成
            import ctypes
            _h = ctypes.windll.kernel32.OpenProcess(0x0001, 0, _WORD_PID[0])
            if _h:
                try:
                    ctypes.windll.kernel32.TerminateProcess(_h, 1)
                finally:
                    ctypes.windll.kernel32.CloseHandle(_h)
        elif shared_word is not None:
            # PID 取不到時的備援：優雅關閉（回到等待 Word 退場的舊路徑）
            try:
                shared_word.NormalTemplate.Saved = True
            except Exception:
                pass
            try:
                shared_word.Quit()
            except Exception:
                pass
        # [reason] COM proxy 一律不解構（見 _KEEPALIVE 註解）；程序由 __main__ 的
        # TerminateProcess 結束，改由 OS 直接回收
    
    # 總結
    plain()
    banner("轉換完成")
    if fail_count:
        err(f"成功：{success_count} 本，失敗：{fail_count} 本")
    else:
        ok(f"成功：{success_count} 本，失敗：{fail_count} 本")
    plain("已生成 DOCX 和 PDF 檔案")
    _KEEPALIVE.extend((shared_word, context_converter))
    
    return 0 if fail_count == 0 else 1

if __name__ == '__main__':
    _code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    # [reason] 同 main.py：跳過 interpreter 收尾對 COM proxy 的解構與 ole32 rundown，
    # 由 OS 直接終結程序（Word 已於 main() finally 內終結）
    import ctypes
    ctypes.windll.kernel32.TerminateProcess(
        ctypes.windll.kernel32.GetCurrentProcess(), _code)

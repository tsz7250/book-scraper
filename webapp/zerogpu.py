"""HF 專用推論邊界：GPU 子程序不接收進度 queue、鎖或網路 session。"""
import spaces

from convert_md_to_docx import ContextAwareChineseConverter, ConversionConfig


# ZeroGPU 要求在模組啟動時配置 CUDA；此處不使用 CPU 動態量化。
_gpu_converter = ContextAwareChineseConverter(
    ConversionConfig(device="cuda", model_name="google-bert/bert-base-chinese")
)

# 每次配置的累積字元上限：25K 字約數十個 BERT 批次，60 秒內有足夠餘裕。
# shortcut: 未用官方動態 duration，超長單區塊自成一組仍受 60 秒限制；有整本大書實測數據後再升級
_CHUNK_CHARS = 25000


@spaces.GPU(duration=60)
def convert_texts(texts):
    return [_gpu_converter.convert(text) for text in texts]


def _group_chunks(blocks):
    """依累積字元數分組；單區塊超過上限時自成一組，不切割區塊。"""
    chunks, current, total = [], [], 0
    for block in blocks:
        if current and total + len(block) > _CHUNK_CHARS:
            chunks.append(current)
            current, total = [], 0
        current.append(block)
        total += len(block)
    if current:
        chunks.append(current)
    return chunks


class ZeroGPUConverter:
    uses_zero_gpu = True

    def convert(self, text, progress_state=None):
        if not text:
            return text
        return self.convert_many([text], progress_state)[0]

    def convert_many(self, texts, progress_state=None):
        """多塊合批：每組一次 GPU 配置；進度在每組完成後回報並累加 processed。"""
        converted = []
        for chunk in _group_chunks(texts):
            try:
                results = convert_texts(chunk)
            except Exception as e:  # 配額、逾時等平台錯誤：保留原文以利診斷
                raise RuntimeError(f"GPU 推論失敗：{e}") from e
            if len(results) != len(chunk):
                raise RuntimeError("GPU 回傳區塊數不符")
            converted.extend(results)
            chunk_chars = sum(len(text) for text in chunk)
            if progress_state is not None:
                completed = progress_state.get("processed", 0) + chunk_chars
                progress = progress_state.get("progress")
                if progress is not None:
                    # GPU 完成後才由原 worker 回報進度，跨程序不傳遞 callback。
                    progress.update(progress_state["task"], completed=completed)
                progress_state["processed"] = completed
        return converted


converter = ZeroGPUConverter()

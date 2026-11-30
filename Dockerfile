# 書報爬蟲・線上版 — 本機／一般容器獨立建置（HF 免費路線用 Gradio SDK＋ZeroGPU，見 README）
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/home/user/.cache/huggingface \
    HOME=/home/user

# pandoc：Markdown → DOCX；LibreOffice：DOCX → PDF（書籤取自標題大綱層級）；
# fonts-noto-cjk：中文 PDF 必需，缺字會變方框
RUN apt-get update && apt-get install -y --no-install-recommends \
        pandoc libreoffice-writer fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user
WORKDIR /home/user/app
COPY webapp/requirements-web.txt .
RUN pip install --no-cache-dir "torch>=2.2" --index-url https://download.pytorch.org/whl/cpu \
    && pip freeze | grep -i '^torch==' > /tmp/torch-constraint.txt \
    && pip install --no-cache-dir -r requirements-web.txt -c /tmp/torch-constraint.txt \
    && pip check \
    && python -c "import torch; assert torch.version.cuda is None, 'CPU torch required'"

COPY --chown=user:user . .
USER user

# 建置期烘入簡轉繁模型（~400MB），喚醒免重下
RUN python -c "from transformers import AutoTokenizer, AutoModelForMaskedLM; \
    AutoTokenizer.from_pretrained('bert-base-chinese'); \
    AutoModelForMaskedLM.from_pretrained('bert-base-chinese')"

# HF Spaces 規範：容器須監聽 7860
EXPOSE 7860
CMD ["python", "webapp/app.py"]

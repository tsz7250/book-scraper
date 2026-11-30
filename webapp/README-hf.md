---
title: 書報爬蟲・線上版
emoji: 📚
colorFrom: red
colorTo: gray
sdk: gradio
sdk_version: 5.50.0
python_version: "3.12.12"
app_file: webapp/hf_app.py
preload_from_hub:
  - google-bert/bert-base-chinese config.json,model.safetensors,tokenizer.json,tokenizer_config.json,vocab.txt
---

# 書報爬蟲・線上版

Hugging Face Spaces 專用設定檔（比照 `webapp/requirements-hf.txt`，上傳至遠端根目錄作為 `README.md`）。完整專案說明請見 [GitHub 倉庫](https://github.com/tsz7250/book-scraper)。

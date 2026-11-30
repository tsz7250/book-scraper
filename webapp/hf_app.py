"""Gradio／ZeroGPU 入口；一般 CPU 部署仍執行 webapp/app.py。"""
import spaces  # 必須先於任何 torch／模型載入，讓 ZeroGPU 安裝 CUDA 模擬層。
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from webapp import pipeline

pipeline.initialize_zerogpu()

from webapp.app import launch

if __name__ == "__main__":
    launch()

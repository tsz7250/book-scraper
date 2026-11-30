"""ZeroGPU 邊界的離線測試，不要求安裝 spaces 或具備 CUDA。"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from packaging.requirements import Requirement

from webapp import pipeline


class ZeroGPUTests(unittest.TestCase):
    def test_hf_requirements_are_self_contained_and_cover_web_dependencies(self):
        folder = Path(__file__).parent
        hf_lines = [line.strip() for line in (folder / "requirements-hf.txt").read_text(
            encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
        web_lines = [line.strip() for line in (folder / "requirements-web.txt").read_text(
            encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
        self.assertTrue(all(not line.startswith("-") for line in hf_lines))
        hf_names = {Requirement(line).name.lower() for line in hf_lines}
        web_names = {Requirement(line).name.lower() for line in web_lines}
        self.assertTrue(web_names <= hf_names)
        self.assertIn("spaces", hf_names)

    def setUp(self):
        self.construct = Mock()
        self.inner = Mock()
        self.construct.return_value = self.inner
        self.decorate = Mock(side_effect=lambda **kwargs: lambda function: function)
        config = Mock(side_effect=lambda **kwargs: SimpleNamespace(**kwargs))
        modules = {
            "spaces": SimpleNamespace(GPU=self.decorate),
            "convert_md_to_docx": SimpleNamespace(
                ContextAwareChineseConverter=self.construct, ConversionConfig=config),
        }
        spec = importlib.util.spec_from_file_location(
            "_test_zerogpu", Path(__file__).with_name("zerogpu.py"))
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict("sys.modules", modules):
            spec.loader.exec_module(self.module)

    def test_model_device_and_gpu_duration(self):
        config = self.construct.call_args.args[0]
        self.assertEqual(config.device, "cuda")
        self.assertEqual(config.model_name, "google-bert/bert-base-chinese")
        self.decorate.assert_called_once_with(duration=60)

    def test_gpu_boundary_receives_only_text_list(self):
        progress = Mock()
        state = {"progress": progress, "task": "task", "processed": 5}
        with patch.object(self.module, "convert_texts", return_value=["繁體"]) as gpu:
            result = self.module.converter.convert("简体", progress_state=state)
        self.assertEqual(result, "繁體")
        gpu.assert_called_once_with(["简体"])
        progress.update.assert_called_once_with("task", completed=7)
        self.assertEqual(state["processed"], 7)

    def test_quota_error_is_not_silently_downgraded(self):
        progress = Mock()
        with patch.object(self.module, "convert_texts", side_effect=RuntimeError("GPU quota")):
            with self.assertRaisesRegex(RuntimeError, "GPU quota"):
                self.module.converter.convert(
                    "简体", progress_state={"progress": progress, "task": None})
        progress.update.assert_not_called()

    def test_empty_text_does_not_request_gpu(self):
        with patch.object(self.module, "convert_texts") as gpu:
            self.assertEqual(self.module.converter.convert(""), "")
        gpu.assert_not_called()

    def test_core_conversion_is_reused(self):
        self.inner.convert.return_value = "繁體"
        self.assertEqual(self.module.convert_texts(["简体"]), ["繁體"])
        self.inner.convert.assert_called_once_with("简体")

    def test_convert_many_groups_blocks_by_character_budget(self):
        calls = []

        def fake_gpu(texts):
            calls.append(list(texts))
            return [text + "*" for text in texts]

        with patch.object(self.module, "_CHUNK_CHARS", 10), \
             patch.object(self.module, "convert_texts", side_effect=fake_gpu):
            result = self.module.converter.convert_many(
                ["aaaaa", "bbbbb", "c" * 11, "d"])
        self.assertEqual(result, ["aaaaa*", "bbbbb*", "c" * 11 + "*", "d*"])
        self.assertEqual(calls, [["aaaaa", "bbbbb"], ["c" * 11], ["d"]])

    def test_convert_many_reports_progress_per_chunk(self):
        progress = Mock()
        state = {"progress": progress, "task": "t", "processed": 0}
        with patch.object(self.module, "_CHUNK_CHARS", 5), \
             patch.object(self.module, "convert_texts",
                          side_effect=lambda texts: list(texts)):
            result = self.module.converter.convert_many(["aaa", "bb", "c"], state)
        self.assertEqual(result, ["aaa", "bb", "c"])
        self.assertEqual(state["processed"], 6)
        self.assertEqual([call.kwargs["completed"] for call in progress.update.call_args_list],
                         [5, 6])

    def test_convert_many_empty_list_skips_gpu(self):
        with patch.object(self.module, "convert_texts") as gpu:
            self.assertEqual(self.module.converter.convert_many([]), [])
        gpu.assert_not_called()

    def test_initialization_uses_existing_singleton_seam(self):
        with patch.object(pipeline, "_converter", None), \
             patch.dict("sys.modules", {"webapp.zerogpu": self.module}):
            pipeline.initialize_zerogpu()
            self.assertIs(pipeline._get_converter(), self.module.converter)

    def test_explicit_cpu_device_does_not_follow_available_cuda(self):
        core = pipeline._load_convert()
        instance = object.__new__(core.ContextAwareChineseConverter)
        instance.config = SimpleNamespace(device="cpu", model_name="bert-base-chinese")
        model = Mock()
        with patch("transformers.AutoTokenizer.from_pretrained"), \
             patch("transformers.AutoModelForMaskedLM.from_pretrained", return_value=model), \
             patch.object(core.torch.cuda, "is_available", return_value=True), \
             patch.object(core.torch.quantization, "quantize_dynamic", return_value=model):
            instance._load_model()
        self.assertEqual(instance.device.type, "cpu")
        model.to.assert_not_called()


if __name__ == "__main__":
    unittest.main()

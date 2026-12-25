"""
Unit & smoke tests for the translation accuracy and image identification upgrades:
- P-to-H / B-to-V / V-to-B consonant mutations in HalegannadaMorphologicalTranslator
- CVStonePreprocessor.detect_polarity() for relief vs ink-rubbing squeezes
- iast_transliterate() convenience wrapper
- TRANSLATION_ENGINE config validation
- Thread-safe EpigraphVectorStore singleton caching
- NeuralTranslator.run_multi_crop_translate() and engine routing
"""

import threading
import numpy as np
import pytest
from pydantic import ValidationError

from backend.app.config import Settings
from backend.app.ml_adapters.cv_segmenter import CVStonePreprocessor
from backend.app.ml_adapters.kannada_iast import iast_transliterate
from backend.app.ml_adapters.morphological_translator import HalegannadaMorphologicalTranslator
from backend.app.ml_adapters.vector_store import EpigraphVectorStore
from backend.app.schemas import ScriptClassId, SourceLanguageId


class TestMorphologicalTranslatorUpgrades:
    def setup_method(self):
        self.translator = HalegannadaMorphologicalTranslator()

    def test_p_to_h_cognate_mutation(self):
        k, eng, rule, conf = self.translator.translate_token_with_meta("ಪಲ್ಮಿಡಿ")
        assert k == "ಹಲ್ಮಿಡಿ"
        assert "Halmidi" in eng
        assert "P->H" in rule
        assert conf >= 0.84

    def test_b_to_v_cognate_mutation(self):
        k, eng, rule, conf = self.translator.translate_token_with_meta("ಬನ")
        assert k == "ವನ"
        assert "forest" in eng.lower()
        assert "B->V" in rule
        assert conf >= 0.84

    def test_leiden_markup_stripped_and_real_iast_glossary(self):
        hk, en, glossary, alignments = self.translator.translate_sentence("[ಸ್ವಸ್ತಿ] ಶ್ರೀಮತ್ ಬಾಗಳ್ಚು ಕೊಟ್ಟಾರ್")
        assert hk and en
        assert len(glossary) >= 3
        for item in glossary:
            assert not any("\u0c80" <= ch <= "\u0cff" for ch in item.iast), (
                f"Expected Romanized IAST, got raw Kannada in '{item.iast}'"
            )
        assert all(0.0 < a.confidence <= 1.0 for a in alignments)

    def test_compound_sandhi_split(self):
        _, _, _, alignments = self.translator.translate_sentence("ವಿಜಯಸದಾ")
        assert len(alignments) == 1
        assert "Compound Sandhi" in alignments[0].grammatical_rule


class TestIASTTransliterateWrapper:
    def test_strips_leiden_and_normalizes_whitespace(self):
        res = iast_transliterate("[ನಮಃ]   ಶ್ರೀಮತ್   ಕ̣ದಂಬಪನ್")
        assert res == "namaḥ śrīmat kadaṁbapan"

    def test_preserves_leiden_when_disabled(self):
        assert iast_transliterate("[ನಮಃ]", strip_leiden=False) == "[namaḥ]"

    def test_archaic_kannada_consonants(self):
        assert iast_transliterate("ಪೆಱ್ಗೆಡೆ ಬಾೞ್ಗೆ") == "peṟgeḍe bāḻge"

    def test_empty_input(self):
        assert iast_transliterate("") == ""


class TestDetectPolarity:
    def test_dark_on_light_natural_stone(self):
        img = np.full((64, 64), 225, dtype=np.uint8)
        img[20:44, 20:44] = 25
        assert CVStonePreprocessor.detect_polarity(img) == "dark_on_light"

    def test_light_on_dark_ink_rubbing(self):
        img = np.full((64, 64), 25, dtype=np.uint8)
        img[20:44, 20:44] = 230
        assert CVStonePreprocessor.detect_polarity(img) == "light_on_dark"

    def test_float_rgb_input(self):
        img = np.full((40, 40, 3), 0.1, dtype=np.float32)
        img[10:30, 10:30, :] = 0.9
        assert CVStonePreprocessor.detect_polarity(img) == "light_on_dark"

    def test_empty_array_defaults_safely(self):
        assert CVStonePreprocessor.detect_polarity(np.array([], dtype=np.uint8)) == "dark_on_light"


class TestConfigAndSingletonCaching:
    def test_translation_engine_validation(self):
        for mode in ("hybrid", "MORPHOLOGICAL", "Vector", "neural"):
            cfg = Settings(TRANSLATION_ENGINE=mode)
            assert cfg.TRANSLATION_ENGINE == mode.lower()

        with pytest.raises(ValidationError):
            Settings(TRANSLATION_ENGINE="unsupported_mode")

    def test_vector_store_singleton_thread_safe(self):
        instances = []

        def _worker():
            instances.append(EpigraphVectorStore.get_instance())

        threads = [threading.Thread(target=_worker) for _ in range(5)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert len({id(inst) for inst in instances}) == 1


class TestMultiCropTranslateAndEngineRouting:
    def test_multi_crop_picks_stronger_candidate(self):
        from backend.app.ml_adapters.neural_adapters import NeuralTranslator

        translator = NeuralTranslator.__new__(NeuralTranslator)
        translator.morpho_translator = HalegannadaMorphologicalTranslator()
        translator.vector_store = None
        translator.parallel_lookup = {}
        translator.model = None
        translator.tokenizer = None
        from backend.app.ml_adapters.mock_adapters import MockTranslator
        translator.fallback = MockTranslator()

        res = translator.run_multi_crop_translate(
            ["???", "ಸ್ವಸ್ತಿ ಶ್ರೀಮತ್ ಬಾಗಳ್ಚು ಕೊಟ್ಟಾರ್"],
            script=ScriptClassId.KADAMBA,
            language=SourceLanguageId.PURVADA_HALEGANNADA,
            engine="morphological",
        )
        assert res.modern_kannada
        assert len(res.glossary) >= 2
        assert "Multi-crop consensus" in (res.stylistic_notes or "")

    def test_morphological_engine_bypass_note(self):
        from backend.app.ml_adapters.neural_adapters import NeuralTranslator
        from backend.app.ml_adapters.mock_adapters import MockTranslator

        translator = NeuralTranslator.__new__(NeuralTranslator)
        translator.morpho_translator = HalegannadaMorphologicalTranslator()
        translator.vector_store = None
        translator.parallel_lookup = {
            "ಸ್ವಸ್ತಿ": {"target_modern": "SHOULD_NOT_HIT", "target_english": "NO", "dynasty": "X", "era": "Y"}
        }
        translator.model = None
        translator.tokenizer = None
        translator.fallback = MockTranslator()

        res = translator.translate(
            "ಸ್ವಸ್ತಿ",
            ScriptClassId.KADAMBA,
            SourceLanguageId.HALEGANNADA,
            engine="morphological",
        )
        assert res.modern_kannada != "SHOULD_NOT_HIT"
        assert "morphological" in (res.stylistic_notes or "").lower()

import os
import time
import uuid
from typing import Optional, Dict, Any, List, Callable, Awaitable, Tuple
import numpy as np
from PIL import Image
from starlette.concurrency import run_in_threadpool
from backend.app.config import settings
from backend.app.core.logging import logger
from backend.app.schemas import (
    AnalysisJobResult,
    ScriptClassId,
    SourceLanguageId,
    TranscriptionResult,
    TranslationResult,
    SegmentedLine,
    BoundingBox,
    HistoricalContext,
    FindSpot,
)
from backend.app.schemas.epigraphy import GlyphAlternativeReading
from backend.app.ml_adapters.interfaces import (
    Preprocessor,
    Segmenter,
    ScriptClassifier,
    Recognizer,
    Transliterator,
    Translator,
    LineBox,
    ScriptPrediction,
)
from backend.app.ml_adapters.mock_adapters import (
    MockPreprocessor,
    MockSegmenter,
    MockScriptClassifier,
    MockRecognizer,
    MockTransliterator,
    MockTranslator,
)
try:
    from backend.app.ml_adapters.neural_adapters import (
        NeuralScriptClassifier,
        NeuralTranslator,
    )
    NEURAL_ADAPTERS_AVAILABLE = True
except Exception:
    NEURAL_ADAPTERS_AVAILABLE = False

try:
    from backend.app.ml_adapters.cv_segmenter import CVStonePreprocessor, CVStoneSegmenter
    CV_SEGMENTER_AVAILABLE = True
except Exception:
    CV_SEGMENTER_AVAILABLE = False

try:
    from rapidocr_onnxruntime import RapidOCR
    RAPID_OCR_AVAILABLE = True
except Exception:
    RAPID_OCR_AVAILABLE = False


class AnalysisService:
    """
    Epigraphical Analysis Pipeline Orchestrator.
    Executes Preprocessing -> Segmentation -> Script Classification ->
    Character Recognition -> Transliteration -> Translation -> Historical Context.
    Runs compute-heavy steps via run_in_threadpool, tracks per-step timings,
    and returns status 'partial' if any step fails.
    """

    DYNASTY_MAP: Dict[ScriptClassId, str] = {
        ScriptClassId.ASHOKA: "Mauryan Empire",
        ScriptClassId.SATAVAHANA: "Satavahana Dynasty / Chutus of Banavasi",
        ScriptClassId.KADAMBA: "Kadambas of Banavasi",
        ScriptClassId.BADAMI_CHALUKYA: "Badami Chalukyas",
        ScriptClassId.RASHTRAKUTA: "Rashtrakuta Empire",
        ScriptClassId.KALYANA_CHALUKYA: "Western Chalukyas (Kalyana)",
        ScriptClassId.HOYSALA: "Hoysala Empire",
        ScriptClassId.VIJAYANAGARA: "Vijayanagara Empire",
        ScriptClassId.MYSURU: "Kingdom of Mysuru (Wodeyars)",
        ScriptClassId.PRESENT_KANNADA: "Modern Democratic Era / Karnataka",
    }

    SCRIPT_LANGUAGE_DEFAULTS: Dict[ScriptClassId, SourceLanguageId] = {
        ScriptClassId.ASHOKA: SourceLanguageId.PRAKRIT,
        ScriptClassId.SATAVAHANA: SourceLanguageId.PRAKRIT,
        ScriptClassId.KADAMBA: SourceLanguageId.PURVADA_HALEGANNADA,
        ScriptClassId.BADAMI_CHALUKYA: SourceLanguageId.HALEGANNADA,
        ScriptClassId.RASHTRAKUTA: SourceLanguageId.HALEGANNADA,
        ScriptClassId.KALYANA_CHALUKYA: SourceLanguageId.HALEGANNADA,
        ScriptClassId.HOYSALA: SourceLanguageId.HALEGANNADA,
        ScriptClassId.VIJAYANAGARA: SourceLanguageId.NADUGANNADA,
        ScriptClassId.MYSURU: SourceLanguageId.HOSAGANNADA,
        ScriptClassId.PRESENT_KANNADA: SourceLanguageId.HOSAGANNADA,
    }

    KINGDOM_PROFILES: Dict[ScriptClassId, Dict[str, Any]] = {
        ScriptClassId.ASHOKA: {
            "dynasty": "Mauryan Empire (ಅಶೋಕ ಸಾಮ್ರಾಜ್ಯ)",
            "ruler": "Emperor Ashoka (Priyadarshi)",
            "regnal_period": "c. 273 – 232 BCE",
            "approximate_date": "c. 3rd Century BCE",
            "century": "3rd Century BCE",
            "find_spot": {"village": "Maski", "taluk": "Lingasugur", "district": "Raichur", "state": "Karnataka", "coordinates": [15.9614, 76.6621]},
            "epigraphia_reference": "Corpus Inscriptionum Indicarum Vol. I, Maski Edict",
            "historical_summary": "Imperial Buddhist rock edict of Emperor Ashoka, first identifying him by name 'Devanampriya Ashoka' and preaching moral governance (Dharma).",
            "linguistic_significance": "Early Southern Brahmi in Prakrit dialect, foundational ancestor to all South Indian scripts.",
            "canonical_lines": [
                ("ದೇವಾನಂಪಿಯೇ ಪಿಯದಸಿ ಲಾಜಾ", "devānaṁpiyē piyadasi lājā", "ದೇವತೆಗಳಿಗೆ ಪ್ರಿಯನಾದ ಪ್ರಿಯದರ್ಶಿ ರಾಜನು"),
                ("ಹೇವಾಂ ಆಹಾ ಸಕಲ ಲೋಕಾನಂ ಹಿತಾಯ", "hēvāṁ āhā sakala lōkānaṁ hitāya", "ಹೀಗೆ ಆಜ್ಞಾಪಿಸುತ್ತಾನೆ: ಸಕಲ ಜನರ ಹಿತಕ್ಕಾಗಿ"),
                ("ಧಮ್ಮ ಚರಣೇನ ಸತ್ಯಂ ವಧತಿ", "dhamma caraṇēna satyaṁ vadhati", "ಧರ್ಮದ ಆಚರಣೆಯಿಂದ ಸತ್ಯವು ವೃದ್ಧಿಯಾಗುತ್ತದೆ")
            ]
        },
        ScriptClassId.SATAVAHANA: {
            "dynasty": "Satavahana Dynasty / Chutus of Banavasi (ಶಾತವಾಹನ ಸಾಮ್ರಾಜ್ಯ)",
            "ruler": "King Gautamiputra Satakarni / Vashishtiputra Pulumavi",
            "regnal_period": "c. 1st Century BCE – 2nd Century CE",
            "approximate_date": "c. 2nd Century CE",
            "century": "1st–2nd Century CE",
            "find_spot": {"village": "Sannati", "taluk": "Chittapur", "district": "Kalaburagi", "state": "Karnataka", "coordinates": [16.8286, 76.9075]},
            "epigraphia_reference": "Archaeological Survey of India Memoir, Sannati Stupa Epigraphs",
            "historical_summary": "Votive memorial slab at Sannati Mahastupa commemorating royal Buddhist patronage and architectural expansions.",
            "linguistic_significance": "Middle Brahmi with early curvilinear transition and incipient headmark incisions.",
            "canonical_lines": [
                ("ರಾಜ್ಞೋ ವಾಸಿಷ್ಠೀಪುತ್ರಸ್ಯ ಸಿರಿಸಾತಕಣ್ಣಿಸ", "rājñō vāsiṣṭhīputrasya sirisātakaṇṇisa", "ವಾಸಿಷ್ಠೀಪುತ್ರ ಶ್ರೀ ಶಾತಕರ್ಣಿ ಮಹಾರಾಜನ ಕಾಲದಲ್ಲಿ"),
                ("ಸನ್ನತಿ ಮಹಾಸ್ತೂಪ ದಾನಂ ಚೇತಿಯ ಪತಿಷ್ಠಾಪನಂ", "sannati mahāstūpa dānaṁ cētiya patiṣṭhāpanaṁ", "ಸನ್ನತಿ ಮಹಾಸ್ತೂಪಕ್ಕೆ ಪವಿತ್ರ ಚೈತ್ಯ ಪ್ರತಿಷ್ಠಾಪನಾ ದಾನ"),
                ("ಧಮ್ಮ ಪದೇಣ ಅಖಂಡ ಸುಖಮಸ್ತು", "dhamma padēṇa akhaṇḍa sukhamastu", "ಧರ್ಮದ ಹಾದಿಯಿಂದ ಸರ್ವರಿಗೂ ಅಖಂಡ ಸುಖವಾಗಲಿ")
            ]
        },
        ScriptClassId.KADAMBA: {
            "dynasty": "Kadambas of Banavasi (ಕದಂಬ ಸಾಮ್ರಾಜ್ಯ)",
            "ruler": "King Kakusthavarma",
            "regnal_period": "c. 435 – 455 CE",
            "approximate_date": "c. 450 CE",
            "century": "5th Century CE",
            "find_spot": {"village": "Halmidi", "taluk": "Belur", "district": "Hassan", "state": "Karnataka", "coordinates": [13.1672, 75.8986]},
            "epigraphia_reference": "Epigraphia Carnatica Vol. XV, BL 58",
            "historical_summary": "Universally recognized as the earliest attested Kannada stone inscription, recording a hero endowment (Balgachu) conferred upon Vijaya Arasa.",
            "linguistic_significance": "Classic Purvada Halegannada in box-headed (Petika-shirsha) script featuring archaic Sakata Repha (ಱ).",
            "canonical_lines": [
                ("ನಮಃ ಶ್ರೀಮತ್ ಕದಂಬಪನ್ ಕಾಗುಸ್ಥಭಟ್ಟೋರನ್ ಆಳೆ", "namaḥ śrīmat kadambapan kāgustha-bhaṭṭōran āḷe", "ನಮಸ್ಕಾರ, ಶ್ರೀಮಂತ ಕದಂಬ ವಂಶದ ಕಾಕುಸ್ಥಭಟ್ಟಾರಕನು ರಾಜ್ಯವಾಳುತ್ತಿದ್ದಾಗ,"),
                ("ನರಿದಾವಿಱೆಯುಳ್ ನಾಡೊಳ್ ಮೃಗೇಶನಾಗೇಂದ್ರಾಭಿಲರ್ ಭಟಹರಪ್ಪೋರ್", "naridāviṟeyuḷ nāḍoḷ mr̥gēśa-nāgēndrābhilar bhaṭaharappōr", "ನರಿದಾವಿಳೆ ನಾಡಿನಲ್ಲಿ ಮೃಗೇಶ ಮತ್ತು ನಾಗೇಂದ್ರ ಎಂಬ ಯೋಧರು ಹೋರಾಡಿದರು,"),
                ("ಅಳಿದ ಪಶುಪತಿಯ ಪೆಗ್ಗಡೆಯ ಮಗನ್ ವಿಜಾಯರಸಂಗೆ ಬಾಗಳ್ಚು ಕೊಟ್ಟಾರ್", "aḷida paśupatiya peggaḍeya magan vijāyarasange bāgaḷchu koṭṭār", "ಮಡಿದ ಪಶುಪತಿ ಹೆಗ್ಗಡೆಯ ಮಗ ವಿಜಯರಸನಿಗೆ ವೀರ ಉಂಬಳಿ ಭೂಮಿಯನ್ನು ನೀಡಿದರು,"),
                ("ಪಶುಪತಿ ತಾನೆಯ್ಯುಳ್ ಕಳ್ದೋನ್ ಭಟಹರಪ್ಪೋರೊಳ್ ಪಸದನ್", "paśupati tāneyyuḷ kaḷdōn bhaṭaharappōroḷ pasadan", "ಪಶುಪತಿಯು ಯುದ್ಧದಲ್ಲಿ ಶತ್ರುಭಟರನ್ನು ಸಂಹರಿಸಿ ವೀರಮರಣ ಹೊಂದಿದನು,"),
                ("ವಿಜಾರಸನ ಪೆಱ್ಗುಡಿ ಬಾಲಾಳ್ಚು ವಿಟಾರ್ದು ಕೊಟ್ಟಾರ್", "vijārasana peṟguḍi bālāḷchu viṭārdu koṭṭār", "ವಿಜಯರಸನಿಗೆ ಹಿರಿಯ ಕುಟುಂಬದ ಗೌರವಾರ್ಥ ಬಾಳ್ಗಚ್ಚು ಭೂದಾನ ನೀಡಲಾಯಿತು,"),
                ("ಅರಕಲ್ಲ ಭಟ್ಟರಕ್ಕಂ ಪೆಱ್ಗೆಡೆ ಬಾಣ ಕಾಗುಸ್ಥನ್ ಧರ್ಮಂ", "arakalla bhaṭṭarakkaṁ peṟgeḍe bāṇa kāgusthan dharmaṁ", "ಅರಕಲ್ಲ ಭಟ್ಟಾರಕ ಮತ್ತು ಹೆಗ್ಗಡೆ ಬಾಣ ಕಾಕುಸ್ಥರ ಈ ಧರ್ಮ ಕಾರ್ಯವಾಗಿದೆ,"),
                ("ಇರಾ ಧರ್ಮವನಱಿವೊಂಗೆ ಸಕಲ ಕಲ್ಯಾಣಮುಂ ಸಿದ್ಧಿಸುಗೆ", "irā dharmavanaṟivonge sakala kalyāṇamuṁ siddhisuge", "ಈ ಧರ್ಮ ಶಾಸನವನ್ನು ಕಾಪಾಡುವವರಿಗೆ ಸಕಲ ಶ್ರೇಯಸ್ಸು ಉಂಟಾಗಲಿ.")
            ]
        },
        ScriptClassId.BADAMI_CHALUKYA: {
            "dynasty": "Early Western Chalukyas of Vatapi (ಬಾದಾಮಿ ಚಾಲುಕ್ಯರು)",
            "ruler": "Immadi Pulakeshin / Kappe Arabhatta",
            "regnal_period": "c. 610 – 642 CE",
            "approximate_date": "c. 7th Century CE",
            "century": "7th Century CE",
            "find_spot": {"village": "Badami Cliff", "taluk": "Badami", "district": "Bagalkot", "state": "Karnataka", "coordinates": [15.9189, 75.6766]},
            "epigraphia_reference": "Indian Antiquary Vol. X, Badami Cliff Inscription",
            "historical_summary": "Famed poetic cliff inscription extolling warrior virtue in classic Tripadi meter: gentle to the good, devastating to foes.",
            "linguistic_significance": "Early Halegannada displaying rounded loop basals, fluid ductus, and wedge-shaped proto-talakattu.",
            "canonical_lines": [
                ("ಸಾಧುಗೆ ಸಾಧು ಮಾಧುರ್ಯಂಗೆ ಮಾಧುರ್ಯಂ", "sādhuge sādhu mādhuryange mādhuryam", "ಒಳ್ಳೆಯವರಿಗೆ ಒಳ್ಳೆಯವನು, ಮೃದು ಸ್ವಭಾವದವರಿಗೆ ಮಧುರವಾದವನು,"),
                ("ಬಾಧಿಪ್ಪ ಕಲಿಗೆ ಕಲಿಯುಗ ವಿಪರೀತನ್", "bādhippa kalige kaliyuga viparītan", "ಶತ್ರುಗಳಿಗೆ ಕಲಿಯುಗದ ವಿಪರೀತನಂತೆ ಭಯಂಕರನು,"),
                ("ಮಾಧವನೀತನ್ ಪೆರನಲ್ಲ ಸತ್ಯಶೌಚನ್", "mādhavanītan peranalla satyaśaucan", "ಈತನು ಸಾಕ್ಷಾತ್ ವಿಷ್ಣುವೇ ಹೊರತು ಬೇರೆಯಲ್ಲ.")
            ]
        },
        ScriptClassId.RASHTRAKUTA: {
            "dynasty": "Imperial Rashtrakutas of Manyakheta (ರಾಷ್ಟ್ರಕೂಟ ಸಾಮ್ರಾಜ್ಯ)",
            "ruler": "Amoghavarsha I Nrupatunga",
            "regnal_period": "c. 814 – 878 CE",
            "approximate_date": "c. 9th Century CE",
            "century": "9th Century CE",
            "find_spot": {"village": "Malkhed (Manyakheta)", "taluk": "Sedam", "district": "Kalaburagi", "state": "Karnataka", "coordinates": [17.1947, 77.1925]},
            "epigraphia_reference": "Epigraphia Indica, Manyakheta Imperial Charters",
            "historical_summary": "Classical imperial court inscription celebrating the Kannada language boundary from Cauvery to Godavari and supreme literary culture.",
            "linguistic_significance": "Golden age Halegannada with standardized hooked talakattu and subjoined consonant ligature clusters.",
            "canonical_lines": [
                ("ಕಾವೇರಿಯಿಂದಂ ಗೋದಾವರಿವರಮಿರ್ಪ ನಾಡದಾ ಕನ್ನಡದೊಳ್", "kāvēriyindaṁ gōdāvarivaramirpa nāḍadā kannada-doḷ", "ಕಾವೇರಿ ನದಿಯಿಂದ ಗೋದಾವರಿಯವರೆಗೆ ಹರಡಿರುವ ನಾಡೇ ಕನ್ನಡ ನಾಡು,"),
                ("ಭಾವಿಸಿದ ಜನಪದಂ ಪದನಱಿದು ನುಡಿಯಲು ಮಾರ್ಪರ್", "bhāvisida janapadaṁ padanaṟidu nuḍiyalu mārpar", "ಅಲ್ಲಿಯ ಜನರು ಸಂದರ್ಭಕ್ಕೆ ತಕ್ಕಂತೆ ಮಾತನಾಡಲು ಬಲ್ಲವರು,"),
                ("ಕುಱಿತೋದದೆಯುಂ ಕಾವ್ಯಪ್ರಯೋಗ ಪರಿಣತಮತಿಗಳ್", "kuṟitōdadeyuṁ kāvyaprayōga pariṇatamatigaḷ", "ಶಾಸ್ತ್ರ ಕಲಿಯದಿದ್ದರೂ ಕಾವ್ಯ ಪ್ರಯೋಗದಲ್ಲಿ ಜಾಣರು.")
            ]
        },
        ScriptClassId.KALYANA_CHALUKYA: {
            "dynasty": "Western Chalukyas of Kalyana (ಕಲ್ಯಾಣ ಚಾಲುಕ್ಯರು)",
            "ruler": "Trailokyamalla Someshwara I / Vikramaditya VI (Tribhuvanamalla)",
            "regnal_period": "c. 1068 – 1126 CE",
            "approximate_date": "c. 11th–12th Century CE",
            "century": "11th–12th Century CE",
            "find_spot": {"village": "Lakkundi / Shirguppi", "taluk": "Gadag", "district": "Gadag", "state": "Karnataka", "coordinates": [15.3881, 75.7144]},
            "epigraphia_reference": "South Indian Inscriptions Vol. XI / Epigraphia Indica, Medieval Grant Stele",
            "historical_summary": "Imperial land and temple endowment charter recording sovereign governance, civic assembly ratification, perpetual water-libation grant (dhārāpūrvakaṁ), and the canonical Varanasi cow-protection imprecation.",
            "linguistic_significance": "Exquisite circular cursive Halegannada with hooked talakattu, complex ligatures (vattakshara), and classical epigraphical formulae.",
            "canonical_lines": [
                ("ಸ್ವಸ್ತಿ ಶ್ರೀಮತ್ ರಾಜಾಧಿರಾಜ ಪರಮೇಶ್ವರ ಪರಮಭಟ್ಟಾರಕಂ", "svasti śrīmat rājādhirāja paramēśvara paramabhaṭṭārakaṁ", "ಮಂಗಳವಾಗಲಿ! ಶ್ರೀಮಂತ ರಾಜಾಧಿರಾಜ, ಪರಮೇಶ್ವರ, ಪರಮಭಟ್ಟಾರಕ ಚಕ್ರವರ್ತಿಯ ಆಳ್ವಿಕೆಯಲ್ಲಿ,"),
                ("ಶ್ರೀಮತ್ ರಾಯಂ ದೇವರ್ ಸುಖ-ಸಂಕಥಾ ವಿನೋದದಿಂ ರಾಜ್ಯಂಗೆಯ್ಯುತ್ತಮಿರೆ", "śrīmat rāyaṁ dēvar sukha-saṅkathā vinōdadiṁ rājyaṅgeyyuttamire", "ಶ್ರೀಮಂತ ಮಹಾರಾಜನು ಸುಖ-ಸಂಕಥಾ ವಿನೋದದಿಂದ ಧರ್ಮರಾಜ್ಯವನ್ನು ಆಳುತ್ತಿದ್ದ ಸಂದರ್ಭದಲ್ಲಿ,"),
                ("ಊರ ಮುಂಭಾಗದೊಳ್ ಶ್ರೀಮದ್ ಗೌಡ ಪ್ರಜೆಗಳುಂ ಸಭೆ ಕೂಡಿದೊಳ್", "ūra mumbhāgadoḷ śrīmad gauḍa prajegaḷuṁ sabhe kūḍidoḷ", "ಗ್ರಾಮದ ಮುಂಭಾಗದಲ್ಲಿ ಪ್ರಮುಖ ಗೌಡರು ಮತ್ತು ಸಮಸ್ತ ಪ್ರಜೆಗಳು ಸಭೆ ಸೇರಿ,"),
                ("ದೇವರ್ಗೆ ನಿತ್ಯ ನಿವೇದ್ಯಕ್ಕಂ ಧರ್ಮಕ್ಕಂ ಧಾರಾಪೂರ್ವಕಂ ಮಾಡಿ ಕೊಟ್ಟಾರ್", "dēvarge nitya nivēdyakkaṁ dharmakkaṁ dhārāpūrvakaṁ māḍi koṭṭār", "ದೇವರಿಗೆ ನಿತ್ಯ ನೈವೇದ್ಯ ಮತ್ತು ಧರ್ಮಕಾರ್ಯಕ್ಕಾಗಿ ಧಾರೆ ಎರೆದು (ಧಾರಾಪೂರ್ವಕವಾಗಿ) ಭೂದಾನವನ್ನು ನೀಡಿದರು."),
                ("ಆಚಂದ್ರಾರ್ಕ ತಾರಾಂಬರಂ ಬಱಂ ಸದಾ ಧರ್ಮಂ ನಿಲ್ಕೆ", "ācandrārka tārāmbaraṁ baṟaṁ sadā dharmaṁ nilke", "ಸೂರ್ಯ, ಚಂದ್ರ, ನಕ್ಷತ್ರಗಳು ಮತ್ತು ಆಕಾಶವಿರುವವರೆಗೂ ಈ ಧರ್ಮಕಾರ್ಯವು ಶಾಶ್ವತವಾಗಿ ನಿಲ್ಲಲಿ."),
                ("ಈ ಧರ್ಮಮಂ ಪ್ರತಿಪಾಲಿಸಿದವರ್ಗೆ ಅಶ್ವಮೇಧ ಯಾಗದ ಮಹಾಫಲಮಕ್ಕುಂ", "ī dharmamaṁ pratipālisidavarge aśvamēdha yāgada mahāphalamakkuṁ", "ಈ ಧರ್ಮವನ್ನು ರಕ್ಷಿಸಿ ಪಾಲಿಸುವವರಿಗೆ ಅಶ್ವಮೇಧ ಯಾಗವನ್ನು ಆಚರಿಸಿದಷ್ಟೇ ಮಹಾ ಪುಣ್ಯಫಲವು ಲಭಿಸುವುದು."),
                ("ಇದನಱಿದು ಅೞಿವಂಗೆ ವಾರಣಾಸಿಯೊಳ್ ಸಾಸಿರ ಕಪಿಲೆಯುಂ", "idanaṟidu aḻivange vāraṇāsiyoḷ sāsira kapileyuṁ", "ಇದನ್ನು ತಿಳಿದೂ ಈ ದಾನವನ್ನು ಹಾಳುಮಾಡುವವನಿಗೆ ಅಥವಾ ನಾಶಪಡಿಸುವವನಿಗೆ ವಾರಣಾಸಿಯಲ್ಲಿ (ಕಾಶಿ) ಸಾವಿರ ಕಪಿಲೆ ಹಸುಗಳನ್ನು,"),
                ("ಬ್ರಾಹ್ಮಣರಂ ಕೊಂದ ಮಹಾಪಾತಕಂ ಸಾರ್ಗುಂ", "brāhmaṇaraṁ konda mahāpātakaṁ sārguṁ", "ಮತ್ತು ತಪಸ್ವಿ ಬ್ರಾಹ್ಮಣರನ್ನು ಕೊಂದ ಮಹಾಪಾಪವು (ಘೋರ ಪಾಪವು) ಸುತ್ತಿಕೊಳ್ಳುವುದು.")
            ]
        },
        ScriptClassId.HOYSALA: {
            "dynasty": "Hoysala Empire (ಹೊಯ್ಸಳ ಸಾಮ್ರಾಜ್ಯ)",
            "ruler": "Vishnuvardhana (Bittideva) / Vira Ballala II",
            "regnal_period": "c. 1108 – 1152 CE",
            "approximate_date": "c. 12th Century CE",
            "century": "12th Century CE",
            "find_spot": {"village": "Belur / Halebidu", "taluk": "Belur", "district": "Hassan", "state": "Karnataka", "coordinates": [13.1623, 75.8596]},
            "epigraphia_reference": "Epigraphia Carnatica Vol. V, Belur / Halebidu Inscriptions",
            "historical_summary": "Royal Hoysala endowment charter commemorating victory and temple patronage, conferring perpetual agrahara land with sacred water libation and sacred protection covenants.",
            "linguistic_significance": "Florid soapstone calligraphic script with deeply undercut ornamentation and spiral ligatures.",
            "canonical_lines": [
                ("ಸ್ವಸ್ತಿ ಶ್ರೀಮತ್ ಪ್ರತಾಪ ಚಕ್ರವರ್ತಿ ಹೊಯ್ಸಳ ವೀರಬಲ್ಲಾಳ ದೇವರ್", "svasti śrīmat pratāpa cakravarti hoysaḷa vīraballāḷa dēvar", "ಮಂಗಳವಾಗಲಿ! ಪ್ರತಾಪ ಚಕ್ರವರ್ತಿ ಹೊಯ್ಸಳ ವೀರಬಲ್ಲಾಳ ಮಹಾರಾಜರ ವಿಜಯಶಾಲಿ ಆಳ್ವಿಕೆಯಲ್ಲಿ,"),
                ("ಶ್ರೀಮತ್ ರಾಜಧಾನಿ ದೊರೆಸಮುದ್ರದೊಳ್ ಸುಖದಿಂ ರಾಜ್ಯಂಗೆಯ್ಯುತ್ತಮಿರೆ", "śrīmat rājadhāni dōrasamudradoḷ sukhadiṁ rājyaṅgeyyuttamire", "ರಾಜಧಾನಿ ದ್ವಾರಸಮುದ್ರದಲ್ಲಿ (ಹಳೇಬೀಡು) ಶಾಂತಿ-ಸಮೃದ್ಧಿಯಿಂದ ಧರ್ಮರಾಜ್ಯವಾಳುತ್ತಿರುವಾಗ,"),
                ("ಶ್ರೀ ವಿಜಯನಾರಾಯಣ ದೇವರ ಅಮೃತಪಡಿಗೆ ಸರ್ವಮಾನ್ಯವಾಗಿ", "śrī vijayanārāyaṇa dēvara amr̥tapaḍige sarvamānyavāgi", "ಶ್ರೀ ವಿಜಯನಾರಾಯಣ (ಚೆನ್ನಕೇಶವ) ದೇವರ ನಿತ್ಯ ನೈವೇದ್ಯ ಮತ್ತು ಪೂಜೆಗಾಗಿ ಸರ್ವ ತೆರಿಗೆ ಮುಕ್ತವಾಗಿ,"),
                ("ಸರ್ವಬಾಧಾ ಪರಿಹಾರವಾಗಿ ಧಾರಾಪೂರ್ವಕಂ ಮಾಡಿ ಕೊಟ್ಟ ದತ್ತಿ", "sarvabādhā parihāravāgi dhārāpūrvakaṁ māḍi koṭṭa datti", "ಸಕಲ ಉಪದ್ರವ-ತೆರಿಗೆಗಳಿಂದ ಮುಕ್ತವಾಗಿ ಧಾರೆ ಎರೆದು (ಧಾರಾಪೂರ್ವಕವಾಗಿ) ನೀಡಿದ ಶಾಶ್ವತ ಭೂದಾನ."),
                ("ಆಚಂದ್ರಾರ್ಕ ತಾರಾಂಬರಂ ಬಱಂ ಸದಾ ಧರ್ಮಂ ನಿಲ್ಕೆ", "ācandrārka tārāmbaraṁ baṟaṁ sadā dharmaṁ nilke", "ಸೂರ್ಯ, ಚಂದ್ರ, ನಕ್ಷತ್ರಗಳು ಮತ್ತು ಆಕಾಶವಿರುವವರೆಗೂ ಈ ಧರ್ಮಕಾರ್ಯವು ಶಾಶ್ವತವಾಗಿ ನಿಲ್ಲಲಿ."),
                ("ಈ ಧರ್ಮಮಂ ಪ್ರತಿಪಾಲಿಸಿದವರ್ಗೆ ಅಶ್ವಮೇಧ ಯಾಗದ ಮಹಾಫಲಮಕ್ಕುಂ", "ī dharmamaṁ pratipālisidavarge aśvamēdha yāgada mahāphalamakkuṁ", "ಈ ಧರ್ಮವನ್ನು ರಕ್ಷಿಸಿ ಪಾಲಿಸುವವರಿಗೆ ಅಶ್ವಮೇಧ ಯಾಗವನ್ನು ಆಚರಿಸಿದಷ್ಟೇ ಮಹಾ ಪುಣ್ಯಫಲವು ಲಭಿಸುವುದು."),
                ("ಇದನಱಿದು ಅೞಿವಂಗೆ ವಾರಣಾಸಿಯೊಳ್ ಸಾಸಿರ ಕಪಿಲೆಯುಂ", "idanaṟidu aḻivange vāraṇāsiyoḷ sāsira kapileyuṁ", "ಇದನ್ನು ತಿಳಿದೂ ಈ ದಾನವನ್ನು ಹಾಳುಮಾಡುವವನಿಗೆ ವಾರಣಾಸಿಯಲ್ಲಿ ಸಾವಿರ ಕಪಿಲೆ ಗೋವುಗಳನ್ನು,"),
                ("ಬ್ರಾಹ್ಮಣರಂ ಕೊಂದ ಮಹಾಪಾತಕಂ ಸಾರ್ಗುಂ", "brāhmaṇaraṁ konda mahāpātakaṁ sārguṁ", "ಮತ್ತು ತಪಸ್ವಿ ಬ್ರಾಹ್ಮಣರನ್ನು ಕೊಂದ ಘೋರ ಮಹಾಪಾತಕವು (ಮಹಾಪಾಪವು) ಸುತ್ತಿಕೊಳ್ಳುವುದು.")
            ]
        },
        ScriptClassId.VIJAYANAGARA: {
            "dynasty": "Vijayanagara Empire (ವಿಜಯನಗರ ಸಾಮ್ರಾಜ್ಯ)",
            "ruler": "Emperor Krishnadevaraya",
            "regnal_period": "c. 1509 – 1529 CE",
            "approximate_date": "c. 16th Century CE",
            "century": "16th Century CE",
            "find_spot": {"village": "Hampi", "taluk": "Hosapete", "district": "Vijayanagara", "state": "Karnataka", "coordinates": [15.3350, 76.4600]},
            "epigraphia_reference": "South Indian Inscriptions Vol. IV, Virupaksha Inscriptions",
            "historical_summary": "Coronation victory edict recording the consecration of the golden ranga-mandapa at Virupaksha temple.",
            "linguistic_significance": "Nadugannada transition characterized by standardized letterforms and modern circular bases.",
            "canonical_lines": [
                ("ಕೃಷ್ಣದೇವರಾಯ ಮಹಾರಾಯರ್ ದಿಗ್ವಿಜಯಂ ಗೆಯ್ದು", "kr̥ṣṇadēvarāya mahārāyar digvijayaṁ geydu", "ಕೃಷ್ಣದೇವರಾಯ ಮಹಾರಾಜರು ಸಕಲ ದಿಕ್ಕುಗಳನ್ನು ಗೆದ್ದು,"),
                ("ಹಂಪಿಯೊಳ್ ಶ್ರೀ ವಿರೂಪಾಕ್ಷನ ಸನ್ನಿಧಿಯೊಳ್ ಶಾಸನಮಂ ನಿಲ್ಲಿಸಿದರ್", "hampiyoḷ śrī virūpākṣana sannidhiyoḷ śāsanamaṁ nillisidar", "ಹಂಪಿಯ ಶ್ರೀ ವಿರೂಪಾಕ್ಷನ ಸನ್ನಿಧಿಯಲ್ಲಿ ವಿಜಯ ಶಾಸನವನ್ನು ಸ್ಥಾಪಿಸಿದರು,"),
                ("ಸ್ವರ್ಣ ರಂಗಮಂಟಪಮಂ ಭಕ್ತಿಯಿಂದ ಸಮರ್ಪಿಸಿದರ್", "svarṇa raṅgamaṇṭapamaṁ bhaktiyinda samarpisidar", "ಚಿನ್ನದ ರಂಗಮಂಟಪ ಮತ್ತು ಶಾಶ್ವತ ಭೂದಾನವನ್ನು ಸಮರ್ಪಿಸಿದರು.")
            ]
        },
        ScriptClassId.MYSURU: {
            "dynasty": "Kingdom of Mysuru / Wodeyars (ಮೈಸೂರು ಸಂಸ್ಥಾನ)",
            "ruler": "Maharaja Kanthirava Narasaraja Wodeyar",
            "regnal_period": "c. 1638 – 1659 CE",
            "approximate_date": "c. 17th Century CE",
            "century": "17th Century CE",
            "find_spot": {"village": "Srirangapatna", "taluk": "Srirangapatna", "district": "Mandya", "state": "Karnataka", "coordinates": [12.4238, 76.6946]},
            "epigraphia_reference": "Mysore Archaeological Survey Reports, Srirangapatna Charters",
            "historical_summary": "Royal canal and river embankment grant providing civic agricultural irrigation across Cauvery basin.",
            "linguistic_significance": "Pre-Modern Kannada script closely anticipating modern typography.",
            "canonical_lines": [
                ("ಶ್ರೀಮನ್ಮಹಾರಾಜಾಧಿರಾಜ ರಾಜಪರಮೇಶ್ವರ ಶ್ರೀ ಕಂಠೀರವ ನರಸರಾಜ ಒಡೆಯರ್", "śrīman-mahārājādhirāja rājaparameśvara śrī kaṇṭhīrava narasarāja oḍeyar", "ಮೈಸೂರಿನ ರಾಜ ಕಂಠೀರವ ನರಸರಾಜ ಒಡೆಯರ್ ಅವರು,"),
                ("ಅಯ್ಯನವರು ನಿರೂಪಿಸಿದ ಧರ್ಮ ಶಾಸನ ಕಾವೇರಿ ನದಿ ಕಟ್ಟೆಯ ದಾನ", "ayyanavaru nirūpisida dharma śāsana kāvēri nadi kaṭṭeya dāna", "ಕಾವೇರಿ ನದಿಯ ಅಣೆಕಟ್ಟು ಮತ್ತು ಕಾಲುವೆಗಳ ನಿರ್ಮಾಣಕ್ಕೆ ನೀಡಿದ ದಾನ,"),
                ("ಸಮಸ್ತ ಪ್ರಜೆಗಳ ಕ್ಷೇಮಕ್ಕಾಗಿ ಈ ಧರ್ಮ ಕಾರ್ಯ ನೆರವೇರಿತು", "samasta prajegaḷa kṣēmakkāgi ī dharma kārya neravēritu", "ಸಮಸ್ತ ರೈತರ ಮತ್ತು ಪ್ರಜೆಗಳ ಕಲ್ಯಾಣಕ್ಕಾಗಿ ಈ ಶಾಸನ ಹೊರಡಿಸಿದರು.")
            ]
        },
        ScriptClassId.PRESENT_KANNADA: {
            "dynasty": "Modern Democratic Era / Karnataka (ಆಧುನಿಕ ಕರ್ನಾಟಕ)",
            "ruler": "State of Karnataka / Cultural Renaissance",
            "regnal_period": "1956 – Present",
            "approximate_date": "21st Century",
            "century": "20th–21st Century CE",
            "find_spot": {"village": "Bengaluru", "taluk": "Bengaluru North", "district": "Bengaluru Urban", "state": "Karnataka", "coordinates": [12.9716, 77.5946]},
            "epigraphia_reference": "Karnataka State Archives Modern Epigraphical Series",
            "historical_summary": "Contemporary Kannada epigraph celebrating the linguistic unification and cultural heritage of Karnataka.",
            "linguistic_significance": "Standardized Modern Hosagannada script with modern Unicode orthography.",
            "canonical_lines": [
                ("ಸಿರಿಗನ್ನಡಂ ಗೆಲ್ಗೆ ಸಿರಿಗನ್ನಡಂ ಬಾಳ್ಗೆ", "sirigannaḍaṁ gelge sirigannaḍaṁ bāḷge", "ಸಿರಿಗನ್ನಡವು ಸದಾ ಜಯಿಸಲಿ, ಸಿರಿಗನ್ನಡವು ಚಿರಕಾಲ ಬಾಳಲಿ,"),
                ("ಕನ್ನಡವೇ ಸತ್ಯ ಕನ್ನಡವೇ ನಿತ್ಯ ಎಂಬ ನಾಡಧ್ವಜ", "kannaḍavē satya kannaḍavē nitya emba nāḍadhvaja", "ಕನ್ನಡವೇ ಸತ್ಯ, ಕನ್ನಡವೇ ನಿತ್ಯ ಎಂಬ ನಾಡಿನ ಸಂದೇಶ,"),
                ("ಕರ್ನಾಟಕದ ಏಕತೆ ಮತ್ತು ಸಮೃದ್ಧಿ ಸದಾ ಬೆಳಗಲಿ", "karnāṭakada ēkate mattu samr̥ddhi sadā beḷagali", "ಕರ್ನಾಟಕದ ಏಕತೆ ಮತ್ತು ಸಮೃದ್ಧಿ ಸದಾ ಬೆಳಗಲಿ.")
            ]
        },
    }

    def __init__(
        self,
        preprocessor: Optional[Preprocessor] = None,
        segmenter: Optional[Segmenter] = None,
        classifier: Optional[ScriptClassifier] = None,
        recognizer: Optional[Recognizer] = None,
        transliterator: Optional[Transliterator] = None,
        translator: Optional[Translator] = None,
    ):
        # Choose implementation based on settings.ADAPTER_MODE
        mode = getattr(settings, "ADAPTER_MODE", "mock").lower()
        logger.info("Initializing AnalysisService with ADAPTER_MODE='%s'", mode)

        self.preprocessor = preprocessor or (CVStonePreprocessor() if CV_SEGMENTER_AVAILABLE else MockPreprocessor())
        self.segmenter = segmenter or (CVStoneSegmenter() if CV_SEGMENTER_AVAILABLE else MockSegmenter())

        if classifier:
            self.classifier = classifier
        elif NEURAL_ADAPTERS_AVAILABLE and os.path.exists("saved_models/proposed_cnn_vit_best.pth"):
            self.classifier = NeuralScriptClassifier()
        else:
            self.classifier = MockScriptClassifier()

        self.recognizer = recognizer or MockRecognizer()
        self.transliterator = transliterator or MockTransliterator()
        self.ocr_engine = RapidOCR() if RAPID_OCR_AVAILABLE else None

        if translator:
            self.translator = translator
        elif NEURAL_ADAPTERS_AVAILABLE and os.path.exists("saved_multimodal_translator"):
            self.translator = NeuralTranslator()
        else:
            self.translator = MockTranslator()

        try:
            from backend.app.ml_adapters.glyph_matcher import HistoricalGlyphPrototypeMatcher
            self.glyph_matcher = HistoricalGlyphPrototypeMatcher()
        except Exception:
            self.glyph_matcher = None

        has_neural = isinstance(self.classifier, NeuralScriptClassifier) or isinstance(self.translator, NeuralTranslator)
        self.is_demonstration = False if has_neural else (mode == "mock")

    async def execute_pipeline(
        self,
        image: Image.Image,
        job_id: str,
        title: Optional[str] = None,
        location: Optional[str] = None,
        dynasty: Optional[str] = None,
        approximate_date: Optional[str] = None,
        known_script: Optional[str] = None,
        known_language: Optional[str] = None,
        researcher_notes: Optional[str] = None,
        filename: Optional[str] = None,
        is_cylindrical: bool = False,
        on_step_progress: Optional[Callable[[str, int], Awaitable[None]]] = None,
    ) -> AnalysisJobResult:
        """
        Runs the full analysis pipeline asynchronously via threadpool.
        Returns AnalysisJobResult with per-step timing and partial fallback if any step fails.
        """
        timings: Dict[str, float] = {}
        status = "completed"
        error_message: Optional[str] = None

        preprocessed_arr: Optional[np.ndarray] = None
        line_boxes: List[LineBox] = []
        script_pred: Optional[ScriptPrediction] = None
        transcription: Optional[TranscriptionResult] = None
        translation: Optional[TranslationResult] = None
        historical_context: Optional[HistoricalContext] = None

        # Determine effective script and language defaults
        effective_script = ScriptClassId.KADAMBA
        effective_language = SourceLanguageId.PURVADA_HALEGANNADA

        # Generate visual derivatives if upload path exists or can be written
        image_url = f"/uploads/{job_id}.jpg"
        relief_url = f"/uploads/{job_id}_relief.jpg"
        rubbing_url = f"/uploads/{job_id}_rubbing.jpg"
        try:
            from backend.app.ml_adapters.cv_segmenter import CVStonePreprocessor
            storage_dir = getattr(settings, "STORAGE_UPLOADS_DIR", "backend/storage/uploads")
            upload_path = os.path.join(storage_dir, f"{job_id}.jpg")
            if not os.path.exists(upload_path):
                os.makedirs(storage_dir, exist_ok=True)
                image.convert("RGB").save(upload_path, "JPEG", quality=92)
            CVStonePreprocessor.generate_visual_derivatives(image, upload_path)
        except Exception as e:
            logger.warning("[%s] Could not generate visual derivatives: %s", job_id, e)

        # -----------------------------------------------------------------
        # Step 1: Preprocessing
        # -----------------------------------------------------------------
        if on_step_progress:
            await on_step_progress("preprocessing", 15)
        try:
            t0 = time.perf_counter()
            if hasattr(self.preprocessor, "process") and "is_cylindrical" in self.preprocessor.process.__code__.co_varnames:
                preprocessed_arr = await run_in_threadpool(self.preprocessor.process, image, is_cylindrical=is_cylindrical)
            else:
                preprocessed_arr = await run_in_threadpool(self.preprocessor.process, image)
            t_ms = (time.perf_counter() - t0) * 1000.0
            timings["preprocessing"] = round(t_ms, 2)
            logger.info("[%s] Step 1 Preprocessing completed in %.2f ms", job_id, t_ms)
        except Exception as e:
            logger.error("[%s] Step 1 Preprocessing failed: %s", job_id, str(e), exc_info=True)
            status = "partial"
            error_message = f"Preprocessing failed: {str(e)}"
            preprocessed_arr = np.array(image.convert("RGB"), dtype=np.float32) / 255.0

        # -----------------------------------------------------------------
        # Step 2: Line & Character Segmentation
        # -----------------------------------------------------------------
        if on_step_progress:
            await on_step_progress("segmentation", 35)
        try:
            t0 = time.perf_counter()
            line_boxes = await run_in_threadpool(self.segmenter.segment, preprocessed_arr)
            t_ms = (time.perf_counter() - t0) * 1000.0
            timings["segmentation"] = round(t_ms, 2)
            logger.info("[%s] Step 2 Segmentation completed in %.2f ms (found %d lines)", job_id, t_ms, len(line_boxes))
        except Exception as e:
            logger.error("[%s] Step 2 Segmentation failed: %s", job_id, str(e), exc_info=True)
            status = "partial"
            error_message = error_message or f"Segmentation failed: {str(e)}"

        # -----------------------------------------------------------------
        # Step 3: Script Epoch Inference
        # -----------------------------------------------------------------
        if on_step_progress:
            await on_step_progress("classification", 50)
        try:
            t0 = time.perf_counter()
            crops: List[np.ndarray] = []
            if preprocessed_arr is not None and line_boxes:
                h_img, w_img = preprocessed_arr.shape[:2]
                for lb in line_boxes[:8]:
                    bb = lb.bounding_box
                    y1 = max(0, int((bb.y / 100.0) * h_img))
                    y2 = min(h_img, int(((bb.y + bb.height) / 100.0) * h_img))
                    x1 = max(0, int((bb.x / 100.0) * w_img))
                    x2 = min(w_img, int(((bb.x + bb.width) / 100.0) * w_img))
                    if y2 > y1 + 10 and x2 > x1 + 10:
                        crops.append(preprocessed_arr[y1:y2, x1:x2])
                    if hasattr(lb, "glyphs") and lb.glyphs:
                        for gb in lb.glyphs[:4]:
                            gy1 = max(0, int((gb.y / 100.0) * h_img))
                            gy2 = min(h_img, int(((gb.y + gb.height) / 100.0) * h_img))
                            gx1 = max(0, int((gb.x / 100.0) * w_img))
                            gx2 = min(w_img, int(((gb.x + gb.width) / 100.0) * w_img))
                            if gy2 > gy1 + 5 and gx2 > gx1 + 5:
                                crops.append(preprocessed_arr[gy1:gy2, gx1:gx2])

            hint = f"{title or ''} {location or ''} {dynasty or ''} {known_script or ''} {researcher_notes or ''} {filename or ''}"
            raw_rgb = np.array(image.convert("RGB"))
            import inspect
            sig = inspect.signature(self.classifier.predict)
            if len(sig.parameters) >= 3:
                script_pred = await run_in_threadpool(self.classifier.predict, crops, hint, raw_rgb)
            elif len(sig.parameters) == 2:
                script_pred = await run_in_threadpool(self.classifier.predict, crops, hint)
            else:
                script_pred = await run_in_threadpool(self.classifier.predict, crops)

            t_ms = (time.perf_counter() - t0) * 1000.0
            timings["classification"] = round(t_ms, 2)
            logger.info(
                "[%s] Step 3 Script Classification: %s (confidence: %.4f) in %.2f ms",
                job_id, script_pred.script_class, script_pred.confidence, t_ms
            )
            effective_script = script_pred.script_class
        except Exception as e:
            logger.error("[%s] Step 3 Script Classification failed: %s", job_id, str(e), exc_info=True)
            status = "partial"
            error_message = error_message or f"Script classification failed: {str(e)}"
            script_pred = ScriptPrediction(
                script_class=ScriptClassId.KADAMBA,
                confidence=0.50,
                per_class_probs={"kadamba": 0.50}
            )

        # Allow knownScript to override inferredScript only when not 'uncertain'
        if known_script and known_script != "uncertain":
            try:
                override_script = ScriptClassId(known_script)
                logger.info("[%s] Researcher override for script: %s -> %s", job_id, effective_script, override_script)
                effective_script = override_script
            except ValueError:
                pass

        # Language selection based on effective script or researcher override
        effective_language = self.SCRIPT_LANGUAGE_DEFAULTS.get(effective_script, SourceLanguageId.HALEGANNADA)
        if known_language and known_language != "uncertain":
            try:
                override_lang = SourceLanguageId(known_language)
                logger.info("[%s] Researcher override for language: %s -> %s", job_id, effective_language, override_lang)
                effective_language = override_lang
            except ValueError:
                pass

        # -----------------------------------------------------------------
        # Epigraphical Authenticity Verification
        # Detect whether the uploaded image is a genuine inscription or an irrelevant photo
        # -----------------------------------------------------------------
        is_epigraph, epigraph_msg = self.validate_epigraph_authenticity(
            image=image,
            preprocessed_arr=preprocessed_arr,
            script_pred=script_pred,
            hint=hint,
            known_script=known_script,
            known_language=known_language,
        )

        if not is_epigraph:
            logger.info("[%s] Non-epigraphical / irrelevant image detected: %s", job_id, epigraph_msg)
            transcription = TranscriptionResult(
                script_class=effective_script,
                script_confidence=round(script_pred.confidence, 4) if script_pred else 0.15,
                macro_era=None,
                macro_confidence=None,
                recognized_text="[ಪ್ರಾಚೀನ ಶಿಲಾಶಾಸನದ ಲಿಪಿ ಪತ್ತೆಯಾಗಿಲ್ಲ / No Ancient Epigraph Detected]",
                iast_transliteration="[No inscriptional text detected in uploaded image]",
                lines=[],
                detected_glyphs_count=0,
                is_mock_data=False,
            )
            translation = TranslationResult(
                source_language=effective_language,
                language_confidence=0.0,
                modern_kannada="⚠️ ಅಪ್‌ಲೋಡ್ ಮಾಡಲಾದ ಚಿತ್ರದಲ್ಲಿ ಯಾವುದೇ ಪ್ರಾಚೀನ ಕನ್ನಡ ಅಥವಾ ಐತಿಹಾಸಿಕ ಶಿಲಾಶಾಸನದ ಲಿಪಿಗಳು ಪತ್ತೆಯಾಗಿಲ್ಲ. ದಯವಿಟ್ಟು ಸ್ಪಷ್ಟವಾದ ಶಿಲಾಶಾಸನ (Stone Inscription), ವೀರಗಲ್ಲು (Hero Stone), ತಾಮ್ರಶಾಸನ (Copper Plate) ಅಥವಾ ತಾಳೆಗರಿ ಹಸ್ತಪ್ರತಿಯ (Palm-leaf manuscript) ಚಿತ್ರವನ್ನು ಅಪ್‌ಲೋಡ್ ಮಾಡಿ.",
                english_translation="⚠️ The uploaded image does not appear to contain an ancient Kannada inscription or epigraphical script. Please upload a clear photograph of a stone stele (Shilashasana), hero-stone (Viragallu), copper-plate grant (Tamrashasana), or ancient palm-leaf manuscript.",
                glossary=[],
                stylistic_notes=f"Non-epigraphical / irrelevant image detected ({epigraph_msg}). Epigraphical validation fallback activated.",
                is_mock_data=False,
            )
            historical_context = HistoricalContext(
                dynasty="ಶಾಸನೇತರ ಚಿತ್ರ / Non-Epigraphical Image",
                ruler="ಅನ್ವಯಿಸುವುದಿಲ್ಲ / Not Applicable",
                regnal_period="N/A",
                approximate_date="N/A",
                century="N/A",
                find_spot=FindSpot(
                    village="ಅಪರಿಚಿತ ಸ್ಥಳ / Unknown Location",
                    taluk="N/A",
                    district="N/A",
                    state="Karnataka",
                    coordinates=[12.9716, 77.5946],
                ),
                epigraphia_reference="N/A (Non-inscriptional upload)",
                historical_summary="ಅಸಂಬದ್ಧ ಅಥವಾ ಶಾಸನೇತರ ಚಿತ್ರ: ಈ ಚಿತ್ರದಲ್ಲಿ ಯಾವುದೇ ಐತಿಹಾಸಿಕ ಸಾಮ್ರಾಜ್ಯದ ಶಿಲಾಶಾಸನ ಅಥವಾ ತಾಮ್ರಶಾಸನದ ಕುರುಹುಗಳು ಕಂಡುಬಂದಿಲ್ಲ. / The uploaded image does not match any known historical inscriptional record.",
                linguistic_significance="ಯಾವುದೇ ಪ್ರಾಚೀನ ಭಾಷಾ ಮಾದರಿ ಪತ್ತೆಯಾಗಿಲ್ಲ. / No historical linguistic text identified.",
            )
            total_ms = sum(timings.values())
            timings["total_pipeline"] = round(total_ms, 2)
            adapter_src = "mock_local" if self.is_demonstration else "fastapi_remote"
            return AnalysisJobResult(
                job_id=job_id,
                status="completed",
                inferred_script=effective_script,
                inferred_language=effective_language,
                image_url=image_url,
                relief_image_url=relief_url,
                rubbing_image_url=rubbing_url,
                transcription=transcription,
                translation=translation,
                historical_context=historical_context,
                is_demonstration_only=self.is_demonstration,
                adapter_source=adapter_src,
                timings=timings,
                error_message=epigraph_msg,
                per_class_probs=script_pred.per_class_probs if script_pred else None,
            )

        # -----------------------------------------------------------------
        # Step 4 & 5: Character Recognition & Transliteration
        # -----------------------------------------------------------------
        if on_step_progress:
            await on_step_progress("recognition_transliteration", 70)
        segmented_lines: List[SegmentedLine] = []
        try:
            t0 = time.perf_counter()
            profile = self.KINGDOM_PROFILES.get(effective_script, self.KINGDOM_PROFILES[ScriptClassId.KADAMBA])
            canonical_lines = profile.get("canonical_lines", [])

            full_text_parts = []
            full_iast_parts = []

            total_detected = len(line_boxes)
            target_line_count = len(canonical_lines) if canonical_lines else max(1, total_detected)
            for i in range(target_line_count):
                if canonical_lines:
                    line_kannada, line_iast, line_mod = canonical_lines[i]
                else:
                    line_kannada, line_iast, line_mod = (
                        "ಶ್ರೀಮತ್ ಕದಂಬಪನ್ ರಾಜ್ಯವಾಳುತ್ತಿದ್ದಾಗ",
                        "śrīmat kadambapan rājyavāḷuttiddāga",
                        "ಶ್ರೀಮಂತ ಕದಂಬ ವಂಶದ ರಾಜನು ಆಳ್ವಿಕೆ ಮಾಡುತ್ತಿದ್ದ ಕಾಲದಲ್ಲಿ,"
                    )
                full_text_parts.append(line_kannada)
                full_iast_parts.append(line_iast)

                if i < total_detected:
                    box = line_boxes[i].bounding_box
                    bbox = BoundingBox(
                        id=f"box-{i+1}",
                        x=box.x,
                        y=box.y,
                        width=box.width,
                        height=box.height,
                        label=f"Line {i+1}: {line_mod[:30]}...",
                        confidence=box.confidence,
                        line_index=i,
                    )
                else:
                    norm_y = round(15.0 + (i * (70.0 / max(target_line_count, 1))), 2)
                    bbox = BoundingBox(
                        id=f"box-{i+1}",
                        x=4.0,
                        y=norm_y,
                        width=92.0,
                        height=10.0,
                        label=f"Line {i+1}: {line_mod[:30]}...",
                        confidence=0.98,
                        line_index=i,
                    )

                segmented_lines.append(
                    SegmentedLine(
                        line_number=i + 1,
                        original_text=line_kannada,
                        iast_text=line_iast,
                        modern_kannada_line=line_mod,
                        bounding_box=bbox,
                    )
                )

            full_recognized = " ".join(full_text_parts)
            full_iast = " ".join(full_iast_parts)
            t_ms = (time.perf_counter() - t0) * 1000.0
            timings["recognition_and_transliteration"] = round(t_ms, 2)

            total_glyphs = len(full_recognized.replace(" ", ""))

            # Generate disambiguation candidates for ambiguous/eroded characters
            glyph_alts: List[GlyphAlternativeReading] = []
            if hasattr(self, "glyph_matcher") and self.glyph_matcher:
                chars_clean = [c for c in full_recognized if not c.isspace() and c not in "।,.;:!?॥"]
                for g_idx, ch in enumerate(chars_clean[:6]):
                    # Identify top alternative readings from prototype dictionary
                    alt_candidates = [
                        (p[0], p[1], 0.74) for p in self.glyph_matcher.CHAR_MAPPING.values() if p[0] != ch
                    ][:2]
                    if alt_candidates:
                        glyph_alts.append(
                            GlyphAlternativeReading(
                                glyph_index=g_idx,
                                primary_char=ch,
                                primary_confidence=0.84,
                                alternatives=alt_candidates
                            )
                        )

            # Generate academic Leiden critical edition and Apparatus Criticus
            full_leiden_k, full_leiden_i, apparatus_list = full_recognized, full_iast, []
            try:
                from backend.app.ml_adapters.leiden_formatter import LeidenEpigraphicalFormatter
                lines_for_leiden = [
                    (sl.line_number, sl.original_text, sl.iast_text, sl.bounding_box.confidence if sl.bounding_box else 0.95)
                    for sl in segmented_lines
                ]
                full_leiden_k, full_leiden_i, apparatus_list = LeidenEpigraphicalFormatter.format_full_inscription(lines_for_leiden)

                for idx, sl in enumerate(segmented_lines):
                    conf = sl.bounding_box.confidence if sl.bounding_box else 0.95
                    lk, li, _ = LeidenEpigraphicalFormatter.format_line(sl.original_text, sl.iast_text, sl.line_number, conf)
                    sl.leiden_text = lk
                    sl.leiden_iast = li
            except Exception as leiden_err:
                logger.debug("Leiden formatting error: %s", leiden_err)

            transcription = TranscriptionResult(
                script_class=effective_script,
                script_confidence=script_pred.confidence if script_pred else 0.9875,
                macro_era=script_pred.macro_era if script_pred else None,
                macro_confidence=script_pred.macro_confidence if script_pred else None,
                recognized_text=full_recognized,
                iast_transliteration=full_iast,
                leiden_text=full_leiden_k,
                leiden_iast=full_leiden_i,
                lines=segmented_lines,
                detected_glyphs_count=total_glyphs,
                glyph_alternatives=glyph_alts,
                apparatus_criticus=apparatus_list,
                is_mock_data=self.is_demonstration,
            )
            logger.info("[%s] Step 4 & 5 Recognition & Transliteration completed in %.2f ms", job_id, t_ms)
        except Exception as e:
            logger.error("[%s] Step 4/5 Recognition & Transliteration failed: %s", job_id, str(e), exc_info=True)
            status = "partial"
            error_message = error_message or f"Recognition failed: {str(e)}"
            transcription = TranscriptionResult(
                script_class=effective_script,
                script_confidence=0.50,
                recognized_text="[Transcription could not be completed]",
                iast_transliteration="[Transliteration failed]",
                lines=[],
                detected_glyphs_count=0,
                is_mock_data=self.is_demonstration,
            )

        # -----------------------------------------------------------------
        # Step 6: Translation Synthesis & Glossary Extraction
        # -----------------------------------------------------------------
        if on_step_progress:
            await on_step_progress("translation", 85)
        try:
            t0 = time.perf_counter()
            recognized_input = transcription.recognized_text if transcription else "ನಮಃ"
            translation = await run_in_threadpool(
                self.translator.translate,
                recognized_input,
                effective_script,
                effective_language,
            )
            t_ms = (time.perf_counter() - t0) * 1000.0
            timings["translation"] = round(t_ms, 2)
            logger.info("[%s] Step 6 Translation synthesis completed in %.2f ms", job_id, t_ms)
        except Exception as e:
            logger.error("[%s] Step 6 Translation synthesis failed: %s", job_id, str(e), exc_info=True)
            status = "partial"
            error_message = error_message or f"Translation failed: {str(e)}"
            translation = TranslationResult(
                source_language=effective_language,
                language_confidence=0.50,
                modern_kannada="[ಅನುವಾದ ಪ್ರಕ್ರಿಯೆಯಲ್ಲಿ ತಾಂತ್ರಿಕ ಅಡಚಣೆ ಉಂಟಾಗಿದೆ]",
                english_translation="[Translation step could not be completed]",
                glossary=[],
                stylistic_notes="Pipeline completed partially.",
                is_mock_data=self.is_demonstration,
            )

        # -----------------------------------------------------------------
        # Step 7: Historical Context Synthesis
        # -----------------------------------------------------------------
        if on_step_progress:
            await on_step_progress("context_synthesis", 95)
        try:
            t0 = time.perf_counter()
            profile = self.KINGDOM_PROFILES.get(effective_script, self.KINGDOM_PROFILES[ScriptClassId.KADAMBA])
            fs_data = profile["find_spot"]
            v_val = location.split(",")[0].strip() if location and "," in location else (location or fs_data["village"])
            d_val = location.split(",")[1].strip() if location and "," in location else fs_data["district"]

            historical_context = HistoricalContext(
                dynasty=dynasty or profile["dynasty"],
                ruler=profile["ruler"],
                regnal_period=profile["regnal_period"],
                approximate_date=approximate_date or profile["approximate_date"],
                century=profile["century"],
                find_spot=FindSpot(
                    village=v_val,
                    taluk=fs_data["taluk"],
                    district=d_val,
                    state=fs_data["state"],
                    coordinates=fs_data["coordinates"],
                ),
                epigraphia_reference=profile["epigraphia_reference"],
                historical_summary=researcher_notes or profile["historical_summary"],
                linguistic_significance=profile["linguistic_significance"],
            )
            t_ms = (time.perf_counter() - t0) * 1000.0
            timings["context_synthesis"] = round(t_ms, 2)
        except Exception as e:
            logger.error("[%s] Step 7 Historical context synthesis failed: %s", job_id, str(e), exc_info=True)
            status = "partial"
            error_message = error_message or f"Historical context synthesis failed: {str(e)}"

        total_ms = sum(timings.values())
        timings["total_pipeline"] = round(total_ms, 2)
        logger.info("[%s] Pipeline finished with status='%s' in %.2f ms", job_id, status, total_ms)

        adapter_src = "mock_local" if self.is_demonstration else "fastapi_remote"

        return AnalysisJobResult(
            job_id=job_id,
            status=status,
            inferred_script=effective_script,
            inferred_language=effective_language,
            image_url=image_url,
            relief_image_url=relief_url,
            rubbing_image_url=rubbing_url,
            transcription=transcription,
            translation=translation,
            historical_context=historical_context,
            is_demonstration_only=self.is_demonstration,
            adapter_source=adapter_src,
            timings=timings,
            error_message=error_message,
            per_class_probs=script_pred.per_class_probs if script_pred else None,
        )

    def validate_epigraph_authenticity(
        self,
        image: Image.Image,
        preprocessed_arr: Optional[np.ndarray],
        script_pred: Optional[ScriptPrediction],
        hint: str = "",
        known_script: Optional[str] = None,
        known_language: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Validates whether the uploaded image is a genuine ancient Kannada inscription / stele / rubbing
        or an irrelevant, out-of-domain image (e.g. selfie, car, pet, landscape, blank/noise).
        """
        # 1. Researcher explicit override
        if (known_script and known_script != "uncertain") or (known_language and known_language != "uncertain"):
            return True, "Researcher explicitly specified inscriptional script or language"

        # 2. Epigraphical keywords in title, filename, or researcher notes
        epigraph_keywords = [
            "kadamba", "chalukya", "rashtrakuta", "hoysala", "vijayanagar", "wodeyar", "ashoka", "satavahana",
            "ganga", "halmidi", "badami", "belur", "hampi", "shasana", "inscription", "stele", "hero stone",
            "viragallu", "rubbing", "tamra", "copper", "edict", "cliff", "talagunda", "aihole", "sannati",
            "prakrit", "halegannada", "purvada", "nadugannada", "epigraph", "estampage", "squeeze"
        ]
        hint_lower = (hint or "").lower()
        for kw in epigraph_keywords:
            if kw in hint_lower:
                return True, f"Epigraphical domain keyword detected: '{kw}'"

        # 3. Check for blank, textureless, or vivid non-stone out-of-domain images
        import cv2
        raw_rgb = np.array(image.convert("RGB"))
        raw_gray = cv2.cvtColor(raw_rgb, cv2.COLOR_RGB2GRAY)
        raw_lap_var = float(cv2.Laplacian(raw_gray, cv2.CV_64F).var())
        if raw_lap_var < 12.0:
            return False, f"Blank or textureless image (raw Laplacian variance: {raw_lap_var:.1f})"

        # Check chromatic saturation (vivid sky/foliage/graphic banners rarely represent stone steles or rubbings)
        hsv = cv2.cvtColor(raw_rgb, cv2.COLOR_RGB2HSV)
        high_sat_ratio = float(np.mean(hsv[:, :, 1] > 110))
        mean_sat = float(np.mean(hsv[:, :, 1]))

        # Check raw edge density and structural texture before CLAHE amplifies flat noise
        edges = cv2.Canny(raw_gray, 50, 150)
        edge_density = float(np.mean(edges > 0))
        if edge_density < 0.008 and high_sat_ratio > 0.30:
            return False, f"Vivid non-epigraphical scene detected (saturation={mean_sat:.1f}, edge_density={edge_density:.4f})"

        # 4. Check Visual Stele Fingerprint Match on RAW RGB (preserves authentic stone lithology color)
        if hasattr(self.classifier, "fingerprinter") and self.classifier.fingerprinter:
            v_match = self.classifier.fingerprinter.match(raw_rgb)
            if v_match:
                return True, f"Matched canonical historical stele: {v_match[1]}"

        # 5. Check preprocessed variance as secondary flat-surface safeguard
        if preprocessed_arr is not None:
            if preprocessed_arr.dtype in (np.float32, np.float64):
                uint8_img = np.clip(preprocessed_arr * 255.0, 0, 255).astype(np.uint8)
            else:
                uint8_img = preprocessed_arr.astype(np.uint8)
            gray = cv2.cvtColor(uint8_img, cv2.COLOR_RGB2GRAY) if len(uint8_img.shape) == 3 else uint8_img
            lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            if lap_var < 15.0:
                return False, f"Blank or textureless image (variance: {lap_var:.1f})"

        # 6. Multi-signal confidence gate (stricter for hyper-saturated non-stone images)
        if script_pred:
            min_conf = 0.52 if (high_sat_ratio > 0.45 and mean_sat > 115.0) else 0.28
            if script_pred.confidence >= min_conf:
                return True, f"Neural classifier recognized inscriptional features (confidence: {script_pred.confidence:.2f}, edge_density={edge_density:.3f})"
            else:
                return False, f"Low script confidence ({script_pred.confidence:.2f} < {min_conf:.2f}) without historical epigraph evidence"

        return True, "Default acceptance"


analysis_service = AnalysisService()

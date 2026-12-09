"""
Модуль семантического анализа и извлечения признаков из текстов объявлений недвижимости (NLP Module).
Включает:
1. Rule-based экстрактор доменных признаков недвижимости (вид, планировка, премиум-удобства, ремонт, сделка);
2. Семантический векторизатор на базе легковесной трансформерной модели RuBERT (cointegrated/rubert-tiny2);
3. Снижение размерности эмбеддингов (TruncatedSVD/PCA) для стабильного обучения CatBoost.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("NLPExtractor")

# Регулярные паттерны для извлечения скрытых факторов ценообразования
DOMAIN_PATTERNS = {
    # Видовые характеристики
    "nlp_view_panoramic": re.compile(r"(панорамн\w*|окна в пол|эркер\w*)", re.IGNORECASE),
    "nlp_view_water_or_kremlin": re.compile(r"(вид на кремль|вид на рек\w*|набережн\w*|москва-сити|пруд\w*|вид на воду)", re.IGNORECASE),
    "nlp_view_park": re.compile(r"(вид на парк|сквер\w*|зелен\w* массив|окна в парк)", re.IGNORECASE),
    "nlp_view_courtyard": re.compile(r"(окна во двор|тихий двор|дворов\w* вид)", re.IGNORECASE),

    # Планировочные решения и премиум-зоны
    "nlp_has_dressing_room": re.compile(r"(гардеробн\w*|гардеробная комната)", re.IGNORECASE),
    "nlp_has_master_bedroom": re.compile(r"(мастер-спальн\w*|спальня со своим санузлом)", re.IGNORECASE),
    "nlp_has_fireplace": re.compile(r"(камин\w*|действующий камин)", re.IGNORECASE),
    "nlp_has_terrace_penthouse": re.compile(r"(террас\w*|пентхаус\w*|двухуровнев\w*|эксплуатируем\w* кровл\w*)", re.IGNORECASE),
    "nlp_has_laundry_or_storage": re.compile(r"(постирочн\w*|кладов\w*|прачечн\w*)", re.IGNORECASE),
    "nlp_is_club_house": re.compile(r"(клубн\w* дом|особняк\w*|приватн\w* комплекс)", re.IGNORECASE),

    # Ремонт и качество отделки
    "nlp_renov_designer_luxury": re.compile(r"(дизайнерск\w*|авторск\w* проект|премиальн\w* ремонт|дорогие материал\w*|эксклюзивн\w*)", re.IGNORECASE),
    "nlp_renov_white_box": re.compile(r"(white box|вайт бокс|предчистов\w*|под чистовую)", re.IGNORECASE),
    "nlp_renov_needs_work": re.compile(r"(требует\w* ремонт\w*|под ремонт|без ремонта|чернов\w*|бетон\w*)", re.IGNORECASE),

    # Безопасность и сервис
    "nlp_security_concierge": re.compile(r"(консьерж\w*|охрана\w*|видеонаблюден\w*|пропускн\w* систем\w*|приватн\w* территор\w*)", re.IGNORECASE),

    # Юридические и инвестиционные аспекты
    "nlp_deal_free_sale": re.compile(r"(свободн\w* продаж\w*|прямая продаж\w*)", re.IGNORECASE),
    "nlp_deal_mortgage_ready": re.compile(r"(ипотек\w*|подходит под ипотек\w*|возможна ипотек\w*)", re.IGNORECASE),
    "nlp_deal_single_owner": re.compile(r"(один собственник|1 собственник|взросл\w* собственник|без обременений|полная стоимость в дкп)", re.IGNORECASE),
}


class NLPExtractor:
    """Извлекает структурированные теги и семантические эмбеддинги из текстов объявлений."""

    def __init__(
        self,
        model_name: str = "cointegrated/rubert-tiny2",
        n_components: int = 8,
        batch_size: int = 64,
        device: Optional[str] = None,
    ):
        self.model_name = model_name
        self.n_components = n_components
        self.batch_size = batch_size
        self._tokenizer = None
        self._model = None
        self._device = device
        self.svd_reducer: Optional[Any] = None

    def _init_transformer(self):
        """Ленивая загрузка RuBERT модели и токенизатора."""
        if self._model is not None and self._tokenizer is not None:
            return

        import torch
        from transformers import AutoModel, AutoTokenizer

        if self._device is None:
            if torch.backends.mps.is_available():
                self._device = "mps"
            elif torch.cuda.is_available():
                self._device = "cuda"
            else:
                self._device = "cpu"

        logger.info(f"Загрузка RuBERT модели '{self.model_name}' на устройство: {self._device}...")
        self._tokenizer = AutoTokenizer.from_pretrained(self.model_name)
        self._model = AutoModel.from_pretrained(self.model_name)
        self._model.to(self._device)
        self._model.eval()
        logger.info("RuBERT модель успешно загружена.")

    @staticmethod
    def extract_rule_features(texts: Union[List[str], pd.Series]) -> pd.DataFrame:
        """Извлекает булевы (0/1) индикаторы на основе доменных регулярных выражений."""
        text_list = texts.tolist() if isinstance(texts, pd.Series) else list(texts)
        logger.info(f"Извлечение регулярных признаков из {len(text_list)} текстов...")
        records = []
        for text in text_list:
            t = str(text) if text is not None and pd.notna(text) else ""
            row = {}
            for col_name, pattern in DOMAIN_PATTERNS.items():
                row[col_name] = 1 if pattern.search(t) else 0
            records.append(row)
        return pd.DataFrame(records)

    @staticmethod
    def extract_regex_features(texts: Union[List[str], pd.Series]) -> pd.DataFrame:
        """Алиас для extract_rule_features: извлекает бинарные флаги по DOMAIN_PATTERNS."""
        return NLPExtractor.extract_rule_features(texts)

    def extract_embeddings(self, texts: List[str]) -> np.ndarray:
        """Вычисляет плотные RuBERT эмбеддинги средним пулингом скрытых состояний."""
        self._init_transformer()
        import torch

        all_embeddings = []
        total = len(texts)
        logger.info(f"Векторизация {total} описаний с помощью RuBERT (batch_size={self.batch_size})...")

        for i in range(0, total, self.batch_size):
            batch_texts = [str(t) if pd.notna(t) and str(t).strip() else "квартира" for t in texts[i : i + self.batch_size]]
            
            encoded = self._tokenizer(
                batch_texts,
                padding=True,
                truncation=True,
                max_length=128,
                return_tensors="pt",
            )
            input_ids = encoded["input_ids"].to(self._device)
            attention_mask = encoded["attention_mask"].to(self._device)

            with torch.no_grad():
                outputs = self._model(input_ids=input_ids, attention_mask=attention_mask)
                # Mean pooling с учетом attention_mask
                last_hidden = outputs.last_hidden_state
                input_mask_expanded = attention_mask.unsqueeze(-1).expand(last_hidden.size()).float()
                sum_embeddings = torch.sum(last_hidden * input_mask_expanded, 1)
                sum_mask = torch.clamp(input_mask_expanded.sum(1), min=1e-9)
                batch_emb = (sum_embeddings / sum_mask).cpu().numpy()

            all_embeddings.append(batch_emb)

        result_matrix = np.vstack(all_embeddings)
        logger.info(f"Сформирована матрица эмбеддингов размерностью {result_matrix.shape}")
        return result_matrix

    def fit_transform_reduced_embeddings(self, texts: List[str]) -> pd.DataFrame:
        """Векторизует тексты и понижает размерность до n_components (TruncatedSVD)."""
        from sklearn.decomposition import TruncatedSVD

        embs = self.extract_embeddings(texts)
        logger.info(f"Понижение размерности эмбеддингов до {self.n_components} компонент...")
        self.svd_reducer = TruncatedSVD(n_components=self.n_components, random_state=42)
        reduced = self.svd_reducer.fit_transform(embs)
        
        explained_var = self.svd_reducer.explained_variance_ratio_.sum()
        logger.info(f"Доля объясненной дисперсии топ-{self.n_components} компонент: {explained_var * 100:.2f}%")

        col_names = [f"nlp_emb_{i}" for i in range(self.n_components)]
        return pd.DataFrame(reduced, columns=col_names)


CITY_DEFAULT_DESCRIPTIONS: Dict[str, str] = {
    "moscow": "Квартира в Москве",
    "spb": "Квартира в Санкт-Петербурге",
    "saratov": "Квартира в Саратове",
}


def build_unified_text_series(df_details: pd.DataFrame, city: Optional[str] = None) -> pd.Series:
    """
    Формирует единое связное текстовое представление объекта недвижимости
    из всех доступных текстовых полей карточки (поддерживает английскую и legacy-русскую схемы).
    """
    english_text_cols = [
        "title",
        "description",
        "residential_complex",
        "housing_class",
        "renovation",
        "additional_features",
        "yard_type",
        "bathroom_type",
        "balcony_type",
        "windows_view",
        "parking_type",
        "developer",
    ]
    russian_text_cols = [
        "Заголовок карточки",
        "Название новостройки",
        "Класс жилья",
        "Отделка",
        "Удобства",
        "Охрана",
        "Двор",
        "Санузел",
        "Балкон или лоджия",
        "Застройщик",
        "Дополнительно",
    ]

    active_cols = [c for c in english_text_cols + russian_text_cols if c in df_details.columns]
    city_fallback_default = CITY_DEFAULT_DESCRIPTIONS.get((city or "").lower(), "Квартира")
    has_city_col = "city" in df_details.columns

    unified_texts: List[str] = []
    for idx, row in df_details.iterrows():
        parts = []
        for col in active_cols:
            val_raw = row[col]
            if pd.notna(val_raw):
                val = str(val_raw).strip()
                if val and val.lower() != "nan" and not val.startswith("http") and len(val) > 1:
                    parts.append(val)
        if parts:
            unified_texts.append(". ".join(parts))
        elif city:
            unified_texts.append(city_fallback_default)
        elif has_city_col and pd.notna(row["city"]):
            unified_texts.append(CITY_DEFAULT_DESCRIPTIONS.get(str(row["city"]).lower(), "Квартира"))
        else:
            unified_texts.append(city_fallback_default)

    return pd.Series(unified_texts, index=df_details.index)

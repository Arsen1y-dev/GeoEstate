"""
Скрипт семантического NLP-обогащения датасетов недвижимости по целевым городам.
Обогащает датасет регулярными доменными признаками (и опционально 8 компонентами RuBERT-tiny2 эмбеддингов).
Сохраняет результат в data/processed/{city}/enriched_listings_v2_nlp.csv.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional

import pandas as pd

from pipeline.feature_engineering.nlp_extractor import NLPExtractor, build_unified_text_series

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("RunNLPEnrichment")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def run_nlp_enrichment(
    city: str = "moscow",
    input_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    with_embeddings: bool = True,
    batch_size: int = 128,
) -> pd.DataFrame:
    city_key = city.lower()
    enriched_path = input_path or (PROJECT_ROOT / "data" / "processed" / city_key / "enriched_listings.csv")
    out_path = output_path or (PROJECT_ROOT / "data" / "processed" / city_key / "enriched_listings_v2_nlp.csv")

    if not enriched_path.exists():
        raise FileNotFoundError(f"Файл {enriched_path} не найден.")

    logger.info("Загрузка обогащенного датасета из %s...", enriched_path)
    df_enriched = pd.read_csv(enriched_path, low_memory=False)
    logger.info("Загружен df_enriched (%s): %s", city_key, df_enriched.shape)

    logger.info("Формирование связных текстовых описаний лотов для %s...", city_key)
    texts = build_unified_text_series(df_enriched, city=city_key).tolist()

    extractor = NLPExtractor(n_components=8, batch_size=batch_size)
    rule_df = extractor.extract_regex_features(texts)
    logger.info("Сформированы регулярные NLP-признаки: %s", rule_df.shape)

    for col in rule_df.columns:
        df_enriched[col] = rule_df[col].values

    if with_embeddings:
        emb_df = extractor.fit_transform_reduced_embeddings(texts)
        logger.info("Сформированы компоненты RuBERT-эмбеддингов: %s", emb_df.shape)
        for col in emb_df.columns:
            df_enriched[col] = emb_df[col].values

    out_path.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Сохранение (%s) в %s...", df_enriched.shape, out_path)
    df_enriched.to_csv(out_path, index=False)
    logger.info("Успешно сохранено.")
    return df_enriched


def main() -> None:
    parser = argparse.ArgumentParser(description="Run NLP enrichment for enriched real estate listings")
    parser.add_argument("--city", type=str, default="moscow", help="Target city: moscow, spb, saratov, or all")
    parser.add_argument("--no-embeddings", action="store_true", help="Skip RuBERT embeddings and extract regex features only")
    parser.add_argument("--batch-size", type=int, default=128, help="Batch size for RuBERT inference")
    args = parser.parse_args()

    cities = ["moscow", "spb", "saratov"] if args.city.lower() == "all" else [args.city.lower()]
    for c in cities:
        try:
            run_nlp_enrichment(city=c, with_embeddings=not args.no_embeddings, batch_size=args.batch_size)
        except FileNotFoundError as exc:
            logger.error("%s", exc)
            sys.exit(1)


if __name__ == "__main__":
    main()

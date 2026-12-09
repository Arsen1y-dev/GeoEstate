#!/usr/bin/env python3
"""
Скрипт бенчмаркинга мультимодальной модели с NLP-признаками (RuBERT-tiny2 + Регулярные правила).
Сравнивает качество CatBoost Spatial (без NLP) против CatBoost Multimodal (Spatial + H3 + OSM + NLP).
Использует Spatial Block Cross-Validation (5 фолдов) по гексагонам H3 res 6 для гарантии отсутствия утечек.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Dict, List, Tuple

import catboost as cb
import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_absolute_percentage_error, mean_squared_error, r2_score

from ml_service.trainer import (
    BASELINE_CATEGORICAL_BINARY_FEATURES,
    BASELINE_NUMERICAL_FEATURES,
    GEO_SPATIAL_FEATURES,
    H3_CATEGORICAL_FEATURES,
    impute_fold_without_leakage,
    load_and_preprocess_dataset,
    spatial_block_kfold,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("BenchmarkNLP")

NLP_RULE_FEATURES = [
    "nlp_view_panoramic",
    "nlp_view_water_or_kremlin",
    "nlp_view_park",
    "nlp_view_courtyard",
    "nlp_has_dressing_room",
    "nlp_has_master_bedroom",
    "nlp_has_fireplace",
    "nlp_has_terrace_penthouse",
    "nlp_has_laundry_or_storage",
    "nlp_is_club_house",
    "nlp_renov_designer_luxury",
    "nlp_renov_white_box",
    "nlp_renov_needs_work",
    "nlp_security_concierge",
    "nlp_deal_free_sale",
    "nlp_deal_mortgage_ready",
    "nlp_deal_single_owner",
]

NLP_EMBED_FEATURES = [f"nlp_emb_{i}" for i in range(8)]


def run_nlp_benchmark():
    dataset_path = Path("data/processed/moscow/enriched_listings_v2_nlp.csv")
    metrics_output_path = Path("ml_service/models/evaluation_metrics_multimodal.json")
    model_output_path = Path("ml_service/models/catboost_multimodal_nlp_moscow.cbm")

    logger.info(f"Загрузка обогащенного датасета с NLP: {dataset_path}...")
    df = load_and_preprocess_dataset(dataset_path)

    # Заполнение пропусков для NLP-признаков (на случай NaN)
    for col in NLP_RULE_FEATURES:
        if col in df.columns:
            df[col] = df[col].fillna(0).astype(int)
    for col in NLP_EMBED_FEATURES:
        if col in df.columns:
            df[col] = df[col].fillna(0.0).astype(float)

    # Формирование списков признаков
    tab_features = [f for f in BASELINE_NUMERICAL_FEATURES + BASELINE_CATEGORICAL_BINARY_FEATURES if f in df.columns]
    spatial_features = tab_features + [f for f in GEO_SPATIAL_FEATURES if f in df.columns] + H3_CATEGORICAL_FEATURES
    multimodal_features = spatial_features + [f for f in NLP_RULE_FEATURES + NLP_EMBED_FEATURES if f in df.columns]

    logger.info(f"Базовых признаков: {len(tab_features)}")
    logger.info(f"Пространственных признаков (Spatial+H3): {len(spatial_features)}")
    logger.info(f"Мультимодальных признаков (Spatial+NLP): {len(multimodal_features)}")

    folds = spatial_block_kfold(df, n_splits=5, seed=42)

    results = {
        "CatBoost_Spatial_H3_OSM": [],
        "CatBoost_Multimodal_Spatial_NLP": [],
    }

    numerical_cols = [f for f in BASELINE_NUMERICAL_FEATURES + GEO_SPATIAL_FEATURES if f in df.columns]

    logger.info("Запуск Spatial Block Cross-Validation (5 фолдов) для валидации гипотезы о вкладе NLP...")

    for fold_idx, (train_idx, val_idx) in enumerate(folds):
        train_df, val_df, _ = impute_fold_without_leakage(
            df.iloc[train_idx], df.iloc[val_idx], numerical_cols
        )

        y_train = train_df["price"].values
        y_val = val_df["price"].values

        # 1. CatBoost Spatial H3+OSM (без NLP)
        cb_spatial = cb.CatBoostRegressor(
            iterations=700,
            learning_rate=0.05,
            depth=7,
            cat_features=H3_CATEGORICAL_FEATURES,
            loss_function="MAE",
            verbose=False,
            random_seed=42,
        )
        cb_spatial.fit(
            train_df[spatial_features],
            y_train,
            eval_set=(val_df[spatial_features], y_val),
        )
        pred_spatial = cb_spatial.predict(val_df[spatial_features])
        mape_spatial = mean_absolute_percentage_error(y_val, pred_spatial) * 100.0
        mae_spatial = mean_absolute_error(y_val, pred_spatial)
        r2_spatial = r2_score(y_val, pred_spatial)
        results["CatBoost_Spatial_H3_OSM"].append({
            "MAE": round(float(mae_spatial), 2),
            "MAPE_pct": round(float(mape_spatial), 2),
            "R2": round(float(r2_spatial), 4),
        })

        # 2. CatBoost Multimodal (Spatial + H3 + OSM + NLP)
        cb_multi = cb.CatBoostRegressor(
            iterations=700,
            learning_rate=0.05,
            depth=7,
            cat_features=H3_CATEGORICAL_FEATURES,
            loss_function="MAE",
            verbose=False,
            random_seed=42,
        )
        cb_multi.fit(
            train_df[multimodal_features],
            y_train,
            eval_set=(val_df[multimodal_features], y_val),
        )
        pred_multi = cb_multi.predict(val_df[multimodal_features])
        mape_multi = mean_absolute_percentage_error(y_val, pred_multi) * 100.0
        mae_multi = mean_absolute_error(y_val, pred_multi)
        r2_multi = r2_score(y_val, pred_multi)
        results["CatBoost_Multimodal_Spatial_NLP"].append({
            "MAE": round(float(mae_multi), 2),
            "MAPE_pct": round(float(mape_multi), 2),
            "R2": round(float(r2_multi), 4),
        })

        logger.info(
            f"Фолд {fold_idx + 1}/5: "
            f"Spatial MAPE={mape_spatial:.2f}% | "
            f"Multimodal (NLP) MAPE={mape_multi:.2f}% "
            f"(Дельта: {mape_spatial - mape_multi:+.2f} п.п.)"
        )

    # Итоговые агрегаты
    summary = {}
    for name, m_list in results.items():
        summary[name] = {
            "MAE_mean": round(float(np.mean([m["MAE"] for m in m_list])), 2),
            "MAPE_mean_pct": round(float(np.mean([m["MAPE_pct"] for m in m_list])), 2),
            "R2_mean": round(float(np.mean([m["R2"] for m in m_list])), 4),
        }

    delta_mape = summary["CatBoost_Spatial_H3_OSM"]["MAPE_mean_pct"] - summary["CatBoost_Multimodal_Spatial_NLP"]["MAPE_mean_pct"]
    logger.info("=" * 60)
    logger.info(f"ИТОГИ КРОСС-ВАЛИДАЦИИ:")
    logger.info(f"  Без NLP (Spatial):    MAPE = {summary['CatBoost_Spatial_H3_OSM']['MAPE_mean_pct']}% | R2 = {summary['CatBoost_Spatial_H3_OSM']['R2_mean']}")
    logger.info(f"  С NLP (Multimodal):  MAPE = {summary['CatBoost_Multimodal_Spatial_NLP']['MAPE_mean_pct']}% | R2 = {summary['CatBoost_Multimodal_Spatial_NLP']['R2_mean']}")
    logger.info(f"  Снижение ошибки:     {delta_mape:+.2f} процентных пункта!")
    logger.info("=" * 60)

    # Обучение финальной продакшн-модели на всех данных
    logger.info("Обучение финальной мультимодальной модели на полном датасете...")
    final_cb = cb.CatBoostRegressor(
        iterations=900,
        learning_rate=0.04,
        depth=7,
        cat_features=H3_CATEGORICAL_FEATURES,
        loss_function="MAE",
        verbose=100,
        random_seed=42,
    )
    final_cb.fit(df[multimodal_features], df["price"])
    final_cb.save_model(str(model_output_path))
    logger.info(f"Финальная модель сохранена в {model_output_path}")

    # Важность признаков
    importances = final_cb.get_feature_importance()
    feat_imp = pd.DataFrame({"feature": multimodal_features, "importance": importances})
    feat_imp = feat_imp.sort_values(by="importance", ascending=False)
    
    logger.info("\nТОП-15 НАИБОЛЕЕ ВАЖНЫХ ПРИЗНАКОВ В МУЛЬТИМОДАЛЬНОЙ МОДЕЛИ:")
    for idx, row in feat_imp.head(15).iterrows():
        logger.info(f"  {row['feature']:<30} : {row['importance']:.2f}%")

    nlp_importance_sum = feat_imp[feat_imp["feature"].isin(NLP_RULE_FEATURES + NLP_EMBED_FEATURES)]["importance"].sum()
    logger.info(f"\nСуммарная доля важности NLP-признаков: {nlp_importance_sum:.2f}%")

    # Сохранение метрик
    output_dict = {
        "summary": summary,
        "delta_mape_pct": round(delta_mape, 2),
        "nlp_total_importance_pct": round(nlp_importance_sum, 2),
        "top_features": feat_imp.head(20).to_dict(orient="records"),
        "features": {
            "all_features": multimodal_features,
            "nlp_features": NLP_RULE_FEATURES + NLP_EMBED_FEATURES,
        },
        "n_samples": len(df),
    }

    with open(metrics_output_path, "w", encoding="utf-8") as f:
        json.dump(output_dict, f, ensure_ascii=False, indent=2)
    logger.info(f"Метрики сохранены в {metrics_output_path}")


if __name__ == "__main__":
    run_nlp_benchmark()

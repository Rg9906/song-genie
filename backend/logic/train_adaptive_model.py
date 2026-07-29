"""
One-time training script for the adaptive engine's XGBoost question-scoring model.

Run manually (not imported by the app):
    python -m backend.logic.train_adaptive_model

Produces backend/data/xgb_model.pkl and backend/data/model_columns.pkl.

The previous model shipped in XGBoost/ was trained on only four generic numeric
columns (remaining, entropy, step, category_count) and never saw which specific
feature/value was being asked about, so it predicted an identical score for every
candidate question. This script trains on the real per-question dummy columns
(feature_value_<feature>_<value>) so the model can actually discriminate between
questions.
"""

import os
import random
from math import log2

import joblib
import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split
from sklearn.metrics import mean_squared_error
from xgboost import XGBRegressor

FEATURES = [
    "genre", "mood", "tempo", "language", "popularity_level",
    "duration_length", "danceability_level", "energy_level", "valence_level",
    "acoustic_level", "instrumental_level", "liveness_level", "speechiness_level",
    "loudness_level", "key_category", "mode_category", "time_signature_category",
    "content_rating", "artist_type", "release_type", "track_version",
]

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
DATASET_PATH = os.path.join(DATA_DIR, "dataset_final.csv")
MODEL_PATH = os.path.join(DATA_DIR, "xgb_model.pkl")
COLUMNS_PATH = os.path.join(DATA_DIR, "model_columns.pkl")


def generate_training_data(df: pd.DataFrame, num_simulations: int = 300, max_steps: int = 8, seed: int = 42) -> pd.DataFrame:
    """Simulate guessing games and record, for every candidate question considered
    at every step, how much it would have reduced the candidate set — the label
    the model learns to predict per (feature, value, remaining, entropy, step,
    category_count) tuple."""
    rng = np.random.default_rng(seed)
    data_dict = {f: df[f].astype(str).values for f in FEATURES}
    n = len(df)
    rows = []

    for sim in range(num_simulations):
        indices = np.arange(n)
        target_idx = int(rng.integers(0, n))
        asked_categories = {f: 0 for f in FEATURES}

        for step in range(max_steps):
            remaining = len(indices)
            if remaining <= 2:
                break

            entropy_before = log2(remaining)
            best_score = -1.0
            best_mask = None
            best_f = None
            best_v = None

            for f in FEATURES:
                vals = data_dict[f][indices]
                uniq = np.unique(vals)

                for v in uniq:
                    mask = vals == v
                    yes_count = int(mask.sum())
                    no_count = remaining - yes_count
                    if yes_count == 0 or no_count == 0:
                        continue

                    target_matches = data_dict[f][target_idx] == v
                    after = yes_count if target_matches else no_count
                    reduction = (remaining - after) / remaining
                    balance = min(yes_count, no_count) / remaining
                    confidence = abs(yes_count - no_count) / remaining
                    target_score = 0.5 * reduction + 0.3 * balance + 0.2 * confidence
                    penalty = 1.0 / (1.0 + asked_categories[f])
                    score = target_score * penalty

                    rows.append({
                        "feature": f,
                        "value": v,
                        "remaining": remaining,
                        "entropy": entropy_before,
                        "step": step,
                        "category_count": asked_categories[f],
                        "target_score": target_score,
                    })

                    if score > best_score:
                        best_score = score
                        best_f = f
                        best_v = v
                        best_mask = mask

            if best_f is None:
                break

            asked_categories[best_f] += 1
            target_matches = data_dict[best_f][target_idx] == best_v
            indices = indices[best_mask] if target_matches else indices[~best_mask]

        if sim % 50 == 0:
            print(f"  simulation {sim}/{num_simulations}")

    return pd.DataFrame(rows)


def train_model(training_data: pd.DataFrame):
    training_data = training_data.drop_duplicates()
    training_data["feature_value"] = training_data["feature"] + "_" + training_data["value"]
    training_data = pd.get_dummies(training_data, columns=["feature_value"])
    training_data = training_data.drop(["feature", "value"], axis=1)

    X = training_data.drop("target_score", axis=1)
    y = training_data["target_score"]

    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)

    model = XGBRegressor(
        n_estimators=300,
        learning_rate=0.05,
        max_depth=6,
        subsample=0.8,
        colsample_bytree=0.8,
        random_state=42,
        n_jobs=-1,
    )
    model.fit(X_train, y_train)

    mse = mean_squared_error(y_test, model.predict(X_test))
    print(f"Trained on {len(X.columns)} columns, {len(X_train)} rows. Test MSE: {mse:.5f}")

    joblib.dump(model, MODEL_PATH)
    joblib.dump(X.columns, COLUMNS_PATH)
    return model, X.columns


def main():
    random.seed(42)
    print(f"Loading dataset from {DATASET_PATH} ...")
    df = pd.read_csv(DATASET_PATH)

    # Train on a sample matching the size sessions actually play with, so the
    # learned question-value columns line up with what gameplay will ask.
    sample = df.sample(n=min(3000, len(df)), random_state=42).reset_index(drop=True)

    print(f"Generating training data from {len(sample)} sampled songs ...")
    training_data = generate_training_data(sample, num_simulations=300, max_steps=8)
    print(f"Generated {len(training_data)} training rows")

    train_model(training_data)
    print("Done.")


if __name__ == "__main__":
    main()

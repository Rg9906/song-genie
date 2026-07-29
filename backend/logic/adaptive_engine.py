"""
Adaptive Akenator: the merged engine.

Ported from the standalone XGBoost/ research scripts (music_akenator.py's
entropy + ML engines, adaptive_engine.py's hybrid) into a stateful, one-question-
per-call engine that a Flask request/response cycle can actually drive turn by
turn -- the original scripts simulated an entire game inside one function call
with a known target song, which only works offline.

Question selection blends four signals per candidate (feature, value):
  - ml_score: learned effectiveness from a trained XGBoost model
  - exploration: information gain, weighted up when confidence is low
  - exploitation: balanced-split preference, weighted up when confidence is high
  - heuristic: classic entropy-reduction fallback, always available

Belief updates are a soft Bayesian reweighting over log-probabilities -- no
candidate is ever hard-eliminated, so a wrong/noisy answer can still recover.
"""

import logging
import os
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from .config import ADAPTIVE_SAMPLE_SIZE, ADAPTIVE_USE_ML

logger = logging.getLogger(__name__)

FEATURES = [
    "genre", "mood", "tempo", "language", "popularity_level",
    "duration_length", "danceability_level", "energy_level", "valence_level",
    "acoustic_level", "instrumental_level", "liveness_level", "speechiness_level",
    "loudness_level", "key_category", "mode_category", "time_signature_category",
    "content_rating", "artist_type", "release_type", "track_version",
]

QUESTION_TEMPLATES: Dict[str, str] = {
    "genre": "Is it a {value} song?",
    "mood": "Would you describe it as {value}?",
    "tempo": "Would you say the tempo is {value}?",
    "language": "Is it {value}?",
    "popularity_level": "Would you call it a {value}-popularity track?",
    "duration_length": "Is the song {value}?",
    "danceability_level": "Is it {value}?",
    "energy_level": "Does it have {value}?",
    "valence_level": "Does it feel {value}?",
    "acoustic_level": "Is the production {value}?",
    "instrumental_level": "Is the track {value}?",
    "liveness_level": "Does it sound {value}?",
    "speechiness_level": "Is it mostly {value}?",
    "loudness_level": "Is it {value}?",
    "key_category": "Is it in a {value}?",
    "mode_category": "Is it in a {value} key?",
    "time_signature_category": "Is it in {value}?",
    "content_rating": "Is it {value}?",
    "artist_type": "Is it by a {value}?",
    "release_type": "Is it a {value}?",
    "track_version": "Is it the {value}?",
}

_DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
_DATASET_PATH = os.path.join(_DATA_DIR, "dataset_final.csv")
_MODEL_PATH = os.path.join(_DATA_DIR, "xgb_model.pkl")
_COLUMNS_PATH = os.path.join(_DATA_DIR, "model_columns.pkl")

_cache_lock = threading.Lock()
_full_dataset: Optional[pd.DataFrame] = None
_model = None
_model_columns = None
_model_load_attempted = False


def _question_text(feature: str, value: str) -> str:
    template = QUESTION_TEMPLATES.get(feature, "Is it connected with {value}?")
    return template.format(value=str(value).replace("_", " "))


def _get_full_dataset() -> pd.DataFrame:
    """Load the ~80k-track dataset once per process and cache it. Loading this
    per-session (as the previous engine did with its much smaller dataset) would
    mean re-reading 30MB+ from disk on every /start call."""
    global _full_dataset
    with _cache_lock:
        if _full_dataset is None:
            logger.info(f"Loading adaptive engine dataset from {_DATASET_PATH} ...")
            _full_dataset = pd.read_csv(_DATASET_PATH)
            logger.info(f"Loaded {len(_full_dataset)} tracks")
        return _full_dataset


def _get_model():
    """Load the trained XGBoost model once per process. Returns (model, columns)
    or (None, None) if unavailable/disabled."""
    global _model, _model_columns, _model_load_attempted
    if not ADAPTIVE_USE_ML:
        return None, None
    with _cache_lock:
        if not _model_load_attempted:
            _model_load_attempted = True
            try:
                import joblib
                _model = joblib.load(_MODEL_PATH)
                _model_columns = joblib.load(_COLUMNS_PATH)
                logger.info(f"Loaded adaptive question-scoring model ({len(_model_columns)} columns)")
            except Exception as e:
                logger.warning(f"Adaptive ML model unavailable, falling back to heuristic-only: {e}")
                _model = None
                _model_columns = None
        return _model, _model_columns


def _song_dict(row: pd.Series, song_id: int) -> Dict[str, Any]:
    artists = str(row.get("artists", "")).split(";") if pd.notna(row.get("artists")) else []
    return {
        "id": song_id,
        "title": row.get("track_name", "Unknown"),
        "artists": artists if artists else ["Unknown"],
        "genres": [row.get("track_genre", "unknown")],
        "duration": (float(row["duration_ms"]) / 1000.0) if pd.notna(row.get("duration_ms")) else None,
        "popularity": int(row["popularity"]) if pd.notna(row.get("popularity")) else None,
        "explicit": bool(row.get("explicit", False)),
    }


class AdaptiveAkenator:
    """One instance per game session. Holds a random sample of the full dataset
    and a soft (never hard-eliminating) probability distribution over it."""

    def __init__(self, target_dataset_size: Optional[int] = None):
        full = _get_full_dataset()
        sample_size = min(target_dataset_size or ADAPTIVE_SAMPLE_SIZE, len(full))
        self.data: pd.DataFrame = full.sample(n=sample_size).reset_index(drop=True)
        self.data_len = len(self.data)
        self.data_dict = {f: self.data[f].astype(str).values for f in FEATURES}

        self.model, self.model_columns = _get_model()
        self.use_ml = self.model is not None

        popularity = self.data["popularity"].astype(float).values + 1.0
        probs = popularity / popularity.sum()
        self.log_probs = np.log(probs)

        self.asked_questions: Set[Tuple[str, str]] = set()
        self.asked_categories = {f: 0 for f in FEATURES}
        self.step = 0

        self.songs: List[Dict[str, Any]] = [
            _song_dict(row, i) for i, row in self.data.iterrows()
        ]
        self.beliefs: Dict[int, float] = self._beliefs_dict()

        logger.info(
            f"Adaptive session ready: {self.data_len} songs sampled "
            f"(ml={'on' if self.use_ml else 'off (heuristic fallback)'})"
        )

    # ------------------------------------------------------------------
    # Probability helpers
    # ------------------------------------------------------------------

    def _current_probs(self) -> np.ndarray:
        shifted = self.log_probs - np.max(self.log_probs)
        probs = np.exp(shifted)
        return probs / np.sum(probs)

    def _beliefs_dict(self) -> Dict[int, float]:
        probs = self._current_probs()
        return {i: float(p) for i, p in enumerate(probs)}

    # ------------------------------------------------------------------
    # Public interface (mirrors the previous simple_enhanced engine so
    # app.py needs minimal changes)
    # ------------------------------------------------------------------

    def get_entities(self) -> List[Dict[str, Any]]:
        return self.songs

    def get_beliefs(self) -> Dict[int, float]:
        return self.beliefs

    def get_questions(self) -> List[Dict[str, Any]]:
        """All distinct (feature, value) questions available in this sample."""
        questions = []
        for f in FEATURES:
            for v in set(self.data_dict[f]):
                questions.append({"feature": f, "value": v, "text": _question_text(f, v)})
        return questions

    def get_best_question(self, asked_questions: Set[Tuple[str, str]]) -> Optional[Dict[str, Any]]:
        probs = self._current_probs()
        max_prob = float(np.max(probs))
        remaining = int(np.sum(probs > 0.01))
        entropy = float(-np.sum(probs * np.log2(probs + 1e-9)))

        candidates: List[Tuple[str, str, float, float]] = []  # (f, v, prob_yes, prob_no)
        for f in FEATURES:
            for v in set(self.data_dict[f]):
                if (f, v) in asked_questions or (f, v) in self.asked_questions:
                    continue
                mask = self.data_dict[f] == v
                prob_yes = float(probs[mask].sum())
                prob_no = float(probs[~mask].sum())
                if prob_yes == 0.0 or prob_no == 0.0:
                    continue
                candidates.append((f, v, prob_yes, prob_no))

        if not candidates:
            return None

        ml_scores = self._batch_ml_scores(candidates, remaining, entropy)

        best_score = -1.0
        best_idx = 0
        for i, (f, v, prob_yes, prob_no) in enumerate(candidates):
            exploration = (1.0 - max_prob) * (
                -prob_yes * np.log2(prob_yes + 1e-9) - prob_no * np.log2(prob_no + 1e-9)
            )
            exploitation = max_prob * (1.0 - abs(prob_yes - prob_no))
            heuristic = min(prob_yes, prob_no) * (1.0 - abs(prob_yes - prob_no))
            category_penalty = 1.0 / (1.0 + self.asked_categories[f])

            if self.use_ml:
                score = (0.6 * ml_scores[i] + 0.2 * exploration + 0.1 * exploitation + 0.1 * heuristic)
            else:
                score = (0.5 * heuristic + 0.3 * exploration + 0.2 * exploitation)
            score *= category_penalty

            if score > best_score:
                best_score = score
                best_idx = i

        best_f, best_v, _, _ = candidates[best_idx]
        return {"feature": best_f, "value": best_v, "text": _question_text(best_f, best_v)}

    def _batch_ml_scores(
        self,
        candidates: List[Tuple[str, str, float, float]],
        remaining: int,
        entropy: float,
    ) -> np.ndarray:
        """Score every candidate question in a single model.predict() call
        instead of one call per candidate -- with ~20 features x several values
        each, that's ~100-200 individual predictions per question under the
        original approach; batching collapses it to one."""
        if not self.use_ml or not candidates:
            return np.full(len(candidates), 0.5)

        rows = []
        for f, v, _, _ in candidates:
            row = {col: 0 for col in self.model_columns}
            row["remaining"] = remaining
            row["entropy"] = entropy
            row["step"] = self.step
            row["category_count"] = self.asked_categories[f]
            key = f"feature_value_{f}_{v}"
            if key in row:
                row[key] = 1
            rows.append(row)

        try:
            batch_df = pd.DataFrame(rows, columns=self.model_columns)
            predictions = self.model.predict(batch_df)
            # Training target (target_score) is already ~[0,1]; clip defensively
            # instead of running it through sigmoid (that was the previous bug --
            # sigmoid of an already-bounded value saturates to a near-constant).
            return np.clip(predictions, 0.0, 1.0)
        except Exception as e:
            logger.warning(f"Batch ML scoring failed, using neutral scores: {e}")
            return np.full(len(candidates), 0.5)

    def update_beliefs(self, question: Dict[str, Any], answer: str) -> Dict[int, float]:
        feature = question["feature"]
        value = str(question["value"])

        probs = self._current_probs()
        max_prob = float(np.max(probs))
        p_correct = 0.75 + 0.2 * max_prob
        p_wrong = 1.0 - p_correct

        match = self.data_dict[feature] == value
        answered_yes = str(answer).strip().lower() in {"yes", "y", "true"}

        if answered_yes:
            likelihood = np.where(match, p_correct, p_wrong)
        else:
            likelihood = np.where(match, p_wrong, p_correct)

        self.log_probs = self.log_probs + np.log(likelihood)
        self.asked_questions.add((feature, value))
        self.asked_categories[feature] += 1
        self.step += 1

        self.beliefs = self._beliefs_dict()
        return self.beliefs

    def should_make_guess(self, questions_asked: int) -> Tuple[bool, Optional[int]]:
        from .config import (
            CONFIDENCE_THRESHOLD,
            DOMINANCE_RATIO,
            MIN_CONFIDENCE_MARGIN,
            MIN_QUESTIONS_BEFORE_GUESS,
        )

        if questions_asked < MIN_QUESTIONS_BEFORE_GUESS:
            return False, None

        probs = self._current_probs()
        top_idx = np.argsort(probs)[-2:][::-1]
        top_prob = float(probs[top_idx[0]])
        second_prob = float(probs[top_idx[1]]) if len(top_idx) > 1 else 0.0

        if (
            top_prob >= CONFIDENCE_THRESHOLD
            and (top_prob - second_prob) >= MIN_CONFIDENCE_MARGIN
            and (second_prob == 0 or top_prob / second_prob >= DOMINANCE_RATIO)
        ):
            return True, int(top_idx[0])

        return False, None

    def get_confidence(self, song_id: int) -> Tuple[float, str]:
        probs = self._current_probs()
        if song_id < 0 or song_id >= len(probs):
            return 0.0, "Song not found"

        belief = float(probs[song_id])
        max_belief = float(np.max(probs))
        confidence = belief / max_belief if max_belief > 0 else 0.0

        if confidence >= 0.8:
            return confidence, "High confidence"
        elif confidence >= 0.5:
            return confidence, "Medium confidence"
        return confidence, "Low confidence"

    def get_top_candidates(self, top_k: int = 5) -> List[Tuple[int, float, str]]:
        probs = self._current_probs()
        top_idx = np.argsort(probs)[-top_k:][::-1]
        candidates = []
        for idx in top_idx:
            confidence, explanation = self.get_confidence(int(idx))
            candidates.append((int(idx), float(probs[idx]), explanation))
        return candidates

    def get_system_status(self) -> Dict[str, Any]:
        return {
            "system_type": "Adaptive (XGBoost + Bayesian + explore/exploit)",
            "dataset_size": self.data_len,
            "full_dataset_size": len(_get_full_dataset()),
            "using_ml": self.use_ml,
            "features": FEATURES,
        }


def create_adaptive_akenator(target_dataset_size: int = 100) -> AdaptiveAkenator:
    """Factory function -- kept for symmetry with the previous engine's
    create_simple_enhanced_akenator so app.py's call site barely changes."""
    return AdaptiveAkenator(target_dataset_size)

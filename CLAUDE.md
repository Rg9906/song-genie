# song-genie — backend

Flask backend for Song Genie, a 20-questions-style song guessing game. This
directory is its own git repository (remote: `github.com/Rg9906/song-genie`),
separate from the parent `Music-Akenator` repo it lives inside — commits here
do not show up in the parent repo's history and vice versa.

## Run it

```bash
python -m pip install -r requirements.txt
python app.py
```

Runs on `http://127.0.0.1:5000`. Tests: `python -m pytest -q` (scoped to
`tests/` via `pytest.ini` — don't remove that scoping, see "Traps" below).

## Architecture

`app.py` is the only entrypoint. One Flask process, in-memory sessions
(`SessionManager`, TTL-based, no persistence), no auth. Each session owns one
`AdaptiveAkenator` instance (`backend/logic/adaptive_engine.py`) — the actual
game engine.

**The engine, in one paragraph:** on session start, sample N tracks (default
500, configurable per-request via `?size=`, env default `SONG_GENIE_ADAPTIVE_SAMPLE_SIZE`)
from the ~80k-track Spotify dataset. Hold a soft (never hard-eliminating)
probability distribution over that sample as log-probabilities. Each turn,
score every unasked (feature, value) question by blending four signals — a
trained XGBoost model's prediction, an information-gain exploration term
(weighted up when uncertain), a balanced-split exploitation term (weighted up
when confident), and an entropy-reduction heuristic fallback — then update
beliefs via a Bayesian reweighting once the user answers. Guess once
`config.py`'s confidence/dominance/margin thresholds are met.

`backend/logic/` has exactly four files on purpose:
- `adaptive_engine.py` — the engine (`AdaptiveAkenator`, `create_adaptive_akenator`)
- `belief.py` — a per-feature-noise-model Bayesian belief module, used by `tests/test_belief.py`. Not currently called by `adaptive_engine.py` (which does its own simpler flat-noise update inline) — kept because the tests exercise it and it's genuinely good code, not because it's wired into gameplay.
- `config.py` — all env-var config (`SONG_GENIE_*`)
- `train_adaptive_model.py` — one-time/offline retraining script (see below); not imported at runtime, run manually

`backend/data/` has `dataset_final.csv` (~80k real Spotify tracks, 21
engineered categorical features), `xgb_model.pkl` + `model_columns.pkl` (the
trained question-scoring model).

## Required environment

- `GEMINI_API_KEY` — optional. Nothing in the current engine calls Gemini
  (question phrasing is template-based, see `QUESTION_TEMPLATES` in
  `adaptive_engine.py`); `debug_gemini.py` is the only thing that reads this,
  as a standalone connectivity check. **There is no hardcoded fallback key
  anymore — do not add one back.** A previously-committed key was rotated;
  if you ever see a literal `AIzaSy...` string in a diff, that's a regression.
- `SONG_GENIE_*` — see `config.py` for the full list (thresholds, sample size,
  Flask host/port, session TTL). All have sane defaults.

## The XGBoost model: know this before touching question-scoring

The model shipped from the original `XGBoost/` research prototype was
**silently broken** — trained on only 4 generic numeric columns (`remaining`,
`entropy`, `step`, `category_count`), so it predicted an identical score for
every candidate question regardless of which feature/value was actually being
asked. It was retrained (`train_adaptive_model.py`) on real per-question dummy
columns (`feature_value_<feature>_<value>`, 197 columns total) sampled from
3000 tracks with 300 simulated games. If question selection ever feels
suspiciously uniform/random again, check `model.n_features_in_` — it should
be ~197, not 4. Retrain with `python -m backend.logic.train_adaptive_model` if
you regenerate `dataset_final.csv` or change `FEATURES` in `adaptive_engine.py`.

## Traps / non-obvious things

- **This is a nested git repo.** `git status` from the parent `Music-Akenator`
  directory shows this whole folder as one dirty gitlink, not individual file
  diffs. Always `cd song-genie` before running git commands here.
- **`pytest.ini`'s `testpaths = tests` is load-bearing.** Without it, pytest
  auto-discovers nothing extra right now (the old ad-hoc root-level
  `test_*.py` scripts that used to break collection are gone), but if new
  throwaway `test_*.py` scripts get added at the root again, keep them out of
  pytest's path or scope pytest explicitly.
- **First request after a cold process start is slow (~5-10s+).** The 30MB
  dataset + model load lazily on first use and are cached at module level for
  the life of the process — not reloaded per-session. Don't "fix" this by
  moving the load into `AdaptiveAkenator.__init__` per-session; that's the
  performance bug this design specifically avoids.
- **Song IDs are per-session, not global.** They're indices into that
  session's own sampled dataframe. `/play_song/<id>` requires `?session_id=`
  for this reason — don't drop that param when touching that route.
- **`/answer` response `type` is `"question"` or `"result"`** — not
  `"guess"`/`"learn"`. If you're building/fixing a frontend against this API,
  match these exactly.

## What's still around from before, deliberately untouched

- `XGBoost/simulation_runner.py` (parent repo) has uncommitted local edits
  that predate this work and were left alone — not reviewed, not mine to
  discard.
- `XGBoost/adaptive_engine_refactored.py` (parent repo) is an untracked
  scratch duplicate, never committed — left in place since deleting an
  untracked file isn't recoverable.

## History (most recent first)

1. Removed ~64 dead files: the entire superseded `backend/logic/` engine
   lineage (`simple_enhanced.py` and its whole optional-fallback chain,
   `engine.py`, `hybrid_engine.py`, `questions.py`, `kg_loader.py`, embeddings/
   graph experiments, etc. — confirmed dead via actual import-graph analysis
   from `app.py`/`tests/`, not guesswork), dead root-level scripts (duplicate
   launchers, manual smoke tests importing now-gone modules), and orphaned
   legacy data files (`songs_kg.json`, `songs.csv`, `dynamic_graph.json`,
   `sessions_log.json`). Full test suite re-verified passing after.
2. Added `pytest.ini` (`testpaths = tests`) — `python -m pytest -q` was
   crashing on collection because it auto-discovered a broken legacy script
   at the root.
3. Wired `app.py` to `AdaptiveAkenator` (was `SimpleEnhancedAkenator`), fixed
   `/play_song` (was looking songs up in an unrelated stale dataset) and
   `/status`, bumped default/max sample size (100/1000 → 500/5000) now that
   sessions draw from ~80k real tracks instead of 71 padded with synthetic
   fakes, replaced `datetime.utcnow()` with timezone-aware calls.
4. Added `backend/logic/adaptive_engine.py` — ported the hybrid design from
   the standalone `XGBoost/adaptive_engine.py` research script into a
   stateful class answering one question per call (the original simulated an
   entire game with a known target in one function call). Batched ML scoring
   into one `model.predict()` call per question instead of ~100-200. Wired
   `config.py`'s thresholds into the actual guess decision (previously
   imported but unused).
5. Retrained the question-scoring model (`train_adaptive_model.py`) and
   swapped in the real ~80k-track Spotify dataset, replacing the 71-song
   synthetic-padded one.
6. Removed hardcoded Gemini API keys (here and in the parent repo's
   `XGBoost/` scripts) — env-var only now, no fallback.

Before all this: the engine was `simple_enhanced.py`, a from-scratch
Bayesian-ish implementation with no XGBoost involvement at all, operating on
a 71-real-song dataset padded with fabricated "Synthetic Song N" entries when
the requested session size exceeded 71.

## Next up

Frontend rebuild (`song-genie-ui/`, a separate Next.js app one level up —
currently a bare `create-next-app` scaffold, previous version was wiped from
the working tree). Direction agreed: light minimal premium (clean
white/cream, generous whitespace, single confident accent, subtle shadows —
Linear/Stripe-ish), not dark luxury or vibrant/colorful.

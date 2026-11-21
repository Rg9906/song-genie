# Song Genie

**A 20-questions oracle for songs.** Think of a track, answer a few yes/no questions, and the genie narrows down about 80,000 real Spotify tracks with Bayesian inference until it can name yours.

![Python](https://img.shields.io/badge/python-3.12-blue) ![Flask](https://img.shields.io/badge/backend-Flask-lightgrey) ![XGBoost](https://img.shields.io/badge/question%20scoring-XGBoost-orange) ![Tests](https://img.shields.io/badge/tests-7%20passing-brightgreen) ![Simulated accuracy](https://img.shields.io/badge/simulated%20accuracy-99%25-success)

<p align="center">
  <img src="docs/img/confidence_trajectory.png" alt="The genie's confidence in its top candidate rising over one simulated game" width="85%">
  <br><sub><b>One simulated game.</b> Each answer reweights every candidate song. Belief stays diffuse for the first ten questions, then collapses onto one track and crosses the 0.65 guess threshold.</sub>
</p>

## How it works

```mermaid
flowchart TD
    S[Start a game: sample 500 songs from about 80k Spotify tracks] --> P[Prior over songs from popularity]
    P --> Q[Pick the next question]
    Q --> U[User answers]
    U --> B[Soft Bayesian update over every song]
    B --> G{Confident enough to guess}
    G -- no --> Q
    G -- yes --> R[Guess the song and collect feedback]
```

**Choosing the question.** Every possible question is a `(feature, value)` pair, such as genre = acoustic or mood = neutral, across 21 audio and metadata features. Each candidate is scored by blending four signals:

| Signal | What it rewards |
|---|---|
| XGBoost score | Questions a trained model predicts will be informative (trained on simulated games, see `backend/logic/train_adaptive_model.py`) |
| Exploration | Information gain, weighted up while the genie is still unsure |
| Exploitation | Balanced yes/no splits, weighted up as confidence grows |
| Entropy heuristic | Classic entropy reduction, always available as a fallback |

**Updating beliefs.** Answers reweight every song's log-probability. No song is ever hard-eliminated, so one wrong or noisy answer can still be recovered from.

**When to guess.** The genie guesses once it has asked at least 6 questions, its top song has probability of at least 0.65, it leads the runner-up by at least 0.10, and it is at least 2x as likely as the runner-up. It stops at 20 questions regardless. All thresholds are environment variables (see `backend/logic/config.py`).

## Measured results

`scripts/simulate_games.py` plays full games against the real engine. A random song is the hidden target, answers are truthful, and the pool is 500 songs, matching what `/start` uses by default. Reproduce with `python scripts/simulate_games.py`.

| Mode | Games | Correct | Mean questions | Median | Guessed before the 20-question cap |
|---|---|---|---|---|---|
| XGBoost scoring on | 200 | 198 (99.0%) | 14.85 | 14 | 160 |
| Heuristic only | 200 | 200 (100%) | 13.83 | 13 | 198 |

<p align="center">
  <img src="docs/img/questions_to_guess.png" alt="Histogram of questions needed per game, XGBoost scoring versus heuristic only" width="85%">
</p>

**What this says, honestly.** In this noise-free simulation the trained XGBoost scorer does not beat the plain entropy heuristic. It needs about one more question on average, and 40 of its 200 games ran to the 20-question cap instead of reaching the confidence threshold, though 198 of 200 games still ended on the right song. It is kept because it is part of the research story, and the heuristic path is the safe fallback. Real users give noisy answers, so these numbers are an upper bound on real-world accuracy, not a prediction of it. Raw numbers are in [`docs/simulation_results.json`](docs/simulation_results.json).

## Run it

```bash
pip install -r requirements.txt
python app.py            # http://127.0.0.1:5000  (serves the web UI at /)
python -m pytest -q      # 7 tests
```

With Docker:

```bash
docker build -t song-genie . && docker run -p 5000:5000 song-genie
```

### API

| Endpoint | Purpose |
|---|---|
| `GET /start?size=500` | Start a session, returns the first question (pool size is clamped to 50 to 5000) |
| `POST /answer` | Body `{session_id, answer}`. Returns the next question or a guess |
| `GET /play_song/<id>` | Playback info for a guessed song |
| `POST /feedback` | Body `{session_id, feedback, song_title}` with `feedback` as `correct` or `incorrect` |
| `GET /sessions`, `GET /insights` | Past sessions and per-question performance stats |
| `GET /health`, `GET /status` | Health check and system status |

## Repository layout

```
app.py                         Flask API and static web UI
backend/logic/adaptive_engine.py   per-session engine: question selection and belief updates
backend/logic/belief.py            noise-model Bayesian helpers
backend/logic/train_adaptive_model.py   trains the XGBoost question scorer from simulated games
backend/logic/config.py            all tunable thresholds (environment variables)
backend/data/                      dataset and trained model files
frontend/                          lightweight HTML, CSS and JS client
tests/                             API and belief tests
scripts/simulate_games.py          reproducible evaluation (writes docs/)
```

## Known limitations

- **"Unsure" is scored like "no".** The UI offers an Unsure button, but the adaptive engine treats any answer other than yes as no. The older noise model in `belief.py` handles it neutrally, but the engine that serves games does not use it.
- **Simulation only.** The accuracy numbers above assume truthful answers and a song that exists in the dataset. No study with real players has been run.
- **XGBoost scoring is not a measured win** (see results above).
- The web UI is a minimal static page. A separate Next.js front end exists in [Music-Akenator](https://github.com/Rg9906/Music-Akenator), alongside early research scripts.

"""Simulate full Song Genie games and write reproducible results.

For each game a random song is the hidden target, the user answers truthfully
(no noise), and the engine plays exactly as the API does: one question per turn,
a guess once should_make_guess() fires, hard stop at MAX_QUESTIONS.

Outputs:
  docs/simulation_results.json
  docs/img/questions_to_guess.png
  docs/img/confidence_trajectory.png

Usage:  python scripts/simulate_games.py [games=200] [sample_size=500]
"""
import json
import os
import random
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from backend.logic import adaptive_engine as ae  # noqa: E402
from backend.logic.config import MAX_QUESTIONS  # noqa: E402


def play(use_ml: bool, size: int, seed: int):
    random.seed(seed)
    np.random.seed(seed)
    g = ae.AdaptiveAkenator(target_dataset_size=size)
    if not use_ml:
        g.use_ml = False
    target = int(np.random.randint(g.data_len))
    asked, q, traj = set(), 0, []
    while q < MAX_QUESTIONS:
        ques = g.get_best_question(asked)
        if ques is None:
            break
        f, v = ques["feature"], str(ques["value"])
        g.update_beliefs(ques, "yes" if g.data_dict[f][target] == v else "no")
        asked.add((f, v))
        q += 1
        traj.append(float(np.max(g._current_probs())))
        ok, idx = g.should_make_guess(q)
        if ok:
            return dict(correct=idx == target, questions=q, early=True, traj=traj)
    top = int(np.argmax(g._current_probs()))
    return dict(correct=top == target, questions=q, early=False, traj=traj)


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    size = int(sys.argv[2]) if len(sys.argv) > 2 else 500
    out, runs = {}, {}
    for name, ml in (("xgboost_scoring_on", True), ("heuristic_only", False)):
        t0 = time.time()
        r = [play(ml, size, s) for s in range(n)]
        runs[name] = r
        qs = [x["questions"] for x in r]
        out[name] = dict(
            games=n,
            sample_size=size,
            correct=sum(x["correct"] for x in r),
            accuracy=round(sum(x["correct"] for x in r) / n, 4),
            mean_questions=round(float(np.mean(qs)), 2),
            median_questions=float(np.median(qs)),
            guessed_before_cap=sum(x["early"] for x in r),
            seconds=round(time.time() - t0, 1),
        )
    os.makedirs("docs/img", exist_ok=True)
    with open("docs/simulation_results.json", "w") as f:
        json.dump(out, f, indent=2)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"xgboost_scoring_on": "#2563eb", "heuristic_only": "#f59e0b"}
    labels = {"xgboost_scoring_on": "XGBoost question scoring on", "heuristic_only": "Heuristic only"}
    fig, ax = plt.subplots(figsize=(8, 4.2))
    bins = np.arange(5.5, MAX_QUESTIONS + 1.5, 1)
    for k, r in runs.items():
        ax.hist([x["questions"] for x in r], bins=bins, alpha=0.6, label=labels[k], color=colors[k])
    ax.set_xlabel("questions asked before the genie guesses")
    ax.set_ylabel("games")
    ax.set_title(f"Questions needed to guess the song ({n} simulated games, {size}-song pool)")
    ax.legend(frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig("docs/img/questions_to_guess.png", dpi=150)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 4.2))
    for k, r in runs.items():
        t = r[0]["traj"]
        ax.plot(range(1, len(t) + 1), t, marker="o", ms=3, label=f"{labels[k]} (game 0)", color=colors[k])
    ax.axhline(0.65, ls="--", lw=1, color="#888")
    ax.text(1, 0.67, "confidence threshold 0.65", fontsize=8, color="#555")
    ax.set_xlabel("question number")
    ax.set_ylabel("probability of the top candidate")
    ax.set_title("How the genie's belief collapses onto one song (same game, same target)")
    ax.legend(frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig("docs/img/confidence_trajectory.png", dpi=150)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()

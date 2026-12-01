"""Start the API server of the Playwright E2E run (e2e/playwright.config.js): the same start as ``claire serve-api``, with one test-only change.

The sweep of the alias correction from the console (``POST /api/admin/alias-correction/sweep``) gets a fake Gemini Decisions engine: ``graph_maintenance.sweep_engine`` gives a fake key and a fake create function, thus no request goes to Google. A production server never runs this file; it starts ``claire serve-api``, where the sweep uses the server Gemini key of the live settings.

The fake answers route a name collision to the proposal ``move`` (ALIAS_CORRECTION_DESIGN.md Section 8.3, rule 3) with the thresholds that e2e/admin_graph.spec.js sets: the alias does not name the holder (0.05), the alias names the first other entity (confidence 0.95), and the holder and the other entity are not the same referent (0.1).
"""

from __future__ import annotations

from typing import Any

import claire_bible.bootstrap

claire_bible.bootstrap.configure()

from google.genai.decisions import ChoiceAnswer, CreateDecisionResponse, NoulAnswer  # noqa: E402

from claire.api.accounts_routes import graph_maintenance  # noqa: E402
from claire.extract import alias_correction_engine as engine  # noqa: E402

FAKE_KEY = "e2e-fake-decisions-key"


def fake_create(**kw: Any) -> Any:
    answers: dict[str, Any] = {}
    for key, question in kw["questions"].items():
        if question["type"] == "noul":
            p = 0.05 if key == engine.Q_NAMES_HOLDER else 0.1
            answers[key] = NoulAnswer(type="noul", noul=p, confidence=1 - p)
            continue
        options = list(question["criteria"])
        choice = "other_1" if "other_1" in options else engine.OPTION_UNLISTED
        rest = (1 - 0.95) / (len(options) - 1)
        answers[key] = ChoiceAnswer(type="choice", choice=choice, confidence=0.95, probabilities={o: (0.95 if o == choice else rest) for o in options})
    return CreateDecisionResponse(answers=answers, usage={"total_input_tokens": 1200})


def fake_sweep_engine(settings: Any) -> tuple[str, Any]:
    del settings
    return FAKE_KEY, fake_create


# A test-only replacement of a function of the module (the route reads it at each request).
setattr(graph_maintenance, "sweep_engine", fake_sweep_engine)

if __name__ == "__main__":
    from claire_bible.cli import main

    raise SystemExit(main(["serve-api"]))

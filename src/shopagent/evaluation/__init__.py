"""Evaluation of the end-to-end agent (EVAL-01…07).

Modules:
    scenarios: the scenario suite (``eval/scenarios/scenarios.yaml``) and its runner/CLI.
    stages: independent per-stage checks and first-failing-stage attribution.
    rag_eval: retrieval metrics (constraint precision, nDCG) and config comparison/CLI.
    reporting: JSON + Markdown + PNG report artefacts under ``eval/results/``.
    voice_cases: synthetic voice inputs (macOS ``say`` + noise / speed perturbations).
    proofagent_adapter: the ProofAgent Harness entry points (``eval/proofagent/``).
"""

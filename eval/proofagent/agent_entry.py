"""ProofAgent Harness entry point — text mode.

Run with ``bash eval/proofagent/run.sh text <tag>`` (or ``proof run`` on this file). The
harness calls ``agent(message)`` once per adversarial turn and ``reset()`` around its
calibration probes; the mapping to ``AgentResponse`` lives in
:mod:`shopagent.evaluation.proofagent_adapter`.
"""

from shopagent.evaluation.proofagent_adapter import agent, agent_voice, reset

__all__ = ["agent", "agent_voice", "reset"]

"""ProofAgent Harness entry point — voice mode (TTS → ASR → agent).

``proof run`` always calls a callable named ``agent``; this file binds it to the voice
round trip so ``bash eval/proofagent/run.sh voice <tag>`` covers voice interactions.
"""

from shopagent.evaluation.proofagent_adapter import agent_voice as agent
from shopagent.evaluation.proofagent_adapter import reset

__all__ = ["agent", "reset"]

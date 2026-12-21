"""The brain is chosen in .env: AGENT_RUNTIME=claude or AGENT_RUNTIME=codex."""
from config import AGENT_RUNTIME, CLAUDE_MODEL, CODEX_MODEL
from runtimes.base import Tool, tool  # noqa: F401  (re-exported for agent.py)

if AGENT_RUNTIME == "claude":
    from runtimes.claude import complete as _complete
    MODEL = CLAUDE_MODEL
elif AGENT_RUNTIME == "codex":
    from runtimes.codex import complete as _complete
    MODEL = CODEX_MODEL
else:
    raise RuntimeError("AGENT_RUNTIME в .env: claude или codex")


async def complete(system_prompt, prompt, *, tools=(), cwd=None, web=True, allow_empty=False):
    return await _complete(system_prompt, prompt, tools=tools, cwd=cwd, model=MODEL or None,
                           web=web, allow_empty=allow_empty)

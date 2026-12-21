"""Claude through the Claude Agent SDK on a Claude subscription (CLAUDE_CODE_OAUTH_TOKEN).

Isolation: no shell, no files, no settings or CLAUDE.md, no other MCP servers.
The model sees only the bot's tools plus web search.
"""
import logging

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    create_sdk_mcp_server,
    query,
)
from claude_agent_sdk import tool as sdk_tool

log = logging.getLogger("runtime.claude")


def _options(system_prompt, model, cwd, **extra) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        system_prompt=system_prompt,
        model=model,
        setting_sources=[],         # no user/project settings, no CLAUDE.md
        strict_mcp_config=True,     # only the MCP server passed here
        permission_mode="dontAsk",  # anything not in allowed_tools is denied
        cwd=cwd,
        env={"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
        **extra,
    )


async def complete(system_prompt, prompt, *, tools=(), cwd=None, model=None, web=True,
                   allow_empty=False, timeout=600):
    builtin = ["WebSearch"] if web else []
    extra = {"tools": builtin, "max_turns": 25 if tools else 1, "allowed_tools": list(builtin)}
    if tools:
        server = create_sdk_mcp_server(
            name="bot", tools=[sdk_tool(t.name, t.description, t.input_schema)(t.handler) for t in tools])
        extra["mcp_servers"] = {"bot": server}
        extra["allowed_tools"] += [f"mcp__bot__{t.name}" for t in tools]
    texts, result = [], ""
    async for msg in query(prompt=prompt, options=_options(system_prompt, model or "opus", cwd, **extra)):
        if isinstance(msg, AssistantMessage):
            chunk = [b.text for b in msg.content if isinstance(b, TextBlock) and b.text.strip()]
            if chunk:
                texts = chunk
        elif isinstance(msg, ResultMessage):
            log.info("Claude done: turns=%s %sms error=%s", msg.num_turns, msg.duration_ms, msg.is_error)
            if msg.is_error and msg.subtype != "error_max_turns":
                raise RuntimeError(msg.result or msg.subtype)
            result = msg.result or ""
    answer = (result or "\n".join(texts)).strip()
    if not answer and not allow_empty:
        raise RuntimeError("Claude вернул пустой ответ")
    return answer

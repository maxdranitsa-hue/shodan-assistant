from dataclasses import dataclass


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: object


def tool(name, description, input_schema):
    """Same decorator for both brains: @tool(name, description, json_schema) over async def f(args)."""
    return lambda fn: Tool(name, description, input_schema, fn)

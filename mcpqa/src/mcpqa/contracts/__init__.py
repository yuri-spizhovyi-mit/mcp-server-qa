"""mcpqa contract checks: run `pytest --pyargs mcpqa.contracts --target <server>`.

They test each tool against its own published schemas: what the `inputSchema` allows gets a
clean answer that matches the `outputSchema`, what it forbids is refused, and the schemas are
valid JSON Schema. Each check is named for the rule it holds; the name is its stable ID in reports.
"""

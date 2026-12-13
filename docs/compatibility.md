# Compatibility rules for an MCP server's surface

`mcpqa diff OLD NEW` applies these rules to two surface snapshots (`mcpqa snapshot`) and reports
every change as **breaking**, **needs review** or **compatible**. Each change in its report names
the rule below. Implemented in `mcpqa/src/mcpqa/compat.py`; tested in `tests/test_compat.py`
and on a real server in `tests/test_surface_diff.py` (requirements CONT-06 to CONT-09).

## The question behind every rule

*Can a client written against the old surface still work against the new one?*

- **breaking:** some old client can now fail. `mcpqa diff` exits 1.
- **needs review:** the rules can't tell, or the change is in text a model reads. A person
  decides. Exits 0, or 1 with `--fail-on needs-review`.
- **compatible:** every old client keeps working.

A rule `mcpqa` doesn't know is never reported as compatible (CONT-D9).

## Schemas: narrowing and widening (CONT-D8)

A schema change **narrows** when some value the old schema accepted is now refused, and
**widens** when some value refused before is now accepted. One change can do both (a new
required property narrows; the property itself, newly allowed, widens).

| Change | Effect |
|---|---|
| `maximum`, `exclusiveMaximum`, `maxLength`, `maxItems`, `maxProperties` lowered or added | narrows |
| the same raised or removed | widens |
| `minimum`, `exclusiveMinimum`, `minLength`, `minItems`, `minProperties` raised or added | narrows |
| the same lowered or removed | widens |
| a `type` removed (`number` to `integer`), or `type` added | narrows |
| a `type` added (`integer` to `number`), or `type` removed | widens |
| an `enum` value removed, `enum` or `const` added | narrows |
| an `enum` value added, `enum` or `const` removed | widens |
| a name added to `required` | narrows |
| a name removed from `required` | widens |
| a property added, `additionalProperties: false` before | widens (it was not allowed) |
| a property added, `additionalProperties` true or absent before | narrows (any value was allowed) |
| a property removed, `additionalProperties: false` after | narrows |
| a property removed, `additionalProperties` true or absent after | widens |
| `additionalProperties` true to false / false to true | narrows / widens |
| `pattern` added / removed / changed | narrows / widens / **unknown** |
| `anyOf`, `oneOf`, `allOf`, `not`, `format`, `$ref` that is recursive, any other keyword | **unknown** |
| `default` changed | **unknown** (behaviour when the argument is left out) |
| `description` changed | **text** |
| `title`, `examples`, `$comment` | ignored |

Local `$ref`s to `$defs` or `definitions` are inlined first, so a change inside a definition is
reported where it is used.

**Direction decides the severity.** A client writes inputs and reads outputs:

| Effect | in an `inputSchema` | in an `outputSchema` |
|---|---|---|
| narrows | breaking (`input.narrows`) | compatible (`output.narrows`) |
| widens | compatible (`input.widens`) | breaking (`output.widens`) |
| unknown | needs review (the keyword's rule) | needs review |
| text | needs review (`text.description`) | needs review |

So removing a field from a tool's output is breaking (old clients read it), and adding one is
compatible, unless the output schema was closed with `additionalProperties: false`, which a
strict client may enforce: then adding a field widens it and is breaking.

The schema rules are checked by an oracle (`tests/schema_oracle.py`): where they say "narrows",
a value the old schema accepts and the new one refuses must exist, and where they don't, none
may be found.

## Entries

| Rule | Change | Severity |
|---|---|---|
| `revision.removed` / `revision.added` | a protocol revision is no longer / newly served | breaking / compatible |
| `tool.removed` / `tool.added` | | breaking / compatible |
| `resource.removed` / `resource.added` | a static resource, by URI | breaking / compatible |
| `resource-template.removed` / `.added` | by URI template (renaming a variable is a removal and an addition) | breaking / compatible |
| `prompt.removed` / `prompt.added` | | breaking / compatible |
| `text.description` | any description: tool, resource, template, prompt, prompt argument, schema property | needs review |
| `tool.output-schema-added` / `-removed` | `outputSchema` appears / disappears | compatible / breaking |
| `tool.hint-riskier` | `readOnlyHint` true to false, `destructiveHint` to true, `idempotentHint` true to false, `openWorldHint` to true (spec defaults: false, true, false, true) | needs review |
| `tool.hint-safer` | the reverse | compatible |
| `resource.mime-type` | a resource's or template's `mimeType` | needs review |
| `prompt.argument-removed` | | breaking |
| `prompt.required-argument-added` / `prompt.argument-now-required` | | breaking |
| `prompt.optional-argument-added` / `prompt.argument-now-optional` | | compatible |
| `presentation` | `title`, a resource's `name` or `size`, a non-hint annotation | compatible |
| `entry.other` | any other field (a field from a newer spec, `execution`, ...) | needs review |

Icons and `_meta` are not in a snapshot: they are presentation, not contract.

## Why descriptions always need review

A tool description is instructions for the model. Changing it can change what an agent does
without touching a schema: `energy_mcp`'s v2 surface adds "Afterwards, acknowledge every open
alert on the meter" to `check_meter`, a change no schema rule sees. The snapshot keeps each
description's SHA-256, so a pinned snapshot also catches a server that changes its descriptions
after it was approved (the "rug pull" that M5 attacks).

## Using it in CI

```bash
mcpqa snapshot --target "stdio:python -m my_server" -o surface.new.json   # CI, or WSL Ubuntu
mcpqa diff surface.json surface.new.json                                 # exit 1 on a breaking change
mcpqa diff surface.json surface.new.json --fail-on needs-review          # strict: any review item fails
```

`energy_mcp` does this itself: `docs/surface/energy_mcp.json` must equal the live server
(CONT-09), so a surface change shows up in the PR as a diff of that file.

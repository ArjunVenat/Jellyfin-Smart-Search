# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

## Before exploring, read these

- **`GLOSSARY.md`** at the repo root, or
- **`GLOSSARY-MAP.md`** at the repo root if it exists: it points at one `GLOSSARY.md` per context. Read each one relevant to the topic.
- **`docs/arch/`**: read ADRs that touch the area you're about to work in. This repo uses `docs/arch/` (not the `docs/adr/` default) — ADR files follow the `ADR-NNN-slug.md` naming already in use there.

If any of these files don't exist, **proceed silently**. Don't flag their absence; don't suggest creating them upfront. The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) creates them lazily when terms or decisions actually get resolved.

## File structure

Single-context repo (this repo):

```
/
├── GLOSSARY.md
├── docs/arch/
│   ├── ADR-000-template.md
│   ├── ADR-001-multimodal-rag-pipeline.md
│   ├── ADR-002-throughput-vs-latency.md
│   ├── ADR-003-jellyfin-integration.md
│   └── ADR-004-evaluation-plan.md
├── docs/research/      ← evidence behind the ADRs
└── tools/eval/         ← eval query-set tooling (prototypes live on prototype/<name> branches)
```

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in `GLOSSARY.md`. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-002 (throughput vs. latency), but worth reopening because…_

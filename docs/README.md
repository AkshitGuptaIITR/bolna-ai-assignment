# Docs

Design docs drive the implementation. Claude, as lead, writes each doc and records the decisions in it. Implementing agents, which can be any model, build a doc one phase at a time. People read the same file to review the plan and the result.

| # | Doc | Status |
|---|---|---|
| 01 | [Boilerplate: FastAPI + PostgreSQL + Docker](01-boilerplate.md) | Done |
| 02 | [Data model: call events and call state](02-data-model.md) | Done |
| 03 | [Webhook ingestion](03-webhook-ingestion.md) | Done |
| 04 | [Read endpoints: call state and history](04-read-endpoints.md) | Ready |

A doc's status is one of: Draft, Ready, In progress, Done. Decision records (ADRs) will live in `docs/adr/`.

## Rules for implementing agents

1. Before changing anything, read [CLAUDE.md](../CLAUDE.md) and then the whole design doc.
2. Do one phase at a time, in order. Create or edit only the files that phase lists.
3. Run every command in the phase's **Verify** step. Every check must pass.
4. **Don't commit.** Stop and report:
   - the files you created or changed
   - each Verify command with its result
   - anything you did differently from the doc, and why

   The user reviews the work and commits it with the phase's commit message.
5. If the doc is wrong, unclear or contradicts CLAUDE.md, stop and ask. Don't work around it.

## What every design doc contains

- A header with the doc's status and the docs it depends on
- A summary, including what's out of scope
- A decisions table: each decision and the reason for it
- The file layout once the doc is done
- Numbered phases, each with a goal, files, steps, verify commands and a commit message
- A "done when" checklist

Code snippets appear only where a smaller model is likely to get something wrong.

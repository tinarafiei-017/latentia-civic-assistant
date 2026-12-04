# Prompts

The text the language model receives. Edit these files to change its wording; no Python change is needed.
Safety (confirm before any write, one write only, never retry, cannot-verify on errors) is enforced in
`agent/agent.py`, NOT here: a prompt can change what the model says, never whether something gets saved.

| File | Used by | Purpose |
|---|---|---|
| `answer.md` | `rag/qa.py` | System prompt for grounded answers: use only the numbered sources, cite every claim with [n] |
| `answer_reminder.md` | `rag/qa.py` | Appended once if the first answer had no [n] markers (read-only retry) |
| `rerank.md` | `rag/qa.py` | Scores each candidate passage 0-10 (JSON), keeps the top 5 |
| `intent.md` | `agent/agent.py` | Classifies a message: ask / lookup / new_case / follow_up (JSON). `{known_refs}` is filled in by code |

Files are read once at start-up. If one is missing the app stops at start with a clear message.
After editing, rebuild: `docker compose up --build -d`.

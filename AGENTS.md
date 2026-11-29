# Contract service guide

Read the [README](README.md) for local setup and start at the [reference index](reference/README.md)
for development, production, and delegation guidance.

- Use WSL for local development by default.
- Delegation applies to Codex only. Codex reads [delegation guidance](reference/agents.md) before
  delegating and records each attempt. Other agents work directly without subagents or an
  observation log.
- Never commit `.env`, credentials, service tokens, or real documents.
- Connect to production or send it any requests only at the user's explicit request. Update
  production files through Git.
- Write the human-facing `README.md` in Russian. Write all other project and agent documentation
  in English and keep this file short. Put topic-specific instructions in `reference/` and link
  them from the reference index.

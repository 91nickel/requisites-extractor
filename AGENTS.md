# Contract service guide

Read the [README](README.md) for local setup and start at the [reference index](reference/README.md)
for development, production, and delegation guidance.

- Use WSL for local development by default.
- Before delegating, read [delegation guidance](reference/agents.md) and record each attempt.
- Never commit `.env`, credentials, service tokens, or real documents.
- Connect to production or send it any requests only at the user's explicit request. Update
  production files through Git.
- Write the human-facing `README.md` in Russian. Write all other project and agent documentation
  in English and keep this file short. Put topic-specific instructions in `reference/` and link
  them from the reference index.

# Delegation and observations

**Scope: Codex only.** This guidance and the observation log apply to Codex. Other agents work
directly: they investigate, edit, and verify themselves without subagents and without recording
rows in [the observation log](agent-observations.md).

Follow the active environment and user instructions first. The team lead owns the full task,
integration, and verification and may investigate or edit directly. Small or tightly coupled
changes can be handled directly. Delegate bounded independent work only when allowed and when
it improves quality or saves time. Aim for at most two concurrent subagents and assign file
ownership before anyone edits overlapping paths.

| Role | Responsibility |
| --- | --- |
| Researcher | Investigate read-only and report findings, evidence, and open questions. |
| Implementer | Make changes within the agreed file boundaries and run the relevant checks. |

Use the environment's role facilities where available. For each delegation, specify the expected
result, file boundaries, relevant constraints, and checks. Pass only the context needed for the
assignment. Project guidance does not enforce role permissions or concurrency limits.

Default to Sol with low reasoning when supported and permitted. Use the least costly available
configuration adequate for the work. Without explicit user permission, do not select a model
stronger than Sol or reasoning above high. After a failed attempt, diagnose the cause first and
increase capability within those limits only when justified. Ask the user before exceeding them.

## Observation log

When work is delegated, record one row per actual attempt in
[agent-observations.md](agent-observations.md). Use `unknown` for unavailable values. Record
tokens or cost only when a reliable source provides them, and state the measurement scope
such as an attempt or the whole task. Compare similar tasks and investigate failures before
escalating. A single observation is insufficient to change defaults or claim savings.

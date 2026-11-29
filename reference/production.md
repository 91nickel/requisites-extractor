# Production

Connect to production or send it any requests only at the user's explicit request. This applies
to checks as well as changes. Update production files through Git.

Use [the production section of the README](../README.md#производственное-развёртывание) for the target host, checkout
path, origin, Compose command, and nginx setup. Once authorized, verify the actual checkout and
deployment state before acting. During a rollout, check nginx access restrictions against the
actual topology and verify the Terra form, API access, and both DOCX templates.

The request journal can contain personal data, original attachments, and generated DOCX files.
Use [the README's journal procedures](../README.md#журнал-запросов) and restrict access to
authorized administrators. Keep the state volume when redeploying. Removing the volume also
removes the daily quota counter and journal.

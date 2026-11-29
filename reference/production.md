# Production

Connect to production or send it any requests only at the user's explicit request. This applies
to checks as well as changes. Update production files through Git.

Use [the production section of the README](../README.md#производственное-развёртывание) for the
target host, checkout path, origin, and Compose command. Once authorized, verify the actual checkout
and deployment state before acting. The Bitrix PHP client on the same host contacts the service
directly at `http://127.0.0.1:18080` using the shared `CONTRACT_SERVICE_TOKEN`. Verify that the
Compose port is published only on the loopback address, the API rejects requests without the token,
and the Terra form, group access restrictions, direct library access restrictions, and both DOCX
templates work as expected.

The request journal can contain personal data, original attachments, and generated DOCX files.
Use [the README's journal procedures](../README.md#журнал-запросов) and restrict access to
authorized administrators. Keep the state volume when redeploying. Removing the volume also
removes the daily quota counter and journal.

## Legacy nginx route

After the direct connection works, an administrator with root access must remove the obsolete
`/api/service/contract/` include from the active nginx HTTPS configuration. The include currently
points to `/home/httpd/terraled/www/.docker/contract/nginx.conf` in the Terra checkout. Keep that
file and its access restrictions in place until the administrator removes the include, checks the
configuration with `nginx -t`, and reloads nginx successfully. Verify that the old route no longer
forwards to the service.

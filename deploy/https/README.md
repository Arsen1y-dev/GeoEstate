# GeoEstate HTTPS / operator pilot

The HTTP dashboard remains on its original origin while the admin has a separate HTTPS-only listener. Do not blanket redirect until browser-local backup export/import has been verified. No paid domain or VM resource is required while this static IP is valid.

Certbot 5.12.1 was installed in `/opt/geoestate-certbot` with only python3.12-venv and its two wheel packages added to Ubuntu; no existing packages were upgraded. Use the same version or a maintained Certbot >=5.4. The publicly trusted IP certificate uses the required `shortlived` profile (160h). First use a separate staging configuration and webroot, then issue the real certificate with `certonly --webroot -w /var/www/geoestate --ip-address <IP> --preferred-profile shortlived`. Do not replace the public vhost. Use the separate secure vhost, real origin, and operator authentication instructions in `../OPERATOR.md`. Credentials and TLS private keys must remain outside Git. Set up a six-hour renewal timer, reload only after `nginx -t`, and check the served certificate with `openssl s_client` and `openssl x509 -checkend 172800`. Keep the older SSH launcher as recovery.

Acceptance 2026-12-21: staging and production issuance succeeded; external TLS verification 0; anonymous API 401, cross-origin POST 403, authenticated 200 with live data, logout 303 then 401; original HTTP /health 200; staging renewal with deploy hook succeeded. Physical iPhone Safari not tested. No HTTP redirect. Backup migration before public HTTPS is a separate step.

## Stage 4: serve dashboard on both origins, without migration by fiat

The HTTPS vhost now uses the same public routes, roots, method gates and /api/ fallback as HTTP. Do **not** redirect all HTTP traffic or set HSTS before the user explicitly migrates their browser data. The HTTPS admin keeps its existing private backend and no-store/CSP response headers; only its own route may reach port 18732. The CI parity test detects any drift in the public location blocks.

First inspect active 443/80 config and compare exact digest, no secret reads. Upload only `geoestate-admin-tls.conf.example` and `publish-public-https.sh` to a new root-owned private staging directory. Execute on VPS with the expected current TLS vhost hash:

```sh
bash /root/private-staging/publish-public-https.sh /root/private-staging/geoestate-admin-tls.conf.example <expected-current-sha256>
```

This saves the original vhost, swaps its one file, checks Nginx syntax, reloads only Nginx and verifies both independently served root hashes and health plus anonymous private route status. On a failed check it restores the prior digest and reloads, rejecting concurrent changes. No containers restart. For later manual rollback compare the current digest against that candidate and use the exact verified original; if another deployment occurred, stop. Repeat actual external browser checks after publication, including every public API query, assets, and authenticated admin login/logout, desktop and mobile layouts.

Before assigning HTTPS as canonical, the user opens the original HTTP dashboard's menu → Мои данные → Скачать копию; then opens the HTTPS dashboard explicitly → Мои данные → Восстановить из файла → Добавить записи. Verify history/favorites in the new origin before ever considering a redirect. The source HTTP origin is still available and unaltered. Browser export is local and can contain private addresses and calculations; never transmit the file to the server.

`web/scripts/backup-transfer-validation.cjs` now runs in CI with separate simulated HTTP and HTTPS origins; actual UI download/import, whitelisted keys, preservation of already existing values, duplicate reimport and rejection of invalid format are assertions. The fixture does not establish that the user's actual browser data have migrated.

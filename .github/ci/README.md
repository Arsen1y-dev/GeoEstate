# GeoEstate CI

Pushes to `main` and pull requests targeting `main` run four independent checks:
Frontend build and unit tests, API and operator fixtures, Parser offline fixtures,
and Chromium Buyer and Seller fixtures. All run without a database, production
files or VPS access. The browser uses the built site on a random loopback port,
with mocked API responses and non-loopback requests aborted by the test. This
does not exercise the real inference model, listing sources or deployment.
Feature-branch pushes do not launch a duplicate PR run. No path exclusions;
stale runs of the same event and ref are cancelled. Required checks in branch
protection are configured separately.

Use the commands in [ci.yml](../workflows/ci.yml) to run locally (for Playwright
on macOS, omit `--with-deps` from the Chromium installation command). Node 22
and Python 3.11 match the CI toolchains. When Python requirements change,
regenerate the combined API lock and its lightweight parser subset together:

```sh
uv pip compile ml_service/requirements.txt parser/requirements.txt --python-version 3.11 --universal --generate-hashes --no-emit-index-url -o .github/ci/python.lock
uv pip compile parser/requirements.txt --constraint .github/ci/python.lock --python-version 3.11 --universal --generate-hashes --no-emit-index-url -o .github/ci/parser.lock
```

## Manual frontend bundle

On the GitHub Actions tab choose **GeoEstate manual frontend bundle**, select
`main` and enter the full lowercase 40-character SHA of the desired revision.
Only a commit in `main`'s history proceeds; it needs the CI V2 fixture and lock
files to pass. The four checks run against that exact revision. If all pass, the
build job independently checks out the same SHA and uploads only a compressed
`dist/`, build metadata, and the SHA-256 manifest. The artifact expires after
seven days. It does **not** deploy, tag, change configuration or need VPS secrets.

Download the artifact from that successful run. Match the repository and
revision in `BUILD.txt`, then run `sha256sum -c SHA256SUMS`
(`shasum -a 256 -c SHA256SUMS` on macOS) before extracting. GitHub also records
the uploaded artifact digest in the job summary. The checksums verify integrity;
they are not a digital signature. No privileged attestation token is requested.

For an authorized manual cutover, first verify the live app and retain its
current frontend as a rollback target. Use [the manual operator procedure](../../deploy/OPERATOR.md)
for independent backup proof, live-service safety and rollback discipline.
Stage the new frontend separately, verify its files and smoke-test before
switching. After switching, verify public UI and API health plus the ongoing
monitor's batches/checkpoint. Switch back to the prior frontend if those checks
regress. Keep backend, parser, data and models out of this frontend-only bundle.

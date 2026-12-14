# GeoEstate CI

Two checks run on pushes to main and pull requests targeting main. Feature-branch pushes do not launch a second copy of PR checks. No path exclusions, privileged PR events, deployment, secrets or production service connections. Older checks on the same ref are cancelled.

Frontend: Node 22, npm ci, Node unit tests and the production TypeScript/Vite build. Python: Python 3.11 (as in the service image), API and operator fixtures, offline parser tests with mocked upstream calls. Live browser flows, DB integration, model-artifact predictions and VPS checks are separate. No real listing data is needed.

From a clean checkout, use the commands in .github/workflows/ci.yml. When the two requirements inputs change, regenerate the hash-pinned lock with:
```sh
uv pip compile ml_service/requirements.txt parser/requirements.txt --python-version 3.11 --universal --generate-hashes --no-emit-index-url -o .github/ci/python.lock
```
Review lock changes and verify both CI checks. The workflow does not change branch protection automatically.

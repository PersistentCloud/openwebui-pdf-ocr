# openwebui-pdf-ocr

Lightweight external document loader for [Open WebUI](https://openwebui.com) that adds PDF and image OCR through [Bifrost](https://github.com/maximhq/bifrost). It runs as a compact Python HTTP service and does not require local AI models or a local OCR stack.

## Features

- **PDFs:** embedded text is extracted with `pypdf` without a vision call. Sparse or scanned pages are rendered with PDFium (`pypdfium2`) and OCR'd through a Bifrost vision model.
- **Images:** OCR'd through the selected vision model.
- **Text, HTML, and Office files:** text, HTML, DOCX, XLSX, PPTX, ODT, and EPUB are extracted locally.
- **Open WebUI external loader protocol:** `GET /health` and authenticated `PUT /process`, with 0-based `page` metadata per result.
- **Bounded processing:** page limits, per-PDF and global OCR concurrency, request timeouts, upload limits, and Office decompression limits.
- **Model discovery and fallback:** discovers available models from Bifrost, prefers the configured OCR model, and falls back when a model fails.

## Quick start

Requirements: Docker, a reachable Bifrost endpoint, and a Bifrost virtual key with chat/model access.

### Docker Compose

The example Compose file expects an existing Docker network named `ai` containing Bifrost:

```sh
cp .env.example .env   # set PDF_OCR_API_KEY and BIFROST_API_KEY
docker compose -f docker-compose.example.yaml up -d
```

### Docker

```sh
docker run -d --name ai_pdf_ocr --restart unless-stopped \
  --network ai \
  -e PDF_OCR_API_KEY='change-me' \
  -e BIFROST_BASE_URL='http://bifrost:8080/v1' \
  -e BIFROST_API_KEY='your-bifrost-virtual-key' \
  persistentcloud/openwebui-pdf-ocr:latest
```

### Open WebUI configuration

In Open WebUI's external document loader settings:

- **Content Extraction Engine:** `External` (`rag.content_extraction_engine = "external"`)
- **External Document Loader URL:** `http://ai_pdf_ocr:8080` (`rag.external_document_loader_url`)
- **External Document Loader API Key:** the same value as `PDF_OCR_API_KEY`

Open WebUI automatically sends the URL-encoded filename in `X-Filename`. The service also accepts the legacy `X-File-Name` header. No custom headers are required, and `X-File-Id` is not used.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `PDF_OCR_PORT` | `8080` | HTTP listen port; the Docker healthcheck honors this value |
| `PDF_OCR_API_KEY` | none (required) | Bearer secret required by the loader endpoint |
| `BIFROST_BASE_URL` | `http://bifrost:8080/v1` | OpenAI-compatible Bifrost API base URL |
| `BIFROST_API_KEY` | none (required for OCR) | Bifrost virtual key with chat/model access |
| `OCR_MODEL` | `auto` | Discover an available model; an explicit model ID overrides discovery |
| `OCR_MODELS` | `deepseek-v4.1-flash,kimi-k3.2-flash` | Ordered preferred models and fallbacks |
| `OCR_REASONING_EFFORT` | `low` | Sent when supported; dropped and retried only on HTTP 400/422 |
| `OCR_MODEL_CACHE_TTL` | `300` | Seconds to cache `/models` discovery |
| `PDF_OCR_MAX_PAGES` | `30` | Maximum PDF pages processed |
| `PDF_OCR_CONCURRENCY` | `2` | OCR pages processed in parallel per PDF |
| `PDF_OCR_GLOBAL_CONCURRENCY` | `4` | Global cap on outbound vision requests |
| `PDF_OCR_PAGE_TIMEOUT` | `120` | Per-attempt request timeout in seconds |
| `PDF_OCR_TOTAL_PAGE_TIMEOUT` | `180` | Total per-page budget including retries, fallback, and semaphore wait |
| `PDF_OCR_MODEL_ATTEMPTS` | `2` | Maximum attempts per model, including a 400/422 reasoning-effort retry |
| `PDF_OCR_DPI` | `150` | DPI used when rasterizing scanned PDF pages |
| `PDF_OCR_MAX_TOKENS` | `8192` | Maximum OCR response tokens |
| `PDF_OCR_MIN_TEXT_CHARS` | `30` | Embedded-text threshold separating text pages from scanned pages |
| `PDF_OCR_MAX_BYTES` | `104857600` | Maximum upload size in bytes |

The example Compose file sets `PDF_OCR_CONCURRENCY=3` and `PDF_OCR_GLOBAL_CONCURRENCY=4`.

### Model selection

`OCR_MODEL=auto` calls Bifrost `/models`, strips any `provider/` prefix, chooses the first available configured model from `OCR_MODELS`, and retains configured models as fallbacks even when discovery is incomplete, malformed, or unavailable. DeepSeek V4.1 Flash is the default primary model and Kimi K3.2 Flash is the fallback.

Only HTTP statuses `408`, `409`, `425`, `429`, `500`, `502`, `503`, `504` and network errors are retried. Other HTTP errors fail over immediately, except HTTP 400/422 from a rejected `reasoning_effort`, which retries the same model without that parameter when another attempt is available. A failed model-list refresh preserves the last good cache; stale cached models are served while one request refreshes discovery.

## Processing details

- PDF text is extracted with `pypdf`; only pages with fewer than `PDF_OCR_MIN_TEXT_CHARS` extracted characters are rasterized with PDFium and sent to the OCR model.
- Embedded text pages never trigger a vision request.
- Office/EPUB zip entries are bounded at 20 MiB per entry and 64 MiB total uncompressed.
- Invalid, corrupt, password-protected, unsupported, or oversized uploads return HTTP 4xx responses. Encrypted PDFs with an empty user password are extracted/rendered normally. Upstream OCR failures after retries/fallback return HTTP 502.
- PDF parsing/rendering is serialized internally because PDFium is not thread-safe; network OCR calls run concurrently under the configured limits.

## Development

Requires Python 3.11 or newer.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
ruff check .
ruff format --check .
python -m unittest discover -s tests -t . -v
```

The test suite uses synthetic PDFs/documents and local fake HTTP servers; it does not require API keys, network access, or Docker.

### Project layout

```text
src/openwebui_pdf_ocr/
  config.py      environment -> immutable Settings
  models.py      Bifrost /models discovery, cache, and candidate ordering
  vision.py      OCR requests, retries, timeouts, concurrency, and fallback
  office.py      HTML, text, and zip-based Office/EPUB extraction
  extractors.py  PDF/image handling, rendering, and page metadata
  server.py      HTTP protocol and server wiring
  __main__.py    console entry point
tests/           unittest suite and synthetic PDF helper
```

## Docker image and CI

`.github/workflows/ci.yml` runs Ruff and the test suite on pushes to `main`/`master`, pull requests, tags matching `v*.*.*`, and manual runs. It also builds the container image on pull requests without pushing, and pushes to Docker Hub on branch/tag pushes and manual non-PR runs.

Workflow image tags:

- Branch and short-SHA tags.
- `X.Y.Z` and `X.Y` tags for stable `vX.Y.Z` releases.
- `latest` on the default branch and stable semver tags.

The workflow pins actions to full commit SHAs and `.github/dependabot.yml` proposes monthly updates for GitHub Actions and Python dependencies.

To publish from GitHub Actions:

1. Create the public GitHub repository and push the default branch.
2. Create the Docker Hub repository (default `persistentcloud/openwebui-pdf-ocr`).
3. Create a Docker Hub personal access token with **Repo Read & Write** permission.
4. Add repository secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` under **Settings → Secrets and variables → Actions**.
5. Push to `main`, open a pull request, or run **CI and Docker Hub** from the Actions tab.

Pull requests test and build without requiring Docker Hub secrets; non-PR runs require both secrets for login and push.

### Versioning and releases

`pyproject.toml` (`[project].version`) is the single source of truth. Runtime `openwebui_pdf_ocr.__version__` reads installed package metadata, `build.sh` tags local images from `pyproject.toml`, and CI rejects a `v*.*.*` tag that does not match `v` + package version.

To release: bump `version` in `pyproject.toml`, commit, and push the matching tag (for example `v1.0.0`).

### Manual image build

Prerequisites: Docker Compose v2 (`docker compose`) and Python 3.11+ for `tomllib`.

```sh
docker login
./build.sh
```

`build.sh` builds via Compose, verifies `persistentcloud/openwebui-pdf-ocr:local`, and pushes both `:<version>` and `:latest`. An optional registry prefix is supported, for example `./build.sh ghcr.io/`.

If renaming the image, update `.github/workflows/ci.yml` (`images`), `build.sh` (`LOCAL_REPOSITORY`), `docker-compose.build.yaml`, `docker-compose.example.yaml`, and the `docker run` example above.

## License

Licensed under the [Apache License 2.0](LICENSE). Third-party runtime components and their licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Open WebUI and Bifrost are separate services and are not bundled in this repository or image.

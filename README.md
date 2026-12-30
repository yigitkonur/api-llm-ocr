# api-llm-ocr

Convert PDFs to Markdown with a vision deployment on Azure OpenAI. The API accepts a PDF upload or an HTTP(S) URL. It renders the pages locally, sends PNG images to the configured deployment and returns the transcription in page order. The model can describe images and format headings and tables. Review its output for transcription errors.

[Watch the demo](https://github.com/user-attachments/assets/6b39f3ea-248e-4c29-ac2e-b57de64d5d65) with mixed-orientation Apollo 17 flight documents.

## Install and run

Use Python 3.11 or newer. From the repository root run

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Set these values in `.env`. Environment variables take precedence.

```dotenv
OPENAI_API_KEY=your_api_key
AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com/
OPENAI_DEPLOYMENT_ID=your_vision_deployment
HOST=127.0.0.1
PORT=8000
```

Use the **deployment name** from Azure. Choose a deployment with image input and [Responses support in your region](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/responses). Neither the service nor this example pins a model.

Start the service with `python -m swift_ocr` or `api-llm-ocr`. Both commands accept `--host`, `--port`, `--workers` and `--reload`. Explicit flags override the environment. Without any host setting these commands retain the original `0.0.0.0` binding. The sample file binds to loopback. Direct Uvicorn users can still run `uvicorn main:app` or `uvicorn swift_ocr.app:app` and set the listener via Uvicorn flags.

Open [the API docs](http://127.0.0.1:8000/docs) or check `GET /health`. Both `/` and `/health` report local configuration without calling Azure. Protect the API with authentication and traffic limits before exposing it to others. Requests can incur provider charges and include document contents.

## Submit one document

```bash
curl http://127.0.0.1:8000/ocr -F 'file=@document.pdf'
curl http://127.0.0.1:8000/ocr -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/document.pdf"}'
curl http://127.0.0.1:8000/ocr --data-urlencode 'url=https://example.com/document.pdf'
```

The same URL field works in multipart forms. Supply exactly one source. Use an unencrypted PDF with a PDF header.

```json
{
  "text": "# Document title\n\n## Section 1\n\nExtracted text...",
  "status": "success",
  "pages_processed": 5,
  "processing_time_ms": 1234
}
```

Errors include a `detail` field. A failed batch cancels sibling tasks. A provider request already received by Azure can still incur charges.

| HTTP | Meaning |
|---|---|
| 400 | Missing or conflicting sources, invalid PDF, blocked address or failed download |
| 413 | Request, PDF, page count or rendered dimensions exceed limits |
| 422 | Malformed JSON or invalid URL |
| 429 | Provider rate limit persists or its requested delay exceeds the configured cap |
| 500 | Local processing error |
| 502 | Provider rejected the call, was unavailable, or returned empty or incomplete output |
| 503 | Document slots are full. Retry later |
| 504 | Download deadline or provider timeout |

## Configuration and migration

- The default `OPENAI_API_VERSION=v1` uses Azure `/openai/v1/responses` with `store=false`. Both a resource root and a URL ending in `/openai/v1/` work. An explicitly dated version such as `YYYY-MM-DD` or `YYYY-MM-DD-preview` keeps the existing Azure Chat Completions route for older deployments. Check that Azure still serves your version. Remove any model name in `OPENAI_API_VERSION` from older examples.
- Leave `OCR_TEMPERATURE` and `OCR_TOP_P` unset unless the deployment supports those parameters. The service omits them by default. Deployment names are arbitrary, so the service cannot infer model capabilities from the name.
- The OpenAI Python SDK now uses the 3.x line. FastAPI and Uvicorn require Python 3.11+. The runtime dependencies live in `pyproject.toml`. The requirements file installs the project itself.
- URL requests accept identity-encoded HTTP responses. Downloads do not use ambient proxies or persist cookies. Each connection, including redirects, must use a public address by default. Only enable `ALLOW_PRIVATE_URLS` in a trusted environment. Enforce outbound network policy at deployment too.

| Setting | Default | What it controls |
|---|---:|---|
| `MAX_PDF_BYTES` | 26214400 | 25 MiB per file or download. Multipart bodies get 64 KiB extra for framing. JSON and URL-encoded forms have a 64 KiB limit |
| `MAX_PDF_PAGES` | 100 | Page count checked before OCR |
| `MAX_PAGE_PIXELS` | 12000000 | Per-page raster area after zoom, checked across the entire PDF before OCR |
| `PDF_ZOOM_FACTOR` | 2 | Render scale from 1 to 4 |
| `PDF_DOWNLOAD_TIMEOUT` | 30 | Seconds for all redirects and the body together |
| `PDF_MAX_REDIRECTS` | 3 | Redirects allowed per download, 0 to 10 |
| `ALLOW_PRIVATE_URLS` | false | Permit local and private PDF destinations |
| `MAX_CONCURRENT_DOCUMENTS` | 4 | Simultaneous documents, including uploads and downloads |
| `MAX_CONCURRENT_PDF_CONVERSION` | 4 | Shared PyMuPDF worker processes |
| `MAX_CONCURRENT_OCR_REQUESTS` | 5 | Batches in flight across all requests, including rendering and backoff |
| `BATCH_SIZE` | 1 | Pages per call, 1 to 10 |
| `OCR_MAX_TOKENS` | 4000 | Output budget per batch. Reduce batch size or increase this value if output is truncated |
| `OCR_TIMEOUT` | 120 | Seconds per provider attempt |
| `MAX_RETRIES` | 10 | Total attempts per batch including the first. Set to 1 to disable retries |
| `RETRY_BASE_DELAY` / `RETRY_MAX_DELAY` | 1 / 120 | Initial and maximum backoff in seconds. If the base exceeds the maximum, every local backoff uses the maximum |

Concurrency limits apply **per Uvicorn worker**. More workers multiply memory use and potential provider load. Every worker owns one process pool, downloader and SDK client. Images are rendered one batch at a time per active slot. The service only retains finished text for reordering. Temporary PDF files are removed after workers finish, including on errors. Byte and pixel limits do not impose a hard CPU or memory quota on native PDF parsing.

The application retries rate limits, timeouts, connection failures and server failures. SDK retries are disabled. For a 429, the service prefers a valid `retry-after-ms` value and falls back to numeric `Retry-After` seconds. A delay above `RETRY_MAX_DELAY` returns 429 immediately. The service never retries a truncated response automatically.

## Local verification

```bash
uv sync --locked --extra dev
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy .
uv build
```

For the server smoke test alone run `.venv/bin/python -m pytest tests/test_cli.py -s`. It starts the module CLI and a loopback PDF and model server with synthetic credentials and generated documents. It checks all input formats, rendered image order, health during a held download, overload handling and cleanup. No Azure account is needed.

## License

[AGPL v3 or later](LICENSE.md). This project uses PyMuPDF.

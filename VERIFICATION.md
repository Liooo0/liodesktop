# LioDesktop v0.3.0 Verification Ledger

> Verified on macOS (Apple Silicon) with Python 3.11.15, Ruff 0.17.8, Pytest 9.2.0, Node.js, and headless Chromium via Playwright.

## 1. Automated Python Test Suite & Linter

```bash
.venv/bin/ruff check .
# All checks passed!

.venv/bin/pytest tests/ -q
# 166 passed (146 baseline + 20 v0.3.0 regression & contract tests)
```

Key verified areas:
- **SSE Streaming via SmartHttp**: `ask_stream()` routes through `SmartHttp`, automatically falls back to direct connection on dead proxy, enforces auth/rate/network error prefixes, and passes sanitized multi-turn `history`.
- **Provider Management**: `upsert()` preserves saved API key on blank edit and inherits preset labels; `DELETE /api/providers/<name>` rotates active provider; `/api/providers/test` can reuse stored key without re-entering secrets.
- **Model Radar & GitHub Radar**: `extract_model_names()` recognizes space-separated and modern model identifiers (`Mistral Large 4`, `DeepSeek R1`, `Qwen 3 32B`, `Claude 4 Sonnet`, `Gemini 2.5 Pro`, `o3-mini`, `Llama 4 Scout`); `GitHubRadar` attaches `User-Agent`, optional `GITHUB_TOKEN`, and maps 403/429 to `limit:`.
- **History & Diagnostics**: SQLite WAL history search (`?q=`), single-item delete (`DELETE /api/history/<id>`), kind clear (`POST /api/history/clear`), strict `DEMO_TAG` isolation, and zero secret leakage in `GET /api/diagnostics`.
- **macOS Tray & Cross-Platform Launcher**: AST verification confirms `TrayHandler.showClicked_` and `quitClicked_` are exposed to ObjC selectors; CLI `--web` / `--port` / `--demo` / `--version` flags verified.
- **16-bit Photo Pipeline V1**: Full 12000×12000 uint16/uint8 TIFF synthesis, EXIF Orientation 1-8 pixel normalization, Display P3 ICC round-trip byte verification, atomic non-overwriting publish, and oversize exclusion gates.

## 2. JavaScript Markdown & XSS Unit Verification

Verified directly in Node.js against `ui/app.js`:
- `node --check ui/app.js` exits `0`.
- `javascript:` link schemes are neutralized and `<script>` payloads are escaped.
- GFM pipe tables render semantic `<table class="md-table">` with `<th scope="col">`.
- Fenced code blocks protect raw syntax from inline formatting and include `.md-code-copy` buttons.
- External `https://` links emit `target="_blank" rel="noopener noreferrer"`.

## 3. Live Playwright Headless Browser E2E Verification

Executed against a live isolated `app.py --web --demo` server (`viewport=1360×860`, `device_scale_factor=2`):

| Check | Result |
| :--- | :--- |
| Console errors | `0` |
| Uncaught page errors | `0` |
| HTTP 5xx responses | `0` |
| Topbar version badge | `v0.3.0` (locked at `y = 0`) |
| Demo Radar cards | `5` rendered with quick Verify & Ask AI buttons |
| Rumor Verifier report | `⚠️ 部分存疑` (68%), `3` clickable official source cards, `3` history cards |
| Verify history restore | Clicking history card restores full structured report |
| Chat GFM table & lists | `1` rendered GFM comparison table, continuous `3`-item `<ol>`, live SSE streaming (`8` total messages) |
| Photo Pipeline live scan & plan | `3` synthetic 16-bit Display P3 TIFFs → `6` grid slots (`1` rotated 90° slot with PixelCake manual face banner) |
| Native `<dialog closedby="any">` | Shortcuts dialog opens via `.showModal()` (`open === true`) and closes on `Escape` |
| Light / Dark Theme toggle | Switching to Light updates `<meta name="color-scheme" content="light">` and computed body bg `rgb(246, 248, 250)` |
| Provider UI persistence | Preset apply + save renders active provider badge & provider list item |

Captured retina screenshots in [`docs/screenshots/`](docs/screenshots/):
- `radar-dark.png`
- `radar-light.png`
- `verify-report-dark.png`
- `chat-stream-dark.png`
- `pipeline-preview-dark.png`

## 4. Security & Privacy Pre-Release Audit

Scanned with `public-repo-guard` (`--mode=release`, L1–L6: file classes, content secrets/PII, full Git history, author identity, image EXIF metadata, remote surface):

```text
public_repo_guard v2 [release] -> Verdict: PASS WITH NOTES (Exit Code: 0)
```

No high/medium findings detected across working tree, full Git history, commit author metadata, or captured PNG screenshots.

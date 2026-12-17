# Local automation console

One application serves profile setup, creator discovery, model/capture review, operational logs, latency comparisons, and Gmail outreach. There is no application login. YouTube, LinkedIn, extensions and Gmail still use their own account connections.

## Start and test

Run these commands yourself in PowerShell from the project folder:

```powershell
cd D:\Intellema\Email-Auto
uv sync
uv run main.py
```

Open http://127.0.0.1:8765/. The console opens automatically unless you use `uv run main.py dashboard --no-open`. The configured port is printed in the terminal. Stop the application with Ctrl+C. Run one application process against a data directory.

Optional verification, also run manually:

```powershell
uv run python -m unittest discover -s tests -t . -v
```

Browser fixture tests are opt-in with `$env:RUN_BROWSER_TESTS="1"`. They require Chrome/Playwright execution permission. The normal test suite uses local fixtures and mocked provider responses. Tests do not verify live account integrations.

## First use

The sidebar follows the working order: **Setup**, **Discover**, **Outreach**. **Activity & timing** and **Capture review** hold diagnostics and model testing.

1. On **Setup**, choose a profile, connect its browser accounts, select discovery methods, and configure your model. Follow the four numbered sections. Save before leaving.
2. Use **Save & test connection** to check available models. To test inference, open **Capture review**. Start with **Test text**, then choose **Test image + text**, select a saved capture and send. Requests use the saved URL, model and API key; the image prompt is filled from the instructions file. The response and elapsed time are displayed and recorded.
3. On **Discover**, add a creator or expand CSV import. Creators enter the queue first. **Start discovery** runs queued creators; optional limits and retries are under **Run options**.
If a stale browser is found before starting a creator, the worker reopens it. If the browser or working tab closes during a creator, that task fails, the run stops, and later creators remain queued. An unsuccessful method followed by empty results is also recorded as failed. Emails already saved remain available. Restart the app and explicitly retry the failed creator after reviewing its error.

4. Watch the current creator and method. **Stop run** leaves interrupted work paused. Open **Found emails** to review results or export them. The next-step banner recommends an action from the actual queue and session state.
5. On **Activity & timing**, choose a run and switch between history, timing comparison, event log and model requests. Capture review is also available from this page.
6. On **Outreach**, connect Gmail, import discovered recipients, review addresses and approvals, then prepare your message. A final confirmation shows the sending batch.

Model requests use the **OpenAI Python SDK** by default: `OpenAI(base_url=..., api_key=...)` and `client.chat.completions.create(...)`. Image requests contain the cropped image as a base64 data URL followed by the saved prompt, with `max_tokens=1024`. The configured timeout is respected and automatic retries are disabled. Capture review selects **Backend - OpenAI Python SDK** by default; Playwright HTTP, Python HTTP and browser requests are available under **Connection options**. For browser requests, paste the key in the password field for that request; the model server must allow the dashboard's origin through CORS. Failed inference is not automatically resent through another connection.

SDK requests stream by default (`MODEL_STREAM=true`). Capture review provides a streaming checkbox under Connection options. If the server does not support streaming, disable it for the manual test. The final reply is assembled from content chunks; interrupted output is recorded as a failed request and is never returned as a completed answer. Activity records when response headers and the first stream chunk arrive.

When a connection resets, you can run this diagnostic yourself without opening the automation browser or running inference:

```powershell
uv run main.py model-check
```

It prints the effective model URL, configured proxy hostnames, timeout and the result of GET /models. It does not print the API key or modify the proxy configuration. It can be run while the dashboard is open and does not write operational CSV records.

When a connection resets, use **Check connection (no generation)** on Capture review. This requests the model list without running inference. Expand **Connection diagnostics** to see the effective URL, model, timeout and proxy hostnames without credentials. On the GPU PC, open the ngrok inspector at `http://localhost:4040` and check whether the failed POST arrived and what the upstream model server returned. Streaming cannot repair a connection that fails before response headers or a server that crashes. The app reports the failure stage and keeps the underlying exception; it does not change proxy settings or retry inference automatically.

For the GPU-hosted endpoint, configure `MODEL_BASE_URL`, the exact `MODEL_NAME`, `MODEL_API_KEY` and `MODEL_TIMEOUT_SEC` in `.env`. Restart after changing the key or timeout. Saved URL/name overrides also appear on Setup. Slow inference may need several minutes; Capture review displays elapsed waiting time. No live inference is performed until you click Send.

## Pages

| Page | Purpose |
|---|---|
| `/` | Creator import, queue, start/stop, current stage, results, usage and recent activity |
| `/settings` | Create/select browser profiles, setup/session commands, discovery methods, model URL/name/prompt and CSV downloads |
| `/observability` | Persistent runs, correlated events, stage/operation timing, run-to-run comparisons and model evidence |
| `/captures` | Text-only connection tests, saved image/OCR preview, exact image prompt and model responses |
| `/emails` | Verification, Gmail connection, outreach approval/sending and bounce checks |

The separate capture server on port 8766 has been removed. Capture review is part of the same dashboard.

## Configuration

`.env.example` documents startup values. `.env` has been organized into application, model, discovery, pacing, service limits, outreach and optional-provider sections. Existing configured values are preserved and duplicate keys are removed.

Common settings:

```dotenv
DASHBOARD_HOST=127.0.0.1
DASHBOARD_PORT=8765
PROFILE_ID=test
BROWSER_CHANNEL=chrome
MODEL_BASE_URL=http://127.0.0.1:8000/v1
MODEL_NAME=GLM-4.6V-Flash
MODEL_API_KEY=not-needed
CAPTCHA_PROVIDER=glm
```

For a replacement hosted pod, change the URL in **Setup** and save. `MODEL_API_KEY` is optional for an unauthenticated local/pod API; real keys belong in `.env`. Save the model name actually advertised by the endpoint.

Dashboard-saved model URL/name/prompt, discovery methods and search provider take precedence over startup defaults. They are stored in `data/settings.csv`. **Restore .env workflow defaults** reapplies the currently loaded startup values and the default prompt file. Restart after editing `.env`.

The default prompt lives in `prompts/image-grid.txt`. Once a prompt has been saved through Settings, that CSV preference is active. Edit it in Settings or restore defaults after changing the file.

`CAPTCHA_PROVIDER=glm` uses the shared configured model. `none` only captures images. The optional `2captcha` integration uses `CAPTCHA_API_KEY`; Exa search uses `EXA_API_KEY` when selected. GLM requests and manual text/image tests use the shared OpenAI SDK connection by default with the configured API key. The browser does not need a cross-origin connection to the model server.

## Storage and measurements

All new operational records use CSV:

| File | Content |
|---|---|
| `input.csv`, `tasks.csv`, `results.csv`, `emails.csv`, `usage.csv` | Creators, queue, discovered contacts, outreach state and usage |
| `settings.csv`, `profiles.csv` | Runtime preferences, named profiles and session-check metadata |
| `runs.csv` | Run ID, profile, start/end, status, processed/failed counts and duration |
| `events.csv` | UTC timestamp, run/task/profile/creator/attempt, method, stage, severity and message |
| `timings.csv` | Method, step, operation and configured/operator wait measurements |
| `model_requests.csv` | Correlated image filename, target, model, endpoint, exact prompt/response, latency, error and status |
| `evidence.csv` | Per-creator discovery evidence; structured payloads are JSON strings inside CSV cells |

Original screenshots, grid crops and OCR text remain files under `data/captcha/youtube/`. Browser data stays under `profiles/`. Gmail OAuth credentials/tokens stay under `secrets/`; these are service credentials and are not stored as CSV.

Existing raw evidence JSON, session-check JSON and UI preferences are readable for backward compatibility. New discovery evidence, profile metadata and settings writes use CSV. No browser sessions, existing results or captures are deleted during consolidation.

Timings use a monotonic clock. Method/step totals include their nested operations and intentional delays, so overlapping categories must not be added together. Compare the same timing group and equivalent model/profile settings. CSV exports contain real observations, not simulated dashboard values. Manual model measurements are marked `manual_inference` and are separate from automated inference.

Model requests can block the worker until the configured timeout (up to MODEL_TIMEOUT_SEC, bounded by the CAPTCHA budget). Stop is checked when a response returns and throughout random click waits. Retries and service limits remain bounded. After a process restart, running tasks are requeued and unfinished run records are marked interrupted.

## Project

```text
main.py                 single application entry point
dashboard.py            local HTTP API and static UI
config.py               startup settings
core/                   runner, browser profiles, CSV storage, settings,
                        model service, capture processing, observability
discovery/              YouTube, search, LinkedIn and visual verification adapters
verification/           address checks and Gmail outreach
web/                    unified operator pages
prompts/                default image-analysis prompt
tests/                  regression and optional browser fixtures
docs/                   historical specifications/reference notes
```

The illustrated architecture page is a design reference. Hosted backend/device pairing and cloud synchronization are outside this local implementation.

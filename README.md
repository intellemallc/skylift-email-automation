# Local automation console

One application serves profile setup, creator discovery, model/capture review, operational logs, latency comparisons, and Gmail outreach. There is no application login. YouTube, LinkedIn, extensions and Gmail still use their own account connections.

## Start the console

In PowerShell, go to the project folder and start the console:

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

## Run discovery and prepare outreach

1. Select or create a profile in **Settings**, then use **Open setup browser** to connect its accounts. Choose and save the discovery methods you plan to use.
2. In **Discover**, import a CSV, XLSX, or XLS file. Include **Creator Name** and **YouTube Link** in the first row of each data sheet. The older `name` and `youtube_url` headers work too. Uploads can be up to 10 MB, and expanded XLSX workbooks can be up to 128 MB. The import shows row errors and skips channels already in the list.
3. Select individual creators or **Select all creators** across every page. Use **Assign profile** to set a profile for the selection or leave assignment automatic. Click **Run Discovery**. Open **Activity & logs** to follow execution and respond to browser prompts.
4. Check **Email Verification** in the creator list, then open **View Results** to see each address’s source, verification, and delivery status. Discovered addresses and confirmed suggestions appear in **Outreach** automatically after address checks. Select your recipients and review the message before sending.

If a provider request fails or YouTube verification cannot finish, discovery records the source and continues where possible. Use **Needs review** to find affected creators. In **View Results**, enter a manually found email or choose **Checked, no email** for that source. The creator becomes **Completed** once the remaining failed sources have been checked.

Each executing profile has its own browser directory and worker. Configure **Maximum simultaneous profiles** under **Settings → Runtime settings → Discovery limits and pacing**. The default is one. The scheduler applies the lower of the configured limit and the logical CPU count, and starts one profile at a time when available RAM is below the displayed reserve. Increase the configured limit after checking actual profile workloads, including extensions and provider limits.

To use Exa for contact discovery, select **Websites & search** and set the provider to **Exa Answer** in **Settings**. Add your key under **Runtime settings → Credentials**. With Websites & search as the only selected method, discovery runs without opening a browser. Exa searches for one public business email per creator. The app saves an address that appears in a cited source.

In **Settings → Email guessing**, enter a Groq API key, choose the maximum suggestions per creator (1–10, default 5), enable automatic suggestions, and save runtime settings. After the enabled sources finish, Discovery sends the creator name, channel link, and discovered email addresses to Groq. One discovered address is enough to make a request. **View Results → Email guesses** shows the suggestions and their outreach status.

To send automatically, connect Gmail, save a subject and message in **Outreach**, and enable **Send automatically after discovery** under **Settings → Gmail outreach**. After a Dashboard run finishes, eligible discovered addresses and new guesses from that run go to the Gmail queue. The normal domain checks, delivery suppression, daily cap, and pacing apply. **View Results** shows each address’s queued, skipped, or delivery status.

## Diagnostics and model setup

Open **Activity & timing** for run history, timing comparisons, events, and model requests. In **Settings**, use **Save & test connection** to list available models. To test a model response, open **Capture review** and choose **Test text** or **Test image + text**. The image test uses a saved capture and the configured prompt.

Model requests use the **OpenAI Python SDK** by default: `OpenAI(base_url=..., api_key=...)` and `client.chat.completions.create(...)`. Image requests contain the cropped image as a base64 data URL followed by the saved prompt, with `max_tokens=1024`. The configured timeout is respected and automatic retries are disabled. Capture review selects **Backend - OpenAI Python SDK** by default; Playwright HTTP, Python HTTP and browser requests are available under **Connection options**. For browser requests, paste the key in the password field for that request; the model server must allow the dashboard's origin through CORS. Failed inference is not automatically resent through another connection.

SDK requests stream by default (`MODEL_STREAM=true`). Capture review provides a streaming checkbox under Connection options. If the server does not support streaming, disable it for the manual test. The final reply is assembled from content chunks; interrupted output is recorded as a failed request and is never returned as a completed answer. Activity records when response headers and the first stream chunk arrive.

When a connection resets, you can run this diagnostic yourself without opening the automation browser or running inference:

```powershell
uv run main.py model-check
```

It prints the effective model URL, configured proxy hostnames, timeout and the result of GET /models. It does not print the API key or modify the proxy configuration. It can be run while the dashboard is open and does not write operational CSV records.

When a connection resets, use **Check connection (no generation)** on Capture review. This requests the model list without running inference. Expand **Connection diagnostics** to see the effective URL, model, timeout and proxy hostnames without credentials. On the GPU PC, open the ngrok inspector at `http://localhost:4040` and check whether the failed POST arrived and what the upstream model server returned. Streaming cannot repair a connection that fails before response headers or a server that crashes. The app reports the failure stage and keeps the underlying exception; it does not change proxy settings or retry inference automatically.

For a GPU-hosted endpoint, set the URL and exact model name under **Settings → Model connection**. Set the API key and timeout under **Runtime settings**. Capture review displays elapsed waiting time after you click **Send**.

In **Settings → Model connection → Hosted model**, use **Start model** or **Stop model**. The status refreshes while Settings is open. The console uses the saved HTTPS host and model API key for its `/v1/start-model`, `/v1/stop-model`, and `/v1/model-status` requests. Restart is available through the local `POST /api/model/hosted/restart` JSON endpoint.

Use **Settings → Runtime settings → Credentials → Save API keys** to save the model and Exa keys locally. A saved key field is cleared and displays **Key saved**. The hosted status check runs separately, so you can save credentials while the model host is unavailable.

## Pages

| Page | Purpose |
|---|---|
| `/` | CSV and Excel import, creator selection, profile assignment, discovery progress and results |
| `/settings` | Create/select browser profiles, setup/session commands, discovery methods, model URL/name/prompt and CSV downloads |
| `/observability` | Persistent runs, correlated events, stage/operation timing, run-to-run comparisons and model evidence |
| `/captures` | Text-only connection tests, saved image/OCR preview, exact image prompt and model responses |
| `/emails` | Verification, Gmail connection, explicit recipient selection, sending and bounce checks |

The separate capture server on port 8766 has been removed. Capture review is part of the same dashboard.

## Configuration

**Settings → Runtime settings** saves API credentials, limits, pacing, and operating preferences to the local `.env` file. Credentials are write-only in the console. Browser and startup settings take effect after restarting Creator Desk. Values supplied by the operating environment are read-only in the console. `.env.example` documents startup values for managed deployments.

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

For a replacement hosted pod, change the URL and save the model name advertised by the endpoint in **Settings**. The API key is optional for an unauthenticated endpoint.

The model URL, model name, prompt, discovery methods, and search provider use settings saved in `data/settings.csv`. Those settings take precedence over their startup defaults.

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

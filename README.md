# codex-free

Run the OpenAI Codex CLI and the Google Antigravity CLI against free-tier APIs
and local models.

Both agents speak a protocol almost no free or local backend implements. Codex
talks the Responses API (`model_providers.<id>.wire_api` accepts `responses`
only); Antigravity talks the Gemini API. Everything else speaks Chat
Completions. `codex-free` is a small local proxy that translates both, plus
launchers that point each agent at it.

```
codex CLI  ──/v1/responses──┐                    ┌──▶ free-tier API
                            ├─▶ codex-free  ─────┤
agy        ──/v1beta/…──────┘   127.0.0.1:8791    └──▶ local model
```

No runtime dependencies. Python 3.9 or newer, standard library only.

## What it is not

It does not convert a ChatGPT, Copilot or Claude subscription into an API.
There is no subscription login, no borrowed OAuth client, no client
impersonation, and no account rotation here: you bring your own key for a
provider that offers one, or you run a model locally. Keep it that way when you
hack on it.

## Install

```bash
git clone https://github.com/YOUR-USER/codex-free.git
cd codex-free
python3 -m pip install -e .        # or: pipx install .
npm install -g @openai/codex       # the real Codex CLI, if you don't have it
```

## Quick start

Local model:

```bash
ollama pull qwen3-coder:30b
ollama serve
codex-free run --provider ollama --model qwen3-coder:30b
```

A free tier:

```bash
export GROQ_API_KEY=gsk_...
codex-free run --provider groq --model llama-3.3-70b-versatile
```

`codex-free run` starts the proxy in the background, launches `codex` with the
right overrides, and shuts the proxy down when Codex exits. Anything after `--`
goes to Codex:

```bash
codex-free run --provider cerebras --model qwen-3-coder-480b -- exec "fix the failing test"
```

### Persistent config (Codex App, VS Code extension)

Those clients read `~/.codex/config.toml`, so write the block once:

```bash
codex-free init --provider groq --model llama-3.3-70b-versatile
codex-free serve --provider groq      # in another terminal
codex                                  # or the app / extension
```

`init` writes the `codex_free` provider block, a model catalog for the picker,
and the `model_provider` / `model` keys. It replaces any previous
`codex-free` block and those three top-level keys; everything else in your
config is left alone.

## Antigravity CLI

Google's `agy` can run against any Gemini-compatible endpoint: it reads
`GEMINI_API_KEY` and `GOOGLE_GEMINI_BASE_URL`, and a `modelProvider` of
`gemini` in its settings. `codex-free antigravity` starts the proxy, hands
Antigravity a session-only settings file declaring your model, and launches it:

```bash
codex-free antigravity --provider groq --model llama-3.3-70b-versatile
```

Arguments after `--` go to `agy`:

```bash
codex-free antigravity --provider ollama --model qwen3-coder:30b -- \
  -p "summarise this repo" --dangerously-skip-permissions
```

What it sets up, all session-scoped:

- `--settings <temp file>` with `modelProvider: "gemini"` and a
  `customModelsConfig` entry for your model. Your own
  `~/.gemini/antigravity-cli/settings.json` is never touched.
- `GOOGLE_GEMINI_BASE_URL=http://127.0.0.1:8791` (the proxy root, as Google's
  docs require: no `/v1` or `/v1beta` suffix).
- `GEMINI_API_KEY` set to a local placeholder; the real provider key stays
  inside the proxy and goes only to your upstream.

Antigravity then calls `POST /v1beta/models/<model>:streamGenerateContent`,
which the proxy translates to Chat Completions, including `functionCall` and
`functionResponse` parts so its `run_command`, `read_file` and other tools keep
working.

Notes:

- Tested with `agy` 1.5.32. `--settings` needs a recent build; run `agy update`.
- Custom endpoints are a CLI feature. Google's docs cover `GOOGLE_GEMINI_BASE_URL`
  for the CLI and SDK, not the desktop app, so this launcher targets the CLI.
- In print mode (`-p`) Antigravity needs `--dangerously-skip-permissions` or a
  permission mode, exactly as it does against Google's own endpoint. That flag
  is yours to choose; this tool never adds it for you.

## Providers

| id | kind | key | base URL |
| --- | --- | --- | --- |
| `ollama` | local | none | `http://localhost:11434/v1` |
| `lmstudio` | local | none | `http://localhost:1234/v1` |
| `llamacpp` | local | none | `http://localhost:8080/v1` |
| `groq` | free tier | `GROQ_API_KEY` | `https://api.groq.com/openai/v1` |
| `cerebras` | free tier | `CEREBRAS_API_KEY` | `https://api.cerebras.ai/v1` |
| `nvidia_nim` | free credits | `NVIDIA_NIM_API_KEY` | `https://integrate.api.nvidia.com/v1` |
| `openrouter` | free models | `OPENROUTER_API_KEY` | `https://openrouter.ai/api/v1` |
| `gemini` | free tier | `GEMINI_API_KEY` | `https://generativelanguage.googleapis.com/v1beta/openai` |
| `mistral` | free tier | `MISTRAL_API_KEY` | `https://api.mistral.ai/v1` |
| `custom` | anything | `--key-env` | `--upstream` |

`codex-free models` prints the list with example model ids. Free-tier limits
and available models change without notice, so check the provider's own page.

Any other OpenAI-compatible endpoint:

```bash
codex-free run --provider custom \
  --upstream http://localhost:8000/v1 \
  --model my-model
```

You can also route per model, so one proxy serves several backends:
`codex --model groq/llama-3.3-70b-versatile`.

## Commands

| command | what it does |
| --- | --- |
| `codex-free run` | start the proxy and launch Codex |
| `codex-free antigravity` | start the proxy and launch Antigravity CLI against it |
| `codex-free serve` | run the proxy alone (for the app, the extension, or curl) |
| `codex-free init` | write the provider block into `~/.codex/config.toml` |
| `codex-free models` | list providers and example models |
| `codex-free doctor` | check Codex, the key and the upstream endpoint |

Flags that matter: `--context-window` (what Codex is told the model can hold,
default 131072), `--reasoning-effort {low,medium,high}` (only sent when you set
it), `--keep-namespaces` (see below), `--verbose` (log each request to stderr).

## What the translation handles

- `instructions` and `developer` messages become system messages.
- `function` tools become chat function tools; arguments stream back as
  `response.function_call_arguments.delta`.
- `custom` (freeform) tools such as `apply_patch` become a function with one
  `input` string, and the reply is rebuilt as a `custom_tool_call`.
- Tool calls and results round trip by `call_id`, including parallel calls in
  one turn.
- Text and argument deltas stream as they arrive; the final
  `response.completed` carries the full output and usage.
- Image parts are forwarded as `image_url` content when the model takes them.

For Antigravity, the same proxy also accepts the Gemini API
(`/v1beta/models/<id>:generateContent` and `:streamGenerateContent`): system
instructions, `contents` turns, `functionDeclarations` tools, `functionCall`
and `functionResponse` parts, `inlineData` images and `generationConfig`
limits are all mapped onto the same Chat Completions request.

## What it drops, and why

| Dropped | Reason |
| --- | --- |
| `namespace` tools (`goals`, `multi_agent_v1`, `message_user`) | Chat Completions has no nested tools. `--keep-namespaces` flattens them to `ns__tool`; experimental, since Codex may not match the call back to its registry. |
| hosted `web_search` tool | Not expressible as a chat tool. |
| `reasoning` items, `include: reasoning.encrypted_content` | The proxy is stateless and cannot replay provider-signed reasoning. Codex resends full history each turn anyway. |
| `previous_response_id` | Same reason; the full `input` is used instead. |

## Notes and limits

- The model must support tool calling and a long enough context. Small local
  models often can't hold Codex's tool loop; 14B and up is a reasonable floor
  for `qwen2.5-coder` / `qwen3-coder` class models.
- Set `--context-window` to the model's real window. Codex budgets its prompt
  from that number, so an inflated value causes upstream 400s mid-task.
- Codex's own features that need OpenAI-hosted tools (web search, sub-agents)
  are unavailable through this proxy.
- Verified end to end against Codex CLI 0.178.0 with a stub chat backend: tool
  call, execution, result round trip and streamed answer.

If Codex prints `Reconnecting... 1/5` and then `stream disconnected`, the proxy
could not reach the upstream. Run `codex-free doctor --provider <id>` to see the
key and endpoint it is using; the same message appears for a wrong model id,
since most providers answer 404 for those.

## Security

- The proxy binds `127.0.0.1` only.
- Your key goes to the configured upstream and nowhere else. No telemetry, no
  analytics, no phone-home.
- `codex-free init` edits `~/.codex/config.toml`; read what it wrote before you
  commit it to a dotfiles repo.

## Development

```bash
python3 -m unittest discover -s tests -t .    # unit tests
python3 tests/e2e_codex.py                    # real Codex CLI against a stub backend
python3 tests/e2e_antigravity.py              # real Antigravity CLI against the same stub
```

Layout: `translate.py` (Responses request to chat request), `stream.py` (chat
chunks back to Responses events), `gemini.py` (Gemini API in and out, for
Antigravity), `server.py` (the HTTP proxy), `catalog.py` (Codex config and model
catalog), `providers.py` (the backend list), `cli.py`.

Independent project, not affiliated with OpenAI. Codex is OpenAI's.

MIT licensed.

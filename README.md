# codex-free

Run OpenAI's Codex CLI with your own local model or an OpenAI-compatible provider.
The loopback proxy translates the OpenAI Responses API into Chat Completions. It
shuts down when the CLI exits.

## Install

Install [Codex CLI](https://github.com/openai/codex) (`npm install -g @openai/codex@0.178.0`) and Python 3.9 or newer. This package has no runtime Python dependencies.

```bash
git clone https://github.com/zaid-wa-ai-172/Free-codex.git
cd Free-codex
pipx install .
```

Or run `python -m pip install .` in a virtual environment.

## Local dashboard

Already installed? From your clone, run `git pull` and `pipx install --force .`
(or rerun the pip install command in your virtual environment).

```bash
codex-free dashboard
```

This starts a browser-based setup dashboard at `http://127.0.0.1:8768/` on
**your computer**, separate from the CLI proxy. It opens the browser if available.
Choose a provider and model, then copy the generated launch command into your
terminal. Hosted provider keys go in your terminal environment, not in the
browser. The dashboard does not run the CLI, check keys, or send prompts.
It has no runtime dependencies and makes no external requests on its own.

Use `--no-open` to print the URL only, or `--port 0` to pick an available port.
Press Ctrl+C in the dashboard terminal to stop it. It is not a hosted website.

## Run

Start Ollama if it is not already running, then use a tool-capable model:

```bash
ollama pull qwen3-coder:30b
codex-free run --provider ollama --model qwen3-coder:30b
```

For a hosted provider, put your own key in its environment variable (see the
provider table) before running:

```bash
codex-free run --provider groq --model llama-3.3-70b-versatile
```

For any other Chat Completions endpoint:

```bash
codex-free run --provider custom --upstream http://localhost:8000/v1 --model my-model
```

Add `--key-env MY_API_KEY` when a custom endpoint requires a key. Model IDs in
these examples are examples, not an availability or price guarantee. Use
`codex-free models` for more examples, and confirm pricing and current models
with your provider before use.

Pass Codex arguments after `--`:

```bash
codex-free run --provider ollama --model qwen3-coder:30b -- exec "Summarize this repository"
```

Use `codex-free doctor --provider <id>` to check the installation, key variable,
and upstream. Set `--context-window` to the model's actual context size. `run`
uses a temporary model catalog and leaves persistent Codex config alone.

### Persistent Codex configuration

`init` changes `model_provider`, `model`, and `model_catalog_json` in
`$CODEX_HOME/config.toml` (normally `~/.codex/config.toml`) and installs the
`codex_free` provider block. Save a copy of your config first if you want to undo
it later. Start `serve` in another terminal and make `CODEX_FREE_KEY` available to
Codex; it is a local placeholder and must not be a real provider key.

```bash
codex-free init --provider ollama --model qwen3-coder:30b
# Set CODEX_FREE_KEY to the same private random value in both terminals.
# Generate a random value with: python -c 'import secrets; print(secrets.token_urlsafe(32))'
codex-free serve --provider ollama --model qwen3-coder:30b
# In the other terminal (with the same CODEX_FREE_KEY exported):
codex
```

The launcher targets the CLI. It translates `/v1/responses` text and tool calls,
including streamed calls and results, to Chat Completions. It does not provide
OpenAI-hosted tools, signed reasoning, or stored response IDs. The selected model
needs tool calling and enough context for the CLI's prompts.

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

## What this is not

Use your own API key or a local model. This is not a subscription bridge. It does
not reuse subscription credentials, impersonate any client, or bypass paid limits,
quotas or rate limits. Provider terms and pricing still apply. This is an
independent project, not affiliated with OpenAI. Licensed under MIT.

The proxy listens on loopback only and checks a local token before forwarding
requests. Cloud requests send prompts, context, and tool results
to the selected provider; read its data policies before sending sensitive code.
Provider keys are loaded from environment variables, not from launcher arguments.
The launcher sets a per-run token for the local client and removes known upstream
key variables, plus any specified `--key-env`, from the child process environment.

## Test

```bash
python -m unittest discover -s tests -t .
python -m pip install .
python tests/e2e_codex.py
```

The end-to-end test runs the installed launcher and Codex CLI 0.178.0 against a
local stub. It checks the model ID, shell tool call, tool result round trip,
and streamed answer. No live provider accounts or API keys are needed for CI.
The test does not establish compatibility with every real backend or model.

# codex-model-picker-policy

See which models Codex offers, compare them with your proxy's list, and switch
Codex between three model lists: live from the proxy, a saved copy of the proxy
list, or the built-in factory list.

Requires Python 3.11 or newer and a Codex CLI with `codex debug models`. No
Python packages are needed.

## Commands

| Command | What it does | Changes files? |
|---|---|---|
| `local` | Shows the models Codex loads now. This is the default. | No |
| `proxy` | Shows the models your proxy advertises. | No |
| `diff` | Shows Codex, the proxy, and the built-in models side by side. | No |
| `pin` | Saves the proxy's list with full prompts and makes Codex use it. | Yes |
| `factory` | Makes Codex use its built-in models. | Yes |
| `live` | Removes the saved list so Codex reads from the proxy again. | Yes |

Every view starts with a `Mode:` line that says where Codex's list comes from:

- **live**: Codex fetches the list from the provider's `model_catalog_url`.
- **pinned**: Codex uses the proxy list that `pin` saved.
- **factory**: Codex uses its built-in models, saved by `factory`.
- **pinned elsewhere**: `model_catalog_json` points to a file other than the one
  `pin` and `factory` write.
- **built-in**: Codex shows only its built-in models, because the provider has no
  `model_catalog_url` or `api_key_model_discovery` is off.

## Read the list live from the proxy

This is the recommended setup. Codex reads the proxy's list itself, so new models
appear without running this tool. Give the provider a `model_catalog_url`:

```toml
model_provider = "cliproxyapi"

[model_providers.cliproxyapi]
base_url = "https://proxy.example/v1"
model_catalog_url = "https://proxy.example/v1/models"
experimental_bearer_token = "..."
wire_api = "responses"
```

The `api_key_model_discovery` feature must stay on. It is on by default.

If `model_catalog_json` is set, Codex uses that file instead of the proxy. To go
back to live mode after `pin` or `factory`, run:

```sh
./codex-model-picker-policy live
```

## Fix short prompts with pin

Codex sends each model the base prompt from its list entry and has no fallback.
CLIProxyAPI sends full Codex prompts for GPT models. For Claude, GLM, DeepSeek,
Qwen, and other models, it sends a 68-character placeholder. In live mode those
models get only that one line. `local` and `diff` show them as `short (68 chars)`.

`pin` gives each of these models the installed Codex's own prompt for the same
tool setup, with "based on GPT-N" removed. Models that already have a full prompt
keep it.

```sh
./codex-model-picker-policy pin --dry-run
./codex-model-picker-policy pin
```

`pin` writes `$CODEX_HOME/model-catalog.json` and adds this line to `config.toml`:

```toml
model_catalog_json = "/home/you/.codex/model-catalog.json" # managed by codex-model-picker-policy
```

A pinned list does not update by itself. Run `pin` again after the proxy adds or
removes models, or after a Codex upgrade. If nothing changed, `pin` changes no
files.

To hide models, pass case-insensitive glob patterns. `pin` saves them and reuses
them the next time it runs:

```sh
./codex-model-picker-policy pin --exclude '*glm*' --exclude 'gemma-*'
./codex-model-picker-policy pin --clear-exclusions
```

`pin` always hides image, embedding, speech, moderation, realtime, and video models
and `codex-auto-review`. Models with image or audio input stay visible.

A model that the proxy lists without Codex metadata gets the entry for the same
ID from the installed Codex. Otherwise it gets safe defaults: text input, no
reasoning levels, and no context limit.

## Reset to factory

```sh
./codex-model-picker-policy factory --dry-run
./codex-model-picker-policy factory
```

`factory` pins the installed Codex's built-in models. Your provider, credentials,
and selected model stay as they are. Run `factory` again after a Codex upgrade to
get the new built-in models. Run `live` to undo it.

## What the switch commands change

`pin`, `factory`, and `live`:

1. Back up each file they change as `<name>.bak.<time>.<pid>`.
2. Edit only the `model_catalog_json` line in `config.toml`. `live` removes only a
   line that this tool wrote.
3. Move `models_cache.json` aside so Codex loads the list again.
4. Restart a running app-server daemon. The TUI's picker comes from that daemon,
   which keeps the list in memory. Pass `--no-daemon-restart` to skip this step.

Before `pin` or `factory` replaces anything, the installed Codex loads the new
list in a temporary home. If Codex rejects it, nothing changes.

## Profiles and overrides

If you start Codex with a profile or `-c` overrides, pass the same ones:

```sh
./codex-model-picker-policy local --profile work
./codex-model-picker-policy pin --profile work -c 'model_provider="myproxy"'
```

A profile is `$CODEX_HOME/<name>.config.toml`. With `--profile`, `pin` and
`factory` write `model-catalog-<name>.json` and edit only the profile file. A
`-c model_catalog_json=...` override would hide any switch, so the switch
commands refuse it.

## Credentials

The tool reads the connection from the selected provider in `config.toml`:
`base_url`, `model_catalog_url`, `env_key` or `experimental_bearer_token`,
`http_headers`, `env_http_headers`, and `query_params`. For the built-in `openai`
provider it reads `openai_base_url` and `OPENAI_API_KEY`. Certificates come from
`CODEX_CA_CERTIFICATE`, then `SSL_CERT_FILE`.

The tool never prints credentials or error response bodies, and it refuses
redirects. Saved lists contain no configuration values or credentials.

## Install

```sh
mkdir -p "$HOME/.local/bin"
install -m 755 ./codex-model-picker-policy "$HOME/.local/bin/codex-model-picker-policy"
```

## Tests

```sh
./tests/test.sh

# Also test against the installed Codex with a local fake proxy.
CODEX_POLICY_REAL_CODEX=1 python3 tests/test_real_codex.py
```

`tests/test.sh` needs `jq` for the fake Codex CLI in `tests/bin`. The tests use
temporary Codex homes and a local HTTP server. They never read your Codex
configuration or contact your proxy.

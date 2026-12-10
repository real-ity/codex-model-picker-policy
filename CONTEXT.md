# Codex model discovery

A model picker should reflect the models available from the provider selected in
Codex, including models that Codex does not already know about.

## Language

**App-server daemon**:
Codex's shared background server for interactive sessions. A TUI asks it for the
picker catalog, and the daemon keeps that catalog in memory, so catalog changes
are invisible until the daemon restarts.

**Selected connection**:
The provider, endpoint, and authentication selected by a Codex configuration and
any explicit profile or invocation overrides. It is not necessarily the connection
of an already-running session with different overrides.

**Provider inventory**:
The model IDs advertised by the selected connection. It determines which models
belong in that connection's catalog.

**Model metadata**:
Information describing a model's name, capabilities, and behavior. The presence
of an ID in the provider inventory alone does not establish these capabilities.

**Mode**:
Where Codex's model list comes from. **Live**: Codex fetches the provider's
`model_catalog_url` itself. **Pinned**: Codex uses the proxy list saved by `pin`.
**Factory**: Codex uses its built-in models, saved by `factory`. A
`model_catalog_json` setting always wins over live mode. Live is the default the
tool steers toward. Only `pin`, `factory`, and `live` change the mode.

**Picker catalog**:
The provider inventory enriched with model metadata and picker visibility.

**Generic model**:
A model whose full metadata is unavailable. Its catalog entry uses conservative
compatibility defaults rather than another model's claimed capabilities.

**Placeholder prompt**:
A base prompt too short to be Codex instructions (under 2,000 characters), such as
a proxy's one-line stub for non-OpenAI models. Codex has no fallback prompt, so the
pinned catalog replaces it with the installed Codex's bundled prompt for the same tool
setup, with the GPT identity removed. Capabilities still come from the provider.

**Picker exclusion**:
A rule that hides a model from selection without removing it from the provider
inventory. General suitability rules and personal preferences are distinct.

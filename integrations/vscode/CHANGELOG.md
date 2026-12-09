# Changelog

The extension is versioned together with the `treering` package.

## Unreleased

- Replace the Summary view with **Files**: per session, the files the agent read and edited, most read first, counted across all requests (`read 7× in 5 requests · edited 2×`). Only file reads count, not Grep or Glob. Click a file to open it. `treering ui` tab 2 is now Files too; `treering summary` is unchanged.

## 0.0.25

- Rename marketplace listing to "TreeRing: AI Agent Cost Monitor" so it shows up in searches for agent monitoring and cost tracking.

## 0.0.24

- Record and display reasoning effort per request (`effort` / `reasoning_effort` / `variant`) in Insights sidebar next to the phase bar, in hover tooltips, and in `treering insights` CLI output.

## 0.0.23

- Insights: show the model used on every request (aligned next to the phase breakdown bar in the sidebar, in the hover tooltip, and in `treering insights` CLI output), not only on model-switch requests.

## 0.0.22

- Fix sidebar Insights showing "No sessions yet." when `treering insights --json` output exceeds Node.js's 1 MB `execFile` buffer limit (raised to 32 MB).

## 0.0.21

- Claude Code: unwrap `<wake>`, `<relay>`, and `<task-notification>` prompt envelopes, preserve non-ASCII tool summaries (no `\uXXXX` escapes), and read exact model and cost from Claude Code transcripts.

## 0.0.20

- Shorter marketplace name: "TreeRing: What Did Your Agent Do?".

## 0.0.19

- Marketplace listing: the name now reads "TreeRing: Reverse-Engineer Your AI Coding Agent", with a clearer description, the AI category and more search keywords, so the extension shows up when people search for what it does.

## 0.0.18

- The marketplace page now says plainly that sealing is off until you run `treering seal` yourself, in your own terminal and never through the agent, and how to check it (`treering verify`, the `sealed` chip).

## 0.0.17

- Windows support: proper Windows hook command quoting, `.exe` hook detection for reinstall/removal, `msvcrt` non-blocking file locking for parallel hooks, `file://` OSC 8 links on Windows paths, and bundled demo manifest.

## 0.0.16

- Grok Build cost is now priced from the real tokens its `stop` hook reports (main agent), with the context-based estimate kept as a fallback. Re-run `treering init` so the `stop` hook gets registered.

## 0.0.15

- Re-release after restoring `uv.lock` so PyPI and marketplace versions stay in sync.

## 0.0.14

- Richer marketplace short description and README (aligned with the dev.to write-up).

## 0.0.13

- Republish to Open VSX with the marketplace icon in the VSIX.

## 0.0.12

- Updated marketplace README and description.

## 0.0.11

- First release prepared for the Visual Studio Marketplace and Open VSX: icon, listing page.
- `treering sidebar` installs the extension into VS Code and Grok Build without a marketplace.

## 0.0.10

- Cost split by model for sessions, requests and subagents; a marker where the model changed.
- Subagent branches for Grok Build and opencode.
- Insights view: phase bars and friction tags per request.

## 0.0.9

- Waste badges on the calls that caused them; newest first; foldable sessions.

## 0.0.8

- Cost chips on requests and sessions.

## 0.0.5

- First sidebar: Graph, Summary, Flagged and Live views with a seal indicator.

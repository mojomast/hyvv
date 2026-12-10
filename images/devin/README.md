# `devin` bee image

`cua-bee:node24-oc1.18.32` plus the Devin CLI 3000.17.16 (static Linux x86_64 build), pinned by the
sha256 in Cognition's official manifest. It is used only by `kind: "devin"` attempts, through launcher
config `devin_image`. Ordinary OpenCode bees keep `image`.

Build on the worker PC:

    docker build -t cua-bee-devin:node24-oc1.18.32-dv3000.17.16 images/devin

## Credential

There is no credential in the image. Launcher config `devin_credentials_file` names the
`credentials.toml` that `devin auth login` writes (owner-only permissions). For each attempt the
launcher uploads it into the sandbox, runs one `devin --print` turn with it, and deletes it when the
run ends; the sandbox itself is deleted afterwards. It is never logged or returned.

A Devin personal access token (`cog_...`) does **not** sign the CLI in: `devin auth login
--force-manual-token-flow` only accepts the one-time code from the browser sign-in page, and the CLI
reads no API-key environment variable (tested with 3000.17.16). Only `devin auth login` is documented.
Cognition's docs say the resulting credentials file can be copied between your own machines; whether
several bees may use one seat at once is not documented and should be confirmed with Cognition.

## Models

`devin_models` (optional) narrows the allow-list. The default is the ids that `devin models` lists as
Free (Pro, Max and Teams plans): `swe-2-1` (default) and `swe-2-1-low|medium|high|xhigh|max`,
`swe-2-medium|high|max`, `swe-2-flash-medium|high|max`. The `-lightning` (Ultrafast) variants are paid and
are refused even if listed in `devin_models`. `--cloud` is never passed.

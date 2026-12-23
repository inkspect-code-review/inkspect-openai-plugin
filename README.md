# Inkspect for ChatGPT and Codex

Read saved Inkspect Cloud reviews from one authorized workspace. Connect through the host's OAuth flow, sign in to Inkspect and choose a workspace you own or administer. No local CLI is required.

Try asking “What are the most serious findings from my latest completed local review?” or “Summarize the last two pull request reviews for owner/repo.”

## Data and access

The hosted MCP service at https://app.inkspect.si/mcp accepts repository names, review IDs, source selectors and page numbers. It returns repository names and saved review data, which can include sensitive paths, code quoted in findings, and suggestions. The integration cannot upload a working tree, spend review credits or write to GitHub.

The connection is limited to one workspace. Reconnect to select a different one. If a report is missing, check the connected workspace and the original repository for pull request reviews.

[Privacy](https://inkspect.ai/privacy) · [Terms](https://inkspect.ai/terms) · [Support](https://inkspect.ai/support)

## Development

This is a pre-release package. On macOS or Linux, run `python3 -B -m unittest discover -s tests` to test the packager and `python3 scripts/package.py` to create a verified ZIP in `dist/`. The packager requires a real output directory and rejects symlinks. A live deployment, portal domain verification, a synthetic reviewer workspace and a demo recording are required before submission.

Build in a trusted checkout on a local filesystem. The build account must own the checkout root, each packaged source file, its parent directories inside the checkout and `dist/`. These paths must not allow group or other writes. On macOS the packager also rejects extended ACLs on them. New output directories use mode `0700`. Keep the checkout's parent and processes running under the build account trusted throughout packaging.

## License

The plugin, documentation and included icon are available under the [MIT License](LICENSE).

# Security policy

June runs on your own machines and can read your mail and messages and act for you, so a security bug matters. Thank you for reporting one.

## Report a problem privately

Use GitHub's private vulnerability reporting: open the **Security** tab of this repository and choose **Report a vulnerability**. Please don't open a public issue or pull request for a security problem, and don't post details anywhere else until it is fixed.

Include what you found, the steps to reproduce it, what version or commit you tested, and what an attacker could do with it. Don't send real personal data, passwords or keys. Use invented sample data.

You will get an answer as soon as we can give one. June is run by a small team, so please allow a few days.

## What is in scope

- The server in `server/`: the API, device pairing and tokens, approvals, the Sentinel and the audit log, the sandbox, redaction, the updater and the deploy scripts.
- The iPhone app in `ios/`: how it stores keys and tokens, pairing, and approvals.
- The contract in `docs/api.md`, where it lets something through that it shouldn't.
- Secrets or personal data in the repository, its history, its CI logs or its pull requests.
- Dependencies with a known vulnerability that June actually reaches.

## What is out of scope

- Problems that need an attacker who already has full control of the owner's machines or accounts.
- Findings in a language model's answers alone (for example "the model said something wrong") with no way to make June take an action it shouldn't.
- Denial of service by flooding someone's own home server.
- Reports that only say a dependency is out of date, with no vulnerability.
- Third-party services June connects to. Report those to their owners.

## The threat model

[docs/security.md](docs/security.md) lists the threats June is built against (prompt injection, a stolen phone or token, the public tunnel, malicious skills or MCP servers, malware on the Mac, secrets in logs, supply chain, runaway spending) and which protections are built and which are not yet. A gap listed there as "not yet wired in" is known. A new way around a protection that is listed as built is what we most want to hear about.

## Supported versions

Fixes go into the next release. A release is a signed tag `vX.Y.Z` (see [docs/releases.md](docs/releases.md)); run the newest one, which is what the home server's updater installs.

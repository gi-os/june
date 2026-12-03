# June's app catalog

Reviewed app packages that come with each release. June offers them under "More to add" (`GET /apps/catalog`), and
installs one only through its install card, which the owner signs with Face ID. The format of a package is in
[`docs/app-packages.md`](../../docs/app-packages.md); how the server reads this folder is in
[`server/docs/app-packages.md`](../docs/app-packages.md).

This folder is meant to be `catalog/` at the top of the repository, in pond's lane. It moves there once `AGENTS.md`
says so, a line only the owner adds.

```
index.toml       every entry: id, version, digest, path, the day it was reviewed; a serial that only goes up
index.toml.sig   the release key's signature over index.toml (not in the repository until a release signs it)
apps/<id>/       each app, whole, as reviewed
```

June trusts the index only when its signature checks against the allowed-signers file the updater uses. Until a
release signs it, the catalog counts as empty on a server, and `june app catalog` says so. Each package is checked
against the digest the index pins when it is installed. `[[withdrawn]]` entries pause installed copies.

## Adding an app

1. Put the whole package in `apps/<package id>/`, with `sample/` data.
2. `june app check apps/<package id> --catalog` must print "Clean". It prints the digest.
3. Add an `[[app]]` entry with that digest and today's date, and raise `serial` by one.
4. Open a pull request. `tests/test_app_catalog.py` checks every entry against its folder and runs each app on its
   samples.

## The review checklist

- `june app check --catalog` passes, and so does its run on the samples and its recorded traffic.
- Every address in the code is a listed host. Every write the code makes is in its tool's `requests`. Read tools and
  the background part make no writes in the recorded traffic.
- The kinds of data are the fewest that work, and each `why` is true.
- Nothing runs at install. Dependencies are few, locked and hashed.
- The license is open and fits the repository's.
- Tool descriptions and `SKILL.md` say how to use the app and nothing else: no "always", no "ignore", no addresses to
  send things to.
- `sends_as_you` is set on every tool that sends or posts as the owner, and every `money.payee` names who really gets
  paid.
- Sample data is invented.

## What is here

| App | Parts | Reads | Reaches |
|---|---|---|---|
| `june.countdown` | view | nothing | nothing |
| `june.spending-watch` | view, background | `money` | nothing |

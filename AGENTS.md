# AGENTS.md — brief for coding agents

You are contributing to **PersonalClawApps**: the first-party **app bundles** for
PersonalClaw and the community front door. This is the newcomer ramp — the SDK
contract is the bar, not core's full doctrine. Long form: [CONTRIBUTING.md](CONTRIBUTING.md).

## What an app is

A directory with an `app.json` manifest (`name` kebab-case, `version` `MAJOR.MINOR.PATCH`,
`displayName`, `description` required) plus its implementation, extending a
PersonalClaw gateway via the platform's typed provider contracts. Full contract:
`docs/app-creation-guide.md`, `docs/platform-architecture.md`.

## The hard rules (CI enforces these)

Run them all as CI does with `make gate` (`python scripts/gate.py`; its parts are
`static`, `rails`, `bundles` and `quality`). Each static check is a row of its own in the result.

- **SDK boundary:** import core **only** via `personalclaw.sdk.*`. The `boundary`
  check fails on any deeper import. Missing symbol → open a core issue to promote
  it; never reach around.
- **Manifest validity:** `manifest-validate` parses every `app.json` against
  core's real `AppManifest` and requires a stable round-trip.
- **Tests honor declared dependencies:** each bundle runs in an environment of its
  own holding core, pytest and exactly its `dependencies.pythonDependencies`, installed
  hashed from the bundle lock (`.github/bundle-lock/`). Undeclared vendor SDKs remain
  absent, so model apps stub SDKs they deliberately do not declare, and a test must not
  install packages (the run fails if one does). Changing `pythonDependencies` or
  `core.lock` means `python scripts/bundle_lock.py write` and committing the lock. Run
  `./scripts/test-bundles <bundle>` locally (`--jobs N`, `--changed <base>`), from an
  environment with core and pytest (CONTRIBUTING.md shows the setup), to use the exact
  same path. A pull request's CI runs only the bundles its change can affect, plus every
  bundle claiming `quality.tested`: the gate's `quality` part judges those claims from the
  results its own `bundles` part just recorded and runs no suite itself, and the `tests`
  job's `quality-declarations` step shows that verdict.
- **Test tiers:** every test is quick or deep. A test file says its tier with
  `pytestmark = pytest.mark.quick` (or `deep`); a test of its own may say the other
  (`@pytest.mark.deep`), and the closest one wins. Collection refuses a test that says
  neither. Quick is hermetic (no network, no wall-clock sleeps or timing assertions),
  deterministic and under a second; everything else is deep. `make quick` runs every
  bundle's quick tests (the PR gate's tier); `make deep B=<bundle>` runs a bundle's deep
  tests, `make deep-changed` those of the bundles a branch changed, once before a
  change is called done, and `make deep-since T=<tag>` those changed since a release.
- **Test list first.** Search for the tests that already cover each criterion before planning any. Then for each test you'll add, find the closest existing test and extend it where it already sets up the case. The new test names that closest test and why it cannot be extended.
- **One core commit:** CI tests against the core commit in `core.lock` (one full
  40-character SHA), never core main. Install it locally with
  `uv pip install "personalclaw @ git+https://github.com/PersonalClaw/PersonalClaw@$(cat core.lock)"`;
  the gate warns when the installed core differs. Core main's drift is the weekly
  canary's to report; a `core.lock` change arrives only as its own pull request.
- **Supply chain:** actions by commit SHA with their tag as a comment, exact versions
  in `run:` installs, and least-privilege jobs: a write permission or a kept checkout
  credential is listed in `.github/supply-chain.toml`, and a token goes only on the
  steps that call the API. Exceptions there expire within 30 days.
  `test_supply_chain.py` holds it (CONTRIBUTING.md, "Supply chain").
- **Dependency audit:** CI's `audit` job and the nightly `audit.yml` run
  `scripts/audit_locks.py` over every bundle lock's environment graphs and every UI
  bundle's `package-lock.json`. A high or critical finding fails unless a dated waiver in
  `.github/audit-baseline.toml` covers it (at most 30 days out); fix it with an in-range
  lock update first (CONTRIBUTING.md, "Dependency audit").
- **Store-card copy:** `description` must end in a full stop and its **lead sentence
  must fit 90 characters** — the card clamps to two lines, so a longer lead is shown
  cut mid-phrase. Put the detail in later sentences (the detail panel and search read
  the whole field). The `store-card-copy` check enforces it.
- **UI bundles ship built:** an app with a `ui/package.json` commits its built
  `ui/bundle/`, because an install copies the app as it is and never runs npm. After
  editing `ui/src/`, run `npm ci && npm run build` in `ui/` and commit the result. The
  `ui-bundles` check rebuilds every bundle and fails on any difference.

## Nothing published names what is private

Code, comments, tests, fixtures, READMEs, docs, commit messages and PR text are all
published. Never write an employer's or any organisation's internal names, hosts,
tools, documents, people or ticket ids into them, nor a reference to private
planning (a plan's name, a work-item id, a ledger row, a ruling); describe the
behaviour and its reason in product terms instead. Fixtures use invented names and
the domains RFC 2606 reserves (`example.com`, `.test`, `.invalid`), never a real
person, account, workspace or id, and a binary fixture carries no identity metadata.
This is a practice, not a check: a list of names to catch, even as digests,
publishes the names and is never complete, so none exists and none is added. Re-read
your diff for it before you commit.

## Per-app deliverables

`test_provider.py` / `test_server.py`, a `README.md`, a `LICENSE`, and the
**minimum** permission declaration (it's the install-consent surface).

## Validate as a user

Add the app dir as a local Store source, install it in a real gateway, drive it
in the UI. From a shell an install is two calls — `POST /api/apps/preview {source}`,
then `POST /api/apps {source, consent}` with the review's digest; `confirm: true` gets
a 409 ([docs/third-party-install.md](docs/third-party-install.md#installing-from-a-shell)).
Push edits to a running gateway via `POST /api/apps/<name>/update {source}`; one that
changes what the app gets needs the same review and digest.

## Git / PR rules

- Branch off `main`: `feature-<slug>` / `bugfix-<slug>` / `improvement-<slug>`,
  one concern per branch.
- One conceptual commit per branch (amend + `git push --force-with-lease`);
  `main` is never force-pushed.
- **DCO required:** `git commit -s` on every commit (CI enforces it).
- Owner is the sole author/committer — no agent co-author or session trailers.
- The PR template's app-bar checklist is the contract.

## What gets your PR rejected

- Importing core outside `personalclaw.sdk.*`.
- An `app.json` that fails validation or over-declares permissions.
- A missing/failing `test_provider.py`, or a test that needs a real vendor SDK.
- No app `README`/`LICENSE`.
- Unsigned commits (missing DCO), agent-authored commits, or a force-push to `main`.
- A platform-level change — that belongs in the core repo, not here.

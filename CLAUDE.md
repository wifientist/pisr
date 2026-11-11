# Project: PRISM — Property Rollout & Installation Status Monitor

Poll one RUCKUS ONE venue, shape it, check it, render it. One purpose, done
properly.

**Renamed from PISR in 2026-11.** The GitHub repository and the local checkout
directory keep the old name (`wifientist/pisr`, `~/code/pisr`) by the owner's
decision; nothing else should. The compatibility layer that carried the
production box across (a `PISR_` env fallback, shim scripts, old-container
removal) has been removed — a `PISR_<X>` setting is now simply unread.

It began as an extraction from rtools2 and has since diverged into its own
thing — see "Lineage" below before assuming any file is meant to match an
upstream copy. It is not.

## Development Environment

- Everything runs in Docker. Do not run Python or Node directly on the host.
- Production: `docker compose up --build` → <http://localhost:8090>
- Dev (hot reload): `docker compose -f docker-compose.dev.yml up` → frontend
  <http://localhost:4173>, API <http://127.0.0.1:4174>
- Run backend commands with `docker compose run --rm prism <cmd>` (prod compose)
  or `docker compose -f docker-compose.dev.yml exec backend <cmd>` (dev).
- Production redeploys itself by polling this repo — a systemd user timer on
  the box, not a webhook. See `deploy/README.md`. Nothing listens inbound for
  it, deliberately: the box reaches GitHub, GitHub never reaches the box, which
  is the same property the tunnel is there for. A deploy endpoint inside PRISM
  would need the podman socket, and that makes the container host-root.

## Architecture

- **Backend**: Python FastAPI (`api/`), serves the API *and* the built SPA
- **Frontend**: React 19 + TypeScript + Vite + Tailwind 3 (`src/`)
- **No database, no Redis, no scheduler.** Config is `.env`, read once at
  import by `api/config.py`. Any setting can arrive as `<NAME>_FILE` pointing
  at a file instead, which is how a secret gets in without going through the
  container environment.
- **Auth has three modes, all in `api/auth.py`**, gating everything under
  `/api` plus `/docs`. `passphrase` (default) is one shared secret for a signed
  HttpOnly cookie. `proxy` trusts an identity header from an authenticating
  reverse proxy (oauth2-proxy, or Cloudflare Access with a verified assertion)
  and switches the passphrase off. `accounts` keeps per-person logins in a JSON
  file — see `api/accounts.py`. No session store and no OIDC implemented here.
- **`accounts` mode exists because Cloudflare Access stopped being usable.**
  Its one-time-PIN mail is silently discarded by two of three customer domains,
  and every mail-based scheme inherits that — a new sending domain is a *worse*
  corporate-filter signal than cloudflare.com, not a better one. So an admin
  creates an account and hands over a single-use enrolment link OUT OF BAND.
  Nothing is emailed, deliberately and permanently: if a future change makes
  sign-in depend on mail arriving, it has reintroduced the exact fault this
  replaced.
- **ONE ROLE PER PERSON, and the role is the only thing assigned.** A person
  holds exactly one role; the role names its CAPABILITIES (what tools exist
  for them) and its VISIBLE ELEMENTS (what a report contains for them). There
  are no tags and no second bundle — see "RBAC: one concept, and why" below for
  what was collapsed and why. `admin` and `user` ship compiled into
  `roles._BUILTINS`; everything else is data an admin builds. In proxy mode the
  role comes from the verified identity against `PRISM_ADMIN_EMAILS` or the
  policy's per-person map; in accounts mode it is stored per account; in
  passphrase mode it comes from which of two passphrases signed the cookie.
- **A CAPABILITY IS A LENS, NEVER A KEY.** It decides which VIEW exists, and
  changes nothing about which venues are in it:

      what a caller sees = redact(poll(scope(role) ∩ requested), hidden_for(role))

  So somebody holding `msp.rollup` gets the estate roll-up of the ECs their
  scope already allowed, with the checks their role already hid still hidden,
  and the DENOMINATOR narrowed too — "48 of 58" handed to someone who may
  reach fourteen venues discloses an estate they were not told about, and
  discloses it as a number, which no amount of hiding names would catch.
  Nothing is implied by holding `admin.portal`: an administrator without
  `msp.rollup` does not get the views. `PRISM_MSP_EMAILS` and `PRISM_MSP_ROLES`
  are GONE and inert if still set; `.env.example` says so at length, because an
  upgraded deployment will still have them.
- **External API**: RuckusONE only. R1 has a 15-SSID-per-AP-Group limit, which
  `checks.py` asserts on.

## Constraints that are not negotiable

- **Read-only.** Every R1 call is a `GET` or a `POST` to a `*/query` path. Do not
  add a call that creates, updates, deletes, activates, reboots or syncs
  anything. This is a documented guarantee of the tool, stated in the module
  docstrings and the README.
- **Human-triggered.** No scheduler, no background tasks, no recurring polls. If
  something needs to happen repeatedly, a person clicks the button.
- **PRISM stores no report.** No snapshot files, no cache, no database, no
  report that outlives the response carrying it. It writes exactly FOUR files,
  all on the `prism-config` volume. Three are configuration and hold nothing
  read off the customer's network; the fourth — the batch record — is the one
  deliberate exception, and holds counts only:

  - the role policy at `PRISM_VISIBILITY_FILE` (`/data/visibility.json`) — a
    list of section ids and venue ids, no venue data, no device, no credential.
    See `api/visibility.py`.
  - local accounts at `PRISM_ACCOUNTS_FILE` (`/data/accounts.json`), in
    `accounts` mode only — usernames, roles and scrypt hashes for the OPERATORS
    of the tool. See `api/accounts.py`.
  - the org config baseline at `PRISM_ORG_BASELINE_FILE`
    (`/data/org-baseline.json`) — recommended values keyed by R1 path, edited by
    an admin. No venue data: it is the customer's *agreed configuration*, not a
    reading from their network. Its `networkGroups` may carry an SSID-name glob
    or an explicit network id in a match rule — a tenant *reference*, the same
    class as the venue ids in the visibility policy, not a reading; still no
    device, credential or config value read off the network. See `api/baselines.py`.

  - the batch record at `PRISM_BATCH_FILE` (`/data/batch-runs.json`) — per
    venue, when an admin's batch last checked it, whether that came back
    ok/partial/failed, the punch-list COUNTS (by severity and by trade), and
    WHICH checks fired: `{severity: {checkId: deviceCount}}`, ids from
    `sections.ALL_CHECK_IDS` and nothing else, so the only strings written are
    ones this repo ships. Plus run history ("48/58"). Never a finding's text,
    its evidence, a device name, a config value or an R1 error body — "APs
    online · 3" is a catalogue label and an integer, "3 APs offline in Unit 4B"
    is the report and is not kept. `services/prism/rollup.summarise` is the
    allowlist of what crosses into it, and
    `test_batch.py::test_summary_holds_only_counts` enforces it, KEYS INCLUDED.
    See `api/batch_runs.py`.

  Guard the distinction rather than the file count. All three are configuration
  with a portal in front of them; a customer's *report* is the thing that must
  not be persisted, and if something later wants to keep one there it is a
  different feature that has to make its own case.

## Batch runs

The "Batch" chip, `src/pages/AdminBatch.tsx`. Check every venue of one tenant,
keep the counts, roll them up MSP → tenant (MSP-EC) → venue.

- **SPLIT BY PRIVILEGE, into THREE routers in one file**, because reading a
  roll-up, polling a live customer network, and doing either across every
  tenant at once are three different acts:

  - `batch_router.router` — `/api/batch/runs*`, the WRITES, behind
    `batch.run`. "Polls every venue of a live customer network" is a
    capability worth naming rather than a side effect of being an admin.
  - `batch_router.read_router` — `/api/batch/{state,rollup.pdf}`, behind
    `tenant.rollup`. One named customer's record.
  - `batch_router.estate_router` — `/api/batch/estate/*`, behind `msp.rollup`.
    Every tenant at once. `POST /batch/sweeps` additionally needs `msp.batch`.

  **None of them is under `/api/admin`, and the move is the point rather than
  tidiness** — `test_access.py::test_the_admin_namespace_is_all_admin` pins
  that namespace to `require_admin` in both directions, and a path that says
  "admin" for a route an ordinary user may hold is a lie the next reader has to
  discover.
- **The read routes NARROW THE RECORD, via `rollup.restrict`, and that is the
  thing to get right here.** The record is written by an admin, whose scope is
  unrestricted, so it holds every venue of every tenant ever batched; the read
  routes were admin-only when written and so never had to narrow anything.
  `restrict` is applied to the SNAPSHOT before any roll-up reads it, so every
  figure downstream — `venueCount`, `checked`, `clean`, the totals, the
  per-tenant rows, `attach_detail`'s three lists — is narrowed by construction.
  Filter any of them individually instead and the next figure somebody adds is
  the one that escapes. It also strips hidden check ids (listing them by
  catalogue label to someone whose policy hides them is the way around
  `redact._filter_findings`) but LEAVES THE COUNTS ALONE: section visibility is
  de-cluttering, and reporting a venue as cleaner than it is to the people sent
  to fix it would be worse than a shorter list. Run history is DROPPED rather
  than narrowed for a scoped caller — three chances to get a denominator wrong,
  for a list they cannot act on.

- **The browser is the loop.** It starts a run (`POST /runs` with the
  tenant's WHOLE venue list — the denominator of "48 of 58" — and the ids to
  run), then calls `POST /runs/{id}/venues/{venueId}` a few at a time, then
  `/finish`. One venue per request is what keeps every request inside
  Cloudflare's 100-second origin timeout, and it is what keeps this
  human-triggered: closing the tab stops the batch. Do not move the loop
  server-side into a background task — that is the scheduler the constraints
  rule out, by another name.
- **Check ids are written through a fixed vocabulary.** `summarise` drops any
  id not in `sections.ALL_CHECK_IDS`, and `sections.check_label` is the one
  place a label for one exists (the portal renders the same prose). Note
  `sections._CHECK_LABELS`: an id is named for the condition TESTED, a label is
  read where the check FAILED, so "aps-online" is labelled "APs offline" rather
  than de-kebabed. Fix a misleading label there; do NOT rename the id, which is
  in stored policies and in the batch record and would need a migration. A check
  renamed in `checks.py` but not in `sections.py` is caught by
  `test_sections.py::test_checks_exist`, not by silently landing on disk.
- **The server builds the report itself** and records `summarise(report)`. It
  never accepts counts from the browser, so the record is PRISM's reading of R1.
  The report passes through `redact(report, ())` (admin, nothing hidden) so the
  credential scrub still runs, and is then dropped.
- **Only `ok` moves `lastComplete`.** `partial` (any read in `meta.errors`
  failed) and `failed` (build_report raised) update `lastAttempt` only, so the
  venue stays not-fresh and the "Select not fresh" button picks it up. That is
  the whole resume story — there is no retry queue.
- **A failure records the exception CLASS, not its text** — a requests error
  quotes the URL, and this file is on disk.
- **Run status is derived, not stored**: complete / incomplete / running /
  interrupted (no update for `STALE_SECONDS`). Nothing finishes an abandoned run.
- **The record FAILS OPEN but is never overwritten while broken.** Unreadable →
  every venue reads never-checked (errs toward re-running), and runs are refused
  until it is repaired, so a recoverable history is not replaced by an empty one.
- **The roll-up PDF renders from the record and does NOT re-poll**, unlike the
  venue PDF. Every row prints the date it is as-of. `detail=critical,warning`
  (the dialog's "List checks" tick boxes) lists each venue's failed checks by
  catalogue label; an unknown word in it is ignored rather than refused, since
  this decides how much a document says and a typo should not 500 a download.
  The detail is a SECTION BELOW the summary table, one heading row per venue —
  never rows inside the table, which exists to be scanned for which venues need
  attention. `rollup.attach_detail` shapes it (the router adds only the link,
  because only it knows the origin), so the template loops and decides nothing.
- **EVERY CHECKED VENUE IS NAMED, clean ones included.** `attach_detail`
  produces three lists — `detailVenues` (has findings), `cleanVenues` (none at
  the chosen severities) and `unrecordedVenues` (checked before ids were kept,
  `rollup.has_checks`) — and the PDF renders all three. A document that lists
  only problems cannot show an estate arriving at "all clear", and leaves a
  reader inferring a venue is fine from its absence, which is indistinguishable
  from its having been missed. Do not "tidy" the clean list into a count.
- **`clean` is fixed at critical+warning and does not follow `detail=`.** It is
  the progress number (PDF tile, dialog, MSP table), and it is also served to
  the batch dialog, which has no severity selection — so it has to mean one
  thing everywhere. The PDF's "Clean sites" LIST follows the selection and says
  so in its heading; the tile does not. They agree at the default selection and
  are each labelled with what they count.
- **Device tallies in the roll-up are up/down, and DOWN IS EVERYTHING NOT UP.**
  `rollup.device_counts` computes `total - online`, not `offline`: `shape._state`
  folds never-contacted and mid-provision devices into `other`, so a venue can
  have zero offline APs and still not be up — which is exactly why
  `check_aps_online` refuses to pass it. A roll-up that read `offline` alone
  would be more optimistic than the check it summarises. An older record with
  no device states shows the fleet size alone rather than a fabricated split. Its links are deep links
  (`/?ec=&ecName=&venue=`, read by `PRISM.tsx` on load) built from an `origin`
  the BROWSER passes — the server does not know its own address (see the
  enrolment-link trap) — and `_origin` accepts scheme://host[:port] only.
- **Single uvicorn worker assumed.** The store's lock is in-process. More
  workers would need `AccountStore`'s mtime re-read.

## RBAC: one concept, and why

`api/roles.py`, `api/grants.py`, the **Roles** chip (`src/pages/AdminRoles.tsx`).

An earlier design had THREE ways to hold a capability — a binary admin/user
role, per-account tags, and a bundle called a "profile" — and the arbitrary
split between them was what everybody tripped over ("I have the MSP tag, so why
can I not run a batch?"). There is now exactly one answer to "how did they get
that": **the role they were assigned**.

- **CAPABILITY** — fixed, ships with the release. Eleven, ordered by the level
  each operates at: `msp.batch`, `msp.rollup`, `msp.fleet` (across every
  tenant); `tenant.rollup`, `batch.run` (one tenant); `venue.report`,
  `config.detail`, `identity.trace` (one venue); `admin.portal`,
  `admin.accounts`, `admin.roles` (administering PRISM itself). A route names
  one in code, so a capability an admin could invent would be enforced by
  nothing. `grants.ALL_GRANTS` is the list and `test_access.py` holds every
  route to naming one from it.
- **ROLE** — data an admin builds: a label, a set of capabilities, a set of
  hidden elements. `admin` and `user` ship; `install_user` and `tenant_leader`
  are things somebody makes. Adding a capability is a release; adding a job is
  a Tuesday.
- **FEATURE** — a tool and the capabilities it needs, `grants._FEATURES`.
  **ALL-OF, NEVER ANY-OF**: a feature naming three is shown only to somebody
  holding all three, and hidden entirely otherwise — not greyed, not
  shown-and-refused. Both the API (`require_grants`) and the SPA (`can()`)
  read that one list, so a control cannot appear for people the server refuses.
- **REACH** is per person, never on the role — by the resource groups assigned
  to them (below). On the role you would need `tenant_leader_north` and
  `tenant_leader_south`, and the role list would grow with the org chart rather
  than with the kinds of work people do.

- **TERRITORY IS A RESOURCE GROUP, AND IT IS NOT THE ROLE.** Two axes, kept
  apart deliberately: the ROLE says what somebody may RUN and SEE, the
  RESOURCE GROUP says whose network they may run it against. A role carrying a
  default territory was built and then removed — it is how
  `tenant_leader_north` and `tenant_leader_south` get invented, and the two
  questions are answered by different people on different days.
  `api/resource_groups.py`, the **Resource groups** chip tab.

  - **A group is a named set of customers and venues**, defined once and
    assigned, holding the same `{unrestricted, ecs}` document scope has always
    held and validated by the same `scope.clean`. `allAccess` IS that
    `unrestricted` flag. Per-person bespoke maps were forty hand-kept lists
    with nothing holding them together.
  - **ASSIGNED PER PERSON, SEVERAL AT A TIME, AND THEY UNION.** That is not
    the union rule `scope_for` rejects between a person and a role — that one
    is a PRECEDENCE question. Every group on somebody was deliberately ticked,
    so "North and the Harrogate site" has to mean both; groups that cannot
    combine are the org chart again. `ALL_VENUES` absorbs an explicit list, so
    adding a group never takes reach away.
  - **NO GROUP MEANS NO VENUES.** The reversal the whole model rests on, and
    the opposite of `scope.py`'s "unrestricted is the default". Reach is
    granted by assignment, so somebody nobody placed reaches nothing.
  - **THE BOOTSTRAP RULE IS WHAT STOPS THAT BEING AN OUTAGE.**
    `visibility.groups_in_force` is keyed on a stored catalogue EXISTING; until
    one does, everybody reaches every venue, which is what an unconfigured
    deployment has always done. Switching it on is a deliberate act with an
    on-ramp — the Resource groups tab's "Give everyone All access first" hands
    `all-access` to everybody not yet placed, which is exactly what they had,
    so the save that creates the first group takes nothing away. Same shape as the
    super tier's "the tier does not exist until somebody holds it". The
    compiled-in `all-access` deliberately does NOT count, or every deployment
    would have switched over on upgrade.
  - **`_guard_last_group` refuses emptying the catalogue while anybody holds a
    group**, because that does not merely delete groups — it turns the model
    OFF and returns everyone to unrestricted. A deletion that silently widens
    the estate. Unassign everybody in the same save and it is allowed, which is
    exactly the dismantling-vs-orphaning line `_guard_last_super` draws.
  - **PASSPHRASE MODE NEVER FAILS CLOSED HERE.** That mode has no identities,
    so an assignment can never match, and applying the rule would leave PRISM's
    DEFAULT auth mode showing every user nothing with no screen that could fix
    it. Groups need somebody to assign them to. Same reasoning as the super
    tier, which cannot exist there either.
  - **`all-access` is COMPILED IN**, like `roles._BUILTINS` and
    `baselines/ruckus.json`: an unreadable policy must still leave somebody
    able to reach the estate and repair it. It is the only group that can say
    "and ones added later", which no list of ids can — do not let anyone
    "simplify" it into ticking every customer.
  - **`test_rollup_restrict.py` is what holds the denominator honest.** It
    builds a world of three tenants and nine venues, narrows it against ~103
    scopes (every single tenant, every single venue, every all-but-one, 80
    seeded random subsets, both extremes) and asserts the restricted record
    rolls up to EXACTLY the world that only ever held those venues —
    whole-dict, so a figure added to `tenant_rollup` next month is covered the
    day it is added. Verified by mutation: making `restrict` a no-op, leaving
    the tenant directory whole, and subtracting hidden checks from the counts
    each failed it. The end-to-end half is `narrowing.spec.ts`, which needed
    the `scoped-desk` persona — the SAME ROLE as `msp-user` with a different
    territory, so a diff between two response bodies isolates scope with
    nothing else moving.
  - **THE RULES ARE NOT STORED, THE IDS ARE.** A group could match on venue
    tag, name, city or AP count — the venue rows PRISM already fetches carry all
    four. It does not, and that is the decision: scope is checked before any R1
    client is built, so a refusal costs no upstream call; a stored rule would
    move the refusal behind a network call and turn an R1 blip into "you are
    scoped to nothing", a lockout that reads like an auth bug. The portal
    MATCHES and writes the ids it matched, so an admin sees which venues a
    pattern would add before anybody gains access.
  - **A deleted group confers nothing** — not even a fallback — and the
    assignment is KEPT rather than dropped so the mistake is visible.
    `orphanedGroups` in the policy payload, same rule as a deleted role.
  - **GROUPS ARE THE ONLY REACH MODEL.** Before them, reach was a per-role
    `scope` default and a per-person `scope` entry, resolved person → role →
    unrestricted. Both were REMOVED (2026-11, once production had every person
    on a group) rather than kept as a second answer to "what can Dana open".
    `_load` ignores them, the next save drops them, and `_warn_retired_scope`
    logs an ERROR for the one dangerous file: legacy restrictions with no group
    saved, which now silently means everybody unrestricted. Do not bring a
    fallback back — a second model is how "why can she see that?" stops
    having one answer.

- **ADMIN-NESS IS A CAPABILITY** (`admin.portal`), which is what makes
  `install_user` first-class beside `admin` rather than second-class. It also
  removed the old "admins are never subject to the policy" short-circuit — so
  the lockout protection had to move.
- **THE BUILT-INS ARE COMPILED IN, NOT SEEDED.** `roles._BUILTINS` holds
  `admin` and `user` in CODE; a policy file may override them by id, and a
  policy file that cannot be READ falls back to them. That is the whole lockout
  story now that admin-ness is data. Same pattern as `baselines/ruckus.json`:
  ships in the repo, overridable on the volume. An account already said
  `"role": "admin"`, so collapsing the old binary into a role id migrated
  nobody.
  **An UNCHANGED built-in is never written back** (`PolicyStore.save`): the
  portal sends every role on every save, and a stored `admin` replaces the
  computed one, so persisting an echo froze its element list and hid the next
  release's cards from administrators. Only an edited built-in is stored.
  `test_an_echoed_built_in_role_is_not_frozen` holds it.
- **A DELETED ROLE CONFERS NOTHING — not even the defaults.** No role assigned
  means the built-in `user`; a role that was DELETED means its holder was
  deliberately given a job, and losing the definition must not promote them
  back to what everybody else gets.
- **A pre-roles `hidden: {"user": [...]}` block is read forward onto the role
  of that id** (`PolicyStore._migrate_hidden`). Those ids are somebody's
  deliberate curation, often dozens, and quietly dropping them would show every
  user forty cards an admin had decided they should not see.
- **`save()` must apply every step `_load()` does.** It refreshes the cache in
  place and advances `_stamp`, so a step it skips is correct on disk and wrong
  in memory until the container restarts. `_people` was that bug once and
  `_migrate_hidden` was it a second time.

### The super tier

`admin.roles` — the one capability that can grant others. Enforced in handlers,
not by dependencies, because both rules compare a SUBMITTED document against
the STORED one:

- **RULE 1** — editing the role catalogue needs it. Keyed on what CHANGED, not
  on the field being present, and compared RESOLVED-to-RESOLVED so a portal
  echoing the built-ins back does not read as having deleted them.
- **RULE 2** — nobody may add or remove a capability they do not hold.
  `auth.may_grant` is the predicate, and it is enforced in TWO places:
  `admin_router` for the policy document, and **`accounts_router` for the
  account's `role` field**. Assignment moved onto the account when roles
  collapsed, so guarding only the policy would have left the super role a
  dropdown away for any administrator.
- **THE BOOTSTRAP RULE** — the tier does not exist until somebody holds it;
  until then every admin may edit roles. Same shape as `scope.py`'s
  "unrestricted is the default". It also means the tier cannot exist in
  passphrase mode, which has no identities.
- **THE LAST-SUPER GUARD** guards ORPHANING, not DISMANTLING: a document still
  defining a super role but assigning it to nobody is refused; one defining
  none is the tier being deliberately turned off, which only a super can do.

## The role policy, in four files

Read them in this order; each explains the next.

- `api/sections.py` — the catalogue of hideable report elements. Each section
  names the report paths it OWNS, the check ids its findings come from, and
  (optionally) `columns` — a `Column(id, label, path, field)` for a single
  table column an admin may hide on its own. Hiding is element-level: a whole
  section, one individual check (by its finding id), or one column. `is_known_id`
  answers for all three; `catalogue()` emits each section's checks and columns
  as `{id, label}` so the portal tree renders the finer toggles with no second
  endpoint. `GROUPS` bundles element ids that span sections into one admin
  switch (VLANs are a table, a column and a config category in three tabs); a
  group holds NO stored state and is not a policy id — it is a convenience that
  writes the same flat `hidden` list, so it reads "on" exactly when all its ids
  are hidden and can never disagree with the per-element toggles. The Checks tab
  in the portal is the same idea for checks: a flat cross-cutting view of the
  same ids the tree nests.
- `api/redact.py` — empties those paths, drops those findings, and blanks those
  columns. **The single enforcement point for element visibility**, applied at
  `build_report`'s boundary so the JSON route and the PDF route cannot disagree.
  Three primitives: `_blank_path` (a section's dotted paths), `_filter_findings`
  (checks, fed the union of section-owned and individually-hidden check ids), and
  `_blank_column` (one field in every row of a list — the SSID table's VLAN is
  the worked example). **ALL THREE LEVELS NOW FAIL CLOSED**, because the role's
  `visible` list is an ALLOW list: `roles.hidden_of` turns it into a deny set at
  the boundary, so an element nobody named is withheld. That is a deliberate
  reversal of the old deny-list, which failed open. Two things keep it from
  going dark — the built-in `admin` role's list is COMPUTED from the catalogue,
  so at least one role always sees everything, and the portal and startup log
  NAME elements no role allows, so a card added in a release is visibly
  ungranted rather than quietly missing. **That is also the standing tax: a new
  card or capability is in nobody's stored role until somebody grants it.**
- `api/scope.py` — the `Scope` value (which MSP-ECs and venues are reachable)
  and its fail-closed rules, shared by `resource_groups.py`, which decides
  WHOSE scope is what. A different kind of control from element visibility,
  with different rules; see the trap below. Ask through
  `auth.scope_of(request)` — never `visibility.scope_for` directly, which has
  no default for `identity` precisely so a call site that forgets it is a
  TypeError rather than a silent widening.
- `api/visibility.py` — the file on disk: roles, resource groups, and each
  person's role and group assignment.

## Testing the role model

    docker compose -f docker-compose.dev.yml run --rm --no-deps \
      -v "$PWD:/repo" -w /repo/api backend python tests/run_all.py

Nine suites, no pytest — each is a plain script counting its own failures, and
`run_all.py` exits non-zero if any does. **`test_role_redaction.py` is the one
to understand before adding a card or a capability**, and
**`test_resource_groups.py` before touching anything about who may reach a
venue** — it is the suite that holds the fail-closed reversal in both
directions, because too-shut is as real a failure as too-open and is the one
that gets misreported as an authentication bug.

**A UNIT TEST MUST NOT READ `/data/visibility.json`.** These run in a
container against the dev volume, so a policy a developer saved in the portal
is ambient state the suite can pick up. That was harmless while scope failed
OPEN — the worst case was "unrestricted", which is what a test wanted anyway.
It is not harmless now: one resource group in force refuses every identity the
suite invents, and `test_access.py` started failing with a 403 that had nothing
to do with what it was asserting. Swap `visibility.STORE` for
`PolicyStore(None)` or a temp file, as the tests around `_with_policy` already
do.

- **It is DIFFERENTIAL and EXHAUSTIVE at the single-element level.** For every
  element it builds a role allowing only that one, and a role allowing
  everything except that one, plus 200 seeded random combinations and both
  extremes — about 430 role variants. `redact(report, hidden)` is a pure
  function and the single enforcement point both the JSON and PDF routes pass
  through, so this polls R1 ZERO times and runs in about a second.
- **The fixture is GENERATED FROM `sections.py`, never captured.** A real
  report cannot live in this repository — PRISM stores no report, and a
  captured one is a customer's network in git. Generating it means a card
  added next release is covered the day it is added: 113 elements became 115
  and 226 roles became 230, with no edit to the test.
- **BOTH DIRECTIONS ARE ASSERTED.** Under-redaction is a leak; over-redaction
  is a blank page, and under an allow list that is the likelier one because an
  element nobody named is withheld by default and a coupling bug takes its
  neighbours with it.
- **A CHECK APPEARS ONLY IF ITS OWNING CARD DOES.** `redact`'s long-standing
  rule stated the other way up — a finding pointing at a card nobody can see is
  a dangling reference. Under an allow list it reads as: ticking a check alone
  does nothing until the card it belongs to is ticked too. The exhaustive pass
  found this on its first role, which is what it is for.
- **`test_the_harness_is_not_passing_vacuously` is load-bearing.** Every pass
  is a loop over `ALL_ELEMENT_IDS`, and a loop over an empty set passes; so
  does a fixture where nothing was planted. It checks a floor on the catalogue
  and that every declared path actually carries a value, because the failure
  mode otherwise is four hundred green ticks asserting nothing.
- **What it CANNOT prove**: that `sections.py` declares the right paths for a
  real payload. A section pointing at a key the shapers never emit passes here
  and hides nothing in production. `test_sections.py` holds the id lists
  together; a live PDF render catches the rest.
- **Verified by mutation**, not by trust: making `_blank_column` a no-op and
  making `_blank_path` delete instead of empty each failed three suites. The
  second is the one worth having — it is the documented "empties, never
  deletes" trap, it crashes both renderers rather than leaking, and no status
  code or browser test would surface it.

The end-to-end suite in `~/code/playwright_e2e_testbed` covers the other half —
which ROUTES a role may reach — and generates its expectations from
`api/scripts/access_surface.py` so a route added with an access decision is
covered on the next run with nothing edited.

## Traps

- **An id from a caller is validated before it reaches an R1 path.**
  `r1_client.require_id` — `[A-Za-z0-9_-]{1,64}`, enforced in
  `prism_router._require_scope` (which every R1 route calls) and in
  `resolve_tenant` and `batch_router`. `fetch` builds paths by interpolation,
  so before this any signed-in caller — a plain `user` — could pass
  `<venue>/aps/<serial>/passwords` as `venue_id` and make PRISM issue
  `GET /venues/<venue>/aps/<serial>/passwords`, the "Get AP Password" endpoint
  this tool promises never to call. Nothing obviously leaked, because the
  shapers allowlist and `scrub.py` blanks the key — but the promise is not to
  make the call, and a promise the caller can steer is not a promise. Live R1
  ids are 32-hex (verified 2026-09-22), so the pattern costs nothing. Do not
  move this check into `fetch`: that layer is called with ids PRISM read back
  from R1, and the boundary is where a value stops being input.

- **THE ROLE ID IS IN THE SESSION KEY, but what the role CONFERS is read
  live.** `auth._account_key` folds the role id in, so reassigning somebody to
  a different role kills their cookie. But `auth.grants_of` resolves the
  role's capabilities through `visibility.grants_for` on EVERY request, so
  EDITING a role takes effect on its holders' next request with no sign-out.
  That asymmetry is what makes the role editor usable at all — otherwise every
  tick would need everybody to sign in again before anyone could tell whether
  it had worked. Practical consequence for testing: a spec that CHANGES a
  person's role must sign in again, and one that edits a role need not.

- **`PolicyStore.save` refreshes its cache IN PLACE, so every field `_load`
  sets must be set there too.** It advances `_stamp` as well, so `_load` will
  not re-read and correct it. A field left out is written to disk correctly and
  then ignored until the container restarts — which presents as a save that
  silently did nothing, with the value sitting in the file in plain sight.
  `_people` was exactly that, and no unit test could have caught it: the store
  read the file perfectly when constructed fresh. It took a save and a read in
  one process. `test_a_saved_policy_takes_effect_without_a_restart` is what says
  so now.

- **`api/scripts/access_surface.py` is the DERIVED access surface**, and the
  only thing that should ever answer "who can reach what". It reads
  `main.app.routes` for the role and grant each route needs, and AST-scans the
  routers for the scope check — which is a call inside a function body and
  invisible on the route object. Two consumers, one derivation: the admin
  capability matrix, and the end-to-end suite in
  `~/code/playwright_e2e_testbed`, which GENERATES its allow/deny expectations
  from it rather than listing routes by hand. Do not write a fourth list
  describing the access rules; that is the `test_sections.py` trap one layer
  up. Note it reports THREE states, not two — a route can be reachable AND
  narrowed, and a matrix that renders a bare tick where scope applies says a
  grant widened somebody's reach, which is the opposite of the rule.

- **`api/tests/test_access.py` pins the access surface, in BOTH directions.**
  The public path list, the admin route list and the grant-gated route list
  (with WHICH GRANT each names — a route quietly moving to a grant more people
  hold is the change nothing else would notice) are exact sets, so a new route
  fails the test until someone decides which it is. It also holds every
  R1-reaching route to calling `_require_scope` (or being admin-only) and to
  validating its ids, because those are calls inside a function body that
  nothing else enforces — the gate fails safe when you forget it, these two
  fail open.

- **No report is stored server-side, and `Cache-Control: no-store` is what
  stops the BROWSER storing one.** `SecurityHeadersMiddleware` sets it on
  `/api`, `/docs`, `/redoc` and `/openapi.json` — not on the SPA, whose bundle
  is hashed, public and worth caching. Report JSON and both PDFs are generated
  per request and streamed; nothing is written to disk and no URL serves a
  previously-generated document. The only lasting copy is the file a person
  deliberately downloads, which no header can reach. Do not add a "recent
  exports" list or a temporary download URL without deciding, explicitly, that
  a report may live on the volume — today none may.

- **`hashlib.scrypt` needs `maxmem` passed explicitly.** At PRISM's parameters
  (N=2^15, r=8) it wants 128·N·r = *exactly* 32 MiB, which is also OpenSSL's
  default ceiling — so the default raises `ValueError: memory limit exceeded`
  rather than being merely slow, and it raises at the first sign-in rather than
  at import. `accounts._SCRYPT_MAXMEM` is 64 MiB for that reason. Raise N
  without raising it and nobody can log in;
  `test_accounts.py::test_scrypt_params_are_within_the_maxmem_ceiling` is what
  says so.

- **The session key includes the stored password hash**
  (`auth._account_key`). That is what makes a password change end that
  person's other sessions, and a disable or delete end them immediately rather
  than at the next expiry. It is `_signing_key`'s trick applied per person. Do
  not "simplify" it to sign on the account id alone — revocation silently
  becomes "within twelve hours".

- **The login throttle keys on BOTH the address and the username, and in
  `accounts` mode it backs off rather than locking out.** Both halves matter.
  Under rootless podman every caller shares one apparent address, so `ip:`
  collapses to a global counter and a hard lockout there is an outage switch
  anyone can flip; a hard lockout on `user:` lets anyone lock out a named
  person on purpose. Backoff (doubling, capped at 60s) throttles guessing
  without handing a stranger a way to take the tool away. `ip:` and `enroll:`
  additionally get a free allowance because they are shared — a colleague
  mistyping a password must not slow everybody else down — while `user:` gets
  none, since only the person guessing pays it.

- **The enrolment routes throttle FAILURES ONLY, checked after the lookup.** A
  valid token is answered whatever anyone else has been doing, because the
  address is shared; throttling before the lookup would let one person clicking
  a stale link delay everybody's enrolment. Note also that a password below the
  floor is classified as the invitee's own slip and never counted — otherwise
  mistyping your new password makes fixing it slower, during the one flow you
  cannot skip.

- **The enrolment link is built by the BROWSER, not the server.**
  `accounts_router` returns a path and `AdminAccounts.tsx` resolves it against
  `window.location.origin`. The server does not know its own public address: an
  earlier version produced `http://backend:8080/...` in dev, and "fixing" that
  by reading `X-Forwarded-Host` would believe a header from any peer, which is
  precisely what `auth.py` is careful never to do.

- **There is NO break-glass door in `accounts` mode, and that was a deliberate
  removal.** `PRISM_AUTH_ADMIN_PASSPHRASE` once opened one; it now decides
  nothing there and `main.py` warns at startup if it is still set, because an
  operator who has one believes they have a way in that does not exist. It
  REMAINS passphrase mode's admin door, which is a different job — there the
  two roles ARE the two secrets.

  Two things undid it. The lockout it was mainly justified by, deleting the
  last admin, `accounts.py` refuses outright in three places. And every other
  recovery it offered, the CLI offers better: `prism_admin.py invite <name>`
  mints a single-use, expiring link attributed to a named person, which is the
  same flow the portal's reset button uses. The one thing it did that the CLI
  cannot is recover WITHOUT SHELL ACCESS — and rotating a leaked passphrase
  needed shell anyway, so it could not repair itself. Against that, a standing
  shared secret that bypassed per-person revocation and the audit trail.

  **Keep two admins enrolled.** That is now the first line of recovery, and
  `main.py` says so at every start. If you ever reintroduce a passphrase door
  here, `test_there_is_no_passphrase_door_in_accounts_mode` is what will stop
  you doing it by accident.

- **The accounts file fails CLOSED; the visibility policy fails OPEN.** Same
  volume, same shape, opposite rules, for the reason the existing section-vs-
  scope trap gives: one is de-cluttering and one is the gate. An unreadable
  accounts file admits nobody and is *not overwritten* — a damaged but
  recoverable file is worth more than our idea of what was in it.

- **`scripts/prism_admin.py` is a SECOND WRITER of `/data/accounts.json`**,
  running in its own container against the same volume. That is why
  `AccountStore` compares `st_mtime_ns` rather than `st_mtime` (two writes in
  one second is a real sequence here) and re-reads before every mutation. Drop
  either and a portal save silently deletes what the CLI just added.

- **Never cache `R1Client` at module level.** It authenticates once in
  `__init__` and never re-authenticates; a process-lifetime client dies ~1h after
  start. See the docstring on `build_r1_client` in `api/r1_client.py`.
- **The `StaticFiles` mount in `api/main.py` must stay last** — a `Mount("/")`
  matches everything above it.
- **A wrong METHOD on an `/api` route 404s in production and 405s in dev**, and
  the difference is the SPA mount. Starlette treats "path matched, method did
  not" as a PARTIAL match and keeps looking; the `Mount("/")` then matches
  everything and `StaticFiles` answers 404. Dev sets
  `PRISM_STATIC_DIR=/nonexistent`, so there is nothing to fall through to and the
  405 survives. Harmless — 404 arguably leaks less — but it means a method error
  never surfaces in production, and anything asserting on 405 passes in dev and
  fails on the box. Do not "fix" it by moving the mount above the routers: that
  trades a cosmetic difference for every API call returning index.html with a
  200. `deploy/prism-probe-auth.sh` accepts both for this reason.

- **The SPA bundle is served unauthenticated, on purpose.** It has to load in
  order to render the login form, and it carries no tenant data. Everything
  that *does* know the tenant is behind the gate. Don't "fix" this by gating
  `/` — you get a blank page with no way to sign in.
- **The container healthcheck hits `/healthz`, not `/api/status`.** The latter
  is gated now, and names the tenant besides. If you add a healthcheck
  anywhere, point it at `/healthz`. It also needs `BUILDAH_FORMAT=docker`,
  which `deploy/prism-update.sh` exports — podman's default OCI format has no
  healthcheck field and discards it with a build warning. And it checks
  localhost from inside the container, so it cannot see a dead published port;
  the deploy script's external probe is what catches that.
- **Proxy mode's security is `PRISM_TRUSTED_PROXY_IPS` plus the port binding,
  not the header.** A header is a claim anyone can make. If you ever find PRISM
  in proxy mode published on `0.0.0.0`, that is a live authentication bypass —
  `expose:`, not `ports:`. A bind to a specific address is not automatically
  wrong, though: what matters is whether anything other than the proxy can
  open a socket to it. An isolated bridge carrying only the proxy and PRISM is
  as sound as loopback, and unlike loopback it works with the proxy on another
  host.
- **`SessionGateMiddleware` gates by path prefix, not by route**, so a router
  added later is gated by default. Note that Starlette's `add_middleware` does
  `insert(0, ...)`, so the LAST middleware added is the OUTERMOST — the reverse
  of the intuitive reading, and the reason the gate sits in front of CORS. That
  is the safe direction; the cost is that a CORS preflight to a gated path gets
  a 401 with no CORS headers, which only matters if the frontend ever moves to
  its own origin.
- **Under rootless podman the peer is never the proxy's real address.**
  Publishing a port rootlessly rewrites the source, so everything arrives from
  inside podman's network (10.89.0.0/24 and friends). `PRISM_TRUSTED_PROXY_IPS`
  has to name *that*, found by logging in once and reading "Signed in from" out
  of the container log — and it then distinguishes nothing, because every
  caller looks the same. The network boundary is the real control there; the
  IP check is a backstop for deployments where the peer is genuine.
- **A forwarded header is believed only from a peer in
  `PRISM_TRUSTED_PROXY_IPS`** — `X-Forwarded-Proto` for the cookie's `Secure`
  flag, and `PRISM_CLIENT_IP_HEADER` for the address the login throttle counts
  against. Both fail closed to the TCP peer. Do not "simplify" either into
  reading the header unconditionally: a client-address header any caller can
  set makes the throttle *weaker* than no header at all, because an attacker
  varies it per request and is never counted twice.
- **When `PRISM_ACCESS_TEAM`/`PRISM_ACCESS_AUD` are set, the verified assertion
  is the identity and the peer address is not consulted at all** — that is the
  point of it, since under rootless podman the peer distinguishes nothing.
  `api/cf_access.py` fails closed on every path: bad signature, wrong `aud`,
  wrong issuer, expired, unreachable JWKS. The `aud` check is the one that
  binds a token to *this* application; without it any app in the account
  passes. Half-configuring it stops the container starting.
- **`_proxy_identity` keys off `_peer_ip`, never `_client_ip`.** Who may assert
  an identity is a question about who opened the socket. Resolving a forwarded
  address first would let a header decide whether that same header is trusted.
- **Section visibility fails OPEN; EC/venue scope fails CLOSED.** They live in
  one file and one dialog and they are not the same kind of control. Hiding a
  section is de-cluttering — a corrupt policy, an unknown id, a missing file
  all resolve to "hide nothing", because the alternative is an app that renders
  nothing and explains nothing. Scope is access: once an admin names a single
  EC, anything unnamed is refused, an empty venue list means NO venues rather
  than all of them, and an EC row with no identifiable id is dropped rather
  than passed through. On an MSP tenant the ECs are different companies. Do not
  let a refactor make the two consistent with each other.

- **The scope dialog lists policy ids this tenant does not contain.**
  `AdminScope` builds its rows from the LIVE EC list, so a stored id that no
  longer resolves was rendered nowhere — filtering for users and invisible to
  the admin who would have to fix it. That is the state a deployment lands in
  the moment `R1_TENANT_ID` is repointed: every id in the policy goes stale at
  once, scope fails closed, users can open nothing, and admins see nothing
  wrong. It reads like an auth bug and is not one. Venue lists for allowed ECs
  are fetched on open rather than on expand, because a check that needs the
  admin to go looking is most of the way back to no check. The footer says
  "customer id(s) named", not "reachable", so it cannot contradict the warning
  sitting above it.

- **Scope is enforced at the route, not by filtering a response.**
  `prism_router._require_scope` 403s on the report, the PDF and the venue list;
  the filtering in `msp_router` and `get_venues` only keeps other customers'
  names off a picker. Both exist on purpose — a filter that is also the check
  is a filter somebody later "optimises" into a UI concern.

- **The PDF route re-polls, so every control has to be applied twice.**
  `get_report_pdf` calls `build_report` itself rather than rendering what the
  browser holds. Both the scope check and `redact` are repeated there. Add a
  control to `get_report` and not to `get_report_pdf` and the download is the
  way around it.

- **Redaction empties, it never deletes.** `redact._blank_like` replaces a
  hidden path with an empty value of the same type. Two renderers in two
  languages call `.length`, `.map` and `|length` on this payload assuming the
  keys exist; deleting one turns a hidden card into a blank page.

- **Findings are cross-cutting and get forgotten.** Checks read the whole
  report, so hiding the PoE cards without dropping their findings leaves the
  Verification card reporting on cards that are not there. Each section names
  its check ids and `redact` recomputes the tallies. Note that a check
  function's name and its finding id can differ — `check_empty_ap_groups`
  emits `ssid-scope` — and the finding id is what is filtered.
  `api/tests/test_sections.py::test_checks_exist` is what caught that.

- **`api/tests/test_sections.py` is the only thing stopping the three id lists
  drifting.** Section ids are hand-written into `api/sections.py`,
  `src/pages/PRISM.tsx` and `api/templates/reports/prism.html`, because the
  Dockerfile's web stage does not copy `api/` and there is no module both sides
  can import. It needs the working tree, not the runtime image:

      docker compose -f docker-compose.dev.yml run --rm --no-deps \
        -v "$PWD:/repo" backend python /repo/api/tests/test_sections.py

- **Hooks in `PRISM.tsx` must sit above its early returns.** The component
  returns early three times before a venue is chosen (no controller, no EC, no
  venue). A `useEffect` added below one of those is called only after a venue
  is picked, which React sees as the hook count changing mid-session — "rendered
  more hooks than during the previous render", and a blank page. The tab
  fallback effect is up with the other hooks for exactly this reason.

- **The data volume is `external: true` with an exact `name:`** —
  `prism-config` in production, `prism-config-dev` in dev — so compose never
  creates it and it does not depend on the project name. A compose-managed
  volume is named `<project>_<key>`, so renaming the checkout directory or the
  key silently mounts a NEW EMPTY volume and PRISM starts happily on it, every
  account gone. External means a missing volume refuses to start, which the
  deploy script's health check turns into a rollback. Do not "simplify" it back
  to a plain named volume. A fresh host needs `podman volume create prism-config`.

- **`/data` is created and chowned in the Dockerfile before `USER prism`.**
  Docker and podman seed a fresh named volume from what the image has at the
  mount point, ownership included — so without that `mkdir`/`chown` the volume
  arrives root-owned, the uid-1000 process cannot write it, and the portal
  silently reports itself read-only. This does not help a BIND mount, where the
  host's ownership wins.

- **`R1_EC_TYPE` and `R1_VERBOSE` are literal-compared** in `api/services/prism/fetch.py`
  and `api/r1api/client.py` respectively. Don't rename `R1_VERBOSE`; don't
  lowercase `MSP`.
- **`_jinja()` in `prism_router.py` walks two `.parent`s** to reach
  `api/templates`. It fails at PDF-request time, not import time.
- **Anything long-lived spawned by `deploy/prism-update.sh` must close the lock
  fd with `9>&-`.** `exec 9>` does not set close-on-exec, so conmon and
  rootlessport would inherit the flock and hold it for the life of the
  container — every later run then declines with "Another deploy is in
  progress" on a box where none is. This only became reachable once
  `KillMode=process` let those processes survive; the two interact.
- **`KillMode=process` in `deploy/prism-update.service` is load-bearing.**
  podman leaves `conmon` and `rootlessport` in the unit's cgroup, and a oneshot
  unit's default `KillMode=control-group` SIGKILLs them ~90s after the script
  exits — killing the container the deploy just brought up, having already
  reported success. Do not remove it.
- **The build SHA on `/api/status` comes from a Dockerfile `ARG`,** passed by
  `docker-compose.yml` from the environment and set by `deploy/prism-update.sh`.
  It is also an OCI label, which is what lets the deploy script confirm the
  running container without a session cookie. A hand-built image says
  `unknown`; that is correct, not a bug. Do not move it to `/healthz` — that
  endpoint is public and the commit is reconnaissance.
- **WeasyPrint needs Pango at import.** If you trim the Dockerfile's apt list
  further, the container stops starting rather than the PDF endpoint breaking
  later.
- **The `APT::Sandbox::User "root"` line in the Dockerfile is what makes the
  image build under rootless Podman.** Without it apt drops to uid 65534, which
  a rootless subuid range usually does not map, and the build fails in apt. It
  does nothing under Docker, which is exactly why someone will delete it.

## Lineage: PRISM is freestanding now

This started as an extraction from rtools2, and for a while the rule was to keep
the carried-over files byte-identical so upstream changes stayed a readable
diff. **That rule is retired.** The report pipeline, both renderers and the
whole role-policy layer have diverged deliberately and substantially, and the
pretence that a future `git diff` against rtools2 would mean anything was
costing more than it bought — it pushed real fixes into awkward shapes to avoid
touching a file.

What that changes, practically:

- **Edit any file here on its merits.** No file is frozen. If `shape.py` wants
  a new tally, give it one; if `collect.py` should read another endpoint, add
  it. Judge the change by whether it is right for PRISM.
- **The constraints in the section above still bind.** Read-only,
  human-triggered, no tenant data stored. Those were never about rtools2 — they
  are what this tool promises in its own docstrings and README.
- **`api/r1api/**` is still the odd one out**, and worth leaving alone by
  default. Not because of upstream, but because it is a general RUCKUS ONE
  client with its own semantics (pagination quirks, the ES window, the
  page-0/1 alias) that took live tenants to work out, and PRISM uses a fraction
  of it. Changing it to suit one caller is how those hard-won notes rot.
- If something here would genuinely help rtools2, port it deliberately as a
  patch. Do not shape PRISM around making that easy.

The notes below started life as a divergence list. They are kept because the
reasoning is still load-bearing, not because anything is being tracked against
an upstream.

## Design notes

- **R1 connection pool** — `api/r1api/client.py`. One of the few edits made to
  the R1 client, and the reason to know about it is that rtools2 still carries
  the bug. A bare `requests.Session()` gets urllib3's default
  `pool_maxsize=10`, while `collect.py` fans a report out over asyncio's
  default executor — `min(32, cpu_count + 4)` threads. On anything with more
  than six cores that exceeds the pool, and every request past the tenth pays
  a fresh TCP and TLS handshake and is then discarded rather than pooled;
  production logged it as "Connection pool is full, discarding connection:
  api.ruckus.cloud". An `HTTPAdapter` is now mounted with the pool sized off
  the same expression, floored at 10 so a small box never ends up with less
  than the default. `R1_POOL_MAXSIZE` overrides. No retries were added: the
  calls would be safe to repeat, but a silent retry turns a failing R1
  endpoint into a slow one.

  **The default executor is widened at startup, and the pool is coupled to it.**
  `min(32, cpu+4)` is six threads on the 2-core prod box, but a report fires ~50
  network-bound reads at once, so `main._widen_report_executor` sets the loop's
  default executor to `config.FETCH_WORKERS` (`PRISM_FETCH_WORKERS`, default 24)
  and `config.py` `setdefault`s `R1_POOL_MAXSIZE` to the same value. They MUST
  move together: a wide executor over a pool of ten just reintroduces the
  discard above. This is a floor for medium venues, not a fix for a single slow
  R1 call — a report is bounded by its slowest single read, which on a large
  per-unit MDU is the unpaginated `/venues/wifiNetworks/query` activations call
  (~14s, no `fields`/page knobs on that endpoint), not by the worker count.

- **Spectrum chart paint order** — `src/pages/PRISM.tsx` (`SpectrumChart`) and
  `api/reports/prism.py` (`_spectrum`). Both sorted blocks by `inUse` alone, so
  states differing only by colour painted in channel order and a translucent
  not-permitted slot could cover a permitted-but-unused neighbour — 2.4 GHz
  channel 10 under channel 12. Both now sort by a `rank` of grey < green <
  blue < amber. The two renderers must keep matching each other; the PDF is
  meant to be the same picture as the screen.

- **The Config tab, and why it is split in two.** Venue-level settings (about
  thirty categories, nearly all one per R1 endpoint) load with the report. AP-group and per-AP
  settings do NOT — they are one R1 call per object, and an MDU with a
  per-unit AP group would put several hundred requests behind every report for
  a tab most readers never open. `/prism/{cid}/config/detail` fetches them on a
  button press, capped at `fetch.AP_CONFIG_LIMIT` APs and
  `fetch.AP_GROUP_CONFIG_LIMIT` AP groups.

  **That route must finish inside Cloudflare's 100-second origin timeout**, or
  the browser gets an HTTP 524 while the backend carries on polling R1 for
  nobody. It reads in two waves: the three listings (groups, APs, activations)
  together, then EVERY per-object read — each group sub-resource, each AP, each
  network — in one gather on the default executor. The group reads used to run
  serially inside one thread, eight round trips per group and uncapped, which is
  minutes on a per-unit MDU. Do not put them back behind a loop, and do not give
  them a pool of their own (see "R1 connection pool").

  The bulk `/venues/aps/query` cannot substitute: it ACCEPTS the nested field
  names (`radio`, `clientAdmissionControl`, `useVenueSettings`) and echoes them
  in its `fields` reply, then returns none of them. Verified 2026-08-28 — do
  not spend an afternoon rediscovering that.

  **The detail route repeats every control the report route applies** — the
  scope check and the scrub — because it is a second, independent path to R1
  data. The PDF route taught that lesson already.

  Categories are grouped by ENDPOINT, not by meaning. A settings dump has no
  natural taxonomy, R1's console groups these differently again, and a third
  grouping invented here would leave a reader unable to map the tab onto
  either. It also makes each category a unit an admin can hide — and
  `redact.py` filters `config.categories` by slug, because they live in a list
  and no dotted path can own one.

  **Per-AP config is EIGHT sub-resource reads, `fetch.AP_CONFIG_SOURCES`.** It
  was one, `GET /venues/aps/{serial}`, until R1 deprecated it — and the spec
  names `GET /venues/{venueId}/aps/{serial}` as its successor. **That successor
  is the password object** (eight fields, one of them the AP's plaintext
  `loginPassword`) and is never called; a future deprecation sweep that takes
  RUCKUS's hint at face value reintroduces exactly the call this tool promises
  not to make. The settings live in `/venues/{v}/aps/{serial}/radioSettings`,
  `clientAdmissionControlSettings` and the rest, each with its own
  `useVenueSettings` — spelled `useVenueOrApGroupSettings` on client admission,
  which `_override_flags` knows. Name/model/group come from the AP list. A model
  without a feature answers 422 (BSS colouring, WIFI-10489): a missing block,
  not a failure. Eight reads an AP is why `AP_CONFIG_LIMIT` came down to 60.

  **The venue-config reads are registered individually in `build_report`'s
  `reads` dict, not fetched behind their own thread pool.** They were, briefly,
  and it produced exactly the failure documented under "R1 connection pool"
  below: a second uncoordinated pool plus the main fan-out pushed concurrent
  requests past `pool_maxsize`, and urllib3 logged "Connection pool is full"
  while discarding connections. One executor, one bound. Nineteen extra reads
  cost nothing measurable that way — the report is faster now than it was with
  six.

- **Credentials are scrubbed at the FETCH as well as at the boundary.**
  `redact.redact` scrubbing every report is the guarantee, but between
  `build_report` and that boundary a secret would sit in the report object —
  which `checks.run_checks` walks, and which copies fields into finding
  evidence. So `fetch.radius_server_profiles` and `fetch.venue_config` scrub on
  the way in, and the boundary scrub goes back to being what it should be: a
  backstop that normally finds nothing. If it ever logs a warning, something
  upstream started leaking.

- **RADIUS server profiles come from `POST /radiusServerProfiles/query`**, whose
  `primary`/`secondary` are `"ip:port"` strings with NO shared secret. The
  deprecated `GET /radiusServerProfiles` returned `sharedSecret` in plaintext;
  the fetch still allowlists and scrubs in case R1 adds it back. TENANT-WIDE,
  and labelled so — though the query rows now carry `venueIds` and
  `wifiNetworkIds`, so narrowing it to the venue is possible if wanted.

- **R1 deprecates without warning headers, and the date has passed.** The
  spec marks an operation `deprecated: true` with "removed no sooner than
  08/31/2026" in its description; nothing on the wire says so, and `_json`
  turns a removed endpoint's 405 into an empty list. That is how `GET /venues`
  vanished (2026-11-11) and took every venue tag with it, logged at info. **When
  RUCKUS reships the spec, check every path PRISM calls against its
  `deprecated` flag** — not just for 404s — and verify the replacement LIVE:
  RUCKUS's "the following URL can be used" hints are partly boilerplate
  (`apModels` → `/venues/aps/clients/query`) and once dangerous (above). What
  the 2026-11 sweep found, so it is not rediscovered:

  - `/venues/query` returns tags as **`tagList`**; it accepts `tags` in
    `fields`, echoes it, and fills it on no row.
  - `GET /venues/{id}` is the venue object only. Rogue detection on/off and
    the syslog switch now live on the venue's `/venues/query` row
    (`rogueDetection`, `syslogServer`), keyed `venueQuery.*` in baselines;
    `baselines.RENAMED_KEYS` carries old keys forward.
  - `/policySets/query` answers **500 to `sortField: id`** (sort by name);
    `/policyTemplates/policies/query` accepts it. Both 0-indexed.
  - DHCP pool DEFINITIONS are on the service profile
    (`/dhcpConfigServiceProfiles/query`); the named successor
    `wifiDhcpPoolUsages` has usage only. `fetch.dhcp_service` joins three reads.
  - Ethernet port profiles list only NON-DEFAULT `venueActivations`.
  - `wifiSettings`, `channels` and `trustedPorts` (which was answering 500)
    were retired outright, with their section ids.

- **Get the RUCKUS ONE OpenAPI document and READ IT BEFORE PROBING.** Export
  the consolidated API spec from RUCKUS and drop the JSON in `spec/`, which is
  gitignored — it is a 7MB vendor artefact that RUCKUS regenerates, so it is
  not carried in this repo. 956 paths and 483 GETs, and it is the difference
  between an afternoon of guessing and a grep. Two rounds of name-guessing missed seven venue-level
  settings endpoints that were there all along, because R1 is inconsistent
  about its prefixes — `syslogSettings` but `apModelUsbPortSettings`,
  `rogueApSettings` but `apRebootTimeoutSettings`, `ledSettings` but
  `apModelLedSettings` (both exist and return the same thing).

      python3 -c "import json;d=json.load(open('spec/…json'));
        print([p for p in d['paths'] if 'venues' in p and 'syslog' in p.lower()])"

  Only two things on the original wanted list have no venue-level endpoint,
  and the spec says why: **IoT controller** is per-AP
  (`/venues/{v}/aps/{serial}/iotSettings`) and **location-based services** is
  a tenant-wide profile object (`/lbsServerProfiles/query`). Both are recorded
  in `fetch.VENUE_CONFIG_NOT_FOUND` and surfaced in the payload so the tab can
  say what it looked for.

- **`GET /venues/{venueId}/aps/{serialNumber}/passwords` exists. Never call
  it.** The spec calls it "Get AP Password". Nothing in PRISM has any use for
  it, and the scrubber should not be the reason it is safe.

- **Config values are labelled and compared, not dumped.** `api/config_labels.py`
  turns R1's keys into prose and its values into readable text; `api/baselines.py`
  puts two "recommended" columns beside them.

  **The label map is deliberately NOT exhaustive.** Roughly a hundred keys are
  named explicitly; everything else de-camelCases, so `serverLossTimeout` reads
  as "Server loss timeout". That fallback is the load-bearing part — R1 adds
  fields without warning, and a hardcoded layout would make a new one silently
  disappear, which is precisely what this tab exists to prevent. An unlabelled
  field looks slightly worse; a missing field looks like a setting that does
  not exist.

  The raw path travels with every row. An installer does not need it; the
  person cross-referencing the R1 console or the spec cannot work without it.

  **Baselines are keyed on `<endpoint>.<dotted path>`, never on labels.**
  Labels are prose and change; a baseline keyed to prose drifts silently, which
  for a "recommended value" column means quietly comparing against nothing.

  **The RUCKUS baseline ships VERIFIED, and the operator owns the values.**
  `status: "verified"` in `api/baselines/ruckus.json`, so the column reads
  "RUCKUS recommends" (green) and is presented as authoritative. It was once
  shipped `"placeholder"` with a test enforcing that, so fabricated values
  could not go green by accident; that flipped when the operator took ownership
  and committed to keeping only confirmed values in the file. The guard test
  now asserts a verified file names its `source` — an authoritative column with
  no provenance is worse than an unverified one. If you ever put unconfirmed
  values back, set the status back to `"unverified"` and the caption goes amber
  again; do not leave invented values under a green "recommends".

  **The customer's name is `PRISM_ORG_NAME` and their baseline is on the volume
  at `PRISM_ORG_BASELINE_FILE`.** Neither belongs in this repository. Unset, the
  column reads "Org".

  **The baseline editor's field list is a STATIC catalogue built from the
  spec.** `api/baselines/field_catalogue.json`, generated by
  `api/scripts/build_field_catalogue.py` from the OpenAPI spec in `spec/` (dev-
  only, gitignored, NOT in the image) and committed. It is keyed exactly like
  the baseline (`<endpoint>.<field-path>`) with each field's type, enum and
  label, so the editor shows every settable field WITHOUT polling a live venue,
  and offers type-aware inputs (bool toggle, enum dropdown, number). Regenerate
  and commit it when RUCKUS reships the spec. It covers the
  `fetch.VENUE_CONFIG_SOURCES` endpoints PLUS the venue-object endpoints
  `shape.config_card` keys on (`apRadioSettings`, `apMeshSettings`, `venue`, …)
  — a test asserts the catalogue is a superset of `ruckus.json`'s keys, so a
  recommendation can never key on a field the catalogue does not know. The
  reader (Config tab) still derives its columns from LIVE config, so a field
  RUCKUS adds shows there before the catalogue is rebuilt; the catalogue only
  bounds what the editor offers.

  **The catalogue and the whole baseline are STRUCTURED BY LEVEL — venue /
  apgroup / network.** A setting is recommended at the level R1 exposes it, and
  venue and AP-group SHARE ENDPOINT NAMES (`apClientAdmissionControlSettings`,
  the `apModel*` set live at both), so the `<endpoint>.<path>` key alone cannot
  say which level a value belongs to. The level is therefore a SEPARATE
  DIMENSION of the store, never baked into the key — the same key at two levels
  is two different settings. `baselines.lookup(key, level)` and
  `shape._config_row(..., level=)` both default to `venue`, so every venue call
  site is unchanged. `build_field_catalogue.build_apgroup_level` walks
  `/venues/{venueId}/apGroups/{apGroupId}/<suffix>` from
  `fetch.AP_GROUP_CONFIG_SOURCES` (keyed on the R1 suffix, matching the reader).
  `build_network_level` is the odd one: `GET /wifiNetworks/{id}` is a
  POLYMORPHIC base (id/name/type + a discriminator, only 3 fields on its own),
  and the settable fields live in the six per-type SUBTYPES (PSK, AAA, Guest,
  Hotspot 2.0, Open, DPSK) that `allOf`-reference the base. The spec ships no
  discriminator `mapping`, so the builder finds the subtypes by scanning
  `components.schemas` for that allOf-reference and UNIONS their fields under the
  single endpoint `wifiNetworks` — don't expect `_endpoint_schema` to reach
  them. A baseline file written BEFORE the level dimension existed is flat
  `values`/`notApplicable` at the top level; `Baseline._read_levels` reads it AS
  the venue level, so no mounted org file needs migrating. `ruckus.json` is
  migrated in-repo to the `levels` shape.

  **The AP-group and network comparisons are surfaced by `config/detail`, not
  the report.** `shape.config_detail` flattens each AP group's live config
  (`_apgroup_categories`, `level="apgroup"`) and each activated NETWORK's config
  (`_network_categories`, `level="network"`) into comparable rows, and stamps
  `apgroupBaselines`/`networkBaselines` (each a `baselines.describe(level)`) on
  the payload, so the frontend renders the same org/RUCKUS columns the venue
  Config tab uses (`ConfigRows`). Each shows its columns only when that level has
  a recommendation to compare against; otherwise the compact tree stays. Network
  config is one R1 call per network (`fetch.network_config`, `GET
  /wifiNetworks/{id}`), keyed off the venue's `venue_activations`, and CAPPED at
  `fetch.NETWORK_CONFIG_LIMIT` exactly like the per-AP reads — and it can carry
  guest-portal secrets, which the route's `scrub_report` covers. The editor
  (`AdminBaseline.tsx`) has a LEVEL SWITCHER that auto-shows any level the
  catalogue has fields for (Venue / AP group / Network): one document, edited a
  level at a time, but EVERY level is sent on save — a body carrying only the
  level on screen would delete the others, which is the whole reason
  `full()`/`save()` round-trip all levels.

  **The network level has GROUPS with per-group recommendations, plus display
  auto-clustering.** An MDU runs hundreds of per-unit SSIDs identical apart from
  name/VLAN, and a few genuinely distinct ones. Two mechanisms, kept apart:
  - **Groups** (`baselines.networkGroups`, ORG only) are the admin's intentional
    buckets. Each has a `match` rule — `{by:"name",pattern}` glob, `{by:"type"}`,
    or `{by:"ids"}` (which also pins one SSID out) — and its own `values`/
    `notApplicable` that OVERRIDE the network default PER KEY (`lookup(key,
    "network", group)`); a key the group is silent on inherits the default. The
    FIRST matching group wins, so order is precedence. Stored, edited in the
    Network tab's bucket bar. RUCKUS is never grouped — its guidance is generic.
  - **Auto-clustering** (`shape._network_fingerprint`) is DISPLAY ONLY and
    stored nowhere. `config_detail` collapses networks sharing a (group,
    fingerprint) into one representative row with a member list and a `varies`
    summary; the fingerprint ignores per-instance fields (name/ssid/id/
    description and anything matching vlan/dpsk/passphrase), so per-unit SSIDs
    fold together while a distinct SSID stands alone. `networkShown` counts
    SSIDs, `networkClusters` the collapsed rows. It decides how the tab GROUPS
    networks, never what they are compared against — that is the baseline's job.

  **The org baseline has THREE states per field, and PRISM writes it now.**
  `api/baselines.py` + `api/routers/baseline_router.py` + the admin editor
  (`src/pages/AdminBaseline.tsx`, the "Baselines" chip). A field is in `values`
  (a recommended value, compared, may mismatch), in `notApplicable` (reviewed,
  deliberately no recommendation — shown "—", NEVER a mismatch), or in neither
  (unreviewed, no column). N.A. and unreviewed look identical to a reader but
  are different to the admin maintaining the baseline, which is the whole reason
  the third state exists — do not collapse them. `lookup` returns
  `baselines.NOT_APPLICABLE` for the N.A. case and `shape._config_row` turns
  that into a cell with `notApplicable: True` and NO `matches` key. The screen
  renderer keys a mismatch off `matches === false` for exactly this reason — a
  cell with no `matches` (N.A. or absent) must never count as differing. RUCKUS
  has no N.A. concept and is never written: it is read-only reference from the
  repo. The editor's field CATALOGUE is the static committed
  `field_catalogue.json` (see above), so it shows every settable field without
  loading a venue. The save is a whole-document replace, so the frontend seeds
  the working copy from the ENTIRE stored baseline — every level — and overlays
  only the edits, so saving from one level (or one venue's visible fields) never
  deletes recommendations set at another.

  **The config comparison table (org/RUCKUS columns) is screen-only.** The PDF
  renders `config.venue-summary` but not `config.categories`, so the
  `notApplicable` cell shape never reaches the template. If the PDF ever grows
  the comparison table, it has to handle an org cell with `notApplicable` and no
  `matches`.

- **R1 returns live credentials in ordinary config responses.** Observed on a
  live tenant, unmarked and with no opt-out:

      GET /venues/{id}/switchSettings  -> switchLoginPassword
      GET /venues/{id}/aps/{serial}    -> loginPassword
      GET /venues/{id}/wifiSettings    -> apPassword

  The third was found by the scrubber itself, after the Config tab started
  reading `wifiSettings` for its other nineteen keys — which is exactly the
  case the backstop exists for, and the reason its warning is worth reading.

  Those are working admin passwords for a customer's switches and APs. Any
  report carrying one puts it in a JSON response, in a PDF that gets emailed
  around, and in a browser cache — for a tool built to be handed to an install
  crew. **`api/scrub.py` runs over every report inside `redact.redact`**,
  unconditionally and regardless of role: no role here is entitled to a
  customer's switch password, so this is not part of the visibility policy.

  It is a BACKSTOP, not the control. The shapers allowlist what they emit; the
  scrubber catches the next person who passes a config dict through without
  reading every key, and R1 adding a field to an endpoint PRISM already reads.
  **If a config block exists only to be scrubbed, do not fetch it at all.**

  **Matching is tokenised, and that was learned the hard way.** The first
  version used a bare substring list including "psk" — which matched `dpsk`,
  redacted the entire DPSK card and made the PDF fail to render. Compound terms
  ("password", "sessionkey") match anywhere in the flattened key because
  `switchLoginPassword` buries the word; short terms ("psk", "token") match
  only as whole camelCase tokens. A false positive here is not a safe trade:
  it deletes real content silently.

- **The punch list** — `api/services/prism/punchlist.py`, its own tab, leftmost
  and the one a venue lands on. It ADDS NO DATA: every task is a finding
  `checks.py` already produced or an alarm R1 already raised, re-cut by TRADE
  instead of by subsystem. A port error and a mesh fallback are the same visit
  with the same ladder; a firmware mismatch is a different person who is
  probably not on site. If a task is wrong, the bug is in the check.

  **The PDF must not print the same finding twice.** On screen the Punch list
  and Overview tabs are separate places a reader chooses between, and repeating
  findings across them costs nothing. In one linear document it is the same
  warnings again three pages later, and a reader who has to work out whether
  the second list is new information stops trusting both. So in the template
  `punchlist_shown` gates three things: the actionable findings loop collapses
  to "Checks that passed", the skipped list drops (the punch list carries it),
  and the standalone alarms table goes entirely. Every guard has a
  `not punchlist_shown` fallback — hiding the punch list by policy must not
  take the findings and alarms with it, and there is no test for that, so
  check it by hand if you touch those guards.

  **`redact.py` REBUILDS it rather than filtering it.** The punch list is
  derived from `verification` and `incidents`, so after those are filtered it
  is regenerated from the redacted copies. Filtering it separately would be a
  second implementation of the same rule, and the failure mode is a task
  naming a finding the reader is no longer shown — precisely the leak the
  whole design exists to prevent. The rebuild is skipped when the punch list
  is itself hidden, or it would refill the path that was just emptied.

  Passes are counted, not listed. Skipped checks ARE listed, separately: on an
  install "could not be checked" usually means a prerequisite is missing, and
  reading it as a pass is how a venue gets signed off half-done.

  A check missing from `CHECK_CATEGORY` falls into "Devices not up" — over-
  reported rather than filed where nobody looks — and
  `test_every_check_has_a_category` stops that becoming normal.

  **No history, and that is a design boundary, not an oversight.** There is no
  "fixed since yesterday" and no ticking items off, because PRISM stores
  nothing. Making the list stateful means giving PRISM somewhere to write, which
  is a decision about the whole tool. The honest workaround is exporting the
  PDF at the end of each visit.

- **Identity trace** — `api/services/prism/trace.py`, route
  `/prism/{cid}/identity/trace`, the "Trace identities" button at the bottom of
  the Identity tab. Follows every DPSK username → the policy its username
  regex selects (in priority order) → that policy's SSID regex → the network →
  activated here? → AP groups → APs. Built for the per-unit MDU pattern (one
  policy per resident, conditions `^username$` and `^SSID$`); it also reads a
  tiered set correctly (a handful of suffix policies, no SSID condition).

  **Admin-only, and that is the control.** It names residents' usernames,
  which `shape._dpsk_safe` refuses to put in a report. `require_admin` gates
  the route; it is never in `build_report`, the PDF, or a section id. Widening
  it to users is a policy decision, not a visibility toggle.

  **The regex is checked against the DPSK PASSPHRASE's `username`, not the
  identity's `name`.** They differ for some rows on about half the tenants
  probed (2026-09-22). So `fetch.dpsk_usernames` reads the passphrase rows —
  which carry the passphrase — and reduces each to `{id, username,
  identityGroupId, identityId}` inside the function. Do not widen that
  allowlist. `fetch.identity_details` does the same to the Identity DTO (which
  also carries the passphrase, email and phone): `{id, name, description,
  dpskGuid}` only, for the trace's identity name and description columns.

  Conditions are `GET /policyTemplates/{t}/policies/{p}/conditions`, one per
  policy, template from `policyType` (DPSK → 100, verified live). The machine
  names to match on are `attributeTextMatch` `Dpsk_Username` and `SSID`; ids
  are template-specific. ~9ms each effective at 24 workers; a 569-resident
  venue traces in ~10s. Capped at `fetch.POLICY_CONDITION_LIMIT`.

  **VLAN is resolved passphrase → identity → network default** (the venue
  activation's override, else the network's own VLAN), per the operator. A
  device record has NO VLAN field in the spec, so devices are counted by the
  VLAN their passphrase resolves to, per last-connected network. Device lists
  live on the PASSPHRASE — `identity.devices` is empty and `deviceCount` 0 on
  every identity seen — and each device carries `devicePassphrase`, so only a
  count per network is kept. `online` is always null and `deviceConnectivity`
  always "CONNECTED", so no online/offline claim is made. `passphraseVlan` is
  in `scrub.SAFE_KEYS`; without it the compound "passphrase" rule blanks it.

  **A user no policy selects gets THEIR network's default, never the pool's.**
  On a per-unit venue the pool backs hundreds of SSIDs, and unioning their
  defaults put 280 VLANs on one row. `their_networks` uses, in order: the
  networks their devices last connected on, the SSID of the policy named for
  them, the pool's only network here — else "could not be determined". A
  reject-by-default pool's unmatched users get no VLAN at all.

  **`/policyTemplates/policies/query` must be walked SORTED** (`sortField:
  id`; the GET it replaced took `sort=id,asc`).
  Unsorted, its order shifts between page requests under load: one run in
  three returned 2,456 rows but 2,076 unique ids, and the dedupe silently
  dropped a page. It read as a per-unit set "losing" half its policies between
  traces, and as phantom policy-chain links in the report. The walk is checked
  against `paging.totalCount`.

  A miss is split on the pool's `policyDefaultAccess`: accept (351/357 pools
  live) → warning "falls through to default"; reject → error. A regex Python
  cannot compile is "unverified", never a verdict — R1's is Java's.

- **Mesh fallback, uptime and tags on APs** — `meshRole`, `uptime` and `tags`
  were fetched and shaped from the beginning and rendered nowhere. A meshing AP
  is the install defect that passes every other check in the report: online,
  provisioned, broadcasting, serving clients, with a dead cable behind it.

  `shape._is_meshing` is deliberately conservative — only values that clearly
  mean meshing count, and an unrecognised `meshRole` is treated as wired. The
  live tenant only ever returns `DISABLED`, so the rest of the vocabulary is
  inferred, and the cost of a false positive is a crew pulling a good cable.

  **`uptime` is assumed to be SECONDS.** R1 does not label the unit. Live
  values cluster at 1.9M–6.5M, which is 22–75 days and plausible for a settled
  fleet; read as milliseconds the same numbers are 30 minutes to 2 hours, which
  no mixed fleet clusters into. If every AP starts reporting "32 minutes", this
  is the assumption to revisit.

  `check_ap_uptime` is RELATIVE, not absolute, and that is the point: during an
  install every AP has just booted, so an absolute threshold would fire on
  every AP on the day the report is most likely to be run. Comparing each AP
  against the venue median keeps it silent through commissioning and only
  speaks once there is a settled fleet for an outlier to stand out from.

- **RUCKUS ONE alarms** — `fetch.incidents` / `shape.incident_card`, shown on
  Overview beside Verification. `POST /alarms/query` (read-only), filtered by
  `filters.venueId`, which genuinely scopes — a 16-alarm tenant cut to the 4
  belonging to one venue. Verified live 2026-08-28.

  **The endpoint was found by probing, not documentation.** Everything obvious
  404s: `/incidents`, `/incidents/query`, `/venues/{id}/incidents`,
  `/aiOps/incidents`, `/events`, `/alarms`. `/events/query` DOES exist but
  returned `EVENT-10002` on every attempt, so it is not used. `/alarms/query`
  is the one that works.

  Field names were established the same way: the endpoint echoes back a
  `fields` list containing only the names it recognises, so offering it a wide
  set and reading the reply enumerates the schema. Valid: `id`, `name`,
  `message`, `reason`, `severity`, `entityType`, `entityId`, `serialNumber`,
  `apMac`, `model`, `venueId`, `tenantId`, `startTime`. Notably absent —
  **no status, no clearedTime, no acknowledged flag.** This is the ACTIVE
  alarm list and nothing more; do not build a history or "recently cleared"
  view on it without re-probing first.

  `message` is a JSON *string* wrapping a template with `@@apName` style
  placeholders that the R1 console substitutes from its own context. Left
  alone they render literally. `_alarm_text` unwraps and substitutes them from
  the AP and switch names the report already holds, falling back to the
  serial. **No placeholder may reach the UI** — there is a test for it.

  `startTime` is epoch milliseconds and arrives as an int *and* as a float
  (`1785702964230.0`), hence the `int()` in `_epoch_ms_iso`.

  `entityType` includes `EDGE`. PRISM has no Edge inventory, so those alarms
  name a bare serial — honest, and the reason the fallback exists.

  Kept separate from `verification` on purpose: that is PRISM's opinion about
  whether the install looks finished, this is the platform's about whether the
  venue is healthy now. They disagree usefully and merging them would lose that.

- **Wired clients** — `api/services/prism/{fetch,collect,shape}.py`,
  `api/reports/prism.py`, the PDF template and `PRISM.tsx`. PRISM read wireless
  clients only: `/venues/aps/clients/query` is AP-scoped despite its service
  being named for both, so a report could see every association and nothing
  plugged into a wall. `fetch.wired_clients` adds the switch MAC table
  (`POST /venues/switches/clients/query` — read-only, a `*/query` path), which
  `r1api` already implemented and nothing used.

  **A ROW IS A LEARNED MAC, NOT A CLIENT.** An AP's uplink port has learned
  every wireless client behind it, the APs and switches are in the table as
  addresses themselves, and a port feeding another switch has learned
  everything behind that. `len(rows)` would therefore be several times the
  number of things plugged in, and would move when someone joined the Wi-Fi.
  `shape.wired_client_card` classifies instead, using the LLDP AP-to-port join
  and the AP/switch MACs the report already holds, and publishes the excluded
  counts so the three figures reconcile in public. The third class — an
  unmanaged switch downstream — is NOT separable and is left in; it shows up as
  a port with an implausible address count, which is what `topPorts` is for.

  `clientIpv4Addr` is the only MAC->IP binding R1 offers (no ARP endpoint) and
  its coverage runs from about a third to most of the table, so the card
  reports the count rather than treating a blank as "no IP".

- **Wired and PoE are separate tabs** — they were one "Wired & PoE" tab.

      Wired   port tiles, wired clients, link speeds, port errors, VLANs
      PoE     capacity/allocated/drawn tiles, budget per switch,
              PoE standard in use, APs on switch ports

  The split is by question, not by cable: Wired is "what is on the wire and is
  it healthy", PoE is "is there enough power and who is drawing it". Port
  health briefly sat on the PoE tab and moved back — it is not a power
  question, and `poe.summary` lost its "Ports up" tile for the same reason.
  Section ids are
  `<tab>.<thing>` and the test enforces it, so every PoE section had to be
  renamed; `visibility.RENAMED` migrates a stored policy so a section an admin
  had hidden does not silently become visible. **Add an entry there whenever
  you rename a section id** — the failure otherwise lands at the next report,
  not at the rename, and nobody connects the two. A section that is *deleted*
  belongs nowhere in that map; it should drop, and it does.

  "Biggest PoE draws" was removed outright. `poe.topConsumers` is still shaped
  and still in the payload, now owned by no section — harmless, and cheaper
  than another divergence in `shape.py` to delete it.

- **Channel plan by width** — `api/services/prism/shape.py` (`radio_card`) and
  `src/pages/PRISM.tsx`. The band tallies counted channels and widths
  independently, which cannot answer "which channels at which width" — and on a
  band running more than one width those are different questions, since a
  40 MHz and a 20 MHz radio on the same channel number are not co-channel in
  the way a flat list implies. `byWidth` adds the join; `channels` and `widths`
  are untouched, because the spectrum chart and the checks read those. The card
  renders buckets only when a band has more than one width, so the ordinary
  single-width site looks exactly as it did.

  A radio with a channel but no readable width gets its own bucket rather than
  being folded into 20 MHz — do not "fix" that by reaching for `_width_mhz`,
  which falls back to 20 by design for the spectrum chart and would file
  unknown-width radios under a width they may not be on. The buckets are meant
  to sum to the band's radio count.

  The width label is also now built from the digits rather than interpolated
  around R1's raw `channelBandwidth`, which rendered "20MHz MHz" whenever R1
  already carried the unit. Where R1 sends a bare number the output is
  identical, so the change only shows where it was already wrong.

  The PDF does NOT render this list — it draws the spectrum chart from
  `radios.plan` instead — so this divergence is screen-only.

- **Section visibility markup** — `src/pages/PRISM.tsx` and
  `api/templates/reports/prism.html`. Both carry section ids: `Card` takes an
  `id` and returns null when hidden, non-card blocks are wrapped in `Section`,
  and the template guards blocks with `{% if visible('...') %}` /
  `{% if visible_tab('...') %}`.

  The guards are COSMETIC. `redact.py` has already emptied the data, so a guard
  that was forgotten leaves an empty table rather than a leak. What they buy is
  the difference between "there are none" and "you are not shown these".

  `visible`/`visible_tab` are injected at `template.render()` in `prism_router`
  rather than added to `build_context`. That began as a way to leave
  `api/reports/prism.py` untouched; it is worth keeping anyway, because the
  guards are a rendering concern and the context builder has no other reason
  to know a policy exists.

  **A hideable COLUMN is guarded on both renderers, and the PDF does it
  server-side.** `redact._blank_column` empties the field in every row, so a
  missed guard leaks an empty column, not values — same guarantee as the
  section guards. On screen (`PRISM.tsx`) the column reads `useVisible('<column
  id>')` and drops both the `<th>` and the `<td>`. The PDF cannot: `prism.py`
  builds `wireless_table` as POSITIONAL column/row lists, so `_wireless_table`
  takes `show_vlan` (read off the redacted report's `visibility.hidden` stamp)
  and omits the VLAN column from both the header list and every row. The column
  id `wireless.ssids.col.vlan` therefore never appears as a `visible(...)` guard
  in the template — do not add one and expect `test_template_guards_are_known`
  to accept it; that test only knows section ids.

- **`break-words` on the `Finding` body** — a finding can carry an unbreakable
  token in its title *and* in its summary; an R1 alarm names its device in
  both, and a RUCKUS Edge serial is 34 characters with no break opportunity.
  `overflow-wrap` inherits, so the class sits on the container that wraps
  title, summary and detail — fixing only the title left the summary widening
  the card. Found by the 320px check below, which is the only way it shows.

- **`min-w-0` on flex and grid children** — `src/pages/PRISM.tsx`, in `Card`,
  `MiniTable`, `BarList`, `Meter`, the venue card and the external-address row.
  A flex or grid item defaults to `min-width: auto`, so it will not shrink
  below its content's minimum. Anything with `truncate` (`white-space: nowrap`)
  or an unbreakable token — an IPv6 literal, a long address — therefore widened
  its column instead of ellipsing, and the page scrolled sideways on a phone.
  Note that a scroll container only gets an automatic minimum of zero when it
  is *itself* a flex or grid item: `MiniTable`'s `overflow-auto` wrapper is a
  plain block, so the fix had to go on the `Card` around it.

  **If you add a grid or flex layout here, put `min-w-0` on the children.** The
  overflow is invisible on a desktop viewport and only shows up on a phone.
  `docker compose exec` a headless browser and check `scrollWidth` at 320px.

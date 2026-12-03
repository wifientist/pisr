"""
The catalogue of report sections that an admin can show or hide.

WHY THIS FILE EXISTS. PRISM renders the same report twice — once as React in
`src/pages/PRISM.tsx` and once as HTML-for-print in
`api/templates/reports/prism.html` — and the two are meant to be the same
picture. Hiding a card by editing markup means editing both, remembering both,
and getting them to agree forever. They already drifted once (the spectrum
chart's paint order, noted in CLAUDE.md), and that was a bug nobody could see
without opening a PDF.

So visibility is not a property of markup. It is a property of DATA. Each
section below names the paths of the report payload it owns, and `redact.py`
empties those paths before the report leaves the process. Both renderers then
draw what they are given and neither needs to know a policy exists. The PDF
route re-polls through the same `build_report`, so it is covered by the same
one filter — which is the whole reason for doing it this way rather than
guarding markup.

The markup guards in both renderers are still there, but they are cosmetic:
they remove the empty container that would otherwise say "no rows". The filter
is the enforcement. If you are ever deciding which to trust, trust this file.

EMPTIED, NOT DELETED. A hidden path is replaced by an empty value of the same
type — `[]` for a list, `{}` for a dict, `0`/None for a scalar — never removed.
Deleting keys would mean every `.length`, `.map` and `|length` downstream in
two languages has to be defensive about a key that is normally always present,
and the first one that is not defensive is a blank page rather than a hidden
card.

CHECKS ARE CROSS-CUTTING, which is the trap. Findings are computed from the
whole report, so hiding the PoE cards while leaving the Verification card alone
still announces "switch-3 is at 94% of its PoE budget". Every section therefore
also names the check ids it owns, and `redact.py` drops those findings and
recomputes the tallies. A check id that appears in no section here is never
hidden — see DEFAULTS below.

DEFAULTS ARE OPEN. A section nobody has hidden is visible, and an id that does
not appear in a policy is visible. That matches what this feature is for —
reducing clutter for the ordinary reader, not keeping secrets — and it means
adding a card is never silently blocked on an admin remembering to reveal it.
If a genuinely need-to-know section ever arrives, it needs a deny-by-default
flag here and a deliberate decision, not a quiet reuse of this one.

KEEPING THIS HONEST. The ids below are typed by hand into two other files.
`api/tests/test_sections.py` asserts that every id here appears in both, and
that neither file guards on an id this catalogue does not know. That test is
the only thing standing between this design and the drift it was built to
avoid; do not skip it when adding a section.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Tuple


@dataclass(frozen=True)
class Column:
    """
    A single COLUMN inside a table, hideable on its own.

    The finest grain of the visibility model: hide a column WITHIN a table the
    reader otherwise sees — the VLAN column of the SSID table, say — rather than
    the whole table. `path` names the list in the report payload and `field` the
    per-row key to blank; `redact._blank_column` empties that field in every row
    while leaving the rest of the table intact.

    `id` is `<section>.col.<name>`, so it never collides with a section id or a
    check finding id, and the one `hidden` list can hold all three kinds.
    """

    id: str
    label: str
    path: str      # dotted path to the list of rows
    field: str     # the per-row key to blank when this column is hidden


@dataclass(frozen=True)
class Group:
    """
    A named bundle of element ids an admin thinks of as ONE switch.

    Some concepts are not one section: VLANs show up as a whole table on the
    Wired tab, as a column of the SSID table, and as a raw config category —
    three ids in three tabs. An admin who wants "no VLAN information for users"
    should not have to hunt down all three. A group's single toggle hides or
    shows every id it names.

    A group holds NO state of its own and is NOT an id the policy stores — it is
    a convenience over the same flat `hidden` list, so the per-element toggles
    and the group toggle are always consistent (the group is "on" exactly when
    all its ids are hidden). Every id it names is a real section, check, or
    column id; a test enforces that so a group can never gesture at nothing.
    """

    id: str
    label: str
    hint: str = ""
    ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Section:
    """
    One hideable piece of the report.

    `id`     stable, dotted, `<tab>.<thing>`. It is written into PRISM.tsx and
             prism.html verbatim, and stored in the policy file, so renaming one
             is a migration, not an edit.
    `paths`  dotted paths into the report payload this section OWNS. Owning
             means: if this section is hidden, this data does not leave the
             process. A path may be owned by exactly one section — the test
             enforces it — because two owners means hiding either one empties
             data the other still renders.
    `checks` finding ids (from `checks.py`'s `_finding(check_id, ...)`) whose
             results only make sense alongside this section.
    """

    id: str
    label: str
    tab: str
    hint: str = ""
    paths: Tuple[str, ...] = ()
    checks: Tuple[str, ...] = ()
    # Columns inside this section's table(s) that can be hidden on their own,
    # without hiding the table. Empty for most sections.
    columns: Tuple["Column", ...] = ()


# Tab order matches the tab bar in PRISM.tsx. The admin portal groups by this,
# and a tab whose every section is hidden is dropped from the bar entirely —
# an empty tab is worse than a missing one.
TABS: List[Tuple[str, str]] = [
    ("punchlist", "Punch list"),
    ("overview", "Overview"),
    ("config", "Config"),
    ("wireless", "Wireless"),
    ("wired", "Wired"),
    ("poe", "PoE"),
    ("addressing", "Addressing"),
    ("identity", "Identity & Policy"),
    ("devices", "Devices"),
    ("report", "Whole report"),
]


SECTIONS: Tuple[Section, ...] = (
    # ── Punch list ───────────────────────────────────────────────────
    #
    # A re-cut of findings and alarms by trade, for the crew finishing the
    # site. It adds no data of its own, so hiding it hides a VIEW — the
    # underlying findings are still on Overview unless those are hidden too.
    Section(
        id="punchlist.summary",
        label="Punch list headline tiles",
        tab="punchlist",
        hint="Outstanding tasks by severity, and how many devices to visit.",
    ),
    Section(
        id="punchlist.tasks",
        label="Punch list",
        tab="punchlist",
        hint="Every outstanding finding and alarm, grouped by who fixes it.",
        paths=("punchlist",),
    ),

    # ── Overview ─────────────────────────────────────────────────────
    Section(
        id="overview.summary",
        label="Headline tiles",
        tab="overview",
        hint="APs online, switches online, SSIDs, clients, PoE allocated.",
        # No paths: every tile is read from data another section owns, so
        # emptying anything here would blank a card somebody else is showing.
        # Markup-guarded only, and that is correct for a derived summary.
        checks=("clients-present",),
    ),
    Section(
        id="overview.verification",
        label="Verification & findings",
        tab="overview",
        hint="Every check PRISM ran, and what it found. Hiding this hides the "
             "findings section of the PDF too.",
        paths=("verification",),
    ),
    Section(
        id="overview.incidents",
        label="RUCKUS ONE alarms",
        tab="overview",
        hint="What R1 is raising about this venue right now — its opinion, "
             "separate from PRISM's own checks.",
        paths=("incidents",),
    ),
    Section(
        id="overview.access-points",
        label="Access point inventory",
        tab="overview",
        hint="Status donut, models and firmware.",
        paths=("inventory.aps",),
        checks=("aps-online", "aps-provisioned", "ap-firmware"),
    ),
    Section(
        id="overview.switches",
        label="Switch inventory",
        tab="overview",
        hint="Status donut, models and firmware.",
        paths=("inventory.switches",),
        checks=("switches-online", "switch-firmware", "switch-config-sync"),
    ),
    Section(
        id="config.venue-summary",
        label="Venue configuration",
        tab="config",
        hint="Management VLAN, mesh, and the radio defaults the venue asks for.",
        paths=("venue.managementVlan", "venue.mesh", "venue.meshEnabled",
               "venue.meshZeroTouch", "venue.radio"),
        checks=("mgmt-vlan",),
    ),
    Section(
        id="overview.property",
        label="MDU property features",
        tab="overview",
        hint="Unit counts, residents and communication settings.",
        paths=("venue.property", "venue.isProperty"),
    ),

    # ── Config ───────────────────────────────────────────────────────
    #
    # One section per R1 ENDPOINT, which sounds like a leaky abstraction and is
    # the point: a settings dump has no natural taxonomy, R1's own console
    # groups these differently again, and a third grouping invented here would
    # leave a reader unable to map the tab onto either. Grouping by what was
    # pulled also makes each category a unit an admin can hide.
    Section(
        id="config.venue", label="Venue object", tab="config",
        hint="GET /venues/{id} — the venue record itself.",
    ),
    Section(
        id="config.radio", label="Radio settings", tab="config",
        hint="GET /venues/{id}/apRadioSettings — channel method, width, power, "
             "permitted channels.",
    ),
    Section(
        id="config.mesh", label="Mesh settings", tab="config",
        hint="GET /venues/{id}/apMeshSettings",
    ),
    Section(
        id="config.mgmt-vlan", label="AP management VLAN (raw)", tab="config",
        hint="GET /venues/{id}/apManagementTrafficVlanSettings",
    ),
    Section(
        id="config.load-balancing", label="Load balancing & steering", tab="config",
        hint="GET /venues/{id}/apLoadBalancingSettings — band balancing, client "
             "steering, sticky-client thresholds.",
    ),
    Section(
        id="config.available-channels", label="Available channels", tab="config",
        hint="GET /venues/{id}/wifiAvailableChannels — what the regulatory "
             "domain and AFC permit, per band and width.",
    ),
    Section(
        id="config.client-admission", label="Client admission control", tab="config",
        hint="GET /venues/{id}/apClientAdmissionControlSettings",
    ),
    Section(
        id="config.directed-multicast", label="Directed multicast", tab="config",
        hint="GET /venues/{id}/apDirectedMulticastSettings",
    ),
    Section(
        id="config.smart-monitor", label="Smart monitor", tab="config",
        hint="GET /venues/{id}/apSmartMonitorSettings",
    ),
    Section(
        id="config.band-mode", label="Model band mode", tab="config",
        hint="GET /venues/{id}/apModelBandModeSettings",
    ),
    Section(
        id="config.lan-ports", label="LAN port settings", tab="config",
        hint="POST /ethernetPortProfiles/query — per AP MODEL, the ports a "
             "non-default profile is applied to at this venue.",
    ),
    Section(
        id="config.model-capabilities",
        label="AP model capabilities & antenna defaults", tab="config",
        hint="GET /venues/{id}/apModelCapabilities — includes external-antenna "
             "gain and per-band enable. There is no separate antenna endpoint.",
    ),
    Section(
        id="config.models", label="AP models in use", tab="config",
        hint="Read off the venue's AP list.",
    ),
    Section(
        id="config.aaa", label="AAA / CLI authentication", tab="config",
        hint="GET /venues/{id}/aaaSettings",
    ),
    Section(
        id="config.dos-protection", label="DoS protection", tab="config",
        hint="GET /venues/{id}/apDosProtectionSettings",
    ),
    Section(
        id="config.rogue-ap", label="Rogue AP detection", tab="config",
        hint="POST /venues/query — the venue row's rogueDetection.",
    ),
    Section(
        id="config.syslog", label="Syslog", tab="config",
        hint="POST /venues/query — the venue row's syslogServer.",
    ),
    Section(
        id="config.snmp", label="AP SNMP agent", tab="config",
        hint="POST /snmpAgentProfiles/query — the profiles applied here, by "
             "name only.",
    ),
    Section(
        id="config.led", label="AP LEDs", tab="config",
        hint="GET /venues/{id}/apModelLedSettings — per AP model.",
    ),
    Section(
        id="config.bss-coloring", label="BSS coloring", tab="config",
        hint="GET /venues/{id}/apBssColoringSettings",
    ),
    Section(
        id="config.cellular", label="Cellular", tab="config",
        hint="GET /venues/{id}/apCellularSettings",
    ),
    Section(
        id="config.antenna-type", label="Antenna type", tab="config",
        hint="GET /venues/{id}/apModelAntennaTypeSettings — per AP model.",
    ),
    Section(
        id="config.external-antenna", label="External antenna", tab="config",
        hint="GET /venues/{id}/apModelExternalAntennaSettings — per-band enable "
             "and gain, per model. Mostly an outdoor concern.",
    ),
    Section(
        id="config.mdns-fencing", label="mDNS fencing", tab="config",
        hint="GET /venues/{id}/apMulticastDnsFencingSettings",
    ),
    Section(
        id="config.radius-options", label="RADIUS options", tab="config",
        hint="GET /venues/{id}/apRadiusOptions — called-station and NAS id "
             "formats.",
    ),
    Section(
        id="config.reboot-timeout", label="Auto-reboot timers", tab="config",
        hint="GET /venues/{id}/apRebootTimeoutSettings",
    ),
    Section(
        id="config.tls-key", label="TLS enhanced key", tab="config",
        hint="GET /venues/{id}/apTlsKeyEnhancedSettings",
    ),
    Section(
        id="config.usb-ports", label="USB ports", tab="config",
        hint="GET /venues/{id}/apModelUsbPortSettings — per AP model.",
    ),
    Section(
        id="config.rogue-policy", label="Rogue policy", tab="config",
        hint="GET /venues/{id}/roguePolicySettings",
    ),
    Section(
        id="config.syslog-profile", label="Syslog server profile", tab="config",
        hint="POST /syslogServerProfiles/query — the profiles applied here.",
    ),
    Section(
        id="config.dhcp-service-profile", label="DHCP service profile",
        tab="config", hint="GET /venues/{id}/dhcpConfigServiceProfiles/{profileId}",
    ),
    Section(
        id="config.radius-profiles", label="RADIUS server profiles", tab="config",
        hint="POST /radiusServerProfiles/query — TENANT-WIDE, not scoped to "
             "this venue. That read returns no shared secrets.",
    ),
    Section(
        id="config.ap-groups", label="AP group settings", tab="config",
        hint="Per group, with the useVenueSettings flags that say whether it "
             "inherits from the venue or overrides it.",
    ),
    Section(
        id="config.ap-overrides", label="Per-AP overrides", tab="config",
        hint="Every AP's own configuration, and which parts of it differ from "
             "what the venue specifies.",
    ),
    Section(
        id="config.networks", label="Wi-Fi network settings", tab="config",
        hint="Each activated network's full configuration, compared against the "
             "network-level recommendations. Loaded on request.",
    ),

    # ── Wireless ─────────────────────────────────────────────────────
    Section(
        id="wireless.ssids",
        label="SSIDs activated on this venue",
        tab="wireless",
        hint="The SSID table, with what each one is actually carrying.",
        paths=("wireless.rows",),
        checks=("ssids-activated", "ssids-carrying", "ssids-broadcasting",
                "ssid-scope", "ssid-vlan-carried"),
        # The VLAN each SSID carries, hideable on its own — VLANs are a subset
        # of this table, and an admin may want the SSID list without exposing
        # the VLAN layout. Hiding it blanks `vlans` in every row; the VLAN
        # table on its own tab is a separate section to hide.
        columns=(Column("wireless.ssids.col.vlan", "VLAN",
                        "wireless.rows", "vlans"),
                 # Tunnel destinations are gateway and Edge addresses — the
                 # kind of thing an admin may want off a crew's copy.
                 Column("wireless.ssids.col.tunnel", "Tunnel",
                        "wireless.rows", "tunnel")),
    ),
    Section(
        id="wireless.clients-by-band",
        label="Clients by band",
        tab="wireless",
        paths=("clients.byBand",),
    ),
    Section(
        id="wireless.signal-quality",
        label="Signal quality",
        tab="wireless",
        hint="RSSI distribution of associated clients.",
        paths=("clients.byRssi",),
    ),
    Section(
        id="wireless.clients-per-ssid",
        label="Clients per SSID",
        tab="wireless",
        paths=("clients.bySsid",),
    ),
    Section(
        id="wireless.connection-health",
        label="Connection health",
        tab="wireless",
        hint="R1's own verdict per client.",
        paths=("clients.byHealth",),
    ),
    Section(
        id="wireless.busiest-aps",
        label="Busiest APs",
        tab="wireless",
        paths=("clients.topAps",),
    ),
    Section(
        id="wireless.channel-plan",
        label="Channel plan",
        tab="wireless",
        hint="The spectrum chart — what the venue asks for against what the "
             "APs landed on.",
        paths=("radios.bands", "radios.plan"),
        checks=("24ghz-channel-plan",),
    ),
    Section(
        id="wireless.ap-groups",
        label="AP groups",
        tab="wireless",
        hint="Groups, their AP counts, and how many SSIDs land on each.",
        paths=("wireless.groups", "wireless.perApGroup"),
        # Only the SSID-limit check. `check_empty_ap_groups` reads AP groups but
        # emits its finding under the id "ssid-scope", which wireless.ssids owns
        # — the function name and the finding id disagree in checks.py, and the
        # finding id is what redact.py filters on. api/tests/test_sections.py is
        # what caught that; do not "fix" it by guessing from the function name.
        checks=("ap-group-ssid-limit",),
    ),
    Section(
        id="wireless.ap-detail",
        label="Every AP, radio by radio",
        tab="wireless",
        hint="Per AP: channel, width and power on each band, clients per band "
             "and how well they are heard, SSIDs on air, uplink and mesh.",
        # No checks: the flags on a row point at things worth a look, and the
        # findings that judge them are owned by the cards that already did.
        paths=("apDetail",),
    ),

    # ── Wired ────────────────────────────────────────────────────────
    #
    # The wire itself: what is plugged in, what the ports are doing, and which
    # VLANs it all lands on. Power lives on its own tab — see below.
    Section(
        id="wired.ports",
        label="Port headline tiles",
        tab="wired",
        hint="Ports up, ports counting errors, addresses learned.",
    ),
    Section(
        id="wired.clients",
        label="Wired clients",
        tab="wired",
        hint="What is plugged in, from the switch MAC table — by switch, VLAN, "
             "device type and port.",
        # The whole card, one section. The wireless charts are hideable
        # individually because they were already separate cards; splitting a
        # new summary five ways would add admin noise for a distinction nobody
        # has asked to make.
        paths=("wiredClients",),
    ),
    Section(
        id="wired.link-speeds",
        label="Link speeds",
        tab="wired",
        hint="What the up ports actually negotiated.",
        paths=("ports.bySpeed", "ports.slowLinks"),
        checks=("port-link-speed",),
    ),
    Section(
        id="wired.port-errors",
        label="Ports counting errors",
        tab="wired",
        hint="Cabling and optics show up here first.",
        paths=("ports.errored",),
        checks=("port-errors",),
    ),
    Section(
        id="wired.vlans",
        label="VLANs seen in this venue",
        tab="wired",
        hint="Where each VLAN is declared against where it appears in traffic.",
        paths=("vlans",),
        checks=("undeclared-vlans",),
    ),
    Section(
        id="wired.port-list",
        label="Every switch port",
        tab="wired",
        hint="The full port inventory — name, state, VLANs, PoE, LLDP neighbour "
             "— filterable to the ports somebody named.",
        # The whole table, one section. It repeats fields the cards above
        # summarise, so hiding it removes the detail, not the headline.
        paths=("ports.list", "ports.named"),
    ),

    # ── PoE ──────────────────────────────────────────────────────────
    Section(
        id="poe.summary",
        label="PoE headline tiles",
        tab="poe",
        hint="Capacity, allocated, drawn. Port counts moved to Wired — they "
             "are not a power question.",
    ),
    Section(
        id="poe.budget",
        label="PoE budget per switch",
        tab="poe",
        paths=("poe.switches",),
        checks=("poe-budget",),
    ),
    Section(
        id="poe.standard",
        label="PoE standard in use",
        tab="poe",
        paths=("poe.byType",),
    ),
    Section(
        id="poe.aps-on-ports",
        label="APs on switch ports",
        tab="poe",
        hint="The LLDP join between an AP and the port powering it.",
        paths=("poe.apsOnPoe",),
        checks=("ap-uplink-speed",),
    ),

    # ── Addressing ───────────────────────────────────────────────────
    Section(
        id="addressing.ap-subnets",
        label="Where the APs landed",
        tab="addressing",
        paths=("addressing.apSubnets", "addressing.apsWithoutIp"),
        checks=("ap-addressing",),
    ),
    Section(
        id="addressing.external",
        label="How the site looks from outside",
        tab="addressing",
        hint="The public address APs egress through.",
        paths=("addressing.external",),
        checks=("external-ip",),
    ),
    Section(
        id="addressing.switch-subnets",
        label="Switch subnets",
        tab="addressing",
        paths=("addressing.switchSubnets",),
    ),
    Section(
        id="addressing.gateways",
        label="Gateways",
        tab="addressing",
        paths=("addressing.gateways",),
    ),
    Section(
        id="addressing.dns",
        label="DNS servers",
        tab="addressing",
        paths=("addressing.dns",),
    ),
    Section(
        id="addressing.dhcp-pools",
        label="DHCP pools",
        tab="addressing",
        hint="R1-managed pools, with how full each one is.",
        paths=("addressing.dhcpPools",),
        checks=("dhcp-pools",),
    ),

    # ── Identity & Policy ────────────────────────────────────────────
    Section(
        id="identity.dpsk-summary",
        label="DPSK summary",
        tab="identity",
        hint="Pool and passphrase counts. Never passphrases themselves.",
        paths=("dpsk.inUse", "dpsk.dpskSsids"),
        checks=("dpsk-in-use",),
    ),
    Section(
        id="identity.dpsk-design",
        label="DPSK design",
        tab="identity",
        hint="Site-wide or per-unit, how pools map to policy sets, and whether each "
             "pool's default access suits the design.",
        paths=("dpsk.design",),
        checks=("dpsk-default-access",),
    ),
    Section(
        id="identity.dpsk-pools",
        label="DPSK pools",
        tab="identity",
        hint="One card per pool, with its identity groups and scope.",
        paths=("dpsk.pools",),
        checks=("dpsk-passphrases",),
    ),
    Section(
        id="identity.other-groups",
        label="Other identity groups",
        tab="identity",
        hint="MAC registration and certificate groups on this property.",
        paths=("dpsk.otherIdentityGroups",),
        checks=("dpsk-identity-groups",),
    ),
    Section(
        id="identity.policy-sets",
        label="Adaptive policy sets",
        tab="identity",
        paths=("policy.sets", "policy.inUse"),
        checks=("policy-chain", "policy-set-empty"),
    ),
    Section(
        id="identity.radius",
        label="RADIUS attribute groups",
        tab="identity",
        paths=("policy.radiusGroups",),
        checks=("radius-group-orphans",),
    ),

    # ── Devices ──────────────────────────────────────────────────────
    Section(
        id="devices.aps",
        label="Access point inventory table",
        tab="devices",
        hint="Full per-AP detail, including addressing and serials.",
        paths=("inventory.rows.aps",),
        checks=("ap-naming", "ap-placement", "ap-mesh-fallback", "ap-uptime",
                "floorplans"),
    ),
    Section(
        id="devices.switches",
        label="Switch inventory table",
        tab="devices",
        hint="Full per-switch detail, including addressing and serials.",
        paths=("inventory.rows.switches",),
    ),

    # ── Whole report ─────────────────────────────────────────────────
    Section(
        id="report.sources",
        label="What PRISM read",
        tab="report",
        hint="The list of read-only R1 endpoints this report came from.",
        paths=("meta.sources",),
    ),
)


BY_ID: Dict[str, Section] = {section.id: section for section in SECTIONS}
IDS: Tuple[str, ...] = tuple(section.id for section in SECTIONS)

# Every finding id any section owns, and every column id any section declares.
# The visibility policy accepts an id if it is a section, a check, or a column —
# one flat `hidden` list, three kinds of thing, no collisions (sections are
# `<tab>.<thing>`, columns are `<section>.col.<name>`, checks are kebab finding
# ids with no dot).
ALL_CHECK_IDS: frozenset = frozenset(c for s in SECTIONS for c in s.checks)

#: EVERY hideable element id — a section, a check, or a column.
#:
#: The denominator of the allow model. A role names the elements it may see and
#: everything else is withheld, so `visibility.hidden_for` is this set minus the
#: role's list. Computed from the catalogue rather than written down, which is
#: what keeps the built-in `admin` role current without anybody editing it: a
#: card added in a release is in here the moment it is in SECTIONS.
ALL_ELEMENT_IDS: frozenset = frozenset(
    [s.id for s in SECTIONS]
    + [c for s in SECTIONS for c in s.checks]
    + [col.id for s in SECTIONS for col in s.columns])
COLUMNS_BY_ID: Dict[str, Column] = {
    col.id: col for s in SECTIONS for col in s.columns}
ALL_COLUMN_IDS: frozenset = frozenset(COLUMNS_BY_ID)

# A small acronym set so a kebab check id reads as a label — "aps-online" ->
# "APs online", not "Aps online". Anything not here is title-cased.
_ACRONYMS = {"ap": "AP", "aps": "APs", "poe": "PoE", "dpsk": "DPSK",
             "ssid": "SSID", "ssids": "SSIDs", "vlan": "VLAN", "vlans": "VLANs",
             "dhcp": "DHCP", "ip": "IP", "radius": "RADIUS", "id": "ID",
             "24ghz": "2.4 GHz", "rf": "RF"}


# Labels that the id cannot produce, because the ID is named for the condition
# being TESTED while the label is read where the check has FAILED.
#
# "aps-online" derives to "APs Online", which in a punch list or a roll-up
# chip reads as good news — the reader sees "APs Online" beside a red count and
# has to work out that it means the opposite. The id stays as it is: it is
# written into stored visibility policies and into the batch record, so
# renaming it is a migration (see visibility.RENAMED) for a wording problem.
#
# Only for ids whose derived label actively misleads. Anything merely terse
# belongs in `_ACRONYMS` or nowhere.
_CHECK_LABELS = {
    "aps-online": "APs offline",
    "switches-online": "Switches offline",
    "dpsk-default-access": "DPSK default access wrong for design",
}


def _check_label(check_id: str) -> str:
    if check_id in _CHECK_LABELS:
        return _CHECK_LABELS[check_id]
    words = check_id.split("-")
    return " ".join(_ACRONYMS.get(w, w.capitalize()) for w in words)


def check_label(check_id: str) -> str:
    """
    A check id as prose, for anything outside this module.

    The batch roll-up (`services/prism/rollup.py`) renders check ids it read
    back off disk, and this is the only place a label for one exists. Public
    so that never becomes a second, drifting copy of `_ACRONYMS`.
    """
    return _check_label(check_id)


def is_known_id(vid: str) -> bool:
    """A section, check, or column id the policy may legitimately carry."""
    return vid in BY_ID or vid in ALL_CHECK_IDS or vid in ALL_COLUMN_IDS


# ── Cross-cutting groups ─────────────────────────────────────────────
#
# See the Group docstring. Currently one — VLANs — because that is the concept
# that genuinely spans tabs. Add another only when an admin would reasonably
# expect a single switch for it; a group per section would just be the tree
# again with more clicks.
GROUPS: Tuple[Group, ...] = (
    Group(
        id="vlan",
        label="VLAN information",
        hint="Every place a VLAN id appears: the VLAN table, the SSID table's "
             "VLAN column, and the raw AP management-VLAN config category.",
        ids=("wired.vlans", "wireless.ssids.col.vlan", "config.mgmt-vlan"),
    ),
)


def groups() -> List[Dict[str, object]]:
    """The cross-cutting group switches, JSON-safe for the portal."""
    return [{"id": g.id, "label": g.label, "hint": g.hint, "ids": list(g.ids)}
            for g in GROUPS]


def columns_for(hidden_ids) -> Tuple[Column, ...]:
    """The columns to blank: those whose own id is hidden. A column is NOT
    implied by hiding its section — hiding the section empties the section's
    own paths; a column is the case where the table stays but a field goes."""
    return tuple(col for vid in hidden_ids
                 if (col := COLUMNS_BY_ID.get(vid)))


def loose_checks_for(hidden_ids) -> frozenset:
    """Check finding ids hidden INDIVIDUALLY (not via their section)."""
    return frozenset(vid for vid in hidden_ids if vid in ALL_CHECK_IDS)


def catalogue() -> List[Dict[str, object]]:
    """
    The catalogue as the admin portal wants it: flat, JSON-safe, tab-ordered.

    Served rather than imported into the bundle. The frontend could hold its
    own copy — it already holds the ids — but then adding a section would be a
    rebuild, and the same reasoning that keeps /api/config a runtime call
    applies here.
    """
    order = {tab: index for index, (tab, _) in enumerate(TABS)}
    labels = dict(TABS)
    rows = sorted(SECTIONS, key=lambda s: (order.get(s.tab, 99), s.id))
    return [{
        "id": section.id,
        "label": section.label,
        "tab": section.tab,
        "tabLabel": labels.get(section.tab, section.tab),
        "hint": section.hint,
        # Shown in the portal so an admin can see what hiding actually removes,
        # rather than trusting a label. "Markup only" is a real answer here and
        # worth saying out loud — those sections are hidden but not withheld.
        "paths": list(section.paths),
        # Checks and columns as their own toggleable elements, so the portal
        # renders a tree: hide the whole section, or expand it and hide one
        # check or one column. Each carries a label so the tree is readable.
        "checks": [{"id": c, "label": _check_label(c)} for c in section.checks],
        "columns": [{"id": col.id, "label": col.label} for col in section.columns],
    } for section in rows]


def paths_for(hidden_ids) -> Tuple[str, ...]:
    """Every report path owned by a hidden section. Unknown ids are ignored."""
    return tuple(path
                 for section_id in hidden_ids
                 if (section := BY_ID.get(section_id))
                 for path in section.paths)


def checks_for(hidden_ids) -> frozenset:
    """Every finding id owned by a hidden section. Unknown ids are ignored."""
    return frozenset(check
                     for section_id in hidden_ids
                     if (section := BY_ID.get(section_id))
                     for check in section.checks)

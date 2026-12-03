"""
PRISM fetch layer — every read PRISM makes against RUCKUS ONE.

READ-ONLY BY CONSTRUCTION. Every function here issues a GET or a `*/query`
POST. Nothing in this module creates, updates, deletes, activates, reboots or
syncs anything, and PRISM never writes to local storage either — a report is
assembled in memory, returned once, and forgotten.

HUMAN-TRIGGERED ONLY. Every function runs once per request. PRISM registers no
scheduled job and starts no background task; there is deliberately nothing here
for a scheduler to call.

All functions are SYNC (the R1 client is `requests`-based). The collector runs
them through `asyncio.to_thread` so a report fans out without blocking the loop.
Each returns a plain value on success and raises nothing the collector cannot
survive — a section that fails is reported as a section that failed, never as an
empty network.
"""

import logging

import scrub
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# AP fields, chosen against a live tenant rather than the DTO: `IP` and `extIp`
# are on the schema but come back empty, while `networkStatus` carries the real
# addressing, `poePortStatus` the uplink link state, and `radioStatuses` the
# SSIDs each radio is beaconing.
AP_FIELDS = [
    "name", "status", "model", "serialNumber", "macAddress",
    "firmwareVersion", "venueId", "apGroupId", "apGroupName", "clientCount",
    "meshRole", "switchSerialNumber", "poePort", "poePortStatus",
    "lastSeenTime", "uptime", "networkStatus", "radioStatuses", "lanPortStatuses",
    "tags", "floorplanId",
    # For the Wireless tab's per-AP table. All three are on ApQueryData in the
    # spec; `meshStatus` carries neighbour lists but only `hopCount` is kept.
    "healthStatus", "afcStatus", "meshStatus",
]

# The subset proven in production elsewhere in this codebase. Used only if the
# list above comes back empty, so one unrecognised field name cannot cost us the
# whole AP section.
AP_FIELDS_SAFE = [
    "name", "status", "model", "networkStatus", "macAddress", "venueName",
    "switchName", "meshRole", "clientCount", "apGroupId", "apGroupName",
    "lanPortStatuses", "tags", "serialNumber", "radioStatuses", "venueId",
    "poePort", "firmwareVersion", "uptime",
]

VENUE_FIELDS = [
    "id", "name", "addressLine", "city", "country", "countryCode",
    "latitude", "longitude", "aggregatedApStatus", "clients", "networks",
    "operationalSwitches", "switchClients", "isApFirmwareUpToDate",
    "currentApFirmwares", "mesh", "dhcp", "rogueDetection", "isEnforced",
    # `tagList`, NOT `tags`. /venues/query accepts `tags`, echoes it back in
    # its `fields` reply and returns it on no row; `tagList` is the field it
    # actually populates. GET /venues, which used to supply the tags, answers
    # 405 since R1 retired it (observed 2026-11-11).
    "tagList",
]

# `venues` and `vlanPool` used to be in this list and are not fields on
# WifiNetworkQueryData — R1 ignores names it does not know rather than
# rejecting the call, so they cost nothing but were never returning anything.
# `description` and `captiveType` only come back when they are set.
NETWORK_FIELDS = [
    "id", "name", "ssid", "description", "nwType", "nwSubType",
    "securityProtocol", "vlan", "captiveType", "apCount", "clientCount",
    # R1's own "tunnelled" flag. Shown, never trusted alone — see the tunnel
    # profile fetches below.
    "tunnelWlanEnable",
]

# /wifiNetworks/query is 1-INDEXED: page 0 and page 1 both return the first
# block and page 2 returns the second (verified against four live tenants).
NETWORK_PAGE_SIZE = 500
NETWORK_PAGE_LIMIT = 40  # 20k networks — a runaway backstop, not an expected bound

# Client fields. SSID, VLAN, AP and RSSI live in nested objects — the flat
# `ssid`/`apName`/`rssi` names return nothing on this endpoint.
CLIENT_FIELDS = [
    "macAddress", "hostname", "ipAddress", "osType", "deviceType", "band",
    "connectedTime", "apInformation", "networkInformation", "signalStatus",
    "radioStatus", "trafficStatus",
]


# ── plumbing ─────────────────────────────────────────────────

def _get(r1, path: str, tenant_id: Optional[str], params: Optional[Dict[str, Any]] = None):
    """GET that adds the MSP tenant override only when the client is MSP-scoped."""
    if r1.ec_type == "MSP" and tenant_id:
        return r1.get(path, params=params, override_tenant_id=tenant_id)
    return r1.get(path, params=params)


def _post(r1, path: str, payload: Dict[str, Any], tenant_id: Optional[str]):
    if r1.ec_type == "MSP" and tenant_id:
        return r1.post(path, payload=payload, override_tenant_id=tenant_id)
    return r1.post(path, payload=payload)


def _json(resp, what: str, default=None):
    """Body of a response, or `default` — a bad body is a missing section, not a crash."""
    if resp is None or not resp.ok:
        code = getattr(resp, "status_code", "no response")
        body = getattr(resp, "text", "")[:200]
        logger.warning("prism: %s -> HTTP %s: %s", what, code, body)
        return default
    try:
        return resp.json()
    except ValueError:
        logger.warning("prism: %s returned non-JSON", what)
        return default


def _rows(payload) -> List[Dict[str, Any]]:
    """
    R1 hands back three different envelopes; treat them all the same.

      * a bare list
      * {data: [...], totalCount: n}          — the /query endpoints
      * {content: [...], totalElements: n}    — Spring Page, used by
        /identityGroups/query and friends. Reading only `data` on those
        returned nothing at all, which looks exactly like "this tenant has no
        identity groups".
    """
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "content"):
            rows = payload.get(key)
            if isinstance(rows, list):
                return rows
    return []


# ── venue-scope reads ────────────────────────────────────────

def venue_rows(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    Every venue in the tenant, enriched with the aggregate counts R1 already
    keeps, tags included (as `tagList`).

    There is no fallback any more. This used to drop back to GET /venues when
    the query came back empty, and read tags from it separately; R1 retired
    that endpoint (405 from 2026-11-11), and because `_json` turns a failure
    into an empty list the tags simply vanished from the picker with nothing
    louder than an info line. One read, and a failure here is a failure.
    """
    body = {"fields": VENUE_FIELDS, "sortField": "name", "sortOrder": "ASC",
            "page": 0, "pageSize": 500}
    return _rows(_json(_post(r1, "/venues/query", body, tenant_id), "/venues/query"))


def venue_detail(r1, tenant_id: Optional[str], venue_id: str) -> Dict[str, Any]:
    return _json(_get(r1, f"/venues/{venue_id}", tenant_id),
                 f"GET /venues/{venue_id}", {}) or {}


def property_config(r1, tenant_id: Optional[str], venue_id: str) -> Optional[Dict[str, Any]]:
    """
    The venue's Property (MDU) configuration, or None when it is not a property.

    A 404 here is a fact about the venue, not a failure: plenty of venues are
    plain venues. The collector reports "not a property" rather than an error.
    """
    resp = _get(r1, f"/venues/{venue_id}/propertyConfigs", tenant_id)
    if resp is not None and resp.status_code == 404:
        return None
    return _json(resp, f"GET /venues/{venue_id}/propertyConfigs")


UNIT_PAGE_SIZE = 200
UNIT_PAGE_LIMIT = 50


def property_units(r1, tenant_id: Optional[str], venue_id: str) -> Dict[str, Any]:
    """
    Aggregate unit facts for a property venue — counts only.

    Two things this had wrong. It read `page.totalElements`, but this is a
    Spring Page and `totalElements` sits at the TOP level, so the unit count
    was always None and the report rendered a property with "? units". And it
    asked for a single row, which cannot say how many units actually have a
    resident assigned — the number that tells you whether a property is
    provisioned or just configured.

    A unit row carries `resident.name`. That is a real person and it is not
    kept: only whether a resident exists is counted. Nothing identifying leaves
    this function.
    """
    total: Optional[int] = None
    by_status: Dict[str, int] = {}
    with_resident = 0
    identities = 0
    seen = 0

    for page in range(UNIT_PAGE_LIMIT):
        payload = _json(_get(r1, f"/venues/{venue_id}/units", tenant_id,
                             params={"page": page, "size": UNIT_PAGE_SIZE}),
                        f"GET /venues/{venue_id}/units page={page}", {}) or {}
        if not isinstance(payload, dict):
            break
        if isinstance(payload.get("totalElements"), int):
            total = payload["totalElements"]
        rows = payload.get("content") or []
        for row in rows:
            seen += 1
            status = str(row.get("status") or "Unknown")
            by_status[status] = by_status.get(status, 0) + 1
            if (row.get("resident") or {}).get("name"):
                with_resident += 1
            identities += int(row.get("identityCount") or 0)
        if not rows or payload.get("last"):
            break

    return {
        "total": total if total is not None else seen,
        "byStatus": [{"label": k, "count": v}
                     for k, v in sorted(by_status.items(), key=lambda kv: -kv[1])],
        "withResident": with_resident,
        "withoutResident": max(0, (total if total is not None else seen) - with_resident),
        "identityCount": identities,
        "complete": total is None or seen >= total,
    }


def ap_management_vlan(r1, tenant_id: Optional[str], venue_id: str) -> Optional[int]:
    body = _json(_get(r1, f"/venues/{venue_id}/apManagementTrafficVlanSettings", tenant_id),
                 "apManagementTrafficVlanSettings", {}) or {}
    vlan = body.get("vlanId") if isinstance(body, dict) else None
    return vlan


def venue_summary(r1, tenant_id: Optional[str], venue_id: str) -> Dict[str, Any]:
    """
    This venue's own row from /venues/query.

    GET /venues/{id} is the venue OBJECT — name, address, description, tags —
    and nothing else. The settings that used to have their own venue endpoints
    and now do not (`rogueApSettings`, `syslogSettings`, the DHCP service
    switch) are summarised on the query row instead, as `rogueDetection`,
    `syslogServer` and `dhcp`. One read, filtered to one id.
    """
    body = {"fields": VENUE_SUMMARY_FIELDS, "filters": {"id": [venue_id]},
            "page": 1, "pageSize": 10}
    for row in _rows(_json(_post(r1, "/venues/query", body, tenant_id),
                           "venue summary", [])):
        if row.get("id") == venue_id:
            return row
    return {}


VENUE_SUMMARY_FIELDS = ["id", "name", "tagList", "rogueDetection", "syslogServer",
                        "dhcp", "mesh"]


# The pool definition PRISM reports. `wifiDhcpPoolUsages`, which RUCKUS names
# as the successor to GET /venues/{id}/dhcpPools, carries only name and usage —
# so the definition is read from the service profile and the usage joined on by
# pool NAME, which is the only key the usage rows carry.
_DHCP_POOL_KEEP = ("id", "name", "description", "subnetAddress", "subnetMask",
                   "startIpAddress", "endIpAddress", "vlanId", "primaryDnsIp",
                   "secondaryDnsIp", "leaseTimeHours", "leaseTimeMinutes")


def dhcp_service(r1, tenant_id: Optional[str], venue_id: str) -> Dict[str, Any]:
    """
    The venue's DHCP service: its pools, and the venue-side settings of the
    profile that defines them. THREE reads, and only one when the venue has no
    DHCP service profile — which is most venues.

      1. POST /dhcpConfigServiceProfiles/query — every profile on the tenant,
         each naming its `venueIds` and carrying full pool definitions. Filtered
         here rather than by R1, so a filter R1 ignores cannot hand back another
         venue's profile.
      2. GET /venues/{id}/dhcpConfigServiceProfiles/{profileId} — which pools
         are ACTIVE here, which APs serve DHCP and in what role.
      3. GET /venues/{id}/wifiDhcpPoolUsages — used/total per pool, by name.

    Replaces GET /venues/{id}/dhcpPools and .../dhcpConfigServiceProfileSettings,
    both deprecated. Returns {"pools": [...], "settings": {...} | None}, where
    `pools` has the same row shape the deprecated endpoint returned, so
    `shape.addressing_card` and `shape.vlan_card` are unchanged.
    """
    profiles = _rows(_json(_post(r1, "/dhcpConfigServiceProfiles/query",
                                 {"page": 1, "pageSize": 500}, tenant_id),
                           "dhcpConfigServiceProfiles/query", []))
    mine = [p for p in profiles if venue_id in (p.get("venueIds") or [])]
    if not mine:
        return {"pools": [], "settings": None}
    if len(mine) > 1:
        # R1 allows one DHCP service profile per venue; more than one means the
        # rows are not what this code assumes, so say so rather than merge.
        logger.warning("prism: %d DHCP service profiles name venue %s; using the first",
                       len(mine), venue_id)
    profile = mine[0]
    pid = profile.get("id")
    venue_side = _json(_get(r1, f"/venues/{venue_id}/dhcpConfigServiceProfiles/{pid}",
                            tenant_id), "venue dhcpConfigServiceProfile", {}) or {}
    usage = _json(_get(r1, f"/venues/{venue_id}/wifiDhcpPoolUsages", tenant_id),
                  "venue wifiDhcpPoolUsages", {})
    usage_rows = (usage.get("wifiDhcpPoolUsages") if isinstance(usage, dict)
                  else usage) or []
    by_name = {u.get("name"): u for u in usage_rows if isinstance(u, dict)}
    active = venue_side.get("activeDhcpPoolNames")
    active = set(active) if isinstance(active, list) else None

    pools = []
    for pool in profile.get("dhcpPools") or []:
        if not isinstance(pool, dict):
            continue
        row = {k: pool.get(k) for k in _DHCP_POOL_KEEP if k in pool}
        used = by_name.get(pool.get("name")) or {}
        row["usedIpCount"] = used.get("usedIpCount")
        row["totalIpCount"] = used.get("totalIpCount")
        # Unknown, not False, when the venue-side read failed: "inactive" is a
        # claim, and a failed read is not evidence for it.
        row["active"] = (pool.get("name") in active) if active is not None else None
        pools.append(row)

    settings = {"serviceProfileId": pid, "serviceName": profile.get("name"),
                **{k: v for k, v in venue_side.items() if k != "activeDhcpPoolNames"},
                "activeDhcpPoolNames": sorted(active) if active is not None else None}
    return {"pools": pools, "settings": settings}


def ap_groups(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    """
    The venue's AP groups: id, name, whether it is the default, and members.

    POST /venues/apGroups/query, filtered to the venue. Replaces the deprecated
    GET /venues/{id}/apGroups, which embedded a full config blob for every AP in
    every group — nothing here read it, and on a per-unit MDU it was the
    heaviest reply in the report. Walked page by page: a per-unit venue can have
    hundreds of groups.
    """
    out: List[Dict[str, Any]] = []
    for page in range(1, AP_GROUP_PAGE_LIMIT + 1):
        body = {"fields": ["id", "name", "isDefault", "apSerialNumbers", "venueId"],
                "filters": {"venueId": [venue_id]}, "sortField": "name",
                "sortOrder": "ASC", "page": page, "pageSize": AP_GROUP_PAGE_SIZE}
        payload = _json(_post(r1, "/venues/apGroups/query", body, tenant_id),
                        f"/venues/apGroups/query page={page}", {}) or {}
        rows = [r for r in _rows(payload) if r.get("venueId") in (None, venue_id)]
        out.extend(rows)
        total = payload.get("totalCount") if isinstance(payload, dict) else None
        if len(_rows(payload)) < AP_GROUP_PAGE_SIZE or (
                isinstance(total, int) and len(out) >= total):
            break
    return out


AP_GROUP_PAGE_SIZE = 500
AP_GROUP_PAGE_LIMIT = 20


def radio_settings(r1, tenant_id: Optional[str], venue_id: str) -> Dict[str, Any]:
    body = _json(_get(r1, f"/venues/{venue_id}/apRadioSettings", tenant_id),
                 "venue apRadioSettings", {}) or {}
    return body if isinstance(body, dict) else {}


def mesh_settings(r1, tenant_id: Optional[str], venue_id: str) -> Dict[str, Any]:
    body = _json(_get(r1, f"/venues/{venue_id}/apMeshSettings", tenant_id),
                 "venue apMeshSettings", {}) or {}
    return body if isinstance(body, dict) else {}


# ── devices ──────────────────────────────────────────────────

def access_points(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    """
    Every AP in the venue. Retries once on the proven-safe field list: an empty
    result usually means a field name this tenant's R1 build does not know, and
    a thin AP section beats no AP section.
    """
    aps = r1.venues.query_all_aps_by_tenant(tenant_id, [venue_id], AP_FIELDS)
    if not aps:
        logger.info("prism: rich AP field list returned nothing for venue %s, retrying safe",
                    venue_id)
        aps = r1.venues.query_all_aps_by_tenant(tenant_id, [venue_id], AP_FIELDS_SAFE)
    return aps or []


def venue_ap_total(r1, tenant_id: Optional[str], venue_id: str) -> Optional[int]:
    """
    How many APs R1 says the venue has, independent of how many it hands over.

    One cheap call with pageSize 1, purely to read `totalCount`. Comparing it
    against the rows actually returned is the only way to know the AP list was
    truncated — and a truncated AP list makes every group whose APs fell off
    the end look empty, which is indistinguishable from a real finding.
    """
    body = {"fields": ["serialNumber"], "filters": {"venueId": [venue_id]},
            "page": 0, "pageSize": 1}
    payload = _json(_post(r1, "/venues/aps/query", body, tenant_id),
                    "venue AP totalCount", {}) or {}
    total = payload.get("totalCount") if isinstance(payload, dict) else None
    return total if isinstance(total, int) else None


def switches(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    return r1.switches.list_switches(tenant_id, venue_id=venue_id) or []


def switch_ports(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    return r1.switches.crawl_ports(tenant_id, [venue_id]) or []


def clients(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    return r1.clients.query_all_clients_for_venue(tenant_id, venue_id, CLIENT_FIELDS) or []


# Venue-level configuration, one entry per R1 endpoint. The key is the
# category the Config tab groups by, so "how it was pulled" is what the reader
# sees — which is the honest organisation for a settings dump nobody can
# usefully flatten.
#
# `switchSettings` IS NOT HERE, deliberately. It returns six keys, one of which
# is the customer's switch admin password in plaintext, and the other useful
# ones are two booleans. Reading a live credential into this process to display
# `syslogEnabled` is not a trade worth making — api/scrub.py would catch it on
# the way out, but the right answer is not to fetch it. See CLAUDE.md.
VENUE_CONFIG_SOURCES = {
    "loadBalancing": "apLoadBalancingSettings",
    "availableChannels": "wifiAvailableChannels",
    "clientAdmission": "apClientAdmissionControlSettings",
    "directedMulticast": "apDirectedMulticastSettings",
    "smartMonitor": "apSmartMonitorSettings",
    "bandMode": "apModelBandModeSettings",
    # Includes externalAntenna gain and per-band enable, which is where the
    # antenna defaults live — there is no separate antenna endpoint.
    "modelCapabilities": "apModelCapabilities",
    "aaa": "aaaSettings",
    "dosProtection": "apDosProtectionSettings",
    # `apModelLedSettings`, not `ledSettings` (deprecated) — same payload.
    "led": "apModelLedSettings",
    "bssColoring": "apBssColoringSettings",
    "cellular": "apCellularSettings",
    # Found in the OpenAPI spec under spec/ rather than by guessing. The first
    # two sweeps missed every one of these because R1's naming is inconsistent
    # about the `ap` prefix and about `Model` — it is `syslogSettings` but
    # `apModelUsbPortSettings`, `rogueApSettings` but `apRebootTimeoutSettings`.
    # Read the spec before probing for anything else.
    "antennaType": "apModelAntennaTypeSettings",
    "externalAntenna": "apModelExternalAntennaSettings",
    "mdnsFencing": "apMulticastDnsFencingSettings",
    "radiusOptions": "apRadiusOptions",
    "rebootTimeout": "apRebootTimeoutSettings",
    "tlsKey": "apTlsKeyEnhancedSettings",
    "usbPorts": "apModelUsbPortSettings",
    "roguePolicy": "roguePolicySettings",
}

# Retired with R1's deprecation of their endpoints (spec of 2026-11-11), and
# deliberately NOT replaced:
#
#   wifiSettings    R1's aggregate of the venue's Wi-Fi config. Every part of
#                   it is read from its own endpoint above, and it was where
#                   `apPassword` came from — the scrubber's first real catch.
#   channels        The regulatory default list; `wifiAvailableChannels`
#                   already shows what the venue may use.
#   trustedPorts    Answered HTTP 500 before it was removed, with no successor.
#
# And re-sourced, because the data survives somewhere else (see
# `venue_config_extras`): rogueAp and syslog come off the venue's /venues/query
# row, syslogProfile and snmp from their tenant profile listings filtered to
# this venue, lanPorts from the ethernet port profiles' venue activations,
# dhcpServiceProfile from `dhcp_service`, and models from the AP list.

# Settings that genuinely have no VENUE-level endpoint, confirmed against the
# OpenAPI spec in spec/ rather than by guessing at names. Both exist, but not
# at this level:
#
#   IoT controller  -> per AP only, /venues/{v}/aps/{serial}/iotSettings
#   Location-based  -> tenant-wide profile objects, /lbsServerProfiles/query
#
# Everything else on the original wanted list turned out to exist and is in
# VENUE_CONFIG_SOURCES above. The lesson is in the naming: two rounds of
# probing missed seven endpoints that were there all along, because R1 is
# inconsistent about the `ap` and `Model` prefixes. Search the spec first.
VENUE_CONFIG_NOT_FOUND = (
    "IoT controller (per-AP only)",
    "Location-based services (tenant-wide profiles, not a venue setting)",
)

# Per AP-group. Each carries a `useVenueSettings` boolean, which is the whole
# point: it says whether the group inherits or overrides.
AP_GROUP_CONFIG_SOURCES = {
    "clientAdmission": "apClientAdmissionControlSettings",
    "bandMode": "apModelBandModeSettings",
    "antennaType": "apModelAntennaTypeSettings",
    "externalAntenna": "apModelExternalAntennaSettings",
    "capabilities": "apModelCapabilities",
    "radio": "radioSettings",
    "availableChannels": "wifiAvailableChannels",
}

# Per AP, one R1 read per entry. These REPLACE GET /venues/aps/{serial}, which
# R1 deprecated and pointed at GET /venues/{venueId}/aps/{serial} as its
# successor — a different object whose payload is the AP's plaintext
# `loginPassword`, and which PRISM never calls. The config lives in these
# sub-resources instead, each carrying its own `useVenueSettings` (or, on
# client admission, `useVenueOrApGroupSettings`) — which is the only thing the
# detail view reads them for. Keys match the old combined blob's, so a reader
# of the tab sees the same category names.
#
# A model that lacks a feature answers 422 (`bssColoringSettings` on an older
# AP: WIFI-10489), which `_json` turns into a missing block, not an error.
AP_CONFIG_SOURCES = {
    "radio": "radioSettings",
    "clientAdmissionControl": "clientAdmissionControlSettings",
    "bandMode": "bandModeSettings",
    "lanPorts": "lanPortSpecificSettings",
    "led": "ledSettings",
    "bssColoring": "bssColoringSettings",
    "directedMulticast": "directedMulticastSettings",
    "smartMonitor": "smartMonitorSettings",
}

# Per-AP config is one call per AP_CONFIG_SOURCES entry per AP — the bulk
# `/venues/aps/query` accepts the nested field names and returns nothing for
# them, verified 2026-08-28. Eight reads an AP since R1 split the AP object up
# (2026-11), so the cap came down from 100 to keep the on-demand route inside
# Cloudflare's 100-second origin timeout beside the group and network reads.
# The cap is reported in the payload so the UI can say the list is partial.
AP_CONFIG_LIMIT = 60

# Per AP-group, the same reasoning at eight calls a group (the group itself
# plus AP_GROUP_CONFIG_SOURCES). A per-unit MDU has hundreds of groups, and
# uncapped they alone can push the on-demand route past Cloudflare's 100-second
# origin timeout (HTTP 524). Reported in the payload like the AP cap.
AP_GROUP_CONFIG_LIMIT = 50


def venue_config_one(r1, tenant_id: Optional[str], venue_id: str,
                     key: str) -> Any:
    """
    ONE venue-level settings block, by category key.

    Deliberately one call per invocation rather than a loop over all nineteen.
    An earlier version fetched them together behind its own ThreadPoolExecutor,
    which was faster than sequential and wrong: `collect.build_report` already
    fans the whole report out through asyncio's default executor, and a second
    uncoordinated pool pushed concurrent requests past the R1 client's
    `pool_maxsize` — urllib3 then logs "Connection pool is full, discarding
    connection" and every request past the tenth pays a fresh TLS handshake
    and is thrown away rather than pooled. See the note in r1api/client.py.

    Registering each of these as its own read in `build_report` keeps ONE
    executor and one bound on how many sockets PRISM asks R1 for.
    """
    path = VENUE_CONFIG_SOURCES[key]
    return _json(_get(r1, f"/venues/{venue_id}/{path}", tenant_id),
                 f"venue {path}", None)


def scrub_venue_config(blocks: Dict[str, Any]) -> Dict[str, Any]:
    """
    Scrub the assembled venue config, for the same reason the RADIUS profiles
    are scrubbed at the fetch: a credential should never reach the report
    object, only be caught leaving it. None of these blocks is known to carry
    one today — R1 adding a field to one is the case this is here for.
    """
    cleaned, removed = scrub.scrub(blocks)
    if removed:
        logger.warning("prism: venue config carried credential-shaped field(s): "
                       "%s. Check whether that block should be fetched at all.",
                       ", ".join(sorted(set(removed))[:8]))
    return cleaned


_RADIUS_KEEP = ("id", "name", "type", "primary", "secondary", "isEnforced",
                "venueIds", "wifiNetworkIds")


def _venue_profiles(r1, tenant_id: Optional[str], venue_id: str, path: str,
                    keep: tuple) -> Optional[List[Dict[str, Any]]]:
    """Rows of a tenant-wide profile listing that name this venue, allowlisted."""
    payload = _json(_post(r1, path, {"page": 1, "pageSize": 500,
                                     "fields": list(keep) + ["venueIds"]}, tenant_id),
                    path, None)
    if payload is None:
        # None, not []: the Config tab says "R1 did not return this" for None
        # and "nothing configured" for an empty list, and only one is true.
        return None
    rows = _rows(payload)
    return [{k: row.get(k) for k in keep if k in row}
            for row in rows
            if isinstance(row, dict) and venue_id in (row.get("venueIds") or [])]


# Allowlists, not denylists. An SNMP profile row ALSO carries `communityNames`
# and `userNames` — a v2c community string is a working credential — so the
# request names its fields and the reply is cut to these again on the way in.
_SYSLOG_KEEP = ("id", "name", "primaryServer", "secondaryServer", "facility",
                "flowLevel")
_SNMP_KEEP = ("id", "name")
_ETHERNET_KEEP = ("id", "name", "type", "untagId", "vlanMembers", "authType",
                  "isDefault")


def syslog_profiles(r1, tenant_id: Optional[str], venue_id: str) -> Optional[List[Dict[str, Any]]]:
    """Syslog server profiles applied to this venue. Replaces the deprecated
    GET /venues/{id}/syslogSettings and .../syslogServerProfileSettings."""
    return _venue_profiles(r1, tenant_id, venue_id, "/syslogServerProfiles/query",
                           _SYSLOG_KEEP)


def snmp_profiles(r1, tenant_id: Optional[str], venue_id: str) -> Optional[List[Dict[str, Any]]]:
    """AP SNMP agent profiles applied to this venue — names only. Replaces the
    deprecated GET /venues/{id}/snmpAgentSettings."""
    return _venue_profiles(r1, tenant_id, venue_id, "/snmpAgentProfiles/query",
                           _SNMP_KEEP)


def lan_port_profiles(r1, tenant_id: Optional[str], venue_id: str) -> Optional[List[Dict[str, Any]]]:
    """
    LAN port settings per AP MODEL, from the ethernet port profiles R1 now
    keeps them in. Replaces the deprecated GET /venues/{id}/lanPortSettings.

    Shaped back to `[{model, lanPorts: [{portId, profile...}]}]` so the Config
    tab's per-model handling is unchanged. NOTE what it covers: a profile's
    `venueActivations` lists only the (model, port) pairs a non-default profile
    has been applied to at this venue — five on a venue whose old payload listed
    96 ports across 50 models, most of them models not installed. A port not
    listed runs its model's default profile (the tenant's `isDefault` ACCESS /
    TRUNK profiles), which is not repeated per port here.
    """
    payload = _json(_post(r1, "/ethernetPortProfiles/query",
                          {"page": 1, "pageSize": 500}, tenant_id),
                    "/ethernetPortProfiles/query", None)
    if payload is None:
        return None
    rows = _rows(payload)
    by_model: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        profile = {k: row.get(k) for k in _ETHERNET_KEEP if k in row}
        for act in row.get("venueActivations") or []:
            if isinstance(act, dict) and act.get("venueId") == venue_id:
                by_model.setdefault(str(act.get("apModel") or "?"), []).append(
                    {"portId": act.get("portId"), **profile})
    return [{"model": model,
             "lanPorts": sorted(ports, key=lambda p: (p.get("portId") is None,
                                                       p.get("portId") or 0))}
            for model, ports in sorted(by_model.items())]


def radius_server_profiles(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    RADIUS server profiles. TENANT-WIDE — every profile on the EC, and the UI
    says so.

    POST /radiusServerProfiles/query, which replaces the deprecated GET. The
    query form carries `primary`/`secondary` as "ip:port" strings with NO
    shared secret — the GET returned it in plaintext — so this is the safer
    read as well as the supported one. Rows are still allowlisted and scrubbed
    here, because a field R1 adds to this reply is exactly the case for it.

    Why both: `redact.redact` scrubs every report on the way out and is the
    guarantee, but between `build_report` and that boundary the secret would
    sit in the report object — which `checks.run_checks` walks, and which
    copies fields into finding evidence. Scrubbing at the fetch means the
    credential never enters the report at all, and the boundary scrub goes back
    to being what it is meant to be: a backstop that normally finds nothing.
    """
    rows = _rows(_json(_post(r1, "/radiusServerProfiles/query",
                             {"page": 1, "pageSize": 500, "sortField": "name",
                              "sortOrder": "ASC"}, tenant_id),
                       "radiusServerProfiles/query", []))
    rows = [{k: row.get(k) for k in _RADIUS_KEEP if k in row}
            for row in rows if isinstance(row, dict)]
    cleaned, removed = scrub.scrub(rows)
    if removed:
        logger.debug("prism: removed %d shared secret(s) from RADIUS profiles at "
                     "the fetch, as expected", len(removed))
    return cleaned


# ── Tunnels ────────────────────────────────────────────────────────────
#
# Three tenant-wide profile listings, each linking networks to a tunnel by its
# own shape: SoftGRE `activations[{venueId, wifiNetworkIds}]`, IPsec (riding on
# SoftGRE) `activations[{venueId, softGreProfileId, wifiNetworkIds}]`, and the
# RUCKUS Edge tunnel profile `networkVenues[{networkId, venueId}]`. All three
# answered 200 with `totalCount: 0` on every EC probed (8, 2026-11-03) where
# nothing was configured, so an empty tenant is an empty list, not an error.
#
# `tunnelWlanEnable` on the network is NOT the source of truth: it came back
# null on all 19 networks of two ECs, including two an Edge profile carries.
# The linkage below is what decides "tunnelled".

TUNNEL_PAGE_SIZE = 500

_SOFTGRE_KEEP = ("id", "name", "description", "primaryGatewayAddress",
                 "secondaryGatewayAddress", "mtuType", "mtuSize",
                 "keepAliveInterval", "keepAliveRetryTimes",
                 "disassociateClientEnabled", "gatewayFailbackEnabled",
                 "gatewaySecondaryToPrimaryTimer", "activations")

# NOT preSharedKey. It is on the DTO, in plaintext, and nothing here has any use
# for it — so it is neither requested nor kept, rather than left to the scrubber.
_IPSEC_KEEP = ("id", "name", "serverAddress", "authenticationType",
               "tunnelUsageType", "ikeProposalType", "ikeProposals",
               "espProposalType", "espProposals", "activations",
               "tunnelActivations")

_EDGE_TUNNEL_KEEP = ("id", "name", "tunnelType", "type", "mtuType", "mtuSize",
                     "keepAliveInterval", "keepAliveRetry", "natTraversalEnabled",
                     "forceFragmentation", "ageTimeMinutes", "ageTimeUnit",
                     "destinationEdgeClusterName", "destinationIpAddress",
                     "ipsecProfileId", "networkIds", "networkVenues")


def _tunnel_profiles(r1, tenant_id: Optional[str], path: str,
                     keep: tuple, fields: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    body: Dict[str, Any] = {"page": 1, "pageSize": TUNNEL_PAGE_SIZE}
    if fields:
        body["fields"] = fields
    payload = _json(_post(r1, path, body, tenant_id), path, {}) or {}
    rows = _rows(payload)
    total = payload.get("totalCount") if isinstance(payload, dict) else None
    if isinstance(total, int) and total > len(rows):
        logger.warning("prism: %s returned %d of %d profiles", path, len(rows), total)
    return [{k: row.get(k) for k in keep if k in row} for row in rows if isinstance(row, dict)]


def softgre_profiles(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    return _tunnel_profiles(r1, tenant_id, "/softGreProfiles/query", _SOFTGRE_KEEP)


def ipsec_profiles(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    return _tunnel_profiles(r1, tenant_id, "/ipsecProfiles/query", _IPSEC_KEEP,
                            fields=list(_IPSEC_KEEP))


def edge_tunnel_profiles(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    return _tunnel_profiles(r1, tenant_id, "/tunnelServiceProfiles/query",
                            _EDGE_TUNNEL_KEEP)


def ap_group_config_one(r1, tenant_id: Optional[str], venue_id: str,
                        group_id: str, key: str) -> Any:
    """
    ONE read for one AP group: `detail` for the group itself, otherwise a key
    of AP_GROUP_CONFIG_SOURCES.

    One call per invocation for the reason `venue_config_one` gives. A loop over
    every group and sub-resource ran them serially in a single thread — eight
    round trips per group, uncapped — which on a per-unit MDU is minutes and
    ends in a 524 from the tunnel. The route fans these out through the one
    default executor instead, beside the per-AP and per-network reads.
    """
    base = f"/venues/{venue_id}/apGroups/{group_id}"
    if key == "detail":
        return _json(_get(r1, base, tenant_id), f"apGroup {group_id}", None)
    path = AP_GROUP_CONFIG_SOURCES[key]
    return _json(_get(r1, f"{base}/{path}", tenant_id),
                 f"apGroup {group_id} {path}", None)


def ap_config_one(r1, tenant_id: Optional[str], venue_id: str, serial: str,
                  key: str) -> Any:
    """
    ONE configuration sub-resource of one AP, by AP_CONFIG_SOURCES key.

    One call per invocation, for the reason `venue_config_one` gives: the route
    fans every AP's reads out through the one default executor.

    NOTE the venue id in the path, which the deprecated GET /venues/aps/{serial}
    did not need. The bare `/venues/{venueId}/aps/{serial}` — no suffix — is the
    password object and is never called; `require_id` on both ids and the fixed
    suffix table here are what keep this from ever building that path.
    """
    path = AP_CONFIG_SOURCES[key]
    return _json(_get(r1, f"/venues/{venue_id}/aps/{serial}/{path}", tenant_id),
                 f"ap {serial} {path}", None)


# What `/alarms/query` will actually return. Sent explicitly because the
# endpoint echoes back only the names it recognises and silently drops the rest
# — which is how this list was established in the first place, by offering it a
# wide set and reading what came back.
#
# Notably absent, and worth knowing before someone goes looking: there is no
# status, no clearedTime and no acknowledged flag. What this returns is the
# ACTIVE alarm list, not a history, so PRISM cannot say when something cleared
# or whether anyone has looked at it.
ALARM_FIELDS = [
    "id", "name", "message", "reason", "severity",
    "entityType", "entityId", "serialNumber", "apMac", "model",
    "venueId", "startTime",
]


def incidents(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    """
    The alarms RUCKUS ONE is currently raising for this venue.

    This is the list behind the bell in the R1 console — what the platform has
    already decided is worth someone's attention, as opposed to what PRISM works
    out for itself in `checks.py`. The two are worth showing side by side: a
    venue can pass every check PRISM runs and still have R1 shouting about it.

    NOT the AI "Incidents" feature from RUCKUS Analytics, which is a separate
    licensed product. `/events/query` exists as an endpoint but returned
    EVENT-10002 ("something went wrong retrieving events") on every attempt
    against a live tenant, so it is not used here.

    Venue filtering is real, not decorative: `filters.venueId` cut a 16-alarm
    tenant to the 4 that belong to one venue. Verified live 2026-08-28.

    Read-only: a `*/query` POST.
    """
    body = _json(_post(r1, "/alarms/query",
                       {"fields": ALARM_FIELDS, "page": 1, "pageSize": 200,
                        "filters": {"venueId": [venue_id]}},
                       tenant_id),
                 "venue alarms", [])
    return _rows(body)


def wired_clients(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    """
    The switch MAC address table — one row per address a switch has learned.

    This is the only wired-client view R1 offers. `/venues/aps/clients/query`
    above is AP-scoped despite its service being named for both, so without
    this the report can see every wireless association and nothing at all
    plugged into a wall.

    A ROW IS A LEARNED MAC, NOT A CLIENT, and the difference is the whole
    reason `shape.wired_client_card` exists rather than a bare tally. An AP's
    uplink port has learned every wireless client behind it; a port feeding
    another switch has learned everything behind that; the APs and switches
    are in here as addresses themselves. Counting rows would report a number
    several times larger than the number of things actually plugged in.

    `clientIpv4Addr` is the only MAC->IP binding R1 exposes — there is no ARP
    endpoint — and its coverage varies a lot by tenant, so treat a missing
    address as unknown rather than as "no IP".

    Read-only: a `*/query` POST, like every other call in this file.
    """
    return r1.switches.crawl_mac_table(tenant_id, [venue_id]) or []


# ── wireless ─────────────────────────────────────────────────

def wifi_networks(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    Every Wi-Fi network defined on the tenant. Deliberately a direct query
    rather than NetworkService.get_wifi_networks: that one is `async def` around
    blocking calls, and PRISM fans out through threads instead.

    PAGINATED ON PURPOSE. This used to be a single call for page 1 of 500, which
    silently truncated the tenant to its first 500 networks by name. That is not
    a hypothetical limit on the venues PRISM is pointed at: a per-unit-SSID
    property defines one network per unit, so a few hundred units already runs
    past a page. Every activation whose network fell off the end failed to join
    in `wireless_card` and rendered as a bare network id with no SSID, no
    security and nothing on the air — which is exactly what it looked like.

    The page sequence starts at 1 because the endpoint is 1-indexed (page 0 is
    an alias for page 1, the same quirk `/venues/aps/clients/query` has).
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()

    for page in range(1, NETWORK_PAGE_LIMIT + 1):
        body = {"fields": NETWORK_FIELDS, "sortField": "name", "sortOrder": "ASC",
                "page": page, "pageSize": NETWORK_PAGE_SIZE}
        rows = _rows(_json(_post(r1, "/wifiNetworks/query", body, tenant_id),
                           f"/wifiNetworks/query page={page}", []))
        if not rows:
            break

        fresh = 0
        for row in rows:
            network_id = row.get("id")
            if network_id:
                if network_id in seen:
                    continue
                seen.add(network_id)
            out.append(row)
            fresh += 1

        if len(rows) < NETWORK_PAGE_SIZE:
            break
        if not fresh:
            # A full page of duplicates means paging stopped advancing; stop
            # rather than spin to the backstop.
            logger.warning("prism: /wifiNetworks/query page=%s was all duplicates, stopping", page)
            break
    else:
        logger.warning("prism: /wifiNetworks/query hit the %s-page backstop (%s networks) — "
                       "the tenant may have more", NETWORK_PAGE_LIMIT, len(out))

    return out


# Per network object, on demand. `GET /wifiNetworks/{id}` returns the FULL,
# polymorphic network config — security, VLAN, the whole wlan.* tree and, for a
# guest network, the portal. One call per network, and a per-unit-SSID property
# has hundreds, so the Config-detail route caps it exactly as it caps per-AP
# reads. The cap is surfaced in the payload so the tab can say the list is
# partial rather than implying it is complete.
NETWORK_CONFIG_LIMIT = 60


def network_config(r1, tenant_id: Optional[str], network_id: str) -> Optional[Dict[str, Any]]:
    """
    One network's full configuration, by id. The response is the polymorphic
    WifiNetwork object; its settable fields live under `wlan.*` and the security
    block, which is what the network-level baseline is compared against.

    It CAN carry secrets — a guest network's portal keys and social-login app
    secrets — so the Config-detail route scrubs the whole payload, the same
    backstop that covers the AP and switch reads.
    """
    return _json(_get(r1, f"/wifiNetworks/{network_id}", tenant_id),
                 f"network config {network_id}", None)


def venue_activations(r1, tenant_id: Optional[str], venue_id: str) -> List[Dict[str, Any]]:
    """
    Which networks are activated on this venue, with the VLAN and radios each
    one runs at — venue-wide or per AP group. This is the config side of "is
    the SSID actually deployed here".
    """
    body = {"venueIds": [venue_id]}
    payload = _json(_post(r1, "/venues/wifiNetworks/query", body, tenant_id),
                    "/venues/wifiNetworks/query", {})
    for row in _rows(payload):
        if row.get("venueId") == venue_id:
            return row.get("networks") or []
    rows = _rows(payload)
    return (rows[0].get("networks") or []) if rows else []


# ── DPSK / identity ──────────────────────────────────────────

# /dpskServices/query and /dpskServices/{id}/passphrases/query both return
# HTTP 500 on page=0 — not 400, a genuine server error. They are 1-indexed and
# page 0 is not an alias for page 1 here, unlike the client query. Verified
# live 2026-08-26.
DPSK_FIRST_PAGE = 1
DPSK_POOL_PAGE_SIZE = 200

# GET /identityGroups is 0-indexed and honours size; the query form does not.
IDENTITY_GROUP_PAGE_SIZE = 100
IDENTITY_GROUP_PAGE_LIMIT = 50

# Fields that must never reach the report. The pool and group DTOs are broad —
# passphrase DTOs carry the secret itself plus email, phone and username, and an
# identity group embeds an `identities` array. PRISM summarises DPSK; it never
# reproduces a credential or a resident's details. See shape._dpsk_safe.
DPSK_FORBIDDEN_KEYS = {
    "passphrase", "devicepassphrase", "email", "phonenumber", "username",
    "identities", "mac", "macaddress", "identityid", "identityname",
}


def dpsk_pools(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    Every DPSK pool on the tenant, each carrying the network ids it backs.

    `networkIds` on the pool is what makes venue scoping cheap: the alternative,
    GET /wifiNetworks/{id}/dpskServices, is one call per network, and a
    per-unit-SSID property has hundreds.

    WALKED: 1-INDEXED (see DPSK_FIRST_PAGE) and the reply states
    `totalPages`. It read one page of 200 until 2026-12-03, and a pool past
    that is a venue whose DPSK reads as "not in use".
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for page in range(DPSK_FIRST_PAGE, DPSK_FIRST_PAGE + POLICY_PAGE_LIMIT):
        payload = _json(_post(r1, "/dpskServices/query",
                              {"page": page, "pageSize": DPSK_POOL_PAGE_SIZE}, tenant_id),
                        f"/dpskServices/query page={page}", {})
        rows = _rows(payload)
        for row in rows:
            if row.get("id") in seen:
                continue
            seen.add(row.get("id"))
            out.append(row)
        pages = payload.get("totalPages") if isinstance(payload, dict) else None
        if len(rows) < DPSK_POOL_PAGE_SIZE or (isinstance(pages, int) and page >= pages):
            break
    return out


def identity_groups_all(r1, tenant_id: Optional[str]) -> Dict[str, Any]:
    """
    Every identity group on the tenant, walked page by page.

    Uses GET /identityGroups, not POST /identityGroups/query. The query form
    IGNORES `page` and `pageSize` — it reports `size: 20`, `number: 0` whatever
    you send, and pages 0..3 return identical rows — so on a tenant with more
    groups than its internal default the tail is simply unreachable. The GET
    honours `page`/`size`, is 0-INDEXED, and sets `last` on the final page, so
    walking it yields exactly `totalElements`. Verified live 2026-08-26.

    Completeness is not cosmetic here. The pool->group link exists only on the
    group (`dpskPoolId`); a pool's own `identityGroupId` is null on every
    tenant tested. So a group we failed to fetch makes its pool look orphaned,
    and a pool that IS orphaned looks identical to one we simply under-fetched.
    Only a provably complete walk can tell those apart.

    Returns {"rows": [...], "total": int, "complete": bool}.
    """
    rows: List[Dict[str, Any]] = []
    total: Optional[int] = None
    page = 0
    while page <= IDENTITY_GROUP_PAGE_LIMIT:
        payload = _json(_get(r1, "/identityGroups", tenant_id,
                             params={"page": page, "size": IDENTITY_GROUP_PAGE_SIZE}),
                        f"GET /identityGroups page={page}", {}) or {}
        batch = _rows(payload)
        if isinstance(payload, dict) and isinstance(payload.get("totalElements"), int):
            total = payload["totalElements"]
        rows.extend(batch)
        if not batch or (isinstance(payload, dict) and payload.get("last")):
            break
        page += 1

    if total is None:
        total = len(rows)
    complete = len(rows) >= total
    if not complete:
        logger.warning("prism: walked /identityGroups and got %s of %s groups — "
                       "DPSK pool linkage cannot be trusted", len(rows), total)
    return {"rows": rows, "total": total, "complete": complete}


def dpsk_passphrase_count(r1, tenant_id: Optional[str], pool_id: str) -> Optional[int]:
    """
    How many passphrases a pool holds — the COUNT only.

    pageSize is 1 on purpose. The rows this endpoint returns contain the
    passphrase itself along with the email, phone number and username attached
    to it, and none of that has any business being in a site report. Only
    totalCount is read; the single row that comes back is discarded here rather
    than carried any further.
    """
    body = {"page": DPSK_FIRST_PAGE, "pageSize": 1}
    payload = _json(_post(r1, f"/dpskServices/{pool_id}/passphrases/query", body, tenant_id),
                    f"passphrases/query {pool_id}", {})
    if not isinstance(payload, dict):
        return None
    for key in ("totalCount", "totalElements"):
        if isinstance(payload.get(key), int):
            return payload[key]
    return None


# ── adaptive policy / RADIUS attributes ──────────────────────

# The hierarchy, as the API actually exposes it:
#
#   DPSK pool ──policySetId──┐
#   identity group ──────────┴─► policy set ──prioritizedPolicies──► policy
#                                     │                                │
#                            externalAssignments[]        onMatchResponse
#                            (back to the pool)                        ▼
#                                                        RADIUS attribute group
#                                                        └─ attributeAssignments[]
#                                                           (WISPr rate limits)
#
# `onMatchResponse` on a policy IS the RADIUS attribute group id — a direct
# forward link, and the one to count by. The reverse view,
# /radiusAttributeGroups/{id}/assignments, PAGINATES at 10: a group with 50
# policies behind it reports 10 assignment rows, so it must never be used as a
# reference count. It is still worth reading for one thing — an assignment row
# pointing at a policy that no longer exists is the orphan that pins a group
# and makes the UI show "0 policies" while refusing to delete it with a 409.

POLICY_PAGE_SIZE = 500
POLICY_PAGE_LIMIT = 40  # 20k policies — a runaway backstop, not an expected bound


def policy_sets(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    Adaptive policy sets, with the counts and names R1 already denormalises.

    POST /policySets/query. The GET was deprecated; this file once said the
    query form returned zero rows on every tenant tested, and by 2026-11-11 it
    returned exactly what the GET did (an empty body is accepted). 0-INDEXED.
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    payload: Any = {}
    for page in range(POLICY_PAGE_LIMIT):
        # Sorted by NAME: this endpoint answers HTTP 500 to `sortField: id`,
        # which /policyTemplates/policies/query accepts (2026-11-11). A sort is
        # here only so the pages are stable; any unique-enough field will do.
        payload = _json(_post(r1, "/policySets/query",
                              {"page": page, "pageSize": POLICY_PAGE_SIZE,
                               "sortField": "name", "sortOrder": "ASC"}, tenant_id),
                        f"/policySets/query page={page}", {})
        rows = _rows(payload)
        for row in rows:
            if row.get("id") in seen:
                continue
            seen.add(row.get("id"))
            out.append(row)
        if len(rows) < POLICY_PAGE_SIZE:
            break
    total = _paging_total(payload) if out else None
    if total is not None and len(out) < total:
        logger.warning("prism: /policySets/query walked %s of %s sets — a pool naming "
                       "one of the rest will read as having no policy set", len(out), total)
    return out


def adaptive_policies(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    Every adaptive policy on the tenant, across both policy templates.

    /policyTemplates names a policy TYPE, not the MSP template system: 100 is
    DPSK conditions, 200 is RADIUS conditions, both returning
    RADIUS_ATTRIB_GROUP. This aggregate endpoint spans them and is the only
    shape that carries `onMatchResponse`; the per-template
    /policyTemplates/{id}/policies returns a thinner row whose
    `radiusAttributeGroupId` is always null.

    POST /policyTemplates/policies/query, which replaces the deprecated GET of
    the same path; same `content`/`paging` envelope. 0-INDEXED (page 0 is the
    first page; the reply's `paging.page` says 1 for it, which is a label, not
    an index). Note that is the opposite of /dpskServices/query, which 500s on
    page 0. Verified 2026-11-11: 2,032 of 2,032 unique policies over 21 pages.

    PAGINATED ON PURPOSE. This used to fetch a single page of 500, which on a
    per-unit DPSK MDU (one policy per unit is common) silently truncated the
    tenant to its first 500 policies — and every set member pointing at a policy
    beyond that then read as an "unresolved" broken link in the adaptive policy
    chain, turning a fetch limit into hundreds of phantom findings. Same bug and
    same fix as wifi_networks. Page until a short page comes back.

    SORTED ON PURPOSE, by id (`sortField: id`). With no sort the endpoint's order is not stable
    between page requests: under concurrent load a page can repeat rows from
    another, the dedupe below silently drops them, and a whole page of policies
    vanishes. Measured 2026-09-22: one run in three returned 2,456 rows but
    only 2,076 unique ids; `sort=id,asc` was complete every time. It surfaced
    as a per-unit set "losing" half its policies between two identity traces,
    and it equally made the report's policy-chain check flag phantom links.
    Measured on the GET; the query is sorted the same way for the same reason.
    The walk is then checked against `paging.totalCount`.
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    total: Optional[int] = None
    for page in range(POLICY_PAGE_LIMIT):
        payload = _json(_post(r1, "/policyTemplates/policies/query",
                              {"page": page, "pageSize": POLICY_PAGE_SIZE,
                               "sortField": "id", "sortOrder": "ASC"}, tenant_id),
                        f"/policyTemplates/policies/query page={page}", [])
        paging = payload.get("paging") if isinstance(payload, dict) else None
        if isinstance(paging, dict) and isinstance(paging.get("totalCount"), int):
            total = paging["totalCount"]
        rows = _rows(payload)
        if not rows:
            break
        fresh = 0
        for row in rows:
            pid = row.get("id")
            if pid:
                if pid in seen:
                    continue
                seen.add(pid)
            out.append(row)
            fresh += 1
        if len(rows) < POLICY_PAGE_SIZE:
            break
        if not fresh:
            logger.warning("prism: /policyTemplates/policies/query page=%s was all "
                           "duplicates, stopping", page)
            break
    else:
        logger.warning("prism: /policyTemplates/policies/query hit the %s-page backstop "
                       "(%s policies) — the tenant may have more",
                       POLICY_PAGE_LIMIT, len(out))
    if total is not None and len(out) < total:
        logger.warning("prism: /policyTemplates/policies/query walked %s of %s policies — "
                       "set members beyond them will read as unresolved",
                       len(out), total)
    return out


def radius_attribute_groups(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    RADIUS attribute groups — the rate tiers a policy hands back on match.

    WALKED, because this list is what "does the group a policy names still
    exist?" is answered against, and a short list answers it wrongly. The bare
    `GET /radiusAttributeGroups` is a Spring page of TEN (`pageSize: 10`,
    verified 2026-12-03) and this used to read only that page — so on a tenant
    with an eleventh group every policy pointing past the first ten read as
    `radiusGroupMissing`: "deleted" in the Identity tab and a `policy-chain`
    warning for a group sitting in plain sight. One live tenant held exactly
    ten.

    POST /radiusAttributeGroups/query returns the same row shape (attribute
    assignments included), is 0-INDEXED, and states `totalCount`.
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    total: Optional[int] = None
    for page in range(POLICY_PAGE_LIMIT):
        payload = _json(_post(r1, "/radiusAttributeGroups/query",
                              {"page": page, "pageSize": POLICY_PAGE_SIZE,
                               "sortField": "name", "sortOrder": "ASC"}, tenant_id),
                        f"/radiusAttributeGroups/query page={page}", {})
        if isinstance(payload, dict) and isinstance(payload.get("totalCount"), int):
            total = payload["totalCount"]
        rows = _rows(payload)
        for row in rows:
            gid = row.get("id")
            if gid in seen:
                continue
            if gid:
                seen.add(gid)
            out.append(row)
        if len(rows) < POLICY_PAGE_SIZE:
            break
    if total is not None and len(out) < total:
        logger.warning("prism: /radiusAttributeGroups/query walked %s of %s groups — "
                       "policies naming the rest will read as pointing at a deleted group",
                       len(out), total)
    return out


def _paging_total(payload: Any) -> Optional[int]:
    """`totalCount` from R1's `paging` envelope, or a Spring page's `totalElements`."""
    if not isinstance(payload, dict):
        return None
    paging = payload.get("paging")
    if isinstance(paging, dict) and isinstance(paging.get("totalCount"), int):
        return paging["totalCount"]
    for key in ("totalCount", "totalElements"):
        if isinstance(payload.get(key), int):
            return payload[key]
    return None


def _walk_get(r1, tenant_id: Optional[str], path: str, what: str, *,
              size: int, key: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """
    Every row of a 0-INDEXED paged GET that honours `page`/`size`, deduplicated
    on `key`, checked against the total the reply states. Stops on a short
    page, a page of nothing new, or the backstop.
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    total: Optional[int] = None
    for page in range(POLICY_PAGE_LIMIT):
        payload = _json(_get(r1, path, tenant_id, {**(params or {}), "page": page, "size": size}),
                        f"{what} page={page}", {})
        stated = _paging_total(payload)
        if stated is not None:
            total = stated
        rows = _rows(payload)
        fresh = 0
        for row in rows:
            ident = row.get(key)
            if ident is not None:
                if ident in seen:
                    continue
                seen.add(ident)
            out.append(row)
            fresh += 1
        if len(rows) < size or not fresh or (total is not None and len(out) >= total):
            break
    if total is not None and len(out) < total:
        logger.warning("prism: %s walked %s of %s rows", what, len(out), total)
    return out


# A set's member list is capped at 2,000 rows a page whatever `size` asks for,
# so a page under that cap is what keeps a short page meaning "the end".
SET_MEMBER_PAGE_SIZE = 1000


def policy_set_members(r1, tenant_id: Optional[str], set_id: str) -> List[Dict[str, Any]]:
    """
    The policies in one set, with their evaluation priority — EVERY one.

    GET /policySets/{id}/prioritizedPolicies is paged though the spec lists no
    page parameters: unasked, it returns at most 2,000, and a 2,032-policy
    per-unit set came back 32 short (2026-12-03). Those 32 residents then
    matched no policy in the trace and read as falling through to the pool's
    default access — a fetch limit presented as a configuration fault. It
    honours `page` (0-INDEXED) and `size`; sorted by priority so the pages are
    stable and arrive in evaluation order. Verified complete twice over at two
    page sizes.
    """
    return _walk_get(r1, tenant_id, f"/policySets/{set_id}/prioritizedPolicies",
                     f"prioritizedPolicies {set_id}", size=SET_MEMBER_PAGE_SIZE,
                     key="policyId", params={"sort": "priority,asc"})


# ── identity trace (on demand, admin only) ───────────────────
#
# Reads for /prism/{cid}/identity/trace, which follows each DPSK username through
# its policy's conditions to the network, AP groups and APs it lands on. Kept
# out of the report: the conditions are one call per policy, and a per-unit MDU
# puts a thousand policies in one venue's set.

# A policy's `policyType` names the template its conditions live under. The
# policy row does not carry `templateId`, and the conditions path needs it.
# DPSK -> 100 verified live 2026-09-22 across 14 tenants; RADIUS -> 200 is the
# other template /policyTemplates lists and is inferred.
POLICY_TEMPLATE_BY_TYPE = {"DPSK": 100, "RADIUS": 200}

# One call per policy. Measured at ~9ms each effective across 24 workers
# (240 reads in 2.1s), so the cap is about 20s of R1 time — well inside
# Cloudflare's 100s origin timeout. The largest single venue set seen live
# holds 1,032 policies.
POLICY_CONDITION_LIMIT = 2000

# Passphrase rows, walked for their USERNAME only — see dpsk_usernames.
PASSPHRASE_PAGE_SIZE = 500
PASSPHRASE_PAGE_LIMIT = 20
USERNAME_LIMIT = 5000


def policy_conditions(r1, tenant_id: Optional[str], policy_id: str,
                      policy_type: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    """
    One policy's conditions, reduced to what the trace compares.

    None when R1 did not answer, which the trace reports as "could not be
    read" rather than as a policy with no conditions — those are different
    faults with different fixes.
    """
    template = POLICY_TEMPLATE_BY_TYPE.get(str(policy_type or "").upper(), 100)
    payload = _json(_get(r1, f"/policyTemplates/{template}/policies/{policy_id}/conditions",
                         tenant_id, params={"size": 50}),
                    f"conditions {policy_id}", None)
    if payload is None:
        return None
    out = []
    for row in _rows(payload):
        attribute = row.get("templateAttribute") or {}
        rule = row.get("evaluationRule") or {}
        out.append({
            "attributeId": row.get("templateAttributeId") or attribute.get("id"),
            "attribute": attribute.get("name"),
            # `Dpsk_Username`, `SSID` — the stable machine name; `attribute` is
            # console prose and has quotes in it (`Wireless Network "SSID"`).
            "match": attribute.get("attributeTextMatch"),
            "criteria": rule.get("criteriaType"),
            "regex": rule.get("regexStringCriteria"),
        })
    return out


def dpsk_usernames(r1, tenant_id: Optional[str], pool_id: str) -> Dict[str, Any]:
    """
    Every DPSK username in a pool, with its VLAN and a device count — and
    nothing else from those rows.

    This endpoint's rows carry the passphrase itself. It is read here because
    the policy condition PRISM is checking (`DPSK Username`) is evaluated
    against THIS username, and it is not the identity's `name`: on about half
    the tenants probed live 2026-09-22 the two differ for some rows. Checking
    the regex against the identity name would report typos that are not there
    and miss ones that are.

    So each row is reduced to an allowlist the moment it arrives, inside this
    function, and the raw rows go out of scope with it. Same discipline as
    dpsk_passphrase_count; a wider read, the same promise.

    Returns {"rows": [...], "total": int, "complete": bool}.
    """
    rows: List[Dict[str, Any]] = []
    total: Optional[int] = None
    for page in range(DPSK_FIRST_PAGE, DPSK_FIRST_PAGE + PASSPHRASE_PAGE_LIMIT):
        # Sorted for a stable walk — see adaptive_policies for what an
        # unsorted one does under load. Accepted here, verified 2026-09-22.
        payload = _json(_post(r1, f"/dpskServices/{pool_id}/passphrases/query",
                              {"page": page, "pageSize": PASSPHRASE_PAGE_SIZE,
                               "sortField": "id", "sortOrder": "ASC"}, tenant_id),
                        f"passphrases/query {pool_id} page={page}", {}) or {}
        if isinstance(payload, dict):
            for key in ("totalCount", "totalElements"):
                if isinstance(payload.get(key), int):
                    total = payload[key]
        batch = _rows(payload)
        for row in batch:
            # Devices are reduced to a COUNT per last-connected network. Each
            # device record carries `devicePassphrase` and a MAC; neither is
            # kept. `online` is null and `deviceConnectivity` is always
            # "CONNECTED" on every row seen live, so no online/offline claim is
            # made from them.
            by_network: Dict[str, int] = {}
            devices = row.get("devices") or []
            for device in devices:
                nid = device.get("lastConnectedNetworkId") or ""
                by_network[nid] = by_network.get(nid, 0) + 1
            rows.append({
                "id": row.get("id"),
                "username": row.get("username"),
                "identityGroupId": row.get("identityGroupId"),
                "identityId": row.get("identityId"),
                "vlanId": row.get("vlanId"),
                "deviceCount": len(devices),
                "devicesByNetwork": by_network,
            })
        if len(batch) < PASSPHRASE_PAGE_SIZE or len(rows) >= USERNAME_LIMIT:
            break
    if total is None:
        total = len(rows)
    return {"rows": rows, "total": total, "complete": len(rows) >= total}


# GET /identityGroups/{id}/identities is 0-INDEXED and honours `size` up to at
# least 2000 (a 1,465-identity group came back whole). Verified 2026-09-22.
IDENTITY_PAGE_SIZE = 1000
IDENTITY_PAGE_LIMIT = 10


def identity_details(r1, tenant_id: Optional[str], group_id: str) -> Dict[str, Any]:
    """
    Each identity's name and description, for the identity trace.

    The Identity DTO carries the DPSK passphrase, email and phone number
    alongside these. Reduced to an allowlist on arrival, like dpsk_usernames:
    `description` is the one free-text field an operator writes here (unit
    notes, usually), and it is only ever shown to an admin by the trace route.

    `dpskGuid` is the passphrase row's id, the fallback join when a passphrase
    does not carry `identityId`.

    Returns {"rows": [...], "total": int, "complete": bool}.
    """
    rows: List[Dict[str, Any]] = []
    total: Optional[int] = None
    for page in range(IDENTITY_PAGE_LIMIT):
        payload = _json(_get(r1, f"/identityGroups/{group_id}/identities", tenant_id,
                             params={"page": page, "size": IDENTITY_PAGE_SIZE,
                                     "sort": "id,asc"}),
                        f"identities {group_id} page={page}", {}) or {}
        if isinstance(payload, dict) and isinstance(payload.get("totalElements"), int):
            total = payload["totalElements"]
        batch = _rows(payload)
        for row in batch:
            rows.append({
                "id": row.get("id"),
                "name": row.get("name"),
                "description": row.get("description"),
                "dpskGuid": row.get("dpskGuid"),
                "vlan": row.get("vlan"),
            })
        if not batch or (isinstance(payload, dict) and payload.get("last")):
            break
    if total is None:
        total = len(rows)
    return {"rows": rows, "total": total, "complete": len(rows) >= total}


def radius_group_assignments(r1, tenant_id: Optional[str], group_id: str) -> List[Dict[str, Any]]:
    """
    Raw assignment rows for a RADIUS attribute group.

    NOT a reference count — see the note above. Read only to spot rows whose
    `externalAssignmentIdentifier` names a policy that no longer exists.

    WALKED. Unasked it pages at 10, and this read only that page until
    2026-12-03 — so on a group behind 1,520 policies the orphan check looked at
    ten rows. It honours `size` (0-INDEXED `page`), so a thousand at a time.
    """
    return _walk_get(r1, tenant_id, f"/radiusAttributeGroups/{group_id}/assignments",
                     f"radiusAttributeGroups/{group_id}/assignments", size=1000, key="id")

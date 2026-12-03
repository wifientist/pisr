"""
PRISM collection — one venue, one poll, one report.

Fans every read out at once (they are independent), shapes what comes back, then
runs the checks over the shaped result. A section that fails to load is recorded
in `errors` and the rest of the report still renders: a half-read venue is worth
more than an error page, as long as the page says which half is missing.

READ-ONLY and HUMAN-TRIGGERED. See services/prism/fetch.py.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from services.prism import checks, fetch, punchlist, shape

logger = logging.getLogger(__name__)


async def list_venues(r1, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
    """
    The venue picker's data: every venue, with whatever counts R1 already
    aggregates. Counts are best-effort — `aggregatedApStatus` is a per-build
    shape, so it is normalised defensively and omitted rather than guessed.
    """
    rows = await asyncio.to_thread(fetch.venue_rows, r1, tenant_id)

    venues = []
    for row in rows:
        address = row.get("address") if isinstance(row.get("address"), dict) else {}
        venues.append({
            "id": row.get("id"),
            "name": row.get("name"),
            "addressLine": row.get("addressLine") or address.get("addressLine"),
            "city": row.get("city") or address.get("city"),
            "country": row.get("country") or address.get("country"),
            "aps": _ap_counts(row.get("aggregatedApStatus")),
            "switches": _int_or_none(row.get("operationalSwitches")),
            "clients": _int_or_none(row.get("clients")),
            "networks": _count_of(row.get("networks")),
            "firmwareUpToDate": row.get("isApFirmwareUpToDate"),
            "tags": shape.venue_tags(row.get("tagList")),
        })
    venues.sort(key=lambda v: (v["name"] or "").lower())
    return venues


def _int_or_none(value) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _count_of(value) -> Optional[int]:
    if isinstance(value, list):
        return len(value)
    return _int_or_none(value)


def _ap_counts(aggregated) -> Optional[Dict[str, int]]:
    """
    `aggregatedApStatus` arrives as a dict of status -> count on the builds we
    have seen, and as a list of {status, count} on others. Anything else is
    dropped: the picker shows no counts rather than wrong ones.
    """
    buckets: Dict[str, int] = {}
    if isinstance(aggregated, dict):
        for key, value in aggregated.items():
            count = _int_or_none(value)
            if count is not None:
                buckets[str(key)] = count
    elif isinstance(aggregated, list):
        for entry in aggregated:
            if not isinstance(entry, dict):
                return None
            key = entry.get("status") or entry.get("name") or entry.get("label")
            count = _int_or_none(entry.get("count") or entry.get("value"))
            if key and count is not None:
                buckets[str(key)] = count
    if not buckets:
        return None

    total = sum(buckets.values())
    online = sum(count for status, count in buckets.items()
                 if shape._state(status) == "online")
    offline = sum(count for status, count in buckets.items()
                  if shape._state(status) == "offline")
    return {"total": total, "online": online, "offline": offline, "byStatus": buckets}


async def build_report(r1, tenant_id: Optional[str], venue_id: str,
                       dpsk_mode: Optional[str] = None) -> Dict[str, Any]:
    """One poll of one venue. Every read runs concurrently; nothing is cached."""
    started = time.time()

    reads = {
        "venue": (fetch.venue_detail, (r1, tenant_id, venue_id)),
        "property": (fetch.property_config, (r1, tenant_id, venue_id)),
        "units": (fetch.property_units, (r1, tenant_id, venue_id)),
        "mgmtVlan": (fetch.ap_management_vlan, (r1, tenant_id, venue_id)),
        "venueSummary": (fetch.venue_summary, (r1, tenant_id, venue_id)),
        "dhcp": (fetch.dhcp_service, (r1, tenant_id, venue_id)),
        "syslogProfiles": (fetch.syslog_profiles, (r1, tenant_id, venue_id)),
        "snmpProfiles": (fetch.snmp_profiles, (r1, tenant_id, venue_id)),
        "lanPortProfiles": (fetch.lan_port_profiles, (r1, tenant_id, venue_id)),
        "apGroups": (fetch.ap_groups, (r1, tenant_id, venue_id)),
        "radio": (fetch.radio_settings, (r1, tenant_id, venue_id)),
        "mesh": (fetch.mesh_settings, (r1, tenant_id, venue_id)),
        "aps": (fetch.access_points, (r1, tenant_id, venue_id)),
        "apTotal": (fetch.venue_ap_total, (r1, tenant_id, venue_id)),
        "switches": (fetch.switches, (r1, tenant_id, venue_id)),
        "ports": (fetch.switch_ports, (r1, tenant_id, venue_id)),
        "clients": (fetch.clients, (r1, tenant_id, venue_id)),
        "wiredClients": (fetch.wired_clients, (r1, tenant_id, venue_id)),
        "incidents": (fetch.incidents, (r1, tenant_id, venue_id)),
        "radiusProfiles": (fetch.radius_server_profiles, (r1, tenant_id)),
        "networks": (fetch.wifi_networks, (r1, tenant_id)),
        "activations": (fetch.venue_activations, (r1, tenant_id, venue_id)),
        "dpskPools": (fetch.dpsk_pools, (r1, tenant_id)),
        "identityGroups": (fetch.identity_groups_all, (r1, tenant_id)),
        "policySets": (fetch.policy_sets, (r1, tenant_id)),
        "policies": (fetch.adaptive_policies, (r1, tenant_id)),
        "radiusGroups": (fetch.radius_attribute_groups, (r1, tenant_id)),
        "softGre": (fetch.softgre_profiles, (r1, tenant_id)),
        "ipsec": (fetch.ipsec_profiles, (r1, tenant_id)),
        "edgeTunnels": (fetch.edge_tunnel_profiles, (r1, tenant_id)),
    }

    # The venue-level config blocks join the SAME fan-out rather than getting
    # their own thread pool. Nineteen more reads, but bounded by the one
    # executor — a second pool oversubscribed R1's connection pool and urllib3
    # started discarding connections. See fetch.venue_config_one.
    for config_key in fetch.VENUE_CONFIG_SOURCES:
        reads[f"venueConfig:{config_key}"] = (
            fetch.venue_config_one, (r1, tenant_id, venue_id, config_key))

    keys = list(reads)

    # Per-read timing, to tell executor STARVATION from a slow single crawl.
    # Wave 1 is ~40 reads but `asyncio.to_thread` uses the default executor,
    # `min(32, cpu+4)` workers — 8 on a 4-core box — so the reads queue into
    # several batches. If the wave's WALL time is much larger than its slowest
    # single read, the bottleneck is the worker count, not R1; if one read's
    # time ≈ the wall time, that crawl (clients/ports) is the pole. The log line
    # below says which, so a fix is aimed rather than guessed.
    timings: Dict[str, float] = {}

    def _timed(key, fn):
        def run(*args):
            t = time.time()
            try:
                return fn(*args)
            finally:
                timings[key] = time.time() - t
        return run

    wave1_start = time.time()
    results = await asyncio.gather(
        *(asyncio.to_thread(_timed(key, reads[key][0]), *reads[key][1]) for key in keys),
        return_exceptions=True,
    )
    wave1_wall = time.time() - wave1_start
    if timings:
        slowest = sorted(timings.items(), key=lambda kv: kv[1], reverse=True)
        top = ", ".join(f"{k}={v:.1f}s" for k, v in slowest[:6])
        logger.info(
            "prism: venue %s wave-1 %.1fs wall over %d reads (slowest single %.1fs, "
            "sum %.1fs) — %s", venue_id, wave1_wall, len(timings),
            slowest[0][1], sum(timings.values()), top)

    raw: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    empty: Dict[str, Any] = {"venue": {}, "property": None, "units": {}, "mgmtVlan": None,
             "venueSummary": {}, "dhcp": {"pools": [], "settings": None},
             "syslogProfiles": None, "snmpProfiles": None, "lanPortProfiles": None,
             "apGroups": [], "radio": {}, "mesh": {}, "aps": [],
             "apTotal": None,
             "switches": [], "ports": [], "clients": [], "wiredClients": [],
             "incidents": [], "radiusProfiles": [],
             "networks": [], "activations": [],
             "dpskPools": [], "identityGroups": {"rows": [], "total": 0, "complete": True},
             "policySets": [], "policies": [], "radiusGroups": [],
             "softGre": [], "ipsec": [], "edgeTunnels": []}
    # A config block that failed to read is None, which config_card renders as
    # "RUCKUS ONE did not return this" — distinct from an empty answer.
    empty.update({f"venueConfig:{key}": None for key in fetch.VENUE_CONFIG_SOURCES})
    for key, result in zip(keys, results):
        if isinstance(result, Exception):
            logger.warning("prism: %s read failed for venue %s: %s", key, venue_id, result)
            errors[key] = str(result)
            raw[key] = empty[key]
        else:
            raw[key] = result

    raw["dhcpPools"] = raw["dhcp"]["pools"]
    summary = raw["venueSummary"]
    # GET /venues/{id} carries `tags` only when the venue has some; the query
    # row's `tagList` is the same list. Either will do.
    if not raw["venue"].get("tags") and summary.get("tagList"):
        raw["venue"] = {**raw["venue"], "tags": summary["tagList"]}

    # Reassembled from the individual reads above, plus the categories whose
    # venue endpoint R1 retired and whose data now lives elsewhere (see the
    # note under fetch.VENUE_CONFIG_SOURCES), then scrubbed once.
    venue_config = {key: raw.pop(f"venueConfig:{key}", None)
                    for key in fetch.VENUE_CONFIG_SOURCES}
    dhcp_settings = raw["dhcp"]["settings"]
    venue_config.update({
        # None when the venue row did not come back, so the tab says "not
        # returned" rather than showing a block that looks deliberately empty.
        "rogueAp": ({"rogueDetection": summary.get("rogueDetection")}
                    if summary else None),
        "syslog": ({"syslogServer": summary.get("syslogServer")}
                   if summary else None),
        "syslogProfile": raw["syslogProfiles"],
        "snmp": raw["snmpProfiles"],
        "lanPorts": raw["lanPortProfiles"],
        "dhcpServiceProfile": ({**(summary.get("dhcp") or {}), **(dhcp_settings or {})}
                               if summary or dhcp_settings else None),
        # What is installed, from the AP list this report already holds —
        # GET /venues/{id}/apModels is deprecated and said nothing more.
        "models": {"models": sorted({str(ap.get("model")) for ap in raw["aps"]
                                     if ap.get("model")})},
    })
    raw["venueConfig"] = fetch.scrub_venue_config(venue_config)

    # Passphrase counts are a second, smaller fan-out: they need the pool list
    # from the round above, and only the pools this venue actually activates are
    # worth asking about. One call per pool, count only — never the rows.
    # Same two links shape.dpsk_card scopes by — activated networks, and an
    # identity group whose `propertyId` is this venue's id. Counting only the
    # first left a property-linked pool with an unknown passphrase count, which
    # then reported as "could not be read" rather than the number it has.
    activated_ids = {a.get("networkId") for a in raw["activations"] if a.get("networkId")}
    property_pool_ids = {
        g.get("dpskPoolId")
        for g in (raw["identityGroups"].get("rows") or [])
        if g.get("dpskPoolId") and g.get("propertyId") == venue_id
    }
    venue_pools = [p for p in raw["dpskPools"]
                   if (set(p.get("networkIds") or []) & activated_ids)
                   or p.get("id") in property_pool_ids]
    passphrase_counts: Dict[str, Any] = {}
    if venue_pools:
        counts = await asyncio.gather(
            *(asyncio.to_thread(fetch.dpsk_passphrase_count, r1, tenant_id, p["id"])
              for p in venue_pools),
            return_exceptions=True,
        )
        for pool, count in zip(venue_pools, counts):
            if isinstance(count, Exception):
                logger.warning("prism: passphrase count failed for pool %s: %s",
                               pool.get("id"), count)
                passphrase_counts[pool["id"]] = None
            else:
                passphrase_counts[pool["id"]] = count

    # The nested AP and client rows are flattened once, here, and every shaper
    # downstream reads the flat views.
    aps = shape.ap_views(raw["aps"], raw["apGroups"])
    clients = shape.client_views(raw["clients"])

    dpsk = shape.dpsk_card(
        raw["dpskPools"], raw["identityGroups"], raw["activations"],
        raw["networks"], venue_id, None, passphrase_counts)

    # Policy detail is a third, smaller round: it needs the scoped policy sets
    # from the DPSK card above, and only those sets' members and RADIUS groups
    # are worth fetching.
    scoped_set_ids = shape.scoped_policy_set_ids(
        dpsk["pools"], dpsk.get("otherIdentityGroups") or [], raw["policySets"])

    set_members: Dict[str, Any] = {}
    group_assignments: Dict[str, Any] = {}
    if scoped_set_ids:
        ordered = sorted(sid for sid in scoped_set_ids if sid)
        results = await asyncio.gather(
            *(asyncio.to_thread(fetch.policy_set_members, r1, tenant_id, sid)
              for sid in ordered),
            return_exceptions=True,
        )
        for sid, result in zip(ordered, results):
            set_members[sid] = [] if isinstance(result, Exception) else result

        wanted_radius = sorted({
            p.get("onMatchResponse")
            for members in set_members.values() for m in members
            for p in raw["policies"]
            if p.get("id") == m.get("policyId") and p.get("onMatchResponse")
        })
        if wanted_radius:
            results = await asyncio.gather(
                *(asyncio.to_thread(fetch.radius_group_assignments, r1, tenant_id, gid)
                  for gid in wanted_radius),
                return_exceptions=True,
            )
            for gid, result in zip(wanted_radius, results):
                group_assignments[gid] = [] if isinstance(result, Exception) else result

    policy = shape.policy_card(
        dpsk["pools"], dpsk.get("otherIdentityGroups") or [], raw["policySets"],
        raw["policies"], raw["radiusGroups"], set_members, group_assignments)

    # Which DPSK design this looks like, and each pool's default access judged
    # against it. `dpsk_mode` is the reader's toggle (the PDF passes it), and
    # None means the detected mode.
    dpsk["design"] = shape.dpsk_design(
        dpsk, raw["dpskPools"], (raw["identityGroups"] or {}).get("rows") or [],
        raw["policySets"], raw["policies"], set_members, raw["radiusGroups"],
        dpsk_mode)

    report: Dict[str, Any] = {
        "venue": shape.venue_card(raw["venue"], raw["property"], raw["units"],
                                  raw["mgmtVlan"], raw["radio"], raw["mesh"]),
        "inventory": shape.inventory_card(aps, raw["switches"]),
        "addressing": shape.addressing_card(aps, raw["switches"], raw["dhcpPools"]),
        "poe": shape.poe_card(raw["switches"], raw["ports"], aps),
        "ports": shape.port_card(raw["ports"], aps, raw["switches"]),
        "radios": shape.radio_card(aps),
        "apDetail": shape.ap_detail_card(aps, clients),
        "clients": shape.client_card(clients),
        "dpsk": dpsk,
        "policy": policy,
    }
    # Needs the flat AP views and the port list to tell a wired client from an
    # AP, and from a wireless client learned through an AP's uplink.
    # R1's own live alarms for this venue, kept apart from `verification`:
    # that is PRISM's opinion about the install, this is the platform's opinion
    # about the venue right now, and they disagree usefully.
    # Venue-level config only. Group and per-AP settings are one R1 call per
    # object — a 200-unit MDU has a per-unit AP group each — so they are
    # fetched on demand by /prism/{cid}/config/detail rather than put behind
    # every report for a tab most readers never open.
    report["config"] = shape.config_card(
        raw["venue"], raw["venueConfig"], raw["radio"], raw["mesh"],
        raw["mgmtVlan"], raw["apGroups"], len(aps), raw["radiusProfiles"])

    report["incidents"] = shape.incident_card(
        raw["incidents"], aps, raw["switches"])
    report["wiredClients"] = shape.wired_client_card(
        raw["wiredClients"], raw["ports"], aps, raw["switches"])
    report["wireless"] = shape.wireless_card(raw["networks"], raw["activations"],
                                             raw["apGroups"], aps, clients)
    # Which SSIDs are tunnelled, and to what. Attached to the rows rather than
    # passed into wireless_card, so the column can be hidden on its own.
    shape.attach_tunnels(report["wireless"]["rows"], raw["networks"], venue_id,
                         raw["softGre"], raw["ipsec"], raw["edgeTunnels"])
    # VLANs read from every other section, so it is shaped last.
    report["vlans"] = shape.vlan_card(raw["ports"], report["wireless"]["rows"],
                                      raw["mgmtVlan"], raw["dhcpPools"], aps, clients)
    # Needs the venue card's configured channel list and the observed radio
    # bands, so it is attached once both are built.
    # Did R1 hand over every AP it says the venue has? A short list makes any
    # group whose APs are missing look empty, which reads exactly like a real
    # finding — so it is recorded and the AP-group check declines on it.
    reported_total = raw["apTotal"]
    report["inventory"]["aps"]["reportedTotal"] = reported_total
    report["inventory"]["aps"]["truncated"] = bool(
        isinstance(reported_total, int) and reported_total > len(aps))
    if report["inventory"]["aps"]["truncated"]:
        logger.warning("prism: venue %s reports %s APs but the query returned %s",
                       venue_id, reported_total, len(aps))

    report["radios"]["plan"] = shape.channel_plan(
        report["venue"].get("radio") or [], aps)

    report["verification"] = checks.run_checks(report)

    # Built last, because it is a re-cut of the two sections above rather than
    # a source of anything: findings grouped by trade instead of by subsystem,
    # for the crew finishing the site rather than the engineer reading it.
    report["punchlist"] = punchlist.build(report["verification"])

    report["meta"] = {
        "venueId": venue_id,
        "tenantId": tenant_id,
        "polledAt": datetime.now(timezone.utc).isoformat(),
        "elapsedSeconds": round(time.time() - started, 1),
        "errors": errors,
        "counts": {
            "aps": len(raw["aps"]),
            "switches": len(raw["switches"]),
            "ports": len(raw["ports"]),
            "clients": len(raw["clients"]),
            "wiredClients": len(raw["wiredClients"]),
            "incidents": len(raw["incidents"]),
            "networks": len(raw["networks"]),
            "activations": len(raw["activations"]),
        },
        # What PRISM read, so the report can show its own sources. Every one is a
        # GET or a query POST.
        "sources": [
            "GET /venues/{venueId}",
            "POST /venues/query",
            "GET /venues/{venueId}/propertyConfigs",
            "GET /venues/{venueId}/units",
            "GET /venues/{venueId}/apManagementTrafficVlanSettings",
            "POST /dhcpConfigServiceProfiles/query",
            "GET /venues/{venueId}/dhcpConfigServiceProfiles/{profileId}",
            "GET /venues/{venueId}/wifiDhcpPoolUsages",
            "POST /venues/apGroups/query",
            "GET /venues/{venueId}/apRadioSettings",
            "GET /venues/{venueId}/apMeshSettings",
            *(f"GET /venues/{{venueId}}/{path}"
              for path in fetch.VENUE_CONFIG_SOURCES.values()),
            "POST /syslogServerProfiles/query",
            "POST /snmpAgentProfiles/query",
            "POST /ethernetPortProfiles/query",
            "POST /radiusServerProfiles/query",
            "POST /venues/aps/query",
            "POST /venues/switches/query",
            "POST /venues/switches/switchPorts/query",
            "POST /venues/switches/clients/query",
            "POST /venues/aps/clients/query",
            "POST /alarms/query",
            "POST /wifiNetworks/query",
            "POST /venues/wifiNetworks/query",
            "POST /dpskServices/query",
            "GET /identityGroups",
            "POST /policySets/query",
            "POST /policyTemplates/policies/query",
            "POST /radiusAttributeGroups/query",
            "POST /softGreProfiles/query",
            "POST /ipsecProfiles/query",
            "POST /tunnelServiceProfiles/query",
        ],
    }
    logger.info("prism: venue %s report built in %.1fs (%d APs, %d switches, %d ports, "
                "%d clients, %d errors)", venue_id, report["meta"]["elapsedSeconds"],
                len(raw["aps"]), len(raw["switches"]), len(raw["ports"]),
                len(raw["clients"]), len(errors))
    return report

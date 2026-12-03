"""
DPSK design — site-wide vs per-unit, the pool → policy set layout, and
whether each pool's default access suits the design.

`shape.dpsk_design` and `checks.check_dpsk_default_access` are pure, so every
case is built by hand. Runs without pytest, like the other suites:

    docker compose -f docker-compose.dev.yml run --rm --no-deps \
      -v "$PWD:/repo" -w /repo/api backend python tests/test_dpsk_design.py
"""

import sys
from pathlib import Path

API = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(API))

from services.prism import checks, shape  # noqa: E402


def _pool(pid, here, access, set_id="set-1"):
    """A pool row as dpsk_card emits it."""
    return {"id": pid, "name": pid, "networksHere": here, "policyDefaultAccess": access,
            "policySetId": set_id, "identityGroups": []}


def _design(pools, *, ssids, raw_pools=None, sets=None, mode=None, members=None,
            policies=None, radius=None):
    dpsk = {"pools": pools, "dpskSsids": [{"networkId": f"n{i}"} for i in range(ssids)]}
    raw = raw_pools if raw_pools is not None else [
        {"id": p["id"], "policySetId": p["policySetId"],
         "policyDefaultAccess": p["policyDefaultAccess"]} for p in pools]
    return shape.dpsk_design(dpsk, raw, [], sets or [{"id": "set-1", "name": "Set"}],
                             policies or [], members or {}, radius or [], mode)


def _check(design):
    return checks.check_dpsk_default_access({"dpsk": {"design": design}})


def test_ten_ssids_is_site_wide_eleven_is_per_unit():
    # A per-unit venue still has its handful of shared SSIDs, so the line is
    # comfortably above them: ten is site-wide, eleven is per-unit.
    assert _design([_pool("a", 10, True)], ssids=10)["detected"] == "site"
    assert _design([_pool("a", 11, False)], ssids=11)["detected"] == "unit"


def test_per_unit_pool_accepting_by_default_warns():
    design = _design([_pool("units", 200, True)], ssids=200)
    finding = _check(design)
    assert finding["severity"] == "warning", finding
    assert design["pools"][0]["verdicts"]["unit"]["status"] == "warning"
    assert design["pools"][0]["verdicts"]["site"]["status"] == "ok"


def test_site_wide_pool_rejecting_by_default_warns():
    design = _design([_pool("staff", 3, False)], ssids=3)
    assert _check(design)["severity"] == "warning"


def test_matching_default_access_is_ok_in_both_designs():
    assert _check(_design([_pool("units", 200, False)], ssids=200))["severity"] == "ok"
    assert _check(_design([_pool("staff", 3, True)], ssids=3))["severity"] == "ok"


def test_shared_ssid_pool_on_a_per_unit_venue_is_judged_site_wide():
    # The amenity pool beside the per-unit pool should ACCEPT, not REJECT.
    design = _design([_pool("units", 200, False, "set-u"), _pool("amenity", 4, True, "set-a")],
                     ssids=204, sets=[{"id": "set-u"}, {"id": "set-a"}])
    roles = {p["id"]: p["roles"]["unit"] for p in design["pools"]}
    assert roles == {"units": "unit", "amenity": "site"}, roles
    assert _check(design)["severity"] == "ok"


def test_override_flips_the_judgement_and_says_so():
    design = _design([_pool("staff", 3, True)], ssids=3, mode="unit")
    assert design["mode"] == "unit" and design["overridden"]
    finding = _check(design)
    assert finding["severity"] == "warning"
    assert "set by the reader" in finding["summary"], finding
    # An unknown mode is ignored rather than trusted.
    assert _design([_pool("staff", 3, True)], ssids=3, mode="bogus")["mode"] == "site"


def test_pool_without_a_set_is_not_judged():
    design = _design([_pool("open", 3, False, None)], ssids=3)
    assert design["pools"][0]["verdicts"]["site"]["status"] == "na"
    assert _check(design)["severity"] == "skipped"


def test_per_unit_pool_with_no_set_warns_and_names_the_stray_set():
    # Live 2026-12-03: 54 unit SSIDs, a 55-policy set attached to nothing.
    design = _design([_pool("units", 54, True, None)], ssids=54, raw_pools=[{"id": "units"}],
                     sets=[{"id": "stray", "name": "Per-unit", "mappedPolicyCount": 55,
                            "assignmentCount": 0}])
    assert design["pools"][0]["verdicts"]["unit"]["status"] == "warning"
    assert design["unattachedSets"] == [{"id": "stray", "name": "Per-unit", "policyCount": 55}]
    finding = _check(design)
    assert finding["severity"] == "warning" and "Per-unit (55 policies)" in finding["summary"], finding
    # The same pool read as site-wide is simply not judged.
    assert design["pools"][0]["verdicts"]["site"]["status"] == "na"


def test_layout_shared_set_counts_pools_at_other_venues():
    pools = [_pool("here", 200, False, "global")]
    raw = [{"id": "here", "policySetId": "global", "policyDefaultAccess": False},
           {"id": "elsewhere", "policySetId": "global", "policyDefaultAccess": True}]
    design = _design(pools, ssids=200, raw_pools=raw, sets=[{"id": "global"}])
    assert design["layout"] == "shared"
    assert design["pools"][0]["setPoolsOnTenant"] == 2
    # One set behind pools that disagree on default access is worth saying.
    assert design["sets"][0]["defaultAccessMixed"] is True


def test_layout_one_set_per_pool():
    pools = [_pool("a", 200, False, "set-a"), _pool("b", 3, True, "set-b")]
    design = _design(pools, ssids=203, sets=[{"id": "set-a"}, {"id": "set-b"}])
    assert design["layout"] == "per-pool"


def test_set_found_through_external_assignment_alone():
    # R1 can leave the pool row without policySetId; the set's assignment
    # still names the pool, and that is enough to place it.
    pool = _pool("a", 3, True, None)
    sets = [{"id": "set-x", "externalAssignments": [{"identityId": ["a"]}]}]
    design = _design([pool], ssids=3, raw_pools=[{"id": "a"}], sets=sets)
    assert design["pools"][0]["setId"] == "set-x", design


def test_radius_coverage_is_counted():
    members = {"set-1": [{"policyId": "p1"}, {"policyId": "p2"}, {"policyId": "p3"}]}
    policies = [{"id": "p1", "onMatchResponse": "rg"}, {"id": "p2"},
                {"id": "p3", "onMatchResponse": "rg-gone"}]
    design = _design([_pool("a", 3, True)], ssids=3, members=members, policies=policies,
                     radius=[{"id": "rg"}])
    p = design["pools"][0]
    assert (p["policyCount"], p["radiusGroupCount"], p["policiesWithoutRadius"],
            p["policiesWithMissingRadius"]) == (3, 1, 1, 1), p


def test_policy_chain_warns_on_a_policy_with_no_radius_group():
    report = {"policy": {"inUse": True, "setCount": 1, "sets": [
        {"name": "Set", "unresolvedPolicyIds": [],
         "policies": [{"policy": "p1", "radiusGroupUnset": True}]}]}}
    finding = checks.check_policy_chain_resolves(report)
    assert finding["severity"] == "warning", finding
    assert "no RADIUS group" in str(finding["evidence"])


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        try:
            fn()
            print(f"  ok    {name}")
        except AssertionError as exc:
            failures += 1
            print(f"  FAIL  {name}\n        {exc}")
    print(f"\n{failures} failure(s)")
    sys.exit(1 if failures else 0)

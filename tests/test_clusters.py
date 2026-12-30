"""Operational problem groups (ProblemCluster) inside a taxonomy bucket (offline, invented messages).

The lexical scores here come from deterministic invented fixtures; MIN_SCORE is not an empirically validated
threshold and a score never certifies that two reports describe the same problem.
"""
import pytest
from django.core.exceptions import PermissionDenied

from feedback.models import ClusterEvent, ClusterMembership, IssueMention, ProblemCluster
from feedback.services import acceptance, clusters
from feedback.services.actions import ActionError
from feedback.services.grouping import get_or_create_issue
from tests import factories
from tests.v5 import obs, out, run_with

pytestmark = pytest.mark.django_db

CRASH_PLAYLIST = ["the app crashes when I open a shared playlist", "app crashes opening a shared playlist again",
                  "crashes every time I open the shared playlist"]
CRASH_CAR = ["the app crashes when I connect to my car", "app crashes as soon as the car connects"]


def crash(text):
    m, a = run_with(out([obs("application_errors.app_crash", text, desc=f"The customer reports: {text}.")]), text)
    return a.observations.get()


@pytest.fixture
def crashes():
    return [crash(t) for t in CRASH_PLAYLIST], [crash(t) for t in CRASH_CAR]


def test_two_reviewed_groups_in_one_bucket_count_distinct_roots(manager, crashes):
    playlist, car = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    g1 = clusters.create_cluster(manager, issue=bucket, title="Crash on shared playlists", from_observation=playlist[0])
    g2 = clusters.create_cluster(manager, issue=bucket, title="Crash on car connect", from_observation=car[0])
    for o in playlist[1:]:
        clusters.assign(g1, manager, observation=o)
    clusters.assign(g2, manager, observation=car[1])
    rows = {r["cluster"].pk: r for r in clusters.cluster_rows(bucket)}
    assert rows[g1.pk]["counted_roots"] is None and rows[g1.pk]["trusted"] is False  # candidates are not counted
    clusters.accept_cluster(g1, manager, "reviewed")
    clusters.accept_cluster(g2, manager, "reviewed")
    rows = {r["cluster"].pk: r for r in clusters.cluster_rows(bucket)}
    assert (rows[g1.pk]["counted_roots"], rows[g2.pk]["counted_roots"]) == (3, 2)
    # the bucket still counts each root once; the groups only split it
    assert IssueMention.objects.filter(issue=bucket, is_active=True).values("message").distinct().count() == 5


def test_suggestions_are_inspectable_and_never_applied(manager, crashes):
    playlist, car = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    g1 = clusters.create_cluster(manager, issue=bucket, title="Crash on shared playlists", from_observation=playlist[0],
                                 accept=True)
    clusters.assign(g1, manager, observation=playlist[1])
    s = clusters.suggest_for_observation(playlist[2])
    assert s["policy"] == "cluster-tfidf-v1" and s["bucket"] == "application_errors.app_crash"
    assert s["candidates"][0]["cluster_id"] == g1.pk and 0 < s["candidates"][0]["score"] <= 1
    assert "does not show" in s["note"]
    assert not ClusterMembership.objects.filter(observation=playlist[2]).exists()  # nothing assigned automatically
    assert ProblemCluster.objects.count() == 1  # and nothing created


def test_unmatched_intelligible_observation_is_proposed_as_a_new_group(manager, crashes):
    playlist, _ = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    clusters.create_cluster(manager, issue=bucket, title="Crash on shared playlists", from_observation=playlist[0])
    other = crash("it force-closes whenever my headphones pair")
    s = clusters.suggest_for_observation(other)
    assert s["candidates"] == [] and s["recommendation"] == "propose_new_group"
    assert other in list(clusters.discovery_queue()) and not other.memberships.exists()


def test_lexical_overlap_can_suggest_a_different_problem(manager, crashes):
    """LIMITATION, shown deliberately: a different crash worded like the group's members gets a candidate score.
    That is why a person must review every suggestion; the score is not semantic equivalence."""
    playlist, car = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    clusters.create_cluster(manager, issue=bucket, title="Crash on shared playlists", from_observation=playlist[0])
    s = clusters.suggest_for_observation(car[0])
    assert s["candidates"] and s["candidates"][0]["score"] >= clusters.MIN_SCORE
    assert not car[0].memberships.exists()


def test_taxonomy_gap_is_discoverable_and_groupable_without_being_counted(manager):
    text = "the lyrics drift out of sync after the latest version"
    m, a = run_with(out([obs("content_catalog.other", "lyrics drift out of sync", mapping="taxonomy_gap")]), text)
    o = a.observations.get()
    assert o in list(clusters.discovery_queue()) and not IssueMention.objects.exists()
    g = clusters.create_cluster(manager, issue=get_or_create_issue("content_catalog", "other"),
                                title="Lyrics out of sync", from_observation=o)
    clusters.accept_cluster(g, manager, "real recurring problem, no subtype")
    row = next(r for r in clusters.cluster_rows() if r["cluster"].pk == g.pk)
    assert row["active_members"] == 1 and row["counted_roots"] == 0  # pending observation: grouped, not counted
    assert not IssueMention.objects.exists()


def test_reassignment_and_merge_keep_history(manager, crashes):
    playlist, car = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    g1 = clusters.create_cluster(manager, issue=bucket, title="A", from_observation=playlist[0], accept=True)
    g2 = clusters.create_cluster(manager, issue=bucket, title="B", from_observation=car[0], accept=True)
    clusters.assign(g2, manager, observation=playlist[0], note="actually a car problem")  # reassign
    old = ClusterMembership.objects.get(observation=playlist[0], is_active=False)
    assert old.cluster == g1 and old.ended_by == manager and "reassigned" in old.end_reason
    assert ClusterMembership.objects.get(observation=playlist[0], is_active=True).cluster == g2
    clusters.merge(g2, g1, manager, "same underlying crash")
    g2.refresh_from_db()
    assert g2.state == "merged" and g2.merged_into == g1
    assert set(ClusterMembership.objects.filter(cluster=g1, is_active=True).values_list("observation", flat=True)) == \
        {playlist[0].pk, car[0].pk}
    assert ClusterMembership.objects.filter(cluster=g2).count() == 2  # ended rows kept
    actions = list(ClusterEvent.objects.values_list("action", flat=True))
    assert {"create", "accept", "assign", "remove_member", "merge", "absorb"} <= set(actions)
    assert clusters.grouping_revision() == ClusterEvent.objects.latest("id").pk


def test_one_root_counts_once_per_group(manager):
    text = "the app crashes on start and crashes again on shuffle"
    m, a = run_with(out([obs("application_errors.app_crash", "the app crashes on start")]), text)
    bucket = get_or_create_issue("application_errors", "app_crash")
    g = clusters.create_cluster(manager, issue=bucket, title="Crash", from_observation=a.observations.get(),
                                accept=True)
    legacy = factories.analysed_message(factories.batch(), m.created_at, ("application_errors.app_crash",))
    clusters.assign(g, manager, mention=IssueMention.objects.get(message=legacy))  # a legacy mention, by a manager
    row = next(r for r in clusters.cluster_rows(bucket) if r["cluster"].pk == g.pk)
    assert row["counted_roots"] == 2 and row["active_members"] == 2
    assert clusters.assign(g, manager, observation=a.observations.get()).cluster == g  # idempotent, no duplicate
    assert ClusterMembership.objects.filter(cluster=g, is_active=True).count() == 2


def test_legacy_mentions_are_never_assigned_automatically(manager):
    legacy = factories.analysed_message(factories.batch(), factories.message().created_at,
                                        ("application_errors.app_crash",))
    bucket = get_or_create_issue("application_errors", "app_crash")
    clusters.create_cluster(manager, issue=bucket, title="Crash")
    assert not ClusterMembership.objects.filter(mention__message=legacy).exists()
    assert clusters.unassigned_counts(bucket)["legacy_unassigned"] == 1


def test_wrong_bucket_rejected_and_invalid_observations_not_groupable(manager, crashes):
    playlist, _ = crashes
    other = get_or_create_issue("billing_subscription", "unexpected_charge")
    g = clusters.create_cluster(manager, issue=other, title="Charges")
    with pytest.raises(ActionError, match="own taxonomy bucket"):
        clusters.assign(g, manager, observation=playlist[0])
    m, a = run_with(out([obs("billing_subscription.unexpected_charge", "words never written")]), "charged twice")
    with pytest.raises(ActionError, match="invalid"):
        clusters.assign(g, manager, observation=a.observations.get())


def test_only_managers_change_groups(analyst, viewer, manager, crashes):
    playlist, _ = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    for user in (analyst, viewer):
        with pytest.raises(PermissionDenied):
            clusters.create_cluster(user, issue=bucket, title="x")
    g = clusters.create_cluster(manager, issue=bucket, title="x")
    for user in (analyst, viewer):
        with pytest.raises(PermissionDenied):
            clusters.assign(g, user, observation=playlist[0])
        with pytest.raises(PermissionDenied):
            clusters.accept_cluster(g, user)


def test_rejected_observation_stops_counting_in_its_group(manager, analyst, crashes):
    playlist, _ = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    g = clusters.create_cluster(manager, issue=bucket, title="Crash", from_observation=playlist[0], accept=True)
    acceptance.decide(playlist[0], analyst, "rejected", "not a crash on reflection")
    row = next(r for r in clusters.cluster_rows(bucket) if r["cluster"].pk == g.pk)
    assert row["counted_roots"] == 0 and row["active_members"] == 1  # membership kept as history, not counted


def test_cluster_api_reads_for_all_and_changes_for_managers(api, viewer, manager, crashes):
    playlist, _ = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    api.force_authenticate(viewer)
    assert api.post("/api/clusters/", {"issue": bucket.pk, "title": "x"}, format="json").status_code == 403
    api.force_authenticate(manager)
    r = api.post("/api/clusters/", {"issue": bucket.pk, "title": "<b>Crash</b>", "observation": playlist[0].pk},
                 format="json")
    assert r.status_code == 201 and r.json()["state"] == "candidate" and r.json()["trusted"] is False
    cid = r.json()["id"]
    api.force_authenticate(viewer)
    assert api.get(f"/api/clusters/{cid}/").status_code == 200
    assert api.post(f"/api/clusters/{cid}/accept/", {}, format="json").status_code == 403
    disc = api.get("/api/clusters/discovery/").json()
    assert disc["results"][0]["suggestions"]["policy"] == "cluster-tfidf-v1"


def test_cluster_pages_escape_and_hide_manager_forms(client, viewer, manager, crashes):
    playlist, _ = crashes
    bucket = get_or_create_issue("application_errors", "app_crash")
    g = clusters.create_cluster(manager, issue=bucket, title="<script>alert(1)</script>", from_observation=playlist[0])
    client.force_login(viewer)
    html = client.get(f"/clusters/{g.pk}/").content.decode()
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "Accept group" not in html and "Only managers can change problem groups" in html
    assert client.get("/clusters/discovery/").status_code == 200
    client.force_login(manager)
    assert "Accept group" in client.get(f"/clusters/{g.pk}/").content.decode()

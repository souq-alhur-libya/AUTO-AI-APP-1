from app.authz.policy import authorize, permissions_for


def test_unknown_roles_default_deny():
    assert permissions_for("superuser-from-client") == frozenset()
    assert not authorize("superuser-from-client", "project.read").allowed


def test_roles_have_separated_capabilities():
    assert authorize("reviewer", "plan.approve").allowed
    assert not authorize("reviewer", "dispatch.submit").allowed
    assert authorize("operator", "dispatch.submit").allowed
    assert not authorize("operator", "plan.approve").allowed
    assert authorize("auditor", "audit.read").allowed
    assert not authorize("auditor", "task.update").allowed


def test_separation_of_duties_requires_distinct_known_identities():
    assert authorize("reviewer", "action.approve", actor_id="r1", requester_id="p1", require_separation=True).allowed
    same = authorize("reviewer", "action.approve", actor_id="p1", requester_id="p1", require_separation=True)
    assert not same.allowed and same.reason == "separation_of_duties_required"
    missing = authorize("reviewer", "action.approve", require_separation=True)
    assert not missing.allowed and missing.reason == "identity_context_required"

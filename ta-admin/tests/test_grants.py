from safarhub_admin.grants import Grant, ROLE_NAMES, can_assign, has_grant


def test_role_catalog_is_shared_and_stable():
    assert ROLE_NAMES == {
        "SOURCE_ADMIN", "ROUTE_EDITOR", "REVIEWER", "BOOKING_SUPPORT",
        "OPS", "RELEASE_APPROVER", "AUDITOR", "ACCESS_ADMIN",
    }


def test_grants_use_repository_environment_keys():
    Grant("OPS", "prod", "global", "*")
    for environment in ("staging", "production"):
        try:
            Grant("OPS", environment, "global", "*")
        except ValueError:
            continue
        raise AssertionError(f"unsupported environment accepted: {environment}")


def test_grant_matches_environment_and_owner_scope():
    grants = [Grant("SOURCE_ADMIN", "test", "source", "channel-1")]

    assert has_grant(grants, "SOURCE_ADMIN", "test", "source", "channel-1")
    assert not has_grant(grants, "SOURCE_ADMIN", "dev", "source", "channel-1")
    assert not has_grant(grants, "SOURCE_ADMIN", "test", "source", "channel-2")


def test_global_grant_covers_owner_scopes_only_in_its_environment():
    grants = [Grant("OPS", "test", "global", "*")]

    assert has_grant(grants, "OPS", "test", "service", "raw-api")
    assert not has_grant(grants, "OPS", "dev", "service", "raw-api")


def test_access_admin_can_assign_only_scopes_they_administer_and_not_self():
    manager = [Grant("ACCESS_ADMIN", "test", "source", "channel-1")]
    requested = Grant("REVIEWER", "test", "source", "channel-1")

    assert can_assign(manager, "test", "someone-else", "manager", requested)
    assert not can_assign(manager, "test", "manager", "manager", requested)
    assert not can_assign(manager, "test", "someone-else", "manager", Grant("OPS", "test", "global", "*"))
    assert not can_assign(manager, "dev", "someone-else", "manager", requested)

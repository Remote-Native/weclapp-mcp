import pytest

from weclapp_mcp.validation import (
    ValidationError,
    check_entity,
    check_filters,
    check_id,
    check_page_size,
    check_properties,
    check_sort,
)


def test_entity_known_and_operation_allowed():
    assert check_entity("party", "list") == "party"
    assert check_entity("salesOrder", "get") == "salesOrder"


@pytest.mark.parametrize("bad", ["", "../etc", "party/count", "party?x=1", "nope", "Party", "party "])
def test_entity_rejects_unknown_or_unsafe(bad):
    with pytest.raises(ValidationError):
        check_entity(bad, "list")


def test_entity_rejects_unsupported_operation():
    with pytest.raises(ValidationError):
        check_entity("party", "delete")


@pytest.mark.parametrize("ok", ["1", "4711", "abc-123_X"])
def test_id_ok(ok):
    assert check_id(ok) == ok


@pytest.mark.parametrize("bad", ["", "1/2", "../1", "1?a=b", "a" * 65, "1 2", "1#x"])
def test_id_rejects(bad):
    with pytest.raises(ValidationError):
        check_id(bad)


def test_filters_accept_documented_forms():
    f = {
        "name-ilike": "%acme%",
        "customerNumber-notnull": "",
        "or-name-eq": "a",
        "orGroup1-name-eq": "b",
        "customAttribute4587.value-eq": "OPTION1",
        "createdDate-gt": 1398436281262,
        "id-in": ["1", "2"],
    }
    out = check_filters(f)
    assert out["name-ilike"] == "%acme%"
    assert out["id-in"] == '["1", "2"]'
    assert out["createdDate-gt"] == "1398436281262"
    assert out["customerNumber-notnull"] == ""


@pytest.mark.parametrize(
    "bad", ["name", "name-", "-eq", "name-regex", "na me-eq", "name-eq&x=1", "a/b-eq", "x;y-eq", "1name-eq"]
)
def test_filters_reject_bad_keys(bad):
    with pytest.raises(ValidationError):
        check_filters({bad: "v"})


def test_filters_none_is_empty():
    assert check_filters(None) == {}


def test_sort():
    assert check_sort("-lastModifiedDate,name") == "-lastModifiedDate,name"
    assert check_sort(None) is None
    with pytest.raises(ValidationError):
        check_sort("name;drop")


def test_properties():
    assert check_properties("id,name,addresses.city") == "id,name,addresses.city"
    assert check_properties(None) is None
    with pytest.raises(ValidationError):
        check_properties("id name")


@pytest.mark.parametrize("n,ok", [(1, True), (100, True), (1000, True), (0, False), (1001, False), (-5, False)])
def test_page_size(n, ok):
    if ok:
        assert check_page_size(n) == n
    else:
        with pytest.raises(ValidationError):
            check_page_size(n)

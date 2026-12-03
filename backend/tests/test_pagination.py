"""List pagination: bounded pages and clamped client input."""

from backend.services.applications import _paginate_items


def _rows(count: int) -> list[dict]:
    return [{"id": index} for index in range(count)]


def test_slices_requested_page():
    payload = _paginate_items(_rows(60), page=2, page_size=25)

    assert payload["total"] == 60
    assert payload["total_pages"] == 3
    assert payload["page"] == 2
    assert [row["id"] for row in payload["items"]] == list(range(25, 50))


def test_page_size_is_capped_and_floor_is_one():
    payload = _paginate_items(_rows(500), page=0, page_size=10_000)

    assert payload["page"] == 1
    assert payload["page_size"] == 100
    assert len(payload["items"]) == 100


def test_page_beyond_the_end_returns_the_last_page():
    payload = _paginate_items(_rows(30), page=99, page_size=25)

    assert payload["page"] == 2
    assert [row["id"] for row in payload["items"]] == list(range(25, 30))


def test_empty_list_has_no_pages():
    payload = _paginate_items([], page=3, page_size=25)

    assert payload == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 25,
        "total_pages": 0,
    }


def test_non_numeric_input_falls_back_to_defaults():
    payload = _paginate_items(_rows(5), page="bad", page_size=None)

    assert payload["page"] == 1
    assert payload["page_size"] == 25
    assert payload["total"] == 5

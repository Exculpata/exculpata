"""Two clashing calendar dates and an optional intra-document relative anchor."""
REPORTS = (
    "Alex Example delivered the parcel at Cedar Depot on April 18, 2034.",
    "Alex Example delivered the parcel at Cedar Depot on April 19, 2034.",
)
FOLLOWUP = "The next morning Alex Example inspected the parcel."


def admit_timeline(client, slug, names, followup):
    files = [("files", (name, text.encode(), "text/plain"))
             for name, text in zip(names, REPORTS, strict=True)]
    files.append(("files", followup))
    result = client.post(f"/matters/{slug}/uploads", files=files)
    assert result.status_code == 200, result.status_code


def timeline_person(client, slug):
    response = client.post(f"/matters/{slug}/entities/actions", data={
        "action": "create", "display_name": "Alex Example", "entity_type": "person",
    }, follow_redirects=False)
    assert response.status_code == 303
    return response


def unanchored_timeline(client):
    response = client.post("/matters", data={
        "name": "Synthetic timeline browser", "descriptor": "Synthetic source chronology",
    }, follow_redirects=False)
    assert response.status_code == 303
    slug = response.headers["location"].split("/")[2]
    admit_timeline(client, slug, ("first.txt", "second.txt"), ("undated.txt", FOLLOWUP.encode(), "text/plain"))
    timeline_person(client, slug)
    return slug

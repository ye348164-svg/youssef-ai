"""Chat attachment upload: stored safely, analysis limits stated plainly."""


def test_upload_attachment_stores_in_workspace(client, workspace_dir):
    response = client.post(
        "/api/files/upload",
        files={"file": ("../../photo.png", b"not-a-real-png", "image/png")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "image"
    assert body["size"] == len(b"not-a-real-png")
    assert body["path"].startswith("uploads/")
    assert ".." not in body["path"]
    assert body["analysis_supported"] is False
    assert "لسه مش مفعّل" in body["message"]
    assert (workspace_dir / body["path"]).read_bytes() == b"not-a-real-png"


def test_upload_attachment_rejects_empty(client):
    response = client.post(
        "/api/files/upload",
        files={"file": ("empty.mp4", b"", "video/mp4")},
    )
    assert response.status_code == 400

"""The bilingual shell and the projects screen, as served."""

from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(encoding="utf-8")


def test_language_toggle_switches_direction_and_labels():
    assert 'class="btn ghost lang-toggle"' in HTML
    assert "document.documentElement.dir = chosen === 'en' ? 'ltr' : 'rtl'" in HTML
    assert "localStorage.setItem('youssef.lang', chosen)" in HTML
    # every nav screen has both languages
    for view in ("chat", "dash", "tasks", "projects", "memory", "approvals",
                  "lessons", "context", "audit", "settings"):
        assert f'data-i18n="nav.{view}"' in HTML
        assert f"'nav.{view}':" in HTML
    assert "'nav.projects':'Projects'" in HTML
    assert "'head.audit':'Audit log'" in HTML


def test_projects_screen_is_wired_to_the_api():
    assert 'id="view-projects"' in HTML
    assert 'data-view="projects"' in HTML
    assert "fetch('/api/projects')" in HTML
    assert "/milestones" in HTML
    assert "project_id: openProjectId" in HTML
    assert "if (view === 'projects') soon(loadProjects);" in HTML


def test_home_serves_the_bilingual_page(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "lang-toggle" in page.text
    assert "view-projects" in page.text

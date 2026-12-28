"""Project management: real projects that agent tasks belong to.

A project is a named body of work with a status, milestones, and the agent
tasks queued under it. Nothing here is decorative: creating a project,
adding a milestone, queueing a task under it and reading the summary all
go through the same database the agent itself uses, so the counts a person
sees are the counts of tasks that really ran.
"""

from .db import connect


def _owner_id():
    from .users import current_user_id

    return current_user_id()

PROJECT_STATUSES = ("active", "paused", "done", "archived")
MILESTONE_STATUSES = ("open", "done")


def _project_row(row) -> dict:
    return dict(row)


def create_project(name: str, description: str = "") -> dict:
    title = (name or "").strip()
    if not title:
        raise ValueError("project name is empty")
    with connect() as c:
        cur = c.execute(
            "INSERT INTO projects(name, description, user_id) VALUES (?, ?, ?)",
            (title[:200], (description or "").strip()[:2000], _owner_id()),
        )
        project_id = cur.lastrowid
    return get_project(project_id)


def get_project(project_id: int) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM projects WHERE id=? AND user_id IS ?", (project_id, _owner_id())).fetchone()
        if row is None:
            return None
        project = _project_row(row)
        project["milestones"] = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM milestones WHERE project_id=? ORDER BY id", (project_id,)
            )
        ]
        counts = c.execute(
            "SELECT status, COUNT(*) AS n FROM tasks WHERE project_id=? GROUP BY status",
            (project_id,),
        ).fetchall()
        project["task_counts"] = {r["status"]: r["n"] for r in counts}
        project["task_total"] = sum(project["task_counts"].values())
        project["tasks"] = [
            dict(r)
            for r in c.execute(
                "SELECT id, goal, status, kind, parent_id, created_at, updated_at "
                "FROM tasks WHERE project_id=? ORDER BY id DESC LIMIT 50",
                (project_id,),
            )
        ]
    return project


def list_projects(status: str | None = None) -> list[dict]:
    with connect() as c:
        if status:
            rows = c.execute(
                "SELECT * FROM projects WHERE status=? AND user_id IS ? ORDER BY id DESC", (status, _owner_id())
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM projects WHERE user_id IS ? ORDER BY id DESC", (_owner_id(),)).fetchall()
        projects = []
        for row in rows:
            project = _project_row(row)
            counts = c.execute(
                "SELECT status, COUNT(*) AS n FROM tasks WHERE project_id=? GROUP BY status",
                (project["id"],),
            ).fetchall()
            project["task_counts"] = {r["status"]: r["n"] for r in counts}
            project["task_total"] = sum(project["task_counts"].values())
            done = c.execute(
                "SELECT COUNT(*) AS n FROM milestones WHERE project_id=? AND status='done'",
                (project["id"],),
            ).fetchone()["n"]
            total = c.execute(
                "SELECT COUNT(*) AS n FROM milestones WHERE project_id=?", (project["id"],)
            ).fetchone()["n"]
            project["milestones_done"] = done
            project["milestones_total"] = total
            projects.append(project)
    return projects


def update_project(project_id: int, name: str | None = None,
                   description: str | None = None, status: str | None = None) -> dict | None:
    if status is not None and status not in PROJECT_STATUSES:
        raise ValueError(f"project status must be one of {PROJECT_STATUSES}")
    with connect() as c:
        row = c.execute("SELECT * FROM projects WHERE id=? AND user_id IS ?", (project_id, _owner_id())).fetchone()
        if row is None:
            return None
        c.execute(
            "UPDATE projects SET name=?, description=?, status=?, "
            "updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (
                (name.strip()[:200] if name and name.strip() else row["name"]),
                (description.strip()[:2000] if description is not None else row["description"]),
                status or row["status"],
                project_id,
            ),
        )
    return get_project(project_id)


def delete_project(project_id: int) -> bool:
    """Delete the project and its milestones; its tasks stay, unlinked.

    Deleting a project must not delete the record of work the agent did, so
    tasks keep their rows with project_id cleared.
    """
    with connect() as c:
        row = c.execute("SELECT id FROM projects WHERE id=? AND user_id IS ?", (project_id, _owner_id())).fetchone()
        if row is None:
            return False
        c.execute("UPDATE tasks SET project_id=NULL WHERE project_id=?", (project_id,))
        c.execute("DELETE FROM milestones WHERE project_id=?", (project_id,))
        c.execute("DELETE FROM projects WHERE id=?", (project_id,))
    return True


def add_milestone(project_id: int, title: str, due: str = "") -> dict | None:
    text = (title or "").strip()
    if not text:
        raise ValueError("milestone title is empty")
    with connect() as c:
        if c.execute("SELECT id FROM projects WHERE id=? AND user_id IS ?", (project_id, _owner_id())).fetchone() is None:
            return None
        cur = c.execute(
            "INSERT INTO milestones(project_id, title, due) VALUES (?, ?, ?)",
            (project_id, text[:300], (due or "").strip()[:40]),
        )
        milestone_id = cur.lastrowid
        row = c.execute("SELECT * FROM milestones WHERE id=?", (milestone_id,)).fetchone()
    return dict(row)


def set_milestone_status(project_id: int, milestone_id: int, status: str) -> dict | None:
    if status not in MILESTONE_STATUSES:
        raise ValueError(f"milestone status must be one of {MILESTONE_STATUSES}")
    with connect() as c:
        # Ownership is part of the update: knowing another user's
        # project/milestone ids must not let a caller change them.
        if c.execute(
            "SELECT id FROM projects WHERE id=? AND user_id IS ?",
            (project_id, _owner_id()),
        ).fetchone() is None:
            return None
        cur = c.execute(
            "UPDATE milestones SET status=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND project_id=?",
            (status, milestone_id, project_id),
        )
        if cur.rowcount == 0:
            return None
        row = c.execute("SELECT * FROM milestones WHERE id=?", (milestone_id,)).fetchone()
    return dict(row)


def project_exists(project_id: int | None) -> bool:
    if project_id is None:
        return True
    with connect() as c:
        return c.execute(
            "SELECT id FROM projects WHERE id=? AND user_id IS ?",
            (project_id, _owner_id()),
        ).fetchone() is not None

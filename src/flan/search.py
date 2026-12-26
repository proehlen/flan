"""Task search — case-insensitive substring matching across all task fields.

Implements the search feature from design.md: a task matches when **every**
search term appears as a case-insensitive substring of **at least one** task
field (AND across terms, OR across fields within a term). All fields are
searchable — label, description, dates, status, commit, assignee, session ID,
and recurrence schedule fields (interval, unit, anchor day).

UUID fields are **not** searchable: the task's own ID, ``depends_on`` IDs,
and ``recurrence_spawned_id``. UUIDs are random hex strings, so including
them would make any short hex search term match too many tasks. Use the
go-to-ID function (key: G in the TUI) to navigate directly by ID.

Example: searching "foo bar" matches a task where "foo" is in the label and
"bar" is in the description. A task containing only "foo" (and not "bar"
anywhere) does not match.
"""

from __future__ import annotations

from flan.model import FlanFile, Task


def _task_searchable_text(task: Task) -> list[str]:
    """Return all searchable field values for a task as lowercase strings.

    Every persisted field is included, converted to its string representation.
    None values are skipped. Dates and datetimes use ISO format.

    UUID fields are deliberately excluded: the task's own ID, ``depends_on``
    IDs, and ``recurrence_spawned_id``. UUIDs are random hex strings, so
    including them would make any short hex search term match too many
    tasks. Use the go-to-ID function (key: G) to navigate by ID instead.
    """
    fields: list[str] = [
        task.label,
        task.status.value,
    ]
    if task.description is not None:
        fields.append(task.description)
    if task.begin_date is not None:
        fields.append(task.begin_date.isoformat())
    if task.target_date is not None:
        fields.append(task.target_date.isoformat())
    if task.commit is not None:
        fields.append(task.commit)
    if task.status_changed_at is not None:
        fields.append(task.status_changed_at.isoformat())
    if task.assignee is not None:
        fields.append(task.assignee)
    if task.session_id is not None:
        fields.append(task.session_id)
    if task.recurrence_interval is not None:
        fields.append(str(task.recurrence_interval))
    if task.recurrence_unit is not None:
        fields.append(task.recurrence_unit.value)
    if task.recurrence_anchor_day is not None:
        fields.append(str(task.recurrence_anchor_day))
    return [f.lower() for f in fields]


def task_matches(task: Task, terms: list[str]) -> bool:
    """Check whether a task matches all search terms.

    Each term must appear as a case-insensitive substring of at least one
    task field. All terms must match for the task to be included.
    """
    if not terms:
        return False
    haystack = _task_searchable_text(task)
    for term in terms:
        term_lower = term.lower()
        if not any(term_lower in field for field in haystack):
            return False
    return True


def search_tasks(flan_files: list[FlanFile], query: str) -> list[Task]:
    """Search all tasks across the given flan files.

    Splits ``query`` on whitespace into terms. Returns tasks where every
    term matches at least one field (case-insensitive substring). An empty
    query returns no results. Tasks appear in file order, grouped by file
    in the order the files are passed.
    """
    terms = query.split()
    if not terms:
        return []
    results: list[Task] = []
    for flan_file in flan_files:
        for task in flan_file.tasks.values():
            if task_matches(task, terms):
                results.append(task)
    return results

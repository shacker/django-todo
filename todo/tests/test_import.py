import datetime
import io
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from todo.models import Task, TaskList
from todo.operations.csv_importer import CSVImporter


"""
Exercise the "Import CSV" feature, which shares a functional module that serves
both the `import_csv` management command and the "Import CSV" web interface.
"""


@pytest.fixture
def import_setup(todo_setup, db):
    app_path = Path(__file__).resolve().parent.parent
    filepath = Path(app_path, "tests/data/csv_import_data.csv")
    with filepath.open(mode="r", encoding="utf-8-sig") as fileobj:
        importer = CSVImporter()
        results = importer.upsert(fileobj, as_string_obj=True)
        assert results
    return {"results": results}


@pytest.mark.django_db
def test_setup(todo_setup):
    """Confirm what we should have from conftest, prior to importing CSV."""
    assert TaskList.objects.all().count() == 2
    assert Task.objects.all().count() == 6


@pytest.mark.django_db
def test_import(import_setup):
    """Confirm that importing the CSV gave us two more rows (one should have been skipped)"""
    assert Task.objects.all().count() == 8  # 2 out of 3 rows should have imported; one was an error


@pytest.mark.django_db
def test_report(import_setup):
    """Confirm that importing the CSV returned expected report messaging."""

    results = import_setup["results"]

    assert "Processed 3 CSV rows" in results["summaries"]
    assert "Created 2 rows" in results["summaries"]
    assert "Skipped 1 rows" in results["summaries"]

    assert isinstance(results["errors"], list)
    assert len(results["errors"]) == 1
    assert (
        results["errors"][0].get(3)[0]
        == "Could not convert Created Date 2015-06-248 to valid date instance"
    )

    assert (
        'Created task 7: "Make dinner" in list "Zip" (group "Workgroup One")' in results["upserts"]
    )
    assert (
        'Created task 8: "Bake bread" in list "Zip" (group "Workgroup One")' in results["upserts"]
    )


@pytest.mark.django_db
def test_inserted_row(import_setup):
    """Confirm that one inserted row is exactly right."""
    task = Task.objects.get(title="Make dinner", task_list__name="Zip")
    assert task.created_by == get_user_model().objects.get(username="u1")
    assert task.assigned_to.filter(username="u1").exists()
    assert not task.completed
    assert task.note == "This is note one"
    assert task.priority == 3
    assert task.created_date == datetime.datetime.today().date()


CSV_HEADER = (
    "Title,Group,Task List,Created By,Created Date,Due Date,Completed,"
    "Assigned To,Note,Priority\n"
)


def _post_csv(client, body: str):
    """POST a CSV string to the web import view."""
    f = io.BytesIO((CSV_HEADER + body).encode())
    f.name = "import.csv"
    return client.post(reverse("todo:import_csv"), {"csvfile": f})


@pytest.mark.django_db
def test_web_import_cross_group_blocked(todo_setup, client) -> None:
    """Uploader may not rewrite or plant tasks in a group they are not in."""
    client.login(username="u1", password="password")  # u1: Workgroup One only
    resp = _post_csv(
        client,
        "Task 1,Workgroup Two,Zap,u2,,,No,,REWRITTEN,1\n"
        "Planted,Workgroup Two,Zap,u2,,,Yes,,hidden,1\n",
    )
    assert resp.status_code == 200
    results = resp.context["results"]
    assert "Created 0 rows" in results["summaries"]
    assert Task.objects.get(task_list__slug="zap", title="Task 1").note is None
    assert not Task.objects.filter(title="Planted").exists()


@pytest.mark.django_db
def test_web_import_own_group_allowed(todo_setup, client) -> None:
    """Uploader may still import into their own group."""
    client.login(username="u2", password="password")
    resp = _post_csv(client, "New one,Workgroup Two,Zap,u2,,,No,,ok,1\n")
    assert "Created 1 rows" in resp.context["results"]["summaries"]
    assert Task.objects.filter(task_list__slug="zap", title="New one").exists()


@pytest.mark.django_db
def test_web_import_superuser_any_group(todo_setup, client, django_user_model) -> None:
    """Superuser may import into any group, as in other views."""
    django_user_model.objects.create_superuser(
        username="root", password="password", email="root@example.com"
    )
    client.login(username="root", password="password")
    resp = _post_csv(client, "Admin task,Workgroup Two,Zap,u2,,,No,,ok,1\n")
    assert "Created 1 rows" in resp.context["results"]["summaries"]


@pytest.mark.django_db
def test_web_import_no_overwrite_same_group(todo_setup, client) -> None:
    """A row matching an existing task is skipped, even within the uploader's group."""
    client.login(username="extra_g2_user", password="password")
    resp = _post_csv(client, "Task 1,Workgroup Two,Zap,u2,,,Yes,,REWRITTEN,1\n")
    results = resp.context["results"]
    assert "Created 0 rows" in results["summaries"]
    task = Task.objects.get(task_list__slug="zap", title="Task 1")
    assert task.note is None
    assert task.completed is False


@pytest.mark.django_db
def test_reimport_does_not_update(import_setup) -> None:
    """Importing the same CSV twice creates nothing new and changes nothing."""
    before = Task.objects.get(title="Make dinner").note
    app_path = Path(__file__).resolve().parent.parent
    filepath = Path(app_path, "tests/data/csv_import_data.csv")
    with filepath.open(mode="r", encoding="utf-8-sig") as fileobj:
        results = CSVImporter().upsert(fileobj, as_string_obj=True)
    assert "Created 0 rows" in results["summaries"]
    assert Task.objects.count() == 8
    assert Task.objects.get(title="Make dinner").note == before

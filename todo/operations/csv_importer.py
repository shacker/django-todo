import codecs
import csv
import datetime
import logging
from typing import Optional

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser, Group

from todo.models import Task, TaskList

log = logging.getLogger(__name__)


class CSVImporter:
    """Core CSV import functionality, for re-use by `import_csv` management command,
    web UI and tests.
    Import is create-only: rows that match an existing task are skipped, never used to update it.
    Supplies a detailed log of what was and was not imported at the end. See README for usage notes.
    """

    def __init__(self, uploader: Optional[AbstractBaseUser] = None) -> None:
        """Set up result stores. `uploader` is the user who sends the file (web UI).

        If `uploader` is given, each row must target a group the uploader is a member of
        (superusers excepted). If None (management command), no uploader check is done.
        """
        self.uploader = uploader
        self.errors = []
        self.upserts = []
        self.summaries = []
        self.line_count = 0
        self.upsert_count = 0

    def upsert(self, fileobj, as_string_obj=False):
        """Create tasks from CSV rows. Name kept for API compatibility; existing tasks are
        never updated. Expects a file *object*, not a file path. This is important because
        this has to work for both
        the management command and the web uploader; the web uploader will pass in in-memory file
        with no path!

        Header row is:
        Title, Group, Task List, Created Date, Due Date, Completed, Created By, Assigned To, Note, Priority
        """

        if as_string_obj:
            # fileobj comes from mgmt command
            csv_reader = csv.DictReader(fileobj)
        else:
            # fileobj comes from browser upload (in-memory)
            try:
                csv_reader = csv.DictReader(codecs.iterdecode(fileobj, "utf-8-sig"))
            except UnicodeDecodeError:
                self.errors.append("Could not decode file as UTF-8. Save your CSV as UTF-8 and try again.")
                return {"summaries": self.summaries, "upserts": self.upserts, "errors": self.errors}

        # DI check: Do we have expected header row?
        header = csv_reader.fieldnames
        expected = [
            "Title",
            "Group",
            "Task List",
            "Created By",
            "Created Date",
            "Due Date",
            "Completed",
            "Assigned To",
            "Note",
            "Priority",
        ]
        if header != expected:
            self.errors.append(
                f"Inbound data does not have expected columns.\nShould be: {expected}"
            )
            return {"summaries": self.summaries, "upserts": self.upserts, "errors": self.errors}

        try:
          rows = list(csv_reader)
        except UnicodeDecodeError:
            self.errors.append("Could not decode file as UTF-8. Save your CSV as UTF-8 and try again.")
            return {"summaries": self.summaries, "upserts": self.upserts, "errors": self.errors}

        for row in rows:
            self.line_count += 1

            newrow = self.validate_row(row)
            if newrow:
                # newrow at this point is fully validated, and all FK relations exist,
                # e.g. `newrow.get("Assigned To")`, is a Django User instance.
                assignee = newrow.get("Assigned To") if newrow.get("Assigned To") else None
                created_date = (
                    newrow.get("Created Date")
                    if newrow.get("Created Date")
                    else datetime.datetime.today()
                )
                due_date = newrow.get("Due Date") if newrow.get("Due Date") else None
                priority = newrow.get("Priority") if newrow.get("Priority") else None

                # Create-only: never modify an existing task. An update via CSV is a blind
                # change that the task's owners cannot review.
                exists = Task.objects.filter(
                    created_by=newrow.get("Created By"),
                    task_list=newrow.get("Task List"),
                    title=newrow.get("Title"),
                ).exists()
                if exists:
                    msg = (
                        f'Task "{newrow.get("Title")}" by {newrow.get("Created By")} already exists'
                        f' in list "{newrow.get("Task List")}"; CSV import does not update tasks'
                    )
                    self.errors.append({self.line_count: [msg]})
                    continue

                obj = Task.objects.create(
                    created_by=newrow.get("Created By"),
                    task_list=newrow.get("Task List"),
                    title=newrow.get("Title"),
                    completed=newrow.get("Completed"),
                    created_date=created_date,
                    due_date=due_date,
                    note=newrow.get("Note"),
                    priority=priority,
                )
                if assignee:
                    obj.assigned_to.set([assignee])
                self.upsert_count += 1
                msg = (
                    f'Created task {obj.id}: "{obj.title}"'
                    f' in list "{obj.task_list}" (group "{obj.task_list.group}")'
                )
                self.upserts.append(msg)

        self.summaries.append(f"Processed {self.line_count} CSV rows")
        self.summaries.append(f"Created {self.upsert_count} rows")
        self.summaries.append(f"Skipped {self.line_count - self.upsert_count} rows")

        return {"summaries": self.summaries, "upserts": self.upserts, "errors": self.errors}

    def validate_row(self, row):
        """Perform data integrity checks and set default values. Returns a valid object for insertion, or False.
        Errors are stored for later display. Intentionally not broken up into separate validator functions because
        there are interdpendencies, such as checking for existing `creator` in one place and then using
        that creator for group membership check in others."""

        row_errors = []

        # #######################
        # Task creator must exist
        if not row.get("Created By"):
            msg = f"Missing required task creator."
            row_errors.append(msg)

        creator = get_user_model().objects.filter(username=row.get("Created By")).first()
        if not creator:
            msg = f"Invalid task creator {row.get('Created By')}"
            row_errors.append(msg)

        # #######################
        # If specified, Assignee must exist
        assignee = None  # Perfectly valid
        if row.get("Assigned To"):
            assigned = get_user_model().objects.filter(username=row.get("Assigned To"))
            if assigned.exists():
                assignee = assigned.first()
            else:
                msg = f"Missing or invalid task assignee {row.get('Assigned To')}"
                row_errors.append(msg)

        # #######################
        # Group must exist
        try:
            target_group = Group.objects.get(name=row.get("Group"))
        except Group.DoesNotExist:
            msg = f"Could not find group {row.get('Group')}."
            row_errors.append(msg)
            target_group = None

        # #######################
        # Uploader (web UI) must be in the target group. Values in the CSV (such as
        # "Created By") are attacker-controlled and must not decide access.
        if (
            self.uploader is not None
            and not self.uploader.is_superuser
            and (target_group is None or target_group not in self.uploader.groups.all())
        ):
            msg = f"You ({self.uploader}) are not in group {row.get('Group')}"
            row_errors.append(msg)

        # #######################
        # Task creator must be in the target group
        if creator and target_group not in creator.groups.all():
            msg = f"{creator} is not in group {target_group}"
            row_errors.append(msg)

        # #######################
        # Assignee must be in the target group
        if assignee and target_group not in assignee.groups.all():
            msg = f"{assignee} is not in group {target_group}"
            row_errors.append(msg)

        # #######################
        # Task list must exist in the target group
        try:
            tasklist = TaskList.objects.get(name=row.get("Task List"), group=target_group)
            row["Task List"] = tasklist
        except TaskList.DoesNotExist:
            msg = f"Task list {row.get('Task List')} in group {target_group} does not exist"
            row_errors.append(msg)

        # #######################
        # Validate Dates
        datefields = ["Due Date", "Created Date"]
        for datefield in datefields:
            datestring = row.get(datefield)
            if datestring:
                valid_date = self.validate_date(datestring)
                if valid_date:
                    row[datefield] = valid_date
                else:
                    msg = f"Could not convert {datefield} {datestring} to valid date instance"
                    row_errors.append(msg)

        # #######################
        # Group membership checks have passed
        row["Created By"] = creator
        row["Group"] = target_group
        if assignee:
            row["Assigned To"] = assignee

        # Set Completed
        row["Completed"] = row["Completed"] == "Yes"

        # #######################
        if row_errors:
            self.errors.append({self.line_count: row_errors})
            return False

        # No errors:
        return row

    def validate_date(self, datestring):
        """Inbound date string from CSV translates to a valid python date."""
        try:
            date_obj = datetime.datetime.strptime(datestring, "%Y-%m-%d")
            return date_obj
        except ValueError:
            return False

from django.apps import AppConfig


class TodoConfig(AppConfig):
    """App config for django-todo."""

    name = "todo"
    # Matches existing migrations; avoids W042 and needless migrations in host projects.
    default_auto_field = "django.db.models.AutoField"

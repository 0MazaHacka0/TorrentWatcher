from getpass import getpass

from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create a TorrentWatcher administrator, operator or viewer."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--role", choices=["admin", "operator", "viewer"], default="admin")

    def handle(self, username, role, **options):
        model = get_user_model()
        if model.objects.filter(username=username).exists():
            raise CommandError("The username already exists.")
        password = getpass("Password: ")
        if password != getpass("Password again: "):
            raise CommandError("The passwords differ.")
        user = model(username=username, is_staff=role == "admin", is_superuser=role == "admin")
        try:
            user.full_clean(exclude=["password"])
            password_validation.validate_password(password, user)
        except ValidationError as error:
            raise CommandError("; ".join(error.messages)) from error
        user.set_password(password)
        user.save()
        if role == "operator":
            user.groups.add(Group.objects.get_or_create(name="operator")[0])
        self.stdout.write(self.style.SUCCESS(f"Created {role} {username}."))

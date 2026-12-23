from getpass import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError


User = get_user_model()


class Command(BaseCommand):
    help = "Create an ADMIN account. Admins cannot be created through the API."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True)
        parser.add_argument("--email", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--phone", default="")
        parser.add_argument("--password", help="Omit to be asked for it (recommended).")

    def handle(self, *args, **options):
        if User.objects.filter(username__iexact=options["username"]).exists():
            raise CommandError("That username is already taken.")
        if User.objects.filter(email__iexact=options["email"]).exists():
            raise CommandError("That email is already used.")

        password = options["password"] or getpass("Password: ")
        probe = User(username=options["username"], email=options["email"], name=options["name"])
        try:
            validate_password(password, user=probe)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages))

        user = User.objects.create_superuser(
            username=options["username"],
            email=options["email"].lower(),
            password=password,
            name=options["name"],
            phone=options["phone"],
        )
        self.stdout.write(self.style.SUCCESS(f"Admin '{user.username}' created."))

from django.core.management.base import BaseCommand, CommandError

from conference.models import Edition
from submissions.emails import create_default_templates


class Command(BaseCommand):
    help = 'Create the default email templates for an edition (existing ones are left untouched).'

    def add_arguments(self, parser):
        parser.add_argument('year', type=int)

    def handle(self, *args, year, **options):
        try:
            edition = Edition.objects.get(year=year)
        except Edition.DoesNotExist:
            raise CommandError(f'No edition for {year}.')
        self.stdout.write(f'Created {create_default_templates(edition)} template(s) for {edition}.')

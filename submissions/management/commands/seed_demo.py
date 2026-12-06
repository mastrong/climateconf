"""Demo data for showing abstract submission and review end to end.

Everything it creates is recognisable as demo data: submitters and review committee members use @demo.example
addresses (reviewers are demo_reviewerN@demo.example). --clear and --reset delete only those rows, their logins and
anything hanging off them, never the edition, call, tracks, criteria, templates, real committee members or real
submissions.
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from conference.models import Edition, ReviewCommitteeMember
from submissions.emails import create_default_templates
from submissions.models import (
    PRESENTATION_TYPES, EmailLog, Review, ReviewAssignment, ReviewScore, Submission, SubmissionAuthor, Submitter)
from submissions.reviewing import assign_reviewers

DEMO_DOMAIN = '@demo.example'
REVIEWER_PREFIX = 'demo_reviewer'
REVIEWER_PASSWORD = 'demo-pass-123'
SUBMITTER_PIN = '123456'
ASSIGNED_COUNT = 6      # the first six abstracts get reviewers; the rest are left for the live assignment step
PER_SUBMISSION = 2

REVIEWERS = [
    ('Priya', 'Natarajan', 'Met Office'),
    ('Tom', 'Okafor', 'University of Leeds'),
    ('Ines', 'Moreau', 'University of Reading'),   # matches an author on #2 and #7 -> conflict-of-interest skip
]

# (submitter, title, keywords, abstract, authors[(name, affiliation, presenting)])
SUBMISSIONS = [
    ('alex.rivera', 'Warming stripes ten years on: what made them travel',
     'warming stripes, public engagement',
     'We trace how a single minimalist graphic spread from a blog post to football shirts and parliament, '
     'and what that tells designers about simplicity, colour and ownership in climate communication.',
     [('Alex Rivera', 'University of Exeter', True)]),
    ('sam.chen', 'Seeing the invisible: visualising methane plumes from orbit',
     'methane, satellite, remote sensing',
     'Satellite instruments now detect individual methane super-emitters. We compare visual encodings for '
     'plume data and test which ones non-specialists read correctly.',
     [('Sam Chen', 'Imperial College London', True), ('Lena Fischer', 'University of Reading', False)]),
    ('maria.costa', 'A pie chart of the carbon budget (and why we abandoned it)',
     'carbon budget, chart design',
     'A design diary of a carbon budget graphic for a national newspaper, through eleven iterations, '
     'including the reader complaints that changed it.',
     [('Maria Costa', 'The Daily Ledger', True)]),
    ('jonas.berg', 'Sonifying sea ice: listening to the Arctic',
     'sonification, sea ice, art',
     'An installation turning forty years of Arctic sea ice extent into sound, and what audiences said '
     'they understood afterwards.',
     [('Jonas Berg', 'Royal College of Art', True), ('Aiko Tanaka', 'Norwegian Polar Institute', False)]),
    ('fatima.diallo', 'Uncertainty without fear: fan charts for local flood risk',
     'uncertainty, flood risk, local government',
     'Workshops with three councils on presenting projected flood risk ranges to residents without '
     'causing either panic or complacency.',
     [('Fatima Diallo', 'Environment Agency', True)]),
    ('alex.rivera', 'Climate spirals in the classroom',
     'education, animation',
     'Using animated climate spirals with 11 to 14 year olds: a pilot study of what pupils notice first, '
     'and the misconceptions it fixed and created.',
     [('Alex Rivera', 'University of Exeter', True), ('Ben Hughes', 'Exeter Academy', False)]),
    ('noah.james', 'Mapping heat inequality street by street',
     'urban heat, inequality, maps',
     'High-resolution land surface temperature maps overlaid with deprivation data for five UK cities, '
     'and the design choices that made councils act on them.',
     [('Noah James', 'University of Reading', True)]),
    ('olivia.park', 'Round table: who owns a climate graphic?',
     'ethics, licensing, attribution',
     'A discussion between scientists, journalists and artists on credit, reuse and modification of '
     'climate visuals once they leave their creators.',
     [('Olivia Park', 'Climate Visuals Network', True), ('Rui Santos', 'BBC Weather', False)]),
]

# Scripted reviews (scores per criterion in order, recommendation) for the first abstracts, so the scores table
# has a clear winner, a loser, a borderline case and one big disagreement. Abstract 5 gets one of its two reviews;
# abstract 6 gets none, which leaves to-dos on the reviewers' "My reviews" screens.
REVIEWS = {
    0: [((5, 5, 4), Review.ACCEPT), ((4, 5, 5), Review.ACCEPT)],
    1: [((5, 4, 5), Review.ACCEPT), ((1, 2, 2), Review.REJECT)],
    2: [((2, 2, 3), Review.REJECT), ((2, 1, 2), Review.REJECT)],
    3: [((3, 4, 3), Review.MAYBE), ((4, 3, 3), Review.MAYBE)],
    4: [((4, 4, 3), Review.ACCEPT)],
}
COMMENTS = {
    Review.ACCEPT: 'Clear, well-motivated and a good fit for the conference.',
    Review.MAYBE: 'Interesting, but the contribution needs sharpening.',
    Review.REJECT: 'The abstract does not yet show enough of the results to judge.',
}


class Command(BaseCommand):
    help = 'Seed demo abstracts, reviewers, assignments and reviews (idempotent). --reset re-seeds, --clear removes.'

    def add_arguments(self, parser):
        parser.add_argument('--year', type=int, help='Edition year (default: latest edition with a call)')
        group = parser.add_mutually_exclusive_group()
        group.add_argument('--reset', action='store_true', help='Delete existing demo data, then seed again')
        group.add_argument('--clear', action='store_true', help='Delete demo data only')

    def handle(self, *args, year=None, reset=False, clear=False, **options):
        edition = self._edition(year)
        with transaction.atomic():
            if reset or clear:
                self._clear(edition)
            if clear:
                return
            if Submitter.objects.filter(edition=edition, email__endswith=DEMO_DOMAIN).exists():
                self.stdout.write('Demo data already present; use --reset to start again.')
                return
            self._seed(edition)
        self._summary()

    def _edition(self, year):
        if year:
            edition = Edition.objects.filter(year=year).first()
        else:
            edition = Edition.objects.filter(submission_call__isnull=False).order_by('-year').first()
        if edition is None:
            raise CommandError(f'No edition for {year}.' if year else 'No edition with a call for abstracts.')
        return edition

    def _clear(self, edition):
        User = get_user_model()
        submitters = Submitter.objects.filter(edition=edition, email__endswith=DEMO_DOMAIN)
        # Submission -> submitter is RESTRICT, so submissions go first (authors, assignments, reviews cascade).
        subs, _ = Submission.objects.filter(submitter__in=submitters).delete()
        submitters.delete()
        members = ReviewCommitteeMember.objects.filter(edition=edition, email__endswith=DEMO_DOMAIN)
        # Assignment -> member is RESTRICT, so demo reviewers' assignments (even on real abstracts) go first.
        assignments, _ = ReviewAssignment.objects.filter(reviewer__in=members).delete()
        member_count, _ = members.delete()
        # Logins created for demo members; only ones no other committee entry still uses.
        users, _ = (User.objects.filter(email__iendswith=DEMO_DOMAIN, committee_memberships__isnull=True,
                                        is_superuser=False).delete())
        logs, _ = EmailLog.objects.filter(edition=edition, recipient__endswith=DEMO_DOMAIN).delete()
        total = subs + assignments + member_count + users + logs
        self.stdout.write(f'Removed demo data ({total} rows including related objects).')

    def _seed(self, edition):
        tracks = list(edition.tracks.all())
        criteria = list(edition.review_criteria.all())
        if not tracks or not criteria:
            raise CommandError(f'{edition} needs tracks and review criteria before seeding a demo.')
        create_default_templates(edition)

        reviewers = self._reviewers(edition)
        submitters = {}
        subs = []
        types = [t for t, _ in PRESENTATION_TYPES]
        for i, (who, title, keywords, abstract, authors) in enumerate(SUBMISSIONS):
            if who not in submitters:
                submitter = Submitter(edition=edition, email=who + DEMO_DOMAIN)
                submitter.set_pin(SUBMITTER_PIN)
                submitter.save()
                submitters[who] = submitter
            ptype = 'Round table' if title.startswith('Round table') else types[i % 3]
            sub = Submission.objects.create(
                edition=edition, submitter=submitters[who], track=tracks[i % len(tracks)], presentation_type=ptype,
                title=title, keywords=keywords, abstract=abstract)
            for order, (name, affiliation, presenting) in enumerate(authors):
                SubmissionAuthor.objects.create(
                    submission=sub, sort_order=order, name=name, affiliation=affiliation,
                    email=(who + DEMO_DOMAIN) if order == 0 else '',
                    is_presenting=presenting, is_corresponding=order == 0)
            subs.append(sub)

        to_assign = (Submission.objects.filter(pk__in=[s.pk for s in subs[:ASSIGNED_COUNT]]).order_by('number')
                     .select_related('submitter').prefetch_related('authors', 'assignments'))
        result = assign_reviewers(to_assign, reviewers, PER_SUBMISSION)

        for index, planned in REVIEWS.items():
            assignments = ReviewAssignment.objects.filter(submission=subs[index]).order_by('reviewer__email')
            for assignment, (values, recommendation) in zip(assignments, planned):
                review = Review.objects.create(
                    assignment=assignment, recommendation=recommendation,
                    comment_to_authors=COMMENTS[recommendation])
                for c, criterion in enumerate(criteria):
                    ReviewScore.objects.create(review=review, criterion=criterion,
                                               value=min(values[c % len(values)], criterion.max_score))
                assignment.state = ReviewAssignment.COMPLETED
                assignment.save(update_fields=['state'])

        self.stdout.write(self.style.SUCCESS(
            f'Seeded {len(subs)} abstracts and {len(reviewers)} reviewers for {edition}: '
            f'{len(result.assignments)} assignments ({result.conflicts} conflict(s) skipped), '
            f'{sum(len(v) for v in REVIEWS.values())} completed reviews.'))

    def _reviewers(self, edition):
        """Committee members with emails: saving one creates its login (see ReviewCommitteeMember.save)."""
        reviewers = []
        for n, (first, last, institution) in enumerate(REVIEWERS, start=1):
            member = ReviewCommitteeMember.objects.create(
                edition=edition, name=f'{first} {last}', institution=institution,
                email=f'{REVIEWER_PREFIX}{n}{DEMO_DOMAIN}', show_on_homepage=False, sort_order=900 + n)
            member.user.set_password(REVIEWER_PASSWORD)
            member.user.save(update_fields=['password'])
            reviewers.append(member)
        return reviewers

    def _summary(self):
        names = ', '.join(f'{REVIEWER_PREFIX}{n}{DEMO_DOMAIN}' for n in range(1, len(REVIEWERS) + 1))
        self.stdout.write(
            '\nDemo logins\n'
            f'  Reviewers (admin, username = email): {names} / password {REVIEWER_PASSWORD}\n'
            f'  Submitter (/submit/access/): alex.rivera{DEMO_DOMAIN} / PIN {SUBMITTER_PIN} (two abstracts)\n'
            f'  Live submission: use an address ending {DEMO_DOMAIN} (e.g. presenter{DEMO_DOMAIN}) '
            f'so --reset cleans it up\n')

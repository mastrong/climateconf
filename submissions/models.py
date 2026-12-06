import re
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Max
from django.utils import timezone
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from wagtail.admin.panels import FieldPanel, InlinePanel, MultiFieldPanel
from wagtail.models import Orderable

from conference.models import REVIEWERS_GROUP, STREAMS, Edition, ReviewCommitteeMember, Session  # noqa: F401

PRESENTATION_TYPES = [(t, t) for t in ['Talk', 'Paper', 'Workshop', 'Round table']]

# Public submission IDs are '<offset + number><check digit>-<year>', e.g. 10013-2027. Authors type them into an
# external registration site, so the Damm check digit lets us reject typos when matching instead of mis-linking.
SUBMISSION_ID_OFFSET = 1000
SUBMISSION_ID_RE = re.compile(r'^#?\s*(\d+)\s*[-\s/_.]\s*(\d{4})\s*$')

_DAMM = (
    (0, 3, 1, 7, 5, 9, 8, 6, 4, 2),
    (7, 0, 9, 2, 1, 5, 4, 8, 6, 3),
    (4, 2, 0, 6, 8, 7, 1, 3, 5, 9),
    (1, 7, 5, 0, 9, 8, 3, 4, 2, 6),
    (6, 1, 2, 3, 0, 4, 5, 9, 7, 8),
    (3, 6, 7, 4, 2, 0, 9, 5, 8, 1),
    (5, 8, 6, 9, 7, 2, 0, 1, 3, 4),
    (8, 9, 4, 5, 3, 6, 2, 0, 1, 7),
    (9, 4, 3, 8, 6, 1, 7, 2, 0, 5),
    (2, 5, 8, 1, 4, 3, 6, 7, 9, 0),
)


def damm_digit(digits):
    """Damm check digit for a string of digits. Appending it makes damm_digit(whole) == 0; it catches every
    single-digit error and every swap of two adjacent digits."""
    interim = 0
    for ch in digits:
        interim = _DAMM[interim][int(ch)]
    return interim

MAX_PIN_FAILURES = 5
LOCKOUT_MINUTES = 15


# ---------------------------------------------------------------------------
# Call for abstracts (one per Edition) and tracks
# ---------------------------------------------------------------------------

class SubmissionCall(models.Model):
    edition = models.OneToOneField(Edition, on_delete=models.CASCADE, related_name='submission_call')
    opens = models.DateTimeField(null=True, blank=True)
    closes = models.DateTimeField(null=True, blank=True, help_text='Last moment new submissions are accepted')
    edits_close = models.DateTimeField(
        null=True, blank=True, help_text='Authors can edit or withdraw until this time (blank = same as closes)')
    abstract_max_words = models.PositiveIntegerField(default=300)
    intro = models.TextField(blank=True, help_text='Shown above the submission form')

    panels = [
        FieldPanel('edition'),
        MultiFieldPanel([FieldPanel('opens'), FieldPanel('closes'), FieldPanel('edits_close')], heading='Dates'),
        FieldPanel('abstract_max_words'), FieldPanel('intro'),
    ]

    class Meta:
        ordering = ['-edition__year']

    def __str__(self):
        return f'Call for abstracts {self.edition.year}'

    @property
    def is_open(self):
        now = timezone.now()
        return bool(self.opens and self.opens <= now and (not self.closes or now <= self.closes))

    @property
    def can_edit(self):
        deadline = self.edits_close or self.closes
        return not deadline or timezone.now() <= deadline


class Track(models.Model):
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='tracks')
    name = models.CharField(max_length=100)
    stream = models.CharField(max_length=20, choices=STREAMS, blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    panels = [FieldPanel('edition'), FieldPanel('name'), FieldPanel('stream'), FieldPanel('sort_order')]

    class Meta:
        ordering = ['edition', 'sort_order', 'name']

    def __str__(self):
        return f'{self.name} ({self.edition.year})'


# ---------------------------------------------------------------------------
# Submitters: one email + PIN per edition, covering all of that email's abstracts
# ---------------------------------------------------------------------------

class Submitter(models.Model):
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='submitters')
    email = models.EmailField()
    pin_hash = models.CharField(max_length=128)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['edition', 'email']
        constraints = [models.UniqueConstraint(fields=['edition', 'email'], name='unique_submitter_per_edition')]

    def __str__(self):
        return f'{self.email} ({self.edition.year})'

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    @staticmethod
    def validate_pin(raw):
        if not (isinstance(raw, str) and len(raw) == 6 and raw.isdigit()):
            raise ValidationError('The PIN must be exactly 6 digits.')

    def set_pin(self, raw):
        self.validate_pin(raw)
        self.pin_hash = make_password(raw)
        self.failed_attempts = 0
        self.locked_until = None

    @property
    def is_locked(self):
        return bool(self.locked_until and self.locked_until > timezone.now())

    def check_pin(self, raw):
        """True if the PIN matches. Wrong guesses are counted and trigger a temporary lockout;
        while locked, even the right PIN is refused."""
        if self.is_locked:
            return False
        if raw and check_password(raw, self.pin_hash):
            if self.failed_attempts or self.locked_until:
                self.failed_attempts = 0
                self.locked_until = None
                self.save(update_fields=['failed_attempts', 'locked_until'])
            return True
        self.failed_attempts += 1
        if self.failed_attempts >= MAX_PIN_FAILURES:
            self.locked_until = timezone.now() + timedelta(minutes=LOCKOUT_MINUTES)
            self.failed_attempts = 0
        self.save(update_fields=['failed_attempts', 'locked_until'])
        return False


# ---------------------------------------------------------------------------
# Submissions
# ---------------------------------------------------------------------------

class Submission(ClusterableModel):
    SUBMITTED, UNDER_REVIEW, ACCEPTED, REJECTED, WAITLISTED, WITHDRAWN = (
        'submitted', 'under_review', 'accepted', 'rejected', 'waitlisted', 'withdrawn')
    STATUSES = [
        (SUBMITTED, 'Submitted'), (UNDER_REVIEW, 'Under review'), (ACCEPTED, 'Accepted'),
        (REJECTED, 'Rejected'), (WAITLISTED, 'Waitlisted'), (WITHDRAWN, 'Withdrawn'),
    ]

    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='submissions')
    # RESTRICT (here and on ReviewScore.criterion): can't delete these on their own while in use, but deleting a
    # whole edition cascades through them.
    submitter = models.ForeignKey(Submitter, on_delete=models.RESTRICT, related_name='submissions')
    number = models.PositiveIntegerField(null=True, editable=False, help_text='Sequential within the edition')
    track = models.ForeignKey(Track, null=True, blank=True, on_delete=models.SET_NULL, related_name='submissions')
    presentation_type = models.CharField(max_length=20, choices=PRESENTATION_TYPES, default='Talk')
    title = models.CharField(max_length=500)
    abstract = models.TextField()
    keywords = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default=SUBMITTED)
    session = models.OneToOneField(Session, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='submission', help_text='Set when converted to a programme session')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    panels = [
        FieldPanel('edition'), FieldPanel('submitter'), FieldPanel('track'), FieldPanel('presentation_type'),
        FieldPanel('title'), FieldPanel('abstract'), FieldPanel('keywords'), FieldPanel('status'),
        InlinePanel('authors', label='Author'),
        FieldPanel('session'),
    ]

    class Meta:
        ordering = ['edition', 'number']
        constraints = [models.UniqueConstraint(fields=['edition', 'number'], name='unique_submission_number')]

    def __str__(self):
        return f'#{self.submission_id} {self.title[:60]}'

    @property
    def submission_id(self):
        """Public ID shown to authors and organisers, e.g. 10013-2027. Empty until the submission is saved."""
        if self.number is None or not self.edition_id:
            return ''
        base = str(SUBMISSION_ID_OFFSET + self.number)
        return f'{base}{damm_digit(base)}-{self.edition.year}'

    @classmethod
    def from_submission_id(cls, text):
        """The submission for an ID as typed by a person (tolerates '#', spaces, '/', '_' or '.' as separator),
        or None if it is malformed, fails the check digit, or doesn't exist."""
        match = SUBMISSION_ID_RE.match(str(text or ''))
        if not match:
            return None
        first, year = match.groups()
        if len(first) < 2 or damm_digit(first) != 0:
            return None
        number = int(first[:-1]) - SUBMISSION_ID_OFFSET
        if number < 1:
            return None
        return (cls.objects.select_related('edition', 'submitter')
                .filter(edition__year=int(year), number=number).first())

    @property
    def word_count(self):
        return len(self.abstract.split())

    def clean(self):
        super().clean()
        if self.submitter_id and self.edition_id and self.submitter.edition_id != self.edition_id:
            raise ValidationError({'submitter': 'Submitter belongs to a different edition.'})
        if self.track_id and self.edition_id and self.track.edition_id != self.edition_id:
            raise ValidationError({'track': 'Track belongs to a different edition.'})
        call = SubmissionCall.objects.filter(edition_id=self.edition_id).first() if self.edition_id else None
        if call and self.word_count > call.abstract_max_words:
            raise ValidationError(
                {'abstract': f'The abstract is {self.word_count} words; the limit is {call.abstract_max_words}.'})

    def save(self, *args, **kwargs):
        if self.number is None:
            with transaction.atomic():
                self.number = SubmissionNumberSequence.next_number(self.edition_id)
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)


class SubmissionNumberSequence(models.Model):
    """Per-edition counter for Submission.number. It only goes up, so a deleted submission's number (and
    public ID, which authors may already have used elsewhere) is never handed out again."""
    edition = models.OneToOneField(Edition, on_delete=models.CASCADE, related_name='+')
    last_number = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.edition}: {self.last_number}'

    @classmethod
    def next_number(cls, edition_id):
        """Reserve the next number. Call inside a transaction so a failed save rolls the counter back.

        Always lands above both the counter and the highest existing number, so submissions that predate the
        counter or were saved with an explicit number (imports, fixtures) can't cause a collision."""
        seq, _ = cls.objects.select_for_update().get_or_create(edition_id=edition_id)
        existing = Submission.objects.filter(edition_id=edition_id).aggregate(m=Max('number'))['m'] or 0
        seq.last_number = max(seq.last_number, existing) + 1
        seq.save(update_fields=['last_number'])
        return seq.last_number


class SubmissionAuthor(Orderable):
    submission = ParentalKey(Submission, on_delete=models.CASCADE, related_name='authors')
    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    affiliation = models.CharField(max_length=300, blank=True)
    is_presenting = models.BooleanField(default=False)
    is_corresponding = models.BooleanField(default=False)

    panels = [
        FieldPanel('name'), FieldPanel('email'), FieldPanel('affiliation'),
        FieldPanel('is_presenting'), FieldPanel('is_corresponding'),
    ]

    def __str__(self):
        return self.name


# ---------------------------------------------------------------------------
# Review
# ---------------------------------------------------------------------------

class ReviewCriterion(models.Model):
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='review_criteria')
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    max_score = models.PositiveSmallIntegerField(default=5)
    sort_order = models.PositiveIntegerField(default=0)

    panels = [
        FieldPanel('edition'), FieldPanel('name'), FieldPanel('description'),
        FieldPanel('max_score'), FieldPanel('sort_order'),
    ]

    class Meta:
        ordering = ['edition', 'sort_order', 'name']
        verbose_name_plural = 'review criteria'

    def __str__(self):
        return f'{self.name} ({self.edition.year})'


class ReviewAssignment(models.Model):
    ASSIGNED, IN_PROGRESS, COMPLETED, DECLINED = 'assigned', 'in_progress', 'completed', 'declined'
    STATES = [(ASSIGNED, 'Assigned'), (IN_PROGRESS, 'In progress'), (COMPLETED, 'Completed'),
              (DECLINED, 'Declined')]

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name='assignments')
    # RESTRICT, not PROTECT: a member with assignments can't be deleted on its own, but deleting the whole edition
    # still works (the assignments go too, via Submission).
    reviewer = models.ForeignKey(ReviewCommitteeMember, on_delete=models.RESTRICT, related_name='assignments',
                                 help_text='A review committee member of the same edition')
    state = models.CharField(max_length=20, choices=STATES, default=ASSIGNED)
    conflict_of_interest = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['submission__edition', 'submission__number']
        constraints = [models.UniqueConstraint(fields=['submission', 'reviewer'], name='unique_assignment')]

    def __str__(self):
        return f'{self.reviewer} -> {self.submission}'

    def clean(self):
        super().clean()
        if self.reviewer_id and self.submission_id and self.reviewer.edition_id != self.submission.edition_id:
            raise ValidationError({'reviewer': "Reviewer is on a different edition's committee."})


class Review(models.Model):
    ACCEPT, MAYBE, REJECT = 'accept', 'maybe', 'reject'
    RECOMMENDATIONS = [(ACCEPT, 'Accept'), (MAYBE, 'Borderline'), (REJECT, 'Reject')]

    assignment = models.OneToOneField(ReviewAssignment, on_delete=models.CASCADE, related_name='review')
    recommendation = models.CharField(max_length=10, choices=RECOMMENDATIONS)
    comment_to_authors = models.TextField(blank=True)
    confidential_comment = models.TextField(blank=True, help_text='Visible to organisers only')
    submitted_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Review of {self.assignment.submission}'

    @property
    def total_score(self):
        return sum(s.value for s in self.scores.all())


class ReviewScore(models.Model):
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name='scores')
    criterion = models.ForeignKey(ReviewCriterion, on_delete=models.RESTRICT, related_name='+')
    value = models.PositiveSmallIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['review', 'criterion'], name='one_score_per_criterion')]

    def clean(self):
        super().clean()
        if self.criterion_id and self.value is not None and self.value > self.criterion.max_score:
            raise ValidationError({'value': f'Score cannot exceed {self.criterion.max_score}.'})


# ---------------------------------------------------------------------------
# Email templates and log
# ---------------------------------------------------------------------------

class EmailTemplate(models.Model):
    RECEIVED, ACCEPTED, REJECTED, WAITLISTED, REVIEWER_ASSIGNED, REMINDER = (
        'received', 'accepted', 'rejected', 'waitlisted', 'reviewer_assigned', 'reminder')
    SLUGS = [
        (RECEIVED, 'Submission received'), (ACCEPTED, 'Accepted'), (REJECTED, 'Rejected'),
        (WAITLISTED, 'Waitlisted'), (REVIEWER_ASSIGNED, 'Reviewer assigned'), (REMINDER, 'Reminder'),
    ]

    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='email_templates')
    slug = models.CharField(max_length=30, choices=SLUGS)
    subject = models.CharField(max_length=200)
    body = models.TextField(help_text=(
        'Plain text. For emails about a submission: {{ title }}, {{ submission_id }}, {{ author_names }}, {{ track }}, '
        '{{ edition }}, {{ contact_email }}, {{ comments }}. For the reviewer digest: {{ reviewer_name }}, '
        '{{ count }}, {{ assignments }}, {{ review_url }}, {{ edition }}, {{ contact_email }}.'))

    panels = [FieldPanel('edition'), FieldPanel('slug'), FieldPanel('subject'), FieldPanel('body')]

    class Meta:
        ordering = ['edition', 'slug']
        constraints = [models.UniqueConstraint(fields=['edition', 'slug'], name='unique_template_per_edition')]

    def __str__(self):
        return f'{self.get_slug_display()} ({self.edition.year})'


class EmailLog(models.Model):
    SENT, FAILED = 'sent', 'failed'

    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='email_logs')
    submission = models.ForeignKey(Submission, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='email_logs')
    template_slug = models.CharField(max_length=30)
    recipient = models.EmailField()
    subject = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=[(SENT, 'Sent'), (FAILED, 'Failed')])
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.template_slug} -> {self.recipient} ({self.status})'

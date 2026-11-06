from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Max
from django.utils import timezone
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from wagtail.admin.panels import FieldPanel, InlinePanel, MultiFieldPanel
from wagtail.models import Orderable

from conference.models import STREAMS, Edition, ReviewCommitteeMember, Session

PRESENTATION_TYPES = [(t, t) for t in ['Talk', 'Paper', 'Workshop', 'Round table']]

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
    submitter = models.ForeignKey(Submitter, on_delete=models.PROTECT, related_name='submissions')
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
        return f'#{self.number} {self.title[:60]}'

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
                last = Submission.objects.filter(edition_id=self.edition_id).aggregate(m=Max('number'))['m'] or 0
                self.number = last + 1
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)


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


REVIEWERS_GROUP = 'Reviewers'


class ReviewerProfile(models.Model):
    """Extra reviewer details. Reviewers are ordinary admin users in the 'Reviewers' group; the affiliation
    drives the conflict-of-interest check when assigning (same institution as an author)."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviewer_profile')
    affiliation = models.CharField(max_length=300, blank=True)
    committee_member = models.ForeignKey(ReviewCommitteeMember, null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name='+')

    panels = [FieldPanel('user'), FieldPanel('affiliation'), FieldPanel('committee_member')]

    def __str__(self):
        return str(self.user)


class ReviewAssignment(models.Model):
    ASSIGNED, IN_PROGRESS, COMPLETED, DECLINED = 'assigned', 'in_progress', 'completed', 'declined'
    STATES = [(ASSIGNED, 'Assigned'), (IN_PROGRESS, 'In progress'), (COMPLETED, 'Completed'),
              (DECLINED, 'Declined')]

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name='assignments')
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='review_assignments')
    committee_member = models.ForeignKey(ReviewCommitteeMember, null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name='+')
    state = models.CharField(max_length=20, choices=STATES, default=ASSIGNED)
    conflict_of_interest = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['submission__edition', 'submission__number']
        constraints = [models.UniqueConstraint(fields=['submission', 'reviewer'], name='unique_assignment')]

    def __str__(self):
        return f'{self.reviewer} -> {self.submission}'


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
    criterion = models.ForeignKey(ReviewCriterion, on_delete=models.PROTECT, related_name='+')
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
        'Plain text. For emails about a submission: {{ title }}, {{ number }}, {{ author_names }}, {{ track }}, '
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

"""Customisable emails: organisers edit EmailTemplate rows in the admin; this module renders and sends them."""
from django.conf import settings
from django.urls import reverse
from django.core.mail import EmailMessage
from django.template import Context, Template

from conference.models import SiteSettings

from .models import EmailLog, EmailTemplate

DEFAULT_TEMPLATES = {
    EmailTemplate.RECEIVED: (
        'We received your abstract (#{{ submission_id }})',
        'Dear {{ author_names }},\n\n'
        'Thank you for submitting "{{ title }}" to {{ edition }}. Your submission ID is {{ submission_id }}.\n\n'
        'You can edit or withdraw it until the deadline by logging in with your email address and PIN.\n\n'
        'Questions? Write to {{ contact_email }}.\n'),
    EmailTemplate.ACCEPTED: (
        'Your abstract has been accepted (#{{ submission_id }})',
        'Dear {{ author_names }},\n\n'
        'We are pleased to tell you that "{{ title }}" has been accepted for {{ edition }}.\n\n'
        '{{ comments }}\n\nQuestions? Write to {{ contact_email }}.\n'),
    EmailTemplate.REJECTED: (
        'Your abstract submission (#{{ submission_id }})',
        'Dear {{ author_names }},\n\n'
        'Thank you for submitting "{{ title }}" to {{ edition }}. Unfortunately we are unable to include it '
        'in this year\'s programme.\n\n{{ comments }}\n\nQuestions? Write to {{ contact_email }}.\n'),
    EmailTemplate.WAITLISTED: (
        'Your abstract is on the waiting list (#{{ submission_id }})',
        'Dear {{ author_names }},\n\n'
        '"{{ title }}" has been placed on the waiting list for {{ edition }}. We will be in touch if a place '
        'opens up.\n\n{{ comments }}\n\nQuestions? Write to {{ contact_email }}.\n'),
    EmailTemplate.REVIEWER_ASSIGNED: (
        '{{ count }} new abstract(s) to review for {{ edition }}',
        'Dear {{ reviewer_name }},\n\n'
        'Thank you for reviewing for {{ edition }}. You have been assigned {{ count }} abstract(s):\n\n'
        '{{ assignments }}\n\n'
        'Please log in to read them and submit your reviews:\n{{ review_url }}\n'
        'First time? Choose "Forgot password?" on the login page and enter this email address to set '
        'your password.\n\n'
        'Questions? Write to {{ contact_email }}.\n'),
    EmailTemplate.REMINDER: (
        'Reminder: {{ edition }}',
        'Hello,\n\nThis is a reminder about "{{ title }}" (#{{ submission_id }}).\n\n{{ comments }}\n'),
}


def create_default_templates(edition):
    """Create any missing templates for the edition (never overwrites edits). Returns the number created."""
    created = 0
    for slug, (subject, body) in DEFAULT_TEMPLATES.items():
        _, was_created = EmailTemplate.objects.get_or_create(
            edition=edition, slug=slug, defaults={'subject': subject, 'body': body})
        created += was_created
    return created


def contact_email():
    site_settings = SiteSettings.objects.first()
    return site_settings.contact_email if site_settings else settings.DEFAULT_FROM_EMAIL


def build_context(submission, comments=''):
    """Only plain strings go to templates, so an organiser's template can't reach model internals."""
    authors = [a.name for a in submission.authors.all()]
    return {
        'title': submission.title,
        'number': submission.submission_id,  # kept so templates saved before submission_id existed still work
        'submission_id': submission.submission_id,
        'author_names': ', '.join(authors) or submission.submitter.email,
        'track': submission.track.name if submission.track_id else '',
        'edition': str(submission.edition),
        'contact_email': contact_email(),
        'comments': comments,
    }


def render_template(template, context):
    """Returns (subject, body). Plain-text email, so no HTML escaping."""
    ctx = Context(context, autoescape=False)
    subject = ' '.join(Template(template.subject).render(ctx).split())
    body = Template(template.body).render(ctx)
    return subject, body


def _deliver(edition_id, slug, to, subject, body, submission=None):
    """Send one message and record the outcome. Failures are logged, not raised, so one bad address
    cannot abort a bulk send."""
    log = EmailLog(edition_id=edition_id, submission=submission, template_slug=slug, recipient=to,
                   subject=subject[:200], status=EmailLog.SENT)
    try:
        EmailMessage(subject, body, to=[to], reply_to=[contact_email()]).send(fail_silently=False)
    except Exception as exc:  # SMTP down, rate-limited, bad header...
        log.status = EmailLog.FAILED
        log.error = f'{type(exc).__name__}: {exc}'
    log.save()
    return log


def send_template(slug, submission, comments='', recipient=None):
    """Render and send the edition's template for `slug` about one submission, recording it in EmailLog.

    Returns the EmailLog, or None if the edition has no such template."""
    template = EmailTemplate.objects.filter(edition_id=submission.edition_id, slug=slug).first()
    if template is None:
        return None
    subject, body = render_template(template, build_context(submission, comments))
    return _deliver(submission.edition_id, slug, recipient or submission.submitter.email, subject, body,
                    submission=submission)


def build_reviewer_context(edition, reviewer, assignments):
    """`reviewer` is a ReviewCommitteeMember. Plain strings for the reviewer digest: {{ reviewer_name }},
    {{ count }}, {{ assignments }} (one line per abstract), {{ review_url }}, {{ edition }}, {{ contact_email }}."""
    ordered = sorted(assignments, key=lambda a: a.submission.number)
    lines = [f'  #{a.submission.submission_id}  {a.submission.title}'
             + (f'  ({a.submission.track.name})' if a.submission.track_id else '') for a in ordered]
    base = getattr(settings, 'WAGTAILADMIN_BASE_URL', '').rstrip('/')
    return {
        'reviewer_name': reviewer.name,
        'count': str(len(ordered)),
        'assignments': '\n'.join(lines),
        'review_url': base + reverse('submissions_my_reviews'),
        'edition': str(edition),
        'contact_email': contact_email(),
    }


def send_reviewer_digest(edition, reviewer, assignments):
    """One email to `reviewer` listing all of `assignments`. Returns the EmailLog, or None when there is
    nothing to send, no template, or the reviewer has no email address."""
    if not assignments or not reviewer.email:
        return None
    template = EmailTemplate.objects.filter(edition=edition, slug=EmailTemplate.REVIEWER_ASSIGNED).first()
    if template is None:
        return None
    subject, body = render_template(template, build_reviewer_context(edition, reviewer, assignments))
    return _deliver(edition.pk, EmailTemplate.REVIEWER_ASSIGNED, reviewer.email, subject, body)

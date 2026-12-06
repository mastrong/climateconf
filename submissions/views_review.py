"""Admin-side reviewing: reviewers' own screens, and the organisers' assign / scores / detail screens."""
from collections import defaultdict
from functools import wraps

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from conference.models import Edition

from .emails import send_reviewer_digest
from .forms import AssignForm, ReviewForm
from .models import EmailLog, Review, ReviewAssignment, ReviewScore, Submission, Track
from .reviewing import SORTS, assign_reviewers, score_rows

REVIEWABLE = (Submission.SUBMITTED, Submission.UNDER_REVIEW)


def needs_perm(perm):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.has_perm(perm):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def _edition(request):
    editions = list(Edition.objects.order_by('-year'))
    chosen = next((e for e in editions if str(e.pk) == request.GET.get('edition')), None)
    return editions, chosen or next((e for e in editions if hasattr(e, 'submission_call')), None) \
        or (editions[0] if editions else None)


def _notify_reviewers(request, edition, assignments):
    """One digest email per reviewer covering all their new assignments."""
    by_reviewer = defaultdict(list)
    for a in assignments:
        by_reviewer[a.reviewer].append(a)
    sent = failed = skipped = 0
    for reviewer, items in by_reviewer.items():
        log = send_reviewer_digest(edition, reviewer, items)
        if log is None:
            skipped += 1
        elif log.status == EmailLog.SENT:
            sent += 1
        else:
            failed += 1
    if sent:
        messages.success(request, f'Emailed {sent} reviewer(s).')
    if failed:
        messages.warning(request, f'{failed} email(s) failed to send; see the email log under Django admin.')
    if skipped:
        messages.warning(request, f'{skipped} reviewer(s) not emailed (no email address, or no '
                                  f'"Reviewer assigned" template for this edition).')


# ---------------------------------------------------------------------------
# Reviewers
# ---------------------------------------------------------------------------

def my_reviews(request):
    assignments = list(
        ReviewAssignment.objects.filter(reviewer__user=request.user)
        .select_related('submission__track', 'submission__edition')
        .prefetch_related('review').order_by('submission__edition__year', 'submission__number'))
    todo = [a for a in assignments if a.state in (ReviewAssignment.ASSIGNED, ReviewAssignment.IN_PROGRESS)]
    return render(request, 'submissions/admin/my_reviews.html', {
        'assignments': assignments, 'todo_count': len(todo), 'done_count': sum(
            a.state == ReviewAssignment.COMPLETED for a in assignments)})


def review(request, pk):
    """A reviewer's own assignment only (anyone else gets a 404, not even an existence hint)."""
    assignment = get_object_or_404(
        ReviewAssignment.objects.select_related('submission__track', 'submission__edition', 'submission__submitter')
        .prefetch_related('submission__authors'), pk=pk, reviewer__user=request.user)
    submission = assignment.submission
    existing = Review.objects.filter(assignment=assignment).prefetch_related('scores').first()
    criteria = list(submission.edition.review_criteria.all())
    editable = submission.status in REVIEWABLE and assignment.state != ReviewAssignment.DECLINED

    if request.method == 'POST' and editable:
        if 'decline' in request.POST:
            if existing is None:
                assignment.state = ReviewAssignment.DECLINED
                assignment.conflict_of_interest = True
                assignment.save(update_fields=['state', 'conflict_of_interest'])
                messages.success(request, f'You declined #{submission.submission_id}. The organisers will reassign it.')
                return redirect('submissions_my_reviews')
            messages.error(request, 'You have already submitted a review for this abstract.')
            return redirect(request.path)
        form = ReviewForm(request.POST, criteria=criteria)
        if form.is_valid():
            with transaction.atomic():
                obj, _ = Review.objects.update_or_create(assignment=assignment, defaults={
                    'recommendation': form.cleaned_data['recommendation'],
                    'comment_to_authors': form.cleaned_data['comment_to_authors'],
                    'confidential_comment': form.cleaned_data['confidential_comment']})
                for criterion, value in form.scores().items():
                    ReviewScore.objects.update_or_create(review=obj, criterion=criterion, defaults={'value': value})
                assignment.state = ReviewAssignment.COMPLETED
                assignment.save(update_fields=['state'])
            messages.success(request, f'Review of #{submission.submission_id} saved.')
            return redirect('submissions_my_reviews')
    else:
        initial = {}
        if existing:
            initial = {'recommendation': existing.recommendation, 'comment_to_authors': existing.comment_to_authors,
                       'confidential_comment': existing.confidential_comment,
                       **{f'score_{s.criterion_id}': s.value for s in existing.scores.all()}}
        form = ReviewForm(initial=initial, criteria=criteria)
    if not editable:
        for f in form.fields.values():
            f.disabled = True
    return render(request, 'submissions/admin/review_form.html', {
        'assignment': assignment, 'submission': submission, 'form': form, 'editable': editable,
        'heading': f'Review of #{submission.submission_id}',
        'has_review': existing is not None})


# ---------------------------------------------------------------------------
# Organisers
# ---------------------------------------------------------------------------

@needs_perm('submissions.add_reviewassignment')
def assign(request):
    editions, edition = _edition(request)
    if edition is None:
        return render(request, 'submissions/admin/assign.html', {'edition': None, 'editions': editions})

    track = request.GET.get('track') or None
    status = request.GET.get('status') or None
    under = request.GET.get('under')
    base = (Submission.objects.filter(edition=edition).exclude(status=Submission.WITHDRAWN)
            .select_related('edition', 'track', 'submitter').prefetch_related('authors', 'assignments__reviewer'))

    if request.method == 'POST':
        form = AssignForm(request.POST, edition=edition)
        ids = request.POST.getlist('submissions')
        if not ids:
            messages.error(request, 'Select at least one abstract.')
        elif form.is_valid():
            chosen = list(base.filter(pk__in=ids).order_by('number'))
            result = assign_reviewers(chosen, form.cleaned_data['reviewers'], form.cleaned_data['per_submission'])
            if form.cleaned_data['notify']:
                _notify_reviewers(request, edition, result.assignments)
            messages.success(request, f'Created {len(result.assignments)} assignment(s).')
            if result.conflicts:
                messages.warning(request, f'Skipped {result.conflicts} reviewer/abstract pair(s) because of a '
                                          f'conflict of interest (same email or affiliation as an author).')
            if result.short:
                messages.warning(request, 'Not enough eligible reviewers to reach the target for: '
                                          + ', '.join(f'#{n}' for n in result.short))
            return redirect(request.get_full_path())
    else:
        form = AssignForm(edition=edition)

    submissions = base
    if track:
        submissions = submissions.filter(track_id=track)
    if status:
        submissions = submissions.filter(status=status)
    rows = []
    for sub in submissions:
        active = [a for a in sub.assignments.all() if a.state != ReviewAssignment.DECLINED]
        rows.append({'submission': sub, 'count': len(active),
                     'completed': sum(a.state == ReviewAssignment.COMPLETED for a in active),
                     'reviewers': [{'member': a.reviewer, 'done': a.state == ReviewAssignment.COMPLETED}
                                   for a in active]})
    if under and under.isdigit():
        rows = [r for r in rows if r['count'] < int(under)]
    return render(request, 'submissions/admin/assign.html', {
        'edition': edition, 'editions': editions, 'form': form, 'rows': rows,
        # Same rule as AssignForm's reviewer list: needs a linked, active account.
        'members_without_email': edition.reviewers.exclude(user__isnull=False, user__is_active=True).count(),
        'tracks': Track.objects.filter(edition=edition), 'statuses': Submission.STATUSES,
        'filters': {'track': track or '', 'status': status or '', 'under': under or ''}})


@needs_perm('submissions.view_submission')
def scores(request):
    editions, edition = _edition(request)
    if edition is None:
        return render(request, 'submissions/admin/scores.html', {'edition': None, 'editions': editions})
    track = request.GET.get('track') or None
    status = request.GET.get('status') or None
    sort = request.GET.get('sort') if request.GET.get('sort') in SORTS else 'number'
    rows, criteria, max_total = score_rows(edition, track=track, status=status, sort=sort)
    return render(request, 'submissions/admin/scores.html', {
        'edition': edition, 'editions': editions, 'rows': rows, 'criteria': criteria, 'max_total': max_total,
        'tracks': Track.objects.filter(edition=edition), 'statuses': Submission.STATUSES,
        'filters': {'track': track or '', 'status': status or '', 'sort': sort}})


@needs_perm('submissions.view_submission')
def submission_reviews(request, pk):
    submission = get_object_or_404(
        Submission.objects.select_related('track', 'edition', 'submitter').prefetch_related('authors'), pk=pk)
    criteria = list(submission.edition.review_criteria.all())
    entries = []
    for a in submission.assignments.select_related('reviewer').prefetch_related('review__scores'):
        r = getattr(a, 'review', None)
        by_criterion = {s.criterion_id: s.value for s in r.scores.all()} if r else {}
        entries.append({'assignment': a, 'review': r, 'scores': [by_criterion.get(c.pk) for c in criteria]})
    return render(request, 'submissions/admin/submission_reviews.html', {
        'submission': submission, 'criteria': criteria, 'entries': entries,
        'edit_url': reverse('wagtailsnippets_submissions_submission:edit', args=[submission.pk])})

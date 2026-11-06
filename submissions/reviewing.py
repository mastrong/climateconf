"""Reviewer assignment (with conflict-of-interest checks) and score summaries. No request/response code here."""
from collections import Counter
from dataclasses import dataclass, field

from django.db import transaction

from .models import Review, ReviewAssignment, Submission


def _norm(text):
    return ' '.join((text or '').lower().split())


def conflict_reason(reviewer, submission):
    """Why `reviewer` shouldn't review `submission`, or '' if there is no conflict.
    Checks email matches (author, co-author, submitter) and identical affiliation text."""
    email = _norm(reviewer.email)
    profile = getattr(reviewer, 'reviewer_profile', None)
    affiliation = _norm(profile.affiliation) if profile else ''
    if email and email == _norm(submission.submitter.email):
        return 'is the submitter'
    for author in submission.authors.all():
        if email and email == _norm(author.email):
            return f'is an author ({author.name})'
        if affiliation and affiliation == _norm(author.affiliation):
            return f'same affiliation as {author.name}'
    return ''


@dataclass
class AssignResult:
    assignments: list = field(default_factory=list)
    conflicts: int = 0          # reviewer/submission pairs skipped for a conflict
    short: list = field(default_factory=list)  # submission numbers that couldn't reach the requested count


def assign_reviewers(submissions, reviewers, per_submission=None):
    """Assign reviewers to submissions.

    per_submission=None gives every chosen reviewer every submission. With a number, each submission is topped
    up to that many active reviewers, picking the least-loaded eligible reviewers first so work is spread evenly.
    Reviewers who already have (or declined) an assignment are never re-assigned, and conflicts are skipped.
    """
    reviewers = list(reviewers)
    result = AssignResult()
    with transaction.atomic():
        loads = Counter(ReviewAssignment.objects.filter(reviewer__in=reviewers)
                        .exclude(state=ReviewAssignment.DECLINED).values_list('reviewer_id', flat=True))
        for sub in submissions:
            existing = {a.reviewer_id: a for a in sub.assignments.all()}
            active = sum(1 for a in existing.values() if a.state != ReviewAssignment.DECLINED)
            eligible = []
            for reviewer in reviewers:
                if reviewer.pk in existing:
                    continue
                if conflict_reason(reviewer, sub):
                    result.conflicts += 1
                else:
                    eligible.append(reviewer)
            eligible.sort(key=lambda r: (loads[r.pk], r.pk))
            if per_submission is None:
                chosen = eligible
            else:
                need = max(per_submission - active, 0)
                chosen = eligible[:need]
                if len(chosen) < need:
                    result.short.append(sub.number)
            for reviewer in chosen:
                profile = getattr(reviewer, 'reviewer_profile', None)
                result.assignments.append(ReviewAssignment(
                    submission=sub, reviewer=reviewer,
                    committee_member=profile.committee_member if profile else None))
                loads[reviewer.pk] += 1
        ReviewAssignment.objects.bulk_create(result.assignments)
        Submission.objects.filter(pk__in={a.submission_id for a in result.assignments},
                                  status=Submission.SUBMITTED).update(status=Submission.UNDER_REVIEW)
    return result


# ---------------------------------------------------------------------------
# Score summary
# ---------------------------------------------------------------------------

SORTS = {
    'number': (lambda r: r['submission'].number, False),
    'average': (lambda r: (r['average'] is None, -(r['average'] or 0)), False),
    'spread': (lambda r: (r['spread'] is None, -(r['spread'] or 0)), False),
    'reviews': (lambda r: r['completed'], False),
}


def score_rows(edition, track=None, status=None, sort='number'):
    """One row per submission: review counts, mean total (and as % of the maximum), spread between
    reviewers (max - min total, to spot disagreement), recommendation counts and per-criterion means."""
    criteria = list(edition.review_criteria.all())
    max_total = sum(c.max_score for c in criteria)
    submissions = (Submission.objects.filter(edition=edition).select_related('track', 'submitter')
                   .prefetch_related('authors', 'assignments__reviewer', 'assignments__review__scores'))
    if track:
        submissions = submissions.filter(track=track)
    if status:
        submissions = submissions.filter(status=status)
    rows = []
    for sub in submissions:
        assignments = [a for a in sub.assignments.all() if a.state != ReviewAssignment.DECLINED]
        reviews = [a.review for a in assignments if hasattr(a, 'review')]
        totals = [r.total_score for r in reviews]
        per_criterion = []
        for c in criteria:
            values = [s.value for r in reviews for s in r.scores.all() if s.criterion_id == c.pk]
            per_criterion.append(round(sum(values) / len(values), 2) if values else None)
        average = sum(totals) / len(totals) if totals else None
        rows.append({
            'submission': sub, 'assigned': len(assignments), 'completed': len(reviews),
            'average': round(average, 2) if average is not None else None,
            'percent': round(100 * average / max_total) if average is not None and max_total else None,
            'spread': (max(totals) - min(totals)) if len(totals) > 1 else None,
            'recommendations': ' · '.join(
                f'{label} ×{n}' for value, label in Review.RECOMMENDATIONS
                if (n := sum(r.recommendation == value for r in reviews))),
            'per_criterion': per_criterion,
        })
    key, reverse = SORTS.get(sort, SORTS['number'])
    rows.sort(key=key, reverse=reverse)
    return rows, criteria, max_total

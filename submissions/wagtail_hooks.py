"""Admin menus for abstract management, using the same snippet pattern as conference/wagtail_hooks.py."""
import django_filters
from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import redirect
from django.urls import path, reverse
from wagtail import hooks
from wagtail.admin.filters import WagtailFilterSet
from wagtail.admin.menu import MenuItem
from wagtail.admin.ui.tables import Column
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from conference.models import Edition

from . import views_review
from .models import (REVIEWERS_GROUP, EmailTemplate, ReviewAssignment, ReviewCriterion, ReviewScore, Submission,
                     SubmissionCall, Track)


@hooks.register('before_delete_snippet')
def block_deleting_criteria_with_scores(request, instances):
    """ReviewScore.criterion is RESTRICT, which Wagtail doesn't guard itself: explain instead of erroring."""
    if not instances or not isinstance(instances[0], ReviewCriterion):
        return None
    used = [c for c in instances if ReviewScore.objects.filter(criterion=c).exists()]
    if not used:
        return None
    messages.error(request, 'Not deleted: reviewers have already scored ' + ', '.join(c.name for c in used) + '.')
    return redirect(reverse('wagtailsnippets_submissions_reviewcriterion:list'))


class EditionFilterSet(WagtailFilterSet):
    edition = django_filters.ModelChoiceFilter(queryset=Edition.objects.all(), label='Edition')


def edition_filterset(model):
    meta = type('Meta', (), {'model': model, 'fields': ['edition']})
    return type(f'{model.__name__}FilterSet', (EditionFilterSet,), {'Meta': meta})


class SubmissionFilterSet(WagtailFilterSet):
    class Meta:
        model = Submission
        fields = ['edition', 'track', 'status', 'presentation_type']


def _review_progress(submission):
    return f'{submission.reviews_completed} / {submission.reviews_assigned}'


class SubmissionViewSet(SnippetViewSet):
    model = Submission
    icon = 'doc-full'
    list_display = ['submission_id', 'title', 'track', 'presentation_type', 'status',
                    Column('reviews', label='Reviews (done / assigned)', accessor=_review_progress,
                           sort_key='reviews_completed'),
                    'submitter', 'created_at']
    list_export = ['submission_id', 'title', 'track', 'presentation_type', 'status', 'submitter', 'keywords', 'created_at']
    filterset_class = SubmissionFilterSet
    search_fields = ['title', 'abstract', 'keywords', 'authors__name', 'authors__affiliation', 'submitter__email']
    list_per_page = 50
    inspect_view_enabled = True
    menu_label = 'Submissions'

    def get_queryset(self, request):
        # Declined assignments don't count, matching the Scores and Assign pages. distinct=True because
        # searching joins authors, which would otherwise multiply the counts.
        active = ~Q(assignments__state=ReviewAssignment.DECLINED)
        # Submitter and Track __str__ both include their edition's year, hence the nested select_related.
        return Submission.objects.select_related('edition', 'track__edition', 'submitter__edition').annotate(
            reviews_assigned=Count('assignments', filter=active, distinct=True),
            reviews_completed=Count('assignments', filter=Q(assignments__state=ReviewAssignment.COMPLETED),
                                    distinct=True))


class CallViewSet(SnippetViewSet):
    model = SubmissionCall
    icon = 'date'
    list_display = ['edition', 'opens', 'closes', 'edits_close']
    menu_label = 'Calls for abstracts'


class TrackViewSet(SnippetViewSet):
    model = Track
    icon = 'folder-open-1'
    list_display = ['name', 'stream', 'edition', 'sort_order']
    filterset_class = edition_filterset(Track)


class CriterionViewSet(SnippetViewSet):
    model = ReviewCriterion
    icon = 'tick'
    list_display = ['name', 'max_score', 'edition', 'sort_order']
    filterset_class = edition_filterset(ReviewCriterion)
    menu_label = 'Review criteria'


class EmailTemplateViewSet(SnippetViewSet):
    model = EmailTemplate
    icon = 'mail'
    list_display = ['slug', 'subject', 'edition']
    filterset_class = edition_filterset(EmailTemplate)
    menu_label = 'Email templates'


class AbstractsGroup(SnippetViewSetGroup):
    items = (SubmissionViewSet, CallViewSet, TrackViewSet, CriterionViewSet, EmailTemplateViewSet)
    menu_label = 'Abstracts'
    menu_icon = 'doc-full'
    menu_order = 205


register_snippet(AbstractsGroup)


# ---------------------------------------------------------------------------
# Reviewing screens
# ---------------------------------------------------------------------------

@hooks.register('register_admin_urls')
def register_review_urls():
    return [
        path('reviewing/mine/', views_review.my_reviews, name='submissions_my_reviews'),
        path('reviewing/mine/<int:pk>/', views_review.review, name='submissions_review'),
        path('reviewing/assign/', views_review.assign, name='submissions_assign'),
        path('reviewing/scores/', views_review.scores, name='submissions_scores'),
        path('reviewing/scores/<int:pk>/', views_review.submission_reviews, name='submissions_submission_reviews'),
    ]


class ReviewerMenuItem(MenuItem):
    """Shown to people who have reviews to do, or who are in the Reviewers group."""
    def is_shown(self, request):
        user = request.user
        return (user.committee_memberships.exists() or user.groups.filter(name=REVIEWERS_GROUP).exists())


class PermissionMenuItem(MenuItem):
    def __init__(self, *args, perm, **kwargs):
        super().__init__(*args, **kwargs)
        self.perm = perm

    def is_shown(self, request):
        return request.user.has_perm(self.perm)


@hooks.register('register_admin_menu_item')
def register_my_reviews_menu_item():
    return ReviewerMenuItem('My reviews', reverse('submissions_my_reviews'), icon_name='tick', order=206)


@hooks.register('register_admin_menu_item')
def register_assign_menu_item():
    return PermissionMenuItem('Assign reviewers', reverse('submissions_assign'), icon_name='group', order=207,
                              perm='submissions.add_reviewassignment')


@hooks.register('register_admin_menu_item')
def register_scores_menu_item():
    return PermissionMenuItem('Review scores', reverse('submissions_scores'), icon_name='list-ul', order=208,
                              perm='submissions.view_submission')

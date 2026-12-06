"""Admin layout for the Edition-scoped snippets: grouped menus, filters, search."""
import django_filters
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import path, reverse
from wagtail import hooks
from wagtail.admin.filters import WagtailFilterSet
from wagtail.admin.menu import MenuItem
from wagtail.admin.ui.tables import BooleanColumn
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from . import views_board
from .models import (ConferenceDay, Edition, Institution, InstitutionCategory, Person, ReviewCommitteeMember,
                     Room, Session)


@hooks.register('before_delete_snippet')
def block_deleting_committee_members_with_assignments(request, instances):
    """Assignments point at committee members with on_delete=RESTRICT (so reviews are never lost). Wagtail doesn't
    guard RESTRICT itself, so explain instead of letting the delete error out."""
    if not instances or not isinstance(instances[0], ReviewCommitteeMember):
        return None
    busy = [m for m in instances if m.assignments.exists()]
    if not busy:
        return None
    names = ', '.join(m.name for m in busy)
    messages.error(request, f'Not deleted: {names} {"has" if len(busy) == 1 else "have"} review assignments. '
                            'Untick "On home page" to hide them, or clear their email to remove their login.')
    return redirect(reverse('wagtailsnippets_conference_reviewcommitteemember:list'))


def edition_filter(field='edition'):
    return django_filters.ModelChoiceFilter(
        field_name=field, queryset=Edition.objects.all(), label='Edition')


class EditionFilterSet(WagtailFilterSet):
    edition = edition_filter()

    class Meta:
        fields = ['edition']


class SessionFilterSet(WagtailFilterSet):
    edition = edition_filter('day__edition')

    class Meta:
        model = Session
        fields = ['edition', 'day', 'type', 'room']


class PersonFilterSet(WagtailFilterSet):
    class Meta:
        model = Person
        fields = ['edition', 'role']


class InstitutionFilterSet(WagtailFilterSet):
    edition = edition_filter('category__edition')

    class Meta:
        model = Institution
        fields = ['edition', 'category']


def edition_filterset(model):
    return type(f'{model.__name__}FilterSet', (EditionFilterSet,), {'Meta': type('Meta', (), {
        'model': model, 'fields': ['edition']})})


class EditionViewSet(SnippetViewSet):
    model = Edition
    icon = 'date'
    list_display = ['year', 'city', 'country', 'start_date', 'end_date']


class SessionViewSet(SnippetViewSet):
    model = Session
    icon = 'time'
    list_display = ['start', 'title', 'type', 'room', 'day', 'speaker_names', 'external_id']
    filterset_class = SessionFilterSet
    search_fields = ['title', 'abstract', 'external_id', 'people__name']
    list_per_page = 50
    inspect_view_enabled = True


class DayViewSet(SnippetViewSet):
    model = ConferenceDay
    icon = 'date'
    list_display = ['edition', 'number', 'date', 'stream']
    filterset_class = edition_filterset(ConferenceDay)


class RoomViewSet(SnippetViewSet):
    model = Room
    icon = 'home'
    list_display = ['name', 'edition']
    filterset_class = edition_filterset(Room)


class ProgrammeGroup(SnippetViewSetGroup):
    items = (SessionViewSet, DayViewSet, RoomViewSet)
    menu_label = 'Programme'
    menu_icon = 'time'
    menu_order = 200


@hooks.register('register_admin_urls')
def register_board_urls():
    return [
        path('schedule-board/', views_board.board, name='schedule_board'),
        path('schedule-board/data/', views_board.board_data, name='schedule_board_data'),
        path('schedule-board/save/', views_board.board_save, name='schedule_board_save'),
        path('schedule-board/duplicate/', views_board.board_duplicate, name='schedule_board_duplicate'),
    ]


class BoardMenuItem(MenuItem):
    """Only for people who can edit sessions (the board views check the same permission)."""
    def is_shown(self, request):
        return request.user.has_perm('conference.change_session')


@hooks.register('register_admin_menu_item')
def register_board_menu_item():
    return BoardMenuItem('Schedule board', reverse('schedule_board'), icon_name='table', order=199)


class PersonViewSet(SnippetViewSet):
    model = Person
    icon = 'user'
    list_display = ['name', 'role', 'affiliation', 'edition']
    filterset_class = PersonFilterSet
    search_fields = ['name', 'affiliation']
    menu_label = 'Organisers & speakers'


class ReviewerViewSet(SnippetViewSet):
    model = ReviewCommitteeMember
    icon = 'group'
    list_display = ['name', 'institution', 'email', BooleanColumn('can_review', label='Can review'),
                    BooleanColumn('show_on_homepage', label='On home page'), 'edition']
    filterset_class = edition_filterset(ReviewCommitteeMember)
    search_fields = ['name', 'institution', 'email']
    list_per_page = 50
    menu_label = 'Review committee'


class PeopleGroup(SnippetViewSetGroup):
    items = (PersonViewSet, ReviewerViewSet)
    menu_label = 'People'
    menu_icon = 'user'
    menu_order = 210


class InstitutionViewSet(SnippetViewSet):
    model = Institution
    icon = 'site'
    list_display = ['name', 'category']
    filterset_class = InstitutionFilterSet
    search_fields = ['name', 'text']


class CategoryViewSet(SnippetViewSet):
    model = InstitutionCategory
    icon = 'folder-open-1'
    list_display = ['name', 'edition', 'sort_order']
    filterset_class = edition_filterset(InstitutionCategory)


class InstitutionGroup(SnippetViewSetGroup):
    items = (InstitutionViewSet, CategoryViewSet)
    menu_label = 'Institutions'
    menu_icon = 'site'
    menu_order = 220


register_snippet(ProgrammeGroup)
register_snippet(PeopleGroup)
register_snippet(InstitutionGroup)
register_snippet(EditionViewSet)


# Stripe highlights for the About callout: words coloured with the logo's 2005 gold or
# 1995 sky. Stored as <span class="hl-gold|hl-sky">; style.css colours them on the page.
@hooks.register('register_rich_text_features')
def register_stripe_highlights(features):
    import wagtail.admin.rich_text.editors.draftail.features as draftail_features
    from wagtail.admin.rich_text.converters.html_to_contentstate import InlineStyleElementHandler

    for name, style, css_class, label, description, preview in (
        ('highlight-gold', 'HL_GOLD', 'hl-gold', 'Gold', 'Gold highlight (2005 stripe)', '#FFF2BB'),
        ('highlight-sky', 'HL_SKY', 'hl-sky', 'Sky', 'Blue highlight (1995 stripe)', '#D6EAF4'),
    ):
        features.register_editor_plugin('draftail', name, draftail_features.InlineStyleFeature({
            'type': style,
            'label': label,
            'description': description,
            'style': {'backgroundColor': preview, 'fontWeight': '700'},
        }))
        features.register_converter_rule('contentstate', name, {
            'from_database_format': {f'span[class="{css_class}"]': InlineStyleElementHandler(style)},
            'to_database_format': {'style_map': {style: {'element': 'span', 'props': {'class': css_class}}}},
        })

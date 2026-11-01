"""Admin layout for the Edition-scoped snippets: grouped menus, filters, search."""
import django_filters
from wagtail.admin.filters import WagtailFilterSet
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from .models import (ConferenceDay, Edition, Institution, InstitutionCategory, Person, ReviewCommitteeMember,
                     Room, Session)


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
    list_display = ['name', 'institution', 'edition']
    filterset_class = edition_filterset(ReviewCommitteeMember)
    search_fields = ['name', 'institution']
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

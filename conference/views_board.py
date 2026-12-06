"""Admin schedule board: a day-by-room grid where sessions are moved and resized by dragging."""
import json
from datetime import datetime
from functools import wraps

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .models import ConferenceDay, Edition, Room, Session, SessionPerson


def board_permission(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.has_perm('conference.change_session'):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper


def _time(value):
    return datetime.strptime(value, '%H:%M').time()


def _version(s):
    return s.updated_at.isoformat() if s.updated_at else ''


def _session_json(s):
    d = s.as_dict()
    return {
        'pk': s.pk, 'version': _version(s), 'room': s.room_id or '', 'start': d['start'], 'end': d['end'], 'type': s.type,
        'title': s.title, 'speaker': d['speaker'],
        'edit_url': reverse('wagtailsnippets_conference_session:edit', args=[s.pk]),
    }


@board_permission
def board(request):
    editions = list(Edition.objects.order_by('-year'))
    edition = next((e for e in editions if str(e.pk) == request.GET.get('edition')), editions[0] if editions else None)
    days = list(edition.days.all()) if edition else []
    config = {
        'dataUrl': reverse('schedule_board_data'), 'saveUrl': reverse('schedule_board_save'),
        'duplicateUrl': reverse('schedule_board_duplicate'),
        'types': [t for t, _ in Session.TYPES],
        'days': [{'pk': d.pk, 'label': d.long_label} for d in days],
        'rooms': [{'pk': r.pk, 'name': r.name} for r in edition.rooms.all()] if edition else [],
    }
    return render(request, 'conference/admin/board.html', {
        'editions': editions, 'edition': edition, 'board_config': config})


@board_permission
def board_data(request):
    day = get_object_or_404(ConferenceDay, pk=request.GET.get('day'))
    sessions = day.sessions.select_related('day', 'room').prefetch_related('people')
    return JsonResponse({'sessions': [_session_json(s) for s in sessions]})


@board_permission
@require_POST
def board_save(request):
    """Create (no pk) or update (pk) a session. Only the keys sent are changed.

    An update that sends the `version` the board loaded is refused (409) if the session has been saved by
    someone else since; a session deleted in the meantime gives a 404. Both responses carry a JSON error.
    """
    data = json.loads(request.body)
    with transaction.atomic():
        if data.get('pk'):
            s = Session.objects.select_for_update(of=('self',)).select_related('day').filter(pk=data['pk']).first()
            if s is None:
                return JsonResponse({'error': 'This session no longer exists.'}, status=404)
            if 'version' in data and data['version'] != _version(s):
                return JsonResponse({'error': 'Someone else changed this session.'}, status=409)
            if 'day' in data:
                s.day = get_object_or_404(ConferenceDay, pk=data['day'], edition=s.day.edition)
        else:
            s = Session(day=get_object_or_404(ConferenceDay, pk=data.get('day')))
        try:
            if 'room' in data:
                s.room = get_object_or_404(Room, pk=data['room'], edition=s.day.edition) if data['room'] else None
            for field in ('start', 'end'):
                if field in data:
                    setattr(s, field, _time(data[field]))
            for field in ('type', 'title'):
                if field in data:
                    setattr(s, field, data[field].strip())
            if not s.title:
                raise ValidationError({'title': 'Title is required.'})
            s.full_clean()
        except (ValidationError, ValueError) as e:
            msg = '; '.join(e.messages) if isinstance(e, ValidationError) else 'Invalid time.'
            return JsonResponse({'error': msg}, status=400)
        s.save()
    return JsonResponse({'session': _session_json(s)})


@board_permission
@require_POST
def board_duplicate(request):
    """Copy every session (and its people) from one day onto another day of the same edition."""
    data = json.loads(request.body)
    source = get_object_or_404(ConferenceDay, pk=data.get('source'))
    target = get_object_or_404(ConferenceDay, pk=data.get('target'), edition=source.edition)
    if source == target:
        return JsonResponse({'error': 'Choose a different day.'}, status=400)
    if target.sessions.exists():
        return JsonResponse({'error': 'The target day already has sessions.'}, status=400)
    for s in source.sessions.prefetch_related('people'):
        copy = Session.objects.create(
            day=target, room=s.room, start=s.start, end=s.end, type=s.type, title=s.title,
            abstract=s.abstract, phase=s.phase, authors=s.authors, sponsor=s.sponsor)
        for p in s.people.all():
            SessionPerson.objects.create(
                session=copy, role=p.role, name=p.name, affiliation=p.affiliation, sort_order=p.sort_order)
    return JsonResponse({'ok': True})

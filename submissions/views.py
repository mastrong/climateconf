from functools import cache

from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from conference.models import Edition

from .emails import send_template
from .forms import (AccessForm, AuthorFormSet, LOGIN_ERROR, NewSubmissionForm, SubmissionForm,
                    authors_from_formset)
from .models import Submission, SubmissionAuthor, Submitter
from .throttle import ip_blocked, record_ip_failure

SESSION_KEY = 'submitter_id'
EDITABLE_STATUSES = (Submission.SUBMITTED, Submission.UNDER_REVIEW)


@cache
def _dummy_hash():
    return make_password('000000')


def get_edition():
    """The edition currently collecting abstracts: the latest one that has a call."""
    return Edition.objects.filter(submission_call__isnull=False).select_related('submission_call').first()


def _login(request, submitter):
    request.session.cycle_key()
    request.session[SESSION_KEY] = submitter.pk


def _current_submitter(request):
    pk = request.session.get(SESSION_KEY)
    return Submitter.objects.filter(pk=pk).select_related('edition').first() if pk else None


def _save_authors(submission, authors):
    SubmissionAuthor.objects.filter(submission=submission).delete()
    SubmissionAuthor.objects.bulk_create([
        SubmissionAuthor(submission=submission, sort_order=i, name=a['name'], email=a.get('email', ''),
                         affiliation=a.get('affiliation', ''), is_presenting=a.get('is_presenting', False),
                         is_corresponding=a.get('is_corresponding', False))
        for i, a in enumerate(authors)])


def _authors_or_error(formset):
    """Cleaned authors; if every row was deleted or blank, attach an error to the formset and return []."""
    authors = authors_from_formset(formset)
    if not authors:
        formset._non_form_errors = formset.error_class(['Add at least one author.'])
    return authors


def _too_many(request):
    return render(request, 'submissions/blocked.html', status=429)


@never_cache
def submit(request):
    edition = get_edition()
    if edition is None:
        return render(request, 'submissions/closed.html', {'call': None})
    call = edition.submission_call
    if not call.is_open:
        return render(request, 'submissions/closed.html', {
            'call': call, 'edition': edition, 'not_yet_open': bool(call.opens and call.opens > timezone.now())})

    if request.method == 'POST':
        if ip_blocked(request):
            return _too_many(request)
        form = NewSubmissionForm(request.POST, edition=edition, call=call)
        formset = AuthorFormSet(request.POST, prefix='authors')
        form_ok, formset_ok = form.is_valid(), formset.is_valid()
        if form.pin_failed:
            record_ip_failure(request)
        authors = _authors_or_error(formset) if formset_ok else []
        if form_ok and formset_ok and authors:
            with transaction.atomic():
                submitter = form.submitter
                if submitter is None:
                    submitter = Submitter(edition=edition, email=form.cleaned_data['email'])
                    submitter.set_pin(form.cleaned_data['pin'])
                    submitter.save()
                submission = form.save(commit=False)
                submission.edition = edition
                submission.submitter = submitter
                submission.save()
                _save_authors(submission, authors)
            send_template('received', submission)
            _login(request, submitter)
            messages.success(request, f'Thank you! Your abstract was submitted as #{submission.submission_id}. '
                                      f'Keep your email and PIN: you need them to edit it.')
            return redirect('submissions:mine')
    else:
        form = NewSubmissionForm(edition=edition, call=call)
        formset = AuthorFormSet(prefix='authors')
    return render(request, 'submissions/submit.html', {'form': form, 'formset': formset, 'call': call,
                                                       'edition': edition})


@never_cache
def access(request):
    form = AccessForm(request.POST or None)
    if request.method == 'POST':
        if ip_blocked(request):
            return _too_many(request)
        if form.is_valid():
            edition = get_edition()
            email = form.cleaned_data['email'].strip().lower()
            submitter = Submitter.objects.filter(edition=edition, email=email).first() if edition else None
            if submitter is None:
                check_password(form.cleaned_data['pin'], _dummy_hash())  # keep timing similar
            elif submitter.check_pin(form.cleaned_data['pin']):
                _login(request, submitter)
                return redirect('submissions:mine')
            record_ip_failure(request)
            form.add_error(None, LOGIN_ERROR)
    return render(request, 'submissions/access.html', {'form': form})


@never_cache
def mine(request):
    submitter = _current_submitter(request)
    if submitter is None:
        return redirect('submissions:access')
    submissions = submitter.submissions.select_related('edition', 'track').prefetch_related('authors')
    call = getattr(submitter.edition, 'submission_call', None)
    return render(request, 'submissions/mine.html', {
        'submitter': submitter, 'submissions': submissions, 'call': call,
        'can_add': bool(call and call.is_open), 'editable_statuses': EDITABLE_STATUSES})


@never_cache
def edit(request, number):
    submitter = _current_submitter(request)
    if submitter is None:
        return redirect('submissions:access')
    submission = get_object_or_404(Submission, edition=submitter.edition, submitter=submitter, number=number)
    call = getattr(submitter.edition, 'submission_call', None)
    editable = bool(call and call.can_edit and submission.status in EDITABLE_STATUSES)
    ctx = {'submission': submission, 'editable': editable, 'call': call}

    if request.method == 'POST' and editable:
        if 'withdraw' in request.POST:
            submission.status = Submission.WITHDRAWN
            submission.save(update_fields=['status', 'updated_at'])
            messages.success(request, f'Submission #{submission.submission_id} has been withdrawn.')
            return redirect('submissions:mine')
        form = SubmissionForm(request.POST, instance=submission, edition=submitter.edition, call=call)
        formset = AuthorFormSet(request.POST, prefix='authors')
        form_ok, formset_ok = form.is_valid(), formset.is_valid()
        authors = _authors_or_error(formset) if formset_ok else []
        if form_ok and formset_ok and authors:
            with transaction.atomic():
                form.save()
                _save_authors(submission, authors)
            messages.success(request, f'Submission #{submission.submission_id} was updated.')
            return redirect('submissions:mine')
    else:
        form = SubmissionForm(instance=submission, edition=submitter.edition, call=call)
        formset = AuthorFormSet(prefix='authors', initial=[
            {'name': a.name, 'email': a.email, 'affiliation': a.affiliation,
             'is_presenting': a.is_presenting, 'is_corresponding': a.is_corresponding}
            for a in submission.authors.all()])
    if not editable:
        for f in form.fields.values():
            f.disabled = True
    ctx.update(form=form, formset=formset)
    return render(request, 'submissions/edit.html', ctx)


@require_POST
def logout(request):
    request.session.pop(SESSION_KEY, None)
    return redirect('submissions:access')

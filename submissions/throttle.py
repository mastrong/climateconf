"""Per-IP limit on failed PIN attempts. The per-email lockout on Submitter stops guessing one account;
this stops one client trying the same PIN across many emails."""
from django.conf import settings
from django.core.cache import cache

IP_LIMIT = 30
IP_WINDOW = 15 * 60


def client_ip(request):
    if getattr(settings, 'TRUST_X_FORWARDED_FOR', False):
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if forwarded:
            # The last entry is the one our own proxy appended; earlier ones can be forged by the client.
            return forwarded.split(',')[-1].strip()
    return request.META.get('REMOTE_ADDR', '')


def _key(request):
    return f'submissions:pin-fail:{client_ip(request)}'


def ip_blocked(request):
    return cache.get(_key(request), 0) >= IP_LIMIT


def record_ip_failure(request):
    key = _key(request)
    cache.add(key, 0, IP_WINDOW)
    try:
        cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, IP_WINDOW)

"""Check paid access before an interactive operation starts work."""
from functools import wraps
import time

from django.http import JsonResponse
from django.shortcuts import redirect

from plogical.acl import ACLManager


def premium_entitlement_required(feature, *, label='Premium feature', flags=(), page_redirect=None):
    def decorate(operation):
        @wraps(operation)
        def checked(*args, **kwargs):
            try:
                status = ACLManager.CheckForPremFeature(feature)
                available = type(status) is int and status == 1
            except Exception:
                available = False
            if not available:
                if page_redirect:
                    return redirect(page_redirect)
                data = {flag: 0 for flag in flags}
                data.update(status=0, error_message=f'An active {label} entitlement is required.')
                return JsonResponse(data)
            return operation(*args, **kwargs)
        return checked
    return decorate


def entitlement_remembered(request, feature, seconds, key):
    """Whether a paid feature is active, for a request that a page repeats every second.

    A "yes" is noted with its time in the signed-in session under `key` and
    answers for `seconds` without the add-on service being asked again. The
    service is then not asked every second, and a short outage of it does not
    interrupt what the page shows. A "no" is never noted.
    """
    now = time.time()
    try:
        noted = float(request.session.get(key))
    except (TypeError, ValueError):
        noted = None
    if noted is not None and 0 <= now - noted <= seconds:
        return True
    try:
        status = ACLManager.CheckForPremFeature(feature)
        available = type(status) is int and status == 1
    except Exception:
        available = False
    if available:
        request.session[key] = now
    return available

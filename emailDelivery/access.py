"""Email Delivery changes the mail set-up of the whole server: administrators only."""
import functools

from django.http import JsonResponse

from plogical.acl import ACLManager


def admin_only(view):
    @functools.wraps(view)
    def checked(request, *arguments, **options):
        try:
            userID = request.session['userID']
        except KeyError:
            return JsonResponse({'success': False, 'error': 'Not authenticated'}, status=401)
        if ACLManager.loadedACL(userID).get('admin') != 1:
            return JsonResponse({'success': False, 'error': 'Access denied'}, status=403)
        return view(request, *arguments, **options)
    return checked

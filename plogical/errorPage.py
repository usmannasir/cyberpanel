"""An error shown in place of a page."""
from django.http import HttpResponse


def error_page(message, status=200):
    """Plain text: whatever the message contains, the browser does not run it."""
    response = HttpResponse(str(message), content_type='text/plain; charset=utf-8', status=status)
    response['X-Content-Type-Options'] = 'nosniff'
    return response

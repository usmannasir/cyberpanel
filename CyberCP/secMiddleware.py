# coding=utf-8
import os.path

from plogical.CyberCPLogFileWriter import CyberCPLogFileWriter as logging
from django.shortcuts import HttpResponse, render
import json
import ipaddress
import re
from loginSystem.models import Administrator
from CyberCP.sessionSecurity import (ACCOUNT_STAMP, get_client_ip, login_ended, remember_account,
                                     session_ip_matches)


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' "
    "https://www.jsdelivr.com https://cdn.jsdelivr.net https://code.jquery.com "
    "https://code.angularjs.org https://cdnjs.cloudflare.com "
    "https://maxcdn.bootstrapcdn.com https://ajax.googleapis.com https://js.stripe.com; "
    "connect-src *; "
    "font-src 'self' data: https:; "
    "style-src 'self' 'unsafe-inline' https:; "
    "img-src 'self' data: blob: https:; "
    "frame-src 'self' blob: https://www.youtube.com https://www.youtube-nocookie.com "
    "https://stripe.com https://*.stripe.com; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'self'; form-action 'self' https:"
)


# What a value may not contain: on the pages of the panel, and on the addresses that take JSON of other programs.
REFUSED_SIGNS = ('- -', '\n', ';', '&', '|', '...', '`', '$', '(', ')', "'", '[', ']', '{', '}', ':', '<', '>')
REFUSED_API_SIGNS = ('- -', '\n', ';', '&&', '|', '...', '`', '$', '../')
API_PATHS = ('/api/', '/cloudAPI/', '/docker/', '/websites/docker/', '/aiscanner/scheduled-scans')
API_PAGES = ('/verifyLogin', '/users/submitUserCreation', '/emailPremium/saveSpamAssassinConfigurations')


def texts_inside(value):
    """Every text in a list or an object, however deep: the values, and the names in objects."""
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, dict):
            yield from map(str, item)
            waiting.extend(item.values())
        elif isinstance(item, (list, tuple)):
            waiting.extend(item)
        elif isinstance(item, str):
            yield item


class secMiddleware:
    HIGH = 0
    LOW = 1

    WEBMAIL_PUBLIC_PATHS = (
        '/webmail/login',
        '/webmail/api/login',
        '/webmail/api/logout',
    )

    @staticmethod
    def _has_standalone_webmail_session(request):
        from webmail import mailbox_secret
        return bool(
            request.session.get('webmail_standalone')
            and request.session.get('webmail_email')
            and mailbox_secret.present(request)
            and mailbox_secret.still_current(request)
        )

    # The most a request may bring that needs no sign-in. Such a request is
    # refused before any of it is read; a webhook, the API and the cloud API
    # may bring more than a sign-in form.
    SMALL_BODY = 1024 * 1024
    LARGE_BODY = 32 * 1024 * 1024

    @staticmethod
    def _body_length(request):
        """The length the request declares: more than that is never read."""
        try:
            return max(0, int(request.META.get('CONTENT_LENGTH') or 0))
        except ValueError:
            return 0

    get_client_ip = staticmethod(get_client_ip)

    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def _sign_in_again(request, message):
        """The answer to a request whose panel sign-in no longer counts."""
        if request.method in ('GET', 'HEAD'):
            from django.shortcuts import redirect
            return redirect('/')
        return HttpResponse(json.dumps({
            'error_message': message, 'errorMessage': message,
            'sessionExpired': True,
        }), content_type='application/json')

    def _answer(self, request):
        """Pass the request on, and bind a sign-in it makes to the account's present password.

        Pages, the API and the cloud API sign in at different places; all of
        them put the account's number into the session.
        """
        before = request.session.get('userID')
        response = self.get_response(request)
        try:
            session = request.session
            account = session.get('userID')
            if (account is not None and 'ms_managed' not in session
                    and (account != before or ACCOUNT_STAMP not in session)):
                remember_account(session, Administrator.objects.get(pk=account))
        except Exception as error:
            logging.writeToFile('Panel sign-in was not bound to its account: %s' % error)
        return response

    def __call__(self, request):

        ######

        # No page has such an address. The checks below would take it for
        # another page than the one that answers it.
        if any(part in ('.', '..') for part in request.path_info.split('/')):
            return self._security_headers(HttpResponse('Bad request.', status=400))

        from plogical.processUtilities import ProcessUtilities
        FinalURL = request.build_absolute_uri().split('?')[0]

        from urllib.parse import urlparse
        pathActual = urlparse(FinalURL).path

        # Multi-Server paths are compared as Django routes them. pathActual has its
        # dot segments resolved, so "/x/../multiserver/login/arrive" would be taken
        # for a server login address here while another view answers it.
        routedPath = request.path_info
        serverLogin = False
        if routedPath.startswith('/multiserver/login/'):
            from multiServer import browser
            serverLogin = routedPath in browser.PATHS
        if serverLogin:
            # The dedicated views validate the entire small form and never log its body.
            # They set stricter response policies than the ordinary panel. A session
            # sent along is bound to its address below, as on every other path.
            request.ms_private_cookies = True
        elif 'ms_managed' in request.session:
            from multiServer.browser import guard
            request.ms_private_cookies = True
            refusal = guard(request)
            if refusal is not None:
                return refusal

        # Debug logging removed for performance

        # Define webhook pattern for secure matching
        import re
        webhook_pattern = re.compile(r'^/websites/[^/]+/(webhook|gitNotify)/?$')
        
        # Roundcube owns mailbox authentication and CSRF; its gateway enforces
        # server entitlement before forwarding to the private FPM socket.
        roundcubeRequest = pathActual.startswith('/roundcube/')
        publicWebmailRequest = pathActual in self.WEBMAIL_PUBLIC_PATHS
        standaloneWebmailRequest = (
            pathActual.startswith('/webmail/')
            and self._has_standalone_webmail_session(request)
        )
        # A mailbox sign-in that has ended: its password was changed, the
        # mailbox is gone, or it ran out.  It opens nothing, and its browser is
        # sent to the webmail sign-in page.
        endedMailboxSignIn = (
            pathActual.startswith('/webmail/') and not publicWebmailRequest
            and not standaloneWebmailRequest
            and bool(request.session.get('webmail_standalone'))
        )
        if (endedMailboxSignIn and 'userID' in request.session
                and not pathActual.startswith('/webmail/api/')):
            # The browser is signed in to the panel too, and opens a page.  The
            # ended sign-in is taken out of the session, so that what goes on
            # is the panel login alone: it reads the mailboxes its user manages
            # and nothing else.  A webmail call (/webmail/api/) is refused
            # below instead, panel login or not, and nothing is written for
            # it: a call that only looked ended (it arrived while this
            # browser's own password change was being stored, or without the
            # key cookie) must not cost the browser its mailbox sign-in.
            from webmail import mailbox_secret
            mailbox_secret.end_sign_in(request)
            endedMailboxSignIn = False

        # Requests that need no panel sign-in, or bring what they sign in with.
        needsNoSignIn = bool(
            serverLogin or pathActual == "/backup/localInitiate" or pathActual == '/' or pathActual == '/verifyLogin'
            or pathActual == '/logout' or pathActual.startswith('/api') or publicWebmailRequest or roundcubeRequest
            or webhook_pattern.match(pathActual) or pathActual.startswith('/cloudAPI'))

        if needsNoSignIn and not roundcubeRequest:  # Roundcube's gateway has its own limit.
            large = pathActual.startswith(('/api', '/cloudAPI')) or webhook_pattern.match(pathActual)
            if self._body_length(request) > (self.LARGE_BODY if large else self.SMALL_BODY):
                message = 'The request is too large.'
                return self._security_headers(HttpResponse(json.dumps({
                    'error_message': message, 'errorMessage': message,
                }), content_type='application/json', status=413))

        if needsNoSignIn or standaloneWebmailRequest:
            pass
        else:
            # Session check logging removed
            try:
                val = request.session['userID']
                signedIn = not endedMailboxSignIn
            except:
                signedIn = False
            if not signedIn:
                if self._body_length(request):
                    final_dic = {
                        'error_message': "This request need session.",
                        "errorMessage": "This request need session."}
                    final_json = json.dumps(final_dic)
                    return HttpResponse(final_json)
                else:
                    from django.shortcuts import redirect
                    if endedMailboxSignIn:
                        # A mailbox sign-in that ended (or one from before the
                        # password was kept encrypted) signs in to webmail again.
                        return redirect('/webmail/login')
                    from loginSystem.views import loadLoginPage
                    return redirect(loadLoginPage)

        # if os.path.exists(ProcessUtilities.debugPath):
        #     logging.writeToFile(f'Final actual URL without QS {FinalURL}')

        # Request method logging removed

        ##########################

        try:
            uID = request.session['userID']
            try:
                admin = Administrator.objects.get(pk=uID)
            except Administrator.DoesNotExist:
                admin = None
            endedLogin = login_ended(request.session, admin)
            if endedLogin is not None:
                try:
                    request.session.flush()
                except Exception as error:
                    logging.writeToFile('Panel session was not removed: %s' % error)
                if not needsNoSignIn:
                    return self._sign_in_again(request, endedLogin)
            ipAddr = secMiddleware.get_client_ip(request)

            if (endedLogin is None and admin.securityLevel != secMiddleware.LOW
                    and not session_ip_matches(request.session.get('ipAddr'), ipAddr)):
                request.session.flush()
                logging.writeToFile('Panel session IP binding changed.')
                # A stale cookie must not consume a valid login attempt, nor
                # leave a browser navigation displaying a raw JSON error.
                # A server login view then answers for itself, without the session.
                if pathActual not in ('/', '/verifyLogin', '/logout') and not serverLogin:
                    return self._sign_in_again(request, (
                        'Your IP address changed. Please sign in again. '
                        'For a mobile or changing connection, ask your administrator '
                        'to select LOW Security Level in Users > Modify User.'
                    ))
        except:
            pass

        if serverLogin:
            return self._answer(request)


        from CyberCP.csfAdapter import validate_request, adapt_response
        csfRequest, csfResponse = validate_request(request)
        if csfResponse is not None:
            return self._security_headers(csfResponse)

        if not roundcubeRequest and not csfRequest and bool(request.body):
            try:

                # Body scanning logging removed

                # Skip validation entirely for webhook endpoints
                # Webhook URLs are: /websites/<domain>/webhook or /websites/<domain>/gitNotify
                # Use the same webhook pattern defined above
                if webhook_pattern.match(pathActual):
                    response = self._answer(request)
                    return response

                try:
                    data = json.loads(request.body)
                except:
                    data = request.POST

                # Skip the input character validation for the webmail app.
                # All webmail input (message bodies, subjects, recipient names,
                # search queries, sieve rules, contacts) is free-form text that is
                # handled exclusively through Python IMAP/SMTP/Sieve libraries and
                # never reaches a shell, so the command-injection character checks
                # only produce false positives (e.g. an email reply containing ;,
                # |, $ or backticks). See issue #1813. Note: this only skips input
                # validation -- the request still falls through to the response
                # path below where the security headers (nosniff, X-Frame-Options,
                # CSP, Referrer-Policy) are applied.
                webmailRequest = pathActual.startswith('/webmail/')

                # The Multi-Server forms that take a password, a pairing code or a
                # confirmation number.
                def refused(name):
                    # The request itself may hold passwords: only the field is named.
                    return 'Refused the field %r of a request to %s.' % (str(name)[:60], pathActual)

                node_control = routedPath in (
                    '/multiserver/nodes/control', '/multiserver/nodes/add',
                    '/multiserver/controllers/control', '/multiserver/role',
                )
                isAPIEndpoint = pathActual.startswith(API_PATHS) or pathActual in API_PAGES
                for key, value in ({} if webmailRequest else data).items():
                    if node_control and key == 'password':
                        continue  # Opaque credential consumed only by the password verifier.
                    if key == 'controller_ip' and routedPath == '/multiserver/controllers/control':
                        # An IPv6 address has colons. One whole address goes on unscanned
                        # (the view reads it again by its own rule); anything else in this
                        # field is scanned like every other value.
                        try:
                            if isinstance(value, str) and '%' not in value:
                                ipaddress.ip_address(value.strip())
                                continue
                        except ValueError:
                            pass
                    valueAlreadyChecked = 0

                    # Key/value scanning logging removed

                    # Only these firewall source fields accept IPv6 punctuation.
                    # Parse the complete value before bypassing the generic scanner;
                    # other fields and endpoints keep their existing restrictions.
                    if key == 'ruleIP' and pathActual in (
                        '/firewall/addRule', '/firewall/deleteRule',
                    ):
                        try:
                            if not isinstance(value, str) or '%' in value:
                                raise ValueError('Invalid source address')
                            ipaddress.ip_network(value, strict=False)
                        except ValueError:
                            message = 'Enter a valid IPv4 or IPv6 source address or CIDR.'
                            return self._security_headers(HttpResponse(json.dumps({
                                'error_message': message, 'errorMessage': message,
                            }), content_type='application/json'))
                        continue

                    # Skip validation for ports key to allow port ranges with colons
                    # but only for CSF modifyPorts endpoint
                    if key == 'ports' and pathActual == '/firewall/modifyPorts':
                        # Validate that ports only contain numbers, commas, and colons
                        if type(value) == str:
                            import re
                            # Allow only: digits, commas, colons, and whitespace
                            if re.match(r'^[\d,:,\s]+$', value):
                                continue
                            else:
                                logging.writeToFile(f"Invalid port format in CSF configuration: {value}")
                                final_dic = {
                                    'error_message': "Invalid port format. Only numbers, commas, and colons are allowed for port ranges.",
                                    "errorMessage": "Invalid port format. Only numbers, commas, and colons are allowed for port ranges."}
                                final_json = json.dumps(final_dic)
                                return HttpResponse(final_json)
                        continue
                    elif key == 'ports':
                        # For other endpoints, ports key continues to skip validation
                        continue

                    # Database passwords are opaque credentials.  The database
                    # layer binds these values as SQL parameters, so rejecting
                    # characters such as $, &, quotes, or semicolons only makes
                    # strong generated passwords unusable.  Keep the exemption
                    # limited to the password field on the two endpoints that
                    # create or update a database account.
                    if key == 'dbPassword' and pathActual in (
                        '/dataBases/submitDBCreation',
                        '/dataBases/changePassword',
                    ):
                        continue
                    
                    # Allow protocol parameter for CSF modifyPorts endpoint
                    if key == 'protocol' and pathActual == '/firewall/modifyPorts':
                        # Validate protocol values
                        if value in ['TCP_IN', 'TCP_OUT', 'UDP_IN', 'UDP_OUT']:
                            continue
                        else:
                            logging.writeToFile(f"Invalid protocol in CSF configuration: {value}")
                            final_dic = {
                                'error_message': "Invalid protocol. Only TCP_IN, TCP_OUT, UDP_IN, UDP_OUT are allowed.",
                                "errorMessage": "Invalid protocol. Only TCP_IN, TCP_OUT, UDP_IN, UDP_OUT are allowed."}
                            final_json = json.dumps(final_dic)
                            return HttpResponse(final_json)

                    # Lists and objects are checked all the way down. Only the
                    # settings of a container are free text, and its page quotes them.
                    if (type(value) in (list, dict)
                            and not (key == 'envList' and pathActual.startswith('/docker/'))
                            and any(sign in text for text in texts_inside(
                                [item for item in value if not isinstance(item, str)] if type(value) == list else value)
                                for sign in (REFUSED_API_SIGNS if isAPIEndpoint else REFUSED_SIGNS))):
                        logging.writeToFile(refused(key))
                        message = 'Data supplied is not accepted: a list or an object contains characters that are not allowed.'
                        return self._security_headers(HttpResponse(json.dumps({
                            'error_message': message, 'errorMessage': message,
                        }), content_type='application/json'))

                    if type(value) == str or type(value) == bytes:
                        pass
                    elif type(value) == list:
                        valueAlreadyChecked = 1
                        # List type logging removed
                        for items in value:
                            if isinstance(items, str) and (items.find('- -') > -1 or items.find('\n') > -1 or items.find(';') > -1 or items.find(
                                    '&&') > -1 or items.find('|') > -1 or items.find('...') > -1 \
                                    or items.find("`") > -1 or items.find("$") > -1 or items.find(
                                "(") > -1 or items.find(")") > -1 \
                                    or items.find("'") > -1 or items.find("[") > -1 or items.find(
                                "]") > -1 or items.find("{") > -1 or items.find("}") > -1 \
                                    or items.find(":") > -1 or items.find("<") > -1 or items.find(
                                ">") > -1 or items.find("&") > -1):
                                logging.writeToFile(refused(key))
                                final_dic = {
                                    'error_message': "Data supplied is not accepted, following characters are not allowed in the input ` $ & ( ) [ ] { } ; : ‘ < >.",
                                    "errorMessage": "Data supplied is not accepted, following characters are not allowed in the input ` $ & ( ) [ ] { } ; : ‘ < >."}
                                final_json = json.dumps(final_dic)
                                return HttpResponse(final_json)
                    else:
                        continue

                    if key == 'backupDestinations':
                        if re.match('^[a-z|0-9]+:[a-z|0-9|\.]+\/?[A-Z|a-z|0-9|\.]*$',
                                    value) == None and value != 'local':
                            logging.writeToFile(refused(key))
                            final_dic = {'error_message': "Data supplied is not accepted.",
                                         "errorMessage": "Data supplied is not accepted."}
                            final_json = json.dumps(final_dic)
                            return HttpResponse(final_json)

                    # Allow JSON structure characters for API endpoints but keep security checks for dangerous characters
                    if isAPIEndpoint:
                        # Skip validation for fields that contain legitimate code/scripts
                        if key == 'content' or key == 'fileContent' or key == 'configData' or key == 'rewriteRules' or key == 'modSecRules' or key == 'contentNow' or key == 'emailMessage':
                            continue

                        # Passwords are opaque credentials and may legitimately
                        # contain shell metacharacters.  Only exempt the password
                        # value on the exact login endpoint; usernames and every
                        # other login field keep the normal validation below.
                        if pathActual == '/verifyLogin' and key == 'password':
                            continue

                        # For API endpoints, still check for the most dangerous command injection characters
                        if isinstance(value, (str, bytes)) and (value.find('- -') > -1 or value.find('\n') > -1 or value.find(';') > -1 or
                            value.find('&&') > -1 or value.find('||') > -1 or value.find('|') > -1 or
                            value.find('...') > -1 or value.find("`") > -1 or value.find("$") > -1 or
                            value.find('../') > -1 or value.find('../../') > -1):
                            logging.writeToFile(refused(key))
                            final_dic = {
                                'error_message': "API request contains potentially dangerous characters: `;`, `&&`, `||`, `|`, `` ` ``, `$`, `../` are not allowed.",
                                "errorMessage": "API request contains potentially dangerous characters."
                            }
                            final_json = json.dumps(final_dic)
                            return HttpResponse(final_json)
                        continue
                    if key == 'MainDashboardCSS' or key == 'ownerPassword' or key == 'scriptUrl' or key == 'CLAMAV_VIRUS' or key == "Rspamdserver" or key == 'smtpd_milters' \
                            or key == 'non_smtpd_milters' or key == 'key' or key == 'cert' or key == 'recordContentAAAA' or key == 'backupDestinations'\
                            or key == 'ports' \
                            or key == 'imageByPass' or key == 'passwordByPass' or key == 'PasswordByPass' or key == 'cronCommand' \
                            or key == 'emailMessage' or key == 'configData' or key == 'rewriteRules' \
                            or key == 'modSecRules' or key == 'recordContentTXT' or key == 'SecAuditLogRelevantStatus' \
                            or key == 'fileContent' or key == 'commands' or key == 'gitHost' or key == 'ipv6' or key == 'contentNow' \
                            or key == 'time_of_day' or key == 'notification_emails' or key == 'domains' or key == 'content' \
                            or (key == 'password' and pathActual == '/websites/saveSSHAccessChanges'):
                        continue

                    # Skip validation for API endpoints that need JSON structure characters
                    if not isAPIEndpoint and valueAlreadyChecked == 0:
                        # Only check string values, skip lists and other types
                        if (type(value) == str or type(value) == bytes) and (value.find('- -') > -1 or value.find('\n') > -1 or value.find(';') > -1 or value.find(
                                '&&') > -1 or value.find('|') > -1 or value.find('...') > -1 \
                                or value.find("`") > -1 or value.find("$") > -1 or value.find("(") > -1 or value.find(
                            ")") > -1 \
                                or value.find("'") > -1 or value.find("[") > -1 or value.find("]") > -1 or value.find(
                            "{") > -1 or value.find("}") > -1 \
                                or value.find(":") > -1 or value.find("<") > -1 or value.find(">") > -1 or value.find(
                            "&") > -1):
                            logging.writeToFile(refused(key))
                            final_dic = {
                                'error_message': "Data supplied is not accepted, following characters are not allowed in the input ` $ & ( ) [ ] { } ; : ‘ < >.",
                                "errorMessage": "Data supplied is not accepted, following characters are not allowed in the input ` $ & ( ) [ ] { } ; : ‘ < >."}
                            final_json = json.dumps(final_dic)
                            return HttpResponse(final_json)
                    # Skip key validation for API endpoints that need JSON structure characters
                    if not isAPIEndpoint and (key.find(';') > -1 or key.find('&&') > -1 or key.find('|') > -1 or key.find('...') > -1 \
                            or key.find("`") > -1 or key.find("$") > -1 or key.find("(") > -1 or key.find(")") > -1 \
                            or key.find("'") > -1 or key.find("[") > -1 or key.find("]") > -1 or key.find(
                        "{") > -1 or key.find("}") > -1 \
                            or key.find(":") > -1 or key.find("<") > -1 or key.find(">") > -1 or key.find("&") > -1):
                        logging.writeToFile(refused(key))
                        final_dic = {'error_message': "Data supplied is not accepted.",
                                     "errorMessage": "Data supplied is not accepted following characters are not allowed in the input ` $ & ( ) [ ] { } ; : ‘ < >."}
                        final_json = json.dumps(final_dic)
                        return HttpResponse(final_json)

            except BaseException as msg:
                final_dic = {'error_message': f"Error: {str(msg)}",
                             "errorMessage":  f"Error: {str(msg)}"}
                final_json = json.dumps(final_dic)
                return HttpResponse(final_json)
        else:
            # No body logging removed
            pass
        # else:
        #     try:
        #         if request.path.find('cloudAPI/') > -1 or request.path.find('api/') > -1:
        #             pass
        #         else:
        #             uID = request.session['userID']
        #     except:
        #         return render(request, 'loginSystem/login.html', {})

        response = self._answer(request)
        if csfRequest:
            response = adapt_response(request, response)
        return self._security_headers(response)

    @staticmethod
    def _security_headers(response):
        response['X-XSS-Protection'] = "1; mode=block"
        response['X-Frame-Options'] = "sameorigin"
        if not response.has_header('Content-Security-Policy'):
            response['Content-Security-Policy'] = CONTENT_SECURITY_POLICY
        response['X-Content-Type-Options'] = "nosniff"
        response['Referrer-Policy'] = "same-origin"

        return response

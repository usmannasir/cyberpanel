import json
import os
import base64
import hashlib

from django.http import HttpResponse
from django.shortcuts import render, redirect

from .models import Contact, ContactGroup, ContactGroupMembership, WebmailSettings, SieveRule
from .services.imap_client import IMAPClient, IMAPOperationError
from .services.smtp_client import SMTPClient
from .services.email_composer import EmailComposer
from .services.email_parser import EmailParser
from .services.sieve_client import SieveClient
from .services import image_proxy
from . import mailbox_secret, password_change
from plogical.securityUtils import record_rate_limit_failure

import plogical.CyberCPLogFileWriter as logging

WEBMAIL_CONF = '/etc/cyberpanel/webmail.conf'
WEBMAIL_LOGIN_FAILURE_LIMIT = 10
WEBMAIL_LOGIN_FAILURE_WINDOW = 300
# What the panel's session check answers a call without a session.
NEED_SESSION = 'This request need session.'


class NotThisSessionsMailbox(Exception):
    """A page named a mailbox this session cannot act for: the page was left
    open from another sign-in of this browser, or the mailbox is gone.  The
    call is answered as one without a session (the page then asks for the
    sign-in), never for another mailbox in the named one's place."""

    def __init__(self):
        super().__init__(NEED_SESSION)


class WebmailManager:

    def __init__(self, request):
        self.request = request

    # ── Helpers ────────────────────────────────────────────────

    @staticmethod
    def _json_response(data):
        return HttpResponse(json.dumps(data), content_type='application/json')

    @staticmethod
    def _error(msg):
        return HttpResponse(json.dumps({'status': 0, 'error_message': str(msg)}),
                            content_type='application/json')

    @staticmethod
    def _success(extra=None):
        data = {'status': 1}
        if extra:
            data.update(extra)
        return HttpResponse(json.dumps(data), content_type='application/json')

    def _get_post_data(self):
        try:
            return json.loads(self.request.body)
        except Exception:
            return self.request.POST.dict()

    def _login_failure_cache_key(self, email_addr):
        # REMOTE_ADDR cannot be supplied by the browser.  Proxy forwarding
        # headers are intentionally excluded so direct clients cannot rotate a
        # spoofed header to bypass the throttle.
        remoteAddress = self.request.META.get('REMOTE_ADDR', '')
        keyMaterial = '%s\0%s' % (remoteAddress, email_addr.lower())
        return 'cp_webmail_login_%s' % hashlib.sha256(
            keyMaterial.encode('utf-8')
        ).hexdigest()

    def _may_use(self, named):
        """Whether this session acts for the mailbox a page names: its own
        mailbox for a mailbox sign-in (that mailbox and no other, also when
        the browser has a panel login too), one the panel user manages
        otherwise."""
        session = self.request.session
        if session.get('webmail_standalone'):
            return mailbox_secret.same_mailbox(named, session.get('webmail_email'))
        try:
            return named in self._get_managed_accounts()
        except Exception:
            return False

    def _get_email(self):
        """The mailbox this call is for.  The page says which one it shows
        (fromAccount); raises NotThisSessionsMailbox when that is not one this
        session acts for.  A call without a name is for the session's mailbox,
        and is refused the same way once a panel login does not act for it."""
        session = self.request.session
        explicit = ''
        try:
            data = json.loads(self.request.body)
            if isinstance(data, dict):
                explicit = data.get('fromAccount', '')
        except Exception:
            # Not JSON: a form (the attachment download, Send).
            try:
                explicit = self.request.POST.get('fromAccount', '')
            except Exception:
                explicit = ''
        if explicit and not self._may_use(explicit):
            raise NotThisSessionsMailbox()
        if explicit and not session.get('webmail_standalone'):
            # The account switcher of the panel's webmail.
            session['webmail_email'] = explicit
            return explicit
        if self._left_behind():
            raise NotThisSessionsMailbox()
        return session.get('webmail_email')

    def _left_behind(self):
        """Whether the session's mailbox is one its panel login does not act
        for: an earlier panel login of this browser was reading it, or it is
        no longer among the mailboxes this user manages.  It is taken out of
        the session then."""
        session = self.request.session
        address = session.get('webmail_email')
        if not address or session.get('webmail_standalone') or self._may_use(address):
            return False
        session.pop('webmail_email', None)
        return True

    def _get_master_config(self):
        """Read master user config from /etc/cyberpanel/webmail.conf"""
        try:
            with open(WEBMAIL_CONF, 'r') as f:
                config = json.load(f)
            return config.get('master_user'), config.get('master_password')
        except Exception:
            return None, None

    def _get_imap(self, email_addr=None):
        """Create IMAP client, preferring master user auth for SSO sessions."""
        addr = email_addr or self._get_email()
        if not addr:
            raise Exception('No email account selected')

        master_user, master_pass = self._get_master_config()
        if master_user and master_pass and not self.request.session.get('webmail_standalone'):
            return IMAPClient(addr, '', master_user=master_user, master_password=master_pass)

        # Fallback: standalone login with stored password
        password = mailbox_secret.password(self.request)
        return IMAPClient(addr, password)

    def _get_smtp(self):
        addr = self._get_email()
        if not addr:
            raise Exception('No email account selected')

        # If using master user (SSO), we can't auth to SMTP since
        # auth_master_user_separator is not set in Dovecot.
        # Use local relay via port 25 instead (Postfix permits localhost).
        master_user, master_pass = self._get_master_config()
        is_standalone = self.request.session.get('webmail_standalone', False)

        if master_user and master_pass and not is_standalone:
            return SMTPClient(addr, '', use_local_relay=True)

        password = mailbox_secret.password(self.request)
        return SMTPClient(addr, password)

    def _get_sieve(self, email_addr=None):
        addr = email_addr or self._get_email()
        if not addr:
            raise Exception('No email account selected')

        master_user, master_pass = self._get_master_config()
        if master_user and master_pass and not self.request.session.get('webmail_standalone'):
            return SieveClient(addr, '', master_user=master_user, master_password=master_pass)

        password = mailbox_secret.password(self.request)
        return SieveClient(addr, password)

    def _get_managed_accounts(self):
        """Get email accounts the current CyberPanel user can access."""
        try:
            from plogical.acl import ACLManager
            from loginSystem.models import Administrator
            from mailServer.models import Domains, EUsers

            userID = self.request.session['userID']
            currentACL = ACLManager.loadedACL(userID)

            websites = ACLManager.findAllSites(currentACL, userID)
            websites = websites + ACLManager.findChildDomains(websites)

            accounts = []
            for site in websites:
                try:
                    domain = Domains.objects.get(domain=site)
                    for eu in EUsers.objects.filter(emailOwner=domain):
                        accounts.append(eu.email)
                except Exception:
                    continue
            return accounts
        except Exception:
            return []

    # ── Page Renders ──────────────────────────────────────────

    def loadWebmail(self):
        from plogical.httpProc import httpProc
        # The page is for the session's mailbox, whatever the request holds.
        self._left_behind()
        email = self.request.session.get('webmail_email')
        accounts = self._get_managed_accounts()

        if self.request.session.get('webmail_standalone'):
            if (not email or not mailbox_secret.password(self.request)
                    or not mailbox_secret.still_current(self.request)):
                return redirect('/webmail/login')
            return render(self.request, 'webmail/index.html', {
                'email': email,
                'accounts': json.dumps([email]),
                'show_picker': False,
                'standalone_webmail': True,
                'webmail_base_template': 'webmail/base.html',
            })

        if not email and accounts:
            if len(accounts) == 1:
                self.request.session['webmail_email'] = accounts[0]
                email = accounts[0]
            else:
                # Multiple accounts - render picker
                proc = httpProc(self.request, 'webmail/index.html',
                                {'accounts': json.dumps(accounts), 'show_picker': True},
                                'listEmails')
                return proc.render()

        proc = httpProc(self.request, 'webmail/index.html',
                        {'email': email or '',
                         'accounts': json.dumps(accounts),
                         'show_picker': False},
                        'listEmails')
        return proc.render()

    def loadLogin(self):
        return render(self.request, 'webmail/login.html')

    # ── Auth APIs ─────────────────────────────────────────────

    def apiLogin(self):
        from django.core.cache import cache

        data = self._get_post_data()
        email_addr = data.get('email', '').strip()
        password = data.get('password', '')

        if not email_addr or not password:
            return self._error('Email and password are required.')

        failureCacheKey = self._login_failure_cache_key(email_addr)
        if cache.get(failureCacheKey, 0) >= WEBMAIL_LOGIN_FAILURE_LIMIT:
            return self._error('Too many login attempts. Try again in a few minutes.')

        try:
            client = IMAPClient(email_addr, password)
            client.close()
        except Exception as e:
            record_rate_limit_failure(
                cache, failureCacheKey, WEBMAIL_LOGIN_FAILURE_WINDOW
            )
            logging.CyberCPLogFileWriter.writeToFile(
                'Standalone webmail authentication failed for account %s (%s)' % (
                    failureCacheKey[-12:],
                    type(e).__name__,
                )
            )
            return self._error('Login failed. Check the email address and password.')

        cache.delete(failureCacheKey)
        # The mailbox as the panel stores it, whatever capitals were typed.
        email_addr = mailbox_secret.mailbox_address(email_addr)
        self.request.session.cycle_key()
        self.request.session['webmail_email'] = email_addr
        self.request.session['webmail_standalone'] = True
        response = mailbox_secret.store(self.request, self._success(), password)
        mailbox_secret.remember_stored(
            self.request, mailbox_secret.stored_password(email_addr))
        self.request.session.set_expiry(mailbox_secret.LIFETIME)
        self.request.session.save()
        return response

    def apiChangePassword(self):
        """The signed-in mailbox user sets a new password for their own mailbox."""
        data = self._get_post_data()
        try:
            outcome = password_change.attempt(self.request, data, IMAPClient)
        except Exception as error:
            # Never str(error): nothing typed into the form may reach an answer or a log.
            logging.CyberCPLogFileWriter.writeToFile(
                'Webmail password change did not complete (%s)' % type(error).__name__)
            outcome = 'failed'
        answer = {
            'status': 1 if outcome == password_change.CHANGED else 0,
            'code': outcome,
            'error_message': password_change.MESSAGES[outcome],
        }
        if outcome != password_change.CHANGED:
            return self._json_response(answer)
        answer['error_message'] = 'None'
        answer['message'] = password_change.MESSAGES[outcome]
        # This browser stays signed in: its session now opens the mailbox with the
        # new password, under a new key.  Every other session of this mailbox has
        # ended (mailbox_secret.still_current).
        try:
            response = mailbox_secret.store(
                self.request, self._json_response(answer), data['newPassword'])
            self.request.session.set_expiry(mailbox_secret.LIFETIME)
            self.request.session.save()
        except Exception as error:
            # The mailbox has its new password; only this browser's session could
            # not be carried over (signed out in another tab meanwhile).  Say so,
            # rather than let the failed session write turn into "not changed".
            logging.CyberCPLogFileWriter.writeToFile(
                'Webmail password change: changed, session not carried over (%s)'
                % type(error).__name__)
            self.request.session.modified = False
            answer['code'] = password_change.CHANGED_SIGN_IN
            answer['message'] = password_change.MESSAGES[password_change.CHANGED_SIGN_IN]
            return self._json_response(answer)
        return response

    def apiLogout(self):
        for key in ['webmail_email', 'webmail_standalone']:
            self.request.session.pop(key, None)
        response = mailbox_secret.forget(self.request, self._success())
        self.request.session.cycle_key()
        self.request.session.save()
        return response

    def apiSSO(self):
        """Auto-login for CyberPanel users."""
        if self.request.session.get('webmail_standalone'):
            current = self._get_email()
            if (not current or not mailbox_secret.password(self.request)
                    or not mailbox_secret.still_current(self.request)):
                return self._error('Mailbox session expired.')
            return self._success({'email': current, 'accounts': [current]})

        accounts = self._get_managed_accounts()
        if not accounts:
            self.request.session.pop('webmail_email', None)
            return self._error('No email accounts found for your user.')
        # Preserve previously selected account if still valid
        current = self.request.session.get('webmail_email')
        if not current or current not in accounts:
            current = accounts[0]
        self.request.session['webmail_email'] = current
        return self._success({'email': current, 'accounts': accounts})

    def apiListAccounts(self):
        if self.request.session.get('webmail_standalone'):
            current = self._get_email()
            return self._success({'accounts': [current] if current else []})
        accounts = self._get_managed_accounts()
        return self._success({'accounts': accounts})

    def apiSwitchAccount(self):
        data = self._get_post_data()
        email = data.get('email', '')
        accounts = self._get_managed_accounts()
        if email not in accounts or self.request.session.get('webmail_standalone'):
            return self._error('You do not have access to this account.')
        self.request.session['webmail_email'] = email
        return self._success({'email': email})

    # ── Folder APIs ───────────────────────────────────────────

    def apiListFolders(self):
        try:
            with self._get_imap() as imap:
                folders = imap.list_folders()
            return self._success({'folders': folders})
        except Exception as e:
            return self._error(str(e))

    def apiCreateFolder(self):
        data = self._get_post_data()
        name = data.get('name', '')
        if not name:
            return self._error('Folder name is required.')
        try:
            with self._get_imap() as imap:
                if imap.create_folder(name):
                    return self._success()
                return self._error('Failed to create folder.')
        except Exception as e:
            return self._error(str(e))

    def apiRenameFolder(self):
        data = self._get_post_data()
        old_name = data.get('oldName', '')
        new_name = data.get('newName', '')
        if not old_name or not new_name:
            return self._error('Both old and new folder names are required.')
        try:
            with self._get_imap() as imap:
                if imap.rename_folder(old_name, new_name):
                    return self._success()
                return self._error('Failed to rename folder.')
        except Exception as e:
            return self._error(str(e))

    def apiDeleteFolder(self):
        data = self._get_post_data()
        name = data.get('name', '')
        if not name:
            return self._error('Folder name is required.')
        # CyberPanel/Dovecot folder names (INBOX. prefix, separator '.')
        protected = ['INBOX', 'INBOX.Sent', 'INBOX.Drafts', 'INBOX.Deleted Items',
                      'INBOX.Junk E-mail', 'INBOX.Archive']
        if name in protected:
            return self._error('Cannot delete system folder.')
        try:
            with self._get_imap() as imap:
                if imap.delete_folder(name):
                    return self._success()
                return self._error('Failed to delete folder.')
        except Exception as e:
            return self._error(str(e))

    # ── Message APIs ──────────────────────────────────────────

    def apiListMessages(self):
        data = self._get_post_data()
        folder = data.get('folder', 'INBOX')
        page = int(data.get('page', 1))
        per_page = int(data.get('perPage', 25))
        try:
            with self._get_imap() as imap:
                result = imap.list_messages(folder, page, per_page)
            return self._success(result)
        except Exception as e:
            return self._error(str(e))

    def apiSearchMessages(self):
        data = self._get_post_data()
        folder = data.get('folder', 'INBOX')
        query = data.get('query', '')
        try:
            with self._get_imap() as imap:
                uids = imap.search_messages(folder, query)
                uids = [u.decode() if isinstance(u, bytes) else str(u) for u in uids]
            return self._success({'uids': uids})
        except Exception as e:
            return self._error(str(e))

    def apiGetMessage(self):
        data = self._get_post_data()
        folder = data.get('folder', 'INBOX')
        uid = data.get('uid', '')
        if not uid:
            return self._error('Message UID is required.')
        try:
            with self._get_imap() as imap:
                msg = imap.get_message(folder, uid)
                if msg is None:
                    return self._error('Message not found.')
                imap.mark_read(folder, [uid])
            return self._success({'message': msg})
        except Exception as e:
            return self._error(str(e))

    def apiGetAttachment(self):
        data = self._get_post_data()
        folder = data.get('folder', 'INBOX')
        uid = data.get('uid', '')
        part_id = data.get('partId', '')
        try:
            with self._get_imap() as imap:
                result = imap.get_attachment(folder, uid, part_id)
                if result is None:
                    return self._error('Attachment not found.')
                filename, content_type, payload = result
            response = HttpResponse(payload, content_type=content_type)
            # Sanitize filename to prevent header injection and path traversal
            import os as _os
            safe_filename = _os.path.basename(filename)
            safe_filename = safe_filename.replace('"', '_').replace('\r', '').replace('\n', '').replace('\x00', '')
            if not safe_filename:
                safe_filename = 'attachment'
            response['Content-Disposition'] = 'attachment; filename="%s"' % safe_filename
            # The bytes come from the sender and are served from the panel's
            # address: never let a browser run them as a page.
            response['Content-Security-Policy'] = image_proxy.RESPONSE_POLICY
            return response
        except Exception as e:
            return self._error(str(e))

    # ── Action APIs ───────────────────────────────────────────

    def apiSendMessage(self):
        try:
            # For multipart forms, check fromAccount in POST data
            if self.request.content_type and 'multipart' in self.request.content_type:
                from_account = self.request.POST.get('fromAccount', '')
                if from_account:
                    if not self._may_use(from_account):
                        # Not sent from another mailbox in its place.
                        raise NotThisSessionsMailbox()
                    if not self.request.session.get('webmail_standalone'):
                        self.request.session['webmail_email'] = from_account

            email_addr = self._get_email()
            if not email_addr:
                return self._error('Not logged in.')

            # Handle multipart form data for attachments
            if self.request.content_type and 'multipart' in self.request.content_type:
                to = self.request.POST.get('to', '')
                cc = self.request.POST.get('cc', '')
                bcc = self.request.POST.get('bcc', '')
                subject = self.request.POST.get('subject', '')
                body_html = self.request.POST.get('body', '')
                in_reply_to = self.request.POST.get('inReplyTo', '')
                references = self.request.POST.get('references', '')

                attachments = []
                for key in self.request.FILES:
                    f = self.request.FILES[key]
                    attachments.append((f.name, f.content_type, f.read()))
            else:
                data = self._get_post_data()
                to = data.get('to', '')
                cc = data.get('cc', '')
                bcc = data.get('bcc', '')
                subject = data.get('subject', '')
                body_html = data.get('body', '')
                in_reply_to = data.get('inReplyTo', '')
                references = data.get('references', '')
                attachments = None

            if not to:
                return self._error('At least one recipient is required.')

            settings = WebmailSettings.objects.filter(email_account=email_addr).first()
            mime_msg = EmailComposer.compose(
                from_addr=email_addr,
                display_name=settings.display_name if settings else '',
                to_addrs=to,
                subject=subject,
                body_html=body_html,
                cc_addrs=cc,
                bcc_addrs=bcc,
                attachments=attachments,
                in_reply_to=in_reply_to,
                references=references,
            )

            smtp = self._get_smtp()
            result = smtp.send_message(mime_msg)

            if not result['success']:
                return self._error(result.get('error', 'Failed to send.'))

            # Save to Sent folder
            try:
                with self._get_imap() as imap:
                    raw = mime_msg.as_bytes()
                    smtp.save_to_sent(imap, raw)
            except Exception:
                pass

            # Auto-collect contacts
            try:
                if settings is None or settings.auto_collect_contacts:
                    self._auto_collect(email_addr, to, cc)
            except Exception:
                pass

            return self._success({'messageId': result['message_id'], 'sentFrom': email_addr})
        except Exception as e:
            return self._error(str(e))

    def _auto_collect(self, owner, to_addrs, cc_addrs=''):
        """Auto-save recipients as contacts."""
        import re
        all_addrs = '%s,%s' % (to_addrs, cc_addrs) if cc_addrs else to_addrs
        emails = re.findall(r'[\w.+-]+@[\w-]+\.[\w.-]+', all_addrs)
        for addr in emails:
            if addr == owner:
                continue
            Contact.objects.get_or_create(
                owner_email=owner,
                email_address=addr,
                defaults={'is_auto_collected': True, 'display_name': addr.split('@')[0]},
            )

    def apiSaveDraft(self):
        try:
            email_addr = self._get_email()
            if not email_addr:
                return self._error('Not logged in.')
            data = self._get_post_data()
            to = data.get('to', '')
            subject = data.get('subject', '')
            body_html = data.get('body', '')

            mime_msg = EmailComposer.compose(
                from_addr=email_addr,
                to_addrs=to,
                subject=subject,
                body_html=body_html,
            )

            with self._get_imap() as imap:
                # CyberPanel's Dovecot uses INBOX.Drafts
                draft_folders = ['INBOX.Drafts', 'Drafts', 'Draft']
                saved = False
                for folder in draft_folders:
                    try:
                        if imap.append_message(folder, mime_msg.as_bytes(), '\\Draft \\Seen'):
                            saved = True
                            break
                    except Exception:
                        continue
                if not saved:
                    imap.create_folder('INBOX.Drafts')
                    imap.append_message('INBOX.Drafts', mime_msg.as_bytes(), '\\Draft \\Seen')

            return self._success()
        except Exception as e:
            return self._error(str(e))

    def apiDeleteMessages(self):
        data = self._get_post_data()
        folder = data.get('folder')
        uids = data.get('uids', [])
        if not uids:
            return self._error('No messages selected.')
        try:
            with self._get_imap() as imap:
                if imap.delete_messages(folder, uids) is not True:
                    return self._error('The mail server did not confirm message deletion. Refresh before retrying.')
            return self._success()
        except IMAPOperationError as error:
            logging.CyberCPLogFileWriter.writeToFile('Webmail deletion failed: %s' % error)
            return self._error(str(error))
        except Exception as error:
            logging.CyberCPLogFileWriter.writeToFile('Webmail deletion failed: %s' % error)
            return self._error('Unable to delete messages. Refresh the source folder and Trash before retrying.')

    def apiMoveMessages(self):
        data = self._get_post_data()
        folder = data.get('folder')
        uids = data.get('uids', [])
        target = data.get('targetFolder', '')
        if not uids or not target:
            return self._error('Messages and target folder are required.')
        try:
            with self._get_imap() as imap:
                if imap.move_messages(folder, uids, target) is not True:
                    return self._error('The mail server did not confirm the message move. Refresh before retrying.')
            return self._success()
        except IMAPOperationError as error:
            logging.CyberCPLogFileWriter.writeToFile('Webmail move failed: %s' % error)
            return self._error(str(error))
        except Exception as error:
            logging.CyberCPLogFileWriter.writeToFile('Webmail move failed: %s' % error)
            return self._error('Unable to move messages. Refresh the source and destination folders before retrying.')

    def apiMarkRead(self):
        data = self._get_post_data()
        folder = data.get('folder', 'INBOX')
        uids = data.get('uids', [])
        try:
            with self._get_imap() as imap:
                imap.mark_read(folder, uids)
            return self._success()
        except Exception as e:
            return self._error(str(e))

    def apiMarkUnread(self):
        data = self._get_post_data()
        folder = data.get('folder', 'INBOX')
        uids = data.get('uids', [])
        try:
            with self._get_imap() as imap:
                imap.mark_unread(folder, uids)
            return self._success()
        except Exception as e:
            return self._error(str(e))

    def apiMarkFlagged(self):
        data = self._get_post_data()
        folder = data.get('folder', 'INBOX')
        uids = data.get('uids', [])
        try:
            with self._get_imap() as imap:
                imap.mark_flagged(folder, uids)
            return self._success()
        except Exception as e:
            return self._error(str(e))

    # ── Contact APIs ──────────────────────────────────────────

    def apiListContacts(self):
        email = self._get_email()
        try:
            contacts = list(Contact.objects.filter(owner_email=email).values(
                'id', 'display_name', 'email_address', 'phone', 'organization', 'notes', 'is_auto_collected'
            ))
            return self._success({'contacts': contacts})
        except Exception as e:
            return self._error(str(e))

    def apiCreateContact(self):
        email = self._get_email()
        data = self._get_post_data()
        try:
            contact = Contact.objects.create(
                owner_email=email,
                display_name=data.get('displayName', ''),
                email_address=data.get('emailAddress', ''),
                phone=data.get('phone', ''),
                organization=data.get('organization', ''),
                notes=data.get('notes', ''),
            )
            return self._success({'id': contact.id})
        except Exception as e:
            return self._error(str(e))

    def apiUpdateContact(self):
        email = self._get_email()
        data = self._get_post_data()
        contact_id = data.get('id')
        try:
            contact = Contact.objects.get(id=contact_id, owner_email=email)
            for field in ['display_name', 'email_address', 'phone', 'organization', 'notes']:
                camel = field.replace('_', ' ').title().replace(' ', '')
                camel = camel[0].lower() + camel[1:]
                if camel in data:
                    setattr(contact, field, data[camel])
            contact.save()
            return self._success()
        except Contact.DoesNotExist:
            return self._error('Contact not found.')
        except Exception as e:
            return self._error(str(e))

    def apiDeleteContact(self):
        email = self._get_email()
        data = self._get_post_data()
        contact_id = data.get('id')
        try:
            Contact.objects.filter(id=contact_id, owner_email=email).delete()
            return self._success()
        except Exception as e:
            return self._error(str(e))

    def apiSearchContacts(self):
        email = self._get_email()
        data = self._get_post_data()
        query = data.get('query', '')
        try:
            from django.db.models import Q
            contacts = Contact.objects.filter(
                owner_email=email
            ).filter(
                Q(display_name__icontains=query) | Q(email_address__icontains=query)
            ).values('id', 'display_name', 'email_address')[:20]
            return self._success({'contacts': list(contacts)})
        except Exception as e:
            return self._error(str(e))

    def apiListContactGroups(self):
        email = self._get_email()
        try:
            groups = list(ContactGroup.objects.filter(owner_email=email).values('id', 'name'))
            return self._success({'groups': groups})
        except Exception as e:
            return self._error(str(e))

    def apiCreateContactGroup(self):
        email = self._get_email()
        data = self._get_post_data()
        name = data.get('name', '')
        if not name:
            return self._error('Group name is required.')
        try:
            group = ContactGroup.objects.create(owner_email=email, name=name)
            return self._success({'id': group.id})
        except Exception as e:
            return self._error(str(e))

    def apiDeleteContactGroup(self):
        email = self._get_email()
        data = self._get_post_data()
        group_id = data.get('id')
        try:
            ContactGroup.objects.filter(id=group_id, owner_email=email).delete()
            return self._success()
        except Exception as e:
            return self._error(str(e))

    # ── Sieve Rule APIs ───────────────────────────────────────

    def apiListRules(self):
        email = self._get_email()
        try:
            rules = list(SieveRule.objects.filter(email_account=email).values(
                'id', 'name', 'priority', 'is_active',
                'condition_field', 'condition_type', 'condition_value',
                'action_type', 'action_value',
            ))
            return self._success({'rules': rules})
        except Exception as e:
            return self._error(str(e))

    RULE_TEXT_FIELDS = ('name', 'condition_field', 'condition_type',
                        'condition_value', 'action_type', 'action_value')

    def _rule_saved(self, notice, extra=None):
        data = dict(extra or {})
        if notice:
            data['otherActiveScript'] = notice
        return self._success(data)

    def apiCreateRule(self):
        email = self._get_email()
        data = self._get_post_data()
        try:
            values = {
                'name': data.get('name', 'New Rule'),
                'condition_field': data.get('conditionField', 'from'),
                'condition_type': data.get('conditionType', 'contains'),
                'condition_value': data.get('conditionValue', ''),
                'action_type': data.get('actionType', 'move'),
                'action_value': data.get('actionValue', ''),
            }
            SieveClient.validate_rule(values)
            rule = SieveRule.objects.create(
                email_account=email,
                priority=int(data.get('priority', 0) or 0),
                is_active=bool(data.get('isActive', True)),
                **values
            )
            notice = self._sync_sieve_rules(email)
            return self._rule_saved(notice, {'id': rule.id})
        except Exception as e:
            return self._error(str(e))

    def apiUpdateRule(self):
        email = self._get_email()
        data = self._get_post_data()
        rule_id = data.get('id')
        try:
            rule = SieveRule.objects.get(id=rule_id, email_account=email)
            for field in ['name', 'priority', 'is_active', 'condition_field',
                          'condition_type', 'condition_value', 'action_type', 'action_value']:
                camel = field.replace('_', ' ').title().replace(' ', '')
                camel = camel[0].lower() + camel[1:]
                if camel in data:
                    val = data[camel]
                    if field == 'is_active':
                        val = bool(val)
                    elif field == 'priority':
                        val = int(val)
                    setattr(rule, field, val)
            SieveClient.validate_rule({field: getattr(rule, field) for field in self.RULE_TEXT_FIELDS})
            rule.save()
            notice = self._sync_sieve_rules(email)
            return self._rule_saved(notice)
        except SieveRule.DoesNotExist:
            return self._error('Rule not found.')
        except Exception as e:
            return self._error(str(e))

    def apiDeleteRule(self):
        email = self._get_email()
        data = self._get_post_data()
        rule_id = data.get('id')
        try:
            SieveRule.objects.filter(id=rule_id, email_account=email).delete()
            self._sync_sieve_rules(email)
            return self._success()
        except Exception as e:
            return self._error(str(e))

    def apiActivateRules(self):
        email = self._get_email()
        try:
            # The user asked for these rules to replace any other active script.
            self._sync_sieve_rules(email, replace_active=True)
            return self._success()
        except Exception as e:
            return self._error(str(e))

    def _sync_sieve_rules(self, email, replace_active=False):
        """Generate sieve script from DB rules and upload to Dovecot.

        ManageSieve may not be available if dovecot-sieve/pigeonhole is not
        installed or if the ManageSieve service isn't running on port 4190.
        Rules are always saved to the database; Sieve sync is best-effort.

        Only one script can be active.  A script the user made with another
        filter client stays active unless replace_active is set; its name is
        returned so the page can ask.
        """
        rules = SieveRule.objects.filter(email_account=email, is_active=True).order_by('priority')
        rule_dicts = []
        for r in rules:
            rule_dicts.append({
                'name': r.name,
                'condition_field': r.condition_field,
                'condition_type': r.condition_type,
                'condition_value': r.condition_value,
                'action_type': r.action_type,
                'action_value': r.action_value,
            })

        script = SieveClient.rules_to_sieve(rule_dicts)

        try:
            with self._get_sieve(email) as sieve:
                sieve.put_script('cyberpanel', script)
                others = [name for name, active in sieve.list_scripts()
                          if active and name != 'cyberpanel']
                if others and not replace_active:
                    return others[0]
                sieve.activate_script('cyberpanel')
        except ConnectionRefusedError:
            logging.CyberCPLogFileWriter.writeToFile(
                'Sieve sync skipped for %s: ManageSieve not running on port 4190. '
                'Install dovecot-sieve and enable ManageSieve.' % email)
        except Exception as e:
            logging.CyberCPLogFileWriter.writeToFile('Sieve sync failed for %s: %s' % (email, str(e)))
        return None

    # ── Settings APIs ─────────────────────────────────────────

    def apiGetSettings(self):
        email = self._get_email()
        try:
            settings, created = WebmailSettings.objects.get_or_create(email_account=email)
            return self._success({
                'settings': {
                    'displayName': settings.display_name,
                    'signatureHtml': EmailParser.sanitize_html(settings.signature_html),
                    'messagesPerPage': settings.messages_per_page,
                    'defaultReplyBehavior': settings.default_reply_behavior,
                    'themePreference': settings.theme_preference,
                    'autoCollectContacts': settings.auto_collect_contacts,
                }
            })
        except Exception as e:
            return self._error(str(e))

    def apiSaveSettings(self):
        email = self._get_email()
        data = self._get_post_data()
        try:
            settings, created = WebmailSettings.objects.get_or_create(email_account=email)
            if 'displayName' in data:
                settings.display_name = data['displayName']
            if 'signatureHtml' in data:
                settings.signature_html = EmailParser.sanitize_html(data['signatureHtml'])
            if 'messagesPerPage' in data:
                settings.messages_per_page = int(data['messagesPerPage'])
            if 'defaultReplyBehavior' in data:
                settings.default_reply_behavior = data['defaultReplyBehavior']
            if 'themePreference' in data:
                settings.theme_preference = data['themePreference']
            if 'autoCollectContacts' in data:
                settings.auto_collect_contacts = bool(data['autoCollectContacts'])
            settings.save()
            return self._success({
                'signatureHtml': settings.signature_html,
            })
        except Exception as e:
            return self._error(str(e))

    # ── Image Proxy ───────────────────────────────────────────

    def apiProxyImage(self):
        """Proxy external images to prevent tracking and mixed content."""
        # Any webmail session may ask; no mailbox is read for an image.
        if not self.request.session.get('webmail_email'):
            return self._error('Not logged in.')

        url_b64 = self.request.GET.get('url', '') or self.request.POST.get('url', '')
        try:
            url = base64.urlsafe_b64decode(url_b64).decode('utf-8')
        except Exception:
            return self._error('Invalid URL.')

        # The image is served from the panel's own address: only raster
        # images, only from public addresses (see image_proxy).
        try:
            data, content_type = image_proxy.fetch_image(url)
        except image_proxy.ImageProxyError:
            return self._error('Failed to fetch image.')
        except Exception as error:
            logging.CyberCPLogFileWriter.writeToFile(
                'Webmail image proxy failed: %s' % type(error).__name__)
            return self._error('Failed to fetch image.')
        response = HttpResponse(data, content_type=content_type)
        response['Content-Security-Policy'] = image_proxy.RESPONSE_POLICY
        response['Content-Disposition'] = 'inline; filename="image"'
        response['Cache-Control'] = 'private, max-age=3600'
        return response

# -*- coding: utf-8 -*-


from django.shortcuts import render, redirect
from .models import Administrator
from plogical import hashPassword
import json
from packages.models import Package
from baseTemplate.models import version
from plogical.getSystemInformation import SystemInformation
from .models import ACL
from plogical.acl import ACLManager
from django.views.decorators.csrf import ensure_csrf_cookie
from django.conf import settings
from django.http import HttpResponse
from django.utils import translation
from cyberpanel_version import BUILD, VERSION
from CyberCP.sessionSecurity import get_client_ip, session_ip_key
from loginSystem.first_administrator import (ensure_first_administrator, forget_generated_password_notice,
                                             generated_password_notice)
# Create your views here.


def verifyLogin(request):
    try:
        userID = request.session['userID']
        data = {'userID': userID, 'loginStatus': 1, 'error_message': "None"}
        json_data = json.dumps(data)
        return HttpResponse(json_data)
    except KeyError:
        username = "not logged in"
        password = ""

        try:
            if request.method == "POST":
                try:
                    data = json.loads(request.body)
                except json.JSONDecodeError:
                    data = {'userID': 0, 'loginStatus': 0, 'error_message': 'Invalid request format'}
                    json_data = json.dumps(data)
                    return HttpResponse(json_data)

                username = data.get('username', '')
                password = data.get('password', '')

                try:
                    language_selection = data.get('languageSelection', 'english')
                    if language_selection == "English":
                        user_Language = "en"
                    elif language_selection == "Chinese":
                        user_Language = "cn"
                    elif language_selection == "Bulgarian":
                        user_Language = "br"
                    elif language_selection == "Portuguese":
                        user_Language = "pt"
                    elif language_selection == "Portuguese (Brazil)":
                        user_Language = "pt-br"
                    elif language_selection == "Japanese":
                        user_Language = "ja"
                    elif language_selection == "Bosnian":
                        user_Language = "bs"
                    elif language_selection == "Greek":
                        user_Language = "gr"
                    elif language_selection == "Hungarian":
                        user_Language = "hu"
                    elif language_selection == "Russian":
                        user_Language = "ru"
                    elif language_selection == "Turkish":
                        user_Language = "tr"
                    elif language_selection == "Spanish":
                        user_Language = "es"
                    elif language_selection == "French":
                        user_Language = "fr"
                    elif language_selection == "Polish":
                        user_Language = "pl"
                    elif language_selection == "Vietnamese":
                        user_Language = "vi"
                    elif language_selection == "Italian":
                        user_Language = "it"
                    elif language_selection == "German":
                        user_Language = "de"
                    elif language_selection == "Indonesian":
                        user_Language = "id"
                    elif language_selection == "Bangla":
                        user_Language = "bn"
                    else:
                        user_Language = 'en'

                    translation.activate(user_Language)
                    response = HttpResponse()
                    response.set_cookie(settings.LANGUAGE_COOKIE_NAME, user_Language)
                except:
                    user_Language = 'en'
                    translation.activate(user_Language)
                    response = HttpResponse()
                    response.set_cookie(settings.LANGUAGE_COOKIE_NAME, user_Language)

            admin = Administrator.objects.get(userName=username)
            if admin.state == 'SUSPENDED':
                data = {'userID': 0, 'loginStatus': 0, 'error_message': 'Account currently suspended.'}
                json_data = json.dumps(data)
                return HttpResponse(json_data)

            if admin.twoFA:
                try:
                    twoinit = request.session['twofa']
                except:
                    request.session['twofa'] = 0
                    request.session.save()
                    data = {'userID': admin.pk, 'loginStatus': 2, 'error_message': "None"}
                    json_data = json.dumps(data)
                    response.write(json_data)
                    return response

            password_check_result = hashPassword.check_password(admin.password, password)

            if password_check_result:
                verified_totp = False
                if admin.twoFA:
                    if request.session.get('twofa', 1) == 0:
                        import pyotp
                        totp = pyotp.TOTP(admin.secretKey)
                        twofa_code = data.get('twofa', '')
                        if not twofa_code or not totp.verify(str(twofa_code).strip(), valid_window=1):
                            request.session['twofa'] = 0
                            request.session.save()
                            data = {'userID': 0, 'loginStatus': 0, 'error_message': "Invalid verification code."}
                            json_data = json.dumps(data)
                            response.write(json_data)
                            return response
                        # Clear the session flag after successful 2FA verification
                        del request.session['twofa']
                        verified_totp = True

                # Validate before storing authenticated state.
                ipAddr = session_ip_key(get_client_ip(request))
                if ipAddr is None:
                    raise ValueError('A valid client address is required for login.')

                # Rotate a stale or pre-authentication session identifier before
                # storing authenticated state.
                request.session.cycle_key()
                request.session['userID'] = admin.pk
                request.session['ipAddr'] = ipAddr
                request.session.pop('ms_local_login', None)
                if verified_totp:
                    from multiServer import keys
                    if keys.role() == keys.CONTROLLER and request.is_secure():
                        from multiServer.sso import remember_login
                        remember_login(request, admin)
                try:
                    # Multi-Server forms do not ask for the password again for a while after a sign-in.
                    from multiServer import keys as ms_keys
                    if ms_keys.role() != ms_keys.OFF:
                        from multiServer.stepup import remember
                        remember(request, admin, verified_totp)
                except Exception:
                    pass  # never a reason for a sign-in to fail

                request.session.set_expiry(43200)
                # Persist before the browser follows the login response with a
                # dashboard request.  This is important with multiple workers.
                request.session.save()
                if getattr(admin, 'userName', None) == 'admin':
                    # The generated password was used: the sign-in page stops
                    # saying where it is. Never a reason for a sign-in to fail.
                    forget_generated_password_notice()
                data = {'userID': admin.pk, 'loginStatus': 1, 'error_message': "None"}
                json_data = json.dumps(data)
                response.write(json_data)
                return response

            else:
                data = {'userID': 0, 'loginStatus': 0, 'error_message': "login failed."}
                json_data = json.dumps(data)
                response.write(json_data)
                return response

        except BaseException as msg:
            data = {'userID': 0, 'loginStatus': 0, 'error_message': str(msg)}
            json_data = json.dumps(data)
            return HttpResponse(json_data)

@ensure_csrf_cookie
def loadLoginPage(request):
    try:
        userID = request.session['userID']
        currentACL = ACLManager.loadedACL(userID)

        cpuRamDisk = SystemInformation.cpuRamDisk()

        if currentACL['admin'] == 1:
            admin = 1
        else:
            admin = 0

        finaData = {"admin": admin, 'ramUsage': cpuRamDisk['ramUsage'], 'cpuUsage': cpuRamDisk['cpuUsage'],
                    'diskUsage': cpuRamDisk['diskUsage']}

        from baseTemplate.views import renderBase
        return redirect(renderBase)

        #return render(request, 'baseTemplate/homePage.html', finaData)
    except KeyError:
        from firewall.models import FirewallRules

        numberOfAdministrator = Administrator.objects.count()
        noOfRules = FirewallRules.objects.count()

        if noOfRules == 0:
            newFWRule = FirewallRules(name="panel", proto="tcp", port="8090")
            newFWRule.save()

            newFWRule = FirewallRules(name="http", proto="tcp", port="80")
            newFWRule.save()

            newFWRule = FirewallRules(name="https", proto="tcp", port="443")
            newFWRule.save()

            newFWRule = FirewallRules(name="ftp", proto="tcp", port="21")
            newFWRule.save()

            newFWRule = FirewallRules(name="smtp", proto="tcp", port="25")
            newFWRule.save()

            newFWRule = FirewallRules(name="smtps", proto="tcp", port="587")
            newFWRule.save()

            newFWRule = FirewallRules(name="ssmtp", proto="tcp", port="465")
            newFWRule.save()

            newFWRule = FirewallRules(name="pop3", proto="tcp", port="110")
            newFWRule.save()

            newFWRule = FirewallRules(name="imap", proto="tcp", port="143")
            newFWRule.save()

            newFWRule = FirewallRules(name="simap", proto="tcp", port="993")
            newFWRule.save()

            newFWRule = FirewallRules(name="dns", proto="udp", port="53")
            newFWRule.save()

            newFWRule = FirewallRules(name="dnstcp", proto="tcp", port="53")
            newFWRule.save()

            newFWRule = FirewallRules(name="ftptls", proto="tcp", port="40110-40210")
            newFWRule.save()

            newFWRule = FirewallRules(name="POP3S", proto="tcp", port="995")
            newFWRule.save()

            newFWRule = FirewallRules(name="quic", proto="udp", port="443")
            newFWRule.save()

        # The panel creates no account. Without an administrator it has the
        # first one made on the server, with a password nobody chose that only
        # root there can read, and the page says where it is.
        context = {}
        if numberOfAdministrator == 0 and not ensure_first_administrator():
            context['no_administrator'] = True
        elif generated_password_notice():
            context['generated_password'] = True

        ### Load Custom CSS
        try:
            from baseTemplate.models import CyberPanelCosmetic
            cosmetic = CyberPanelCosmetic.objects.get(pk=1)
        except:
            from baseTemplate.models import CyberPanelCosmetic
            cosmetic = CyberPanelCosmetic()
            cosmetic.save()
        context['cosmetic'] = cosmetic
        return render(request, 'loginSystem/login.html', context)


@ensure_csrf_cookie
def logout(request):
    try:
        del request.session['userID']
        request.session.pop('ms_local_login', None)
        request.session.pop('ms_open', None)
        return render(request, 'loginSystem/login.html', {})
    except:
        return render(request, 'loginSystem/login.html', {})

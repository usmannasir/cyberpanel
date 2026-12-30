# -*- coding: utf-8 -*-

from plogical.httpProc import httpProc
from websiteFunctions.models import Websites, ChildDomains
from loginSystem.models import Administrator
from plogical.virtualHostUtilities import virtualHostUtilities
from django.http import HttpResponse
import json
import shlex
from datetime import datetime, timezone
from plogical.acl import ACLManager
from plogical.premiumEntitlements import premium_entitlement_required
from plogical.processUtilities import ProcessUtilities

# Create your views here.

def loadSSLHome(request):
    userID = request.session['userID']
    currentACL = ACLManager.loadedACL(userID)
    proc = httpProc(request, 'manageSSL/index.html',
                    currentACL, 'admin')
    return proc.render()


def manageSSL(request):
    userID = request.session['userID']
    currentACL = ACLManager.loadedACL(userID)
    websitesName = ACLManager.findAllSites(currentACL, userID)
    proc = httpProc(request, 'manageSSL/manageSSL.html',
                    {'websiteList': websitesName}, 'manageSSL')
    return proc.render()

def v2ManageSSL(request):
    userID = request.session['userID']
    currentACL = ACLManager.loadedACL(userID)
    websitesName = ACLManager.findAllSites(currentACL, userID)

    data = {}

    entitlement = ACLManager.CheckForPremFeature('all')
    if type(entitlement) is int and entitlement == 1:
        data['PremStat'] = 1
    else:
        data['PremStat'] = 0
        data['websiteList'] = websitesName
        proc = httpProc(request, 'manageSSL/v2ManageSSL.html', data, 'manageSSL')
        return proc.render()

    # Provider credentials are server-wide. A website's SSL permission does not
    # grant access to another owner's DNS credentials or service configuration.
    data['CanConfigureDNS'] = currentACL.get('admin') == 1
    data['websiteList'] = websitesName
    if request.method == 'POST' and not data['CanConfigureDNS']:
        return ACLManager.loadErrorJson()

    if data['CanConfigureDNS']:
        from plogical.cloudflareCredentials import request as credential_request
        try:
            if request.method == 'POST':
                credential_request('save', {
                    'mode': request.POST.get('CF_Mode', 'global_key'),
                    'secret': request.POST.get('SAVED_CF_Key', ''),
                    'email': request.POST.get('SAVED_CF_Email', ''),
                })
                data['SaveSuccess'] = 1
            status = credential_request('metadata')
            data['CFConfigured'] = status['configured']
            data['CFMode'] = status['mode']
        except ValueError as error:
            data['SaveError'] = str(error)

    proc = httpProc(request, 'manageSSL/v2ManageSSL.html',
                    data, 'manageSSL')
    return proc.render()

@premium_entitlement_required('all', label='SSL V2', flags=('SSL',))
def v2IssueSSL(request):
    try:
        userID = request.session['userID']
        admin = Administrator.objects.get(pk=userID)
        try:
            if request.method == 'POST':
                currentACL = ACLManager.loadedACL(userID)

                if currentACL['admin'] == 1:
                    pass
                elif currentACL['manageSSL'] == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson('SSL', 0)

                data = json.loads(request.body)
                virtualHost = data['virtualHost']

                if ACLManager.checkOwnership(virtualHost, admin, currentACL) == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson()

                try:
                    website = ChildDomains.objects.get(domain=virtualHost)
                    adminEmail = website.master.adminEmail
                    path = website.path
                except:
                    website = Websites.objects.get(domain=virtualHost)
                    adminEmail = website.adminEmail
                    path = "/home/" + virtualHost + "/public_html"

                ## ssl issue

                execPath = "/usr/local/CyberCP/bin/python " + virtualHostUtilities.cyberPanel + "/plogical/virtualHostUtilities.py"
                execPath = execPath + " issueSSLv2 --virtualHostName " + shlex.quote(virtualHost) + " --administratorEmail " + shlex.quote(adminEmail) + " --path " + shlex.quote(path) + " --force 1"
                output = ProcessUtilities.outputExecutioner(execPath)

                if output.find("1,") > -1:
                    ## ssl issue ends

                    website.ssl = 1
                    website.save()
                        
                    # Extract detailed logs from output
                    logs = output.split("1,", 1)[1] if "1," in output else output

                    data_ret = {'status': 1, "SSL": 1,
                                'error_message': "None", 'sslLogs': logs, 'fullOutput': output}
                    json_data = json.dumps(data_ret)
                    return HttpResponse(json_data)
                else:
                    # Parse error details from output
                    error_message = output
                    detailed_error = "SSL issuance failed"
                        
                    # Check for common ACME errors
                    if "Rate limit" in output or "rate limit" in output:
                        detailed_error = "Let's Encrypt rate limit exceeded. Please wait before retrying."
                    elif "DNS problem" in output or "NXDOMAIN" in output:
                        detailed_error = "DNS validation failed. Check the provider credentials, zone scope and authoritative TXT records."
                    elif "Connection refused" in output or "Connection timeout" in output:
                        detailed_error = "Could not connect to ACME server. Check your firewall settings."
                    elif "Unauthorized" in output or "authorization" in output:
                        detailed_error = "Domain authorization failed. Verify domain ownership and DNS settings."
                    elif "CAA record" in output:
                        detailed_error = "CAA record prevents issuance. Check your DNS CAA records."
                    elif "Challenge failed" in output or "challenge failed" in output:
                        detailed_error = "DNS challenge failed. Check TXT propagation and the DNS provider permissions."
                    elif "Invalid response" in output:
                        detailed_error = "Invalid response from ACME challenge. Check your web server configuration."
                    else:
                        # Try to extract the actual error message
                        if "0," in output:
                            error_parts = output.split("0,", 1)
                            if len(error_parts) > 1:
                                detailed_error = error_parts[1].strip()
                        
                    data_ret = {'status': 0, "SSL": 0,
                                'error_message': detailed_error,
                                'sslLogs': output,
                                'fullOutput': output,
                                'technicalDetails': error_message}
                    json_data = json.dumps(data_ret)
                    return HttpResponse(json_data)
        except BaseException as msg:
            data_ret = {'status': 0, "SSL": 0,
                        'error_message': str(msg)}
            json_data = json.dumps(data_ret)
            return HttpResponse(json_data)
    except KeyError:
        data_ret = {'status': 0, "SSL": 0,
                    'error_message': str(msg)}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)


def issueSSL(request):
    try:
        userID = request.session['userID']
        admin = Administrator.objects.get(pk=userID)
        try:
            if request.method == 'POST':
                currentACL = ACLManager.loadedACL(userID)

                if currentACL['admin'] == 1:
                    pass
                elif currentACL['manageSSL'] == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson('SSL', 0)

                data = json.loads(request.body)
                virtualHost = data['virtualHost']

                if ACLManager.checkOwnership(virtualHost, admin, currentACL) == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson()

                try:
                    website = ChildDomains.objects.get(domain=virtualHost)
                    adminEmail = website.master.adminEmail
                    path = website.path
                except:
                    website = Websites.objects.get(domain=virtualHost)
                    adminEmail = website.adminEmail
                    path = "/home/" + virtualHost + "/public_html"

                ## ssl issue

                execPath = "/usr/local/CyberCP/bin/python " + virtualHostUtilities.cyberPanel + "/plogical/virtualHostUtilities.py"
                execPath = execPath + " issueSSL --virtualHostName " + shlex.quote(virtualHost) + " --administratorEmail " + shlex.quote(adminEmail) + " --path " + shlex.quote(path) + " --force 1"
                output = ProcessUtilities.outputExecutioner(execPath)

                from plogical.sslOutcome import parse_output
                outcome = parse_output(output)
                if outcome['SSL'] == 1:
                    website.ssl = 1
                    website.save()
                return HttpResponse(json.dumps(outcome))

        except BaseException as msg:
            data_ret = {'status': 0, "SSL": 0,
                        'error_message': str(msg)}
            json_data = json.dumps(data_ret)
            return HttpResponse(json_data)
    except KeyError:
        data_ret = {'status': 0, "SSL": 0,
                    'error_message': str(msg)}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)


def sslForHostName(request):
    userID = request.session['userID']
    currentACL = ACLManager.loadedACL(userID)
    websitesName = ACLManager.findAllSites(currentACL, userID, 1)
    proc = httpProc(request, 'manageSSL/sslForHostName.html',
                    {'websiteList': websitesName}, 'hostnameSSL')
    return proc.render()


def obtainHostNameSSL(request):
    try:
        userID = request.session['userID']
        try:
            if request.method == 'POST':

                currentACL = ACLManager.loadedACL(userID)

                if currentACL['admin'] == 1:
                    pass
                elif currentACL['hostnameSSL'] == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson('SSL', 0)

                data = json.loads(request.body)
                virtualHost = data['virtualHost']

                try:
                    website = Websites.objects.get(domain=virtualHost)
                    path = "/home/" + virtualHost + "/public_html"
                except:
                    website = ChildDomains.objects.get(domain=virtualHost)
                    path = website.path

                admin = Administrator.objects.get(pk=userID)

                if ACLManager.checkOwnership(virtualHost, admin, currentACL) == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson()

                ## ssl issue

                execPath = "/usr/local/CyberCP/bin/python " + virtualHostUtilities.cyberPanel + "/plogical/virtualHostUtilities.py"
                execPath = execPath + " issueSSLForHostName --virtualHostName " + shlex.quote(virtualHost) + " --path " + shlex.quote(path)
                output = ProcessUtilities.outputExecutioner(execPath)

                if output.find("1,None") > -1:
                    data_ret = {"status": 1, "SSL": 1,
                                'error_message': "None"}
                    json_data = json.dumps(data_ret)
                    return HttpResponse(json_data)
                else:
                    data_ret = {"status": 0, "SSL": 0,
                                'error_message': output}
                    json_data = json.dumps(data_ret)
                    return HttpResponse(json_data)

                    ## ssl issue ends

        except BaseException as msg:
            data_ret = {"status": 0, "SSL": 0,
                        'error_message': str(msg)}
            json_data = json.dumps(data_ret)
            return HttpResponse(json_data)
    except KeyError:
        data_ret = {"status": 0, "SSL": 0,
                    'error_message': str(msg)}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)


def sslForMailServer(request):
    userID = request.session['userID']
    currentACL = ACLManager.loadedACL(userID)

    websitesName = ACLManager.findAllSites(currentACL, userID)
    websitesName = websitesName + ACLManager.findChildDomains(websitesName)

    proc = httpProc(request, 'manageSSL/sslForMailServer.html',
                    {'websiteList': websitesName}, 'mailServerSSL')
    return proc.render()


def obtainMailServerSSL(request):
    try:
        userID = request.session['userID']
        try:
            if request.method == 'POST':

                currentACL = ACLManager.loadedACL(userID)

                if currentACL['admin'] == 1:
                    pass
                elif currentACL['mailServerSSL'] == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson('SSL', 0)

                data = json.loads(request.body)
                virtualHost = data['virtualHost']

                admin = Administrator.objects.get(pk=userID)
                if ACLManager.checkOwnership(virtualHost, admin, currentACL) == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson()

                path = "/home/" + virtualHost + "/public_html"

                ## ssl issue

                execPath = "/usr/local/CyberCP/bin/python " + virtualHostUtilities.cyberPanel + "/plogical/virtualHostUtilities.py"
                execPath = execPath + " issueSSLForMailServer --virtualHostName " + shlex.quote(virtualHost) + " --path " + shlex.quote(path)
                output = ProcessUtilities.outputExecutioner(execPath)

                if output.find("1,None") > -1:
                    data_ret = {"status": 1, "SSL": 1,
                                'error_message': "None"}
                    json_data = json.dumps(data_ret)
                    return HttpResponse(json_data)
                else:
                    data_ret = {"status": 0, "SSL": 0,
                                'error_message': output}
                    json_data = json.dumps(data_ret)
                    return HttpResponse(json_data)

                    ## ssl issue ends


        except BaseException as msg:
            data_ret = {"status": 0, "SSL": 0,
                        'error_message': str(msg)}
            json_data = json.dumps(data_ret)
            return HttpResponse(json_data)
    except KeyError as msg:
        data_ret = {"status": 0, "SSL": 0,
                    'error_message': str(msg)}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

def getSSLDetails(request):
    try:
        userID = request.session['userID']
        admin = Administrator.objects.get(pk=userID)
        try:
            if request.method == 'POST':
                currentACL = ACLManager.loadedACL(userID)

                if currentACL['admin'] == 1:
                    pass
                elif currentACL['manageSSL'] == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson('SSL', 0)

                data = json.loads(request.body)
                virtualHost = data['virtualHost']

                if ACLManager.checkOwnership(virtualHost, admin, currentACL) == 1:
                    pass
                else:
                    return ACLManager.loadErrorJson()

                try:
                    website = ChildDomains.objects.get(domain=virtualHost)
                except:
                    website = Websites.objects.get(domain=virtualHost)

                try:
                    import OpenSSL
                    filePath = '/etc/letsencrypt/live/%s/fullchain.pem' % (virtualHost)
                    with open(filePath, 'rb') as certificate:
                        x509 = OpenSSL.crypto.load_certificate(
                            OpenSSL.crypto.FILETYPE_PEM, certificate.read())
                    expireData = x509.get_notAfter().decode('ascii')
                    finalDate = datetime.strptime(expireData, '%Y%m%d%H%M%SZ').replace(tzinfo=timezone.utc)
                    startDate = datetime.strptime(
                        x509.get_notBefore().decode('ascii'), '%Y%m%d%H%M%SZ'
                    ).replace(tzinfo=timezone.utc)

                    now = datetime.now(timezone.utc)
                    diff = finalDate - now
                    # This describes certificate dates, not issuer or hostname trust.
                    if now >= finalDate:
                        validityStatus = 'expired'
                    elif now < startDate:
                        validityStatus = 'not_yet_valid'
                    else:
                        validityStatus = 'valid'
                    issuer = dict(x509.get_issuer().get_components())
                    authority = (issuer.get(b'O') or issuer.get(b'CN') or b'Unknown').decode(
                        'utf-8', errors='replace')
                    
                    data_ret = {
                        'status': 1,
                        'hasSSL': True,
                        'validityStatus': validityStatus,
                        'days': str(diff.days),
                        'authority': authority,
                        'expiryDate': finalDate.strftime('%Y-%m-%d %H:%M:%S')
                    }
                    
                    if data_ret['authority'] == 'Denial':
                        data_ret['authority'] = 'SELF-SIGNED SSL'
                    
                except BaseException as msg:
                    data_ret = {
                        'status': 1,
                        'hasSSL': False,
                        'error_message': str(msg)
                    }

                json_data = json.dumps(data_ret)
                return HttpResponse(json_data)

        except BaseException as msg:
            data_ret = {'status': 0, 'error_message': str(msg)}
            json_data = json.dumps(data_ret)
            return HttpResponse(json_data)
    except KeyError:
        data_ret = {'status': 0, 'error_message': 'Not logged in'}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

# -*- coding: utf-8 -*-
from random import randint

from django.shortcuts import render, redirect
from django.http import HttpResponse
from plogical.getSystemInformation import SystemInformation
import json
from loginSystem.views import loadLoginPage
from .models import version
import requests
import subprocess
import shlex
import os
import datetime
import ipaddress
import re
import tempfile
import plogical.CyberCPLogFileWriter as logging
from plogical.acl import ACLManager
from manageServices.models import PDNSStatus
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_exempt
from plogical.processUtilities import ProcessUtilities
from plogical.httpProc import httpProc
from websiteFunctions.models import Websites, WPSites
from databases.models import Databases
from mailServer.models import EUsers
from ftp.models import Users as FTPUsers
from loginSystem.models import Administrator
from packages.models import Package
from django.views.decorators.http import require_GET, require_POST
import pwd
from cyberpanel_version import BUILD, VERSION
from plogical.securityUtils import is_safe_hostname, is_safe_system_user
from plogical.errorPage import error_page

# Create your views here.


@ensure_csrf_cookie
def renderBase(request):
    template = 'baseTemplate/homePage.html'
    cpuRamDisk = SystemInformation.cpuRamDisk()
    finaData = {'ramUsage': cpuRamDisk['ramUsage'], 'cpuUsage': cpuRamDisk['cpuUsage'],
                'diskUsage': cpuRamDisk['diskUsage']}
    proc = httpProc(request, template, finaData)
    return proc.render()


@ensure_csrf_cookie
def versionManagement(request):
    getVersion = requests.get('https://cyberpanel.net/version.txt')
    latest = getVersion.json()
    latestVersion = latest['version']
    latestBuild = latest['build']

    currentVersion = VERSION
    currentBuild = str(BUILD)

    u = "https://api.github.com/repos/usmannasir/cyberpanel/commits?sha=v%s.%s" % (latestVersion, latestBuild)
    logging.writeToFile(u)
    r = requests.get(u)
    latestcomit = r.json()[0]['sha']

    command = "git -C /usr/local/CyberCP/ rev-parse HEAD"
    output = ProcessUtilities.outputExecutioner(command)

    Currentcomt = output.rstrip("\n")
    notechk = True

    if Currentcomt == latestcomit:
        notechk = False

    template = 'baseTemplate/versionManagment.html'
    finalData = {'build': currentBuild, 'currentVersion': currentVersion, 'latestVersion': latestVersion,
                 'latestBuild': latestBuild, 'latestcomit': latestcomit, "Currentcomt": Currentcomt,
                 "Notecheck": notechk}

    proc = httpProc(request, template, finalData, 'versionManagement')
    return proc.render()


@ensure_csrf_cookie
def upgrade_cyberpanel(request):
    if request.method == 'POST':
        try:
            upgrade_command = 'sh <(curl https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/preUpgrade.sh || wget -O - https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/preUpgrade.sh)'
            result = subprocess.run(upgrade_command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    universal_newlines=True)

            if result.returncode == 0:
                response_data = {'success': True, 'message': 'CyberPanel upgrade completed successfully.'}
            else:
                response_data = {'success': False,
                                 'message': 'CyberPanel upgrade failed. Error output: ' + result.stderr}
        except Exception as e:
            response_data = {'success': False, 'message': 'An error occurred during the upgrade: ' + str(e)}


def getAdminStatus(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)

        if os.path.exists('/home/cyberpanel/postfix'):
            currentACL['emailAsWhole'] = 1
        else:
            currentACL['emailAsWhole'] = 0

        if os.path.exists('/home/cyberpanel/pureftpd'):
            currentACL['ftpAsWhole'] = 1
        else:
            currentACL['ftpAsWhole'] = 0

        try:
            pdns = PDNSStatus.objects.get(pk=1)
            currentACL['dnsAsWhole'] = pdns.serverStatus
        except:
            if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
                pdnsPath = '/etc/powerdns'
            else:
                pdnsPath = '/etc/pdns'

            if os.path.exists(pdnsPath):
                PDNSStatus(serverStatus=1).save()
                currentACL['dnsAsWhole'] = 1
            else:
                currentACL['dnsAsWhole'] = 0

        json_data = json.dumps(currentACL)
        return HttpResponse(json_data)
    except KeyError:
        return HttpResponse("Can not get admin Status")


def getSystemStatus(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        admin = Administrator.objects.get(pk=val)
        
        # Admin users get full system information
        if currentACL.get('admin', 0):
            HTTPData = SystemInformation.getSystemInformation()
            json_data = json.dumps(HTTPData)
            return HttpResponse(json_data)
        else:
            # Non-admin users get user-specific resource information.
            # The disk-usage loop below spawns `du` per website, which is slow
            # and was running on every dashboard poll — cache the result briefly.
            from django.core.cache import cache
            cache_key = 'cp_user_sysstatus_%s' % val
            cached = cache.get(cache_key)
            if cached is not None:
                return HttpResponse(json.dumps(cached))

            import subprocess
            import os

            # Calculate user's disk usage
            total_disk_used = 0
            total_disk_limit = 0
            
            # Get websites owned by this user
            user_websites = admin.websites_set.all()
            
            # Also get websites owned by admins created by this user (reseller pattern)
            child_admins = Administrator.objects.filter(owner=admin.pk)
            for child_admin in child_admins:
                user_websites = user_websites | child_admin.websites_set.all()
            
            # Calculate disk usage for all user's websites
            for website in user_websites:
                website_path = f"/home/{website.domain}"
                if os.path.exists(website_path):
                    try:
                        # Get disk usage in MB
                        result = subprocess.check_output(['du', '-sm', website_path], stderr=subprocess.DEVNULL)
                        disk_used = int(result.decode().split()[0])
                        total_disk_used += disk_used
                    except:
                        pass
                
                # Get disk limit from package
                if website.package:
                    total_disk_limit += website.package.diskSpace
            
            # du -sm reports MB and package.diskSpace is stored in MB; convert both to GB for display
            total_disk_used_gb = round(total_disk_used / 1024, 2)
            total_disk_limit_gb = round(total_disk_limit / 1024, 2) if total_disk_limit > 0 else 100  # Default 100GB if no limit
            disk_free_gb = max(0, total_disk_limit_gb - total_disk_used_gb)
            disk_usage_percent = min(100, int((total_disk_used_gb / total_disk_limit_gb) * 100)) if total_disk_limit_gb > 0 else 0

            # CPU and RAM are real server metrics (the user's sites run on this server);
            # disk shown above is the user's own quota usage, not the whole server.
            try:
                import psutil
                vm = psutil.virtual_memory()
                cpu_usage = int(psutil.cpu_percent())
                ram_usage = int(vm.percent)
                cpu_cores = psutil.cpu_count() or 0
                ram_total_mb = int(vm.total / (1024 * 1024))
            except Exception:
                cpu_usage = 0
                ram_usage = 0
                cpu_cores = 0
                ram_total_mb = 0

            # Prepare response data matching the expected format
            user_data = {
                'cpuUsage': cpu_usage,
                'ramUsage': ram_usage,
                'diskUsage': disk_usage_percent,
                'cpuCores': cpu_cores,
                'ramTotalMB': ram_total_mb,
                'diskTotalGB': int(total_disk_limit_gb),
                'diskFreeGB': int(disk_free_gb),
                'uptime': 'User Account Active'
            }
            
            try:
                cache.set(cache_key, user_data, 300)
            except Exception:
                pass

            json_data = json.dumps(user_data)
            return HttpResponse(json_data)

    except Exception as e:
        # Nothing could be measured: report nothing, not made-up hardware
        # (the same values SystemInformation gives an administrator on error).
        default_data = {
            'cpuUsage': 0,
            'ramUsage': 0,
            'diskUsage': 0,
            'cpuCores': 0,
            'ramTotalMB': 0,
            'diskTotalGB': 0,
            'diskFreeGB': 0,
            'uptime': 'N/A'
        }
        return HttpResponse(json.dumps(default_data))


def getLoadAverage(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        
        # Only admins should see system load averages
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'status': 0, 'error_message': 'Admin access required'}), content_type='application/json', status=403)
        
        loadAverage = SystemInformation.cpuLoad()
        loadAverage = list(loadAverage)
        one = loadAverage[0]
        two = loadAverage[1]
        three = loadAverage[2]
        loadAvg = {"one": one, "two": two, "three": three}
        json_data = json.dumps(loadAvg)
        return HttpResponse(json_data)
    except KeyError:
        return HttpResponse("Not allowed.")


def _latest_release_metadata():
    """Optional remote display data must not prevent upgrade status resumption."""
    import re
    result = {'latestVersion': None, 'latestBuild': None, 'latestcomit': None, 'latestTree': None,
              'releaseMetadataUnavailable': False}
    try:
        response = requests.get('https://cyberpanel.net/version.txt', timeout=(3, 5))
        response.raise_for_status()
        latest = response.json()
        if not isinstance(latest, dict):
            raise ValueError('Invalid release metadata')
        number, build = latest.get('version'), latest.get('build')
        if (not isinstance(number, str) or
                not re.fullmatch(r'[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}', number) or
                isinstance(build, bool) or not isinstance(build, (str, int)) or
                not re.fullmatch(r'[0-9]{1,5}', str(build))):
            raise ValueError('Invalid release version')
        result.update(latestVersion=number, latestBuild=str(build))
        url = ('https://api.github.com/repos/usmannasir/cyberpanel/commits'
               '?sha=v%s.%s' % (number, build))
        response = requests.get(url, timeout=(3, 5))
        response.raise_for_status()
        commits = response.json()
        if not isinstance(commits, list) or not commits or not isinstance(commits[0], dict):
            raise ValueError('Invalid commit metadata')
        commit = commits[0].get('sha')
        if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit):
            raise ValueError('Invalid release commit')
        result['latestcomit'] = commit
        try:
            tree = commits[0]['commit']['tree']['sha']
        except (KeyError, TypeError):
            tree = None
        if isinstance(tree, str) and re.fullmatch(r'[0-9a-f]{40}', tree):
            result['latestTree'] = tree
    except (requests.RequestException, ValueError, TypeError):
        result['releaseMetadataUnavailable'] = True
    return result


@ensure_csrf_cookie
def versionManagment(request):
    import re
    latest = _latest_release_metadata()
    currentRelease = 'v%s.%s' % (VERSION, BUILD)
    if not re.fullmatch(r'v[0-9]{1,4}(?:\.[0-9]{1,4}){2,4}', currentRelease):
        currentRelease = None
    currentCommit = ProcessUtilities.outputExecutioner(
        'git -C /usr/local/CyberCP/ rev-parse HEAD').rstrip("\n")
    # The stable branch carries the same files as the release branch under
    # another commit. Compare the files, so a server on either is up to date.
    outdated = bool(latest['latestcomit'] and currentCommit != latest['latestcomit'])
    if outdated and latest['latestTree']:
        currentTree = ProcessUtilities.outputExecutioner(
            'git -C /usr/local/CyberCP/ rev-parse HEAD^{tree}').rstrip("\n")
        outdated = currentTree != latest['latestTree']
    # Offer the newest release first; choosing nothing must not reinstall the current one.
    latestRelease = None
    if latest['latestVersion'] and latest['latestBuild']:
        latestRelease = 'v%s.%s' % (latest['latestVersion'], latest['latestBuild'])
    from plogical.softUpgrade import refuse_older_release
    try:
        installed = tuple(int(part) for part in str(VERSION).split('.')) + (int(BUILD),)
        refuse_older_release(latestRelease, installed)
    except (ValueError, TypeError, AttributeError):
        latestRelease = None
    finalData = {'build': str(BUILD), 'currentVersion': VERSION,
                 'Currentcomt': currentCommit, 'currentRelease': currentRelease,
                 'latestRelease': latestRelease if latestRelease != currentRelease else None,
                 'defaultRelease': latestRelease or currentRelease or 'stable',
                 'Notecheck': outdated,
                 'resumeUpgrade': bool(request.session.get('softUpgradeRun'))}
    finalData.update(latest)
    proc = httpProc(request, 'baseTemplate/versionManagment.html',
                    finalData, 'versionManagement')
    return proc.render()


def upgrade(request):
    try:
        admin = request.session['userID']
        currentACL = ACLManager.loadedACL(admin)

        if currentACL['admin'] == 1:
            pass
        else:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        import time
        from plogical.softUpgrade import installed_order, refuse_older_release, status_path
        try:
            branch = json.loads(request.body)['branchSelect']
            if not isinstance(branch, str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            return HttpResponse(json.dumps({'upgrade': 0, 'error_message': 'Select a CyberPanel release.'}))
        try:
            refuse_older_release(branch, installed_order())
        except ValueError as error:
            return HttpResponse(json.dumps({'upgrade': 0, 'error_message': str(error)}))

        from cyberpanel_firewall_migration import CSF_UPGRADE_MESSAGE, csf_present
        if csf_present():
            return HttpResponse(json.dumps({
                'upgrade': 0, 'error_message': CSF_UPGRADE_MESSAGE,
            }))

        # A second tab or a second click joins the upgrade this session already
        # started. A new run would be refused by the lock and its failure would
        # replace the running one on the page.
        running = request.session.get('softUpgradeRun')
        if running:
            try:
                status_path(running)
                command = '/usr/local/CyberPanel/bin/python -I /usr/local/CyberCP/plogical/softUpgrade.py --status ' + running
                result = ProcessUtilities.outputExecutioner(command, shell=False, retRequired=True)
                state = json.loads(result[1])['state'] if result and result[0] else 'unknown'
            except (ValueError, KeyError, TypeError, IndexError):
                state = 'invalid'
            recent = time.time() - request.session.get('softUpgradeStarted', 0) <= 120
            if state in ('starting', 'running', 'unknown') or (state == 'missing' and recent):
                return HttpResponse(json.dumps({'upgrade': 1, 'resumed': 1}))

        from plogical.applicationInstaller import ApplicationInstaller

        import uuid
        job = uuid.uuid4().hex
        request.session['softUpgradeRun'] = job
        request.session['softUpgradeStarted'] = time.time()
        extraArgs = {'branchSelect': branch, 'upgradeRun': job}
        background = ApplicationInstaller('UpgradeCP', extraArgs)
        background.start()

        adminData = {"upgrade": 1}
        json_data = json.dumps(adminData)
        return HttpResponse(json_data)

    except KeyError:
        adminData = {"upgrade": 0, "error_message": "Please login or refresh this page."}
        json_data = json.dumps(adminData)
        return HttpResponse(json_data)


def upgradeStop(request):
    """Stop this session's upgrade once it has written nothing for a while.

    The root helper decides (softUpgrade.request_stop): one that is still
    working may be in the middle of a package transaction and is not stopped.
    """
    try:
        currentACL = ACLManager.loadedACL(request.session['userID'])
    except KeyError:
        return HttpResponse(json.dumps({'stopped': 0, 'error_message': 'Please login or refresh this page.'}))
    if currentACL['admin'] != 1:
        return ACLManager.loadErrorJson('stopped', 0)
    if request.method != 'POST':
        return HttpResponse(json.dumps({'stopped': 0, 'error_message': 'Use the Version Management page.'}),
                            status=405)
    job = request.session.get('softUpgradeRun')
    from plogical.softUpgrade import status_path
    try:
        status_path(job or '')
    except ValueError:
        return HttpResponse(json.dumps({'stopped': 0, 'error_message': 'No upgrade started from this session is running.'}))
    command = '/usr/local/CyberPanel/bin/python -I /usr/local/CyberCP/plogical/softUpgrade.py --stop ' + job
    result = ProcessUtilities.outputExecutioner(command, shell=False, retRequired=True)
    try:
        answer = json.loads(result[1]) if result and result[0] else None
        stopped, message = answer['stopped'], answer['message']
    except (ValueError, KeyError, TypeError, IndexError):
        return HttpResponse(json.dumps({'stopped': 0, 'error_message': 'The upgrade could not be asked to stop.'}),
                            status=503)
    return HttpResponse(json.dumps({'stopped': int(stopped == 1), 'error_message': str(message)}))


def upgradeStatus(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        if currentACL['admin'] == 1:
            pass
        else:
            return ACLManager.loadErrorJson('FilemanagerAdmin', 0)

        try:
            if request.method != 'POST':
                return HttpResponse(json.dumps({'upgradeStatus': 0,
                                    'error_message': 'Use the Version Management page.'}), status=405)
            if request.method == 'POST':
                job = request.session.get('softUpgradeRun')
                if job:
                    import time
                    from plogical.softUpgrade import status_path
                    status_path(job)  # Validate the session-owned identifier before building the command.
                    command = '/usr/local/CyberPanel/bin/python -I /usr/local/CyberCP/plogical/softUpgrade.py --status ' + job
                    result = ProcessUtilities.outputExecutioner(command, shell=False, retRequired=True)
                    if not result or not result[0]:
                        return HttpResponse(json.dumps({'error_message': 'Current upgrade status is unavailable.'}), status=503)
                    status = json.loads(result[1])
                    if status['state'] == 'missing':
                        if time.time() - request.session['softUpgradeStarted'] > 120:
                            status = {'state': 'failed', 'message': 'The upgrade launcher has no status record. Check the panel service log before retrying.'}
                        else:
                            status = {'state': 'starting'}
                    # Read the existing log directly; importing the upgrade program
                    # in a polling request can invoke its settings recovery path.
                    try:
                        descriptor = os.open('/home/cyberpanel/upgrade_logs', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                        with os.fdopen(descriptor, 'rb') as upgrade_log:
                            size = os.fstat(descriptor).st_size
                            upgrade_log.seek(max(0, size - 64 * 1024))
                            log = upgrade_log.read(64 * 1024).decode('utf-8', errors='replace')
                    except OSError:
                        log = ''
                    if status['state'] in ('failed', 'complete'):
                        # Reported once: a later visit must not show this run as the current one.
                        request.session.pop('softUpgradeRun', None)
                        request.session.pop('softUpgradeStarted', None)
                    if status['state'] == 'failed':
                        return HttpResponse(json.dumps({'finished': 1, 'upgradeStatus': 0,
                                            'error_message': status['message'], 'upgradeLog': log}))
                    answer = {'finished': int(status['state'] == 'complete'),
                              'upgradeStatus': 1, 'upgradeLog': log, 'error_message': 'None'}
                    if status['state'] == 'complete':
                        # Steps the upgrader reported as not completed (softUpgrade.read_report).
                        steps = status.get('incomplete')
                        answer['incomplete'] = [str(step) for step in steps[:30]] if isinstance(steps, list) else []
                    elif isinstance(status.get('idle'), int) and not isinstance(status.get('idle'), bool):
                        answer.update(idleMinutes=status['idle'] // 60, canStop=int(status.get('stoppable') is True))
                    return HttpResponse(json.dumps(answer))
                path = '/home/cyberpanel/upgrade_logs'

                try:
                    upgradeLog = ProcessUtilities.outputExecutioner(f'cat {path}')
                except:
                    final_json = json.dumps({'finished': 0, 'upgradeStatus': 1,
                                             'error_message': "None",
                                             'upgradeLog': "Upgrade Just started.."})
                    return HttpResponse(final_json)

                if upgradeLog.find("Upgrade Completed") > -1:

                    command = f'rm -rf {path}'
                    ProcessUtilities.executioner(command)

                    final_json = json.dumps({'finished': 1, 'upgradeStatus': 1,
                                             'error_message': "None",
                                             'upgradeLog': upgradeLog})
                    return HttpResponse(final_json)
                else:
                    final_json = json.dumps({'finished': 0, 'upgradeStatus': 1,
                                             'error_message': "None",
                                             'upgradeLog': upgradeLog})
                    return HttpResponse(final_json)
        except BaseException as msg:
            final_dic = {'upgradeStatus': 0, 'error_message': str(msg)}
            final_json = json.dumps(final_dic)
            return HttpResponse(final_json)
    except KeyError:
        final_dic = {'upgradeStatus': 0, 'error_message': "Not Logged In, please refresh the page or login again."}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)


def autoUpdate(request):
    """Automatic update settings and state for the Version Management page."""
    try:
        currentACL = ACLManager.loadedACL(request.session['userID'])
        if currentACL['admin'] != 1:
            return ACLManager.loadErrorJson('status', 0)
        if request.method != 'POST':
            return HttpResponse(json.dumps({'status': 0, 'error_message': 'Use the Version Management page.'}), status=405)
        try:
            data = json.loads(request.body)
            action = data.get('action')
            if action == 'save':
                from plogical.autoUpdate import checked_settings
                settings = checked_settings({'mode': data.get('mode'), 'hour': data.get('hour'),
                                             'email': data.get('email', '')})
                # Only hexadecimal digits reach the root helper's command line.
                argument = 'configure ' + json.dumps(settings).encode('utf-8').hex()
            elif action in ('check', 'status'):
                argument = action
            else:
                raise ValueError('Unknown request.')
        except (ValueError, AttributeError) as error:
            return HttpResponse(json.dumps({'status': 0, 'error_message': str(error)}))
        command = '/usr/local/CyberCP/bin/python -I /usr/local/CyberCP/plogical/autoUpdate.py ' + argument
        result = ProcessUtilities.outputExecutioner(command, shell=False, retRequired=True)
        try:
            state = json.loads(result[1].strip().splitlines()[-1])
        except (TypeError, IndexError, ValueError, AttributeError):
            state = None
        if not result or not result[0] or not isinstance(state, dict) or 'settings' not in state:
            message = state.get('error') if isinstance(state, dict) else None
            return HttpResponse(json.dumps({'status': 0, 'error_message':
                                            message or 'Automatic update settings are unavailable.'}))
        return HttpResponse(json.dumps({'status': 1, 'autoUpdate': state}))
    except KeyError:
        return HttpResponse(json.dumps({'status': 0, 'error_message': 'Please login or refresh this page.'}))


def upgradeVersion(request):
    try:
        if ACLManager.loadedACL(request.session['userID'])['admin'] != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        vers = version.objects.get(pk=1)
        getVersion = requests.get('https://cyberpanel.net/version.txt', timeout=(3, 5))
        latest = getVersion.json()
        vers.currentVersion = latest['version']
        vers.build = latest['build']
        vers.save()
        return HttpResponse("Version upgrade OK.")
    except BaseException as msg:
        logging.CyberCPLogFileWriter.writeToFile(str(msg))
        return error_page(msg)


@ensure_csrf_cookie
def design(request):
    ### Load Custom CSS
    try:
        from baseTemplate.models import CyberPanelCosmetic
        cosmetic = CyberPanelCosmetic.objects.get(pk=1)
    except:
        from baseTemplate.models import CyberPanelCosmetic
        cosmetic = CyberPanelCosmetic()
        cosmetic.save()

    val = request.session['userID']
    currentACL = ACLManager.loadedACL(val)
    if currentACL['admin'] == 1:
        pass
    else:
        return ACLManager.loadErrorJson('reboot', 0)

    finalData = {}

    if request.method == 'POST':
        MainDashboardCSS = request.POST.get('MainDashboardCSS', '')
        cosmetic.MainDashboardCSS = MainDashboardCSS
        cosmetic.save()
        finalData['saved'] = 1

    finalData['tree'] = []
    try:
        from baseTemplate.themeCatalog import fetch_theme_catalog
        finalData['tree'] = fetch_theme_catalog(requests.get)
    except Exception as error:
        logging.CyberCPLogFileWriter.writeToFile('Optional theme catalogue unavailable: ' + str(error))
        finalData['theme_catalog_unavailable'] = True

    template = 'baseTemplate/design.html'
    finalData['cosmetic'] = cosmetic

    proc = httpProc(request, template, finalData, 'versionManagement')
    return proc.render()


def getthemedata(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        data = json.loads(request.body)

        if currentACL['admin'] == 1:
            pass
        else:
            return ACLManager.loadErrorJson('reboot', 0)

        # logging.CyberCPLogFileWriter.writeToFile(str(data) + "  [themedata]")

        if data['Themename'] == 'cyberpanel-3-starter':
            from baseTemplate.panelThemes import PANEL_V3_STARTER
            return HttpResponse(json.dumps({'status': 1, 'csscontent': PANEL_V3_STARTER}))

        url = "https://raw.githubusercontent.com/usmannasir/CyberPanel-Themes/main/%s/design.css" % data['Themename']

        res = requests.get(url)

        rsult = res.text
        final_dic = {'status': 1, 'csscontent': rsult}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)


def onboarding(request):
    template = 'baseTemplate/onboarding.html'

    proc = httpProc(request, template, None, 'admin')
    return proc.render()


@ensure_csrf_cookie
def cpHub(request, section):
    # Category landing pages ("hubs") that replace the old deep sidebar
    # accordions with a scannable grid of labelled tiles.
    section = (section or '').lower()
    adminOnly = {'server', 'security', 'settings'}
    func = 'admin' if section in adminOnly else None
    template = 'baseTemplate/hub.html'
    proc = httpProc(request, template, {'section': section}, func)
    return proc.render()


@ensure_csrf_cookie
def buildServices(request):
    # In-panel landing for CyberPanel development services (Android, iOS,
    # web and custom software). The full marketing page lives on
    # cyberpanel.net; this page introduces the offering and deep-links out.
    template = 'baseTemplate/buildServices.html'
    proc = httpProc(request, template, {})
    return proc.render()


@require_POST
def runonboarding(request):
    try:
        userID = request.session['userID']
        currentACL = ACLManager.loadedACL(userID)

        if currentACL['admin'] == 1:
            pass
        else:
            return ACLManager.loadErrorJson()

        data = json.loads(request.body)
        hostname = data['hostname']
        if not is_safe_hostname(hostname):
            return HttpResponse(json.dumps({
                'status': 0,
                'error_message': 'Please provide a valid fully-qualified hostname.',
            }))

        try:
            rDNSCheck = int(data['rDNSCheck'])
        except:
            rDNSCheck = 0
        if rDNSCheck not in (0, 1):
            rDNSCheck = 0

        with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                prefix='onboarding-',
                dir='/home/cyberpanel',
                delete=False) as status_file:
            status_file.write('Starting')
            tempStatusPath = status_file.name
        os.chmod(tempStatusPath, 0o600)

        command = ' '.join(shlex.quote(part) for part in [
            '/usr/local/CyberCP/bin/python',
            '/usr/local/CyberCP/plogical/virtualHostUtilities.py',
            'OnBoardingHostName',
            '--virtualHostName', hostname,
            '--path', tempStatusPath,
            '--rdns', str(rDNSCheck),
        ])
        ProcessUtilities.popenExecutioner(command)

        dic = {'status': 1, 'tempStatusPath': tempStatusPath}
        json_data = json.dumps(dic)
        return HttpResponse(json_data)


    except BaseException as msg:
        dic = {'status': 0, 'error_message': str(msg)}
        json_data = json.dumps(dic)
        return HttpResponse(json_data)

def RestartCyberPanel(request):
    try:
        userID = request.session['userID']
        currentACL = ACLManager.loadedACL(userID)

        if currentACL['admin'] == 1:
            pass
        else:
            return ACLManager.loadErrorJson()


        command = 'systemctl restart lscpd'
        ProcessUtilities.popenExecutioner(command)

        dic = {'status': 1}
        json_data = json.dumps(dic)
        return HttpResponse(json_data)


    except BaseException as msg:
        dic = {'status': 0, 'error_message': str(msg)}
        json_data = json.dumps(dic)
        return HttpResponse(json_data)

def getDashboardStats(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        admin = Administrator.objects.get(pk=val)
        
        # Check if user is admin
        if currentACL['admin'] == 1:
            # Admin can see all resources
            total_users = Administrator.objects.count()
            total_sites = Websites.objects.count()
            total_wp_sites = WPSites.objects.count()
            total_dbs = Databases.objects.count()
            total_emails = EUsers.objects.count()
            total_ftp_users = FTPUsers.objects.count()
        else:
            # Non-admin users can only see their own resources and resources of users they created
            
            # Count users created by this admin (resellers)
            total_users = Administrator.objects.filter(owner=admin.pk).count() + 1  # +1 for self
            
            # Get websites directly owned by this admin
            user_websites = admin.websites_set.all()
            website_names = list(user_websites.values_list('domain', flat=True))
            
            # Also get websites owned by admins created by this user (reseller pattern)
            child_admins = Administrator.objects.filter(owner=admin.pk)
            for child_admin in child_admins:
                child_websites = child_admin.websites_set.all()
                website_names.extend(list(child_websites.values_list('domain', flat=True)))
            
            total_sites = len(website_names)
            
            # Count WP sites associated with user's websites
            if website_names:
                total_wp_sites = WPSites.objects.filter(owner__domain__in=website_names).count()
                
                # Count databases associated with user's websites
                total_dbs = Databases.objects.filter(website__domain__in=website_names).count()
                
                # Count email accounts associated with user's domains
                from mailServer.models import Domains as EmailDomains
                total_emails = EUsers.objects.filter(emailOwner__domainOwner__domain__in=website_names).count()
                
                # Count FTP users associated with user's domains
                # FTPUsers.domain is a ForeignKey to Websites, so filter through the relation
                total_ftp_users = FTPUsers.objects.filter(domain__domain__in=website_names).count()
            else:
                total_wp_sites = 0
                total_dbs = 0
                total_emails = 0
                total_ftp_users = 0
        
        data = {
            'total_users': total_users,
            'total_sites': total_sites,
            'total_wp_sites': total_wp_sites,
            'total_dbs': total_dbs,
            'total_emails': total_emails,
            'total_ftp_users': total_ftp_users,
            'status': 1
        }
        return HttpResponse(json.dumps(data), content_type='application/json')
    except Exception as e:
        return HttpResponse(json.dumps({'status': 0, 'error_message': str(e)}), content_type='application/json')

def getTrafficStats(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        
        # Only admins should see system-wide network stats
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'status': 0, 'error_message': 'Admin access required', 'admin_only': True}), content_type='application/json')
        
        # Get network stats from /proc/net/dev (Linux)
        rx = tx = 0
        with open('/proc/net/dev', 'r') as f:
            for line in f.readlines():
                if 'lo:' in line:
                    continue
                if ':' in line:
                    parts = line.split()
                    rx += int(parts[1])
                    tx += int(parts[9])
        data = {
            'rx_bytes': rx,
            'tx_bytes': tx,
            'status': 1
        }
        return HttpResponse(json.dumps(data), content_type='application/json')
    except Exception as e:
        return HttpResponse(json.dumps({'status': 0, 'error_message': str(e)}), content_type='application/json')

def is_whole_disk(name, sys_block='/sys/block'):
    """A physical disk: listed in /sys/block with a device behind it. Its
    partitions, device-mapper (LVM) and md devices only repeat the disks'
    I/O, and CD-ROM, loop and RAM devices are not storage in use."""
    if name.startswith(('loop', 'ram', 'zram', 'sr', 'fd', 'dm-', 'md')):
        return False
    return os.path.exists(os.path.join(sys_block, name, 'device'))


def disk_io_sectors(diskstats='/proc/diskstats', sys_block='/sys/block'):
    """Sectors read and written by the server's disks since boot, each disk
    once."""
    read_sectors = write_sectors = 0
    with open(diskstats, 'r') as f:
        for line in f:
            parts = line.split()
            if len(parts) < 14 or not is_whole_disk(parts[2], sys_block):
                continue
            # 6th and 10th columns: sectors read/written
            read_sectors += int(parts[5])
            write_sectors += int(parts[9])
    return read_sectors, write_sectors


def getDiskIOStats(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        
        # Only admins should see system-wide disk I/O stats
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'status': 0, 'error_message': 'Admin access required', 'admin_only': True}), content_type='application/json')
        
        read_sectors, write_sectors = disk_io_sectors()
        sector_size = 512  # /proc/diskstats always counts 512-byte sectors
        data = {
            'read_bytes': read_sectors * sector_size,
            'write_bytes': write_sectors * sector_size,
            'status': 1
        }
        return HttpResponse(json.dumps(data), content_type='application/json')
    except Exception as e:
        return HttpResponse(json.dumps({'status': 0, 'error_message': str(e)}), content_type='application/json')

def getCPULoadGraph(request):
    try:
        val = request.session['userID']
        currentACL = ACLManager.loadedACL(val)
        
        # Only admins should see system-wide CPU stats
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'status': 0, 'error_message': 'Admin access required', 'admin_only': True}), content_type='application/json')
        
        # Parse /proc/stat for the 'cpu' line
        with open('/proc/stat', 'r') as f:
            for line in f:
                if line.startswith('cpu '):
                    parts = line.strip().split()
                    # parts[1:] are user, nice, system, idle, iowait, irq, softirq, steal, guest, guest_nice
                    cpu_times = [float(x) for x in parts[1:]]
                    break
            else:
                cpu_times = []
        data = {
            'cpu_times': cpu_times,
            'status': 1
        }
        return HttpResponse(json.dumps(data), content_type='application/json')
    except Exception as e:
        return HttpResponse(json.dumps({'status': 0, 'error_message': str(e)}), content_type='application/json')

LAST_SKIPPED_LINES = ('reboot', 'system boot', 'wtmp begins')
# "ubuntu   pts/0   206.84.168.7   Sun Jun  1 19:41   still logged in"
# "ubuntu   pts/0   206.84.169.36  Tue May 27 11:34 - 13:47  (02:13)"
# "root     tty1                   Tue May 27 11:34 - 13:47  (02:13)"   (console: no address)
LAST_RECORD = re.compile(
    r'^(?P<user>\S+)\s+(?P<tty>\S+)\s+(?:(?P<ip>\S+)\s+)?'
    r'(?P<date>[A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2})(?P<rest>.*)$')
# journalctl -o short-iso: "2026-11-25T15:02:09+00:00 host sshd-session[812]: Accepted publickey for root from 203.0.113.7 port 50122 ssh2: ..."
SSHD_ACCEPTED = re.compile(
    r'^(?P<when>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\S*\s+\S+\s+sshd(?:-session)?\[\d+\]:\s+'
    r'Accepted \S+ for (?P<user>\S+) from (?P<ip>\S+) port \d+')
SSHD_JOURNAL = 'journalctl -q --no-pager -o short-iso -t sshd -t sshd-session'


def parse_last_logins(output):
    """Login records in the output of `last`. A line that is not one (an error
    message, the "wtmp begins" footer, a reboot entry) is left out."""
    logins = []
    for line in output.splitlines():
        if not line.strip() or any(marker in line for marker in LAST_SKIPPED_LINES):
            continue
        record = LAST_RECORD.match(line)
        if not record:
            continue
        rest = record.group('rest').strip()
        if 'still logged in' in rest:
            session = 'still logged in'
        elif rest.startswith('- '):
            session = rest[2:].strip()
        else:
            session = rest
        logins.append({'user': record.group('user'), 'ip': record.group('ip') or '',
                       'date': record.group('date'), 'session': session, 'raw': line})
    return logins


def parse_sshd_accepted(output, limit=20):
    """Successful SSH logins in sshd's journal lines, newest first. The journal
    does not always print entries in time order, so they are sorted."""
    found = []
    for position, line in enumerate(output.splitlines()):
        record = SSHD_ACCEPTED.match(line)
        if not record:
            continue
        when = datetime.datetime.strptime(record.group('when'), '%Y-%m-%dT%H:%M:%S')
        found.append((when, position, {'user': record.group('user'), 'ip': record.group('ip'),
                                       'date': when.strftime('%a %b %d %H:%M'), 'session': '', 'raw': line}))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [login for _, _, login in found[:limit]]


def recent_ssh_logins():
    """The last 20 logins from `last`. Where `last` is not available (Ubuntu
    26.04 and Debian 13 ship without it and without /var/log/wtmp), sshd's own
    "Accepted" lines from the journal instead.

    Decided on the output, not the exit status: through the panel's root
    helper a missing command can come back with status 0. `last` that ran
    always ends with its "wtmp begins" line; any other text is not logins."""
    _, output = ProcessUtilities.outputExecutioner('last -n 20', retRequired=True)
    logins = parse_last_logins(output)
    if logins or 'wtmp begins' in output:
        return logins
    for command in (SSHD_JOURNAL + " -n 200 --grep '^Accepted '", SSHD_JOURNAL + ' -n 5000'):
        _, output = ProcessUtilities.outputExecutioner(command, retRequired=True)
        logins = parse_sshd_accepted(output)
        if logins:
            return logins
    return []


@csrf_exempt
@require_GET
def getRecentSSHLogins(request):
    try:
        user_id = request.session.get('userID')
        if not user_id:
            return HttpResponse(json.dumps({'error': 'Not logged in'}), content_type='application/json', status=403)
        currentACL = ACLManager.loadedACL(user_id)
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'error': 'Admin only'}), content_type='application/json', status=403)

        try:
            records = recent_ssh_logins()
        except Exception as e:
            return HttpResponse(json.dumps({'error': 'Failed to read SSH logins: %s' % str(e)}), content_type='application/json', status=500)

        logins = []
        ip_cache = {}
        for record in records:
            ip = record['ip']
            # GeoIP lookup (cache per request)
            country = flag = ''
            if re.match(r'\d+\.\d+\.\d+\.\d+', ip) and ip != '127.0.0.1':
                if ip in ip_cache:
                    country, flag = ip_cache[ip]
                else:
                    try:
                        geo = requests.get(f'http://ip-api.com/json/{ip}', timeout=2).json()
                        country = geo.get('countryCode', '')
                        flag = f"https://flagcdn.com/24x18/{country.lower()}.png" if country else ''
                        ip_cache[ip] = (country, flag)
                    except Exception:
                        country, flag = '', ''
            elif ip == '127.0.0.1':
                country, flag = 'Local', ''
            logins.append(dict(record, country=country, flag=flag))
        return HttpResponse(json.dumps({'logins': logins}), content_type='application/json')
    except Exception as e:
        return HttpResponse(json.dumps({'error': str(e)}), content_type='application/json', status=500)

# "Nov 25 16:31:28 host sshd-session[70630]: Received disconnect ..."             (classic syslog)
# "2026-11-25T16:28:50.694516+00:00 host sshd-session[78601]: Failed password ..."   (Ubuntu 26.04 rsyslog, journalctl -o short-iso)
SYSLOG_LINE = re.compile(
    r'^(?P<when>[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2}'
    r'|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)'
    r'\s+\S+\s+(?P<program>[^\s\[:]+)(?:\[\d+\])?:')
SSH_PROGRAMS = ('sshd', 'sshd-session')


def parse_ssh_log_lines(output, limit=100):
    """The SSH daemon's lines of a syslog file or of the journal, oldest first,
    the last `limit` of them. Lines of other programs (the panel's own sudo
    commands fill the same file) and text that is not a log line are left out."""
    logs = []
    for line in output.splitlines():
        record = SYSLOG_LINE.match(line)
        if not record or record.group('program') not in SSH_PROGRAMS:
            continue
        when = record.group('when')
        if when[:1].isdigit():
            when = datetime.datetime.strptime(when[:19], '%Y-%m-%dT%H:%M:%S').strftime('%b %d %H:%M:%S')
        logs.append({'timestamp': when, 'message': line[record.start('program'):], 'raw': line})
    return logs[-limit:]


@csrf_exempt
@require_GET
def getRecentSSHLogs(request):
    try:
        user_id = request.session.get('userID')
        if not user_id:
            return HttpResponse(json.dumps({'error': 'Not logged in'}), content_type='application/json', status=403)
        currentACL = ACLManager.loadedACL(user_id)
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'error': 'Admin only'}), content_type='application/json', status=403)
        from plogical.processUtilities import ProcessUtilities
        distro = ProcessUtilities.decideDistro()
        if distro in [ProcessUtilities.ubuntu, ProcessUtilities.ubuntu20]:
            log_path = '/var/log/auth.log'
        else:
            log_path = '/var/log/secure'
        try:
            logs = parse_ssh_log_lines(ProcessUtilities.outputExecutioner(f'tail -n 2000 {log_path}'))
            if not logs and not os.path.exists(log_path):
                # No syslog file on this server: the journal has the same lines.
                logs = parse_ssh_log_lines(ProcessUtilities.outputExecutioner(SSHD_JOURNAL + ' -n 100'))
        except Exception as e:
            return HttpResponse(json.dumps({'error': f'Failed to read log: {str(e)}'}), content_type='application/json', status=500)
        return HttpResponse(json.dumps({'logs': logs}), content_type='application/json')
    except Exception as e:
        return HttpResponse(json.dumps({'error': str(e)}), content_type='application/json', status=500)

@csrf_exempt
@require_POST
def analyzeSSHSecurity(request):
    try:
        user_id = request.session.get('userID')
        if not user_id:
            return HttpResponse(json.dumps({'error': 'Not logged in'}), content_type='application/json', status=403)
        currentACL = ACLManager.loadedACL(user_id)
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'error': 'Admin only'}), content_type='application/json', status=403)
        
        # Check if user has CyberPanel addons
        if not ACLManager.CheckForPremFeature('all'):
            return HttpResponse(json.dumps({
                'status': 0,
                'addon_required': True,
                'feature_title': 'SSH Security Analysis',
                'feature_description': 'Advanced SSH security monitoring and threat detection that helps protect your server from brute force attacks, port scanning, and unauthorized access attempts.',
                'features': [
                    'Real-time detection of brute force attacks',
                    'Identification of dictionary attacks and invalid login attempts',
                    'Port scanning detection',
                    'Root login attempt monitoring',
                    'Automatic security recommendations',
                    'Integration with CSF and Firewalld',
                    'Detailed threat analysis and reporting'
                ],
                'addon_url': 'https://cyberpanel.net/cyberpanel-addons'
            }), content_type='application/json')
        
        from plogical.processUtilities import ProcessUtilities
        import re
        from collections import defaultdict
        from datetime import datetime, timedelta
        
        alerts = []
        
        # Use firewalld (CSF has been discontinued)
        firewall_cmd = 'firewalld'
        try:
            # Verify firewalld is active
            firewalld_check = ProcessUtilities.outputExecutioner('systemctl is-active firewalld')
            if not (firewalld_check and 'active' in firewalld_check):
                # Firewalld not active, but continue analysis with firewalld commands
                pass
        except:
            # Continue with firewalld as default
            pass
        
        # Determine log path
        distro = ProcessUtilities.decideDistro()
        if distro in [ProcessUtilities.ubuntu, ProcessUtilities.ubuntu20]:
            log_path = '/var/log/auth.log'
        else:
            log_path = '/var/log/secure'
        
        try:
            # Get last 500 lines for better analysis
            output = ProcessUtilities.outputExecutioner(f'tail -n 500 {log_path}')
        except Exception as e:
            return HttpResponse(json.dumps({'error': f'Failed to read log: {str(e)}'}), content_type='application/json', status=500)
        
        lines = output.split('\n')
        
        # Analysis patterns
        failed_logins = defaultdict(int)
        failed_passwords = defaultdict(int)
        invalid_users = defaultdict(int)
        port_scan_attempts = defaultdict(int)
        suspicious_commands = []
        root_login_attempts = []
        successful_after_failures = defaultdict(list)
        connection_closed = defaultdict(int)
        repeated_connections = defaultdict(int)
        
        # Track IPs with failures for brute force detection
        ip_failures = defaultdict(list)
        
        # Track time-based patterns
        recent_attempts = defaultdict(list)
        
        for line in lines:
            if not line.strip():
                continue
            
            # Failed password attempts
            if 'Failed password' in line:
                match = re.search(r'Failed password for (?:invalid user )?(\S+) from (\S+)', line)
                if match:
                    user, ip = match.groups()
                    failed_passwords[ip] += 1
                    ip_failures[ip].append(('password', user, line))
                    
                    # Check for root login attempts
                    if user == 'root':
                        root_login_attempts.append({
                            'ip': ip,
                            'line': line
                        })
            
            # Invalid user attempts
            elif 'Invalid user' in line or 'invalid user' in line:
                match = re.search(r'[Ii]nvalid user (\S+) from (\S+)', line)
                if match:
                    user, ip = match.groups()
                    invalid_users[ip] += 1
                    ip_failures[ip].append(('invalid', user, line))
            
            # Port scan detection
            elif 'Did not receive identification string' in line or 'Bad protocol version identification' in line:
                match = re.search(r'from (\S+)', line)
                if match:
                    ip = match.group(1)
                    port_scan_attempts[ip] += 1
            
            # Successful login after failures
            elif 'Accepted' in line and 'for' in line:
                match = re.search(r'Accepted \S+ for (\S+) from (\S+)', line)
                if match:
                    user, ip = match.groups()
                    if ip in ip_failures:
                        successful_after_failures[ip].append({
                            'user': user,
                            'failures': len(ip_failures[ip]),
                            'line': line
                        })
            
            # Suspicious commands or activities
            elif any(pattern in line for pattern in ['COMMAND=', 'sudo:', 'su[', 'authentication failure']):
                if any(cmd in line for cmd in ['/etc/passwd', '/etc/shadow', 'chmod 777', 'rm -rf /', 'wget', 'curl', 'base64']):
                    suspicious_commands.append(line)
            
            # Connection closed by authenticating user
            elif 'Connection closed by authenticating user' in line:
                match = re.search(r'Connection closed by authenticating user \S+ (\S+)', line)
                if match:
                    ip = match.group(1)
                    connection_closed[ip] += 1
            
            # Repeated connection attempts
            elif 'Connection from' in line or 'Connection closed by' in line:
                match = re.search(r'from (\S+)', line)
                if match:
                    ip = match.group(1)
                    repeated_connections[ip] += 1
        
        # Generate alerts based on analysis
        
        # High severity: Brute force attacks
        for ip, count in failed_passwords.items():
            if count >= 10:
                recommendation = f'Block this IP immediately:\nfirewall-cmd --permanent --add-rich-rule="rule family=ipv4 source address={ip} drop" && firewall-cmd --reload'
                
                alerts.append({
                    'title': 'Brute Force Attack Detected',
                    'description': f'IP address {ip} has made {count} failed password attempts. This indicates a potential brute force attack.',
                    'severity': 'high',
                    'details': {
                        'IP Address': ip,
                        'Failed Attempts': count,
                        'Attack Type': 'Brute Force'
                    },
                    'recommendation': recommendation
                })
        
        # High severity: Root login attempts
        if root_login_attempts:
            alerts.append({
                'title': 'Root Login Attempts Detected',
                'description': f'Direct root login attempts detected from {len(set(r["ip"] for r in root_login_attempts))} IP addresses. Root SSH access should be disabled.',
                'severity': 'high',
                'details': {
                    'Unique IPs': len(set(r["ip"] for r in root_login_attempts)),
                    'Total Attempts': len(root_login_attempts),
                    'Top IP': max(set(r["ip"] for r in root_login_attempts), key=lambda x: sum(1 for r in root_login_attempts if r["ip"] == x))
                },
                'recommendation': 'Disable root SSH login by setting "PermitRootLogin no" in /etc/ssh/sshd_config'
            })
        
        # Medium severity: Dictionary attacks
        for ip, count in invalid_users.items():
            if count >= 5:
                if firewall_cmd == 'csf':
                    recommendation = f'Consider blocking this IP:\ncsf -d {ip} "Dictionary attack - {count} invalid users"\n\nAlso configure CSF Login Failure Daemon (lfd) for automatic blocking.'
                else:
                    recommendation = f'Consider blocking this IP:\nfirewall-cmd --permanent --add-rich-rule="rule family=ipv4 source address={ip} drop" && firewall-cmd --reload\n\nAlso consider implementing fail2ban for automatic blocking.'
                
                alerts.append({
                    'title': 'Dictionary Attack Detected',
                    'description': f'IP address {ip} attempted to login with {count} non-existent usernames. This indicates a dictionary attack.',
                    'severity': 'medium',
                    'details': {
                        'IP Address': ip,
                        'Invalid User Attempts': count,
                        'Attack Type': 'Dictionary Attack'
                    },
                    'recommendation': recommendation
                })
        
        # Medium severity: Port scanning
        for ip, count in port_scan_attempts.items():
            if count >= 3:
                alerts.append({
                    'title': 'Port Scan Detected',
                    'description': f'IP address {ip} appears to be scanning SSH port with {count} connection attempts without proper identification.',
                    'severity': 'medium',
                    'details': {
                        'IP Address': ip,
                        'Scan Attempts': count,
                        'Attack Type': 'Port Scan'
                    },
                    'recommendation': 'Monitor this IP for further suspicious activity. Consider using port knocking or changing SSH port.'
                })
        
        # Low severity: Successful login after failures
        for ip, successes in successful_after_failures.items():
            if successes:
                max_failures = max(s['failures'] for s in successes)
                if max_failures >= 3:
                    alerts.append({
                        'title': 'Successful Login After Multiple Failures',
                        'description': f'IP address {ip} successfully logged in after {max_failures} failed attempts. This could be legitimate or a successful breach.',
                        'severity': 'low',
                        'details': {
                            'IP Address': ip,
                            'Failed Attempts Before Success': max_failures,
                            'Successful User': successes[0]['user']
                        },
                        'recommendation': 'Verify if this login is legitimate. Check user activity and consider enforcing stronger passwords.'
                    })
        
        # High severity: Rapid connection attempts (DDoS/flooding)
        for ip, count in repeated_connections.items():
            if count >= 50:
                if firewall_cmd == 'csf':
                    recommendation = f'Block this IP immediately to prevent resource exhaustion:\ncsf -d {ip} "SSH flooding - {count} connections"'
                else:
                    recommendation = f'Block this IP immediately to prevent resource exhaustion:\nfirewall-cmd --permanent --add-rich-rule="rule family=ipv4 source address={ip} drop" && firewall-cmd --reload'
                
                alerts.append({
                    'title': 'SSH Connection Flooding Detected',
                    'description': f'IP address {ip} has made {count} rapid connection attempts. This may be a DDoS attack or connection flooding.',
                    'severity': 'high',
                    'details': {
                        'IP Address': ip,
                        'Connection Attempts': count,
                        'Attack Type': 'Connection Flooding'
                    },
                    'recommendation': recommendation
                })
        
        # Medium severity: Suspicious command execution
        if suspicious_commands:
            alerts.append({
                'title': 'Suspicious Command Execution Detected',
                'description': f'Detected {len(suspicious_commands)} suspicious command executions that may indicate system compromise.',
                'severity': 'medium',
                'details': {
                    'Suspicious Commands': len(suspicious_commands),
                    'Command Types': 'System file access, downloads, or dangerous operations',
                    'Sample': suspicious_commands[0] if suspicious_commands else ''
                },
                'recommendation': 'Review these commands immediately. If unauthorized, investigate the affected user accounts and consider:\n• Changing all passwords\n• Reviewing sudo access\n• Checking for backdoors or rootkits'
            })
        
        # Add general recommendations if no specific alerts
        if not alerts:
            # Check for best practices
            ssh_config_recommendations = []
            try:
                sshd_config = ProcessUtilities.outputExecutioner('grep -E "^(PermitRootLogin|PasswordAuthentication|Port)" /etc/ssh/sshd_config')
                if 'PermitRootLogin yes' in sshd_config:
                    ssh_config_recommendations.append('• Disable root login: Set "PermitRootLogin no" in /etc/ssh/sshd_config')
                if 'Port 22' in sshd_config:
                    ssh_config_recommendations.append('• Change default SSH port from 22 to reduce automated attacks')
            except:
                pass
            
            if ssh_config_recommendations:
                alerts.append({
                    'title': 'SSH Security Best Practices',
                    'description': 'While no immediate threats were detected, consider implementing these security enhancements.',
                    'severity': 'info',
                    'details': {
                        'Status': 'No Active Threats',
                        'Logs Analyzed': len(lines),
                        'Firewall': firewall_cmd.upper() if firewall_cmd else 'Unknown'
                    },
                    'recommendation': '\n'.join(ssh_config_recommendations)
                })
            else:
                alerts.append({
                    'title': 'No Immediate Threats Detected',
                    'description': 'No significant security threats were detected in recent SSH logs. Your SSH configuration follows security best practices.',
                    'severity': 'info',
                    'details': {
                        'Status': 'Secure',
                        'Logs Analyzed': len(lines),
                        'Firewall': firewall_cmd.upper() if firewall_cmd else 'Unknown'
                    },
                    'recommendation': 'Keep your system updated and continue regular security monitoring.'
                })
        
        # Sort alerts by severity
        severity_order = {'high': 0, 'medium': 1, 'low': 2, 'info': 3}
        alerts.sort(key=lambda x: severity_order.get(x['severity'], 3))
        
        return HttpResponse(json.dumps({
            'status': 1,
            'alerts': alerts
        }), content_type='application/json')
        
    except Exception as e:
        return HttpResponse(json.dumps({'error': str(e)}), content_type='application/json', status=500)

@require_POST
def blockIPAddress(request):
    """
    Block an IP address using the appropriate firewall (CSF or firewalld)
    """
    try:
        user_id = request.session.get('userID')
        if not user_id:
            return HttpResponse(json.dumps({'error': 'Not logged in'}), content_type='application/json', status=403)
        
        currentACL = ACLManager.loadedACL(user_id)
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'error': 'Admin only'}), content_type='application/json', status=403)
        
        # Check if user has CyberPanel addons
        if not ACLManager.CheckForPremFeature('all'):
            return HttpResponse(json.dumps({
                'status': 0,
                'error': 'Premium feature required'
            }), content_type='application/json', status=403)
        
        data = json.loads(request.body)
        ip_address = data.get('ip_address', '').strip()
        
        if not ip_address:
            return HttpResponse(json.dumps({
                'status': 0,
                'error': 'IP address is required'
            }), content_type='application/json', status=400)
        
        # Validate IP address format and check for private/reserved ranges
        import re
        import ipaddress
        ip_pattern = r'^(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)$'
        if not re.match(ip_pattern, ip_address):
            return HttpResponse(json.dumps({
                'status': 0,
                'error': 'Invalid IP address format'
            }), content_type='application/json', status=400)
        
        # Check for private/reserved IP ranges to prevent self-blocking
        try:
            ip_obj = ipaddress.ip_address(ip_address)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                return HttpResponse(json.dumps({
                    'status': 0,
                    'error': 'Cannot block private, loopback, link-local, or reserved IP addresses'
                }), content_type='application/json', status=400)
            
            # Additional check for common problematic ranges
            if (ip_address.startswith('127.') or  # Loopback
                ip_address.startswith('169.254.') or  # Link-local
                ip_address.startswith('224.') or  # Multicast
                ip_address.startswith('255.') or  # Broadcast
                ip_address in ['0.0.0.0', '::1']):  # Invalid/loopback
                return HttpResponse(json.dumps({
                    'status': 0,
                    'error': 'Cannot block system or reserved IP addresses'
                }), content_type='application/json', status=400)
                
        except ValueError:
            return HttpResponse(json.dumps({
                'status': 0,
                'error': 'Invalid IP address'
            }), content_type='application/json', status=400)
        
        # Use firewalld (CSF has been discontinued)
        firewall_cmd = 'firewalld'
        try:
            # Verify firewalld is active using subprocess for better security
            import subprocess
            firewalld_check = subprocess.run(['systemctl', 'is-active', 'firewalld'], 
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
            if not (firewalld_check.returncode == 0 and 'active' in firewalld_check.stdout):
                return HttpResponse(json.dumps({
                    'status': 0,
                    'error': 'Firewalld is not active. Please enable firewalld service.'
                }), content_type='application/json', status=500)
        except subprocess.TimeoutExpired:
            return HttpResponse(json.dumps({
                'status': 0,
                'error': 'Timeout checking firewalld status'
            }), content_type='application/json', status=500)
        except Exception as e:
            return HttpResponse(json.dumps({
                'status': 0,
                'error': f'Cannot check firewalld status: {str(e)}'
            }), content_type='application/json', status=500)
        
        # Block the IP address using firewalld with subprocess for better security
        success = False
        error_message = ''
        
        try:
            # Use subprocess with explicit argument lists to prevent injection
            rich_rule = f'rule family=ipv4 source address={ip_address} drop'
            add_rule_cmd = ['firewall-cmd', '--permanent', '--add-rich-rule', rich_rule]
            
            # Execute the add rule command
            result = subprocess.run(add_rule_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
            if result.returncode == 0:
                # Reload firewall rules
                reload_cmd = ['firewall-cmd', '--reload']
                reload_result = subprocess.run(reload_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
                if reload_result.returncode == 0:
                    success = True
                else:
                    error_message = f'Failed to reload firewall rules: {reload_result.stderr}'
            else:
                error_message = f'Failed to add firewall rule: {result.stderr}'
        except subprocess.TimeoutExpired:
            error_message = 'Firewall command timed out'
        except Exception as e:
            error_message = f'Firewall command failed: {str(e)}'
        
        if success:
            # Log the action
            import plogical.CyberCPLogFileWriter as logging
            logging.CyberCPLogFileWriter.writeToFile(f'IP address {ip_address} blocked via CyberPanel dashboard by user {user_id}')
            
            return HttpResponse(json.dumps({
                'status': 1,
                'message': f'Successfully blocked IP address {ip_address}',
                'firewall': firewall_cmd
            }), content_type='application/json')
        else:
            return HttpResponse(json.dumps({
                'status': 0,
                'error': error_message or 'Failed to block IP address'
            }), content_type='application/json', status=500)
        
    except Exception as e:
        return HttpResponse(json.dumps({
            'status': 0,
            'error': f'Server error: {str(e)}'
        }), content_type='application/json', status=500)

@require_POST
def getSSHUserActivity(request):
    try:
        user_id = request.session.get('userID')
        if not user_id:
            return HttpResponse(json.dumps({'error': 'Not logged in'}), content_type='application/json', status=403)
        currentACL = ACLManager.loadedACL(user_id)
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'error': 'Admin only'}), content_type='application/json', status=403)
        data = json.loads(request.body.decode('utf-8'))
        user = data.get('user')
        tty = data.get('tty')
        login_ip = data.get('ip', '')
        if not user:
            return HttpResponse(json.dumps({'error': 'Missing user'}), content_type='application/json', status=400)
        if not is_safe_system_user(user):
            return HttpResponse(json.dumps({'error': 'Invalid user'}), content_type='application/json', status=400)
        try:
            account = pwd.getpwnam(user)
        except KeyError:
            return HttpResponse(json.dumps({'error': 'Unknown user'}), content_type='application/json', status=400)
        # Get processes for the user
        try:
            result = subprocess.run(
                ['ps', '-u', user, '-o', 'pid,ppid,tty,time,cmd', '--no-headers'],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding='utf-8',
                errors='replace',
                timeout=10,
                check=False,
            )
            ps_output = result.stdout if result.returncode == 0 else ''
        except (OSError, subprocess.SubprocessError):
            ps_output = ''
        processes = []
        pid_map = {}
        if ps_output:
            for line in ps_output.strip().split('\n'):
                parts = line.split(None, 4)
                if len(parts) == 5:
                    pid, ppid, tty_val, time_val, cmd = parts
                    if tty and tty not in tty_val:
                        continue
                    # Try to get CWD
                    cwd = ''
                    try:
                        if not pid.isdigit():
                            continue
                        cwd_path = f"/proc/{pid}/cwd"
                        if os.path.islink(cwd_path):
                            cwd = os.readlink(cwd_path)
                    except Exception:
                        cwd = ''
                    proc = {
                        'pid': pid,
                        'ppid': ppid,
                        'tty': tty_val,
                        'time': time_val,
                        'cmd': cmd,
                        'cwd': cwd
                    }
                    processes.append(proc)
                    pid_map[pid] = proc
        # Build process tree
        tree = []
        def build_tree(parent_pid, level=0):
            for proc in processes:
                if proc['ppid'] == parent_pid:
                    proc_copy = proc.copy()
                    proc_copy['level'] = level
                    tree.append(proc_copy)
                    build_tree(proc['pid'], level+1)
        build_tree('1', 0)  # Start from init
        # Find main shell process for history
        shell_history = []
        try:
            try:
                website = Websites.objects.get(externalApp=user)
                shell_home = f'/home/{website.domain}'
            except Exception:
                shell_home = account.pw_dir
        except Exception:
            shell_home = account.pw_dir
        history_file = ''
        for shell in ['.bash_history', '.zsh_history']:
            path = os.path.join(shell_home, shell)
            if os.path.exists(path):
                history_file = path
                break
        if history_file:
            try:
                with open(history_file, 'r') as f:
                    lines = f.readlines()
                    shell_history = [l.strip() for l in lines[-10:]]
            except Exception:
                shell_history = []
        # Disk usage
        disk_usage = ''
        if os.path.exists(shell_home):
            try:
                result = subprocess.run(
                    ['du', '-sh', '--', shell_home],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding='utf-8',
                    errors='replace',
                    timeout=15,
                    check=False,
                )
                du_out = result.stdout if result.returncode == 0 else ''
                disk_usage = du_out.strip().split('\t')[0] if du_out else ''
            except (OSError, subprocess.SubprocessError):
                disk_usage = ''
        else:
            disk_usage = 'Home directory does not exist'
        # GeoIP details
        geoip = {}
        if login_ip and login_ip not in ['127.0.0.1', 'localhost']:
            try:
                normalized_ip = str(ipaddress.ip_address(login_ip))
                geo = requests.get(f'http://ip-api.com/json/{normalized_ip}?fields=status,message,country,regionName,city,isp,org,as,query', timeout=2).json()
                if geo.get('status') == 'success':
                    geoip = {
                        'country': geo.get('country'),
                        'region': geo.get('regionName'),
                        'city': geo.get('city'),
                        'isp': geo.get('isp'),
                        'org': geo.get('org'),
                        'as': geo.get('as'),
                        'ip': geo.get('query')
                    }
            except Exception:
                geoip = {}
        # Optionally, get 'w' output for more info
        try:
            result = subprocess.run(
                ['w', '-h', user],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding='utf-8',
                errors='replace',
                timeout=10,
                check=False,
            )
            w_output = result.stdout if result.returncode == 0 else ''
        except (OSError, subprocess.SubprocessError):
            w_output = ''
        w_lines = []
        if w_output:
            for line in w_output.strip().split('\n'):
                w_lines.append(line)
        return HttpResponse(json.dumps({
            'processes': processes,
            'process_tree': tree,
            'shell_history': shell_history,
            'disk_usage': disk_usage,
            'geoip': geoip,
            'w': w_lines
        }), content_type='application/json')
    except Exception as e:
        return HttpResponse(json.dumps({'error': str(e)}), content_type='application/json', status=500)

@csrf_exempt
@require_GET
def getTopProcesses(request):
    try:
        user_id = request.session.get('userID')
        if not user_id:
            return HttpResponse(json.dumps({'error': 'Not logged in'}), content_type='application/json', status=403)
        
        currentACL = ACLManager.loadedACL(user_id)
        if not currentACL.get('admin', 0):
            return HttpResponse(json.dumps({'error': 'Admin only'}), content_type='application/json', status=403)
        
        import subprocess
        import tempfile
        
        # Create a temporary file to capture top output
        with tempfile.NamedTemporaryFile(mode='w+', delete=False) as temp_file:
            temp_path = temp_file.name
        
        try:
            # Get top processes data
            with open(temp_path, "w") as outfile:
                subprocess.call("top -n1 -b", shell=True, stdout=outfile)
            
            with open(temp_path, 'r') as infile:
                data = infile.readlines()
            
            processes = []
            counter = 0
            
            for line in data:
                counter += 1
                if counter <= 7:  # Skip header lines
                    continue
                
                if len(processes) >= 10:  # Limit to top 10 processes
                    break
                
                points = line.split()
                points = [a for a in points if a != '']
                
                if len(points) >= 12:
                    process = {
                        'pid': points[0],
                        'user': points[1],
                        'cpu': points[8],
                        'memory': points[9],
                        'command': points[11]
                    }
                    processes.append(process)
            
            return HttpResponse(json.dumps({
                'status': 1,
                'processes': processes
            }), content_type='application/json')
            
        finally:
            # Clean up temporary file
            try:
                os.unlink(temp_path)
            except:
                pass
                
    except Exception as e:
        return HttpResponse(json.dumps({'error': str(e)}), content_type='application/json', status=500)

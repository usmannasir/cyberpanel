"""Whether a One-Click Backup plan has ended, as CyberPanel billing says.

An ended plan can be taken off the server on the One-Click Backups page.
Nothing is removed on a guess: only the plain answer "suspended" or
"inactive" counts as ended, and every doubt counts as not known.
"""
import json

STATS_URL = 'https://platform.cyberpersons.com/Billing/GetBackupStats'

ACTIVE = 'active'
ENDED = 'ended'
UNKNOWN = 'unknown'

STILL_ACTIVE = 'This backup plan is still active. It can be removed from this server once the plan has ended.'
NOT_CHECKED = ('Could not check this plan with CyberPanel billing. Nothing was removed. '
               'Please try again later or contact support.')
NOT_FOUND = 'Backup plan not found.'


def plan_state(answer):
    """ACTIVE, ENDED or UNKNOWN from the decoded answer of the billing call."""
    try:
        if not isinstance(answer, dict) or answer.get('status') != 1 or answer.get('status') is True:
            return UNKNOWN
        state = answer['data']['account_info']['state']
    except (KeyError, TypeError):
        return UNKNOWN
    if state == 'active':
        return ACTIVE
    if state in ('suspended', 'inactive'):
        return ENDED
    return UNKNOWN


def ask_plan_state(subscription, sftp_user, server_ip, post=None):
    """Ask billing about one plan. Changes nothing there; never raises."""
    try:
        if post is None:
            import requests
            post = requests.post
        response = post(STATS_URL, headers={'Content-Type': 'application/json'},
                        data=json.dumps({'sub': subscription, 'sftpUser': sftp_user, 'serverIP': server_ip}),
                        timeout=30)
        if response.status_code != 200:
            return UNKNOWN
        return plan_state(response.json())
    except BaseException:
        return UNKNOWN


def is_plan_destination(config, sftp_user):
    """Whether a stored destination of that name is the plan's own (type SFTP), not a local folder of the same name."""
    try:
        config = json.loads(config)
        return config.get('type') == 'SFTP' and config.get('username', sftp_user) == sftp_user
    except (ValueError, TypeError, AttributeError):
        return False

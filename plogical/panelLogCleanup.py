"""Remove from the panel log what earlier releases wrote there about a WordPress installation.

Those lines hold every argument of the installation, the new WordPress
administrator's password among them. The installer no longer writes them;
an upgrade takes the old ones out of the log.
"""
import os
import subprocess

PANEL_LOG = '/home/cyberpanel/error-logs.txt'
ARGUMENT_LINES = (
    'installWordPress started with extraArgs: ',
    'DeployWordPress started with args: ',
)


def remove_logged_arguments(path=PANEL_LOG):
    """Take those lines out of the log; the rest, its owner and its mode stay. True when there were any."""
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    pattern = '|'.join(ARGUMENT_LINES)
    # The log can hold bytes of any kind: both programs treat it as such.
    environment = dict(os.environ, LC_ALL='C')
    found = subprocess.call(['grep', '-qaE', pattern, path], env=environment)
    if found == 1:
        return False
    if found != 0 or subprocess.call(['sed', '-i', '-E', '/%s/d' % pattern, path], env=environment) != 0:
        raise RuntimeError('%s could not be cleaned' % path)
    return True

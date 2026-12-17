"""WordPress Manager "LSCache" switch: the LiteSpeed Cache plugin's state and the commands that change it.

Kept free of Django so it can be unit tested on its own.
"""
import shlex

PLUGIN = 'litespeed-cache'


def _wp(vhuser, php_path, wp_path, arguments):
    return 'sudo -u %s %s -d error_reporting=0 /usr/bin/wp %s --skip-plugins --skip-themes --path=%s' % (
        shlex.quote(str(vhuser)), shlex.quote(str(php_path)), arguments, shlex.quote(str(wp_path)))


def lscache_status_command(vhuser, php_path, wp_path):
    return _wp(vhuser, php_path, wp_path, 'plugin status %s' % PLUGIN)


def lscache_active(status_output):
    """True when `wp plugin status` reports the plugin as active."""
    return 'Status: Active' in str(status_output or '')


def lscache_command(vhuser, php_path, wp_path, enable):
    """The wp-cli command behind the switch.

    Switching it on also installs the plugin when the site does not have it:
    sites created in September to December 2026 came without it. A copy that
    is already there is only activated, never replaced.
    """
    action = 'plugin install %s --activate' % PLUGIN if enable else 'plugin deactivate %s' % PLUGIN
    return _wp(vhuser, php_path, wp_path, action)

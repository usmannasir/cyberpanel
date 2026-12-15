"""WordPress Manager "WP Cron" tick box: reading and writing DISABLE_WP_CRON.

Kept free of Django so it can be unit tested on its own.
"""
import re
import shlex

# define( 'DISABLE_WP_CRON', true );  quotes, spacing and letter case vary.
_DEFINE = re.compile(
    r"""define\s*\(\s*['"]DISABLE_WP_CRON['"]\s*,\s*(?P<value>[^)]*?)\s*\)""",
    re.IGNORECASE)
_TRUE_VALUES = ('true', "'true'", '"true"', '1', "'1'", '"1"')


def _without_comments(text):
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith('//') or stripped.startswith('#'):
            continue
        lines.append(line)
    return '\n'.join(lines)


def wp_cron_disabled(config_text):
    """True when wp-config.php turns the built-in WordPress cron off."""
    if not config_text:
        return False
    found = None
    for match in _DEFINE.finditer(_without_comments(str(config_text))):
        if found is None:
            # PHP keeps the first define of a constant.
            found = match.group('value').strip().lower()
    return found in _TRUE_VALUES


def wp_cron_command(vhuser, php_path, wp_path, disable):
    """The wp-cli command that sets the tick box's value in wp-config.php."""
    value = 'true' if disable else 'false'
    return ('sudo -u %s %s -d error_reporting=0 /usr/bin/wp config set DISABLE_WP_CRON %s --raw '
            '--skip-plugins --skip-themes --path=%s' % (
                shlex.quote(str(vhuser)), shlex.quote(str(php_path)), value, shlex.quote(str(wp_path))))

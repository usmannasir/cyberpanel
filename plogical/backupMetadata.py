import os


def backup_includes_mail_domain(metadata, master_domain):
    expected_domain = 'mail.%s' % master_domain
    for child_domain in metadata.findall('ChildDomains/domain'):
        if child_domain.findtext('domain') == expected_domain:
            return True
    return False


def backup_uses_apache(vhost_conf, apache_conf):
    """Whether the website in a backup ran on Apache: its Apache file is there and its virtual host hands over to it."""
    if not os.path.exists(apache_conf):
        return False
    with open(vhost_conf, 'r', errors='replace') as vhost:
        return 'proxyApacheBackendSSL' in vhost.read()

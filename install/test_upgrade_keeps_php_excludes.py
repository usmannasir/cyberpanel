"""The upgrade keeps the packages an administrator keeps from LiteSpeed's updates.

Pre_Upgrade_Setup_Repository replaces /etc/yum.repos.d/litespeed.repo with the
official file, which dropped the administrator's exclude/excludepkgs lines: the
system update then replaced, for example, patched PHP builds with LiteSpeed's.
Kept as they were, the same lines stop the system update instead (dnf
best=True: the other packages of that PHP version need the kept one's newer
release). The real shell functions run here on files in a temporary directory.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'cyberpanel_upgrade.sh').read_text()

OFFICIAL = """[litespeed]
name=LiteSpeed Tech Repository for CentOS $releasever - $basearch
baseurl=http://rpms.litespeedtech.com/centos/$releasever/$basearch/
failovermethod=priority
enabled=1
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-litespeed

[litespeed-update]
name=LiteSpeed Tech Repository for CentOS $releasever - $basearch
baseurl=http://rpms.litespeedtech.com/centos/$releasever/update/$basearch/
enabled=1
gpgcheck=1

[litespeed-edge]
name=LiteSpeed Tech Repository for CentOS $releasever - $basearch
baseurl=http://rpms.litespeedtech.com/edge/centos/$releasever/$basearch/
enabled=0
gpgcheck=1
"""

# germany, 9 Dec 2026: the patched PHP builds of the 21 Oct security response.
GERMANY = OFFICIAL.replace('failovermethod=priority\n',
                           'failovermethod=priority\nexcludepkgs=lsphp74 lsphp74-opcache lsphp80 lsphp80-opcache lsphp81\n'
                           ).replace('[litespeed-update]\n',
                                     '[litespeed-update]\nexcludepkgs=lsphp74 lsphp74-opcache lsphp80 lsphp80-opcache lsphp81\n')


def functions():
    start = SOURCE.index('Remember_Kept_LiteSpeed_Packages() {')
    return SOURCE[start:SOURCE.index('\nPre_Upgrade_Setup_Repository() {', start)]


class KeptPackages(unittest.TestCase):
    def run_steps(self, before, after=OFFICIAL, dnf_conf='[main]\ngpgcheck=1\nbest=True\n'):
        """Remember on BEFORE, the file replaced by AFTER, restore, then the update's PHP excludes."""
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            repo, conf = work / 'litespeed.repo', work / 'dnf.conf'
            if before is not None:
                repo.write_text(before)
            conf.write_text(dnf_conf)
            (work / 'lsphp83-glob-bait').write_text('')  # an unquoted pattern would expand to this name
            script = (functions().replace('/etc/yum.repos.d/litespeed.repo', str(repo))
                      .replace('/etc/dnf/dnf.conf', str(conf)).replace('/etc/yum.conf', str(conf))
                      .replace('/var/log/cyberpanel_upgrade_debug.log', str(work / 'debug.log')))
            steps = '%s\nRemember_Kept_LiteSpeed_Packages\nrm -f %s\n' % (script, repo)
            if after is not None:
                steps += "cat > %s <<'OFFICIAL'\n%sOFFICIAL\n" % (repo, after)
            steps += 'Restore_Kept_LiteSpeed_Packages\nKept_PHP_Version_Excludes\nprintf "%s\\n" "${Kept_PHP_Excludes[@]}"\n'
            result = subprocess.run(['bash', '-c', steps], cwd=directory, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, universal_newlines=True)
            self.assertEqual(0, result.returncode, result.stdout)
            log = work / 'debug.log'
            return ([line for line in result.stdout.splitlines() if line.startswith('--exclude=')],
                    repo.read_text() if repo.exists() else None, log.read_text() if log.exists() else '')

    def test_germany_excludes_go_into_every_section_of_the_new_file(self):
        excludes, repo, log = self.run_steps(GERMANY)
        kept = 'excludepkgs=lsphp74 lsphp74-opcache lsphp80 lsphp80-opcache lsphp81'
        sections = repo.split('\n[')
        self.assertEqual(3, len(sections))
        for section in sections:
            self.assertEqual(1, section.count(kept), section)
            self.assertTrue(section.lstrip('[').split('\n')[1] == kept, section)
        self.assertEqual(OFFICIAL, repo.replace(kept + '\n', ''))
        self.assertEqual(['--exclude=lsphp74', '--exclude=lsphp74-*', '--exclude=lsphp80', '--exclude=lsphp80-*',
                          '--exclude=lsphp81', '--exclude=lsphp81-*'], excludes)
        self.assertIn('stay excluded in litespeed.repo: lsphp74 lsphp74-opcache lsphp80 lsphp80-opcache lsphp81', log)
        self.assertIn('PHP lsphp81 left as it is', log)

    def test_without_kept_packages_nothing_changes(self):
        excludes, repo, log = self.run_steps(OFFICIAL)
        self.assertEqual(OFFICIAL, repo)
        self.assertEqual([], excludes)
        self.assertEqual('', log)
        excludes, repo, _ = self.run_steps(None)  # no litespeed.repo before the upgrade
        self.assertEqual(OFFICIAL, repo)
        self.assertEqual([], excludes)

    def test_comma_lists_exclude_key_and_patterns(self):
        before = OFFICIAL.replace('[litespeed]\n', '[litespeed]\nexclude=lsphp83*, openlitespeed,lsphp82-common\n')
        excludes, repo, _ = self.run_steps(before)
        self.assertEqual(3, repo.count('excludepkgs=lsphp82-common lsphp83* openlitespeed\n'))
        self.assertEqual(['--exclude=lsphp82', '--exclude=lsphp82-*', '--exclude=lsphp83', '--exclude=lsphp83-*'],
                         excludes)

    def test_a_php_package_excluded_for_dnf_as_a_whole_counts_too(self):
        excludes, repo, _ = self.run_steps(OFFICIAL, dnf_conf='[main]\nbest=True\nexclude=lsphp80-opcache kernel*\n')
        self.assertEqual(OFFICIAL, repo)
        self.assertEqual(['--exclude=lsphp80', '--exclude=lsphp80-*'], excludes)

    def test_new_file_with_its_own_excludes_is_left_and_the_packages_named(self):
        official = OFFICIAL.replace('enabled=0\n', 'enabled=0\nexcludepkgs=lsphp99\n')
        excludes, repo, log = self.run_steps(GERMANY, after=official)
        self.assertEqual(official, repo)
        self.assertIn('WARNING: the new litespeed.repo has exclude lines of its own', log)
        self.assertEqual(6, len(excludes))  # the system update still leaves the kept PHP versions out

    def test_download_failed_no_file(self):
        excludes, repo, _ = self.run_steps(GERMANY, after=None)
        self.assertIsNone(repo)
        self.assertEqual(6, len(excludes))

    def test_steps_in_the_repository_setup(self):
        start = SOURCE.index('\nPre_Upgrade_Setup_Repository() {')
        body = SOURCE[start:SOURCE.index('\nelif [[ "$Server_OS" = "Ubuntu" ]] ; then', start)]
        self.assertLess(body.index('Remember_Kept_LiteSpeed_Packages'), body.index('rm -f /etc/yum.repos.d/litespeed.repo'))
        self.assertLess(body.index('curl -o /etc/yum.repos.d/litespeed.repo https://cyberpanel.sh/litespeed/litespeed.repo'),
                        body.index('Restore_Kept_LiteSpeed_Packages'))
        self.assertLess(body.index('Restore_Kept_LiteSpeed_Packages'), body.index('yum clean all'))
        self.assertLess(body.index('Kept_PHP_Version_Excludes'), body.index('yum update -y'))
        updates = [line for line in body.splitlines() if 'yum update -y' in line]
        self.assertEqual(2, len(updates))
        for line in updates:
            self.assertIn('"${OLS_RPM_EXCLUDES[@]}" "${Kept_PHP_Excludes[@]}"', line)


if __name__ == '__main__':
    unittest.main()

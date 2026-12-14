"""Attaching a Git repository: refused folders, failed clones, kept content.

The commands run against a stand-in for the site's files; nothing is cloned.
"""
from pathlib import Path
import shlex
import unittest

from plogical.gitAttach import (
    attach_repository,
    clone_reported_success,
    kept_copy_path,
    override_refusal,
    repository_is_usable,
    temporary_clone_path,
)


URL = 'git@git.example.com:team/project.git'
FOLDER = '/home/example.com/public_html'
STAMP = '20261214-101500'
KEPT = FOLDER + '.pre-git-' + STAMP
TEMPORARY = FOLDER + '.git-clone-' + STAMP


class Site(object):
    """The site's folders, and the commands the attach ran on them."""

    def __init__(self):
        self.paths = {}
        self.commands = []
        self.clone_error = None
        self.clone_is_repository = True
        self.may_change_group = True
        self.fail_move_to = None

    def folder(self, path, content='website files', group='nobody', mode='750'):
        self.paths[path] = {'content': content, 'repository': False, 'group': group, 'mode': mode}

    def run(self, command):
        self.commands.append(command)
        words = shlex.split(command)

        if words[:2] == ['git', 'clone']:
            target = words[3]
            if self.clone_error:
                return 0, "Cloning into '%s'...\n%s\n" % (target, self.clone_error)
            if self.paths.get(target, {}).get('content'):
                return 0, "fatal: destination path '%s' already exists and is not an empty directory.\n" % target
            self.paths[target] = {'content': 'repository files', 'repository': self.clone_is_repository,
                                  'group': 'siteuser', 'mode': '755'}
            return 1, "Cloning into '%s'...\n" % target

        if words[0] == 'git' and words[3:] == ['rev-parse', '--git-dir']:
            if self.paths.get(words[2], {}).get('repository'):
                return 1, '.git\n'
            return 0, 'fatal: not a git repository (or any of the parent directories): .git\n'

        if words[0] == 'test':
            return (1 if words[1] == '-e' and words[2] in self.paths else 0), ''

        if words[:3] == ['mv', '-T', '--']:
            source, target = words[3], words[4]
            if target == self.fail_move_to or source not in self.paths or target in self.paths:
                return 0, "mv: cannot move '%s' to '%s': Permission denied\n" % (source, target)
            self.paths[target] = self.paths.pop(source)
            return 1, ''

        if words[:3] == ['rm', '-rf', '--']:
            self.paths.pop(words[3], None)
            return 1, ''

        if words[0] in ('chgrp', 'chmod'):
            reference = words[1].split('=', 1)[1]
            if words[0] == 'chgrp':
                if not self.may_change_group:
                    return 0, 'chgrp: changing group: Operation not permitted\n'
                self.paths[words[2]]['group'] = self.paths[reference]['group']
            else:
                self.paths[words[2]]['mode'] = self.paths[reference]['mode']
            return 1, ''

        raise AssertionError('unexpected command: %s' % command)

    def attach(self, override, folder=FOLDER):
        return attach_repository(folder, URL, override, self.run, stamp=STAMP)

    def ran(self, start):
        return [command for command in self.commands if command.startswith(start)]


class OverrideRefusalTests(unittest.TestCase):
    ROOTS = ['/home/example.com/public_html', '/home/example.com/blog.example.com']

    def test_website_folders_may_be_replaced(self):
        for folder in ('/home/example.com/public_html',
                       '/home/example.com/public_html/',
                       '/home/example.com/public_html/app',
                       '/home/example.com/blog.example.com'):
            with self.subTest(folder=folder):
                self.assertEqual('', override_refusal(folder, 'example.com', self.ROOTS))

    def test_other_folders_are_refused(self):
        for folder in ('/home/example.com',
                       '/home/example.com/',
                       '/home/vmail/example.com',
                       '/var/lib/mysql/exam_wp',
                       '/home/other.example/public_html',
                       '/home/example.com/public_html/../../other.example/public_html',
                       '/home/example.com/public_html_old',
                       '/home/example.com/logs',
                       'public_html',
                       '',
                       None):
            with self.subTest(folder=folder):
                self.assertTrue(override_refusal(folder, 'example.com', self.ROOTS))

    def test_a_document_root_outside_the_sites_home_does_not_count(self):
        for roots in (['/home/example.com'], ['/home/vmail/example.com'], ['/'], ['/home'], [None], []):
            with self.subTest(roots=roots):
                self.assertTrue(override_refusal('/home/example.com', 'example.com', roots))
                self.assertTrue(override_refusal('/home/vmail/example.com', 'example.com', roots))

    def test_the_site_must_be_named(self):
        self.assertTrue(override_refusal('/home/public_html', '', ['/home/public_html']))

    def test_the_refusal_says_what_is_allowed(self):
        message = override_refusal('/home/example.com', 'example.com', self.ROOTS)
        self.assertIn('/home/example.com/public_html', message)
        self.assertIn('left as it is', message)


class CloneOutcomeTests(unittest.TestCase):
    def test_clone_needs_status_zero_and_no_fatal_line(self):
        self.assertTrue(clone_reported_success(1, "Cloning into 'x'...\n"))
        self.assertFalse(clone_reported_success(0, "Cloning into 'x'...\n"))
        self.assertFalse(clone_reported_success(1, "fatal: Could not read from remote repository.\n"))
        self.assertFalse(clone_reported_success(1, "git@host: Permission denied (publickey).\nfatal: x\n"))

    def test_repository_check_reads_the_git_directory(self):
        self.assertTrue(repository_is_usable(1, '.git\n'))
        self.assertTrue(repository_is_usable(1, '/home/example.com/public_html/.git'))
        self.assertFalse(repository_is_usable(0, 'fatal: not a git repository'))
        self.assertFalse(repository_is_usable(1, ''))
        self.assertFalse(repository_is_usable(1, 'fatal: not a git repository'))

    def test_names_of_the_kept_and_temporary_folders(self):
        self.assertEqual(KEPT, kept_copy_path(FOLDER + '/', STAMP))
        self.assertEqual(TEMPORARY, temporary_clone_path(FOLDER, STAMP))


class ReplaceContentTests(unittest.TestCase):
    def setUp(self):
        self.site = Site()
        self.site.folder(FOLDER)

    def test_previous_content_is_kept_under_a_dated_name(self):
        result = self.site.attach(override=True)

        self.assertEqual(1, result['status'])
        self.assertEqual(KEPT, result['kept'])
        self.assertIn(KEPT, result['message'])
        self.assertEqual('website files', self.site.paths[KEPT]['content'])
        self.assertEqual('repository files', self.site.paths[FOLDER]['content'])
        self.assertNotIn(TEMPORARY, self.site.paths)
        # Nothing is ever deleted when the clone works.
        self.assertEqual([], self.site.ran('rm '))
        # The clone is made beside the folder, before the folder is touched.
        clone = self.site.commands.index('git clone %s %s' % (URL, TEMPORARY))
        move = self.site.commands.index('mv -T -- %s %s' % (FOLDER, KEPT))
        self.assertLess(clone, move)

    def test_group_and_mode_follow_the_replaced_folder_when_the_user_may_set_them(self):
        self.site.attach(override=True)
        self.assertEqual(('nobody', '750'), (self.site.paths[FOLDER]['group'], self.site.paths[FOLDER]['mode']))

    def test_mode_is_not_copied_without_the_group(self):
        self.site.may_change_group = False
        result = self.site.attach(override=True)
        self.assertEqual(1, result['status'])
        self.assertEqual(('siteuser', '755'), (self.site.paths[FOLDER]['group'], self.site.paths[FOLDER]['mode']))
        self.assertEqual([], self.site.ran('chmod'))

    def test_failed_clone_leaves_the_folder_untouched(self):
        self.site.clone_error = 'git@git.example.com: Permission denied (publickey).\n' \
                                'fatal: Could not read from remote repository.'
        before = dict(self.site.paths[FOLDER])

        result = self.site.attach(override=True)

        self.assertEqual(0, result['status'])
        self.assertIn('fatal: Could not read from remote repository.', result['error'])
        self.assertIn('left as it is', result['error'])
        self.assertIn('Permission denied', result['output'])
        self.assertEqual({FOLDER: before}, self.site.paths)
        self.assertEqual([], self.site.ran('mv '))
        self.assertEqual(['rm -rf -- %s' % TEMPORARY], self.site.ran('rm '))

    def test_clone_that_is_not_a_repository_leaves_the_folder_untouched(self):
        self.site.clone_is_repository = False
        result = self.site.attach(override=True)
        self.assertEqual(0, result['status'])
        self.assertEqual([FOLDER], list(self.site.paths))
        self.assertEqual('website files', self.site.paths[FOLDER]['content'])

    def test_folder_that_cannot_be_set_aside_stays(self):
        self.site.fail_move_to = KEPT
        result = self.site.attach(override=True)
        self.assertEqual(0, result['status'])
        self.assertIn('Nothing was changed', result['error'])
        self.assertEqual([FOLDER], list(self.site.paths))
        self.assertEqual('website files', self.site.paths[FOLDER]['content'])

    def test_previous_content_returns_when_the_clone_cannot_be_put_in_place(self):
        self.site.fail_move_to = FOLDER
        site = self.site
        real_run = site.run

        def run(command):
            # Only the clone's move into place fails; moving the content back works.
            if command == 'mv -T -- %s %s' % (KEPT, FOLDER):
                site.fail_move_to = None
            return real_run(command)

        result = attach_repository(FOLDER, URL, True, run, stamp=STAMP)

        self.assertEqual(0, result['status'])
        self.assertIn('left as it is', result['error'])
        self.assertEqual([FOLDER], list(site.paths))
        self.assertEqual('website files', site.paths[FOLDER]['content'])

    def test_new_folder_needs_nothing_kept(self):
        site = Site()
        result = site.attach(override=True)
        self.assertEqual(1, result['status'])
        self.assertEqual('', result['kept'])
        self.assertEqual('', result['message'])
        self.assertEqual([FOLDER], list(site.paths))

    def test_leftover_names_stop_the_attach_before_anything_changes(self):
        for leftover in (KEPT, TEMPORARY):
            with self.subTest(leftover=leftover):
                site = Site()
                site.folder(FOLDER)
                site.folder(leftover, content='from an earlier attempt')
                result = site.attach(override=True)
                self.assertEqual(0, result['status'])
                self.assertIn('already exists', result['error'])
                self.assertEqual([], site.ran('git '))
                self.assertEqual('website files', site.paths[FOLDER]['content'])
                self.assertEqual('from an earlier attempt', site.paths[leftover]['content'])


class KeepContentTests(unittest.TestCase):
    def test_non_empty_folder_is_refused_by_git_and_reported_as_a_failure(self):
        site = Site()
        site.folder(FOLDER)
        result = site.attach(override=False)
        self.assertEqual(0, result['status'])
        self.assertIn('already exists and is not an empty directory', result['error'])
        self.assertEqual('website files', site.paths[FOLDER]['content'])
        self.assertEqual(['git clone %s %s' % (URL, FOLDER)], site.commands)

    def test_unreachable_repository_is_a_failure(self):
        site = Site()
        site.clone_error = 'fatal: Could not read from remote repository.'
        result = site.attach(override=False)
        self.assertEqual(0, result['status'])
        self.assertEqual('Failed to clone: fatal: Could not read from remote repository.', result['error'])
        self.assertEqual({}, site.paths)

    def test_clone_into_an_empty_or_new_folder_succeeds(self):
        site = Site()
        site.folder(FOLDER, content='')
        result = site.attach(override=False)
        self.assertEqual(1, result['status'])
        self.assertEqual('', result['kept'])
        self.assertEqual([], site.ran('mv ') + site.ran('rm '))

    def test_clone_that_is_not_a_repository_is_a_failure(self):
        site = Site()
        site.clone_is_repository = False
        self.assertEqual(0, site.attach(override=False)['status'])


class GitAttachPageTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]
    SCRIPTS = (
        'static/websiteFunctions/websiteFunctions.js',
        'websiteFunctions/static/websiteFunctions/websiteFunctions.js',
        'websiteFunctions/static/js/websiteFunctions.js',
    )

    def attach_function(self, relative):
        text = (self.ROOT / relative).read_text(encoding='utf-8')
        start = text.index('$scope.attachRepoGIT = function () {')
        return text[start:text.index('$scope.removeTracking = function () {', start)]

    def test_checkbox_says_what_happens_to_the_current_content(self):
        page = (self.ROOT / 'websiteFunctions/templates/websiteFunctions/manageGIT.html').read_text(encoding='utf-8')
        self.assertNotIn('Override Data', page)
        self.assertEqual(2, page.count(
            'Replace existing folder content (the current content is kept as '
            '&lt;folder&gt;.pre-git-&lt;date&gt;)'))

    def test_every_copy_of_the_script_asks_before_replacing(self):
        blocks = [self.attach_function(relative) for relative in self.SCRIPTS]
        self.assertEqual(1, len(set(blocks)))
        block = blocks[0]
        self.assertIn('if ($scope.overrideData) {', block)
        self.assertIn("window.confirm('Replace the content of ' + attachFolder", block)
        self.assertIn(".pre-git-<date>.'", block)
        self.assertLess(block.index('window.confirm'), block.index('$http.post'))
        self.assertIn('response.data.message ? response.data.message', block)

    def test_request_handler_uses_the_tested_decisions(self):
        source = (self.ROOT / 'websiteFunctions/website.py').read_text(encoding='utf-8')
        start = source.index('    def attachRepoGIT(self, userID=None, data=None):')
        handler = source[start:source.index('    def removeTracking(self, userID=None, data=None):', start)]
        self.assertIn('override_refusal(self.folder, self.masterDomain, documentRoots)', handler)
        self.assertIn('attach_repository(', handler)
        self.assertNotIn('rm -rf', handler)


if __name__ == '__main__':
    unittest.main()

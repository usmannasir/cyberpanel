"""Starting an e-mail job: the template name becomes part of a file name, so it must be a name a template can have."""
import ast
import json
from pathlib import Path
import re
from types import SimpleNamespace as NS
import unittest
from unittest import mock

SOURCE = Path(__file__).parent / 'emailMarketingManager.py'
DENIED = object()


def start(name):
    tree = ast.parse(SOURCE.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'EmailMarketingManager')
    node = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'startEmailJob')
    acl = mock.Mock()
    acl.CheckRegEx.side_effect = lambda pattern, value: 1 if re.match(pattern, value) else 0
    acl.loadErrorJson.return_value = DENIED
    acl.loadedACL.return_value = {'admin': 1}
    job, templates = mock.Mock(), mock.Mock()
    scope = {'json': json, 'Administrator': mock.Mock(), 'ACLManager': acl, 'EmailTemplate': templates, 'EM': job,
             'time': mock.Mock(), 'HttpResponse': lambda text: json.loads(text)}
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'start-job', 'exec'), scope)
    body = json.dumps({'selectedTemplate': name, 'listName': 'customers', 'host': 'localhost'})
    return scope['startEmailJob'](NS(request=NS(session={'userID': 7}, body=body))), job, templates


class TemplateNameTests(unittest.TestCase):
    def test_an_ordinary_name_starts_the_job_with_its_status_file_in_the_panel_folder(self):
        result, job, templates = start('Welcome2027')
        self.assertEqual({'status': 1, 'tempStatusPath': '/home/cyberpanel/Welcome2027_pendingJob'}, result)
        self.assertEqual('/home/cyberpanel/Welcome2027_pendingJob', job.call_args[0][1]['tempStatusPath'])
        job.return_value.start.assert_called_once()

    def test_a_name_that_could_leave_the_folder_is_refused_before_anything_is_looked_up(self):
        for name in ('../../tmp/x', 'a/b', '..', '.hidden', '', 'name\u0000', '/etc/cron.d/x', 'a\\b', 12, None, ['a']):
            result, job, templates = start(name)
            self.assertIs(DENIED, result, repr(name))
            job.assert_not_called()
            templates.objects.get.assert_not_called()

    def test_the_rule_is_the_one_a_template_is_saved_under(self):
        text = SOURCE.read_text()
        self.assertEqual(2, text.count("[\\w\\d\\s]+$'"))


if __name__ == '__main__':
    unittest.main()

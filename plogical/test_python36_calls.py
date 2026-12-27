"""AlmaLinux 8, Rocky Linux 8 and CloudLinux 8 panels run Python 3.6: no program file may need a newer one.

Extracting an archive in the File Manager and the package disk quotas failed
there with "unexpected keyword argument 'text'".
"""
import ast
import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent
SKIPPED = {'.git', '.support-work', 'node_modules', 'static', 'tests', 'docs', 'public', '__pycache__'}
RUN = {'run', 'Popen', 'call', 'check_call', 'check_output'}
NEWER_KEYWORDS = {'text': RUN, 'capture_output': RUN, 'missing_ok': {'unlink'}, 'dirs_exist_ok': {'copytree'}}
NEWER_NAMES = {('shlex', 'join'), ('asyncio', 'run'), ('asyncio', 'create_task'), ('asyncio', 'get_running_loop'),
               ('asyncio', 'to_thread'), ('contextlib', 'nullcontext'), ('math', 'prod'),
               ('time', 'time_ns'), ('time', 'monotonic_ns')}
NEWER_MODULES = {'dataclasses', 'contextvars', 'importlib.metadata', 'importlib.resources', 'zoneinfo', 'tomllib', 'graphlib'}
NEWER_METHODS = {'removeprefix', 'removesuffix', 'fromisoformat'}
# These two ask first whether the function exists.
CHECKED = {'plogical/isoTime.py', 'plogical/gdriveConfig.py'}


def problems(source, name='<text>'):
    found = []
    for node in ast.walk(ast.parse(source, name)):
        line = getattr(node, 'lineno', 0)
        if isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', None)
            for keyword in node.keywords:
                if called in NEWER_KEYWORDS.get(keyword.arg, ()):
                    found.append((line, '%s(%s=)' % (called, keyword.arg)))
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and (node.value.id, node.attr) in NEWER_NAMES:
                found.append((line, '%s.%s' % (node.value.id, node.attr)))
            elif node.attr in NEWER_METHODS and name not in CHECKED:
                found.append((line, '.' + node.attr))
        elif isinstance(node, ast.ImportFrom):
            if node.module in NEWER_MODULES or (node.module == '__future__' and any(a.name == 'annotations' for a in node.names)):
                found.append((line, 'from %s import' % node.module))
        elif isinstance(node, ast.Import):
            found.extend((line, 'import ' + a.name) for a in node.names if a.name in NEWER_MODULES)
        elif type(node).__name__ in ('NamedExpr', 'Match'):
            found.append((line, type(node).__name__))
    return found


class Python36Tests(unittest.TestCase):
    def test_the_check_sees_what_it_should(self):
        for source in ("subprocess.run(['x'], text=True)", "subprocess.check_output(['x'], capture_output=True)",
                       "path.unlink(missing_ok=True)", "shlex.join(['a'])", "import dataclasses",
                       "from __future__ import annotations", "value.removeprefix('a')"):
            with self.subTest(source=source):
                self.assertEqual(1, len(problems(source)))
        for source in ("subprocess.run(['x'], universal_newlines=True)", "render(text=True)", "path.unlink()"):
            self.assertEqual([], problems(source))

    def test_no_program_file_needs_a_newer_python(self):
        found, read = [], 0
        for folder, folders, files in os.walk(str(ROOT)):
            folders[:] = [name for name in folders if name not in SKIPPED]
            for name in files:
                # Acceptance scripts are run by hand on test servers, not by the panel.
                if (not name.endswith('.py') or name.startswith('test_') or name == 'tests.py'
                        or name.endswith('acceptance.py')):
                    continue
                path = Path(folder) / name
                relative = str(path.relative_to(ROOT))
                read += 1
                found.extend('%s:%s %s' % ((relative,) + item)
                             for item in problems(path.read_text(encoding='utf-8', errors='replace'), relative))
        self.assertGreater(read, 200)
        self.assertEqual([], found)


if __name__ == '__main__':
    unittest.main()

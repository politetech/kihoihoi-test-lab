import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from runner import unpack, validate_result


class RunnerTests(unittest.TestCase):
    def test_rejects_zero_skipped_failed_or_invalid_results(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'result.json'
            for value in (
                {'tests': 0, 'failures': 0, 'skipped': 0},
                {'tests': 2, 'failures': 1, 'skipped': 0},
                {'tests': 2, 'failures': 0, 'skipped': 1},
                {'tests': True, 'failures': 0, 'skipped': 0},
                {'tests': 1},
            ):
                path.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    validate_result(path)
            path.write_text('{"tests": 3, "failures": 0, "skipped": 0}')
            validate_result(path)

    def test_rejects_archive_traversal_and_symlinks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / 'bundle.zip'
            for name in ('../escape', '/absolute'):
                with zipfile.ZipFile(archive, 'w') as bundle:
                    bundle.writestr(name, 'blocked')
                with self.assertRaises(ValueError):
                    unpack(archive, root / 'output')
            with zipfile.ZipFile(archive, 'w') as bundle:
                link = zipfile.ZipInfo('link')
                link.external_attr = 0o120777 << 16
                bundle.writestr(link, '../escape')
            with self.assertRaises(ValueError):
                unpack(archive, root / 'output')

    def test_requires_entrypoint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with zipfile.ZipFile(root / 'bundle.zip', 'w') as bundle:
                bundle.writestr('readme.txt', 'no executable')
            with self.assertRaises(ValueError):
                unpack(root / 'bundle.zip', root / 'output')


if __name__ == '__main__':
    unittest.main()

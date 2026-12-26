"""save.sh against a real local remote, with other jobs pushing at the same time."""
import concurrent.futures
import json
import os
import shutil
import subprocess
import tempfile
import unittest

SAVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'save.sh')
ENV = dict(os.environ, GITHUB_REF_NAME='main', SAVE_WAIT='1', GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t',
           GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t')


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.remote = f'{self.dir}/remote'
        self.git('.', 'init', '-q', '--bare', self.remote)
        first = self.clone('first')
        self.write(first, 'state.json', json.dumps({'a': 1, 'b': 1}, indent=1))
        self.write(first, 'old.txt', 'x')
        self.git(first, 'add', '-A')
        self.git(first, 'commit', '-qm', 'start')
        self.git(first, 'push', '-q', 'origin', 'HEAD:main')
        self.git(self.remote, 'symbolic-ref', 'HEAD', 'refs/heads/main')

    def git(self, where, *args):
        return subprocess.run(['git', *args], cwd=where if where != '.' else self.dir, env=ENV, check=True,
                              capture_output=True, text=True).stdout

    def clone(self, name):
        subprocess.run(['git', 'clone', '-q', '--depth', '1', f'file://{self.remote}', name], cwd=self.dir, env=ENV, capture_output=True)
        return f'{self.dir}/{name}'

    def write(self, repo, name, text):
        with open(f'{repo}/{name}', 'w') as f:
            f.write(text)

    def save(self, repo, name=None, text=None):
        if name:
            self.write(repo, name, text)
            self.git(repo, 'add', '-A')
        return subprocess.run(['bash', SAVE, 'chore: x'], cwd=repo, env=ENV, capture_output=True, text=True)

    def saved(self, name):
        return self.git(self.remote, 'show', f'main:{name}')

    def test_nothing_to_save(self):
        r = self.save(self.clone('a'))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'Nothing to save.'))

    def test_eight_at_once_all_land(self):
        repos = [self.clone(f'r{i}') for i in range(8)]
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda i: self.save(repos[i], f'f{i}.txt', str(i)), range(8)))
        self.assertEqual([r.returncode for r in results], [0] * 8, [r.stdout + r.stderr for r in results])
        for i in range(8):
            self.assertEqual(self.saved(f'f{i}.txt'), str(i))

    def test_same_lines_changed_the_later_run_wins_and_nothing_is_lost(self):
        a, b = self.clone('a'), self.clone('b')
        self.save(a, 'state.json', json.dumps({'a': 2, 'b': 1}, indent=1))
        r = self.save(b, 'state.json', json.dumps({'a': 3, 'b': 1}, indent=1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.saved('state.json'))['a'], 3)

    def test_json_stays_json(self):
        a, b = self.clone('a'), self.clone('b')
        self.save(a, 'state.json', '{\n "z": 0,\n "a": 1\n}')
        self.save(b, 'state.json', '{\n "a": 1,\n "b": 1,\n "c": 9,\n "d": 9\n}')
        json.loads(self.saved('state.json'))

    def test_unstaged_leftovers_do_not_matter(self):
        a, b = self.clone('a'), self.clone('b')
        self.save(a, 'new.txt', '1')
        self.write(b, 'mine.txt', '2')
        self.git(b, 'add', 'mine.txt')
        self.write(b, 'old.txt', 'left over')
        self.assertEqual(self.save(b).returncode, 0)
        self.assertEqual((self.saved('mine.txt'), self.saved('old.txt')), ('2', 'x'))

    def test_an_unsolvable_conflict_fails_loudly(self):
        a, b = self.clone('a'), self.clone('b')
        os.remove(f'{a}/old.txt')
        self.git(a, 'add', '-A')
        self.assertEqual(self.save(a).returncode, 0)
        with open(f'{b}/old.txt', 'w') as f:
            f.write('changed')
        self.git(b, 'add', '-A')
        env = dict(ENV, SAVE_WAIT='0')
        r = subprocess.run(['bash', SAVE, 'x'], cwd=b, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn('::error::', r.stdout)


if __name__ == '__main__':
    unittest.main()

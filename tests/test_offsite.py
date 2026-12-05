"""Off-machine backup script against a local folder as the rclone remote."""
import os, pathlib, shutil, subprocess, tempfile, time, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('age') and shutil.which('rclone'), 'needs age and rclone')
class Offsite(unittest.TestCase):
    def test_uploads_only_ciphertext_and_expires_old_copies(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            key, remote, dump, env = d / 'key', d / 'remote', d / 'benchmark-1.dump', d / 'env'
            subprocess.run(['age-keygen', '-o', str(key)], check=True, capture_output=True)
            recipient = subprocess.run(['age-keygen', '-y', str(key)], check=True, capture_output=True, text=True).stdout.strip()
            dump.write_text('SECRET-DUMP'), env.write_text('SECRET-ENV'), remote.mkdir()
            old, other = remote / 'ovb-benchmark-0.dump.age', remote / 'unrelated.txt'
            nested = remote / 'keep' / 'ovb-benchmark-0.dump.age'  # expiry must not reach into subfolders
            nested.parent.mkdir()
            for path in (old, other, nested):
                path.write_text('x')
                os.utime(path, (time.time() - 90 * 86400,) * 2)
            subprocess.run(['sh', str(ROOT / 'scripts/offsite.sh'), str(dump)], check=True, capture_output=True,
                           env={**os.environ, 'BACKUP_REMOTE': str(remote), 'BACKUP_AGE_RECIPIENT': recipient,
                                'ENV_FILE': str(env), 'RCLONE_CONFIG': str(d / 'rclone.conf')})
            self.assertEqual(sorted(p.name for p in remote.iterdir()),
                             ['keep', 'ovb-benchmark-1.dump.age', 'ovb-benchmark-1.env.age', 'unrelated.txt'])
            self.assertTrue(nested.exists())
            for root in ('ovb:', 'ovb:/', '/'):
                refused = subprocess.run(['sh', str(ROOT / 'scripts/offsite.sh'), str(dump)], capture_output=True, text=True,
                                         env={**os.environ, 'BACKUP_REMOTE': root, 'BACKUP_AGE_RECIPIENT': recipient})
                self.assertIn('must name a folder', refused.stderr, root)
                self.assertNotEqual(refused.returncode, 0)
            for name, plain in (('dump', b'SECRET-DUMP'), ('env', b'SECRET-ENV')):
                blob = remote / f'ovb-benchmark-1.{name}.age'
                self.assertNotIn(plain, blob.read_bytes())
                self.assertEqual(subprocess.run(['age', '-d', '-i', str(key), str(blob)], check=True, capture_output=True).stdout, plain)


if __name__ == '__main__':
    unittest.main()

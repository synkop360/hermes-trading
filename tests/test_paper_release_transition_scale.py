"""LAT-207: timed prepare_plan on a synthetic state of about 774 MB.

Opt-in because it needs a prebuilt database (about 80 s to generate):

    python tests/release_transition_scale.py build .test-tmp-lat207/scale.sqlite
    HERMES_LAT207_SCALE_DB=$PWD/.test-tmp-lat207/scale.sqlite TMPDIR=$PWD/.test-tmp-lat207 \\
        PYTHONPATH=$PWD/tests:$PWD uv run python -m unittest test_paper_release_transition_scale

Timings and peak RSS are printed as one JSON line for the docs/ report.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import resource
import sqlite3
import sys
import time
import unittest

from test_paper_release_transition import api


SCALE_DB = os.environ.get('HERMES_LAT207_SCALE_DB')
# The deadline is thirty seconds. Five runs of each scale test on the shared
# agent host (12 vCPU, load average about 4) gave 30 samples from 17.07 to
# 23.89 s, median 19.4 s (docs/LAT207_TRANSITION_PLAN_SCALE.md). Twenty-six
# seconds keeps 2.1 s above that maximum and four seconds (13 %) below 30 s.
PLAN_SECONDS = 26


def _rss_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024


@unittest.skipUnless(SCALE_DB, 'set HERMES_LAT207_SCALE_DB to a database built by release_transition_scale.py')
class ScaledPreparePlanTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from release_transition_fixtures import NativeTransitionFixture
        self.fixture = await NativeTransitionFixture.create(self)
        self.module = api()
        self.large = self.fixture.primary/'synthetic_history.sqlite'
        os.link(SCALE_DB, self.large)  # same bytes, no copy; reads are immutable

    def layout(self):
        f = self.fixture
        return self.module._layout(f.worker_root, f.supervisor_root, f.launch_file)

    async def test_prepare_plan_on_774_mb_state_is_bounded_with_margin(self):
        f = self.fixture; m = self.module; report = dict(rss_start_mb=_rss_mb())
        report['state_bytes'] = sum(p.stat().st_size for root in (f.worker_root, f.supervisor_root)
                                    for p in root.rglob('*') if p.is_file()) + f.launch_file.stat().st_size
        started = time.monotonic()
        with closing(sqlite3.connect(self.large.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
            m._database_hash(db)
        report['database_hash_large_s'] = round(time.monotonic()-started, 2)
        started = time.monotonic(); m._protected(self.layout())
        report['protected_pass_s'] = round(time.monotonic()-started, 2)
        report['rss_after_passes_mb'] = round(_rss_mb())
        started = time.monotonic()
        try:
            plan = m.prepare_plan(f.worker_root, f.supervisor_root, f.launch_file,
                                  release_plan=f.release_plan, expected_identity=f.expected_identity)
        except TimeoutError as error:
            plan = None; report['prepare_plan_error'] = str(error)
        report['prepare_plan_s'] = round(time.monotonic()-started, 2)
        report['rss_peak_mb'] = round(_rss_mb())
        print('LAT207 '+json.dumps(report, sort_keys=True), file=sys.stderr)
        self.assertIsNotNone(plan, report)
        self.assertLess(report['prepare_plan_s'], PLAN_SECONDS, report)
        self.assertIn('worker/adaptive_200/synthetic_history.sqlite', plan['protected'])


@unittest.skipUnless(SCALE_DB, 'set HERMES_LAT207_SCALE_DB to a database built by release_transition_scale.py')
class ScaledApplyTransitionTests(unittest.IsolatedAsyncioTestCase):
    """Measure the later _bounded operations (inspect, full apply) at 774 MB."""
    async def asyncSetUp(self):
        from release_transition_fixtures import NativeTransitionFixture
        import shutil
        self.fixture = await NativeTransitionFixture.create(self)
        self.module = api()
        # apply opens every database read-write: use a private copy, not a link.
        shutil.copyfile(SCALE_DB, self.fixture.primary/'synthetic_history.sqlite')

    def timed(self, report, name, call):
        started = time.monotonic()
        try: result = call(); report[name+'_status'] = result['status']
        except TimeoutError as error: report[name+'_error'] = str(error)
        report[name+'_s'] = round(time.monotonic()-started, 2)

    def finish(self, report, names):
        report['rss_peak_mb'] = round(_rss_mb())
        print('LAT207 '+json.dumps(report, sort_keys=True), file=sys.stderr)
        for name, status in names:
            self.assertEqual(report.get(name+'_status'), status, report)
            self.assertLess(report[name+'_s'], PLAN_SECONDS, report)

    async def test_full_closed_copy_inspect_and_apply_on_774_mb_state(self):
        f = self.fixture; m = self.module; report = dict(mode='full')
        options = dict(worker_root=f.worker_root, supervisor_root=f.supervisor_root,
                       launch_file=f.launch_file, audit_dir=f.audit_dir)
        plan = m.prepare_plan(f.worker_root, f.supervisor_root, f.launch_file,
                              release_plan=f.release_plan, expected_identity=f.expected_identity)
        self.timed(report, 'inspect', lambda: m.inspect_transition(plan, **options))
        self.timed(report, 'apply', lambda: m.apply_transition(
            plan, **options, apply=True, approval_ref='explicit-synthetic-test-approval'))
        # Measured limit (docs/LAT207_TRANSITION_PLAN_SCALE.md): the full rollback
        # copy of 774 MB plus two logical passes does not fit in thirty seconds.
        # It must refuse before publishing any intent and leave every input intact.
        stages = list(f.audit_dir.parent.glob('.'+f.audit_dir.name+'-prepare-*'))
        report['leftover_stage_bytes'] = sum(p.stat().st_size for d in stages for p in d.rglob('*') if p.is_file())
        self.assertIn('thirty seconds', report.get('apply_error', ''), report)
        self.assertFalse(f.audit_dir.exists())
        self.assertEqual(m._protected(m._layout(f.worker_root, f.supervisor_root, f.launch_file)), plan['protected'])
        self.finish(report, (('inspect', 'inspected'),))

    async def test_compact_volume_apply_and_replay_on_774_mb_state(self):
        """Production path: paper_cloud_install/update run inside the volume layout."""
        import shutil
        from hermes_trading.reflection_supervision import _hash
        f = self.fixture; m = self.module; report = dict(mode='compact')
        aux = f.worker_root/'.paper-cloud-cutover'; aux.mkdir()
        supervisor = aux/'supervisor'; shutil.copytree(f.supervisor_root, supervisor)
        launch = aux/'launch.json'; shutil.copyfile(f.launch_file, launch)
        (aux/'owner.json').write_text(json.dumps(dict(schema_version=1, purpose='paper_cloud_auxiliary_v1',
            worker_root=str(f.worker_root), policy_hash=_hash(f.policy), account_hash=_hash(f.account))))
        options = dict(worker_root=f.worker_root, supervisor_root=supervisor, launch_file=launch,
                       audit_dir=aux/'cloud-source')
        apply = lambda: m.apply_transition(plan, **options, apply=True, approval_ref='synthetic-compact-scale')
        with m.volume_cutover_layout(f.worker_root):
            started = time.monotonic()
            plan = m.prepare_plan(f.worker_root, supervisor, launch, release_plan=f.release_plan,
                                  expected_identity=f.expected_identity)
            report['prepare_s'] = round(time.monotonic()-started, 2)
            self.assertLess(report['prepare_s'], PLAN_SECONDS, report)
            self.timed(report, 'apply', apply)
            self.timed(report, 'replay', apply)
            self.timed(report, 'rollback', lambda: m.rollback_transition(
                plan, **options, apply=True, approval_ref='synthetic-compact-scale'))
        self.finish(report, (('apply', 'completed'), ('replay', 'completed'), ('rollback', 'rolled_back')))

def _legacy_database_hash(db, *, mask_binding=False):
    """Formula recorded in existing audits before LAT-207 (reference only)."""
    from hermes_trading.reflection_supervision import _hash, _json
    schema = list(db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name'))
    tables = {}
    for kind, name, _, _ in schema:
        if kind != 'table': continue
        rows = []
        for row in db.execute('SELECT * FROM "'+name.replace('"', '""')+'"'):
            row = list(row)
            if mask_binding and name == 'binding':
                body = json.loads(row[1]); body['release'] = '<release>'; row[1] = _json(body)
            rows.append(_hash([{'blob':v.hex()} if isinstance(v, bytes) else v for v in row]))
        tables[name] = sorted(rows)
    return _hash({'schema':schema, 'tables':tables})


class DatabaseHashCompatibilityTests(unittest.TestCase):
    def database(self):
        db = sqlite3.connect(':memory:'); self.addCleanup(db.close)
        db.executescript('''CREATE TABLE binding(id INTEGER PRIMARY KEY, payload TEXT);
            CREATE TABLE "zeta ""q"""(a, b, c); CREATE TABLE empty(x); CREATE TABLE "Été"(v);
            CREATE INDEX zi ON "zeta ""q"""(a); CREATE VIEW v AS SELECT 1;''')
        db.execute('INSERT INTO binding VALUES (1, ?)', (json.dumps({'release':'x', 'account':'é'}),))
        db.executemany('INSERT INTO "zeta ""q""" VALUES (?,?,?)', [
            (1, 'texte ☃ "q"', b'\x00\xff'), (None, 1.5e-300, -0.0), (2**62, '', b''), (1, 'texte ☃ "q"', b'\x00\xff')])
        db.executemany('INSERT INTO "Été" VALUES (?)', [(3.141592653589793,), ('\n\t\\',)])
        return db

    def test_streamed_hash_is_byte_identical_to_recorded_formula(self):
        db = self.database()
        for mask in (False, True):
            with self.subTest(mask=mask):
                self.assertEqual(api()._database_hash(db, mask_binding=mask), _legacy_database_hash(db, mask_binding=mask))

    def test_bounded_cache_rehashes_a_modified_file(self):
        module = api(); root = Path(os.environ.get('TMPDIR', '.test-tmp-lat207'))/'cache-check'
        root.mkdir(parents=True, exist_ok=True); path = root/'state.sqlite'; path.unlink(missing_ok=True)
        with closing(sqlite3.connect(path)) as db: db.execute('CREATE TABLE t(v)'); db.commit()
        def digest():
            with module._database(path) as db: return module._cached_database_hash(path, db, False)
        @module._bounded
        def operation():
            first, again = digest(), digest()
            with closing(sqlite3.connect(path)) as db: db.execute('INSERT INTO t VALUES (1)'); db.commit()
            return first, again, digest()
        first, again, changed = operation()
        self.assertEqual(first, again); self.assertNotEqual(first, changed)
        self.assertIsNone(module._HASHES.get())

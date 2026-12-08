"""Unit tests for the analysis, recovery and recommendation logic (no hardware needed)."""
import tempfile
import unittest
from pathlib import Path

import coretest

TOPOLOGY = ([{'name': f'P{i}', 'kind': 'P', 'index': i, 'win_core': 2 * i, 'lps': [2 * i, 2 * i + 1],
              'mask': 3 << (2 * i)} for i in range(8)] +
            [{'name': f'E{i}', 'kind': 'E', 'index': i, 'win_core': 16 + i, 'lps': [16 + i],
              'mask': 1 << (16 + i)} for i in range(16)])
INFO = {'cpu': 'Intel(R) Core(TM) i9-14900K', 'microcode': 0x133, 'ram_mts': [4800, 4800]}
GOOD = 'a' * 64


def results(phase, target, ok, crash=0, wrong=0, dur=1.0):
    out = []
    for i in range(ok):
        out.append({'ev': 'result', 'run': f'{phase}-{target}-ok{i}', 'phase': phase, 'target': target,
                    'status': 'ok', 'hash': GOOD, 'dur': dur})
    for i in range(crash):
        out.append({'ev': 'result', 'run': f'{phase}-{target}-c{i}', 'phase': phase, 'target': target,
                    'status': 'crash', 'detail': 'internal compiler error'})
    for i in range(wrong):
        out.append({'ev': 'result', 'run': f'{phase}-{target}-w{i}', 'phase': phase, 'target': target,
                    'status': 'ok', 'hash': 'b' * 64, 'dur': dur})
    return out


class AnalysisTests(unittest.TestCase):
    def test_single_faulty_pcore_is_flagged_with_ratio_advice(self):
        events = []
        for core in TOPOLOGY:
            bad = core['name'] == 'P4'
            events += results('percore', core['name'], 196 if bad else 200, crash=4 if bad else 0)
        analysis = coretest.analyze(events, TOPOLOGY)
        self.assertEqual(analysis['phases']['percore']['flagged'], ['P4'])
        advice = '\n'.join(coretest.recommendations(analysis, INFO, TOPOLOGY))
        self.assertIn('set a per-core ratio limit for P-core 4 to 55 (5.5 GHz)', advice)
        self.assertIn('Per P-Core Control', advice)
        asus_info = {**INFO, 'board': 'ASUSTeK COMPUTER INC. ROG STRIX Z790-I GAMING WIFI'}
        asus = '\n'.join(coretest.recommendations(analysis, asus_info, TOPOLOGY))
        self.assertIn('set Performance Core4 Specific Ratio Limit to 55 (5.5 GHz)', asus)
        self.assertIn('leave its Specific Voltage on Auto', asus)
        self.assertIn('its speed should be about 92%', asus)
        self.assertIn('Do NOT undervolt', advice)
        self.assertIn('0x133', advice)
        self.assertIn('Warranty', advice)

    def test_silent_wrong_results_are_found_by_majority(self):
        events = results('percore', 'P0', 50) + results('percore', 'P1', 47, wrong=3)
        analysis = coretest.analyze(events, TOPOLOGY)
        rows = analysis['phases']['percore']['rows']
        self.assertEqual(analysis['reference'], GOOD)
        self.assertEqual(rows['P1']['wrong'], 3)
        self.assertEqual(rows['P0']['errors'], 0)

    def test_spread_errors_point_at_shared_resources(self):
        events = []
        for core in TOPOLOGY[:8]:
            events += results('percore', core['name'], 40, crash=5)
        analysis = coretest.analyze(events, TOPOLOGY)
        advice = '\n'.join(coretest.recommendations(analysis, INFO, TOPOLOGY))
        self.assertTrue('no core stands out' in advice or 'something they share' in advice)
        self.assertNotIn('P-core 4 to 55', advice)

    def test_clean_run_says_no_fault(self):
        events = [e for core in TOPOLOGY for e in results('percore', core['name'], 20)]
        analysis = coretest.analyze(events, TOPOLOGY)
        advice = coretest.recommendations(analysis, INFO, TOPOLOGY)
        self.assertEqual(len(advice), 1)
        self.assertIn('No errors', advice[0])

    def test_parallel_only_errors_get_power_advice(self):
        events = results('parallel', 'P2', 300, crash=3) + results('percore', 'P2', 50)
        analysis = coretest.analyze(events, TOPOLOGY)
        advice = '\n'.join(coretest.recommendations(analysis, INFO, TOPOLOGY))
        self.assertIn('only with all cores busy', advice)

    def test_capped_core_shows_lower_speed(self):
        events = [e for core in TOPOLOGY[:8]
                  for e in results('percore', core['name'], 10, dur=1.09 if core['name'] == 'P4' else 1.0)]
        rows = coretest.analyze(events, TOPOLOGY)['phases']['percore']['rows']
        self.assertLess(rows['P4']['rel_speed'], 0.95)
        self.assertEqual(rows['P0']['rel_speed'], 1.0)

    def test_binomial_tail(self):
        self.assertAlmostEqual(coretest.binomial_tail(1, 1, 0.5), 0.5)
        self.assertEqual(coretest.binomial_tail(0, 10, 0.1), 1.0)
        self.assertLess(coretest.binomial_tail(4, 37, 0.002), 1e-5)


class PlainReportTests(unittest.TestCase):
    STATE = {'topology': TOPOLOGY, 'config': {'workload': 'cmd'}}

    def test_empty_output_is_a_glitch_not_a_cpu_error(self):
        events = [e for core in TOPOLOGY[:8] for e in results('percore', core['name'], 100)]
        events[550]['hash'] = coretest.EMPTY_SHA256  # one run on P5 left an empty file
        analysis = coretest.analyze(events, TOPOLOGY)
        rows = analysis['phases']['percore']['rows']
        self.assertEqual((rows['P5']['errors'], rows['P5']['nooutput']), (0, 1))
        text = '\n'.join(coretest.verdict(analysis, self.STATE, None))
        self.assertIn('NO PROBLEMS FOUND', text)
        self.assertIn('1 run(s) finished without output (P5)', text)

    def test_verdict_names_the_core_and_the_change_since_last_time(self):
        before = []
        for core in TOPOLOGY[:8]:
            bad = core['name'] == 'P4'
            before += results('percore', core['name'], 66 if bad else 75, crash=9 if bad else 0, dur=1.0)
        after = [e for core in TOPOLOGY[:8] for e in results('percore', core['name'], 100, dur=1.04)]
        old, new = coretest.analyze(before, TOPOLOGY), coretest.analyze(after, TOPOLOGY)
        self.assertIn('FAILING CORE: P4. It failed 9 of 75 runs (12%)', ' '.join(coretest.verdict(old, self.STATE, None)))
        text = ' '.join(coretest.verdict(new, self.STATE, old))
        self.assertIn('P4 went from 9 failed of 75 to 0 of 100', text)
        self.assertIn('every P-core is about 4% slower', text)
        report = coretest.format_report(Path('s'), self.STATE, new, INFO, old, 'earlier')
        self.assertTrue(report.isascii())
        self.assertTrue(all(len(line) <= 80 for line in report.splitlines()), report)
        for heading in ('RESULT', 'SPEED LIMITS IN EFFECT', 'WHAT TO DO', 'DETAILS'):
            self.assertIn(heading, report)

    def test_limits_seen_tells_an_all_core_cap_from_a_one_core_cap(self):
        all_capped = {**INFO, 'clocks': {f'P{i}': 5500 for i in range(8)}}
        self.assertIn('applying to all P-cores', ' '.join(coretest.limits_seen(all_capped)))
        one_capped = {**INFO, 'clocks': {f'P{i}': 5500 if i == 4 else 5700 for i in range(8)}}
        self.assertIn('P4 is held below the other P-cores', ' '.join(coretest.limits_seen(one_capped)))
        stock = {**INFO, 'clocks': {f'P{i}': 6000 if i in (2, 3) else 5700 for i in range(8)}}
        self.assertIn('no P-core cap is in effect', ' '.join(coretest.limits_seen(stock)))
        self.assertIn('Not measured', ' '.join(coretest.limits_seen(INFO)))


class SupportReportTests(unittest.TestCase):
    def test_support_report_names_the_core_tests_and_repo(self):
        events = []
        for core in TOPOLOGY[:8]:
            bad = core['name'] == 'P4'
            for e in results('percore', core['name'], 196 if bad else 200, crash=4 if bad else 0):
                events.append({**e, 'round': 1, 't': 1796700000.0})
        events.append({'ev': 'result', 'run': 'pc-9-P4', 'phase': 'percore', 'target': 'P4', 'round': 9,
                       'status': 'bsod', 'detail': 'bugcheck 0x0000003b', 't': 1796700100.0})
        state = {'created': 1796690000.0, 'topology': TOPOLOGY,
                 'config': {'workload': 'builtin', 'timeout': 120, 'cmd': None},
                 'parallel': {'seconds': 600, 'done_seconds': 600}}
        info = {**INFO, 'board': 'ASUSTeK ROG STRIX Z790-I GAMING WIFI', 'bios': '3301', 'ram_gb': 32}
        analysis = coretest.analyze(events, TOPOLOGY)
        text = coretest.format_support_report(Path('20261208-161421'), state, analysis, info, events,
                                              [{'time': 1796698449, 'code': '0x0000003b'}])
        self.assertTrue(text.isascii())
        self.assertIn(coretest.REPO_URL, text)
        self.assertIn('P4 (Windows logical processors 8, 9) failed 5 of 201 runs', text)
        self.assertIn('<-- FAILING', text)
        self.assertIn('One core at a time', text)
        self.assertIn('bugcheck 0x0000003b while testing P4', text)
        self.assertIn('Processor batch number (FPO):', text)
        self.assertIn('[x] Microcode 0x12B or newer installed (detected 0x133)', text)
        self.assertIn('[x] Memory at or below', text)
        self.assertNotIn('undervolt (', text)  # no tuning advice in the Intel report


class CommandLineTests(unittest.TestCase):
    def test_no_arguments_means_run_with_autoresume(self):
        seen = {}
        original = coretest.cmd_run
        coretest.cmd_run = lambda args: seen.update(vars(args))
        try:
            coretest.main([])
            self.assertTrue(seen['autoresume'])
            self.assertEqual((seen['rounds'], seen['parallel_minutes'], seen['workload']), (50, 10, 'builtin'))
            seen.clear()
            coretest.main(['--rounds', '100', '--pcores-only', '--no-autoresume'])
            self.assertEqual((seen['rounds'], seen['pcores_only'], seen['autoresume']), (100, True, False))
        finally:
            coretest.cmd_run = original

    def test_previous_session_with_the_same_job_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = coretest.SESSIONS_DIR
            coretest.SESSIONS_DIR = Path(tmp)
            try:
                def make(name, phase, workload='builtin'):
                    d = Path(tmp) / name
                    d.mkdir()
                    coretest.save_state(d, {'phase': phase, 'config': {'workload': workload, 'cmd': None, 'scale': 8}})
                    return d
                make('20261208-100000', 'done')
                older = make('20261208-110000', 'done')
                make('20261208-115000', 'done', workload='cmd')
                make('20261208-116000', 'percore')
                current = make('20261208-120000', 'percore')
                self.assertEqual(coretest.previous_session(current), older)
                self.assertIsNone(coretest.previous_session(Path(tmp) / '20261208-100000'))
            finally:
                coretest.SESSIONS_DIR = original


class InterruptionTests(unittest.TestCase):
    def test_bugcheck_wins(self):
        status, detail = coretest.classify_interruption([{'id': 41, 'code': '0'}, {'id': 1001, 'code': '0x0000003b'}])
        self.assertEqual((status, detail), ('bsod', 'bugcheck 0x0000003b'))

    def test_power_button_is_not_a_crash(self):
        status, _ = coretest.classify_interruption([{'id': 41, 'code': '0', 'power_button': '134411788225449296'}])
        self.assertEqual(status, 'interrupted')

    def test_reset_without_bugcheck(self):
        status, _ = coretest.classify_interruption([{'id': 41, 'code': '0', 'power_button': '0'}])
        self.assertEqual(status, 'reset')

    def test_nothing_logged_means_normal_stop(self):
        self.assertEqual(coretest.classify_interruption([])[0], 'interrupted')


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = {'phase': 'percore', 'bsod_count': 0, 'bsod_by_target': {}, 'topology': TOPOLOGY}
        coretest.save_state(self.dir, self.state)

    def tearDown(self):
        self.tmp.cleanup()

    def test_percore_bsod_is_charged_to_the_core_under_test(self):
        log = coretest.session_paths(self.dir)['events']
        coretest.fsync_append(log, {'ev': 'start', 'run': 'pc-1-P3', 'phase': 'percore', 'target': 'P3', 'lp': 6, 't': 100.0})
        closures = coretest.recover(self.dir, self.state, lookup=lambda since: [{'id': 1001, 'code': '0x3b'}])
        self.assertEqual([(c['target'], c['status']) for c in closures], [('P3', 'bsod')])
        self.assertEqual(self.state['bsod_count'], 1)
        self.assertEqual(self.state['bsod_by_target'], {'P3': 1})
        self.assertEqual(coretest.dangling_starts(coretest.all_run_events(self.dir)), [])
        analysis = coretest.analyze(coretest.all_run_events(self.dir), TOPOLOGY)
        self.assertEqual(analysis['phases']['percore']['rows']['P3']['bsod'], 1)

    def test_parallel_bsod_is_not_charged_to_any_core(self):
        for lp in (0, 16):
            coretest.fsync_append(coretest.worker_log(self.dir, lp),
                                  {'ev': 'start', 'run': f'par-{lp}-1', 'phase': 'parallel',
                                   'target': 'P0' if lp == 0 else 'E0', 'lp': lp, 't': 50.0})
        closures = coretest.recover(self.dir, self.state, lookup=lambda since: [{'id': 1001, 'code': '0x50'}])
        self.assertEqual({c['status'] for c in closures}, {'bsod-unattributed'})
        self.assertEqual(self.state['bsod_by_target'], {})
        analysis = coretest.analyze(coretest.all_run_events(self.dir), TOPOLOGY)
        self.assertEqual(analysis['phases']['parallel']['errors'], 0)
        self.assertEqual(analysis['phases']['parallel']['unattributed_bsod'], 2)

    def test_torn_last_line_is_ignored(self):
        log = coretest.session_paths(self.dir)['events']
        coretest.fsync_append(log, {'ev': 'start', 'run': 'pc-1-P0', 'phase': 'percore', 'target': 'P0', 'lp': 0, 't': 1.0})
        with open(log, 'a', encoding='utf-8') as stream:
            stream.write('{"ev":"result","run":"pc-1-P')
        self.assertEqual(len(coretest.read_jsonl(log)), 1)


if __name__ == '__main__':
    unittest.main()

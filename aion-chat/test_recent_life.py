import copy
import json
import time
import unittest
from unittest.mock import patch

import post_sentinel as profile
import user_profile_policy as policy


class RecentLifePolicyTests(unittest.TestCase):
    def test_only_committed_plans_and_ongoing_matters_enter_the_shared_list(self):
        doc = {'entries': {}}
        changes = [('ideas', 'idea', '有空想做表情包'), ('preferences', 'context', '最近爱吃奶茶冻'),
                   ('state', 'context', '午饭吃了虾'), ('plans', 'task', '周六一起挑图做表情包')]
        updates = [dict(category='recent', subcategory=sub, kind=kind, content=content,
                        reason='下次聊天可提起', sources=['U1']) for sub, kind, content in changes]
        profile._apply_analysis(doc, {'updates': updates}, {'U1': 'private:one'}, {'source_ts': time.time()})
        self.assertEqual([e['content'] for e in doc['entries'].values()], ['周六一起挑图做表情包'])
        self.assertEqual(doc['_analysis_errors'], [])
        legacy = self.entry(source_ts=time.time())
        doc['entries']['care'] = legacy
        self.assertNotIn('水培', policy.render_context(doc)[0])
        legacy['sources'] = ['manual']
        self.assertIn('水培', policy.render_context(doc)[0])

    def entry(self, **extra):
        return {'key': 'care', 'category': 'recent', 'subcategory': 'ideas', 'kind': 'idea',
                'status': 'active', 'topic': '试试水培', 'content': '想试试水培，还没开始。',
                'source_ts': 100, 'updated_at': 100, 'sources': ['private:one'], **extra}

    def test_ideas_preferences_and_states_fade_after_one_week(self):
        for sub, kind in [('ideas', 'idea'), ('preferences', 'context'), ('state', 'context')]:
            item = self.entry(subcategory=sub, kind=kind)
            self.assertEqual(policy.lifecycle(item, 100+4*86400), 'active')
            self.assertEqual(policy.lifecycle(item, 100+5*86400), 'retired')
        proj = self.entry(subcategory='projects', kind='project')
        self.assertEqual(policy.lifecycle(proj, 100+13*86400), 'active')
        self.assertEqual(policy.lifecycle(proj, 100+14*86400), 'retired')

    def test_explicit_task_is_unknown_not_forgotten_or_completed(self):
        due_task = self.entry(subcategory='plans', kind='task', due_at=200)
        self.assertEqual(policy.lifecycle(due_task, 200+2*86400), 'unknown')
        self.assertEqual(policy.lifecycle(due_task, 200+3*86400), 'retired')
        undated_task = self.entry(subcategory='plans', kind='task')
        self.assertEqual(policy.lifecycle(undated_task, 100+7*86400), 'unknown')
        self.assertEqual(policy.lifecycle(undated_task, 100+10*86400), 'retired')
        exp_proj = self.entry(subcategory='projects', kind='project', expires_at=200)
        self.assertEqual(policy.lifecycle(exp_proj, 200+2*86400), 'unknown')
        self.assertEqual(policy.lifecycle(exp_proj, 200+3*86400), 'retired')

    def test_ended_entries_leave_context_then_clean_up_without_fact_archive(self):
        item = self.entry(status='done', retired_at=100, importance=0.99)
        tomb = self.entry(key='tomb', deleted=True, source_ts=200)
        doc = {'entries': {'care': item, 'tomb': tomb}}
        self.assertEqual(policy.render_context(doc, now=200)[0], '')
        self.assertTrue(policy.maintain(doc, now=200))
        self.assertEqual(doc['entries'], {})

    def test_picking_up_medicine_can_continue_same_matter_as_confirmed_course(self):
        now = time.time()
        old = self.entry(kind='task', subcategory='plans', topic='本次就医', content='明天去拿药', source_ts=now-100)
        doc = {'entries': {'care': old}}
        update = {'ref': 'P1', 'category': 'recent', 'subcategory': 'projects', 'kind': 'project',
                  'content': '药已拿到，开始两周疗程。', 'next_step': '按本人确认的安排每天早晚服用。',
                  'continues': True, 'duration_days': 14, 'sources': ['U1']}
        profile._apply_analysis(doc, {'updates': [update]}, {'U1': 'private:two'}, {'source_ts': now})
        self.assertFalse(doc['_analysis_errors'])
        self.assertEqual(len(doc['entries']), 1)
        self.assertEqual(doc['entries']['care']['kind'], 'project')
        self.assertIn('早晚', doc['entries']['care']['next_step'])
        self.assertNotIn('明天去拿药', policy.render_context(doc, now=now)[0])

    def test_completion_without_user_source_cannot_remove_open_task(self):
        old = self.entry(kind='task', subcategory='plans')
        doc = {'entries': {'care': old}}
        profile._apply_analysis(doc, {'updates': [{'ref': 'P1', 'status': 'done'}]}, {},
                                {'source_ts': 200, 'consolidation': True})
        self.assertEqual(doc['entries']['care']['status'], 'active')
        self.assertTrue(doc['_analysis_errors'])

    def test_entire_active_document_is_bounded_not_silently_truncated(self):
        entries = {str(i): self.entry(key=str(i), source_ts=time.time(), kind='project', subcategory='projects',
                                     content='近期事项正在处理。'*12) for i in range(12)}
        with self.assertRaisesRegex(ValueError, '800|10项'):
            profile._check_budget({'entries': entries})

    def test_old_identity_and_fact_categories_are_rejected(self):
        for cat in ('profile', 'facts'):
            with self.assertRaises(ValueError):
                policy.category(cat)

    def test_no_source_reorganization_does_not_refresh_freshness(self):
        old = self.entry(kind='context', subcategory='preferences', source_ts=time.time()-4*86400)
        doc = {'entries': {'care': old}}
        original = old['source_ts']
        profile._apply_analysis(doc, {'updates': [{'ref': 'P1', 'content': '最近想吃榴莲。'}]}, {},
                                {'source_ts': time.time(), 'consolidation': True})
        self.assertEqual(doc['entries']['care']['source_ts'], original)

    def test_rementioned_temporary_idea_needs_commitment_to_revive(self):
        from profile_prompts import profile_material
        now = time.time()
        old = self.entry(source_ts=now-3*86400, expires_at=now-86400, status='retired')
        doc = {'entries': {'care': old}}
        self.assertEqual(profile_material(doc, now), [])
        policy.maintain(doc, now=now)
        self.assertEqual(doc['entries'], {})
        profile._apply_analysis(doc, {'updates': [{'content':'今天又想试试水培。','sources':['U1']}]},
                                {'U1':'private:two'}, {'source_ts':now})
        self.assertEqual(doc['entries'], {})
        profile._apply_analysis(doc, {'updates': [{'kind':'task', 'subcategory':'plans',
                                'content':'定了周六开始水培。', 'reason': '周末有明确安排', 'sources':['U1']}]},
                                {'U1':'private:two'}, {'source_ts':now})
        self.assertIn('定了周六', policy.render_context(doc, now=now)[0])

    def test_profile_material_and_refs_exclude_dead_entries_and_align(self):
        from profile_prompts import profile_material
        now = time.time()
        doc = {'entries': {
            'dead1': self.entry(key='dead1', deleted=True, source_ts=now),
            'dead2': self.entry(key='dead2', status='done', source_ts=now),
            'live1': self.entry(key='live1', kind='task', subcategory='plans', topic='任务A', content='做A', source_ts=now),
            'dead3': self.entry(key='dead3', kind='context', source_ts=now-8*86400),
            'live2': self.entry(key='live2', kind='project', subcategory='projects', topic='项目B', content='做B', source_ts=now),
        }}
        mat = profile_material(doc, now)
        refs = profile._profile_refs(doc, now)
        self.assertEqual([m['ref'] for m in mat], ['P1', 'P2'])
        self.assertEqual([m['topic'] for m in mat], ['任务A', '项目B'])
        self.assertEqual(list(refs.keys()), ['P1', 'P2'])
        self.assertEqual([refs['P1']['key'], refs['P2']['key']], ['live1', 'live2'])

    def test_complete_final_json_survives_repeated_streamed_draft(self):
        from profile_initialize import parse_week_result
        final = {'profile_updates': [{'ref':'P1','content':'短清单'}]}
        raw = '{"profile_updates":[{"content":"unfinished' + json.dumps(final, ensure_ascii=False)
        self.assertEqual(parse_week_result(raw),final)
        with self.assertRaises(ValueError):
            parse_week_result('{"profile_updates":[')

    def test_update_alias_and_fresh_idea_preservation(self):
        now=time.time()
        doc={'entries':{'care':self.entry(source_ts=now)}}
        profile._apply_analysis(doc,{'updates':[{'ref':'P1','op':'update','content':'想试水培。'}]}, {},
                                {'source_ts':now,'consolidation':True})
        self.assertFalse(doc['_analysis_errors'])
        self.assertEqual(doc['entries']['care']['content'],'想试水培。')
        profile._apply_analysis(doc,{'updates':[{'ref':'P1','op':'remove'}]}, {},
                                {'source_ts':now,'consolidation':True})
        self.assertEqual(doc['entries']['care']['status'],'active')

    def test_prompts_only_maintain_recent_life(self):
        from profile_prompts import sentinel_prompt, digest_prompt
        doc = {'entries': {}}
        sentinel_text = sentinel_prompt(doc, [], {}, '', 'Mira')
        self.assertNotIn('大模型后续会二次校对', sentinel_text)
        self.assertIn('"sustained":true', sentinel_text)
        for text in (sentinel_text, digest_prompt(doc, 'Sol', 'Mira')):
            self.assertIn('5天', text)
            self.assertIn('14天', text)
            self.assertIn('下一步', text)
            self.assertIn('10', text)
            self.assertNotIn('profile 核心画像', text)

    def test_state_entry_accepts_string_sustained_or_multi_day_duration(self):
        now = time.time()
        doc = {'entries': {}}
        updates = [
            {'category': 'recent', 'subcategory': 'state', 'kind': 'context',
             'sustained': 'true', 'content': '这几天换季过敏有点犯困', 'reason': '近期需留意状态', 'sources': ['U1']},
            {'category': 'recent', 'subcategory': 'state', 'kind': 'context',
             'duration_days': 4, 'content': '换了新枕头开始实测睡眠', 'reason': '近几天需观察体验', 'sources': ['U1']},
            {'category': 'recent', 'subcategory': 'state', 'kind': 'context',
             'content': '午饭吃了番茄蛋面', 'reason': '日常吃喝', 'sources': ['U1']},
        ]
        profile._apply_analysis(doc, {'updates': updates}, {'U1': 'private:one'}, {'source_ts': now})
        self.assertEqual(doc['_analysis_errors'], [])
        self.assertEqual(
            [e['content'] for e in doc['entries'].values()],
            ['这几天换季过敏有点犯困', '换了新枕头开始实测睡眠'],
        )
        self.assertTrue(all(e['sustained'] is True for e in doc['entries'].values()))

    def test_render_context_marks_silent_days_and_pending_confirmation(self):
        now = time.time()
        doc = {'entries': {
            'proj': self.entry(key='proj', kind='project', subcategory='projects',
                               topic='短片制作', content='第一幕在做', source_ts=now-3*86400),
            'task': self.entry(key='task', kind='task', subcategory='plans',
                               topic='周六安排', content='去挑画材', due_at=now-3600, source_ts=now-4*86400),
        }}
        rendered, keys = policy.render_context(doc, 'Mira', now)
        self.assertEqual(keys, {'proj', 'task'})
        self.assertIn('3天未提', rendered)
        self.assertIn('待确认', rendered)

    def test_fresh_idea_cannot_be_ended_by_reorganization(self):
        now = time.time()
        for change in ({'op': 'remove'}, {'status': 'retired'}, {'status': 'done'},
                       {'status': 'cancelled'}, {'expires_at': now-1}):
            with self.subTest(change=change):
                old = self.entry(source_ts=now-100)
                doc = {'entries': {'care': copy.deepcopy(old)}}
                profile._apply_analysis(doc, {'updates': [{'ref': 'P1', **change}]}, {},
                                        {'digest': True, 'consolidation': True, 'source_ts': now})
                self.assertEqual(doc['entries']['care'], old)

    def test_sentinel_can_still_merge_and_end_with_current_evidence(self):
        now = time.time()
        doc = {'entries': {'care': self.entry(kind='project', subcategory='projects', source_ts=now-100),
                          'other': self.entry(key='other', kind='project', subcategory='projects',
                                              source_ts=now-50, sources=['private:other'])}}
        job = {'source_id': 'private:latest', 'source_ts': now}
        sources = {'U1': 'private:latest'}
        profile._apply_analysis(doc, {'updates': [{'ref': 'P1', 'merge_from': ['P2'],
            'content': '想试水培，相关想法合在一起。', 'sources': ['U1']}]}, sources, job)
        self.assertFalse(doc['_analysis_errors'])
        self.assertEqual(list(doc['entries']), ['care'])
        self.assertEqual(set(doc['entries']['care']['sources']),
                         {'private:one', 'private:other', 'private:latest'})
        profile._apply_analysis(doc, {'updates': [{'ref': 'P1', 'status': 'cancelled',
            'content': '已经明确不打算做水培。', 'sources': ['U1']}]}, sources, job)
        self.assertFalse(doc['_analysis_errors'])
        self.assertEqual(policy.render_context(doc, now=now)[0], '')

    def test_digest_merge_keeps_active_idea_and_original_confirmation(self):
        now = time.time()
        doc = {'entries': {'care': self.entry(source_ts=now-100),
                          'other': self.entry(key='other', source_ts=now-50)}}
        profile._apply_analysis(doc, {'updates': [{'ref': 'P1', 'merge_from': ['P2'],
            'content': '合并后的水培想法。'}]}, {},
            {'digest': True, 'consolidation': True, 'source_ts': now})
        self.assertFalse(doc['_analysis_errors'])
        self.assertEqual(list(doc['entries']), ['care'])
        self.assertEqual(doc['entries']['care']['source_ts'], now-50)
        self.assertEqual(policy.lifecycle(doc['entries']['care'], now), 'active')


if __name__ == '__main__':
    unittest.main()

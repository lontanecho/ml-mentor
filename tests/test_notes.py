"""Exercise a disposable copy of the project. Never open real student notes."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = Path('.agents/skills/ml-mentor/scripts/notes.py')


class NotesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='ml-mentor-test-')
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / '虚构课堂'
        self.script = self.project / SCRIPT
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(PROJECT / SCRIPT, self.script)
        spec = importlib.util.spec_from_file_location('test_notes', self.script)
        self.notes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.notes)
        self.root = self.project / 'student'
        self.assertEqual(self.root.resolve(), self.notes.ROOT)

    def run_cmd(self, *args):
        return self.notes.run(self.notes.parse(args))

    def init(self):
        self.run_cmd('init','--confirm','--text','虚构学生：只自述了解矩阵')

    def process(self, *args):
        return subprocess.Popen([sys.executable,'-X','utf8',str(self.script),*args],
                                cwd=self.project,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                encoding='utf8')

    def separate(self,*args):
        process = self.process(*args)
        out, err = process.communicate(timeout=15)
        self.assertEqual(process.returncode,0,err)
        return json.loads(out)

    def task(self,topic='matrix'):
        base = self.run_cmd('show','--topic',topic)['base']
        return ['save','--base',base,'--topic',topic,'--unit','线性映射',
                '--task','解释矩阵列','--evidence','能计算但未解释基向量',
                '--support','数值示例','--result','讲过，尚未验证',
                '--gate','UNVERIFIED','--next','检查基向量的像']

    def test_read_without_init_creates_nothing(self):
        self.assertEqual(self.run_cmd('show')['status'],'not_initialized')
        with self.assertRaises(self.notes.Conflict):
            self.run_cmd('init','--text','未授权')
        self.assertFalse(self.root.exists())

    def test_no_reset_or_unconfirmed_profile_change(self):
        self.init()
        with self.assertRaises(self.notes.Conflict):
            self.init()
        state = self.run_cmd('show','--profile')
        change = ['profile','--base',state['base'],'--text','新目标已明确确认']
        with self.assertRaises(self.notes.Conflict):
            self.run_cmd(*change)
        self.assertEqual(state,self.run_cmd('show','--profile'))
        saved = self.run_cmd(*change,'--confirm')
        self.assertIn(state['profile'],self.notes.read('profile-history/'+saved['id']+'.md'))
        self.assertNotIn('profile', self.run_cmd('show'))

    def test_resume_across_separate_processes(self):
        self.separate('init','--confirm','--text','虚构测试档案')
        task = self.task()
        task[task.index('UNVERIFIED')] = 'BLOCKED'
        self.separate(*task,'--reason','无法说出变换后的基','--resume','通过变式后返回线性层',
                      '--summary','只验证了基本计算，几何解释仍需修复')
        other = self.separate('show')
        self.assertIn('BLOCKED',other['current'])
        self.assertIn('通过变式后返回线性层',other['current'])
        self.assertIn('几何解释仍需修复',other['overview'])
        self.assertIn('检查基向量的像',other['current'])

    def test_minimum_gate_requirements(self):
        self.init()
        for gate in ('PASS','BLOCKED'):
            task = self.task()
            task[task.index('UNVERIFIED')] = gate
            with self.assertRaises(self.notes.Conflict):
                self.run_cmd(*task)
        self.assertIsNone(self.run_cmd('show')['current'])

    def test_parallel_updates_only_one_wins(self):
        self.init()
        args = self.task()
        procs = [self.process(*args,'--summary',s) for s in ('甲','乙')]
        outputs = [p.communicate(timeout=15) for p in procs]
        self.assertEqual(sorted(p.returncode for p in procs),[0,2],outputs)
        self.assertEqual(len(list(self.root.glob('topics/*/events/*.md'))),1)
        with self.assertRaisesRegex(self.notes.Conflict,'版本过期'):
            self.run_cmd(*args)

    def test_manual_change_invalidates_old_state(self):
        self.init()
        self.run_cmd(*self.task())
        task = self.task()
        file = self.root/'current.md'
        with file.open('a',encoding='utf8') as f:
            f.write('学生的新补充')
        with self.assertRaisesRegex(self.notes.Conflict,'版本过期'):
            self.run_cmd(*task)
        self.assertIn('学生的新补充',self.run_cmd('show')['current'])

    def test_topic_switch_and_correction_preserve_history(self):
        self.init()
        saved = self.run_cmd(*self.task(),'--summary','计算已验证')
        old = 'topics/matrix/events/'+saved['id']+'.md'
        content = self.notes.read(old)
        self.run_cmd(*self.task('stats'),'--summary','方差未验证')
        self.assertIn('计算已验证',self.run_cmd('show','--topic','matrix')['overview'])
        self.run_cmd(*self.task(),'--corrects',saved['id'],'--summary','此前记录需更正：辅助下计算')
        self.assertEqual(self.notes.read(old),content)
        self.assertIn('辅助下计算',self.run_cmd('show')['overview'])
        self.assertIn('方差未验证',self.run_cmd('show','--topic','stats')['overview'])

    def interrupt(self, at):
        real = self.notes.write
        def interrupted(name, text):
            if name == at:
                raise PermissionError('模拟写入中断')
            real(name,text)
        with patch.object(self.notes,'write',interrupted), self.assertRaises(PermissionError):
            self.run_cmd(*self.task(),'--summary','仅讲授，未认证')
        with self.assertRaisesRegex(self.notes.Conflict,'中断'):
            self.run_cmd('show')

    def test_interrupted_first_save_can_be_repaired(self):
        self.init()
        self.interrupt('topics/matrix/overview.md')
        self.separate('repair')
        self.assertIn('仅讲授，未认证',self.separate('show')['overview'])
        self.assertEqual(len(list(self.root.glob('topics/*/events/*.md'))),1)

    def test_repair_does_not_overwrite_manual_edit(self):
        self.init()
        self.interrupt('current.md')
        self.notes.write('current.md','手动更新的档案')
        with self.assertRaisesRegex(self.notes.Conflict,'禁止覆盖'):
            self.run_cmd('repair')
        self.assertEqual(self.notes.read('current.md'),'手动更新的档案')
        self.assertTrue((self.root/'.pending.json').exists())

    def test_readonly_directory(self):
        self.init()
        if os.name == 'nt':
            import stat
            file = self.root/'profile.md'
            file.chmod(stat.S_IREAD)
            self.addCleanup(file.chmod,stat.S_IWRITE)
        else:
            patched = patch.object(self.notes,'write',side_effect=PermissionError('read-only'))
            patched.start()
            self.addCleanup(patched.stop)
        before = self.notes.read('profile.md')
        with self.assertRaises(OSError):
            self.run_cmd('profile','--base',self.run_cmd('show')['base'],'--text','变更','--confirm')
        self.assertEqual(before,self.notes.read('profile.md'))

    def test_paths_and_missing_current(self):
        self.init()
        for bad in ('../archive','CON','a/b','C:\\temp',''):
            with self.assertRaises(self.notes.Conflict):
                self.run_cmd('show','--topic',bad)
        self.run_cmd(*self.task())
        (self.root/'current.md').rename(self.root/'previous.md')
        with self.assertRaisesRegex(self.notes.Conflict,'缺失'):
            self.run_cmd('show')


if __name__ == '__main__':
    unittest.main()

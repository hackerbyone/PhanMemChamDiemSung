"""Nạp chuỗi ảnh của bệ qua hộp thoại thật (dữ liệu tạm, YOLO thật, không camera / server)."""
import copy
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from shooter_queue import new_queue
from storage import Store
from template_geometry import load_or_extract

ROOT = Path(__file__).resolve().parents[1]
PEOPLE = [{'code': 'S01', 'name': 'Minh', 'unit': 'c159'}, {'code': 'S02', 'name': 'An', 'unit': 'c159'}]


@unittest.skipUnless(os.environ.get('RUN_DESKTOP_TESTS') == '1', 'Set RUN_DESKTOP_TESTS=1')
class BatchDesktop(unittest.TestCase):
    def setUp(self):
        import app
        self.app_module = app
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / 'sample_check'); self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'data')
        config = load_or_extract(ROOT / 'assets/Biaso4.png', Path(self.tmp.name) / 'config.json')
        self.ask = patch.object(app.messagebox, 'askyesnocancel', return_value=False)
        for p in [patch.object(app, 'Store', return_value=self.store),
                  patch.object(app, 'load_or_extract', return_value=copy.deepcopy(config)),
                  patch.object(app.App, 'task', lambda instance, func, done, text='': done(func())),
                  patch.object(app.messagebox, 'askyesno', side_effect=AssertionError('Unexpected confirmation')),
                  patch.object(app.messagebox, 'showerror', side_effect=lambda *a, **kw: (_ for _ in ()).throw(AssertionError(a)))]:
            p.start(); self.addCleanup(p.stop)
        self.ask_mock = self.ask.start(); self.addCleanup(self.ask.stop)
        self.app = app.App(); self.app.withdraw(); self.addCleanup(self.destroy)
        self.app.queue_state = new_queue(PEOPLE, 'test.csv'); self.app.queue_save(); self.app.queue_refresh()

    def destroy(self):
        for job in self.app.tk.call('after', 'info'):
            self.app.after_cancel(job)
        self.app.destroy()

    def run_batch(self, paths, shots=1):
        from batch_import import BatchDialog
        dialog = BatchDialog(self.app, paths); dialog.withdraw(); dialog.sync = True
        dialog.shots.set(str(shots)); dialog.refresh()
        dialog.start()
        return dialog

    def test_chain_scores_in_order_and_marks_queue(self):
        clean = ROOT / 'assets/Biaso4.png'; after = ROOT / 'assets/2.Ket_thuc_New68.bmp'
        self.ask_mock.return_value = True  # nếu ảnh mẫu sau không nắn được thì dùng ảnh gốc
        dialog = self.run_batch([str(after), str(clean)])  # sắp lại theo tên: 2.Ket… đứng trước Biaso4
        self.assertFalse(self.app.busy)
        rows = self.store.list_rounds()
        self.assertEqual(len(rows), 1)
        payload = self.store.load_payload(rows[0]['id'])
        self.assertEqual((payload['shooter_code'], payload['lane'], payload['series']), ('S01', self.app.station_lane, 1))
        self.assertEqual(payload['capture_sources'], {'before': 'file:2.Ket_thuc_New68.bmp', 'after': 'file:Biaso4.png'})
        self.assertEqual(self.app.queue_state['completed'], ['S01'])
        self.assertEqual(self.app.queue_state['active'], 1)
        self.assertEqual(self.app.vars['shooter_code'].get(), 'S02')
        self.assertEqual(self.app.vars['series'].get(), '2')
        self.assertEqual(len(self.app.lane_entries), 1)
        self.assertEqual(self.app.view_mode, 'lane')
        self.assertIn('Đã chấm', dialog.table.set('S01', 'state'))
        self.assertIn('Thiếu ảnh', dialog.table.set('S02', 'state'))
        self.assertTrue(any((self.store.root / 'drafts' / rows[0]['id']).glob('after_original.*')))

    def test_unusable_image_can_be_skipped_and_chain_continues(self):
        folder = Path(self.tmp.name)
        noise = np.random.default_rng(2).integers(0, 255, (900, 1200, 3), dtype=np.uint8)
        cv2.imwrite(str(folder / 'p1.png'), noise)
        for name in ('p2.png', 'p3.png'):
            shutil.copyfile(ROOT / 'assets/Biaso4.png', folder / name)
        dialog = self.run_batch([str(folder / n) for n in ('p3.png', 'p1.png', 'p2.png')])
        self.assertTrue(self.ask_mock.called)
        self.assertIn('Bỏ qua', dialog.table.set('S01', 'state'))
        self.assertIn('Đã chấm', dialog.table.set('S02', 'state'))
        rows = self.store.list_rounds()
        self.assertEqual([r['shooter_code'] for r in rows], ['S02'])
        self.assertEqual(self.app.queue_state['completed'], ['S02'])
        self.assertEqual(self.app.queue_state['active'], 0)  # S01 vẫn chờ

    def test_second_batch_continues_after_saved_round(self):
        from batch_import import BatchDialog, PREVIOUS
        folder = Path(self.tmp.name)
        for name in ('q1.png', 'q2.png', 'q3.png'):
            shutil.copyfile(ROOT / 'assets/Biaso4.png', folder / name)
        self.run_batch([str(folder / 'q1.png'), str(folder / 'q2.png')])
        dialog = BatchDialog(self.app, [str(folder / 'q3.png')]); dialog.withdraw(); dialog.sync = True
        dialog.shots.set('1'); dialog.refresh()
        self.assertEqual(dialog.start_clean.get(), False)  # bệ đã có loạt → mặc định nối tiếp
        self.assertEqual(dialog.rows[1]['before'], PREVIOUS)
        dialog.start()
        rounds = sorted((self.store.load_payload(r['id']) for r in self.store.list_rounds()), key=lambda p: p['series'])
        self.assertEqual([(p['shooter_code'], p['series']) for p in rounds], [('S01', 1), ('S02', 2)])
        self.assertEqual(rounds[1]['capture_sources']['before'], 'previous_round:' + rounds[0]['id'])
        self.assertIsNotNone(rounds[1].get('before_rectification'))
        self.assertEqual(self.app.queue_state['completed'], ['S01', 'S02'])

    def test_original_button_follows_viewed_round(self):
        folder = Path(self.tmp.name)
        template = cv2.imread(str(ROOT / 'assets/Biaso4.png'))
        sizes = {'r1.png': 1.0, 'r2.png': 1.25, 'r3.png': 1.5}  # mỗi ảnh gốc một kích thước để phân biệt
        for name, scale in sizes.items():
            cv2.imwrite(str(folder / name), cv2.resize(template, None, fx=scale, fy=scale))
        self.run_batch([str(folder / n) for n in sizes])
        first, last = self.app.lane_entries
        buttons = self.app.original_buttons

        def opened(kind):
            buttons[kind].invoke()
            window = self.app.zoom_windows['original_' + kind]; window.withdraw()
            return window.image.shape[1], window.title()

        self.app.set_view('round:' + first['id'])  # người bắn thứ nhất, không phải loạt mới nhất
        self.assertEqual([str(buttons[k].cget('state')) for k in ('before', 'after')], ['normal', 'normal'])
        self.assertEqual(opened('before'), (900, 'Ảnh gốc — ảnh trước · loạt 1 · Minh (S01)'))
        self.assertEqual(opened('after')[0], round(900 * 1.25))
        self.app.set_view('round:' + last['id'])
        self.assertEqual(opened('before')[0], round(900 * 1.25))
        self.assertEqual(opened('after')[0], round(900 * 1.5))
        self.app.set_view('lane')  # toàn bệ: bia lúc đầu bệ và ảnh mới nhất
        self.assertEqual(opened('before')[0], 900)
        width, title = opened('after')
        self.assertEqual(width, round(900 * 1.5)); self.assertIn('ảnh mới nhất', title)
        for path in (self.store.root / 'drafts' / first['id']).glob('*_original.*'):
            path.unlink()
        self.app.set_view('round:' + first['id'])
        self.assertEqual([str(buttons[k].cget('state')) for k in ('before', 'after')], ['disabled', 'disabled'])

    def test_scored_person_from_other_day_opens_read_only_review(self):
        folder = Path(self.tmp.name)
        for name in ('v1.png', 'v2.png'):
            shutil.copyfile(ROOT / 'assets/Biaso4.png', folder / name)
        self.run_batch([str(folder / 'v1.png'), str(folder / 'v2.png')])  # S01 đã chấm, S02 tới lượt
        self.app.vars['shooting_date'].set('2030-01-01'); self.app.shooting_date_changed()  # sang ngày khác
        self.assertEqual(self.app.lane_entries, [])
        table, app = self.app.queue_table, self.app
        table.selection_set('0'); app.queue_on_table_select()
        saved = self.store.list_rounds()[0]
        self.assertEqual(app.view_mode, 'round:' + saved['id'])
        self.assertTrue(app.queue_header.get().startswith('ĐANG XEM LẠI (chỉ xem): Minh (S01)'))
        self.assertEqual(app.form_entries['shooter'].get(), 'Minh')
        self.assertEqual(str(app.form_entries['shooter'].cget('state')), 'readonly')
        self.assertEqual(app.vars['shooter_code'].get(), 'S02')        # người tới lượt không đổi
        self.assertEqual(app.queue_state['active'], 1)
        self.assertIsNotNone(app.view_images['after'])
        with self.assertRaises(ValueError):
            app.check_can_set('before')                                # không chụp / mở ảnh khi đang xem lại
        app.set_view('lane'); table.selection_set('0'); app.queue_choose_selected()  # nhấp đúp
        self.assertEqual(app.view_mode, 'round:' + saved['id'])
        self.assertEqual(app.queue_state['active'], 1)
        app.set_view('lane')
        self.assertEqual(app.form_entries['shooter'].get(), 'An')
        self.assertEqual(str(app.form_entries['shooter'].cget('state')), 'normal')
        self.assertFalse(app.queue_header.get().startswith('ĐANG XEM LẠI'))

    def test_three_images_per_person_chain_and_shot_order(self):
        folder = Path(self.tmp.name)
        names = [f's{i}.png' for i in range(7)]  # đầu bệ + 3 viên Minh + 3 viên An
        for name in names:
            shutil.copyfile(ROOT / 'assets/Biaso4.png', folder / name)
        dialog = self.run_batch([str(folder / n) for n in names], shots=3)
        self.assertEqual(dialog.table.set('S01', 'shots'), 's1.png, s2.png, s3.png')
        self.assertEqual(dialog.table.set('S02', 'before'), 's3.png')
        rounds = sorted((self.store.load_payload(r['id']) for r in self.store.list_rounds()), key=lambda p: p['series'])
        self.assertEqual([(p['shooter_code'], p['capture_sources']['before'], p['capture_sources']['after']) for p in rounds],
                         [('S01', 'file:s0.png', 'file:s3.png'), ('S02', 'file:s3.png', 'file:s6.png')])
        self.assertEqual(rounds[1]['batch_import']['shots'], ['s4.png', 's5.png', 's6.png'])
        self.assertEqual(rounds[1]['expected_shots'], 3)
        self.assertEqual([s['shot'] for s in rounds[0]['shot_sequence']], [1, 2, 3])
        self.assertIn('Viên 1: phát hiện 0 lỗ mới giữa hai ảnh liên tiếp (mong đợi 1)', rounds[0]['warnings'])
        drafts = self.store.root / 'drafts' / rounds[0]['id']
        self.assertEqual(sorted(p.name for p in drafts.glob('shot*_original.*')), ['shot1_original.png', 'shot2_original.png', 'shot3_original.png'])
        self.assertEqual(sorted(p.name for p in drafts.glob('shot?.png')), ['shot1.png', 'shot2.png', 'shot3.png'])
        self.assertEqual(len(rounds[0]['shot_rectifications']), 3)
        self.assertEqual(self.app.queue_state['completed'], ['S01', 'S02'])
        # Ảnh viên cuối của người trước CHÍNH LÀ ảnh bắt đầu của người sau (cùng file, cùng ảnh đã nắn).
        first, second = (self.store.load_round(p['id'])[1] for p in rounds)
        self.assertTrue(np.array_equal(first['after'], second['before']))
        self.assertEqual(rounds[0]['capture_sources']['after'], rounds[1]['capture_sources']['before'])

        # Xem lại từng người: hai khung chính giữ ảnh đầu / cuối, dải "Ảnh từng viên" hiện đủ 4 ảnh.
        app = self.app
        app.queue_table.selection_set('0'); app.queue_on_table_select(); app.update()
        self.assertEqual(app.shots_box.winfo_manager(), 'grid')
        cards = app.shots_inner.winfo_children()
        self.assertEqual(len(cards), 4)
        frames = app.shot_frames(rounds[0])
        self.assertEqual([f[0] for f in frames], ['Bắt đầu', 'Viên 1', 'Viên 2', 'Viên 3'])
        self.assertTrue(all(f[2] is not None and f[3] is not None for f in frames))
        self.assertTrue(np.array_equal(app.view_images['before'], frames[0][2]))
        app.shot_zoom(frames[2][2], 'Viên 2'); self.assertTrue(app.zoom_windows['shot'].winfo_exists())
        app.shot_original(frames[2][3], frames[2][4], 'Viên 2'); self.assertTrue(app.zoom_windows['shot_original'].winfo_exists())
        app.set_view('lane'); app.update()
        self.assertEqual(app.shots_box.winfo_manager(), '')   # toàn bệ: ẩn dải ảnh từng viên

        # Loạt cũ chưa lưu ảnh đã nắn: tự nắn lại từ ảnh gốc khi xem.
        (drafts / 'shot2.png').unlink(); app._shot_frames.clear()
        image, aligned = app.shot_image(rounds[0], 2)
        self.assertTrue(aligned); self.assertEqual(image.shape, frames[0][2].shape)
        self.assertTrue((drafts / 'shot2.png').exists())

    def test_read_aloud_button_per_person(self):
        folder = Path(self.tmp.name)
        for name in ('a1.png', 'a2.png'):
            shutil.copyfile(ROOT / 'assets/Biaso4.png', folder / name)
        spoken = []
        with patch.object(self.app.speaker, 'start', lambda text, out=None, ssml=False: spoken.append((text, ssml))), \
             patch.object(self.app.speaker, 'result', return_value=(0, '')):
            dialog = self.run_batch([str(folder / 'a1.png'), str(folder / 'a2.png')])
            app = self.app
            self.assertEqual(str(app.announce_button.cget('state')), 'disabled')  # toàn bệ: chưa chọn ai
            app.queue_table.selection_set('0'); app.queue_on_table_select()
            self.assertEqual(str(app.announce_button.cget('state')), 'normal')
            self.assertIn('Minh', app.announce_button.cget('text'))
            app.announce_button.invoke()
            safe = ('<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="vi-VN">Minh: Bia an toàn.</speak>', True)
            self.assertEqual(spoken, [safe])  # hai ảnh giống nhau: không có phát trúng → không xếp loại
            self.assertEqual(app.status.get(), 'Đang đọc: Minh: Bia an toàn')
            dialog.table.selection_set('S01'); dialog.read_selected()
            app.set_view('lane'); app.announce_person('S01')  # menu chuột phải ở danh sách
            self.assertEqual(spoken, [safe] * 3)
            self.assertEqual(app.view_mode, 'round:' + self.store.list_rounds()[0]['id'])
            app.update(); app.after(300); app.update()
            self.assertEqual(app.status.get(), 'Đã đọc: Minh: Bia an toàn')


if __name__ == '__main__':
    unittest.main()

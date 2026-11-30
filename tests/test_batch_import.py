import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'edge_real'))
from batch_import import PREVIOUS, natural_key, sort_images, order_differs, plan_batch, batch_warnings, assign_shots

PEOPLE = [{'code': f'S0{i}', 'name': n, 'unit': 'c159'} for i, n in enumerate(['Minh', 'An', 'Bình', 'Cường'], 1)]


class SortTest(unittest.TestCase):
    def test_numbers_in_name_sort_as_numbers(self):
        names = ['image_1_PP12_CAM0.bmp', 'image_1_PP3_CAM0.bmp', 'image_1_PP9_CAM0.bmp', 'image_1_PP7_CAM0.bmp']
        self.assertEqual([Path(p).name for p in sort_images(names)],
                         ['image_1_PP3_CAM0.bmp', 'image_1_PP7_CAM0.bmp', 'image_1_PP9_CAM0.bmp', 'image_1_PP12_CAM0.bmp'])
        self.assertLess(natural_key('a2.png'), natural_key('a10.png'))

    def test_time_order_and_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, name in enumerate(['b2.png', 'b1.png', 'b3.png']):
                path = Path(tmp) / name; path.write_bytes(b'x'); os.utime(path, (1000 + i, 1000 + i)); paths.append(str(path))
            self.assertEqual([Path(p).name for p in sort_images(paths, 'time')], ['b2.png', 'b1.png', 'b3.png'])
            self.assertTrue(order_differs(paths))
            os.utime(paths[1], (900, 900))
            self.assertFalse(order_differs(paths))


class PlanTest(unittest.TestCase):
    def pairs(self, rows):
        return [(r['person']['code'], r['before'], r['after'], r['status']) for r in rows]

    def groups(self, rows):
        return [(r['person']['code'], r['before'], r['shots'], r['status']) for r in rows]

    def test_n_people_use_n_plus_one_images(self):
        rows, unused = plan_batch(PEOPLE[:3], ['p0', 'p1', 'p2', 'p3'], shots=1)
        self.assertEqual(self.pairs(rows), [('S01', 'p0', 'p1', 'ok'), ('S02', 'p1', 'p2', 'ok'), ('S03', 'p2', 'p3', 'ok')])
        self.assertEqual([r['order'] for r in rows], [1, 2, 3])
        self.assertEqual(unused, [])

    def test_absent_and_done_do_not_use_images(self):
        rows, unused = plan_batch(PEOPLE, ['p0', 'p1', 'p2', 'p3'], absent={'S02'}, completed={'S01'}, shots=1)
        self.assertEqual(self.pairs(rows), [('S01', None, None, 'done'), ('S02', None, None, 'absent'),
                                            ('S03', 'p0', 'p1', 'ok'), ('S04', 'p1', 'p2', 'ok')])
        self.assertEqual(unused, ['p3'])

    def test_missing_images_keep_people_waiting(self):
        rows, unused = plan_batch(PEOPLE, ['p0', 'p1', 'p2'], shots=1)
        self.assertEqual([r['status'] for r in rows], ['ok', 'ok', 'missing', 'missing'])
        self.assertEqual(unused, [])
        notes = batch_warnings(rows, unused, ['p0', 'p1', 'p2'], True, False, 1)
        self.assertTrue(any('2 người chưa đủ ảnh' in n for n in notes))

    def test_continue_after_saved_round(self):
        rows, unused = plan_batch(PEOPLE[:2], ['p5', 'p6'], start_clean=False, shots=1)
        self.assertEqual(self.pairs(rows), [('S01', PREVIOUS, 'p5', 'ok'), ('S02', 'p5', 'p6', 'ok')])
        self.assertEqual(unused, [])

    def test_single_image_is_not_enough(self):
        rows, unused = plan_batch(PEOPLE[:1], ['p0'], shots=1)
        self.assertEqual(rows[0]['status'], 'missing')
        self.assertTrue(any('ít nhất 2 ảnh' in n for n in batch_warnings(rows, unused, ['p0'], True, False, 1)))

    def test_three_shots_each_last_image_starts_next_person(self):
        images = [f'p{i}' for i in range(7)]
        rows, leftover = plan_batch(PEOPLE[:2], images)  # mặc định 3 viên / người
        self.assertEqual(self.groups(rows), [('S01', 'p0', ['p1', 'p2', 'p3'], 'ok'), ('S02', 'p3', ['p4', 'p5', 'p6'], 'ok')])
        self.assertEqual([r['after'] for r in rows], ['p3', 'p6'])
        self.assertEqual(leftover, [])

    def test_three_shots_partial_group_waits(self):
        images = [f'p{i}' for i in range(6)]
        rows, leftover = plan_batch(PEOPLE[:2], images, shots=3)
        self.assertEqual([r['status'] for r in rows], ['ok', 'missing'])
        self.assertEqual(leftover, ['p4', 'p5'])
        notes = ' '.join(batch_warnings(rows, leftover, images, True, False, 3))
        self.assertIn('chưa đủ 3 viên cho An', notes)
        self.assertIn('không bằng 1 + 3 × số người', notes)

    def test_three_shots_absent_person_shifts_group(self):
        rows, _ = plan_batch(PEOPLE[:3], [f'p{i}' for i in range(7)], absent={'S01'}, shots=3)
        self.assertEqual(self.groups(rows)[1:], [('S02', 'p0', ['p1', 'p2', 'p3'], 'ok'), ('S03', 'p3', ['p4', 'p5', 'p6'], 'ok')])

    def test_three_shots_continue_after_saved_round(self):
        rows, _ = plan_batch(PEOPLE[:1], ['p7', 'p8', 'p9'], start_clean=False, shots=3)
        self.assertEqual(self.groups(rows), [('S01', PREVIOUS, ['p7', 'p8', 'p9'], 'ok')])

    def test_assign_shot_number_to_each_new_hole(self):
        hole = lambda x, y, old=False: {'template_point': [x, y], 'selected': not old, 'matched_before': 0 if old else None}
        result = {'detections': [hole(10, 10, old=True), hole(300, 300), hole(100, 100), hole(500, 500), hole(700, 50)]}
        notes = assign_shots(result, [[[102, 98]], [[301, 303]], [[499, 500], [800, 800]]], 15)
        self.assertEqual([h.get('shot') for h in result['detections']], [None, 2, 1, 3, None])
        self.assertIn('Viên 3: phát hiện 2 lỗ mới giữa hai ảnh liên tiếp (mong đợi 1)', notes)
        self.assertIn('1 lỗ mới không xác định được thuộc viên nào', notes)

    def test_everyone_done_marks_all_images_unused(self):
        rows, unused = plan_batch(PEOPLE[:1], ['p0', 'p1'], completed={'S01'}, shots=1)
        self.assertEqual(unused, ['p0', 'p1'])


if __name__ == '__main__':
    unittest.main()

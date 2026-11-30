import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'edge_real'))
from announce import clock_hour, announcement, spoken_announcement, spoken_ssml, Speaker, NO_VOICE

CENTER = [450, 450]


def payload(*holes, name='Nguyễn Văn A'):
    """holes: (x, y, điểm, viên) — lỗ mới; (x, y, None, None) — lỗ cũ."""
    detections = []
    for x, y, score, shot in holes:
        hole = {'template_point': [x, y], 'score': score or 0, 'selected': score is not None,
                'matched_before': 0 if score is None else None}
        if shot:
            hole['shot'] = shot
        detections.append(hole)
    return {'shooter': name, 'config': {'center': CENTER}, 'detections': detections}


class ClockTest(unittest.TestCase):
    def test_clock_faces(self):
        self.assertEqual(clock_hour([450, 300], CENTER), 12)   # phía trên
        self.assertEqual(clock_hour([600, 450], CENTER), 3)    # bên phải
        self.assertEqual(clock_hour([450, 600], CENTER), 6)    # phía dưới
        self.assertEqual(clock_hour([300, 450], CENTER), 9)    # bên trái
        self.assertEqual(clock_hour([375, 320], CENTER), 11)   # trên, lệch trái
        self.assertEqual(clock_hour([580, 375], CENTER), 2)
        self.assertEqual(clock_hour([440, 300], CENTER), 12)   # gần 12 giờ phía trái vẫn là 12


class AnnouncementTest(unittest.TestCase):
    def test_example_from_spec(self):
        p = payload((452, 448, 10, 1), (375, 320, 9, 2))
        self.assertEqual(announcement(p), 'Nguyễn Văn A- 2 điểm chạm: 10; 9 11 giờ. Khá')

    def test_order_by_shot_and_skip_misses_and_old_holes(self):
        p = payload((600, 450, 7, 3), (100, 100, None, None), (450, 600, 8, 1), (20, 20, 0, 2))
        self.assertEqual(announcement(p), 'Nguyễn Văn A- 2 điểm chạm: 8 6 giờ; 7 3 giờ. Khá')

    def test_spoken_text_reads_score_then_direction_of_each_hit(self):
        p = payload((452, 448, 10, 1), (375, 320, 9, 2), (450, 600, 7, 3))
        self.assertEqual(spoken_announcement(p), 'Nguyễn Văn A 3 điểm chạm: 10, 9- 11 giờ. 7- 6 giờ. Giỏi')
        p = payload((452, 448, 10, 1), (300, 520, 7, 2), (450, 300, 9, 3), name='Trần Quốc Hải')
        self.assertEqual(spoken_announcement(p), 'Trần Quốc Hải 3 điểm chạm: 10, 7- 8 giờ. 9- 12 giờ. Giỏi')  # mẫu của người dùng
        p = payload((450, 600, 8, 1), (452, 448, 10, 2))
        self.assertEqual(spoken_announcement(p), 'Nguyễn Văn A 2 điểm chạm: 8- 6 giờ. 10. Khá')
        self.assertEqual(spoken_announcement(payload((20, 20, 0, 1))), 'Nguyễn Văn A: Bia an toàn.')

    def test_rating_thresholds(self):
        from announce import rating
        self.assertEqual([rating(t) for t in (0, 14, 15, 23, 24, 30)], ['Không đạt', 'Không đạt', 'Khá', 'Khá', 'Giỏi', 'Giỏi'])
        p = payload((300, 450, 7, 1), (450, 600, 7, 2))   # 14 điểm
        self.assertEqual(spoken_announcement(p), 'Nguyễn Văn A 2 điểm chạm: 7- 9 giờ. 7- 6 giờ. Không đạt')

    def test_ssml_emphasises_only_the_grade(self):
        p = payload((452, 448, 10, 1), (300, 520, 7, 2), (450, 300, 9, 3), name='Trần & <Hải>')
        self.assertEqual(spoken_ssml(p), '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="vi-VN">'
                         '<prosody volume="85">Trần &amp; &lt;Hải&gt; 3 điểm chạm: 10, 7- 8 giờ. 9- 12 giờ.</prosody> '
                         '<prosody rate="-45%" pitch="+10%">Giỏi</prosody></speak>')
        self.assertNotIn('prosody', spoken_ssml(payload((20, 20, 0, 1))))   # bia an toàn: không xếp loại

    def test_safe_target(self):
        self.assertEqual(announcement(payload((20, 20, 0, 1), (100, 100, None, None))), 'Nguyễn Văn A: Bia an toàn')
        self.assertEqual(announcement(payload()), 'Nguyễn Văn A: Bia an toàn')


@unittest.skipUnless(os.name == 'nt', 'Giọng đọc Windows')
class SpeakerTest(unittest.TestCase):
    def test_vietnamese_voice_writes_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'a.wav'
            speaker = Speaker(); speaker.start('Nguyễn Văn A- 2 điểm chạm: 10; 9 11 giờ', out=out)
            deadline = time.time() + 60
            while speaker.result() is None and time.time() < deadline:
                time.sleep(.2)
            code, err = speaker.result()
            if code == NO_VOICE:
                self.skipTest('Máy chưa có giọng đọc tiếng Việt')
            self.assertEqual(code, 0, err)
            self.assertGreater(out.stat().st_size, 20000)
            self.assertEqual(out.read_bytes()[:4], b'RIFF')

    def synth_seconds(self, text, ssml):
        import wave
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'a.wav'
            speaker = Speaker(); speaker.start(text, out=out, ssml=ssml)
            deadline = time.time() + 60
            while speaker.result() is None and time.time() < deadline:
                time.sleep(.2)
            code, err = speaker.result()
            if code == NO_VOICE:
                self.skipTest('Máy chưa có giọng đọc tiếng Việt')
            self.assertEqual(code, 0, err)
            import numpy as np
            with wave.open(str(out)) as w:
                rate = w.getframerate(); data = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(float)
            frame = rate // 100   # độ dài phần có tiếng (bỏ khoảng lặng đầu / cuối), theo từng 10 ms
            energy = np.array([np.sqrt(np.mean(data[i:i + frame] ** 2)) for i in range(0, len(data) - frame, frame)])
            on = np.where(energy > energy.max() * .05)[0]
            return (on[-1] - on[0] + 1) / 100

    def test_grade_is_read_longer_with_ssml(self):
        p = payload((452, 448, 10, 1), (300, 520, 7, 2), (450, 300, 9, 3), name='Trần Quốc Hải')
        extra = self.synth_seconds(spoken_ssml(p), True) - self.synth_seconds(spoken_announcement(p), False)
        self.assertGreater(extra, .27); self.assertLess(extra, .42)   # "Giỏi" kéo dài thêm ~0,3–0,4 s


if __name__ == '__main__':
    unittest.main()

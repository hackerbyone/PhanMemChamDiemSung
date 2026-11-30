"""Đọc điểm cho người bắn bằng giọng tiếng Việt của Windows.

Câu thông báo:
    "Nguyễn Văn A- 2 điểm chạm: 10; 9 11 giờ"   (phát 10 điểm không cần hướng)
    "Nguyễn Văn A: Bia an toàn"                  (không có phát nào trúng vùng tính điểm)
Hướng theo mặt đồng hồ nhìn vào bia: 12 giờ ở trên, 3 giờ bên phải, 6 giờ ở dưới, 9 giờ bên trái,
tính từ tâm bia (config['center']) tới lỗ, trong toạ độ ảnh mẫu.
"""
import math
import os
import subprocess
from xml.sax.saxutils import escape
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

from lane_view import new_shots

SCRIPT = Path(__file__).with_name('speak_vi.ps1')
NO_VOICE = 3
# Nhấn mạnh phần xếp loại (đo trên giọng Microsoft An, trong cả câu): đọc chậm 45% → phần có tiếng
# dài thêm ~0,30–0,34 s, giọng cao hơn 10%; phần đầu câu đọc ở mức 85 (~65% độ to) để xếp loại
# nghe to hơn hẳn (giọng mặc định đã ở mức to nhất nên không tăng to thêm được cho riêng xếp loại).
GRADE_RATE, GRADE_PITCH, BODY_VOLUME = '-45%', '+10%', '85'


def clock_hour(point, center):
    """Hướng giờ (1..12) của điểm so với tâm; trục y ảnh hướng xuống dưới."""
    dx, dy = float(point[0]) - float(center[0]), float(point[1]) - float(center[1])
    angle = math.degrees(math.atan2(dx, -dy)) % 360   # 0° = 12 giờ, tăng theo chiều kim đồng hồ
    hour = round(angle / 30) % 12
    return 12 if hour == 0 else hour


def hits(payload):
    """Các phát trúng (lỗ mới được tính điểm, điểm > 0) theo thứ tự viên nếu biết."""
    shots = [s for s in new_shots(payload) if s[1] > 0]
    return sorted(shots, key=lambda s: s[2].get('shot') or 99)


def hit_list(payload):
    """[(điểm, hướng giờ hoặc None nếu 10 điểm), ...] theo thứ tự đọc."""
    center = payload['config']['center']
    return [(score, None if score >= 10 else clock_hour(hole['template_point'], center)) for _, score, hole in hits(payload)]


def rating(total):
    """Xếp loại theo tổng điểm các điểm chạm: <15 Không đạt, 15–23 Khá, >=24 Giỏi."""
    if total >= 24:
        return 'Giỏi'
    if total >= 15:
        return 'Khá'
    return 'Không đạt'


def total_score(payload):
    return sum(score for score, _ in hit_list(payload))


def grade_of(payload):
    """Xếp loại của người bắn; None khi bia an toàn (không trúng viên nào thì không xếp loại)."""
    parts = hit_list(payload)
    return rating(sum(score for score, _ in parts)) if parts else None


def shooter_name(payload):
    return payload.get('shooter') or payload.get('shooter_code') or 'Người bắn'


def announcement(payload):
    """Câu hiển thị: "Nguyễn Văn A- 2 điểm chạm: 10; 9 11 giờ. Khá" (cuối câu là xếp loại)."""
    name, parts = shooter_name(payload), hit_list(payload)
    grade = grade_of(payload)
    if not parts:
        return f'{name}: Bia an toàn'
    return (f'{name}- {len(parts)} điểm chạm: '
            + '; '.join('10' if hour is None else f'{score} {hour} giờ' for score, hour in parts) + f'. {grade}')


def spoken_announcement(payload):
    """Câu để ĐỌC, theo mẫu: "Trần Quốc Hải 3 điểm chạm: 10, 7- 8 giờ. 9- 12 giờ. Giỏi"

    Mỗi điểm chạm đọc điểm rồi giờ của chính nó ("7- 8 giờ"); phát 10 điểm chỉ đọc "10".
    Sau phát 10 ngắt bằng dấu phẩy, sau phát có giờ ngắt bằng dấu chấm để giọng đọc tách rõ.
    Cuối câu là xếp loại theo tổng điểm (Không đạt / Khá / Giỏi); bia an toàn thì không xếp loại.
    """
    body, grade = spoken_parts(payload)
    return f'{body} {grade}' if grade else body


def spoken_parts(payload):
    """(phần đầu câu, xếp loại hoặc None)."""
    name, parts = shooter_name(payload), hit_list(payload)
    if not parts:
        return f'{name}: Bia an toàn.', None
    text = ''
    for i, (score, hour) in enumerate(parts):
        text += f'{score}' if hour is None else f'{score}- {hour} giờ'
        text += ('.' if i == len(parts) - 1 else (', ' if hour is None else '. '))
    return f'{name} {len(parts)} điểm chạm: {text}', grade_of(payload)


def spoken_ssml(payload):
    """Câu đọc dạng SSML: phần xếp loại đọc to hơn, chậm hơn (nhấn mạnh)."""
    body, grade = spoken_parts(payload)
    head = '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="vi-VN">'
    if not grade:
        return f'{head}{escape(body)}</speak>'
    return (f'{head}<prosody volume="{BODY_VOLUME}">{escape(body)}</prosody> '
            f'<prosody rate="{GRADE_RATE}" pitch="{GRADE_PITCH}">{escape(grade)}</prosody></speak>')


class Speaker:
    """Mỗi lần chỉ đọc một câu; câu mới dừng câu đang đọc."""

    def __init__(self):
        self.proc = None
        self.stopped = False
        self.done = None

    def start(self, text, out=None, ssml=False):
        self.stop()
        if os.name != 'nt' or not SCRIPT.exists():
            raise ValueError('Đọc điểm bằng giọng nói chỉ hỗ trợ trên Windows')
        env = dict(os.environ, ANNOUNCE_TEXT=text)
        if out:
            env['ANNOUNCE_OUT'] = str(out)
        env['ANNOUNCE_SSML'] = '1' if ssml else '0'
        self.stopped = False
        self.done = None
        self.proc = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(SCRIPT)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def result(self):
        """None khi đang đọc; (mã thoát, lỗi) khi xong."""
        if self.proc is None or self.proc.poll() is None:
            return None
        if self.done is None:
            err = ''
            if self.proc.stderr:
                err = self.proc.stderr.read().decode('utf8', 'replace').strip()
                self.proc.stderr.close()
            self.done = (self.proc.returncode, err)
        return self.done

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.stopped = True
            self.proc.terminate()


class Announcer:
    """Tkinter mixin: nút Đọc điểm ở màn hình chính, menu chuột phải ở danh sách người bắn."""

    def announce_init(self, bottom):
        self.speaker = Speaker()
        self.announce_button = tk.Button(bottom, text='🔊 Đọc điểm', command=lambda: self.guard(self.read_aloud),
                                         font=('Segoe UI', 10, 'bold'), bg='#DBEAFE', activebackground='#BFDBFE',
                                         relief='groove', padx=12, state='disabled')
        self.announce_menu = tk.Menu(self, tearoff=False)
        self.queue_table.bind('<Button-3>', self.announce_context)

    def announce_payload(self):
        """Kết quả của người đang xem: loạt đang xem lại, hoặc loạt vừa chấm xong ở màn hình chính."""
        mode = getattr(self, 'view_mode', 'current')
        if mode.startswith('round:'):
            return self.lane_entry(mode[6:])[0]
        if mode == 'current' and self.result and self.saved and not (self.meta or {}).get('demo'):
            return self.result
        return None

    def announce_refresh(self):
        if hasattr(self, 'announce_button'):
            payload = self.announce_payload()
            self.announce_button.configure(state='normal' if payload else 'disabled',
                                           text=f'🔊 Đọc điểm: {payload.get("shooter", "")}' if payload else '🔊 Đọc điểm')

    def read_aloud(self, payload=None):
        payload = payload or self.announce_payload()
        if not payload:
            raise ValueError('Chọn một người đã chấm (hoặc chấm xong loạt hiện tại) để đọc điểm')
        text = announcement(payload)          # hiện trên màn hình đúng mẫu
        self.last_announcement = text
        self.status.set('Đang đọc: ' + text)
        self.speaker.start(spoken_ssml(payload), ssml=True)   # đọc: điểm rồi hướng từng điểm chạm, nhấn mạnh xếp loại
        self.after(200, lambda: self.announce_check(text))
        return text

    def announce_check(self, text):
        result = self.speaker.result()
        if result is None:
            self.after(200, lambda: self.announce_check(text))
            return
        code, err = result
        if self.speaker.stopped:
            return
        if code == 0:
            self.status.set('Đã đọc: ' + text)
        elif code == NO_VOICE:
            self.status.set('Thông báo: ' + text)
            messagebox.showwarning('Chưa có giọng đọc tiếng Việt',
                'Máy chưa cài giọng đọc tiếng Việt.\nCài tại Settings → Time & language → Speech → Add voices → Tiếng Việt.\n\n'
                'Nội dung thông báo:\n' + text)
        else:
            self.status.set(f'Không đọc được ({err or code}). Thông báo: {text}')

    def announce_context(self, event):
        row = self.queue_table.identify_row(event.y)
        if not row or row == 'lane' or not self.queue_state:
            return
        person = self.queue_state['people'][int(row)]
        self.announce_menu.delete(0, 'end')
        if person['code'] in self.queue_state['completed']:
            self.announce_menu.add_command(label=f'🔊 Đọc điểm: {person["name"]}',
                                           command=lambda: self.guard(lambda: self.announce_person(person['code'])))
        else:
            self.announce_menu.add_command(label=f'{person["name"]} chưa chấm', state='disabled')
        self.announce_menu.tk_popup(event.x_root, event.y_root)

    def announce_person(self, code):
        """Mở xem lại loạt của người đó rồi đọc điểm."""
        if self.lane_view_for_person(code):
            self.read_aloud()

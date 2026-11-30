"""Nạp chuỗi ảnh liên tiếp của một bệ và chấm lần lượt cho người bắn trong danh sách CSV.

Một bệ dùng chung MỘT tờ bia và mỗi người bắn S viên (mặc định 3), chụp một ảnh sau mỗi viên:
    ảnh 0 = bia lúc đầu bệ
    ảnh 1..S        = người A sau viên 1..S
    ảnh S+1..2S     = người B sau viên 1..S   (ảnh bắt đầu của B = ảnh viên cuối của A)
→ N người cần S·N + 1 ảnh. Chỉ chế độ nạp chuỗi mới nối tiếp như vậy; mở tay từng cặp ảnh thì không.
Nếu loạt gần nhất của bệ trong ngày cũng được nạp bằng chuỗi ảnh, chuỗi mới có thể nối tiếp:
ảnh bắt đầu của người đầu tiên là ảnh viên cuối của loạt đó (PREVIOUS).
"""
import copy
import os
import queue
import re
import shutil
import threading
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

from PIL import Image, ImageTk

PREVIOUS = '<loạt đã lưu gần nhất>'
SORT_MODES = {'name': 'Số trong tên file', 'time': 'Thời gian sửa file'}
DEFAULT_SHOTS = 3
STATUS_TEXT = {'ok': 'Sẵn sàng', 'missing': 'Thiếu ảnh — để Chờ', 'absent': 'Vắng — bỏ qua',
               'done': 'Đã chấm trước đó — bỏ qua'}
IMAGE_TYPES = ('.png', '.jpg', '.jpeg', '.bmp')
THUMB = 96


# ---------- phần xử lý thuần (có test) ----------
def natural_key(path):
    """So sánh tên file theo số: image_1_PP3 < image_1_PP12 (không phải theo chữ)."""
    name = Path(path).name.lower()
    return [int(part) if part.isdigit() else part for part in re.split(r'(\d+)', name)]


def sort_images(paths, mode='name'):
    paths = [str(p) for p in paths]
    if mode == 'time':
        return sorted(paths, key=lambda p: (os.path.getmtime(p), natural_key(p)))
    return sorted(paths, key=natural_key)


def order_differs(paths):
    """True khi thứ tự theo tên file khác thứ tự theo thời gian sửa file."""
    try:
        return sort_images(paths, 'name') != sort_images(paths, 'time')
    except OSError:
        return False


def plan_batch(people, images, absent=(), completed=(), start_clean=True, shots=DEFAULT_SHOTS):
    """Ghép người bắn (theo thứ tự CSV) với từng nhóm `shots` ảnh liên tiếp.

    people: [{'code','name','unit'}, ...]; images: đường dẫn đã sắp xếp.
    start_clean=False: nối tiếp sau loạt đã lưu gần nhất của bệ (ảnh bắt đầu đầu tiên = PREVIOUS).
    Trả về (rows, leftover): mỗi dòng {'person','before','shots','after','status','order'}
    (before = ảnh bắt đầu, shots = ảnh sau từng viên, after = ảnh viên cuối);
    leftover là các ảnh cuối không được dùng (thừa, hoặc chưa đủ một người).
    """
    shots = max(1, int(shots))
    chain = list(images) if start_clean else [PREVIOUS, *images]
    absent, completed = set(absent), set(completed)
    rows, pos, k = [], 0, 0
    for person in people:
        row = {'person': person, 'before': None, 'shots': [], 'after': None, 'order': None}
        if person['code'] in absent:
            row['status'] = 'absent'
        elif person['code'] in completed:
            row['status'] = 'done'
        elif pos + shots < len(chain):
            group = chain[pos + 1:pos + shots + 1]
            k += 1
            row.update(before=chain[pos], shots=group, after=group[-1], status='ok', order=k)
            pos += shots
        else:
            row['status'] = 'missing'
        rows.append(row)
    leftover = [p for p in chain[pos + 1:] if p != PREVIOUS] if k else [p for p in chain if p != PREVIOUS]
    if not k and any(r['status'] == 'missing' for r in rows) and len(chain) <= shots:
        leftover = []        # chưa đủ ảnh cho người đầu tiên: báo thiếu, không gọi là thừa
    return rows, leftover


def batch_warnings(rows, leftover, images, start_clean, has_previous, shots=DEFAULT_SHOTS):
    notes = []
    ready = sum(r['status'] == 'ok' for r in rows)
    missing = [r for r in rows if r['status'] == 'missing']
    if not images:
        notes.append('Chưa chọn ảnh nào.')
    elif ready == 0:
        need = shots + 1 if start_clean else shots
        notes.append(f'Cần ít nhất {need} ảnh cho người đầu tiên ({"ảnh đầu bệ + " if start_clean else ""}{shots} ảnh sau từng viên).')
    if missing:
        notes.append(f'{len(missing)} người chưa đủ ảnh: giữ trạng thái Chờ, lần sau nạp tiếp.')
    if leftover:
        names = ', '.join(Path(p).name for p in leftover[:3]) + (' …' if len(leftover) > 3 else '')
        if missing and len(leftover) < shots:
            notes.append(f'{len(leftover)} ảnh cuối chưa đủ {shots} viên cho {missing[0]["person"]["name"]}, không dùng: {names}.')
        else:
            notes.append(f'Thừa {len(leftover)} ảnh cuối, không dùng: {names}.')
    if len(images) and start_clean and (len(images) - 1) % shots:
        notes.append(f'Số ảnh ({len(images)}) không bằng 1 + {shots} × số người: kiểm tra có ảnh chụp thiếu hoặc thừa.')
    if not start_clean and not has_previous:
        notes.append('Không có loạt nạp bằng chuỗi ảnh để nối tiếp nên ảnh đầu phải là bia lúc đầu bệ.')
    return notes


def new_points(result):
    """Toạ độ mẫu của các lỗ mới được tính điểm trong một kết quả chấm."""
    from annotations import is_old, is_visible
    return [[float(v) for v in h['template_point']] for h in result['detections']
            if is_visible(h) and not is_old(h) and h.get('selected')]


def assign_shots(result, shot_points, tolerance):
    """Gán số viên (h['shot']) cho từng lỗ mới của cả loạt theo ảnh viên đầu tiên nó xuất hiện.

    result: kết quả chấm ảnh bắt đầu → ảnh viên cuối (dùng để tính điểm).
    shot_points[i]: các lỗ mới phát hiện giữa ảnh viên i và viên i+1 (cùng toạ độ ảnh mẫu).
    Trả về danh sách cảnh báo (viên không thấy đúng 1 lỗ, lỗ không rõ viên).
    """
    from annotations import is_old, is_visible
    warnings = [f'Viên {i}: phát hiện {len(pts)} lỗ mới giữa hai ảnh liên tiếp (mong đợi 1)'
                for i, pts in enumerate(shot_points, 1) if len(pts) != 1]
    unknown = 0
    for hole in result['detections']:
        hole.pop('shot', None)
        if not is_visible(hole) or is_old(hole) or not hole.get('selected'):
            continue
        x, y = hole['template_point']
        shot = next((i for i, pts in enumerate(shot_points, 1)
                     if any((x - px) ** 2 + (y - py) ** 2 <= tolerance ** 2 for px, py in pts)), None)
        if shot is None:
            unknown += 1
        else:
            hole['shot'] = shot
    if unknown:
        warnings.append(f'{unknown} lỗ mới không xác định được thuộc viên nào')
    return warnings


# ---------- hộp thoại ----------
class BatchDialog(tk.Toplevel):
    """Xác nhận ghép ảnh ↔ người bắn, rồi chấm lần lượt ở luồng nền."""

    def __init__(self, app, paths):
        super().__init__(app)
        self.app = app
        self.title(f'Nạp chuỗi ảnh — bệ {app.station_lane}')
        self.geometry('1060x720')
        self.transient(app)
        self.paths = [str(p) for p in paths]
        self.absent = set()
        self.running = False
        self.stop_requested = False
        self.sync = False          # test: chạy tuần tự, không tạo luồng
        self.messages = queue.Queue()
        self.cache = {}            # đường dẫn → (ảnh đã nắn, thông tin nắn); mỗi ảnh chỉ nắn một lần
        self.use_original = set()  # ảnh không nắn được nhưng người dùng cho dùng ảnh gốc
        self.results = {}          # mã người bắn → kết quả hiển thị
        self.saved_payloads = {}   # mã người bắn → loạt vừa lưu (để đọc điểm)
        last = app.lane_entries[-1] if app.lane_entries else None
        # Chỉ nối tiếp sau loạt cũng được nạp bằng chuỗi ảnh (mở tay từng cặp ảnh thì không nối tiếp).
        self.previous = last if last and last.get('batch_import') else None
        self.shots = tk.StringVar(value=str(DEFAULT_SHOTS))
        self.sort_mode = tk.StringVar(value=SORT_MODES['name'])
        self.start_clean = tk.BooleanVar(value=self.previous is None)
        self.progress_text = tk.StringVar()
        self.warning_text = tk.StringVar()
        self.thumbs = []
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.build()
        self.refresh()
        from window_layout import center_window
        center_window(self, app)

    def build(self):
        app = self.app
        top = ttk.Frame(self, padding=(12, 10, 12, 4)); top.pack(fill='x')
        ttk.Label(top, text=f'Nạp chuỗi ảnh — bệ {app.station_lane} · ngày {app.lane_day()}', font=('Segoe UI', 12, 'bold')).pack(side='left')
        source = app.queue_state.get('source') or 'danh sách hiện tại'
        ttk.Label(top, text=f'Danh sách: {source} · {len(app.queue_state["people"])} người').pack(side='right')
        opts = ttk.Frame(self, padding=(12, 2)); opts.pack(fill='x')
        ttk.Label(opts, text='Sắp ảnh theo').pack(side='left')
        self.sort_box = ttk.Combobox(opts, textvariable=self.sort_mode, state='readonly', width=20, values=list(SORT_MODES.values()))
        self.sort_box.pack(side='left', padx=6)
        self.sort_box.bind('<<ComboboxSelected>>', lambda e: self.refresh())
        ttk.Label(opts, text='Số viên mỗi người').pack(side='left', padx=(14, 0))
        self.shots_box = ttk.Spinbox(opts, from_=1, to=10, width=4, textvariable=self.shots, command=self.refresh)
        self.shots_box.pack(side='left', padx=6)
        self.shots_box.bind('<KeyRelease>', lambda e: self.refresh())
        text = 'Ảnh đầu là bia lúc đầu bệ'
        if self.previous:
            text += f' (bỏ chọn để nối tiếp sau loạt {len(app.lane_entries)} · {self.previous.get("shooter", "")} )'
        self.start_check = ttk.Checkbutton(opts, text=text, variable=self.start_clean, command=self.refresh)
        self.start_check.pack(side='left', padx=14)
        if not self.previous:
            self.start_check.configure(state='disabled')
        self.pick_button = ttk.Button(opts, text='Chọn lại ảnh…', command=self.repick)
        self.pick_button.pack(side='right')
        strip = ttk.LabelFrame(self, text='Thứ tự ảnh', padding=4); strip.pack(fill='x', padx=12, pady=6)
        self.strip_canvas = tk.Canvas(strip, height=THUMB + 44, highlightthickness=0)
        xs = ttk.Scrollbar(strip, orient='horizontal', command=self.strip_canvas.xview)
        self.strip_canvas.configure(xscrollcommand=xs.set)
        self.strip_canvas.pack(fill='x'); xs.pack(fill='x')
        self.strip = ttk.Frame(self.strip_canvas)
        self.strip_canvas.create_window((0, 0), window=self.strip, anchor='nw')
        self.strip.bind('<Configure>', lambda e: self.strip_canvas.configure(scrollregion=self.strip_canvas.bbox('all'),
                                                                             height=max(THUMB + 44, self.strip.winfo_reqheight())))
        mid = ttk.Frame(self, padding=(12, 0)); mid.pack(fill='both', expand=True)
        cols = [('order', 'Loạt', 50), ('name', 'Người bắn', 190), ('before', 'Ảnh bắt đầu', 170), ('shots', 'Ảnh sau từng viên', 340), ('state', 'Trạng thái', 260)]
        self.table = ttk.Treeview(mid, columns=[c[0] for c in cols], show='headings', height=10, selectmode='browse')
        for key, label, width in cols:
            self.table.heading(key, text=label); self.table.column(key, width=width, stretch=key in ('name', 'state'))
        for tag, bg, fg in [('ok', '#FFFFFF', '#1F2937'), ('missing', '#FEF3C7', '#92400E'), ('absent', '#F3F4F6', '#6B7280'),
                            ('done', '#E5F7E9', '#22563A'), ('run', '#DBEAFE', '#1E3A8A'), ('scored', '#E5F7E9', '#166534'),
                            ('error', '#FEE2E2', '#991B1B')]:
            self.table.tag_configure(tag, background=bg, foreground=fg)
        ys = ttk.Scrollbar(mid, command=self.table.yview); self.table.configure(yscrollcommand=ys.set)
        self.table.pack(side='left', fill='both', expand=True); ys.pack(side='left', fill='y')
        self.table.bind('<Double-1>', lambda e: self.toggle_absent())
        note = ttk.Frame(self, padding=(12, 4)); note.pack(fill='x')
        self.absent_button = ttk.Button(note, text='Vắng / Có mặt (người đang chọn)', command=self.toggle_absent)
        self.absent_button.pack(side='left')
        ttk.Label(note, text='Người vắng không dùng ảnh nào; các người sau tự dồn lên. Nhấp đúp một dòng để đổi.', foreground='#4B5563').pack(side='left', padx=10)
        self.read_button = ttk.Button(note, text='🔊 Đọc điểm người đang chọn', command=self.read_selected)
        self.read_button.pack(side='right')
        ttk.Label(self, textvariable=self.warning_text, foreground='#92400E', wraplength=1000, justify='left').pack(fill='x', padx=12)
        bottom = ttk.Frame(self, padding=(12, 6, 12, 12)); bottom.pack(fill='x')
        self.bar = ttk.Progressbar(bottom, mode='determinate'); self.bar.pack(fill='x')
        ttk.Label(bottom, textvariable=self.progress_text).pack(anchor='w', pady=(4, 6))
        buttons = ttk.Frame(bottom); buttons.pack(fill='x')
        self.go_button = ttk.Button(buttons, command=self.start); self.go_button.pack(side='right')
        self.stop_button = ttk.Button(buttons, text='Dừng', command=self.stop, state='disabled'); self.stop_button.pack(side='right', padx=6)
        self.close_button = ttk.Button(buttons, text='Hủy', command=self.close); self.close_button.pack(side='right')

    # ----- ghép ảnh -----
    def mode(self):
        return next(k for k, v in SORT_MODES.items() if v == self.sort_mode.get())

    def ordered(self):
        return sort_images(self.paths, self.mode())

    def shots_per_person(self):
        try:
            return min(10, max(1, int(self.shots.get())))
        except ValueError:
            return DEFAULT_SHOTS

    def plan(self):
        state = self.app.queue_state
        start_clean = self.start_clean.get() or self.previous is None
        return plan_batch(state['people'], self.ordered(), self.absent, state['completed'], start_clean, self.shots_per_person())

    def refresh(self):
        images = self.ordered()
        rows, unused = self.plan()
        start_clean = self.start_clean.get() or self.previous is None
        self.draw_strip(images, rows, start_clean)
        self.table.delete(*self.table.get_children())
        for i, row in enumerate(rows):
            code = row['person']['code']
            status, tag = STATUS_TEXT[row['status']], row['status']
            if code in self.results:
                status, tag = self.results[code]
            series = self.app.lane_next_series() + row['order'] - 1 if row['order'] else ''
            self.table.insert('', 'end', iid=code, tags=(tag,), values=(
                series, f'{row["person"]["name"]} ({code})', self.label(row['before']),
                ', '.join(self.label(p) for p in row['shots']), status))
        notes = batch_warnings(rows, unused, images, start_clean, self.previous is not None, self.shots_per_person())
        if len(images) > 1 and order_differs(images):
            notes.append('Thứ tự theo tên file khác thứ tự theo thời gian sửa file: kiểm tra dải ảnh trước khi chấm.')
        self.warning_text.set(' '.join(notes))
        ready = sum(r['status'] == 'ok' for r in rows)
        if not self.running:
            self.go_button.configure(text=f'Chấm tất cả ({ready} loạt)', state='normal' if ready else 'disabled')
        self.rows = rows

    def label(self, path):
        if path is None:
            return ''
        if path == PREVIOUS:
            return f'Viên cuối loạt {len(self.app.lane_entries)} đã lưu'
        return Path(path).name

    def draw_strip(self, images, rows, start_clean):
        for child in self.strip.winfo_children():
            child.destroy()
        self.thumbs = []
        roles = {}
        if start_clean and images:
            roles[images[0]] = 'Đầu bệ'
        for row in rows:
            for i, path in enumerate(row['shots'], 1):
                roles[path] = f'{row["person"]["name"]} · viên {i}'
        for path in images:
            role = roles.get(path, 'Không dùng')
            card = ttk.Frame(self.strip, padding=3); card.pack(side='left', padx=3)
            try:
                im = Image.open(path); im.thumbnail((THUMB, THUMB)); photo = ImageTk.PhotoImage(im)
                self.thumbs.append(photo)
                ttk.Label(card, image=photo).pack()
            except OSError:
                ttk.Label(card, text='(không đọc được)', width=14).pack()
            ttk.Label(card, text=Path(path).name, font=('Segoe UI', 8)).pack()
            ttk.Label(card, text=role, font=('Segoe UI', 8, 'bold')).pack()

    def toggle_absent(self):
        if self.running:
            return
        selected = self.table.selection()
        if not selected:
            messagebox.showinfo('Chọn người bắn', 'Chọn một dòng trong bảng trước.', parent=self)
            return
        code = selected[0]
        if code in self.app.queue_state['completed']:
            return
        self.absent.symmetric_difference_update({code})
        self.refresh()
        self.table.selection_set(code)

    def read_selected(self):
        selected = self.table.selection()
        code = selected[0] if selected else None
        if code in self.saved_payloads:
            return self.app.guard(lambda: self.app.read_aloud(self.saved_payloads[code]))
        if code in self.app.queue_state['completed']:
            return self.app.guard(lambda: self.app.announce_person(code))
        messagebox.showinfo('Đọc điểm', 'Chọn một người đã chấm xong trong bảng.', parent=self)

    def repick(self):
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(parent=self, title='Chọn các ảnh liên tiếp của bệ', filetypes=[('Ảnh', ' '.join('*' + t for t in IMAGE_TYPES))])
        if paths:
            self.paths = list(paths); self.cache.clear(); self.refresh()

    # ----- chấm lần lượt -----
    def start(self):
        app = self.app
        if self.running:
            return
        if app.before_image is not None:
            raise_error = 'Đang có loạt mở ở màn hình chính. Bấm Loạt tiếp theo / Người tiếp theo trước.'
            messagebox.showerror('Không thể chấm', raise_error, parent=self); return
        if not app.default_config or not app.default_config.get('confirmed'):
            messagebox.showerror('Không thể chấm', 'Bản đồ điểm chưa nạp xong.', parent=self); return
        try:
            self.conf = float(app.vars['confidence'].get()); self.radius = float(app.vars['radius'].get())
            if not 0 < self.conf < 1 or not 0 < self.radius <= 100:
                raise ValueError
        except ValueError:
            messagebox.showerror('Không thể chấm', 'Ngưỡng YOLO phải trong (0,1), khoảng ghép trong (0,100] (tab Thiết lập).', parent=self); return
        expected = app.vars['expected'].get().strip()
        self.expected = int(expected) if expected.isdigit() else None
        self.jobs = [r for r in self.rows if r['status'] == 'ok']
        if not self.jobs:
            return
        self.config = copy.deepcopy(app.default_config)
        self.batch_id = str(uuid.uuid4())
        self.running, self.stop_requested, self.index, self.saved = True, False, 0, 0
        app.busy = True
        for widget in (self.sort_box, self.shots_box, self.pick_button, self.absent_button, self.go_button, self.close_button):
            widget.configure(state='disabled')
        self.start_check.configure(state='disabled')
        self.stop_button.configure(state='normal')
        self.go_button.configure(text='Đang chấm…')
        self.bar.configure(maximum=len(self.jobs), value=0)
        self.next_job()

    def stop(self):
        self.stop_requested = True
        self.stop_button.configure(state='disabled')
        self.progress_text.set('Sẽ dừng sau loạt đang chấm…')

    def set_row(self, code, text, tag):
        self.results[code] = (text, tag)
        if self.table.exists(code):
            self.table.set(code, 'state', text); self.table.item(code, tags=(tag,))
            self.table.see(code)

    def next_job(self):
        if self.stop_requested or self.index >= len(self.jobs):
            return self.finish()
        row = self.jobs[self.index]
        person = row['person']
        self.set_row(person['code'], 'Đang nắn ảnh và chấm…', 'run')
        self.progress_text.set(f'Loạt {self.index + 1}/{len(self.jobs)} · {person["name"]} ({person["code"]}) · mỗi ảnh chỉ nắn một lần')
        self.spawn(lambda: self.work(row), self.job_done)

    def spawn(self, func, done):
        def run():
            try:
                value = ('ok', func())
            except Exception as exc:  # báo lỗi lên dòng của loạt, không làm hỏng cả chuỗi
                value = ('error', str(exc))
            if self.sync:
                return value
            self.messages.put((done, value))
        if self.sync:
            return done(run())
        threading.Thread(target=run, daemon=True).start()
        self.after(100, self.poll)

    def poll(self):
        try:
            done, value = self.messages.get_nowait()
        except queue.Empty:
            if self.winfo_exists():
                self.after(100, self.poll)
            return
        done(value)

    def image_for(self, path):
        """Ảnh đã nắn về khung ảnh mẫu; lỗi nắn trả về ('failed', thông báo)."""
        if path == PREVIOUS:
            images = self.app.lane_images(self.previous)
            info = self.previous.get('after_rectification')
            return images['after'], info, None
        if path not in self.cache:
            from core import read_image
            from rectify import rectify
            original = read_image(path)
            try:
                out, info = rectify(original, self.app.template, self.config)
            except ValueError as exc:
                out, info = None, {'failed': str(exc)}
            self.cache[path] = (out, info, original)
        out, info, original = self.cache[path]
        if out is None:
            if path not in self.use_original:
                return None, info, ('failed', info['failed'])
            return original, info, None
        return out, info, None

    def work(self, row):
        """Chấm một người: điểm tính trên ảnh bắt đầu → ảnh viên cuối; từng cặp ảnh liên tiếp cho biết thứ tự viên."""
        loaded = []
        for path in [row['before'], *row['shots']]:
            image, info, failed = self.image_for(path)
            if failed:
                return {'failed': path, 'message': failed[1]}
            loaded.append((image, info))
        app = self.app
        aligned = lambda i: app.prealigned_info(loaded[i][1], loaded[i][0])
        (before, before_info), (after, after_info) = loaded[0], loaded[-1]
        meta = {'expected_shots': self.expected if self.expected is not None else len(row['shots'])}
        result = app.analysis_work(before, after, self.config, meta, (aligned(0), aligned(-1)), None, self.conf, self.radius)
        sequence = []
        if len(row['shots']) > 1:
            points = []
            for i in range(1, len(loaded)):
                step = app.analysis_work(loaded[i - 1][0], loaded[i][0], self.config, {}, (aligned(i - 1), aligned(i)), None, self.conf, self.radius)
                points.append(new_points(step))
                sequence.append({'shot': i, 'image': self.label(row['shots'][i - 1]), 'new_points': points[-1]})
            notes = assign_shots(result, points, max(2 * self.radius, 15))
            if notes:
                result['warnings'].extend(notes)
                if result.get('status') == 'AUTO':
                    result['status'] = 'NEEDS_REVIEW'
        result['shot_sequence'] = sequence
        return {'result': result, 'before': before, 'after': after, 'before_info': before_info, 'after_info': after_info,
                'shot_images': [image for image, _ in loaded[1:]], 'shot_infos': [info for _, info in loaded[1:]]}

    def job_done(self, value):
        row = self.jobs[self.index]
        code = row['person']['code']
        kind, data = value
        if kind == 'error':
            self.set_row(code, 'Lỗi: ' + data[:120], 'error')
            return self.advance()
        if 'failed' in data:
            name = Path(data['failed']).name
            answer = messagebox.askyesnocancel(
                'Không nắn được ảnh',
                f'{name}: {data["message"]}\n\nCó: vẫn dùng ảnh gốc (chưa nắn) để chấm.\nKhông: bỏ qua loạt của {row["person"]["name"]} (giữ Chờ).\nHủy: dừng chấm chuỗi ảnh.',
                parent=self)
            if answer is None:
                self.set_row(code, 'Chưa chấm (đã dừng)', 'missing')
                self.stop_requested = True
                return self.finish()
            if answer:
                self.use_original.add(data['failed'])
                return self.next_job()  # chấm lại đúng loạt này với ảnh gốc
            self.set_row(code, f'Bỏ qua: không nắn được {name}', 'error')
            return self.advance()
        try:
            payload = self.save(row, data)
        except Exception as exc:
            self.set_row(code, 'Lỗi khi lưu: ' + str(exc)[:120], 'error')
            return self.advance()
        flag = ' · cần kiểm tra' if payload.get('status') == 'NEEDS_REVIEW' else ''
        self.set_row(code, f'Đã chấm · {payload["total_score"]} điểm / {payload["total_holes"]} phát{flag}', 'scored')
        self.saved += 1
        self.advance()

    def advance(self):
        self.index += 1
        self.bar.configure(value=self.index)
        if self.sync:
            return self.next_job()
        self.after(10, self.next_job)

    def save(self, row, data):
        """Lưu loạt như khi mở tay hai ảnh: ảnh nháp, ảnh gốc, kết quả, đánh dấu đã chấm."""
        from storage import utc
        from core import sha
        app, person = self.app, row['person']
        round_id = str(uuid.uuid4())
        source = lambda p: f'previous_round:{self.previous["id"]}' if p == PREVIOUS else 'file:' + Path(p).name
        meta = {'shooter_code': person['code'], 'shooter': person['name'], 'unit': person['unit'],
                'lane': app.station_lane, 'series': app.lane_next_series(),
                'expected_shots': self.expected if self.expected is not None else len(row['shots']),
                'shooting_date': app.lane_day(), 'notes': '',
                'capture_sources': {'before': source(row['before']), 'after': source(row['after'])},
                'before_acquired_at': utc(), '_template_sha256': sha(app.template_path),
                '_draft_config': copy.deepcopy(self.config),
                'batch_import': {'id': self.batch_id, 'before': self.label(row['before']), 'after': self.label(row['after']),
                                 'shots': [self.label(p) for p in row['shots']], 'shots_per_person': len(row['shots'])},
                'before_rectification': data['before_info'], 'after_rectification': data['after_info'],
                'shot_rectifications': data.get('shot_infos', [])}
        app.store.capture(round_id, 'before', data['before'], meta)
        meta['after_acquired_at'] = utc()
        folder = app.store.capture(round_id, 'after', data['after'], meta)
        for kind in ('before', 'after'):
            path = row[kind]
            if path == PREVIOUS:
                origin = sorted((app.store.root / 'drafts' / self.previous['id']).glob('after_original.*'))
                path = str(origin[0]) if origin else None
            if path:
                try:
                    shutil.copyfile(path, folder / (kind + '_original' + Path(path).suffix.lower()))
                except OSError:
                    pass
        from core import write_image
        for i, path in enumerate(row['shots'], 1):  # giữ ảnh từng viên (đã nắn + ảnh gốc) để xem lại sau
            if i <= len(data.get('shot_images', [])):
                write_image(folder / f'shot{i}.png', data['shot_images'][i - 1])
            try:
                shutil.copyfile(path, folder / f'shot{i}_original{Path(path).suffix.lower()}')
            except OSError:
                pass
        _, payload = app.store_round(data['result'], meta, data['before'], data['after'], round_id)
        self.saved_payloads[person['code']] = payload
        state = app.queue_state
        if person['code'] not in state['completed']:
            state['completed'].append(person['code'])
            app.queue_save()
        app.lane_changed()   # màn hình chính cập nhật ngay ảnh toàn bệ
        return payload

    def finish(self):
        app = self.app
        self.running = False
        app.busy = False
        self.stop_button.configure(state='disabled')
        self.close_button.configure(text='Đóng', state='normal')
        self.go_button.configure(text='Đã xong', state='disabled')
        done = sum(1 for text, tag in self.results.values() if tag == 'scored')
        self.progress_text.set(f'Đã chấm {done}/{len(self.jobs)} loạt.' + (' Đã dừng theo yêu cầu.' if self.stop_requested else '')
                               + ' Loạt "cần kiểm tra" bấm vào ở màn hình chính để xem và sửa.')
        state = app.queue_state
        pending = next((i for i, p in enumerate(state['people']) if p['code'] not in state['completed'] and p['code'] not in self.absent), None)
        if pending is not None:
            state['active'] = pending
            app.queue_save()
            app.queue_apply_identity()
        app.vars['series'].set(str(app.lane_next_series()))
        app.queue_refresh()
        app.set_view('lane', force=True)
        app.status.set(f'Nạp chuỗi ảnh: đã chấm {done} loạt tại bệ {app.station_lane}.')
        if done and app.auto_sync.get() and app.password.get():
            app.guard(app.sync)

    def close(self):
        if self.running:
            if messagebox.askyesno('Đang chấm', 'Dừng sau loạt đang chấm? Các loạt đã chấm vẫn được lưu.', parent=self):
                self.stop()
            return
        self.destroy()

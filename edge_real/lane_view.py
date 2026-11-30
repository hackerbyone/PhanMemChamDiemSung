"""Xem theo bệ bắn của máy này.

Một bệ dùng chung MỘT tờ bia cho mọi loạt trong ngày; mỗi loạt có một người bắn.
- Chế độ "lane" (Toàn bệ): ảnh trước = bia lúc đầu bệ, ảnh sau = ảnh mới nhất với lỗ
  của từng loạt tô một màu riêng và nhãn "loạt:điểm".
- Chế độ "round:<id>": ảnh trước / sau của riêng một loạt đã lưu (đỏ = lỗ cũ, xanh = lỗ mới).
- Chế độ "current": loạt đang làm việc (chụp, tính điểm, sửa) như trước đây.
"""
import json
import unicodedata
from datetime import date, datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageTk

from annotations import markers, draw_markers, hole_labels, is_old, is_visible
from core import transform
from image_viewer import ZoomCanvas
from storage import atomic_json, LOCAL_TZ
from window_layout import center_window

# Màu từng loạt (BGR), tránh đỏ / xanh lá vốn dành cho lỗ cũ / lỗ mới.
PALETTE = [(221, 119, 127), (230, 140, 30), (20, 165, 235), (190, 70, 210),
           (190, 170, 20), (60, 90, 140), (140, 60, 40), (120, 120, 120)]
THUMB = 124
SELECTED_BORDER = '#2563EB'
CARD_BORDER = '#C9CED6'


def lane_color(index):
    return PALETTE[index % len(PALETTE)]


def hex_color(bgr):
    b, g, r = bgr
    return f'#{r:02x}{g:02x}{b:02x}'


def new_shots(payload):
    """Các phát mới (lỗ xanh) được tính điểm của một loạt: [(nhãn, điểm, lỗ), ...]."""
    holes = payload.get('detections', [])
    labels = hole_labels(holes)
    return [(labels[i], int(h.get('score', 0)), h) for i, h in enumerate(holes)
            if is_visible(h) and not is_old(h) and h.get('selected')]


def shots_text(payload, limit=12):
    shots = new_shots(payload)
    if not shots:
        return 'Không có phát mới'
    if any(h.get('shot') for _, _, h in shots):
        # Nạp chuỗi ảnh (một ảnh sau mỗi viên): biết đúng thứ tự viên bắn.
        shots = sorted(shots, key=lambda s: s[2].get('shot') or 99)
        parts = [f'Viên {h["shot"]}={score}' if h.get('shot') else f'{label}={score} (?)' for label, score, h in shots[:limit]]
    else:
        parts = [f'{label}={score}' for label, score, _ in shots[:limit]]
    if len(shots) > limit:
        parts.append('…')
    return 'Từng phát: ' + ' · '.join(parts)


def round_total(payload):
    return sum(score for _, score, _ in new_shots(payload))


def _font(size):
    for name in ('segoeui.ttf', 'arial.ttf', 'DejaVuSans.ttf'):
        for folder in (Path('C:/Windows/Fonts'), Path('/usr/share/fonts/truetype/dejavu')):
            path = folder / name
            if path.exists():
                return ImageFont.truetype(str(path), size), True
    return ImageFont.load_default(), False


def _ascii(text):
    text = text.replace('đ', 'd').replace('Đ', 'D')
    return ''.join(c for c in unicodedata.normalize('NFD', text) if not unicodedata.combining(c))


def draw_legend(image, rows):
    """Chú thích màu từng loạt ở góc trên trái (dùng PIL để hiển thị đúng tiếng Việt)."""
    if not rows:
        return image
    h, w = image.shape[:2]
    size = max(14, round(min(h, w) / 40))
    font, unicode_ok = _font(size)
    pil = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil, 'RGBA')
    texts = [t if unicode_ok else _ascii(t) for _, t in rows]
    line = size + max(6, size // 3)
    width = max(draw.textlength(t, font=font) for t in texts) + size * 2.2
    pad = size // 2
    draw.rectangle([pad, pad, pad + width, pad + line * len(rows) + pad], fill=(255, 255, 255, 215), outline=(60, 60, 60, 255))
    for i, ((bgr, _), text) in enumerate(zip(rows, texts)):
        y = pad + pad // 2 + i * line
        r = size // 2
        cx, cy = pad + size * .8, y + line / 2
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(bgr[2], bgr[1], bgr[0], 255))
        draw.text((pad + size * 1.6, y + (line - size) / 2 - 2), text, fill=(20, 20, 20, 255), font=font)
    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


def lane_composite(entries):
    """Ảnh trước / sau của cả bệ từ các loạt đã lưu (theo thứ tự bắn).

    entries: [(payload, {'before': ảnh, 'after': ảnh}), ...]
    Mọi lỗ được chiếu từ toạ độ mẫu về ảnh sau mới nhất, nên dù camera lệch giữa các
    loạt, lỗ của mỗi loạt vẫn nằm đúng chỗ trên tờ bia chung.
    """
    if not entries:
        return None, None
    first, first_images = entries[0]
    last, last_images = entries[-1]
    before = draw_markers(first_images['before'], markers(first, 'before'))
    after = last_images['after'].copy()
    h, w = after.shape[:2]
    inverse = np.linalg.inv(np.array(last['homography_after'], dtype=float))
    radius = max(8, round(min(h, w) * .012))
    scale = max(.5, min(h, w) / 1300)
    legend = []
    for k, (payload, _) in enumerate(entries):
        color = lane_color(k)
        shots = new_shots(payload)
        points = transform([hole['template_point'] for _, _, hole in shots], inverse) if shots else []
        for (label, score, _), point in zip(shots, points):
            x, y = (int(round(v)) for v in point)
            cv2.circle(after, (x, y), radius, color, 3, cv2.LINE_AA)
            text = f'{k + 1}:{score}'
            (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)
            pos = (max(0, min(w - tw - 2, x + radius + 3)), max(th + 2, min(h - 3, y - radius)))
            cv2.putText(after, text, pos, cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), 4, cv2.LINE_AA)
            cv2.putText(after, text, pos, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 2, cv2.LINE_AA)
        legend.append((color, f'Loạt {k + 1} · {payload.get("shooter", "")}: {round_total(payload)} điểm / {len(shots)} phát'))
    return before, draw_legend(after, legend)


def thumbnail(image, size=THUMB):
    im = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
    im.thumbnail((size, size))
    return ImageTk.PhotoImage(im)


class ViewOnly(tk.Toplevel):
    """Cửa sổ phóng to chỉ để xem (ảnh toàn bệ hoặc loạt đã lưu)."""

    def __init__(self, parent, image, title):
        super().__init__(parent)
        self.title(title + ' — chỉ xem')
        self.geometry('980x760')
        ttk.Label(self, text='Cuộn để phóng to; kéo để di chuyển. Muốn sửa loạt, mở loạt đó ở tab Lịch sử.').pack(anchor='w', padx=8, pady=4)
        self.zoom = ZoomCanvas(self)
        self.zoom.pack(fill='both', expand=True)
        ttk.Button(self, text='Vừa khung', command=self.zoom.fit).pack(anchor='w', padx=8, pady=6)
        center_window(self, parent)
        self.zoom.set_image(image)


class LaneView:
    """Tkinter mixin: bệ cố định của máy, xem toàn bệ / từng loạt, dải ảnh các loạt."""

    # ---------- bệ của máy ----------
    def lane_init(self):
        self.station_path = self.store.root / 'station.json'
        self.station_lane = self.lane_load_station()
        self.view_mode = 'lane'
        self.lane_entries = []
        self._lane_images = {}
        self._lane_thumbs = {}
        self._lane_composite = (None, None)
        self.view_images = {'before': None, 'after': None}
        self.gallery_cards = {}

    def lane_load_station(self):
        try:
            lane = int(json.loads(self.station_path.read_text(encoding='utf8')).get('lane', 1))
        except (OSError, ValueError, TypeError, AttributeError):
            lane = 1
        return lane if lane >= 1 else 1

    def lane_save_station(self):
        if self.before_image is not None:
            raise ValueError('Kết thúc hoặc bỏ loạt hiện tại trước khi đổi bệ của máy')
        try:
            lane = int(self.station_var.get().strip())
        except ValueError:
            raise ValueError('Số bệ phải là số nguyên dương')
        if lane < 1:
            raise ValueError('Số bệ phải là số nguyên dương')
        atomic_json(self.station_path, {'lane': lane})
        self.station_lane = lane
        self.vars['lane'].set(str(lane))
        self.lane_changed()
        self.vars['series'].set(str(self.lane_next_series()))
        self.status.set(f'Máy này cố định tại bệ {lane}.')

    def lane_day(self):
        try:
            return date.fromisoformat(self.vars['shooting_date'].get().strip()).isoformat()
        except ValueError:
            return datetime.now(LOCAL_TZ).date().isoformat()

    def lane_next_series(self):
        return len(self.lane_entries) + 1

    # ---------- dữ liệu ----------
    def lane_load_entries(self):
        day = self.lane_day()
        try:
            rows = self.store.list_rounds(day_from=day, day_to=day, lane=str(self.station_lane))
        except ValueError:
            rows = []
        entries = []
        for row in rows:
            if row.get('status') == 'DEMO':
                continue
            try:
                payload = self.store.load_payload(row['id'])
            except ValueError:
                continue
            if payload.get('demo') or not payload.get('homography_after'):
                continue
            entries.append(payload)
        entries.sort(key=lambda p: p.get('before_acquired_at') or p.get('created_at') or '')
        return entries

    def lane_images(self, payload):
        key = (payload['id'], payload.get('revision', 1))
        if key not in self._lane_images:
            self._lane_images[key] = self.store.load_round(payload['id'])[1]
        return self._lane_images[key]

    def lane_changed(self):
        """Đọc lại các loạt của bệ (sau khi lưu / đổi ngày / đổi bệ) rồi vẽ lại."""
        self.lane_entries = self.lane_load_entries()
        loaded = []
        for payload in self.lane_entries:
            try:
                loaded.append((payload, self.lane_images(payload)))
            except Exception:
                continue
        try:
            self._lane_composite = lane_composite(loaded)
        except Exception:
            self._lane_composite = (None, None)
        self._lane_loaded = loaded
        self._score_by_code = {}
        try:
            for row in self.store.list_rounds():  # mới nhất trước
                if row.get('status') != 'DEMO' and row.get('shooter_code'):
                    self._score_by_code.setdefault(row['shooter_code'], row.get('total_score'))
        except ValueError:
            pass
        if self.view_mode.startswith('round:') and self.lane_entry(self.view_mode[6:])[0] is None:
            self.view_mode = 'lane'
        self.lane_build_cards()
        if hasattr(self, 'queue_refresh'):
            self.queue_refresh()
        self.render_view(force=True)

    def lane_entry(self, ident):
        found = next(((p, im) for p, im in getattr(self, '_lane_loaded', []) if p['id'] == ident), None)
        if found:
            return found
        review = getattr(self, '_review_round', None)  # loạt ngày khác / bệ khác đang xem lại
        return review if review and review[0]['id'] == ident else (None, None)

    def round_label(self, payload):
        k = self.lane_index(payload['id'])
        if k is not None:
            return f'loạt {k + 1}'
        return f'loạt {payload.get("series", "")} · bệ {payload.get("lane", "")} · ngày {payload.get("shooting_date", "")}'

    def lane_index(self, ident):
        return next((i for i, p in enumerate(self.lane_entries) if p['id'] == ident), None)

    def lane_score_text(self, code):
        rounds = [p for p in self.lane_entries if p.get('shooter_code') == code]
        if rounds:
            return str(round_total(rounds[-1]))
        score = getattr(self, '_score_by_code', {}).get(code)
        return '' if score is None else str(score)

    def lane_view_for_person(self, code):
        """XEM LẠI (chỉ xem) loạt đã lưu gần nhất của người bắn, KHÔNG đổi người đang tới lượt.

        Ưu tiên loạt tại bệ trong ngày đang xem; nếu không có (bắn ngày khác / bệ khác) thì lấy
        loạt mới nhất của người đó trong máy.
        """
        rounds = [p for p in self.lane_entries if p.get('shooter_code') == code]
        if rounds:
            payload = rounds[-1]
        else:
            rows = [r for r in self.store.list_rounds() if r.get('shooter_code') == code and r.get('status') != 'DEMO']
            if not rows:
                self.status.set(f'Chưa tìm thấy kết quả đã lưu của {code} trên máy này.')
                return False
            payload = self.store.load_payload(rows[0]['id'])
            self._review_round = (payload, self.lane_images(payload))
        self.set_view('round:' + payload['id'])
        self.status.set(f'Đang xem lại loạt của {payload.get("shooter")} — chỉ xem, không sửa được ảnh hay thông tin người bắn.')
        return True

    def lane_review_title(self):
        """Tiêu đề đầu màn hình khi đang xem lại một loạt đã chấm (None nếu không xem lại)."""
        if not self.view_mode.startswith('round:'):
            return None
        payload, _ = self.lane_entry(self.view_mode[6:])
        if payload is None:
            return None
        return f'ĐANG XEM LẠI (chỉ xem): {payload.get("shooter", "")} ({payload.get("shooter_code", "")}) · {self.round_label(payload)}'

    def lane_review_form(self, payload):
        """Khi xem lại: ô thông tin hiện người được xem và khóa lại; thôi xem thì trả về người đang tới lượt."""
        entries = getattr(self, 'form_entries', None)
        if not entries:
            return
        if payload is None:
            if getattr(self, '_review_form_on', False):
                self._review_form_on = False
                locked = self.before_image is not None
                for key, entry in entries.items():
                    state = 'readonly' if key == 'lane' else ('disabled' if locked else 'normal')
                    entry.configure(textvariable=self.vars[key], state=state)
            return
        if not hasattr(self, 'review_vars'):
            self.review_vars = {key: tk.StringVar() for key in entries}
        values = {'shooter_code': payload.get('shooter_code'), 'shooter': payload.get('shooter'), 'unit': payload.get('unit'),
                  'lane': payload.get('lane'), 'series': payload.get('series'), 'expected': payload.get('expected_shots'),
                  'shooting_date': payload.get('shooting_date'), 'notes': payload.get('notes')}
        for key, entry in entries.items():
            value = values.get(key)
            self.review_vars[key].set('' if value is None else str(value))
            entry.configure(textvariable=self.review_vars[key], state='readonly')
        self._review_form_on = True

    # ---------- ảnh từng viên của người đang xem lại ----------
    def shots_build_strip(self, parent):
        """Dải ảnh: ảnh bắt đầu → sau viên 1 → sau viên 2 → … (chỉ hiện khi xem lại loạt nạp theo từng viên)."""
        box = ttk.LabelFrame(parent, text='Ảnh từng viên', padding=(4, 2))
        canvas = tk.Canvas(box, height=THUMB + 70, highlightthickness=0)
        canvas.bind('<Shift-MouseWheel>', lambda e: canvas.xview_scroll(-int(e.delta / 120), 'units'))
        xs = ttk.Scrollbar(box, orient='horizontal', command=canvas.xview)
        canvas.configure(xscrollcommand=xs.set)
        canvas.pack(fill='x'); xs.pack(fill='x')
        inner = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=inner, anchor='nw')
        inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all'),
                                                             height=max(THUMB + 70, inner.winfo_reqheight())))
        self.shots_box, self.shots_inner, self._shots_key, self._shot_frames = box, inner, None, {}
        return box

    def shot_image(self, payload, i):
        """Ảnh sau viên i đã nắn về khung ảnh mẫu; loạt cũ chưa lưu ảnh nắn thì nắn lại từ ảnh gốc một lần.

        Trả về (ảnh, đã nắn?) hoặc (None, False) nếu không có ảnh.
        """
        from core import read_image, write_image
        folder = self.store.root / 'drafts' / payload['id']
        saved = folder / f'shot{i}.png'
        if saved.exists():
            return read_image(saved), True
        originals = sorted(folder.glob(f'shot{i}_original.*'))
        if not originals:
            return None, False
        original = read_image(originals[0])
        try:
            from rectify import rectify
            out, _ = rectify(original, self.template, payload['config'])
        except ValueError:
            return original, False
        try:
            write_image(saved, out)   # lưu lại để lần sau mở nhanh
        except OSError:
            pass
        return out, True

    def shot_frames(self, payload):
        """[(tiêu đề, chú thích, ảnh đã vẽ dấu, ảnh gốc, thông tin nắn), ...]: ảnh bắt đầu rồi từng viên.

        Trả về [] khi loạt không được nạp theo từng viên (một ảnh / người, hoặc mở tay).
        """
        shots = (payload.get('batch_import') or {}).get('shots') or []
        if len(shots) < 2:
            return []
        key = (payload['id'], payload.get('revision', 1))
        if key in self._shot_frames:
            return self._shot_frames[key]
        from announce import clock_hour
        folder = self.store.root / 'drafts' / payload['id']
        original = lambda name: next(iter(sorted(folder.glob(name))), None)
        images = self.lane_entry(payload['id'])[1] or self.lane_images(payload)
        frames = [('Bắt đầu', (payload.get('batch_import') or {}).get('before', ''),
                   draw_markers(images['before'], markers(payload, 'before')), original('before_original.*'),
                   payload.get('before_rectification'))]
        holes = [hole for _, _, hole in new_shots(payload)]
        center = payload['config']['center']
        infos = payload.get('shot_rectifications') or []
        for i, name in enumerate(shots, 1):
            image, aligned = self.shot_image(payload, i)
            mine = [h for h in holes if h.get('shot') == i]
            caption = ', '.join('10 điểm' if h['score'] >= 10 else f'{h["score"]} điểm – {clock_hour(h["template_point"], center)} giờ'
                                for h in mine) or 'không có điểm chạm'
            if image is not None and aligned and image.shape[:2] == self.template.shape[:2]:
                items = [dict(point=h['template_point'], old=h.get('shot') != i, index=k, confidence=0,
                              label=f'V{h["shot"]}' if h.get('shot') != i else f'V{i}:{h["score"]}')
                         for k, h in enumerate(holes) if h.get('shot') and h['shot'] <= i]
                image = draw_markers(image, items)
            frames.append((f'Viên {i}', caption, image, original(f'shot{i}_original.*'), infos[i - 1] if i <= len(infos) else None))
        self._shot_frames[key] = frames
        return frames

    def shots_show(self, payload):
        box = getattr(self, 'shots_box', None)
        if box is None:
            return
        frames = self.shot_frames(payload) if payload else []
        if not frames:
            box.grid_remove(); self._shots_key = None
            return
        key = (payload['id'], payload.get('revision', 1))
        if key == self._shots_key:
            return box.grid()
        self._shots_key = key
        for child in self.shots_inner.winfo_children():
            child.destroy()
        self._shot_thumbs = []
        who = f'{payload.get("shooter", "")} ({payload.get("shooter_code", "")})'
        box.configure(text=f'Ảnh từng viên — {who}: bắt đầu → ' + ' → '.join(f'viên {i}' for i in range(1, len(frames)))
                           + ' (bấm ảnh để phóng to)')
        for title, caption, image, original, info in frames:
            card = tk.Frame(self.shots_inner, bg='white', highlightthickness=2, highlightbackground=CARD_BORDER, cursor='hand2')
            card.pack(side='left', padx=4, pady=3)
            tk.Frame(card, height=6, bg='#16A34A' if title != 'Bắt đầu' else '#6B7280').pack(fill='x')
            if image is not None:
                photo = thumbnail(image); self._shot_thumbs.append(photo)
                img = tk.Label(card, image=photo, bg='white', width=THUMB, height=THUMB)
            else:
                img = tk.Label(card, text='Không có ảnh', bg='#F3F4F6', fg='#6B7280', width=17, height=7)
            img.pack(padx=3, pady=(3, 0))
            tk.Label(card, text=title, bg='white', font=('Segoe UI', 9, 'bold')).pack()
            parts = caption.split(', ')
            short = ', '.join(parts[:2]) + (f' (+{len(parts) - 2})' if len(parts) > 2 else '')
            tk.Label(card, text=short, bg='white', fg='#4B5563', font=('Segoe UI', 8), wraplength=THUMB + 40).pack()
            zoom_title = f'{who} — {title}: {caption}'
            for widget in (card, *card.winfo_children()):
                widget.bind('<Button-1>', lambda e, im=image, t=zoom_title: self.guard(lambda: self.shot_zoom(im, t)))
            if original is not None:
                link = tk.Label(card, text='Xem ảnh gốc', bg='white', fg='#2563EB', cursor='hand2', font=('Segoe UI', 8, 'underline'))
                link.pack(pady=(0, 2))
                link.bind('<Button-1>', lambda e, o=original, i=info, t=zoom_title: self.guard(lambda: self.shot_original(o, i, t)))
        box.grid()

    def shot_zoom(self, image, title):
        if image is None:
            raise ValueError('Không có ảnh của viên này')
        window = self.zoom_windows.get('shot')
        if window and window.winfo_exists():
            window.destroy()
        self.zoom_windows['shot'] = ViewOnly(self, image, title)

    def shot_original(self, path, info, title):
        from core import read_image
        from original_view import OriginalView
        window = self.zoom_windows.get('shot_original')
        if window and window.winfo_exists():
            window.destroy()
        self.zoom_windows['shot_original'] = OriginalView(self, read_image(path), info, title='Ảnh gốc — ' + title)

    # ---------- dải ảnh các loạt ----------
    def lane_build_gallery(self, parent):
        box = ttk.LabelFrame(parent, text='Các loạt tại bệ', padding=(4, 2))
        self.gallery_box = box
        canvas = tk.Canvas(box, height=THUMB + 52, highlightthickness=0)
        xs = ttk.Scrollbar(box, orient='horizontal', command=canvas.xview)
        canvas.configure(xscrollcommand=xs.set)
        canvas.pack(fill='x')
        xs.pack(fill='x')
        inner = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=inner, anchor='nw')
        inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all'),
                                                             height=max(THUMB + 52, inner.winfo_reqheight())))
        canvas.bind('<Shift-MouseWheel>', lambda e: canvas.xview_scroll(-int(e.delta / 120), 'units'))
        self.gallery_inner = inner
        return box

    def _card(self, key, photo, title, subtitle, color):
        card = tk.Frame(self.gallery_inner, bg='white', highlightthickness=3, highlightbackground=CARD_BORDER, cursor='hand2')
        card.pack(side='left', padx=4, pady=3)
        tk.Frame(card, height=6, bg=color).pack(fill='x')
        if photo is not None:
            img = tk.Label(card, image=photo, bg='white', width=THUMB, height=THUMB)
        else:
            img = tk.Label(card, text='Chưa có ảnh sau', bg='#F3F4F6', fg='#6B7280', width=17, height=7)
        img.pack(padx=3, pady=(3, 0))
        tk.Label(card, text=title, bg='white', font=('Segoe UI', 9, 'bold')).pack()
        tk.Label(card, text=subtitle, bg='white', fg='#4B5563', font=('Segoe UI', 8)).pack(pady=(0, 2))
        for widget in (card, *card.winfo_children()):
            widget.bind('<Button-1>', lambda e, k=key: self.guard(lambda: self.set_view(k)))
        self.gallery_cards[key] = card

    def lane_build_cards(self):
        if not hasattr(self, 'gallery_inner'):
            return
        for child in self.gallery_inner.winfo_children():
            child.destroy()
        self.gallery_cards = {}
        self._lane_thumbs = {}
        self.gallery_box.configure(text=f'Các loạt tại bệ {self.station_lane} — ngày {self.lane_day()} (bấm để xem; "Toàn bệ" = cả tờ bia)')
        before, after = self._lane_composite
        total = sum(round_total(p) for p in self.lane_entries)
        photo = thumbnail(after) if after is not None else None
        self._lane_thumbs['lane'] = photo
        self._card('lane', photo, f'Toàn bệ {self.station_lane}', f'{len(self.lane_entries)} loạt · {total} điểm', '#374151')
        for k, (payload, images) in enumerate(getattr(self, '_lane_loaded', [])):
            key = 'round:' + payload['id']
            photo = thumbnail(draw_markers(images['after'], markers(payload, 'after')))
            self._lane_thumbs[key] = photo
            self._card(key, photo, f'Loạt {k + 1} · {payload.get("shooter", "")}',
                       f'{round_total(payload)} điểm · {len(new_shots(payload))} phát', hex_color(lane_color(k)))
        if self.before_image is not None and not (self.round_id and self.lane_index(self.round_id) is not None):
            im = self.after_image if self.after_image is not None else self.before_image
            photo = thumbnail(im)
            self._lane_thumbs['current'] = photo
            name = self.vars['shooter'].get().strip()
            self._card('current', photo, f'Loạt {self.lane_next_series()} · {name}', 'Đang bắn', '#CA8A04')
        self.lane_highlight()

    def lane_card_key(self):
        if self.view_mode == 'current':
            if self.round_id and self.lane_index(self.round_id) is not None:
                return 'round:' + self.round_id
            return 'current'
        return self.view_mode

    def lane_highlight(self):
        selected = self.lane_card_key()
        for key, card in self.gallery_cards.items():
            card.configure(highlightbackground=SELECTED_BORDER if key == selected else CARD_BORDER)

    # ---------- chọn chế độ xem ----------
    def set_view(self, mode, force=False):
        if mode.startswith('round:') and self.round_id and mode == 'round:' + self.round_id:
            mode = 'current'
        if mode == self.view_mode and not force:
            return
        self.view_mode = mode
        self.render_view(force=True)

    def _pane(self, kind, image, placeholder):
        widget = self.views[0 if kind == 'before' else 1]
        self.view_images[kind] = image
        if image is not None:
            self.show(widget, image)
        else:
            widget.source_image = None
            widget.configure(image='', text=placeholder)
            widget.image = None

    def render_view(self, force=False):
        if not hasattr(self, 'views'):
            return
        mode = self.view_mode
        if mode == 'lane':
            before, after = self._lane_composite
            n = len(self.lane_entries)
            self.pane_titles['before'].set(f'Ảnh TRƯỚC — cả bệ {self.station_lane} (bia lúc đầu bệ)')
            self.pane_titles['after'].set(f'Ảnh SAU — cả bệ {self.station_lane} (mới nhất, sau loạt {n})' if n else f'Ảnh SAU — cả bệ {self.station_lane}')
            empty = f'Bệ {self.station_lane} chưa có loạt nào được chấm ngày {self.lane_day()}'
            self._pane('before', before, empty)
            self._pane('after', after, empty)
            self.hint.set('TOÀN BỆ: một tờ bia dùng chung • Mỗi loạt một màu, nhãn "loạt:điểm" • Bấm một người bắn hoặc một ảnh loạt bên dưới để xem riêng • Bấm ảnh để phóng to')
            if n:
                total = sum(round_total(p) for p in self.lane_entries)
                per = ' | '.join(f'L{k + 1} {p.get("shooter", "")}: {round_total(p)}' for k, p in enumerate(self.lane_entries))
                self.summary.set(f'Bệ {self.station_lane}: {n} loạt đã chấm • Tổng {total} điểm • TB {total / n:.1f}/loạt  ({per})')
            else:
                self.summary.set(f'Bệ {self.station_lane}: chưa có loạt nào. Chọn người bắn rồi chụp hoặc mở ảnh trước.')
        elif mode.startswith('round:'):
            payload, images = self.lane_entry(mode[6:])
            if payload is None:
                self.view_mode = 'lane'
                return self.render_view(force=True)
            label = self.round_label(payload)
            who = f'{payload.get("shooter", "")} ({payload.get("shooter_code", "")})'
            self.pane_titles['before'].set(f'Ảnh TRƯỚC — {label} · {who}')
            self.pane_titles['after'].set(f'Ảnh SAU — {label} · {who}')
            self._pane('before', draw_markers(images['before'], markers(payload, 'before')), 'Chưa có ảnh')
            self._pane('after', draw_markers(images['after'], markers(payload, 'after')), 'Chưa có ảnh')
            self.hint.set('XEM LẠI (chỉ xem) • Đỏ: lỗ cũ (của các loạt trước) • Xanh: lỗ mới của loạt này, nhãn "Mx:điểm" • Bấm ảnh để phóng to')
            shots = new_shots(payload)
            self.summary.set(f'{label[0].upper() + label[1:]} · {who}: {shots_text(payload)}  →  Tổng {round_total(payload)} điểm / {len(shots)} phát')
        else:
            self.render_current()
        reviewed = self.lane_entry(self.view_mode[6:])[0] if self.view_mode.startswith('round:') else None
        self.lane_review_form(reviewed)
        self.shots_show(reviewed)   # dải "Ảnh từng viên" khi xem lại người nạp theo từng viên
        if hasattr(self, 'queue_update_header'):
            self.queue_update_header()
        if hasattr(self, 'refresh_original_buttons'):
            self.refresh_original_buttons()
        self.lane_highlight()
        self.lane_sync_selection()
        if hasattr(self, 'announce_refresh'):
            self.announce_refresh()

    def render_current(self):
        name = self.vars['shooter'].get().strip()
        code = self.vars['shooter_code'].get().strip()
        series = self.vars['series'].get().strip()
        who = f' · {name} ({code})' if name else ''
        self.pane_titles['before'].set(f'Ảnh TRƯỚC — loạt {series}{who}' if name else 'Ảnh TRƯỚC / camera')
        self.pane_titles['after'].set(f'Ảnh SAU — loạt {series}{who}' if name else 'Ảnh SAU — cũ & mới')
        self.hint.set('Đỏ: lỗ cũ (của các loạt trước) • Xanh: lỗ mới, nhãn "Mx:điểm" • Bấm ảnh để phóng to (chỉ xem; chỉnh sửa kết quả tại giao diện web)')
        for i, kind in enumerate(('before', 'after')):
            if getattr(self, kind + '_image') is None:
                frame = self.frame if kind == 'before' and self.cap else None
                self._pane(kind, frame, 'Chưa có ảnh — chụp hoặc mở ảnh ' + ('trước' if kind == 'before' else 'sau'))
        self.refresh_images()
        if self.result:
            self.summary.set(self.result_summary())
        elif self.before_image is not None:
            self.summary.set('Đã lưu ảnh trước. Kết thúc loạt thì chụp ảnh sau.')
        elif hasattr(self, 'queue_update_header'):
            self.queue_update_header()

    def lane_selection_target(self):
        """Dòng của bảng người bắn ứng với chế độ xem hiện tại (hoặc None)."""
        table = getattr(self, 'queue_table', None)
        if table is None or not table.exists('lane'):
            return None
        if self.view_mode == 'lane':
            return 'lane'
        if self.view_mode.startswith('round:'):
            payload, _ = self.lane_entry(self.view_mode[6:])
            code = payload.get('shooter_code') if payload else None
            return next((iid for iid in table.get_children() if iid != 'lane' and table.set(iid, 'code') == code), None)
        if self.queue_state:
            active = str(self.queue_state['active'])
            person = self.queue_state['people'][self.queue_state['active']]
            if table.exists(active) and self.vars['shooter_code'].get().strip() == person['code']:
                return active
        return None

    def lane_sync_selection(self):
        """Dòng được chọn ở bảng người bắn luôn khớp với chế độ xem."""
        table = getattr(self, 'queue_table', None)
        if table is None or not table.exists('lane'):
            return
        target = self.lane_selection_target()
        current = table.selection()
        if target is None:
            if current:
                self._updating_queue_ui = True
                try:
                    table.selection_remove(*current)
                finally:
                    self._updating_queue_ui = False
            return
        if current != (target,):
            self._updating_queue_ui = True
            try:
                table.selection_set(target)
                table.focus(target)
                table.see(target)
            finally:
                self._updating_queue_ui = False

    # ---------- ảnh gốc của loạt đang xem ----------
    def lane_original_round(self, kind):
        """Loạt có ảnh gốc ứng với khung đang xem (chế độ toàn bệ / từng loạt), hoặc None."""
        if self.view_mode.startswith('round:'):
            return self.lane_entry(self.view_mode[6:])[0]
        if self.view_mode == 'lane' and self.lane_entries:
            # Toàn bệ: ảnh trước = bia lúc đầu bệ (loạt đầu), ảnh sau = ảnh mới nhất (loạt cuối).
            return self.lane_entries[0 if kind == 'before' else -1]
        return None

    def lane_original_file(self, kind):
        payload = self.lane_original_round(kind)
        if not payload:
            return None
        files = sorted((self.store.root / 'drafts' / payload['id']).glob(kind + '_original.*'))
        return files[0] if files else None

    def lane_show_original(self, kind):
        from core import read_image
        from original_view import OriginalView
        payload = self.lane_original_round(kind)
        path = self.lane_original_file(kind)
        name = 'trước' if kind == 'before' else 'sau'
        if path is None:
            raise ValueError(f'Loạt này không có ảnh gốc của ảnh {name} (ảnh chụp bằng camera, '
                             'hoặc loạt được lưu trước khi phần mềm giữ ảnh gốc).')
        label = self.round_label(payload)
        who = f'{payload.get("shooter", "")} ({payload.get("shooter_code", "")})'
        if self.view_mode == 'lane':
            title = (f'Ảnh gốc — bia lúc đầu bệ {self.station_lane} (ảnh trước loạt 1 · {who})' if kind == 'before'
                     else f'Ảnh gốc — ảnh mới nhất của bệ {self.station_lane} (ảnh sau {label} · {who})')
        else:
            title = f'Ảnh gốc — ảnh {name} · {label} · {who}'
        window = self.zoom_windows.get('original_' + kind)
        if window and window.winfo_exists():
            window.destroy()
        self.zoom_windows['original_' + kind] = OriginalView(self, read_image(path), payload.get(kind + '_rectification'), title=title)

    def pane_clicked(self, kind):
        if self.view_mode == 'current':
            return self.open_image(kind)
        image = self.view_images.get(kind)
        if image is None:
            raise ValueError('Chưa có ảnh để phóng to')
        key = 'view_' + kind
        window = self.zoom_windows.get(key)
        if window and window.winfo_exists():
            window.destroy()
        self.zoom_windows[key] = ViewOnly(self, image, self.pane_titles[kind].get())

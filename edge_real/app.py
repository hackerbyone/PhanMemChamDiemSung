"""Automatic pair capture workflow. Advanced editing stays off the main path."""
import copy
import json
import os
import queue
import threading
import uuid
import webbrowser
from datetime import datetime,date
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
import cv2
import numpy as np
from PIL import Image,ImageTk
from core import read_image,sha,validate_config,overlay,analyze,Detector,score_point,align,transform,prealigned_quality
from annotations import markers,draw_markers,hole_labels,is_old
from core import rescore_result
from storage import Store,utc,atomic_json,LOCAL_TZ
from template_geometry import load_or_extract
from score_map import attach_map
from picker import Picker
from management import Management
from shooter_queue import ShooterQueue
from lane_view import LaneView,shots_text
from batch_import import BatchDialog,IMAGE_TYPES
from announce import Announcer
from image_viewer import Inspection,ImagePreview
import shutil
from rectify import rectify
from original_view import OriginalView
ROOT=Path(__file__).resolve().parents[1]

class App(Announcer,LaneView,ShooterQueue,Management,tk.Tk):
    def __init__(self):
        super().__init__();self.title('Chấm điểm bia — Tự động v2 / CPU');self.geometry(f'1280x{min(900,self.winfo_screenheight()-90)}');self.minsize(1050,680)
        self.template_path=ROOT/'assets/Biaso4.png';self.template=read_image(self.template_path);self.config_path=ROOT/'target_config.json';self.config=None;self.default_config=None
        self.before_image=None;self.after_image=None;self.result=None;self.busy=False;self.cap=None;self.frame=None
        self.detector=None;self.pairs=None;self.round_id=None;self.meta=None;self.saved=False;self.messages=queue.Queue();self.store=Store(ROOT/'data')
        self.lane_init()
        self.expected_revision=None;self.inspector=None;self.recovery_offered=False;self.before_preview=[];self.zoom_windows={}
        self.vars={};self.identity_entries=[];self.form_entries={};self.photos=[];self.before_original=None;self.after_original=None;self.original_buttons={}
        style=ttk.Style();style.configure('Title.TLabel',font=('Segoe UI',17,'bold'));style.configure('TButton',padding=6)
        style.configure('PanelTitle.TLabel',font=('Segoe UI',9,'bold'));style.configure('Compact.TButton',padding=(8,2))
        top_bar=ttk.Frame(self);top_bar.pack(fill='x',padx=16,pady=(12,3))
        ttk.Label(top_bar,text='Chấm điểm tự động từ hai ảnh',style='Title.TLabel').pack(side='left')
        self.queue_header=tk.StringVar(value='CHƯA CHỌN NGƯỜI BẮN')
        ttk.Label(top_bar,textvariable=self.queue_header,font=('Segoe UI',11,'bold'),foreground='#166534').pack(side='right',padx=8)
        self.notebook=ttk.Notebook(self);self.notebook.pack(fill='both',expand=True,padx=12,pady=8)
        main_tab=ttk.Frame(self.notebook);advanced=ttk.Frame(self.notebook);self.notebook.add(main_tab,text='Loạt bắn');self.notebook.add(advanced,text='Thiết lập & kiểm tra')
        main_tab.columnconfigure(1,weight=1);main_tab.rowconfigure(0,weight=1)
        sidebar=ttk.Frame(main_tab,width=325);sidebar.grid(row=0,column=0,sticky='ns',padx=(0,10));sidebar.grid_propagate(False)
        sidebar.rowconfigure(0,weight=1);sidebar.columnconfigure(0,weight=1)
        scroll=tk.Canvas(sidebar,highlightthickness=0,width=308);sb=ttk.Scrollbar(sidebar,orient='vertical',command=scroll.yview)
        scroll.configure(yscrollcommand=sb.set);scroll.grid(row=0,column=0,sticky='nsew');sb.grid(row=0,column=1,sticky='ns')
        controls=ttk.Frame(scroll);content=scroll.create_window((0,0),window=controls,anchor='nw')
        controls.bind('<Configure>',lambda e:scroll.configure(scrollregion=scroll.bbox('all')))
        scroll.bind('<Configure>',lambda e:scroll.itemconfigure(content,width=e.width))
        def _scroll_sidebar(e):
            if self.notebook.index('current')!=0 or e.widget==getattr(self,'queue_table',None):return
            x,y=self.winfo_pointerxy()
            if sidebar.winfo_rootx()<=x<=sidebar.winfo_rootx()+sidebar.winfo_width() and sidebar.winfo_rooty()<=y<=sidebar.winfo_rooty()+sidebar.winfo_height():
                scroll.yview_scroll(-int(e.delta/120),'units')
        self.bind('<MouseWheel>',_scroll_sidebar)
        form=ttk.LabelFrame(controls,text='Người bắn & loạt bắn',padding=6);form.pack(fill='x',pady=(4,6))
        queue_holder=ttk.Frame(form);queue_holder.grid(row=0,column=0,columnspan=2,sticky='ew',pady=(0,4))
        for row,(key,label,default) in enumerate([('shooter_code','Mã',''),('shooter','Họ tên',''),('unit','Đơn vị',''),('lane','Bệ bắn',str(self.station_lane)),('series','Loạt','1'),('expected','Số phát',''),('shooting_date','Ngày bắn',datetime.now(LOCAL_TZ).date().isoformat()),('notes','Ghi chú','')],1):
            ttk.Label(form,text=label).grid(row=row,column=0,sticky='w',pady=2,padx=(0,6));v=tk.StringVar(value=default);self.vars[key]=v
            entry=ttk.Entry(form,textvariable=v,width=19);entry.grid(row=row,column=1,sticky='ew',pady=2);self.form_entries[key]=entry
            if key=='lane':entry.configure(state='readonly')  # bệ cố định theo máy (tab Thiết lập)
            else:self.identity_entries.append(entry)
        form.columnconfigure(1,weight=1)
        self.build_queue_panel(queue_holder)
        actions=ttk.LabelFrame(controls,text='Điều khiển',padding=6);actions.pack(fill='x')
        for name,cmd in [('Mở / đóng camera',self.camera),('1. Chụp TRƯỚC',lambda:self.capture('before')),('2. Chụp SAU & tính điểm',lambda:self.capture('after')),('Mở ảnh trước',lambda:self.load('before')),('Mở ảnh sau & tính điểm',lambda:self.load('after')),('Tính lại / thử lại',self.run_analysis),('Loạt tiếp theo',self.reset),('Người tiếp theo',self.queue_next_or_reset),('Thử hai ảnh mẫu',self.demo)]:
            self.button(actions,name,cmd).pack(fill='x',pady=1)
        main=ttk.Frame(main_tab);main.grid(row=0,column=1,sticky='nsew');main.columnconfigure(0,weight=1);main.rowconfigure(1,weight=1)
        self.hint=tk.StringVar(value='Đỏ: lỗ cũ • Xanh: lỗ mới • Bấm ảnh để phóng to (chỉ xem; chỉnh sửa kết quả tại giao diện web)')
        self.pane_titles={}
        hint_lbl=ttk.Label(main,textvariable=self.hint,wraplength=760)
        hint_lbl.grid(row=0,column=0,sticky='ew',pady=(4,4))
        hint_lbl.bind('<Configure>',lambda e,w=hint_lbl:w.configure(wraplength=max(320,e.width-8)))
        panels=ttk.Frame(main);panels.grid(row=1,column=0,sticky='nsew');panels.rowconfigure(0,weight=1);self.views=[]
        for i,(kind,label) in enumerate((('before','Ảnh TRƯỚC / camera'),('after','Ảnh SAU — cũ & mới'))):
            panels.columnconfigure(i,weight=1,uniform='images')
            p=ttk.Frame(panels,relief='groove',borderwidth=1,padding=4,width=300,height=350);p.grid(row=0,column=i,sticky='nsew',padx=3);p.pack_propagate(False)
            hdr=ttk.Frame(p);hdr.pack(fill='x',pady=(0,3))
            self.pane_titles[kind]=tk.StringVar(value=label)
            ttk.Label(hdr,textvariable=self.pane_titles[kind],style='PanelTitle.TLabel').pack(side='left',padx=(2,4))
            btn=ttk.Button(hdr,text='Xem ảnh gốc',style='Compact.TButton',state='disabled',command=lambda k=kind:self.guard(lambda:self.show_original(k)))
            btn.pack(side='right');self.original_buttons[kind]=btn
            v=ttk.Label(p,text='Chưa có ảnh',anchor='center',cursor='hand2');v.pack(fill='both',expand=True);self.views.append(v)
            v.bind('<Button-1>',lambda e,k=kind:self.guard(lambda:self.pane_clicked(k)))
            v.bind('<Configure>',lambda e,w=v:self.resize_preview(w))
        self.shots_build_strip(main).grid(row=2,column=0,sticky='ew',pady=(6,0));self.shots_box.grid_remove()
        self.lane_build_gallery(main).grid(row=3,column=0,sticky='ew',pady=(6,0))
        bottom=ttk.Frame(main);bottom.grid(row=4,column=0,sticky='ew',pady=(6,2));bottom.columnconfigure(0,weight=1)
        self.summary=tk.StringVar(value='Đang nạp bản đồ điểm…')
        summary_lbl=ttk.Label(bottom,textvariable=self.summary,font=('Segoe UI',11,'bold'),wraplength=650)
        summary_lbl.grid(row=0,column=0,sticky='ew',padx=(4,8))
        summary_lbl.bind('<Configure>',lambda e,w=summary_lbl:w.configure(wraplength=max(240,e.width-12)))
        self.announce_init(bottom);self.announce_button.grid(row=0,column=1,sticky='e',padx=(0,8))
        self.button(bottom,'Mở kết quả trên Server',lambda:webbrowser.open(self.url.get().rstrip('/')+'/real')).grid(row=0,column=2,sticky='e')
        self.build_inspection_table(main)
        self.url=tk.StringVar(value='http://127.0.0.1:8000');self.password=tk.StringVar();self.auto_sync=tk.BooleanVar(value=True)
        self.vars['camera']=tk.StringVar(value='0');self.vars['confidence']=tk.StringVar(value='.25');self.vars['radius']=tk.StringVar(value='12')
        settings=ttk.LabelFrame(advanced,text='Thiết lập một lần');settings.pack(fill='x',padx=8,pady=8)
        for row,(label,var) in enumerate([('Chỉ số camera USB',self.vars['camera']),('Ngưỡng YOLO',self.vars['confidence']),('Khoảng ghép lỗ (pixel mẫu)',self.vars['radius']),('Server',self.url),('Mật khẩu quản lý',self.password)]):
            ttk.Label(settings,text=label).grid(row=row,column=0,sticky='w',padx=8,pady=5);ttk.Entry(settings,textvariable=var,width=40,show='*' if row==4 else '').grid(row=row,column=1,sticky='w',padx=8)
        ttk.Checkbutton(settings,text='Tự gửi kết quả sau khi lưu (cần mật khẩu; mất mạng sẽ giữ hàng đợi)',variable=self.auto_sync).grid(row=5,columnspan=2,sticky='w',padx=8,pady=5)
        self.button(settings,'Gửi lại các loạt đang chờ',self.sync).grid(row=6,column=1,sticky='w',pady=6)
        station=ttk.LabelFrame(advanced,text='Bệ bắn của máy này');station.pack(fill='x',padx=8,pady=8)
        self.station_var=tk.StringVar(value=str(self.station_lane))
        ttk.Label(station,text='Số bệ (cố định cho máy)').grid(row=0,column=0,sticky='w',padx=8,pady=5);ttk.Entry(station,textvariable=self.station_var,width=8).grid(row=0,column=1,sticky='w',padx=8)
        self.button(station,'Lưu bệ của máy',self.lane_save_station).grid(row=0,column=2,sticky='w',padx=8)
        ttk.Label(station,text='Mọi loạt chụp trên máy này được ghi vào bệ này. Tab Loạt bắn hiển thị toàn bộ các loạt của bệ trong ngày bắn.').grid(row=1,column=0,columnspan=3,sticky='w',padx=8,pady=(0,6))
        tools=ttk.LabelFrame(advanced,text='Chỉ dùng khi cần kiểm tra hoặc sửa');tools.pack(fill='x',padx=8,pady=8)
        for row,(name,cmd) in enumerate([('Nạp lại bản đồ điểm',self.rebuild_template),('Căn chỉnh thủ công khi tự động thất bại',self.manual),('Xem hai ảnh chồng với mẫu',self.inspect),('Xác nhận đã kiểm tra kết quả',self.review),('Mở giao diện kiểm tra trên Web',lambda:webbrowser.open(self.url.get().rstrip('/')+'/real'))]):self.button(tools,name,cmd).grid(row=row,column=0,sticky='w',padx=8,pady=3)
        ttk.Label(tools,text='Chỉnh sửa, di chuyển, đổi màu hoặc xóa lỗ và bảng kiểm tra từng lỗ thực hiện tại giao diện web (/real).\nLỗ trúng chồng hoàn toàn không thể đếm chắc chắn từ hai ảnh.',wraplength=460).grid(row=0,column=1,rowspan=5,padx=15)
        self.status=tk.StringVar(value='Đang nạp bản đồ điểm…');ttk.Label(self,textvariable=self.status,wraplength=1100).pack(fill='x',padx=16,pady=(0,10))
        self.build_management()
        self.queue_restore()
        self.lane_changed();self.vars['series'].set(str(self.lane_next_series()))
        self.vars['shooting_date'].trace_add('write',lambda *_:self.after_idle(self.shooting_date_changed))
        self.after(100,self.poll);self.protocol('WM_DELETE_WINDOW',self.close)
        self.task(lambda:load_or_extract(ROOT/'assets/Biaso4.png',self.config_path),self.geometry_done,'Đang nạp bản đồ điểm…')
    def build_inspection_table(self,parent):
        """Bảng kiểm tra từng lỗ (tạm ẩn khỏi tab Loạt bắn để ưu tiên vùng xem hai ảnh bia)."""
        rows=ttk.Frame(parent);rows.columnconfigure(0,weight=1)
        self.inspection_panel=rows
        self.tree=ttk.Treeview(rows,columns=('number','take','score','conf','status'),show='headings',height=7)
        for key,label,width in [('number','Số lỗ',65),('take','Tính điểm',75),('score','Điểm',55),('conf','Tin cậy',75),('status','Đối chiếu / lưu ý',330)]:
            self.tree.heading(key,text=label);self.tree.column(key,width=width,minwidth=50,stretch=key=='status')
        self.tree.grid(row=0,column=0,sticky='nsew');ys=ttk.Scrollbar(rows,command=self.tree.yview);ys.grid(row=0,column=1,sticky='ns');self.tree.configure(yscrollcommand=ys.set)
        self.tree.bind('<Escape>',lambda e:self.tree.selection_remove(*self.tree.selection()))
        self.tree.bind('<<TreeviewSelect>>',lambda e:self.selection_changed())
        self.tree.bind('<Double-1>',lambda e:self.guard(self.open_inspection))
    def batch_open(self):
        """Chọn nhiều ảnh liên tiếp của bệ rồi mở hộp thoại ghép ảnh với người bắn trong danh sách."""
        if not self.default_config:raise ValueError('Bản đồ điểm chưa nạp xong')
        if not self.queue_state:raise ValueError('Nạp danh sách CSV người bắn trước, rồi mới nạp chuỗi ảnh')
        if self.before_image is not None and not self.reset():return
        paths=filedialog.askopenfilenames(title='Chọn các ảnh liên tiếp của bệ (ảnh đầu bệ, sau loạt 1, sau loạt 2…)',filetypes=[('Ảnh',' '.join('*'+t for t in IMAGE_TYPES))])
        if not paths:return
        window=getattr(self,'batch_window',None)
        if window is not None and window.winfo_exists():window.destroy()
        self.batch_window=BatchDialog(self,paths)
    def shooting_date_changed(self):
        if self.before_image is not None or getattr(self,'_updating_queue_ui',False):return
        try:date.fromisoformat(self.vars['shooting_date'].get().strip())
        except ValueError:return
        self.lane_changed();self.vars['series'].set(str(self.lane_next_series()))
    def button(self,parent,label,func):return ttk.Button(parent,text=label,command=lambda:self.guard(func))
    def guard(self,func):
        if self.busy:return
        try:func()
        except Exception as e:self.status.set(str(e));messagebox.showerror('Không hoàn tất',str(e))
    def show(self,widget,im):
        widget.source_image=im.copy();self.resize_preview(widget)
    def resize_preview(self,widget):
        im=getattr(widget,'source_image',None)
        if im is None:return
        p=Image.fromarray(cv2.cvtColor(im,cv2.COLOR_BGR2RGB));p.thumbnail((max(100,widget.winfo_width()-8),max(100,widget.winfo_height()-8)))
        photo=ImageTk.PhotoImage(p);widget.configure(image=photo,text='');widget.image=photo
    def task(self,func,done,text='Đang xử lý…'):
        self.busy=True;self.status.set(text)
        def run():
            try:self.messages.put((done,func(),None))
            except Exception as e:self.messages.put((done,None,str(e)))
        threading.Thread(target=run,daemon=True).start()
    def poll(self):
        try:
            done,value,error=self.messages.get_nowait();self.busy=False
            if error:self.status.set('Không hoàn tất: '+error);messagebox.showerror('Cần kiểm tra',error)
            else:self.guard(lambda:done(value))
        except queue.Empty:pass
        self.after(100,self.poll)
    def geometry_done(self,c):
        self.config=c;self.default_config=copy.deepcopy(c);self.summary.set('Chọn người bắn rồi chụp hoặc mở ảnh trước.');self.queue_update_header();self.render_view()
        self.status.set('Sẵn sàng. Đã nạp bản đồ điểm Score.png.')
        if not self.recovery_offered:self.recovery_offered=True;self.after(150,lambda:self.guard(self.offer_recovery))
    def rebuild_template(self):
        if self.before_image is not None:raise ValueError('Hãy kết thúc hoặc bỏ loạt hiện tại trước khi đổi cấu hình')
        self.task(lambda:load_or_extract(self.template_path,self.config_path),self.geometry_done)
    def camera(self):
        if self.cap:self.cap.release();self.cap=None;self.frame=None;self.refresh_images();return
        number=int(self.vars['camera'].get());backends=[cv2.CAP_DSHOW,cv2.CAP_MSMF] if os.name=='nt' else [cv2.CAP_ANY]
        for backend in backends:
            cap=cv2.VideoCapture(number,backend)
            if cap.isOpened():self.cap=cap;break
            cap.release()
        if not self.cap:raise ValueError('Không mở được USB camera. Thử chỉ số khác tại Thiết lập; đóng ứng dụng đang dùng camera.')
        self.set_view('current');self.tick()
    def tick(self):
        if not self.cap:return
        ok,frame=self.cap.read();self.frame=frame if ok else None
        if ok and self.before_image is None and self.view_mode=='current':self.show(self.views[0],frame)
        self.after(100,self.tick)
    def read_meta(self):
        m={k:self.vars[k].get().strip() for k in ['shooter_code','shooter','unit','lane','series']}
        if any(not v for v in m.values()):raise ValueError('Điền mã, họ tên, đơn vị, bệ bắn và loạt trước khi chụp')
        m['lane']=int(m['lane']);m['series']=int(m['series']);e=self.vars['expected'].get().strip();m['expected_shots']=int(e) if e else None
        if m['lane']<1 or m['series']<1 or (m['expected_shots'] is not None and m['expected_shots']<0):raise ValueError('Bệ/loạt phải dương; số phát không âm')
        try:m['shooting_date']=date.fromisoformat(self.vars['shooting_date'].get().strip()).isoformat()
        except ValueError:raise ValueError('Ngày bắn phải là ngày hợp lệ dạng YYYY-MM-DD')
        if any(len(m[k])>200 for k in ('shooter_code','shooter','unit')):raise ValueError('Mã, họ tên, đơn vị tối đa 200 ký tự')
        m['notes']=self.vars['notes'].get().strip()
        return m
    def check_can_set(self,kind):
        if getattr(self,'view_mode','current').startswith('round:'):raise ValueError('Đang xem lại loạt đã chấm (chỉ xem). Bấm "TOÀN BỆ" hoặc người đang tới lượt để tiếp tục chụp.')
        if not self.config:raise ValueError('Bản đồ điểm chưa nạp xong')
        if self.saved:raise ValueError('Loạt đã lưu; bấm Loạt tiếp theo hoặc Người tiếp theo để chụp tiếp. Muốn sửa, dùng tab Thiết lập.')
        if kind=='before':
            if self.before_image is not None:raise ValueError('Đã có ảnh trước. Bấm Loạt tiếp theo nếu muốn bắt đầu lại.')
            return self.read_meta()
        if self.before_image is None:raise ValueError('Cần ảnh trước loạt')
    def set_image(self,kind,im,source,preview=True,extra=None):
        self.check_can_set(kind)
        if kind=='before':
            self.meta=self.read_meta();self.queue_check_before(source);self.meta['capture_sources']={'before':source};self.meta['before_acquired_at']=utc();self.round_id=str(uuid.uuid4())
            self.meta['_template_sha256']=sha(self.template_path);self.meta['_draft_config']=copy.deepcopy(self.config)
            self.before_image=im.copy()
            for e in self.identity_entries:e.configure(state='disabled')
        else:
            self.meta['after_acquired_at']=utc();self.meta['capture_sources']['after']=source;self.after_image=im.copy()
        self.meta.pop(kind+'_rectification',None)
        if extra:self.meta.update(extra)
        self.store.capture(self.round_id,kind,im,self.meta);self.set_view('current');self.show(self.views[0 if kind=='before' else 1],im);self.pairs=None
        self.lane_build_cards()
        if kind=='after':self.run_analysis()
        else:
            self.summary.set('Đã lưu ảnh trước. Kết thúc loạt thì chụp ảnh sau.');self.status.set('Ảnh trước đã được lưu ngay trên máy.')
            if preview:self.detect_before()
    def detect_before(self):
        image=self.before_image.copy();conf=float(self.vars['confidence'].get());rectified=self.rectification('before')
        def work():
            if self.detector is None:self.detector=Detector(ROOT/'assets/best.pt')
            H=prealigned_quality(image,self.template)[0] if rectified else align(image,self.template)[0];height,width=self.template.shape[:2]
            holes=self.detector.detect(cv2.warpPerspective(image,H,(width,height)),conf)
            points=transform([h['point'] for h in holes],np.linalg.inv(H))
            return [dict(point=p,label=f'C{i+1}',old=True,index=i,confidence=h.get('confidence',0)) for i,(h,p) in enumerate(zip(holes,points))]
        def done(items):
            self.before_preview=items;self.refresh_images();self.tree.delete(*self.tree.get_children())
            for item in items:self.tree.insert('','end',iid=str(item['index']),values=(item['label'],'Không','—',f"{item['confidence']:.0%}",'Lỗ cũ trên ảnh trước'))
            self.summary.set(f'Ảnh trước: {len(items)} lỗ cũ (đỏ). Sẵn sàng chụp ảnh sau.')
        self.task(work,done,'Đang nhận diện các lỗ cũ trên ảnh trước…')
    def capture(self,kind):
        if self.frame is None:raise ValueError('Mở camera trước; chưa có khung hình hợp lệ')
        self.set_image(kind,self.frame,'usb_camera')
    def load(self,kind):
        """Mở ảnh từ máy: nắn thẳng, cắt bỏ cảnh vật (rectify.py) rồi mới dùng; giữ bản sao ảnh gốc."""
        self.check_can_set(kind)
        p=filedialog.askopenfilename(filetypes=[('Ảnh','*.png *.jpg *.jpeg *.bmp')])
        if not p:return
        im=read_image(p);source='file:'+Path(p).name;name='trước' if kind=='before' else 'sau'
        def work():
            try:return rectify(im,self.template,self.config)
            except ValueError as e:return None,{'failed':str(e)}
        def done(res):
            out,info=res
            if out is None:
                if not messagebox.askyesno('Không nắn được ảnh',info['failed']+f'\n\nVẫn dùng ảnh gốc (chưa xử lý) làm ảnh {name}?'):
                    self.status.set('Đã hủy. Chụp lại ảnh rõ, thấy toàn bộ bia rồi mở lại.');return
                out=im
            self.set_image(kind,out,source,extra={kind+'_rectification':info})
            setattr(self,kind+'_original',im)
            try:shutil.copyfile(p,self.store.root/'drafts'/self.round_id/(kind+'_original'+Path(p).suffix.lower()))
            except OSError as e:self.status.set('Không lưu được bản sao ảnh gốc: '+str(e))
            self.refresh_original_buttons()
        self.task(work,done,f'Đang xử lý ảnh {name}: SIFT tìm bia, nắn thẳng và cắt bỏ cảnh vật xung quanh…')
    def rectification(self,kind):
        """Thông tin nắn ảnh nếu ảnh hiện tại đã được nắn về khung ảnh mẫu, ngược lại None."""
        info=(self.meta or {}).get(kind+'_rectification') or (self.result or {}).get(kind+'_rectification')
        im=getattr(self,kind+'_image')
        return self.prealigned_info(info,im)
    def prealigned_info(self,info,im):
        """Thông tin nắn ảnh nếu ảnh đã được nắn về đúng khung ảnh mẫu (để bỏ qua căn chỉnh lại), ngược lại None."""
        if info and info.get('homography') and im is not None and im.shape[:2]==self.template.shape[:2]:return info
        return None
    def original_file(self,kind):
        """Bản sao ảnh gốc trong thư mục nháp của loạt (để xem lại sau khi khôi phục / mở lịch sử)."""
        if not self.round_id:return None
        files=sorted((self.store.root/'drafts'/self.round_id).glob(kind+'_original.*'))
        return files[0] if files else None
    def has_original(self,kind):
        return getattr(self,kind+'_original') is not None or self.original_file(kind) is not None
    def refresh_original_buttons(self):
        viewing_saved=getattr(self,'view_mode','current')!='current'  # đang xem toàn bệ / loạt đã lưu khác
        for kind,btn in getattr(self,'original_buttons',{}).items():
            available=self.lane_original_file(kind) is not None if viewing_saved else self.has_original(kind)
            btn.configure(state='normal' if available else 'disabled')
    def show_original(self,kind='before'):
        if getattr(self,'view_mode','current')!='current':return self.lane_show_original(kind)
        name='trước' if kind=='before' else 'sau'
        im=getattr(self,kind+'_original');info=(self.meta or {}).get(kind+'_rectification') or (self.result or {}).get(kind+'_rectification')
        if im is None and self.original_file(kind):im=read_image(self.original_file(kind))
        if im is None:raise ValueError(f'Chưa có ảnh gốc của ảnh {name}. Ảnh gốc chỉ có khi mở ảnh {name} từ máy tính.')
        window=self.zoom_windows.get('original_'+kind)
        if window and window.winfo_exists():window.destroy()
        self.zoom_windows['original_'+kind]=OriginalView(self,im,info,title='Ảnh gốc — ảnh '+name)
    def demo(self):
        if self.before_image is not None:raise ValueError('Bấm Loạt tiếp theo trước khi thử ảnh mẫu')
        for k,v in {'shooter_code':'DEMO','shooter':'Thử ảnh mẫu','unit':'DEMO'}.items():self.vars[k].set(v)
        self.set_image('before',self.template,'reference_template_demo',preview=False)
        self.meta['demo']=True
        self.set_image('after',read_image(ROOT/'assets/2.Ket_thuc_New68.bmp'),'sample_after_demo')
    def run_analysis(self):
        if self.before_image is None or self.after_image is None:raise ValueError('Cần đủ hai ảnh')
        if not self.config or not self.config.get('confirmed'):raise ValueError('Cấu hình bia của loạt chưa được xác nhận')
        if self.saved and not messagebox.askyesno('Tính lại loạt','Tính lại sẽ thay các hiệu chỉnh hiện tại bằng kết quả nhận diện mới và lưu phiên bản tiếp theo. Tiếp tục?'):return
        conf=float(self.vars['confidence'].get());radius=float(self.vars['radius'].get())
        if not 0<conf<1 or not 0<radius<=100:raise ValueError('Ngưỡng YOLO phải trong (0,1), khoảng ghép trong (0,100]')
        prealigned=(self.rectification('before'),self.rectification('after'))
        before,after,config,meta,pairs=self.before_image,self.after_image,self.config,self.meta,self.pairs
        self.task(lambda:self.analysis_work(before,after,config,meta,prealigned,pairs,conf,radius),self.analysis_done,'Đang căn chỉnh hai ảnh, nhận diện YOLO và tính điểm trên mẫu…')
    def analysis_work(self,before,after,config,meta,prealigned=(None,None),pairs=None,conf=.25,radius=12):
        """Căn chỉnh + YOLO + tính điểm một cặp ảnh (chạy ở luồng nền; dùng chung cho mở tay và nạp chuỗi ảnh)."""
        if self.detector is None:self.detector=Detector(ROOT/'assets/best.pt')
        r=analyze(before,after,self.template,config,self.detector,conf,radius,pairs,prealigned)
        r['model_sha256']=sha(ROOT/'assets/best.pt');count=sum(x['selected'] for x in r['detections'])
        if meta.get('expected_shots') is not None and count!=meta['expected_shots']:r['warnings'].append('Số lỗ mới khác số phát dự kiến')
        if meta.get('demo'):r['warnings'].append('Ảnh trước là mẫu tham chiếu, không phải ảnh đầu loạt thực tế');r['status']='DEMO'
        elif r['warnings']:r['status']='NEEDS_REVIEW'
        return r
    def analysis_done(self,result):
        self.meta.pop('reviewed_at',None);self.result=result;self.persist();self.refresh();self.queue_on_scored()
    def store_round(self,result,meta,before,after,round_id,expected_revision=None):
        """Tính lại điểm theo bản đồ, lưu một phiên bản loạt và thêm người bắn mới vào danh sách."""
        rescore_result(result)
        meta['processed_at']=utc()
        folder,payload=self.store.save(result,meta,before,after,draw_markers(after,markers(result,'after')),round_id,expected_revision=expected_revision)
        if not meta.get('demo'):
            row={'code':meta['shooter_code'],'name':meta['shooter'],'unit':meta['unit']}
            if not any(r['code']==row['code'] for r in self.store.list_shooters()):self.store.save_shooters([row]);self.refresh_roster()
        return folder,payload
    def persist(self):
        folder,payload=self.store_round(self.result,self.meta,self.before_image,self.after_image,self.round_id,self.expected_revision)
        self.result=payload;self.expected_revision=payload['revision']
        self.saved=True;self.status.set('Đã tự lưu ảnh và kết quả: '+str(folder))
        if not self.meta.get('demo'):self.lane_changed()
        if self.auto_sync.get() and self.password.get():self.sync()
    def refresh(self):
        if not self.result:return
        self.tree.delete(*self.tree.get_children());holes=self.result['detections']
        numbers=hole_labels(holes)
        for i,h in enumerate(holes):
            label='Lỗ cũ' if is_old(h) else 'Mới'
            if not h['selected']:label+=' • Không cộng điểm'
            elif h['score']==0:label+=' • Ngoài vùng điểm (pixel 0)'
            if h.get('issues'):label+=' • '+'; '.join(h['issues'])
            self.tree.insert('','end',iid=str(i),values=(numbers[i],'Có' if h['selected'] else 'Bỏ',h['score'] if h['selected'] else 0,'Thủ công' if h.get('source')=='manual' else f"{h.get('confidence',0):.0%}",label))
        self.refresh_images()
        if self.view_mode=='current':self.summary.set(self.result_summary())
        self.announce_refresh()
        self.refresh_history_safely()
        if self.inspector and self.inspector.winfo_exists():self.inspector.update_data()
    def result_summary(self):
        holes=self.result['detections']
        count=sum(h['selected'] for h in holes);total=sum(h['score'] for h in holes if h['selected'])
        label={'AUTO':'Tự động','NEEDS_REVIEW':'Cần kiểm tra','REVIEWED':'Đã kiểm tra','DEMO':'Thử nghiệm ảnh mẫu'}[self.result['status']]
        inside=sum(bool(h['selected'] and h['score']>0) for h in holes)
        warnings=self.result['warnings']
        tail=(' | '.join(warnings[:2])+(' …' if len(warnings)>2 else '')) if warnings else 'Đã lưu.'
        return f'{label} • {shots_text(self.result)} → Tổng {total} điểm / {count} phát ({inside} trong vùng điểm) • '+tail
    def open_inspection(self):
        return self.open_image('after' if self.after_image is not None else 'before')
    def image_items(self,kind):
        if self.result:return markers(self.result,kind)
        return self.before_preview if kind=='before' else []
    def image_selected(self,kind):
        selected=self.tree.selection()
        if not selected:return None
        index=int(selected[0])
        if kind=='before' and self.result:return self.result['detections'][index].get('matched_before')
        return index
    def refresh_images(self):
        for i,kind in enumerate(('before','after')):
            im=getattr(self,kind+'_image')
            if im is not None and self.view_mode=='current':self.show(self.views[i],draw_markers(im,self.image_items(kind),self.image_selected(kind)))
            window=self.zoom_windows.get(kind)
            if window and window.winfo_exists():window.render()
    def selection_changed(self):
        self.refresh_images()
        if self.inspector and self.inspector.winfo_exists():self.inspector.render()
    def open_image(self,kind,editable=False):
        if getattr(self,kind+'_image') is None:raise ValueError('Chưa có ảnh '+('trước' if kind=='before' else 'sau'))
        window=self.zoom_windows.get(kind)
        if window and window.winfo_exists():window.lift();return
        self.zoom_windows[kind]=ImagePreview(self,kind,editable=editable)
    def manual(self):
        if self.before_image is None or self.after_image is None:raise ValueError('Cần đủ hai ảnh')
        pairs=[]
        for label,im in [('TRƯỚC',self.before_image),('SAU',self.after_image)]:
            src=Picker(self,im,label+': chọn ít nhất 4 điểm trải đều quanh bia',4).result
            if src is None:return
            dst=Picker(self,self.template,f'Chọn {len(src)} điểm tương ứng trên mẫu theo CÙNG THỨ TỰ',len(src),len(src)).result
            if dst is None:return
            pairs.append((src,dst))
        self.pairs=pairs;self.run_analysis()
    def inspect(self):
        if not self.result:raise ValueError('Chưa có kết quả căn chỉnh')
        for kind in ['before','after']:
            H=np.array(self.result['homography_'+kind]);im=cv2.warpPerspective(getattr(self,kind+'_image'),H,(self.template.shape[1],self.template.shape[0]))
            Picker(self,cv2.addWeighted(im,.5,self.template,.5,0),'Ảnh '+kind+' chồng với mẫu: kiểm tra các đường nét có khớp không',0,0)
    def changed(self):
        self.result['status']='DEMO' if self.meta.get('demo') else 'NEEDS_REVIEW'
        self.meta.pop('reviewed_at',None);self.result.pop('reviewed_at',None);self.result['warnings'].append('Kết quả đã sửa, chưa xác nhận kiểm tra');self.persist();self.refresh()
    def toggle(self):
        if not self.result:return
        selected=self.tree.selection()
        if not selected:raise ValueError('Chọn một dòng ở tab Loạt bắn trước')
        for item in selected:
            h=self.result['detections'][int(item)];h['selected']=not h['selected'];h['review_edited']=True
        self.changed()
    def edit_hole(self,new=False):
        if not self.result:return
        sel=() if new else self.tree.selection()
        p=Picker(self,draw_markers(self.after_image,markers(self.result,'after')),'Ảnh SAU: nhấp tâm lỗ để '+('sửa lỗ đã chọn' if sel else 'thêm lỗ mới')+'; cuộn để phóng to',1,1).result
        if p is None:return
        self.set_manual_hole(p[0],int(sel[0]) if sel else None)
    def remove_hole(self,index):
        if not self.result:raise ValueError('Chưa có kết quả để sửa')
        hole=self.result['detections'][index]
        hole['selected']=False;hole['review_edited']=True;hole['excluded']=True
        self.changed()
    def classify_hole(self,index,classification):
        if classification not in ('old','new'):raise ValueError('Chọn lỗ cũ hoặc lỗ mới')
        hole=self.result['detections'][index]
        hole['classification']=classification;hole['selected']=classification=='new'
        hole['excluded']=False;hole['review_edited']=True
        self.changed()
    def set_manual_hole(self,original_point,index=None,radius=None):
        if not self.result:raise ValueError('Cần tính điểm hai ảnh trước khi sửa lỗ')
        x,y=map(float,original_point);height,width=self.after_image.shape[:2]
        if not np.isfinite([x,y]).all() or not (0<=x<width and 0<=y<height):raise ValueError('Tâm lỗ phải nằm trong ảnh sau')
        if radius is not None and (not np.isfinite(radius) or radius<=0):raise ValueError('Bán kính vòng tròn phải dương')
        point=transform([[x,y]],np.array(self.result['homography_after']))[0]
        old=self.result['detections'][index] if index is not None else None
        h={'template_point':point,'original_point':[x,y],'score':score_point(point,self.result['config']),'selected':True if old is None else old['selected'],'confidence':0.,'source':'manual','matched_before':None if old is None else old.get('matched_before'),'issues':[],'review_edited':True}
        h['excluded']=False if old is None else old.get('excluded',False)
        if old is not None and 'classification' in old:h['classification']=old['classification']
        if radius is None and old is not None:radius=old.get('manual_radius_original')
        if radius is not None:h['manual_radius_original']=float(radius)
        if old is not None:
            h['previous']=copy.deepcopy(old);self.result['detections'][index]=h
        else:self.result['detections'].append(h)
        self.changed()
    def review(self):
        if not self.result:return
        if not messagebox.askyesno('Xác nhận kiểm tra','Bạn đã kiểm tra căn chỉnh, lỗ cũ/mới và điểm trên ảnh?'):return
        self.result['review_warnings']=self.result['warnings'];self.result['warnings']=[]
        self.result['status']='DEMO' if self.meta.get('demo') else 'REVIEWED';self.meta['reviewed_at']=utc();self.persist();self.refresh()
    def sync(self):
        if not self.password.get():raise ValueError('Nhập mật khẩu quản lý trong Thiết lập để gửi lên server')
        url=self.url.get().strip();pw=self.password.get()
        def done(n):self.refresh_history_safely();self.status.set(f'Đã gửi {n} loạt. Kết quả nằm ở {url}/real')
        self.task(lambda:self.store.sync(url,pw),done,'Đang gửi kết quả; nếu mất mạng dữ liệu vẫn được giữ…')
    def clear_round(self):
        if self.inspector and self.inspector.winfo_exists():self.inspector.destroy()
        self.inspector=None;self.expected_revision=None;self.before_preview=[]
        for window in self.zoom_windows.values():
            if window.winfo_exists():window.destroy()
        self.zoom_windows={}
        self.before_image=None;self.before_original=None;self.after_image=None;self.after_original=None;self.result=None;self.pairs=None;self.round_id=None;self.saved=False;self.meta=None
        self.config=copy.deepcopy(self.default_config)
        for e in self.identity_entries:e.configure(state='normal')
        self.tree.delete(*self.tree.get_children())
        for v in self.views:v.source_image=None;v.configure(image='',text='Chưa có ảnh')
        self.view_mode='current';self.lane_review_form(None);self.refresh_original_buttons()
    def reset(self,new_shooter=False):
        if not self.may_replace_round():return False
        self.clear_round();self.vars['lane'].set(str(self.station_lane));self.vars['shooting_date'].set(datetime.now(LOCAL_TZ).date().isoformat());self.vars['notes'].set('')
        self.lane_changed();self.vars['series'].set(str(self.lane_next_series()))  # loạt = thứ tự loạt tại bệ
        if new_shooter:
            for key in ('shooter_code','shooter','unit','expected'):self.vars[key].set('')
        self.summary.set('Chọn người bắn và chụp ảnh trước.');self.queue_update_header();self.render_view(force=True);self.status.set('Loạt mới. Chọn người bắn từ danh sách hoặc nhập thông tin.');return True
    def close(self):
        if self.busy:messagebox.showinfo('Đang xử lý','Đợi xử lý hoặc gửi dữ liệu xong rồi đóng.');return
        if self.cap:self.cap.release()
        self.speaker.stop()
        self.destroy()

if __name__=='__main__':App().mainloop()

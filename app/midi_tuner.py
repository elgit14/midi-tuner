#This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.

#This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

#You should have received a copy of the GNU General Public License along with this program. If not, see <https://www.gnu.org/licenses/>.

"""MIDI Tuner: afina un audio a las notas de un MIDI, con editor de notas,
lapiz de tono, volumen por nota y edicion basica del audio. Tema oscuro."""

import copy
import ctypes
import os
import sys
import threading
import time

import numpy as np
import wx
import wx.lib.buttons as wxbtn
import wx.lib.scrolledpanel as scrolled
import matplotlib
matplotlib.use("WXAgg")
from matplotlib.backends.backend_wxagg import FigureCanvasWxAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.collections import PolyCollection, LineCollection
from matplotlib.ticker import FuncFormatter, FixedLocator
import matplotlib.transforms as mtransforms

matplotlib.rcParams.update({
    "font.family": ["Segoe UI", "DejaVu Sans"],
    "path.simplify": True,
    "path.simplify_threshold": 0.5,
    "agg.path.chunksize": 20000,
})

try:
    import sounddevice as sd
except Exception:
    sd = None

import tuner_core as tc

# ----------------------------------------------------------------- tema ----
BG = "#1b1c20"          # fondo ventana
PANEL = "#23252b"       # barra lateral
FIELD = "#2d3037"       # campos y botones
FIELD_HI = "#3a3e47"
FG = "#e4e6eb"
MUTED = "#9096a1"
ACCENT = "#ff8c32"      # naranja (curva afinada, herramienta activa)
PLOT_BG = "#202227"
ROW_BLACK = "#1a1b1f"
OCT_LINE = "#3a3d45"
NOTE = "#3d7dd8"
NOTE_EDGE = "#8bbcff"
NOTE_SEL = "#ffb366"
NOTE_SELFILL = "#e0873a"
ORIG = "#8d939c"
DRAWN = "#34d1c6"       # tono dibujado a mano
SEL_SPAN = "#ffffff"

BLACK_KEYS = {1, 3, 6, 8, 10}
TOOLS = [
    ("edit", "↖ Editar notas", "Arrastra en vacío (o clic derecho / Ctrl + arrastrar): seleccionar varias · Shift+clic: sumar · arrastrar: mover · borde: alargar · doble clic: nota nueva · Ctrl+↓/↑: octava · ↓/↑: semitono · ←/→: tiempo"),
    ("add", "✚ Añadir notas", "Clic y arrastra en un espacio vacío para crear una nota · Ctrl + arrastrar: seleccionar · clic derecho en nota: borrar"),
    ("pitch", "✎ Dibujar tono", "Arrastra para dibujar el tono a mano · clic derecho y arrastra: borrar lo dibujado"),
    ("range", "↔ Rango", "Arrastra para seleccionar un tramo del audio (recortar, borrar, silenciar, reproducir)"),
]


LAYERS = [("todo", "Todo"), ("audio", "Audio"), ("midi", "MIDI")]


def fmt_t(t):
    """Tiempo como 00:06.1 (minutos:segundos.decima)."""
    t = max(0.0, float(t))
    m = int(t // 60)
    return f"{m:02d}:{t - 60 * m:04.1f}"


def parse_t(txt):
    txt = txt.strip().replace(",", ".")
    if ":" in txt:
        m, sec = txt.split(":", 1)
        return int(m or 0) * 60 + float(sec or 0)
    return float(txt)


def wxcol(h):
    return wx.Colour(h)


class Player:
    def __init__(self):
        self.start_wall = None
        self.start_pos = 0.0
        self.length = 0.0

    def play(self, data, sr, from_s=0.0, to_s=None):
        if sd is None:
            wx.MessageBox("No se encontró el módulo 'sounddevice'.\npip install sounddevice", "Sin audio")
            return
        self.stop()
        a = int(max(0.0, from_s) * sr)
        b = len(data) if to_s is None else min(len(data), int(to_s * sr))
        if a >= b:
            a, from_s = 0, 0.0
        sd.play(data[a:b], sr)
        self.start_wall = time.time()
        self.start_pos = a / sr
        self.length = b / sr

    def stop(self):
        if sd is not None:
            sd.stop()
        self.start_wall = None

    def playing(self):
        return self.position() is not None

    def position(self):
        if self.start_wall is None:
            return None
        pos = self.start_pos + (time.time() - self.start_wall)
        if pos >= self.length:
            self.start_wall = None
            return None
        return pos


class TunerFrame(wx.Frame):
    def __init__(self):
        super().__init__(None, title="MIDI Tuner", size=(1600, 900))
        self.SetMinSize(self.FromDIP(wx.Size(1100, 680)))
        self.SetBackgroundColour(wxcol(BG))
        self.SetFont(wx.Font(10, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL,
                             faceName="Segoe UI"))
        ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.ico")
        if os.path.exists(ico):
            self.SetIcon(wx.Icon(ico, wx.BITMAP_TYPE_ICO))

        # estado
        self.sound = None            # audio (ya editado: recortes, etc.)
        self.audio_path = ""
        self.tracks = []
        self.notes = []              # notas editables (tiempo/tono del MIDI, sin desfase ni transposicion)
        self.manual = {}             # tono dibujado {indice 10 ms: midi}
        self.analysis_cache = None   # (clave, analisis)
        self.result = None
        self.final = None            # audio afinado + volumenes
        self.cursor_s = 0.0
        self.selection = None        # (a, b) en segundos
        self.sel = set()             # indices de notas seleccionadas
        self.layer = "todo"          # capas visibles: todo / audio / midi
        self.tool = "edit"
        self.drag = None
        self.view = None             # (xlim, ylim) fijado por el usuario
        self.undo_stack = []
        self.redo_stack = []
        self.busy = False
        self.pending = False
        self.player = Player()
        self.bg = None               # fondo guardado para blitting
        self.dragging = False        # arrastrando la seleccion
        self.last_sig = None         # para no reafinar si solo cambia el volumen
        self.label_texts = []
        self.clip = None             # audio copiado (Ctrl+C / Ctrl+X)
        self.sound_loaded = None     # audio tal como se abrio (para Restablecer)
        self.time_edits = []         # cortes/pegados hechos (para Restablecer las notas)
        self.trim_fade_in = False
        self.trim_fade_out = False
        self.trim_keep = True        # Recortar: conservar el tramo (True) o quitarlo (False)
        self.audio_tab = "trim"
        self.spec = None             # (id del audio, imagen, extension)
        self.spec_img = None
        self.wave_poly = None

        self._build_ui()
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.on_timer, self.timer)
        self.timer.Start(15)  # ~60 fps para la linea de reproduccion
        self.Bind(wx.EVT_CLOSE, self.on_close)

        ids = {k: wx.NewIdRef() for k in ("undo", "redo", "redo2", "octdown", "octup", "all",
                                          "zin", "zout", "zin2", "zout2", "vin", "vout", "fit")}
        self.Bind(wx.EVT_MENU, lambda e: self.zoom(1 / 1.5, 1), id=ids["zin"])
        self.Bind(wx.EVT_MENU, lambda e: self.zoom(1 / 1.5, 1), id=ids["zin2"])
        self.Bind(wx.EVT_MENU, lambda e: self.zoom(1.5, 1), id=ids["zout"])
        self.Bind(wx.EVT_MENU, lambda e: self.zoom(1.5, 1), id=ids["zout2"])
        self.Bind(wx.EVT_MENU, lambda e: self.zoom(1, 1 / 1.4), id=ids["vin"])
        self.Bind(wx.EVT_MENU, lambda e: self.zoom(1, 1.4), id=ids["vout"])
        self.Bind(wx.EVT_MENU, lambda e: self.reset_view(), id=ids["fit"])
        self.Bind(wx.EVT_MENU, lambda e: self.transpose_sel(-12), id=ids["octdown"])
        self.Bind(wx.EVT_MENU, lambda e: self.transpose_sel(12), id=ids["octup"])
        self.Bind(wx.EVT_MENU, lambda e: self.select_all(), id=ids["all"])
        self.Bind(wx.EVT_MENU, lambda e: self.undo(), id=ids["undo"])
        self.Bind(wx.EVT_MENU, lambda e: self.redo(), id=ids["redo"])
        self.Bind(wx.EVT_MENU, lambda e: self.redo(), id=ids["redo2"])
        self.SetAcceleratorTable(wx.AcceleratorTable([
            (wx.ACCEL_CTRL, ord("Z"), ids["undo"]),
            (wx.ACCEL_CTRL, ord("Y"), ids["redo"]),
            (wx.ACCEL_CTRL | wx.ACCEL_SHIFT, ord("Z"), ids["redo2"]),
            (wx.ACCEL_CTRL, wx.WXK_DOWN, ids["octdown"]),
            (wx.ACCEL_CTRL, wx.WXK_UP, ids["octup"]),
            (wx.ACCEL_CTRL, ord("A"), ids["all"]),

        ]))
        self.Bind(wx.EVT_CHAR_HOOK, self.on_char_hook)
        self.init_scene()
        self._dark_titlebar()
        self.Maximize(True)

    def _dark_titlebar(self):
        """Barra de titulo oscura en Windows 10/11."""
        if sys.platform != "win32":
            return
        try:
            hwnd = self.GetHandle()
            on = ctypes.c_int(1)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (nuevo / antiguo)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), ctypes.sizeof(on)) == 0:
                    break
        except Exception:
            pass
        try:  # barras de desplazamiento oscuras (Windows 10/11)
            for bar in (self.vbar, self.hbar):
                ctypes.windll.uxtheme.SetWindowTheme(bar.GetHandle(), "DarkMode_Explorer", None)
        except Exception:
            pass

    # =========================================================== widgets ==
    def _label(self, parent, text, muted=False, bold=False, size=None):
        t = wx.StaticText(parent, label=text)
        t.SetForegroundColour(wxcol(MUTED if muted else FG))
        if bold or size:
            f = t.GetFont()
            if bold:
                f.SetWeight(wx.FONTWEIGHT_BOLD)
            if size:
                f.SetPointSize(size)
            t.SetFont(f)
        return t

    def _button(self, parent, text, handler=None, accent=False):
        b = wxbtn.GenButton(parent, label=text, style=wx.BORDER_NONE)
        b.SetBezelWidth(0)
        b.SetUseFocusIndicator(False)
        b.SetBackgroundColour(wxcol(ACCENT if accent else FIELD))
        b.SetForegroundColour(wxcol("#1b1c20" if accent else FG))
        b.SetInitialSize(self.FromDIP(wx.Size(-1, 32)))
        if handler:
            b.Bind(wx.EVT_BUTTON, handler)
        return b

    def _section(self, parent, sizer, text):
        sizer.Add((0, 8))
        lbl = self._label(parent, text.upper(), muted=True, bold=True, size=8)
        sizer.Add(lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        line = wx.Panel(parent, size=(-1, 1))
        line.SetBackgroundColour(wxcol(OCT_LINE))
        sizer.Add(line, 0, wx.EXPAND | wx.ALL, 6)

    def _slider(self, parent, sizer, label, value, lo, hi, unit, on_release):
        lbl = self._label(parent, f"{label}: {value}{unit}")
        sl = wx.Slider(parent, value=value, minValue=lo, maxValue=hi)
        sl.SetBackgroundColour(wxcol(PANEL))
        sizer.Add(lbl, 0, wx.LEFT | wx.TOP, 10)
        sizer.Add(sl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)
        sl._lbl, sl._label, sl._unit = lbl, label, unit

        def on_move(e):
            lbl.SetLabel(f"{label}: {sl.GetValue()}{unit}")
        sl.Bind(wx.EVT_SLIDER, on_move)
        sl.Bind(wx.EVT_SCROLL_CHANGED, lambda e: on_release())
        sl.Bind(wx.EVT_SCROLL_THUMBRELEASE, lambda e: on_release())
        return sl

    def _set_slider(self, sl, v):
        sl.SetValue(int(round(v)))
        sl._lbl.SetLabel(f"{sl._label}: {sl.GetValue()}{sl._unit}")

    def _spin(self, parent, lo, hi, val, handler):
        s = wx.SpinCtrl(parent, min=lo, max=hi, initial=val, size=self.FromDIP(wx.Size(96, -1)),
                        style=wx.SP_ARROW_KEYS | wx.TE_PROCESS_ENTER)
        s.SetBackgroundColour(wxcol(FIELD))
        s.SetForegroundColour(wxcol(FG))
        s.Bind(wx.EVT_SPINCTRL, handler)
        s.Bind(wx.EVT_TEXT_ENTER, handler)
        return s

    def _check(self, parent, sizer, text, value, handler):
        row = wx.BoxSizer(wx.HORIZONTAL)
        cb = wx.CheckBox(parent, label="")
        cb.SetValue(value)
        cb.SetBackgroundColour(wxcol(PANEL))
        lbl = self._label(parent, text)

        def toggle(e):
            cb.SetValue(not cb.GetValue())
            handler()
        lbl.Bind(wx.EVT_LEFT_DOWN, toggle)
        cb.Bind(wx.EVT_CHECKBOX, lambda e: handler())
        row.Add(cb, 0, wx.ALIGN_CENTER_VERTICAL)
        row.Add(lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 4)
        sizer.Add(row, 0, wx.LEFT | wx.TOP, 10)
        return cb

    def _file_row(self, parent, sizer, label, handler):
        sizer.Add(self._label(parent, label), 0, wx.LEFT | wx.TOP, 10)
        row = wx.BoxSizer(wx.HORIZONTAL)
        txt = wx.TextCtrl(parent, style=wx.TE_READONLY | wx.BORDER_NONE)
        txt.SetBackgroundColour(wxcol(FIELD))
        txt.SetForegroundColour(wxcol(FG))
        btn = self._button(parent, "Abrir…", handler)
        btn.SetInitialSize(self.FromDIP(wx.Size(74, 28)))
        row.Add(txt, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        row.Add(btn, 0)
        sizer.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        return txt

    # ===================================================== editor de audio ==
    def _card(self, parent):
        p = wx.Panel(parent)
        p.SetBackgroundColour(wxcol(FIELD))
        return p

    def _toggle(self, parent, label, getter, setter):
        b = self._button(parent, label)
        b.SetBackgroundColour(wxcol(FIELD))

        def paint():
            on = getter()
            b.SetBackgroundColour(wxcol(ACCENT if on else FIELD))
            b.SetForegroundColour(wxcol("#1b1c20" if on else FG))
            b.Refresh()

        def click(e):
            setter(not getter())
            paint()
        b.Bind(wx.EVT_BUTTON, click)
        b._paint = paint
        paint()
        return b

    def _time_box(self, parent, sizer, which):
        box = wx.BoxSizer(wx.HORIZONTAL)
        txt = wx.TextCtrl(parent, value="00:00.0", style=wx.TE_PROCESS_ENTER | wx.BORDER_NONE | wx.TE_CENTRE,
                          size=self.FromDIP(wx.Size(84, -1)))
        txt.SetBackgroundColour(wxcol(FIELD))
        txt.SetForegroundColour(wxcol(FG))
        f = txt.GetFont()
        f.SetPointSize(12)
        f.SetWeight(wx.FONTWEIGHT_BOLD)
        txt.SetFont(f)
        arrows = wx.BoxSizer(wx.VERTICAL)
        for sym, d in (("▲", 0.1), ("▼", -0.1)):
            a_ = self._button(parent, sym, lambda e, dd=d: self.nudge_edge(which, dd))
            a_.SetInitialSize(self.FromDIP(wx.Size(22, 17)))
            a_.SetBackgroundColour(wxcol(FIELD))
            a_.SetForegroundColour(wxcol(MUTED))
            arrows.Add(a_, 0)
        box.Add(txt, 0, wx.ALIGN_CENTER_VERTICAL)
        box.Add(arrows, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 2)
        txt.Bind(wx.EVT_TEXT_ENTER, lambda e: self.on_time_text(which))
        txt.Bind(wx.EVT_KILL_FOCUS, lambda e: (self.on_time_text(which), e.Skip()))
        sizer.Add(box, 0, wx.ALIGN_CENTER_VERTICAL)
        return txt

    def _build_audio_controls(self, parent):
        root = wx.Panel(parent)
        root.SetBackgroundColour(wxcol(BG))
        rs = wx.BoxSizer(wx.HORIZONTAL)
        P = self.FromDIP(10)

        # boton de reproducir grande
        play = self._card(root)
        ps = wx.BoxSizer(wx.HORIZONTAL)
        self.selPlayBtn = self._button(play, "▶", lambda e: self.play_selection(), accent=True)
        f = self.selPlayBtn.GetFont()
        f.SetPointSize(16)
        self.selPlayBtn.SetFont(f)
        self.selPlayBtn.SetInitialSize(self.FromDIP(wx.Size(72, 46)))
        self.selPlayBtn.SetToolTip("Escuchar el tramo seleccionado (afinado)")
        ps.Add(self.selPlayBtn, 0, wx.ALL, 6)
        play.SetSizer(ps)
        rs.Add(play, 0, wx.RIGHT, P)

        # paginas de cada pestana
        self.audioPages = {}

        # -- Recortar
        pg = wx.Panel(root)
        pg.SetBackgroundColour(wxcol(BG))
        s1 = wx.BoxSizer(wx.HORIZONTAL)
        fades = self._card(pg)
        fs = wx.BoxSizer(wx.HORIZONTAL)
        self.fadeInBtn = self._toggle(fades, "╱  Fade in", lambda: self.trim_fade_in,
                                      lambda v: setattr(self, "trim_fade_in", v))
        self.fadeOutBtn = self._toggle(fades, "╲  Fade out", lambda: self.trim_fade_out,
                                       lambda v: setattr(self, "trim_fade_out", v))
        for b_ in (self.fadeInBtn, self.fadeOutBtn):
            b_.SetInitialSize(self.FromDIP(wx.Size(96, 40)))
            fs.Add(b_, 0, wx.ALL, 3)
        fades.SetSizer(fs)
        s1.Add(fades, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, P)

        mode = self._card(pg)
        ms = wx.BoxSizer(wx.HORIZONTAL)
        self.keepBtn = self._button(mode, "", lambda e: self.toggle_keep())
        self.keepBtn.SetInitialSize(self.FromDIP(wx.Size(170, 40)))
        ms.Add(self.keepBtn, 0, wx.ALL, 3)
        mode.SetSizer(ms)
        s1.Add(mode, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, P)

        times = self._card(pg)
        tms = wx.BoxSizer(wx.HORIZONTAL)
        tms.Add(self._label(times, "Inicio", muted=True), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 8)
        self.startText = self._time_box(times, tms, "start")
        tms.AddSpacer(self.FromDIP(14))
        tms.Add(self._label(times, "Fin", muted=True), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.endText = self._time_box(times, tms, "end")
        self.lenLabel = self._label(times, "", muted=True)
        tms.Add(self.lenLabel, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 10)
        times.SetSizer(tms)
        s1.Add(times, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, P)

        apply_ = self._button(pg, "✂  Aplicar", lambda e: self.apply_trim(), accent=True)
        apply_.SetInitialSize(self.FromDIP(wx.Size(110, 46)))
        s1.Add(apply_, 0, wx.ALIGN_CENTER_VERTICAL)
        pg.SetSizer(s1)
        self.audioPages["trim"] = pg

        # -- Volumen
        pg = wx.Panel(root)
        pg.SetBackgroundColour(wxcol(BG))
        s2 = wx.BoxSizer(wx.HORIZONTAL)
        card = self._card(pg)
        cs = wx.BoxSizer(wx.HORIZONTAL)
        self.selGainLbl = self._label(card, "Volumen del tramo: +0 dB")
        cs.Add(self.selGainLbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 10)
        self.selGain = wx.Slider(card, value=0, minValue=-24, maxValue=24, size=self.FromDIP(wx.Size(260, -1)))
        self.selGain.SetBackgroundColour(wxcol(FIELD))
        self.selGain.Bind(wx.EVT_SLIDER, lambda e: self.selGainLbl.SetLabel(
            f"Volumen del tramo: {self.selGain.GetValue():+d} dB"))
        cs.Add(self.selGain, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 6)
        card.SetSizer(cs)
        s2.Add(card, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, P)
        for label, op, acc in (("Aplicar volumen", "gainsel", True), ("Normalizar", "normalize", False),
                               ("Silenciar", "silence", False), ("╱ Fade in", "fadein", False),
                               ("╲ Fade out", "fadeout", False)):
            b_ = self._button(pg, label, lambda e, o=op: self.audio_edit(o), accent=acc)
            b_.SetInitialSize(self.FromDIP(wx.Size(-1, 40)))
            s2.Add(b_, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 4)
        pg.SetSizer(s2)
        self.audioPages["vol"] = pg

        # -- Editar
        pg = wx.Panel(root)
        pg.SetBackgroundColour(wxcol(BG))
        s3 = wx.BoxSizer(wx.HORIZONTAL)
        for label, op, tip in (("✂ Cortar", "cut", "Ctrl+X"), ("⎘ Copiar", "copy", "Ctrl+C"),
                               ("📋 Pegar", "paste", "Ctrl+V: pega en el cursor verde"),
                               ("Borrar", "delete", "Supr"), ("Recortar al tramo", "crop", "")):
            b_ = self._button(pg, label, lambda e, o=op: self.audio_edit(o))
            b_.SetInitialSize(self.FromDIP(wx.Size(-1, 40)))
            if tip:
                b_.SetToolTip(tip)
            s3.Add(b_, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 4)
        s3.AddSpacer(P)
        card = self._card(pg)
        cs = wx.BoxSizer(wx.HORIZONTAL)
        cs.Add(self._label(card, "Mover audio (ms):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 8)
        self.shiftSpin2 = self._spin(card, -10000, 10000, 0, lambda e: None)
        cs.Add(self.shiftSpin2, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 6)
        mv = self._button(card, "Aplicar", lambda e: self._shift_from(self.shiftSpin2))
        cs.Add(mv, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 4)
        card.SetSizer(cs)
        s3.Add(card, 0, wx.ALIGN_CENTER_VERTICAL)
        pg.SetSizer(s3)
        self.audioPages["edit"] = pg

        for k, pg in self.audioPages.items():
            rs.Add(pg, 0, wx.ALIGN_CENTER_VERTICAL)
        rs.AddStretchSpacer()

        # formato + guardar
        fmt = self._card(root)
        fms = wx.BoxSizer(wx.HORIZONTAL)
        self.fmtChoice = wx.Choice(fmt, choices=["wav", "flac", "aiff"])
        self.fmtChoice.SetSelection(0)
        fms.Add(self.fmtChoice, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 8)
        self.saveTuned = wx.CheckBox(fmt, label="")
        self.saveTuned.SetValue(True)
        self.saveTuned.SetBackgroundColour(wxcol(FIELD))
        fms.Add(self.saveTuned, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 4)
        fms.Add(self._label(fmt, "afinado"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        fmt.SetSizer(fms)
        rs.Add(fmt, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        save = self._button(root, "Guardar", lambda e: self.save_audio())
        save.SetBackgroundColour(wxcol("#f2f2f2"))
        save.SetForegroundColour(wxcol("#1b1c20"))
        f = save.GetFont()
        f.SetWeight(wx.FONTWEIGHT_BOLD)
        f.SetPointSize(11)
        save.SetFont(f)
        save.SetInitialSize(self.FromDIP(wx.Size(120, 46)))
        rs.Add(save, 0, wx.ALIGN_CENTER_VERTICAL)
        root.SetSizer(rs)
        self._paint_keep()
        return root

    def set_audio_tab(self, key):
        self.audio_tab = key
        for k, b_ in self.audioTabBtns.items():
            on = k == key
            b_.SetBackgroundColour(wxcol(ACCENT if on else FIELD))
            b_.SetForegroundColour(wxcol("#1b1c20" if on else FG))
            b_.Refresh()
        for k, pg in self.audioPages.items():
            pg.Show(k == key)
        self.audioCtl.Layout()
        self.audioCtl.GetParent().Layout()

    def _paint_keep(self):
        if self.trim_keep:
            self.keepBtn.SetLabel("▣  Conservar tramo")
            self.keepBtn.SetToolTip("Aplicar deja SOLO el tramo seleccionado")
        else:
            self.keepBtn.SetLabel("▢  Quitar tramo")
            self.keepBtn.SetToolTip("Aplicar QUITA el tramo seleccionado y junta lo demás")
        self.keepBtn.SetBackgroundColour(wxcol(FIELD_HI))
        self.keepBtn.SetForegroundColour(wxcol(FG))
        self.keepBtn.Refresh()

    def toggle_keep(self):
        self.trim_keep = not self.trim_keep
        self._paint_keep()

    def update_time_boxes(self):
        if not hasattr(self, "startText"):
            return
        if self.selection:
            a, b = self.selection
        elif self.sound is not None:
            a, b = 0.0, self.sound.xmax
        else:
            a, b = 0.0, 0.0
        for txt, v in ((self.startText, a), (self.endText, b)):
            if wx.Window.FindFocus() is not txt and txt.GetValue() != fmt_t(v):
                txt.ChangeValue(fmt_t(v))
        lab = f"duración {fmt_t(b - a)}"
        if self.lenLabel.GetLabel() != lab:
            self.lenLabel.SetLabel(lab)

    def _edges(self):
        if self.selection:
            return list(self.selection)
        return [0.0, self.sound.xmax if self.sound is not None else 0.0]

    def set_edges(self, a, b):
        if self.sound is None:
            return
        xmax = self.sound.xmax
        a = min(max(0.0, a), xmax)
        b = min(max(0.0, b), xmax)
        if b - a < 0.02:
            return
        self.set_selection((a, b), draw=False)
        self.refresh_wave()
        self.canvas.draw_idle()

    def nudge_edge(self, which, d):
        a, b = self._edges()
        if which == "start":
            a += d
        else:
            b += d
        self.set_edges(a, b)

    def on_time_text(self, which):
        txt = self.startText if which == "start" else self.endText
        try:
            v = parse_t(txt.GetValue())
        except ValueError:
            self.update_time_boxes()
            return
        a, b = self._edges()
        if which == "start":
            a = v
        else:
            b = v
        self.set_edges(a, b)
        self.update_time_boxes()

    def play_selection(self):
        if self.player.playing():
            self.player.stop()
            return
        kind = "tuned" if self.final is not None else "orig"
        data, sr = self._buffers(kind)
        if data is None:
            return
        a, b = self._edges()
        self.player.play(data, sr, a, b)

    def apply_trim(self):
        if self.sound is None:
            return
        a, b = self._edges()
        full = a <= 0.001 and b >= self.sound.xmax - 0.001
        if self.trim_keep and full and not (self.trim_fade_in or self.trim_fade_out):
            self.set_status("Mueve las asas naranjas (o escribe Inicio/Fin) para elegir qué parte conservar.")
            return
        self.selection = (a, b)
        if self.trim_keep:
            if not full:
                self.audio_edit("crop", quiet_undo=False)
            L = self.sound.xmax
            fl = min(1.0, L * 0.2)
            if self.trim_fade_in:
                self.selection = (0.0, fl)
                self.audio_edit("fadein")
            if self.trim_fade_out:
                self.selection = (L - fl, L)
                self.audio_edit("fadeout")
            self.selection = (0.0, self.sound.xmax)
            self.set_status(f"Recortado: se conservó {fmt_t(b - a)}" +
                            (" con fundidos." if (self.trim_fade_in or self.trim_fade_out) else "."))
        else:
            self.audio_edit("delete")
            fl = 0.3
            if self.trim_fade_out and a > 0.05:
                self.selection = (max(0.0, a - fl), a)
                self.audio_edit("fadeout")
            if self.trim_fade_in and a < self.sound.xmax - 0.05:
                self.selection = (a, min(self.sound.xmax, a + fl))
                self.audio_edit("fadein")
            self.selection = None
            self.set_status(f"Se quitó el tramo de {fmt_t(b - a)}.")
        self.set_selection(self.selection, draw=False)
        self.redraw()

    def _shift_from(self, spin):
        self.shiftSpin.SetValue(spin.GetValue())
        self.audio_edit("shift")

    def restore_audio(self):
        if self.sound_loaded is None:
            return
        if self.sound is self.sound_loaded and not self.time_edits:
            self.set_status("El audio ya está como lo abriste.")
            return
        self.push_undo()
        sh = self.shift_s()
        notes = copy.deepcopy(self.notes)
        for op in reversed(self.time_edits):   # deshacer los corrimientos de las notas
            if op[0] == "del":
                _, a, b = op
                for n in notes:
                    if n.start + sh >= a - 1e-6:
                        n.start += b - a
                        n.end += b - a
            elif op[0] == "ins":
                _, at, ln = op
                for n in notes:
                    if n.start + sh >= at + ln - 1e-6:
                        n.start -= ln
                        n.end -= ln
            elif op[0] == "crop":
                _, a, b = op
                for n in notes:
                    n.start += a
                    n.end += a
        self.notes = notes
        self.sound = self.sound_loaded
        self.time_edits = []
        self.manual = {}
        self.result = None
        self.selection = (0.0, self.sound.xmax)
        self.set_selection(self.selection, draw=False)
        self.view = None
        self.redraw()
        self.request_tune()
        self.set_status("Audio restablecido (Ctrl+Z para volver a tus cambios).")

    def save_audio(self):
        if self.sound is None:
            wx.MessageBox("Primero abre un audio.", "Nada que guardar")
            return
        fmt = self.fmtChoice.GetStringSelection() or "wav"
        tuned = self.saveTuned.GetValue()
        snd = self.final if (tuned and self.final is not None) else self.sound
        base = os.path.splitext(os.path.basename(self.audio_path))[0] + ("_afinado" if tuned else "_editado")
        with wx.FileDialog(self, "Guardar audio", defaultDir=os.path.dirname(self.audio_path),
                           defaultFile=f"{base}.{fmt}", wildcard=f"{fmt.upper()}|*.{fmt}",
                           style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = dlg.GetPath()
        peak = float(np.max(np.abs(snd.values))) if snd.values.size else 0
        note = ""
        if peak > 0.999:
            snd = tc._new_sound(snd.values[0] / peak * 0.98, snd.sampling_frequency)
            note = " (se bajó el volumen para que no sature)"
        snd.save(path, {"wav": "WAV", "flac": "FLAC", "aiff": "AIFF"}[fmt])
        self.set_status(f"Guardado: {os.path.basename(path)}{note}")

    # ================================================================ UI ==
    def _build_ui(self):
        root = wx.BoxSizer(wx.HORIZONTAL)

        # ---------- barra lateral
        side = scrolled.ScrolledPanel(self, size=self.FromDIP(wx.Size(350, -1)))
        side.SetMinSize(self.FromDIP(wx.Size(350, -1)))
        side.SetBackgroundColour(wxcol(PANEL))
        s = wx.BoxSizer(wx.VERTICAL)
        title = self._label(side, "MIDI Tuner", bold=True, size=18)
        title.SetForegroundColour(wxcol(ACCENT))
        s.Add(title, 0, wx.ALL, 10)

        self._section(side, s, "Archivos")
        self.audioText = self._file_row(side, s, "Audio (wav, mp3, flac, aiff):", self.on_open_audio)
        self.midiText = self._file_row(side, s, "MIDI:", self.on_open_midi)
        s.Add(self._label(side, "Pista del MIDI:"), 0, wx.LEFT | wx.TOP, 10)
        self.trackChoice = wx.Choice(side, choices=[])
        self.trackChoice.Bind(wx.EVT_CHOICE, self.on_track)
        s.Add(self.trackChoice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self._button(side, "Guardar MIDI", self.on_save_midi), 1, wx.RIGHT, 4)
        row.Add(self._button(side, "Exportar WAV", self.on_export, accent=True), 1)
        s.Add(row, 0, wx.EXPAND | wx.ALL, 6)

        self._section(side, s, "Afinado")
        self.strength = self._slider(side, s, "Fuerza", 100, 0, 100, "%", self.request_tune)
        self.expression = self._slider(side, s, "Conservar vibrato", 0, 0, 100, "%", self.request_tune)
        self.retune = self._slider(side, s, "Suavidad", 20, 0, 200, " ms", self.request_tune)
        g = wx.FlexGridSizer(2, 2, 6, 8)
        g.Add(self._label(side, "Desfase MIDI (ms):"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.offset = self._spin(side, -10000, 10000, 0, lambda e: self.on_view_param())
        g.Add(self.offset)
        g.Add(self._label(side, "Transponer MIDI (st):"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.transpose = self._spin(side, -36, 36, 0, lambda e: self.on_view_param())
        g.Add(self.transpose)
        s.Add(g, 0, wx.LEFT | wx.TOP, 10)
        self.octaveCheck = self._check(side, s, "Respetar la octava de la voz", True, self.request_tune)
        self.holdCheck = self._check(side, s, "Sostener la nota hasta la siguiente", True, self.on_hold_toggle)

        self._section(side, s, "Notas seleccionadas")
        self.noteInfo = self._label(side, "Ninguna (usa ↖ Editar y haz clic en una nota)", muted=True)
        self.noteInfo.Wrap(self.FromDIP(300))
        s.Add(self.noteInfo, 0, wx.LEFT | wx.RIGHT, 10)
        self.noteGain = self._slider(side, s, "Volumen", 0, -24, 12, " dB", self.on_note_gain)
        self.noteGain.Enable(False)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self._button(side, "Octava ↓", lambda e: self.transpose_sel(-12)), 1, wx.RIGHT, 4)
        row.Add(self._button(side, "Octava ↑", lambda e: self.transpose_sel(12)), 1, wx.RIGHT, 4)
        row.Add(self._button(side, "Todas", lambda e: self.select_all()), 1)
        s.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        self.delNoteBtn = self._button(side, "Borrar selección", lambda e: self.delete_selected())
        s.Add(self.delNoteBtn, 0, wx.EXPAND | wx.ALL, 6)

        self._section(side, s, "Audio")
        self.globalGain = self._slider(side, s, "Volumen general", 0, -24, 12, " dB", self.request_tune)
        self.selInfo = self._label(side, "Sin rango (usa la herramienta ↔ Rango)", muted=True)
        s.Add(self.selInfo, 0, wx.LEFT | wx.TOP, 10)
        grid = wx.GridSizer(2, 2, 4, 4)
        grid.Add(self._button(side, "Recortar a rango", lambda e: self.audio_edit("crop")), 0, wx.EXPAND)
        grid.Add(self._button(side, "Borrar rango", lambda e: self.audio_edit("delete")), 0, wx.EXPAND)
        grid.Add(self._button(side, "Silenciar rango", lambda e: self.audio_edit("silence")), 0, wx.EXPAND)
        grid.Add(self._button(side, "Quitar rango", lambda e: self.set_selection(None)), 0, wx.EXPAND)
        s.Add(grid, 0, wx.EXPAND | wx.ALL, 6)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self._label(side, "Mover audio (ms):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.shiftSpin = self._spin(side, -10000, 10000, 0, lambda e: None)
        row.Add(self.shiftSpin, 0, wx.RIGHT, 4)
        row.Add(self._button(side, "Aplicar", lambda e: self.audio_edit("shift")), 1)
        s.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        s.Add(self._label(side, "+ = el audio empieza más tarde · − = corta el inicio", muted=True),
              0, wx.LEFT | wx.TOP, 10)

        self._section(side, s, "Detección de tono")
        g2 = wx.FlexGridSizer(2, 2, 6, 8)
        g2.Add(self._label(side, "Mínimo (Hz):"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.floor = self._spin(side, 30, 500, 60, lambda e: self.request_tune())
        g2.Add(self.floor)
        g2.Add(self._label(side, "Máximo (Hz):"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.ceiling = self._spin(side, 200, 2000, 800, lambda e: self.request_tune())
        g2.Add(self.ceiling)
        s.Add(g2, 0, wx.LEFT | wx.TOP, 10)
        s.Add(self._label(side, "Voz grave 60-400 · aguda 100-1000", muted=True), 0, wx.LEFT | wx.TOP, 10)

        s.Add((0, 10))
        self.status = self._label(side, "Abre un audio y/o un MIDI.")
        self.status.Wrap(self.FromDIP(300))
        s.Add(self.status, 0, wx.ALL, 10)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(s, 1, wx.EXPAND | wx.LEFT, self.FromDIP(4))
        outer.Add((0, 0), 0, wx.RIGHT, self.FromDIP(18))  # sitio para la barra de desplazamiento
        wrap = wx.BoxSizer(wx.HORIZONTAL)
        wrap.Add(outer, 1, wx.EXPAND | wx.RIGHT, self.FromDIP(18))
        side.SetSizer(wrap)
        side.SetupScrolling(scroll_x=False, rate_y=12)
        root.Add(side, 0, wx.EXPAND)

        # ---------- zona derecha
        right = wx.Panel(self)
        right.SetBackgroundColour(wxcol(BG))
        r = wx.BoxSizer(wx.VERTICAL)

        tools = wx.BoxSizer(wx.HORIZONTAL)
        self.toolBtns = {}
        for key, label, _ in TOOLS:
            b = self._button(right, label, lambda e, k=key: self.set_tool(k))
            b.SetInitialSize(self.FromDIP(wx.Size(-1, 34)))
            self.toolBtns[key] = b
            tools.Add(b, 0, wx.RIGHT, 4)
        tools.AddSpacer(14)
        tools.Add(self._label(right, "Capas:", muted=True), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.layerBtns = {}
        for key, label in LAYERS:
            b = self._button(right, label, lambda e, k=key: self.set_layer(k))
            b.SetInitialSize(self.FromDIP(wx.Size(70, 34)))
            self.layerBtns[key] = b
            tools.Add(b, 0, wx.RIGHT, 2)
        tools.AddSpacer(14)
        tools.Add(self._button(right, "↶ Deshacer", lambda e: self.undo()), 0, wx.RIGHT, 4)
        tools.Add(self._button(right, "↷ Rehacer", lambda e: self.redo()), 0, wx.RIGHT, 4)
        tools.AddSpacer(14)
        tools.Add(self._label(right, "Zoom:", muted=True), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        for label, fx, fy, tip in (("⟷ −", 1.5, 1, "Alejar en el tiempo (Ctrl+-)"),
                                   ("⟷ +", 1 / 1.5, 1, "Acercar en el tiempo (Ctrl++)"),
                                   ("↕ −", 1, 1.4, "Ver más notas (Ctrl+Shift+-)"),
                                   ("↕ +", 1, 1 / 1.4, "Ver menos notas (Ctrl+Shift++)")):
            b = self._button(right, label, lambda e, a=fx, c=fy: self.zoom(a, c))
            b.SetInitialSize(self.FromDIP(wx.Size(46, 34)))
            b.SetToolTip(tip)
            tools.Add(b, 0, wx.RIGHT, 2)
        vt = self._button(right, "⤢ Ver todo", lambda e: self.reset_view(), accent=False)
        vt.SetToolTip("Ver toda la canción y todas las notas (Ctrl+0)")
        tools.Add(vt, 0, wx.LEFT | wx.RIGHT, 4)

        r.Add(tools, 0, wx.ALL, 8)

        # ---- editor de audio: pestanas arriba (solo en la capa Audio)
        self.audioBar = wx.Panel(right)
        self.audioBar.SetBackgroundColour(wxcol(BG))
        ab = wx.BoxSizer(wx.HORIZONTAL)
        tabs = wx.Panel(self.audioBar)
        tabs.SetBackgroundColour(wxcol(FIELD))
        ts = wx.BoxSizer(wx.HORIZONTAL)
        self.audioTabBtns = {}
        for key, label in (("trim", "✂  Recortar"), ("vol", "🔊  Volumen"), ("edit", "✎  Editar")):
            b_ = self._button(tabs, label, lambda e, k=key: self.set_audio_tab(k))
            b_.SetInitialSize(self.FromDIP(wx.Size(120, 38)))
            f = b_.GetFont()
            f.SetWeight(wx.FONTWEIGHT_BOLD)
            b_.SetFont(f)
            self.audioTabBtns[key] = b_
            ts.Add(b_, 0, wx.ALL, 3)
        tabs.SetSizer(ts)
        ab.Add(tabs, 0)
        ab.AddStretchSpacer()
        rst = self._button(self.audioBar, "↺  Restablecer", lambda e: self.restore_audio())
        rst.SetBackgroundColour(wxcol(BG))
        rst.SetToolTip("Vuelve al audio tal como lo abriste (se puede deshacer con Ctrl+Z)")
        ab.Add(rst, 0, wx.ALIGN_CENTER_VERTICAL)
        self.audioBar.SetSizer(ab)
        r.Add(self.audioBar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        self.audioBar.Hide()
        hrow = wx.BoxSizer(wx.HORIZONTAL)
        self.hint = self._label(right, "", muted=True)
        self.zoomInfo = self._label(right, "", muted=False)
        hrow.Add(self.hint, 1, wx.ALIGN_CENTER_VERTICAL)
        hrow.Add(self.zoomInfo, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 10)
        r.Add(hrow, 0, wx.EXPAND | wx.LEFT | wx.BOTTOM, 10)

        self.fig = Figure(figsize=(8, 6), facecolor=BG)
        gs = self.gs = self.fig.add_gridspec(3, 1, height_ratios=[7.2, 1.35, 1.0], hspace=0.16)
        self.ax = self.fig.add_subplot(gs[0])
        self.wave = self.fig.add_subplot(gs[1], sharex=self.ax)  # forma de onda alineada con el MIDI
        self.ov = self.fig.add_subplot(gs[2])   # vista general de toda la cancion
        self.fig.subplots_adjust(left=0.045, right=0.995, top=0.99, bottom=0.045)
        self.canvas = FigureCanvasWxAgg(right, -1, self.fig)
        self.canvas.SetBackgroundColour(wxcol(BG))
        self.vbar = wx.ScrollBar(right, style=wx.SB_VERTICAL)
        self.hbar = wx.ScrollBar(right, style=wx.SB_HORIZONTAL)
        for bar in (self.vbar, self.hbar):
            bar.Bind(wx.EVT_SCROLL, self.on_scrollbar)
        grid = wx.FlexGridSizer(2, 2, 0, 0)
        grid.AddGrowableCol(0)
        grid.AddGrowableRow(0)
        grid.Add(self.canvas, 1, wx.EXPAND)
        grid.Add(self.vbar, 0, wx.EXPAND)
        grid.Add(self.hbar, 0, wx.EXPAND)
        grid.Add((0, 0))
        r.Add(grid, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 4)

        self.audioCtl = self._build_audio_controls(right)
        r.Add(self.audioCtl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.audioCtl.Hide()

        trans = wx.BoxSizer(wx.HORIZONTAL)
        self.playBtns = []
        for label, kind, acc in (("▶ Original", "orig", False), ("▶ Afinado", "tuned", True),
                                 ("▶ MIDI", "midi", False), ("▶ Afinado + MIDI", "mix", False)):
            b = self._button(right, label, lambda e, k=kind: self.play(k), accent=acc)
            trans.Add(b, 0, wx.RIGHT, 4)
        trans.Add(self._button(right, "■ Stop", lambda e: self.player.stop()), 0, wx.RIGHT, 12)
        self.showOrig = self._check(right, trans, "Curva original", True, self.redraw)
        self.showTuned = self._check(right, trans, "Curva afinada", True, self.redraw)
        self.showSpec = self._check(right, trans, "Espectrograma", False, self.redraw)
        for cb in (self.showOrig, self.showTuned, self.showSpec):
            cb.SetBackgroundColour(wxcol(BG))
        r.Add(trans, 0, wx.ALL, 8)
        r.Add(self._label(right, "Rueda: subir/bajar · Shift+rueda: lados · Ctrl+rueda o Ctrl +/−: zoom · Alt+rueda: zoom vertical · Ctrl+0: ver todo · "
                                 "botón central o barras: deslizar · RePág/AvPág · Espacio: play/stop · Ctrl+A: todas · Ctrl+↓/↑: octava · ↓/↑: semitono · "
                                 "←/→: mover · Supr: borrar · Ctrl+Z: deshacer",
                          muted=True), 0, wx.LEFT | wx.BOTTOM, 10)
        right.SetSizer(r)
        root.Add(right, 1, wx.EXPAND)
        self.SetSizer(root)

        self.canvas.mpl_connect("button_press_event", self.on_press)
        self.canvas.mpl_connect("motion_notify_event", self.on_motion)
        self.canvas.mpl_connect("button_release_event", self.on_release)
        self.canvas.mpl_connect("scroll_event", self.on_scroll)
        self.canvas.mpl_connect("key_press_event", self.on_key)
        self.canvas.mpl_connect("draw_event", self.on_draw_event)
        self.set_tool("edit")
        self._paint_layer_buttons()

    # ======================================================== utilidades ==
    def shift_s(self):
        return self.offset.GetValue() / 1000.0

    def tr(self):
        return int(self.transpose.GetValue())

    def disp(self, n):
        """(inicio, fin, tono) de una nota tal como se ve (con desfase y transposicion)."""
        return n.start + self.shift_s(), n.end + self.shift_s(), n.pitch + self.tr()

    def duration(self):
        if self.sound is not None:
            return self.sound.xmax
        ends = [self.disp(n)[1] for n in self.notes]
        return max(ends + [5.0])

    def set_status(self, text):
        self.status.SetLabel(text)
        self.status.Wrap(self.FromDIP(300))

    def settings(self):
        return tc.TuneSettings(
            strength=self.strength.GetValue() / 100.0,
            expression=self.expression.GetValue() / 100.0,
            retune_ms=float(self.retune.GetValue()),
            offset_ms=float(self.offset.GetValue()),
            transpose=self.tr(),
            octave_fix=self.octaveCheck.GetValue(),
            hold=self.holdCheck.GetValue(),
            pitch_floor=float(self.floor.GetValue()),
            pitch_ceiling=float(max(self.ceiling.GetValue(), self.floor.GetValue() + 50)),
        )

    def set_tool(self, key):
        self.tool = key
        for k, b in self.toolBtns.items():
            b.SetBackgroundColour(wxcol(ACCENT if k == key else FIELD))
            b.SetForegroundColour(wxcol("#1b1c20" if k == key else FG))
            b.Refresh()
        self.hint.SetLabel(dict((k, h) for k, _, h in TOOLS)[key])
        # que la herramienta tenga algo que editar en la capa visible
        if getattr(self, "layer", "todo") == "audio" and key in ("edit", "add"):
            self.set_layer("todo")
        elif getattr(self, "layer", "todo") == "midi" and key == "pitch":
            self.set_layer("todo")

    def _paint_layer_buttons(self):
        for k, b in self.layerBtns.items():
            on = k == self.layer
            b.SetBackgroundColour(wxcol("#4a6fa5" if on else FIELD))
            b.SetForegroundColour(wxcol("#ffffff" if on else FG))
            b.Refresh()

    def _apply_layout(self):
        """En la capa Audio la forma de onda se agranda (como un editor de audio)."""
        if not hasattr(self, "gs"):
            return
        self.gs.set_height_ratios([4.6, 3.6, 0.9] if self.layer == "audio" else [7.2, 1.35, 1.0])
        for i, a_ in enumerate((self.ax, self.wave, self.ov)):
            a_.set_position(self.gs[i].get_position(self.fig))

    def set_layer(self, key):
        self.layer = key
        self._paint_layer_buttons()
        self.audioBar.Show(key == "audio")
        self.audioCtl.Show(key == "audio")
        if key == "audio":
            self.set_audio_tab(self.audio_tab)
            if not self.selection and self.sound is not None:
                self.set_selection((0.0, self.sound.xmax), draw=False)
        self.audioBar.GetParent().Layout()
        self._apply_layout()
        if key == "audio" and self.tool in ("edit", "add"):
            self.set_tool("range")
        elif key == "midi" and self.tool == "pitch":
            self.set_tool("edit")
        if key == "audio":
            self.sel = set()
            self.update_note_panel()
        self.redraw()

    # ============================================================ deshacer ==
    def snapshot(self):
        return (copy.deepcopy(self.notes), dict(self.manual), self.sound, set(self.sel), list(self.time_edits))

    def push_undo(self):
        self.undo_stack.append(self.snapshot())
        self.undo_stack = self.undo_stack[-60:]
        self.redo_stack.clear()

    def _restore(self, snap):
        self.notes, self.manual, sound, sel = copy.deepcopy(snap[0]), dict(snap[1]), snap[2], snap[3]
        if sound is not self.sound:
            self.sound = sound
            self.result = None
        self.sel = {i for i in sel if i < len(self.notes)}
        self.time_edits = list(snap[4]) if len(snap) > 4 else []
        if self.selection and self.sound is not None and self.selection[1] > self.sound.xmax:
            self.selection = (min(self.selection[0], self.sound.xmax - 0.05), self.sound.xmax)
        self.update_note_panel()
        self.redraw()
        self.request_tune()

    def undo(self):
        if not self.undo_stack:
            return
        self.redo_stack.append(self.snapshot())
        self._restore(self.undo_stack.pop())
        self.set_status("Deshecho.")

    def redo(self):
        if not self.redo_stack:
            return
        self.undo_stack.append(self.snapshot())
        self._restore(self.redo_stack.pop())
        self.set_status("Rehecho.")

    # ============================================================ archivos ==
    def on_open_audio(self, event):
        with wx.FileDialog(self, "Abrir audio", wildcard="Audio|*.wav;*.flac;*.aiff;*.aif;*.mp3|Todos|*.*",
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            self.load_audio(dlg.GetPath())

    def load_audio(self, path):
        try:
            snd = tc.load_audio(path)
        except Exception as ex:
            wx.MessageBox(f"No pude abrir el audio:\n{ex}\n\nSi es mp3, conviértelo a WAV.", "Error", wx.ICON_ERROR)
            return
        self.push_undo()
        self.sound = snd
        self.sound_loaded = snd
        self.time_edits = []
        self.audio_path = path
        self.audioText.SetValue(os.path.basename(path))
        self.manual = {}
        self.result = None
        self.final = None
        self.cursor_s = 0.0
        self.selection = None
        self.view = None
        self.redraw()
        self.request_tune()

    def on_open_midi(self, event):
        with wx.FileDialog(self, "Abrir MIDI", wildcard="MIDI|*.mid;*.midi|Todos|*.*",
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            self.load_midi(dlg.GetPath())

    def load_midi(self, path):
        try:
            tracks = tc.load_midi(path)
        except Exception as ex:
            wx.MessageBox(f"No pude abrir el MIDI:\n{ex}", "Error", wx.ICON_ERROR)
            return
        if not tracks:
            wx.MessageBox("Ese MIDI no tiene notas.", "MIDI vacío", wx.ICON_WARNING)
            return
        self.tracks = tracks
        self.midiText.SetValue(os.path.basename(path))
        self.trackChoice.Set([t.label() for t in tracks])
        self.trackChoice.SetSelection(0)
        self.push_undo()
        self.notes = copy.deepcopy(tracks[0].notes)
        self.sel = set()
        self.view = None
        self.update_note_panel()
        self.redraw()
        self.request_tune()

    def on_track(self, event):
        i = self.trackChoice.GetSelection()
        if 0 <= i < len(self.tracks):
            self.push_undo()
            self.notes = copy.deepcopy(self.tracks[i].notes)
            self.sel = set()
            self.update_note_panel()
            self.redraw()
            self.request_tune()

    def on_save_midi(self, event):
        if not self.notes:
            wx.MessageBox("No hay notas que guardar.", "MIDI vacío")
            return
        base = os.path.splitext(os.path.basename(self.audio_path or "melodia"))[0] + "_editado.mid"
        with wx.FileDialog(self, "Guardar MIDI", defaultFile=base, wildcard="MIDI|*.mid",
                           defaultDir=os.path.dirname(self.audio_path) if self.audio_path else "",
                           style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = dlg.GetPath()
        out = [tc.Note(*self.disp(n)[:2], self.disp(n)[2], n.velocity) for n in self.notes]
        tc.save_midi(out, path)
        self.set_status(f"MIDI guardado: {os.path.basename(path)}\n(con el desfase y la transposición aplicados)")

    def on_export(self, event):
        if self.final is None:
            wx.MessageBox("Primero abre un audio.", "Nada que exportar")
            return
        base = os.path.splitext(os.path.basename(self.audio_path))[0] + "_afinado.wav"
        with wx.FileDialog(self, "Guardar audio afinado", defaultDir=os.path.dirname(self.audio_path),
                           defaultFile=base, wildcard="WAV|*.wav",
                           style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = dlg.GetPath()
        snd = self.final
        peak = float(np.max(np.abs(snd.values))) if snd.values.size else 0
        note = ""
        if peak > 0.999:
            snd = tc._new_sound(snd.values[0] / peak * 0.98, snd.sampling_frequency)
            note = " (se bajó el volumen para que no sature)"
        snd.save(path, "WAV")
        self.set_status(f"Guardado: {os.path.basename(path)}{note}")

    # ============================================================= afinar ==
    def on_view_param(self):
        self.redraw()
        self.request_tune()

    def _signature(self, st):
        notes = tuple((round(n.start, 5), round(n.end, 5), n.pitch) for n in self.notes)
        man = tuple(sorted(self.manual.items())) if self.manual else ()
        return (id(self.sound), notes, man, st.strength, st.expression, st.retune_ms, st.offset_ms,
                st.transpose, st.octave_fix, st.hold, st.pitch_floor, st.pitch_ceiling)

    def request_tune(self):
        if self.sound is None:
            self.result = None
            self.final = None
            self.redraw()
            return
        if self.busy:
            self.pending = True
            return
        self.busy = True
        self.pending = False
        st = self.settings()
        sig = self._signature(st)
        reuse = self.result if (sig == self.last_sig and self.result is not None) else None
        self.set_status("Aplicando volumen…" if reuse else "Afinando…")
        args = (self.sound, copy.deepcopy(self.notes), st, dict(self.manual),
                float(self.globalGain.GetValue()), sig, reuse)
        threading.Thread(target=self._tune_worker, args=args, daemon=True).start()

    def _tune_worker(self, sound, notes, st, manual, gdb, sig, reuse):
        try:
            if reuse is not None:
                result = reuse
                # los volumenes de las notas pueden haber cambiado: copiar gain_db
                shifted = tc.monophonic([tc.Note(n.start + st.offset_ms / 1000.0, n.end + st.offset_ms / 1000.0,
                                                 n.pitch + st.transpose, n.velocity, n.gain_db) for n in notes])
                result.notes = shifted
            else:
                key = (id(sound), st.pitch_floor, st.pitch_ceiling)
                cache = self.analysis_cache
                if cache is None or cache[0] != key:
                    if cache is None or cache[2] is not sound:
                        wx.CallAfter(self.set_status, "Analizando el tono del audio…")
                    analysis = tc.analyze(sound, st)
                    self.analysis_cache = cache = (key, analysis, sound)
                result = tc.tune(sound, notes, st, cache[1], manual=manual)
            final = tc.apply_gains(result.tuned, result.notes, gdb)
            wx.CallAfter(self._tune_done, sound, result, final, None, sig)
        except Exception as ex:
            wx.CallAfter(self._tune_done, sound, None, None, ex, None)

    def _tune_done(self, sound, result, final, error, sig=None):
        self.busy = False
        if error is not None:
            self.set_status("Error al afinar")
            wx.MessageBox(str(error), "Error", wx.ICON_ERROR)
        elif sound is self.sound:
            self.result, self.final = result, final
            self.last_sig = sig
            dev = np.abs(result.orig_midi - result.target_midi)
            dev = dev[~np.isnan(dev)]
            msg = f"Listo · {len(self.notes)} notas · {self.sound.xmax:.1f} s"
            k = result.octave_shift
            if k:
                msg += (f" · MIDI {'bajado' if k < 0 else 'subido'} {abs(k)} octava{'s' if abs(k) > 1 else ''} "
                        f"para tu voz (contorno naranja punteado)")
            if len(dev):
                msg += f" · desafine medio {np.mean(dev) * 100:.0f} cents"
            self.set_status(msg)
            self.redraw()
        if self.pending or (self.sound is not None and sound is not self.sound):
            self.request_tune()

    # ============================================================ grafico ==
    # El grafico se arma UNA vez (init_scene) y despues solo se actualizan los
    # datos de cada capa. Lo que se mueve rapido (linea de reproduccion, nota
    # arrastrada, lapiz, rango) se dibuja con "blitting": se guarda una foto del
    # fondo y solo se repinta esa capa encima, a ~60 fps.

    def init_scene(self):
        ax = self.ax
        ax.set_facecolor(PLOT_BG)
        for sp in ax.spines.values():
            sp.set_color(OCT_LINE)
        ax.tick_params(colors=MUTED, labelsize=9, length=3)
        ax.tick_params(axis="x", labelbottom=False)
        ax.grid(axis="x", color=OCT_LINE, lw=0.5, alpha=0.6)
        ax.set_axisbelow(True)
        blend = mtransforms.blended_transform_factory(ax.transData, ax.transAxes)
        XL, XR = -1e4, 1e6

        # filas del piano (una sola coleccion = muy rapido de dibujar)
        rows = [[(XL, p - 0.5), (XR, p - 0.5), (XR, p + 0.5), (XL, p + 0.5)]
                for p in range(0, 128) if p % 12 in BLACK_KEYS]
        ax.add_collection(PolyCollection(rows, facecolors=ROW_BLACK, edgecolors="none", zorder=0))
        octs = [[(XL, p - 0.5), (XR, p - 0.5)] for p in range(0, 128, 12)]
        ax.add_collection(LineCollection(octs, colors=OCT_LINE, linewidths=0.9, zorder=0.1))
        self.beyond = Rectangle((0, 0), XR, 1, transform=blend, facecolor="#000000", alpha=0.28,
                                lw=0, zorder=0.2, visible=False)
        ax.add_patch(self.beyond)

        self.notes_coll = PolyCollection([], facecolors=NOTE, edgecolors=NOTE_EDGE, linewidths=0.9,
                                         alpha=0.78, zorder=1)
        ax.add_collection(self.notes_coll)
        # donde suenan de verdad las notas cuando "Respetar la octava" mueve el MIDI
        self.ghost_coll = PolyCollection([], facecolors="none", edgecolors=ACCENT, linewidths=1.2,
                                         linestyles=(0, (4, 3)), alpha=0.75, zorder=0.95)
        ax.add_collection(self.ghost_coll)
        self.hold_coll = LineCollection([], colors=NOTE_EDGE, linewidths=1.6, linestyles=(0, (3, 3)),
                                        alpha=0.7, zorder=0.9)
        ax.add_collection(self.hold_coll)
        self.sel_coll = PolyCollection([], facecolors=NOTE_SELFILL, edgecolors=NOTE_SEL, linewidths=2.0,
                                       alpha=0.95, zorder=1.3)
        ax.add_collection(self.sel_coll)
        self.drag_coll = PolyCollection([], facecolors=NOTE_SELFILL, edgecolors=NOTE_SEL, linewidths=2.0,
                                        alpha=0.95, zorder=7, animated=True, visible=False)
        ax.add_collection(self.drag_coll)
        self.marquee = Rectangle((0, 0), 0, 0, facecolor="#ffffff", alpha=0.08, edgecolor="#ffffff",
                                 lw=1.0, ls="--", zorder=9, animated=True, visible=False)
        ax.add_patch(self.marquee)
        self.marquee_edge = Rectangle((0, 0), 0, 0, facecolor="none", edgecolor="#ffffff", lw=1.0, ls="--",
                                      zorder=9, animated=True, visible=False)
        ax.add_patch(self.marquee_edge)

        self.orig_line, = ax.plot([], [], color=ORIG, lw=1.3, zorder=2, label="Original")
        self.tuned_line, = ax.plot([], [], color=ACCENT, lw=1.9, zorder=3, label="Afinado")
        self.manual_line, = ax.plot([], [], color=DRAWN, lw=1.4, ls="--", zorder=4, label="Dibujado")
        self.legend = None
        self._legend_items = None

        self.sel_span = Rectangle((0, 0), 0, 1, transform=blend, facecolor=SEL_SPAN, alpha=0.10,
                                  lw=0, zorder=0.5, visible=False)
        ax.add_patch(self.sel_span)
        self.cursor_line = ax.axvline(0, color="#4ade80", lw=1, zorder=5)
        self.play_line = ax.axvline(0, color="#ff4d4d", lw=1.6, zorder=8, visible=False, animated=True)
        self.label_texts = []

        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: tc.note_name(v) if 0 <= v <= 127 else ""))

        wv = self.wave
        wv.set_facecolor("#15161a")
        for sp in wv.spines.values():
            sp.set_color(OCT_LINE)
        wv.tick_params(colors=MUTED, labelsize=9, length=3)
        wv.set_yticks([])
        wv.set_ylim(-1.05, 1.35)
        wv.text(0.003, 0.04, "AUDIO  ·  arrastra aquí para seleccionar un tramo", transform=wv.transAxes,
                color=MUTED, fontsize=7.5, va="bottom", ha="left", zorder=10)
        wv.axhline(0, color=OCT_LINE, lw=0.6, zorder=0.5)
        wblend = mtransforms.blended_transform_factory(wv.transData, wv.transAxes)
        self.wave_line, = wv.plot([], [], color="#6f9fe6", lw=0.8, zorder=1)
        self.wave_notes = LineCollection([], colors=NOTE_EDGE, linewidths=3.0, zorder=2, alpha=0.85)
        wv.add_collection(self.wave_notes)
        self.wave_span = Rectangle((0, 0), 0, 1, transform=wblend, facecolor=SEL_SPAN, alpha=0.16,
                                   lw=0, zorder=0.6, visible=False)
        wv.add_patch(self.wave_span)
        self.wave_beyond = Rectangle((0, 0), 1e6, 1, transform=wblend, facecolor="#000000", alpha=0.35,
                                     lw=0, zorder=3, visible=False)
        wv.add_patch(self.wave_beyond)
        self.wave_cursor = wv.axvline(0, color="#4ade80", lw=1, zorder=5)
        bub = dict(boxstyle="round,pad=0.35", fc=PANEL, ec=ACCENT, lw=1.2)
        self.handles = []
        self.bubbles = []
        for side in (0, 1):
            h = Rectangle((0, 0), 0, 1, transform=wblend, facecolor=ACCENT, lw=0, zorder=9, visible=False)
            wv.add_patch(h)
            self.handles.append(h)
            t_ = wv.text(0, 1.02, "", transform=wblend, color=FG, fontsize=8.5, ha="center", va="bottom",
                         zorder=10, bbox=bub, visible=False, clip_on=False, fontweight="bold")
            self.bubbles.append(t_)
        self.wave_title = wv.text(0.5, 0.97, "", transform=wv.transAxes, color=ACCENT, fontsize=9,
                                  ha="center", va="top", zorder=10, fontweight="bold")
        self.wave_len = wv.text(0.5, 0.04, "", transform=wv.transAxes, color=FG, fontsize=8.5,
                                ha="center", va="bottom", zorder=10)
        self.wave_sel_poly = None
        self.wave_play = wv.axvline(0, color="#ff4d4d", lw=1.4, zorder=8, visible=False, animated=True)

        ov = self.ov
        ov.set_facecolor("#17181c")
        for sp in ov.spines.values():
            sp.set_color(OCT_LINE)
        ov.tick_params(colors=MUTED, labelsize=8, length=2)
        ov.set_yticks([])
        ov.set_navigate(False)
        ov.text(0.0, 1.06, "VISTA GENERAL  ·  clic o arrastra para moverte  ·  rueda = zoom  ·  tiempo en segundos",
                transform=ov.transAxes,
                color=MUTED, fontsize=8, va="bottom", ha="left", zorder=10)
        self.ov_notes = LineCollection([], colors=NOTE_EDGE, linewidths=2.2, zorder=1)
        ov.add_collection(self.ov_notes)
        self.ov_curve, = ov.plot([], [], color=ACCENT, lw=0.8, zorder=2, alpha=0.9)
        self.ov_box = Rectangle((0, 0), 0, 0, facecolor="#ffffff", alpha=0.10, edgecolor="#ffffff",
                                lw=1.2, zorder=3)
        ov.add_patch(self.ov_box)
        self.ov_play = ov.axvline(0, color="#ff4d4d", lw=1.2, zorder=4, visible=False, animated=True)
        for a_ in (ax, wv, ov):
            a_.set_autoscale_on(False)  # que dibujar no cambie el zoom
        self.fit_view()

    # ---------------------------------------------------------- blitting --
    def _animated(self):
        arts = [self.play_line, self.ov_play, self.wave_play, self.drag_coll, self.marquee, self.marquee_edge]
        if self.manual_line.get_animated():
            arts.append(self.manual_line)
        if self.sel_span.get_animated():
            arts += [self.sel_span, self.wave_span] + self.handles + self.bubbles
        return [a for a in arts if a.get_visible()]

    def on_draw_event(self, event):
        self.bg = self.canvas.copy_from_bbox(self.fig.bbox)
        for a in self._animated():
            a.axes.draw_artist(a)

    def blit(self):
        if self.bg is None:
            self.canvas.draw_idle()
            return
        self.canvas.restore_region(self.bg)
        for a in self._animated():
            a.axes.draw_artist(a)
        self.canvas.blit(self.fig.bbox)

    def draw_now(self):
        """Dibujo completo inmediato (para capturar el fondo antes de animar)."""
        self.canvas.draw()

    # ------------------------------------------------------------- vista --
    def auto_view(self):
        pitches = [self.disp(n)[2] for n in self.notes]
        if self.result is not None and len(self.result.orig_midi):
            pitches += list(np.percentile(self.result.orig_midi, [2, 98]))
        if self.manual:
            pitches += [min(self.manual.values()), max(self.manual.values())]
        lo = int(np.floor(min(pitches))) - 3 if pitches else 52
        hi = int(np.ceil(max(pitches))) + 3 if pitches else 76
        if hi - lo < 14:
            mid = (hi + lo) / 2
            lo, hi = int(mid - 7), int(mid + 7)
        return (0, self.duration()), (lo - 0.5, hi + 0.5)

    def fit_view(self):
        (x0, x1), (y0, y1) = self.auto_view()
        self.ax.set_xlim(x0, x1)
        self.ax.set_ylim(y0, y1)
        self.on_view_changed()

    def reset_view(self):
        self.view = None
        self.fit_view()
        self.view = (self.ax.get_xlim(), self.ax.get_ylim())
        self.canvas.draw_idle()

    # escala de las barras: 4 pasos por semitono, 100 por segundo
    YS, XS = 4, 100

    def x_extent(self):
        return max(self.duration(), max((self.disp(n)[1] for n in self.notes), default=0)) + 2.0

    def clamp_view(self, x0, x1, y0, y1):
        w, h = x1 - x0, y1 - y0
        h = min(h, 128.0)
        y0 = min(max(y0, -0.5), 127.5 - h)
        xmax = max(self.x_extent(), w - 0.5)
        x0 = min(max(x0, -0.5), xmax - w)
        return x0, x0 + w, y0, y0 + h

    def set_view(self, x0, x1, y0, y1, draw=True):
        x0, x1, y0, y1 = self.clamp_view(x0, x1, y0, y1)
        self.ax.set_xlim(x0, x1)
        self.ax.set_ylim(y0, y1)
        self.view = ((x0, x1), (y0, y1))
        self.on_view_changed()
        if draw:
            self.canvas.draw_idle()

    def zoom(self, fx, fy, xc=None, yc=None):
        """Acerca (<1) o aleja (>1) alrededor del centro de la vista (o de xc/yc)."""
        (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
        xc = (x0 + x1) / 2 if xc is None else xc
        yc = (y0 + y1) / 2 if yc is None else yc
        w = min(max((x1 - x0) * fx, 0.05), self.x_extent() + 1.0)
        h = min(max((y1 - y0) * fy, 6.0), 128.0)
        rx = (xc - x0) / (x1 - x0)
        ry = (yc - y0) / (y1 - y0)
        self.set_view(xc - w * rx, xc + w * (1 - rx), yc - h * ry, yc + h * (1 - ry))

    def overview_range(self):
        ps = [self.disp(n)[2] for n in self.notes]
        if self.result is not None and len(self.result.orig_midi):
            ps += list(np.percentile(self.result.tuned_midi, [1, 99]))
        lo, hi = (min(ps) - 2, max(ps) + 2) if ps else (48, 84)
        end = max(self.duration(), max((self.disp(n)[1] for n in self.notes), default=0))
        return (-0.02 * end, end * 1.01 + 0.05), (lo, max(hi, lo + 12))

    def refresh_overview(self):
        segs = [[(s, p), (e, p)] for s, e, p in (self.disp(n) for n in self.notes)]
        self.ov_notes.set_segments(segs)
        self.ov_notes.set_visible(self.layer != "audio")
        r = self.result
        if r is not None and len(r.times):
            step = max(1, len(r.times) // 4000)  # pocos puntos: la vista general es pequena
            self.ov_curve.set_data(*self._gaps(r.times[::step], r.tuned_midi[::step], max_gap=0.03 * step))
        else:
            self.ov_curve.set_data([], [])
        self.ov_curve.set_visible(self.layer != "midi")
        (a, b), (c, d) = self.overview_range()
        self.ov.set_xlim(a, b)
        self.ov.set_ylim(c, d)
        self.update_ov_box()

    def update_ov_box(self):
        (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
        self.ov_box.set_bounds(x0, y0, x1 - x0, y1 - y0)
        if hasattr(self, "zoomInfo"):
            w = x1 - x0
            txt = f"🔍 {w:.1f} s visibles · {int(round(y1 - y0))} notas de alto"
            if self.zoomInfo.GetLabel() != txt:
                self.zoomInfo.SetLabel(txt)

    def _ov_goto(self, event):
        x, y = event.xdata, event.ydata
        if x is None:
            return
        (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
        w, h = x1 - x0, y1 - y0
        self.set_view(x - w / 2, x + w / 2, y - h / 2, y + h / 2)

    def update_scrollbars(self):
        if not hasattr(self, "vbar"):
            return
        (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
        vr = int(128 * self.YS)
        vt = max(1, int((y1 - y0) * self.YS))
        vp = int(round((127.5 - y1) * self.YS))
        self.vbar.SetScrollbar(max(0, min(vp, vr - vt)), vt, vr, vt, True)
        xr = int(max(self.x_extent() + 0.5, x1 + 0.5) * self.XS)
        xt = max(1, int((x1 - x0) * self.XS))
        xp = int(round((x0 + 0.5) * self.XS))
        self.hbar.SetScrollbar(max(0, min(xp, xr - xt)), xt, xr, xt, True)

    def on_scrollbar(self, event):
        (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
        if event.GetOrientation() == wx.VERTICAL:
            top = 127.5 - self.vbar.GetThumbPosition() / self.YS
            h = y1 - y0
            self.set_view(x0, x1, top - h, top)
        else:
            nx0 = self.hbar.GetThumbPosition() / self.XS - 0.5
            self.set_view(nx0, nx0 + (x1 - x0), y0, y1)

    def on_view_changed(self):
        """Ajusta etiquetas del eje y de las notas al zoom actual."""
        self.update_scrollbars()
        if hasattr(self, "ov_box"):
            self.update_ov_box()
        if hasattr(self, "wave_line"):
            self.refresh_wave()
            self.place_handles()
        y0, y1 = self.ax.get_ylim()
        span = y1 - y0
        step = 1 if span <= 30 else (2 if span <= 48 else 12)
        lo = int(np.ceil(y0))
        lo += (-lo) % step if step == 12 else 0
        self.ax.yaxis.set_major_locator(FixedLocator(np.arange(lo, int(y1) + 1, step)))
        self.ax.tick_params(axis="y", labelsize=9 if span <= 30 else 8)
        self.refresh_labels()

    def refresh_labels(self):
        for t in self.label_texts:
            t.remove()
        self.label_texts = []
        (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
        if y1 - y0 > 48 or self.layer == "audio":
            return
        px_per_s = self.ax.bbox.width / max(1e-9, x1 - x0)
        count = 0
        for i, n in enumerate(self.notes):
            if self.dragging and i in self.sel:
                continue
            s, e, p = self.disp(n)
            if e < x0 or s > x1 or p < y0 or p > y1:
                continue
            if (e - s) * px_per_s < 26:
                continue
            self.label_texts.append(self.ax.text(max(s, x0) + 3 / px_per_s, p, self._note_label(n),
                                                 color="#ffffff", fontsize=8, va="center", ha="left",
                                                 zorder=1.5, clip_on=True))
            count += 1
            if count > 300:
                break

    # ------------------------------------------------------- actualizar --
    def redraw(self):
        """Actualiza todas las capas (sin reconstruir el grafico) y pide un dibujo."""
        if self.view is None:
            (x0, x1), (y0, y1) = self.auto_view()
            self.ax.set_xlim(x0, x1)
            self.ax.set_ylim(y0, y1)
            # fijar la vista cuando ya esta todo cargado, para que no salte al editar
            if self.result is not None or self.sound is None:
                self.view = ((x0, x1), (y0, y1))
        self.refresh_notes(draw=False)
        self.refresh_curves()
        self.refresh_manual()
        self.refresh_marks()
        self.refresh_overview()
        self.refresh_spec_visibility()
        self.on_view_changed()
        self.canvas.draw_idle()

    def _note_verts(self, n):
        s, e, p = self.disp(n)
        return [(s, p - 0.42), (e, p - 0.42), (e, p + 0.42), (s, p + 0.42)]

    def refresh_notes(self, draw=True):
        show = True
        self.sel = {i for i in self.sel if i < len(self.notes)}
        if self.layer == "audio":   # en la capa Audio las notas son solo una guia (contorno)
            self.notes_coll.set_facecolor("none")
            self.notes_coll.set_edgecolor("#ffffff")
            self.notes_coll.set_alpha(0.45)
        else:
            self.notes_coll.set_facecolor(NOTE)
            self.notes_coll.set_edgecolor(NOTE_EDGE)
            self.notes_coll.set_alpha(0.78)
        if hasattr(self, "wave_notes"):
            self.refresh_wave_notes()
        if hasattr(self, "hold_coll"):
            self.refresh_hold()
            self.refresh_ghost()
        self.notes_coll.set_verts([self._note_verts(n) for i, n in enumerate(self.notes) if i not in self.sel])
        sel_verts = [] if self.dragging else [self._note_verts(self.notes[i]) for i in sorted(self.sel)]
        self.sel_coll.set_verts(sel_verts)
        self.notes_coll.set_visible(show)
        self.sel_coll.set_visible(self.layer != "audio")
        if hasattr(self, "ov_notes") and not self.dragging:
            self.refresh_overview()
        if draw:
            self.refresh_labels()
            self.canvas.draw_idle()

    def refresh_ghost(self):
        k = self.result.octave_shift if self.result is not None else 0
        if k and self.layer != "audio" and not self.dragging:
            verts = []
            for n in self.notes:
                s_, e_, p_ = self.disp(n)
                p_ += 12 * k
                verts.append([(s_, p_ - 0.42), (e_, p_ - 0.42), (e_, p_ + 0.42), (s_, p_ + 0.42)])
            self.ghost_coll.set_verts(verts)
            self.ghost_coll.set_visible(True)
        else:
            self.ghost_coll.set_visible(False)

    def refresh_hold(self):
        """Lineas punteadas donde una nota se sostiene hasta la siguiente."""
        segs = []
        if self.holdCheck.GetValue() and self.notes:
            mono = tc.monophonic([tc.Note(*self.disp(n), n.velocity) for n in self.notes])
            end = self.sound.xmax if self.sound is not None else None
            for i, n in enumerate(mono):
                nxt = mono[i + 1].start if i + 1 < len(mono) else end
                if nxt is not None and nxt - n.end > 0.02:
                    segs.append([(n.end, n.pitch), (nxt, n.pitch)])
        self.hold_coll.set_segments(segs)
        self.hold_coll.set_visible(self.layer != "audio" and not self.dragging)

    def on_hold_toggle(self):
        self.refresh_hold()
        self.canvas.draw_idle()
        self.request_tune()

    def update_note_artist(self, i):
        self.refresh_notes()

    def refresh_curves(self):
        r = self.result
        if r is not None and len(r.times):
            self.orig_line.set_data(*self._gaps(r.times, r.orig_midi))
            self.tuned_line.set_data(*self._gaps(r.times, r.tuned_midi))
        else:
            self.orig_line.set_data([], [])
            self.tuned_line.set_data([], [])
        audio = self.layer != "midi"
        self.orig_line.set_visible(audio and self.showOrig.GetValue())
        self.tuned_line.set_visible(audio and self.showTuned.GetValue())
        self.manual_line.set_visible(audio)
        want = [a for a, ok in ((self.orig_line, r is not None), (self.tuned_line, r is not None),
                                (self.manual_line, bool(self.manual))) if ok and self.layer != "midi"]
        if want != getattr(self, "_legend_items", None):
            self._legend_items = want
            if self.legend is not None:
                self.legend.remove()
                self.legend = None
            if want:
                self.legend = self.ax.legend(handles=want, loc="upper right", fontsize=9, facecolor=PANEL,
                                             edgecolor=OCT_LINE, framealpha=0.9)
                for tx in self.legend.get_texts():
                    tx.set_color(FG)

    def refresh_manual(self):
        self.manual_line.set_data(*self._manual_xy())

    def refresh_marks(self):
        self.cursor_line.set_xdata([self.cursor_s, self.cursor_s])
        if self.selection:
            a, b = self.selection
            self.sel_span.set_x(a)
            self.sel_span.set_width(b - a)
            self.sel_span.set_visible(True)
        else:
            self.sel_span.set_visible(False)
        if self.sound is not None:
            self.beyond.set_x(self.sound.xmax)
            self.beyond.set_visible(True)
            self.wave_beyond.set_x(self.sound.xmax)
            self.wave_beyond.set_visible(True)
        else:
            self.beyond.set_visible(False)
            self.wave_beyond.set_visible(False)
        self.wave_cursor.set_xdata([self.cursor_s, self.cursor_s])
        self.wave_span.set_visible(self.sel_span.get_visible())
        self.wave_span.set_x(self.sel_span.get_x())
        self.wave_span.set_width(self.sel_span.get_width())
        self.place_handles()
        self.update_time_boxes()

    def place_handles(self):
        if not hasattr(self, "handles"):
            return
        show = bool(self.selection) and self.sound is not None
        x0, x1 = self.ax.get_xlim()
        w = (x1 - x0) / max(1.0, self.wave.bbox.width) * self.FromDIP(5)  # 5 px de ancho
        for i in (0, 1):
            self.handles[i].set_visible(show)
            self.bubbles[i].set_visible(show)
        if not show:
            return
        a, b = self.selection
        for i, x in enumerate((a, b)):
            self.handles[i].set_x(x - w / 2 if i == 0 else x - w / 2)
            self.handles[i].set_width(w)
            self.bubbles[i].set_position((x, 1.02))
            self.bubbles[i].set_text(fmt_t(x))

    # ------------------------------------------------- franja de audio --
    def refresh_wave(self):
        if self.sound is None:
            if self.wave_poly is not None:
                self.wave_poly.remove()
                self.wave_poly = None
            self.wave_line.set_data([], [])
            return
        self.place_handles()
        x0, x1 = self.ax.get_xlim()
        bins = max(200, int(self.wave.bbox.width))
        v = self.sound.values[0]
        t, mn, mx = tc.envelope(v, self.sound.sampling_frequency, max(0.0, x0), x1, bins)
        peak = float(np.max(np.abs(v))) if len(v) else 1.0
        g = 0.98 / peak if peak > 1e-6 else 1.0
        if self.wave_poly is not None:
            self.wave_poly.remove()
            self.wave_poly = None
        if self.wave_sel_poly is not None:
            self.wave_sel_poly.remove()
            self.wave_sel_poly = None
        dim = self.selection is not None and self.layer == "audio"
        base = "#3a5684" if dim else "#4f7fcf"
        if len(t) and not np.array_equal(mn, mx):
            self.wave_poly = self.wave.fill_between(t, mn * g, mx * g, color=base, lw=0, zorder=1)
            self.wave_line.set_data([], [])
            if dim:
                a, b = self.selection
                m = (t >= a) & (t <= b)
                if m.any():
                    self.wave_sel_poly = self.wave.fill_between(t[m], mn[m] * g, mx[m] * g, color=ACCENT,
                                                                lw=0, zorder=1.1)
        else:
            self.wave_line.set_data(t, mn * g)
        if self.layer == "audio":
            self.wave_title.set_text(os.path.basename(self.audio_path) if self.audio_path else "")
            self.wave_len.set_text(fmt_t(self.sound.xmax))
        else:
            self.wave_title.set_text("")
            self.wave_len.set_text("")

    def refresh_wave_notes(self):
        segs = [[(s, 1.17), (e, 1.17)] for s, e, p in (self.disp(n) for n in self.notes)]
        self.wave_notes.set_segments(segs)

    # ------------------------------------------------- espectrograma --
    def ensure_spectrogram(self):
        snd = self.sound
        if snd is None or (self.spec is not None and self.spec[0] == id(snd)) or getattr(self, "_spec_busy", False):
            return
        self._spec_busy = True

        def work():
            try:
                img, ext = tc.spectrogram(snd)
                wx.CallAfter(self._spec_done, snd, img, ext)
            except Exception:
                wx.CallAfter(self._spec_done, snd, None, None)
        threading.Thread(target=work, daemon=True).start()

    def _spec_done(self, snd, img, ext):
        self._spec_busy = False
        if snd is not self.sound:
            if self.want_spec():
                self.ensure_spectrogram()
            return
        if img is None:
            return
        self.spec = (id(snd), img, ext)
        if self.spec_img is not None:
            self.spec_img.remove()
        xl, yl = self.ax.get_xlim(), self.ax.get_ylim()
        self.spec_img = self.ax.imshow(img, extent=ext, origin="lower", aspect="auto", cmap="magma",
                                       interpolation="bilinear", zorder=0.08, alpha=0.95)
        self.ax.set_xlim(xl)
        self.ax.set_ylim(yl)
        self.refresh_spec_visibility()
        self.canvas.draw_idle()

    def want_spec(self):
        return self.layer == "audio" or self.showSpec.GetValue()

    def refresh_spec_visibility(self):
        want = self.want_spec()
        if want:
            self.ensure_spectrogram()
        ok = self.spec_img is not None and self.spec is not None and self.sound is not None \
            and self.spec[0] == id(self.sound)
        if self.spec_img is not None:
            self.spec_img.set_visible(want and ok)

    def _note_label(self, n):
        lab = tc.note_name(n.pitch + self.tr())
        if abs(n.gain_db) > 0.05:
            lab += f"  {n.gain_db:+.0f} dB"
        return lab

    def _manual_xy(self):
        if not self.manual:
            return [], []
        keys = np.array(sorted(self.manual))
        t = keys * tc.GRID
        y = np.array([self.manual[k] for k in keys])
        return self._gaps(t, y, max_gap=tc.GRID * 1.5)

    @staticmethod
    def _gaps(t, y, max_gap=0.03):
        t = np.asarray(t, dtype=float)
        y = np.asarray(y, dtype=float)
        if len(t) < 2:
            return t, y
        gaps = np.where(np.diff(t) > max_gap)[0]
        return np.insert(t, gaps + 1, t[gaps] + 1e-4), np.insert(y, gaps + 1, np.nan)

    # ===================================================== notas: helpers ==
    def hit_note(self, event):
        x, y = event.xdata, event.ydata
        if x is None or self.layer == "audio":
            return None, None
        for i in reversed(range(len(self.notes))):
            s, e, p = self.disp(self.notes[i])
            if s <= x <= e and abs(y - p) <= 0.45:
                ex = self.ax.transData.transform((e, p))[0]
                return i, ("edge" if ex - event.x <= self.FromDIP(8) else "body")
        return None, None

    def select(self, i):
        self.sel = {i}
        self.update_note_panel()

    def select_all(self):
        if self.layer == "audio":
            self.set_layer("todo")
        self.sel = set(range(len(self.notes)))
        self.update_note_panel()
        self.refresh_notes()

    def update_note_panel(self):
        self.sel = {i for i in self.sel if i < len(self.notes)}
        if not self.sel:
            text, col = "Ninguna · arrastra en vacío para seleccionar varias, Ctrl+A = todas", MUTED
            self._set_slider(self.noteGain, 0)
            self.noteGain.Enable(False)
        elif len(self.sel) == 1:
            i = next(iter(self.sel))
            s, e, p = self.disp(self.notes[i])
            text, col = f"{tc.note_name(p)}   {s:.2f} s → {e:.2f} s   ({(e - s) * 1000:.0f} ms)", NOTE_SEL
            self._set_slider(self.noteGain, self.notes[i].gain_db)
            self.noteGain.Enable(True)
        else:
            ps = [self.disp(self.notes[i])[2] for i in self.sel]
            ss = [self.disp(self.notes[i]) for i in self.sel]
            text = (f"{len(self.sel)} notas · {tc.note_name(min(ps))}–{tc.note_name(max(ps))} · "
                    f"{min(x[0] for x in ss):.2f}–{max(x[1] for x in ss):.2f} s")
            col = NOTE_SEL
            gains = {round(self.notes[i].gain_db) for i in self.sel}
            self._set_slider(self.noteGain, gains.pop() if len(gains) == 1 else 0)
            self.noteGain.Enable(True)
        if self.noteInfo.GetLabel() != text:
            self.noteInfo.SetLabel(text)
            self.noteInfo.SetForegroundColour(wxcol(col))
            self.noteInfo.Wrap(self.FromDIP(300))

    def on_note_gain(self):
        if not self.sel:
            return
        v = float(self.noteGain.GetValue())
        if all(abs(v - self.notes[i].gain_db) < 1e-6 for i in self.sel):
            return
        self.push_undo()
        for i in self.sel:
            self.notes[i].gain_db = v
        self.refresh_notes()
        self.request_tune()

    def delete_selected(self):
        if not self.sel:
            return
        self.push_undo()
        n = len(self.sel)
        self.notes = [x for i, x in enumerate(self.notes) if i not in self.sel]
        self.sel = set()
        self.update_note_panel()
        self.refresh_notes()
        self.set_status(f"{n} nota(s) borrada(s).")
        self.request_tune()

    def transpose_sel(self, st):
        """Sube/baja las notas seleccionadas (Ctrl+flechas = octava, flechas = semitono)."""
        if not self.sel:
            self.set_status("Primero selecciona notas (arrastra en vacío o Ctrl+A).")
            return
        ps = [self.notes[i].pitch for i in self.sel]
        if min(ps) + st < 0 or max(ps) + st > 127:
            return
        self.push_undo()
        for i in self.sel:
            self.notes[i].pitch += st
            self.notes[i].exact = True
        self.update_note_panel()
        # que la vista siga a las notas si se salen de la pantalla
        y0, y1 = self.ax.get_ylim()
        ps = [self.disp(self.notes[i])[2] for i in self.sel]
        if min(ps) < y0 + 0.5 or max(ps) > y1 - 0.5:
            self.ax.set_ylim(y0 + st, y1 + st)
            self.view = (self.ax.get_xlim(), self.ax.get_ylim())
            self.on_view_changed()
        self.refresh_notes()
        what = {12: "una octava arriba", -12: "una octava abajo", 1: "un semitono arriba",
                -1: "un semitono abajo"}.get(st, f"{st:+d} st")
        self.set_status(f"{len(self.sel)} nota(s) {what}.")
        self.request_tune()

    def nudge_sel(self, dt):
        if not self.sel:
            return
        self.push_undo()
        for i in self.sel:
            self.notes[i].start += dt
            self.notes[i].end += dt
        self._sort_keep_sel()
        self.update_note_panel()
        self.refresh_notes()
        self.request_tune()

    def _sort_keep_sel(self):
        objs = [self.notes[i] for i in self.sel]
        self.notes.sort(key=lambda n: n.start)
        ids = {id(o) for o in objs}
        self.sel = {i for i, n in enumerate(self.notes) if id(n) in ids}

    def _data_xy(self, event):
        if event.xdata is not None and event.inaxes == self.ax:
            return event.xdata, event.ydata
        return self.ax.transData.inverted().transform((event.x, event.y))

    # --------------------------------------- arrastre de seleccion (blit) --
    def _begin_drag(self):
        self.dragging = True
        self._place_drag()
        self.drag_coll.set_visible(True)
        self.refresh_notes(draw=False)
        self.refresh_labels()
        self.draw_now()
        self.blit()

    def _place_drag(self):
        self.drag_coll.set_verts([self._note_verts(self.notes[i]) for i in sorted(self.sel)])

    def _end_drag(self):
        self.dragging = False
        self.drag_coll.set_visible(False)
        self._sort_keep_sel()
        self.update_note_panel()
        self.refresh_notes()

    def _set_marquee(self, x0, y0, x1, y1):
        for r in (self.marquee, self.marquee_edge):
            r.set_bounds(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))
            r.set_visible(True)

    def _start_marquee(self, x, y, additive):
        self.drag = {"kind": "marquee", "x0": x, "y0": y, "px": None, "add": additive,
                     "base": set(self.sel) if additive else set()}
        self._set_marquee(x, y, x, y)
        self.draw_now()
        self.blit()

    # ===================================================== raton/teclado ==
    def on_press(self, event):
        self.canvas.SetFocus()
        if event.inaxes == self.ov and event.button == 1:
            self.drag = {"kind": "ov"}
            self._ov_goto(event)
            return
        if event.inaxes in (self.wave, self.ax) and event.button == 1 and self.selection \
                and self.sound is not None and (event.inaxes == self.wave or self.tool == "range"):
            for i, x in enumerate(self.selection):
                px = self.ax.transData.transform((x, 0))[0]
                if abs(px - event.x) <= self.FromDIP(9):
                    self.drag = {"kind": "handle", "i": i}
                    self.sel_span.set_animated(True)
                    self.wave_span.set_animated(True)
                    for a_ in self.handles + self.bubbles:
                        a_.set_animated(True)
                    self.draw_now()
                    self.blit()
                    return
        if event.inaxes == self.wave and event.button == 1:
            x = event.xdata
            self.drag = {"kind": "range", "x0": x}
            self.sel_span.set_animated(True)
            self.wave_span.set_animated(True)
            for a_ in self.handles + self.bubbles:
                a_.set_animated(True)
            self.selection = (x, x)
            self.refresh_marks()
            self.draw_now()
            self.blit()
            return
        if event.inaxes != self.ax:
            return
        if event.button == 2:
            self.drag = {"kind": "pan", "px": event.x, "py": event.y,
                         "xlim": self.ax.get_xlim(), "ylim": self.ax.get_ylim()}
            return
        x, y = event.xdata, event.ydata
        key = event.key or ""
        ctrl = "control" in key or "ctrl" in key
        shift = "shift" in key

        if self.tool in ("edit", "add") and self.layer != "audio":
            i, part = self.hit_note(event)
            if event.button == 3:
                if i is not None:   # clic derecho en nota: borrar (como FL Studio)
                    if i not in self.sel:
                        self.sel = {i}
                    self.delete_selected()
                else:               # clic derecho en vacio: seleccionar con recuadro
                    self._start_marquee(x, y, shift)
                    self.drag["px"] = (event.x, event.y)
                return
            if event.button != 1:
                return
            if ctrl:
                self._start_marquee(x, y, shift)
                self.drag["px"] = (event.x, event.y)
                return
            if i is not None:
                if shift:
                    self.sel ^= {i}
                    if i not in self.sel:
                        self.update_note_panel()
                        self.refresh_notes()
                        return
                elif i not in self.sel:
                    self.sel = {i}
                self.update_note_panel()
                self.push_undo()
                orig = {j: (self.notes[j].start, self.notes[j].end, self.notes[j].pitch) for j in self.sel}
                self.drag = {"kind": "resize" if part == "edge" else "move", "i": i, "x0": x, "y0": y,
                             "orig": orig, "moved": False}
                self._begin_drag()
                return
            if self.tool == "add" or event.dblclick:
                self.push_undo()
                st = x - self.shift_s()
                n = tc.Note(st, st + (0.3 if event.dblclick else 0.05), int(round(y)) - self.tr(), 100, 0.0, True)
                self.notes.append(n)
                i = len(self.notes) - 1
                self.sel = {i}
                self.update_note_panel()
                self.drag = {"kind": "create", "i": i, "x0": x, "moved": True,
                             "orig": {i: (n.start, n.end, n.pitch)}}
                self._begin_drag()
                return
            # vacio con "Editar": recuadro de seleccion (si no se arrastra = mover cursor)
            self._start_marquee(x, y, shift)
            self.drag["px"] = (event.x, event.y)

        elif self.tool == "pitch":
            if event.button not in (1, 3):
                return
            self.push_undo()
            kind = "draw" if event.button == 1 else "erase"
            self.drag = {"kind": kind, "lx": x, "ly": y, "moved": False}
            self.manual_line.set_animated(True)
            self.draw_now()
            self._paint(x, y, x, y, kind)

        elif self.tool == "range":
            if event.button != 1:
                return
            self.drag = {"kind": "range", "x0": x}
            self.sel_span.set_animated(True)
            self.wave_span.set_animated(True)
            for a_ in self.handles + self.bubbles:
                a_.set_animated(True)
            self.selection = (x, x)
            self.refresh_marks()
            self.draw_now()
            self.blit()

    def on_motion(self, event):
        d = self.drag
        if d is None:
            self._hover_cursor(event)
            return
        if d["kind"] == "ov":
            if event.inaxes == self.ov:
                self._ov_goto(event)
            return
        if d["kind"] == "pan":
            w, h = self.ax.bbox.width, self.ax.bbox.height
            (x0, x1), (y0, y1) = d["xlim"], d["ylim"]
            dx = (event.x - d["px"]) / w * (x1 - x0)
            dy = (event.y - d["py"]) / h * (y1 - y0)
            nx0, nx1, ny0, ny1 = self.clamp_view(x0 - dx, x1 - dx, y0 - dy, y1 - dy)
            self.ax.set_xlim(nx0, nx1)
            self.ax.set_ylim(ny0, ny1)
            self.update_scrollbars()
            self.refresh_wave()
            self.canvas.draw_idle()
            return
        x, y = self._data_xy(event)
        k = d["kind"]
        if k == "move":
            dt = x - d["x0"]
            dp = int(round(y - d["y0"]))
            ps = [o[2] for o in d["orig"].values()]
            dp = max(-min(ps), min(127 - max(ps), dp))
            for j, (s0, e0, p0) in d["orig"].items():
                n = self.notes[j]
                n.start, n.end, n.pitch = s0 + dt, e0 + dt, p0 + dp
                if dp != 0:
                    n.exact = True
            d["moved"] = d["moved"] or abs(dt) > 0.005 or dp != 0
            self._place_drag()
            self.blit()
            self.update_note_panel()
        elif k in ("resize", "create"):
            e_anchor = d["orig"][d["i"]][1] + self.shift_s()
            delta = x - e_anchor
            for j, (s0, e0, p0) in d["orig"].items():
                n = self.notes[j]
                n.end = max(n.start + 0.03, e0 + delta)
            d["moved"] = True
            self._place_drag()
            self.blit()
            self.update_note_panel()
        elif k in ("draw", "erase"):
            self._paint(d["lx"], d["ly"], x, y, k)
            d["lx"], d["ly"] = x, y
            d["moved"] = True
        elif k == "handle":
            a, b = self.selection
            xmax = self.sound.xmax
            if d["i"] == 0:
                a = min(max(0.0, x), b - 0.02)
            else:
                b = max(min(xmax, x), a + 0.02)
            self.selection = (a, b)
            self.refresh_marks()
            self.blit()
            self._sel_info()
        elif k == "range":
            self.selection = tuple(sorted((d["x0"], x)))
            self.refresh_marks()
            self.blit()
            self._sel_info()
        elif k == "marquee":
            self._set_marquee(d["x0"], d["y0"], x, y)
            d["x1"], d["y1"] = x, y
            self.blit()

    def on_release(self, event):
        d = self.drag
        self.drag = None
        if d is None:
            return
        k = d["kind"]
        if k == "ov":
            return
        if k == "handle":
            self.sel_span.set_animated(False)
            self.wave_span.set_animated(False)
            for a_ in self.handles + self.bubbles:
                a_.set_animated(False)
            self._sel_info()
            self.refresh_marks()
            self.refresh_wave()
            self.canvas.draw_idle()
            return
        if k in ("move", "resize", "create"):
            moved = d["moved"]
            self._end_drag()
            if not moved:
                if self.undo_stack:
                    self.undo_stack.pop()  # solo fue un clic de seleccion
                return
            self.request_tune()
        elif k == "marquee":
            self.marquee.set_visible(False)
            self.marquee_edge.set_visible(False)
            px = d.get("px") or (event.x, event.y)
            tiny = abs(event.x - px[0]) < 5 and abs(event.y - px[1]) < 5
            if tiny or "x1" not in d:
                # fue un clic: quitar seleccion y mover el cursor
                if not d["add"]:
                    self.sel = set()
                self.cursor_s = max(0.0, d["x0"])
            else:
                xa, xb = sorted((d["x0"], d["x1"]))
                ya, yb = sorted((d["y0"], d["y1"]))
                hit = set()
                for i, n in enumerate(self.notes):
                    s_, e_, p_ = self.disp(n)
                    if e_ >= xa and s_ <= xb and p_ + 0.42 >= ya and p_ - 0.42 <= yb:
                        hit.add(i)
                self.sel = d["base"] | hit
                self.set_status(f"{len(self.sel)} nota(s) seleccionada(s) · Ctrl+↓/↑ octava · ↓/↑ semitono · Supr borrar")
            self.update_note_panel()
            self.refresh_notes(draw=False)
            self.refresh_marks()
            self.refresh_labels()
            self.canvas.draw_idle()
        elif k in ("draw", "erase"):
            self.manual_line.set_animated(False)
            self.refresh_curves()
            self.canvas.draw_idle()
            self.request_tune()
        elif k == "range":
            self.sel_span.set_animated(False)
            self.wave_span.set_animated(False)
            for a_ in self.handles + self.bubbles:
                a_.set_animated(False)
            a, b = self.selection or (0, 0)
            if b - a < 0.01:
                self.selection = None
            else:
                self.selection = (max(0.0, a), min(b, self.duration()))
            self.cursor_s = max(0.0, a)
            self._sel_info()
            self.refresh_marks()
            self.refresh_wave()
            self.canvas.draw_idle()
        elif k == "pan":
            self.view = (self.ax.get_xlim(), self.ax.get_ylim())
            self.on_view_changed()
            self.canvas.draw_idle()

    def _hover_cursor(self, event):
        cur = wx.CURSOR_ARROW
        if self.selection and event.inaxes in (self.wave, self.ax) and \
                (event.inaxes == self.wave or self.tool == "range"):
            for x in self.selection:
                if abs(self.ax.transData.transform((x, 0))[0] - event.x) <= self.FromDIP(9):
                    if getattr(self, "_cur", None) != wx.CURSOR_SIZEWE:
                        self._cur = wx.CURSOR_SIZEWE
                        self.canvas.SetCursor(wx.Cursor(wx.CURSOR_SIZEWE))
                    return
        if event.inaxes == self.ax:
            if self.tool in ("edit", "add"):
                i, part = self.hit_note(event)
                if i is not None:
                    cur = wx.CURSOR_SIZEWE if part == "edge" else wx.CURSOR_SIZING
                elif self.tool == "add":
                    cur = wx.CURSOR_CROSS
            elif self.tool == "pitch":
                cur = wx.CURSOR_PENCIL
            elif self.tool == "range":
                cur = wx.CURSOR_IBEAM
        if getattr(self, "_cur", None) != cur:
            self._cur = cur
            self.canvas.SetCursor(wx.Cursor(cur))

    def _paint(self, x0, y0, x1, y1, kind):
        G = tc.GRID
        if x1 < x0:
            x0, y0, x1, y1 = x1, y1, x0, y0
        i0, i1 = int(round(x0 / G)), int(round(x1 / G))
        for g in range(max(0, i0), i1 + 1):
            if kind == "draw":
                f = 0.0 if i1 == i0 else (g - i0) / (i1 - i0)
                self.manual[g] = float(y0 + (y1 - y0) * f)
            else:
                self.manual.pop(g, None)
        self.refresh_manual()
        self.blit()

    def on_scroll(self, event):
        """Rueda como en FL Studio: subir/bajar · Shift: lados · Ctrl: zoom tiempo · Alt: zoom vertical."""
        if event.inaxes == self.ov and event.xdata is not None:
            n = max(1.0, min(10.0, abs(event.step)))
            self.zoom((1 / 1.25 if event.step > 0 else 1.25) ** n, 1, xc=event.xdata)
            return
        if event.inaxes != self.ax:
            return
        (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
        up = event.step > 0
        n = max(1.0, min(10.0, abs(event.step)))  # Windows agrupa varios giros en un evento
        key = (event.key or "").replace("control", "ctrl")
        if "ctrl" in key:
            f = (1 / 1.2 if up else 1.2) ** n
            xc = event.xdata
            nx0, nx1 = xc - (xc - x0) * f, xc + (x1 - xc) * f
            if nx1 - nx0 > 0.05:
                self.set_view(nx0, nx1, y0, y1)
        elif "alt" in key:
            f = (1 / 1.2 if up else 1.2) ** n
            yc = event.ydata
            ny0, ny1 = yc - (yc - y0) * f, yc + (y1 - yc) * f
            if 6 <= ny1 - ny0 <= 128:
                self.set_view(x0, x1, ny0, ny1)
        elif "shift" in key:
            dx = (x1 - x0) * 0.12 * n * (-1 if up else 1)
            self.set_view(x0 + dx, x1 + dx, y0, y1)
        else:
            dy = 3 * n * (1 if up else -1)
            self.set_view(x0, x1, y0 + dy, y1 + dy)

    def on_char_hook(self, event):
        """Zoom con Ctrl + / Ctrl - / Ctrl 0 en cualquier distribucion de teclado."""
        if event.ControlDown() and not event.AltDown():
            kc = event.GetKeyCode()
            uc = event.GetUnicodeKey()
            if kc in (ord("X"), ord("C"), ord("V")) and not event.ShiftDown():
                fw = wx.Window.FindFocus()
                if not isinstance(fw, (wx.TextCtrl, wx.SpinCtrl)):
                    self.audio_edit({ord("X"): "cut", ord("C"): "copy", ord("V"): "paste"}[kc])
                    return
            plus = kc in (wx.WXK_NUMPAD_ADD, ord("+"), ord("="), 187) or uc in (ord("+"), ord("="))
            minus = kc in (wx.WXK_NUMPAD_SUBTRACT, ord("-"), ord("_"), 189) or uc in (ord("-"), ord("_"))
            if plus or minus:
                f = (1 / 1.5 if plus else 1.5)
                if event.ShiftDown():
                    self.zoom(1, 1 / 1.4 if plus else 1.4)
                else:
                    self.zoom(f, 1)
                return
            if kc in (ord("0"), wx.WXK_NUMPAD0):
                self.reset_view()
                return
        event.Skip()

    def on_key(self, event):
        k = (event.key or "").replace("control", "ctrl")
        if k in ("delete", "backspace"):
            if self.sel:
                self.delete_selected()
            elif self.selection and self.sound is not None:
                self.audio_edit("delete")
        elif k == " ":
            if self.player.playing():
                self.player.stop()
            else:
                self.play("tuned" if self.final is not None else "orig")
        elif k in ("ctrl+down", "ctrl+up", "ctrl+a"):
            pass  # ya lo manejan los atajos de la ventana (si no, se aplicaria dos veces)
        elif k == "down":
            self.transpose_sel(-1)
        elif k == "up":
            self.transpose_sel(1)
        elif k in ("left", "right", "shift+left", "shift+right"):
            step = 0.01 if "shift" in k else 0.05
            self.nudge_sel(-step if "left" in k else step)
        elif k in ("+", "="):
            self.zoom(1 / 1.5, 1)
        elif k == "-":
            self.zoom(1.5, 1)
        elif k in ("pageup", "pagedown"):
            (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
            dy = (y1 - y0) * 0.8 * (1 if k == "pageup" else -1)
            self.set_view(x0, x1, y0 + dy, y1 + dy)
        elif k == "home":
            (x0, x1), (y0, y1) = self.ax.get_xlim(), self.ax.get_ylim()
            self.set_view(-0.2, x1 - x0 - 0.2, y0, y1)
        elif k in ("1", "2", "3", "4"):
            self.set_tool(TOOLS[int(k) - 1][0])
        elif k == "escape":
            self.sel = set()
            self.update_note_panel()
            self.set_selection(None, draw=False)
            self.refresh_notes()

    # ============================================================== rango ==
    def _sel_info(self):
        if self.selection:
            a, b = self.selection
            text, col = f"Rango: {a:.2f} s → {b:.2f} s  ({b - a:.2f} s)", FG
        else:
            text, col = "Sin rango (usa la herramienta ↔ Rango)", MUTED
        if self.selInfo.GetLabel() != text:
            self.selInfo.SetLabel(text)
            self.selInfo.SetForegroundColour(wxcol(col))

    def set_selection(self, sel, draw=True):
        self.selection = None if sel is None else tuple(sorted(sel))
        self._sel_info()
        self.refresh_marks()
        if draw:
            self.canvas.draw_idle()

    # ===================================================== editar audio ==
    def audio_edit(self, op, quiet_undo=False):
        if self.sound is None:
            wx.MessageBox("Primero abre un audio.", "Sin audio")
            return
        G = tc.GRID
        sh = self.shift_s()
        msg = ""
        keep_view = op not in ("crop", "shift")
        if op == "shift":
            d = self.shiftSpin.GetValue() / 1000.0
            if d == 0:
                return
            self.push_undo()
            self.sound = tc.shift_audio(self.sound, d)
            off = int(round(d / G))
            self.manual = {g + off: v for g, v in self.manual.items() if g + off >= 0}
            msg = f"Audio movido {d * 1000:+.0f} ms."
        elif op == "paste":
            if self.clip is None:
                self.set_status("No hay audio copiado (usa Copiar o Cortar primero).")
                return
            vals, sr = self.clip
            if sr != self.sound.sampling_frequency:
                self.set_status("El audio copiado tiene otra frecuencia de muestreo.")
                return
            at = min(max(0.0, self.cursor_s), self.sound.xmax)
            ln = len(vals) / sr
            self.push_undo()
            self.sound = tc.insert_audio(self.sound, at, vals)
            ga, off = int(round(at / G)), int(round(ln / G))
            self.manual = {(g + off if g >= ga else g): v for g, v in self.manual.items()}
            for n in self.notes:          # las notas despues del cursor se corren
                if n.start + sh >= at:
                    n.start += ln
                    n.end += ln
            self.selection = (at, at + ln)
            self.time_edits.append(("ins", at, ln))
            msg = f"Pegado {ln:.2f} s en {at:.2f} s."
        else:
            if not self.selection:
                self.set_status("Selecciona primero un tramo: arrastra en la franja de audio o usa ↔ Rango.")
                if op not in ("copy",):
                    wx.MessageBox("Selecciona primero un tramo arrastrando en la franja de audio "
                                  "(o con la herramienta ↔ Rango).", "Sin tramo")
                return
            a, b = self.selection
            ga, gb = int(round(a / G)), int(round(b / G))
            if op in ("delete", "cut") and (b - a) >= self.sound.xmax - 0.15:
                self.set_status("No se puede borrar todo el audio (deja al menos un trocito). "
                                "Para cambiar de audio usa Abrir…")
                if op == "cut":
                    self.clip = (tc.get_range(self.sound, a, b), self.sound.sampling_frequency)
                return
            if op == "crop" and b - a < 0.15:
                self.set_status("El tramo es demasiado corto para recortar.")
                return
            if op in ("copy", "cut"):
                self.clip = (tc.get_range(self.sound, a, b), self.sound.sampling_frequency)
                if op == "copy":
                    self.set_status(f"Copiado {b - a:.2f} s. Pon el cursor (clic) y pega con Ctrl+V.")
                    return
            self.push_undo()
            if op == "silence":
                self.sound = tc.silence_range(self.sound, a, b)
                self.manual = {g: v for g, v in self.manual.items() if not ga <= g <= gb}
                msg = "Tramo silenciado."
            elif op in ("delete", "cut"):
                self.sound = tc.delete_range(self.sound, a, b)
                cut = gb - ga
                self.manual = {(g - cut if g > gb else g): v for g, v in self.manual.items() if not ga <= g <= gb}
                self.notes = self._notes_after_delete(a - sh, b - sh)
                self.time_edits.append(("del", a, b))
                self.cursor_s = a
                self.selection = None
                msg = "Tramo cortado (Ctrl+V para pegarlo)." if op == "cut" else "Tramo borrado (lo de después se juntó)."
            elif op == "crop":
                self.sound = tc.crop_range(self.sound, a, b)
                self.manual = {g - ga: v for g, v in self.manual.items() if ga <= g <= gb}
                self.notes = self._notes_crop(a - sh, b - sh, a)
                self.time_edits.append(("crop", a, b))
                self.cursor_s = 0.0
                self.selection = None
                msg = "Audio recortado al tramo."
            elif op in ("fadein", "fadeout"):
                self.sound = tc.fade_range(self.sound, a, b, "in" if op == "fadein" else "out")
                msg = "Fade in aplicado." if op == "fadein" else "Fade out aplicado."
            elif op == "normalize":
                self.sound = tc.normalize_range(self.sound, a, b)
                msg = "Tramo normalizado."
            elif op == "gainsel":
                db = float(self.selGain.GetValue())
                if db == 0:
                    self.undo_stack.pop()
                    self.set_status("Mueve el control de volumen primero.")
                    return
                self.sound = tc.gain_range(self.sound, a, b, db)
                msg = f"Volumen del tramo {db:+.0f} dB."
            elif op in ("gain+", "gain-"):
                self.sound = tc.gain_range(self.sound, a, b, 3.0 if op == "gain+" else -3.0)
                msg = "Volumen del tramo " + ("+3 dB." if op == "gain+" else "−3 dB.")
        self.set_selection(self.selection, draw=False)
        self.sel = set()
        self.update_note_panel()
        if not keep_view:
            self.view = None
        self.result = None
        self.set_status(msg)
        self.redraw()
        self.request_tune()
        self.set_status(msg + "  Afinando…")

    def _notes_after_delete(self, a, b):
        """Quita [a, b] (tiempo MIDI) de las notas y corre las de despues."""
        cut = b - a
        out = []
        for n in self.notes:
            n = copy.deepcopy(n)
            if n.end <= a:
                pass
            elif n.start >= b:
                n.start -= cut
                n.end -= cut
            elif n.start < a:          # empieza antes del tramo
                n.end = a if n.end <= b else n.end - cut
            else:                      # empieza dentro del tramo
                n.start = a
                n.end = n.end - cut
            out.append(n)
        return [n for n in out if n.end - n.start > 0.02]

    def _notes_crop(self, a, b, shift):
        """Deja solo lo que cae en [a, b] (tiempo MIDI) y lo corre `shift` s hacia el inicio."""
        out = []
        for n in self.notes:
            s, e = max(n.start, a), min(n.end, b)
            if e - s > 0.02:
                m = copy.deepcopy(n)
                m.start, m.end = s - shift, e - shift
                out.append(m)
        return out

    # ========================================================= reproducir ==
    def _buffers(self, kind):
        if self.sound is not None:
            sr = int(self.sound.sampling_frequency)
        else:
            sr = 48000
        if kind == "orig":
            return (self.sound.values[0].astype(np.float32) if self.sound is not None else None), sr
        dur = self.duration()
        res_notes = self.result.notes if self.result is not None else tc.monophonic(
            [tc.Note(*self.disp(n), n.velocity) for n in self.notes])
        midi = tc.synth_notes(res_notes, dur, sr)
        if kind == "midi":
            return midi, sr
        if self.final is None:
            return None, sr
        tuned = self.final.values[0].astype(np.float32)
        if kind == "tuned":
            return np.clip(tuned, -1, 1), sr
        n = max(len(tuned), len(midi))
        mix = np.zeros(n, dtype=np.float32)
        mix[:len(tuned)] += tuned * 0.8
        mix[:len(midi)] += midi * 0.6
        return np.clip(mix, -1, 1), sr

    def play(self, kind):
        data, sr = self._buffers(kind)
        if data is None:
            return
        if self.selection:
            self.player.play(data, sr, self.selection[0], self.selection[1])
        else:
            self.player.play(data, sr, self.cursor_s)

    def on_timer(self, event):
        if self.bg is None:
            return
        pos = self.player.position()
        if pos is None:
            if self.play_line.get_visible():
                self.play_line.set_visible(False)
                self.ov_play.set_visible(False)
                self.wave_play.set_visible(False)
                self.blit()
            return
        self.play_line.set_xdata([pos, pos])
        self.play_line.set_visible(True)
        self.ov_play.set_xdata([pos, pos])
        self.ov_play.set_visible(True)
        self.wave_play.set_xdata([pos, pos])
        self.wave_play.set_visible(True)
        x0, x1 = self.ax.get_xlim()
        if self.drag is None and (pos > x1 - (x1 - x0) * 0.02 or pos < x0):
            # la reproduccion salio de la vista: pasar de pagina
            w = x1 - x0
            self.ax.set_xlim(pos - w * 0.05, pos + w * 0.95)
            self.view = (self.ax.get_xlim(), self.ax.get_ylim())
            self.on_view_changed()
            self.canvas.draw_idle()
            return
        self.blit()

    def on_close(self, event):
        self.timer.Stop()
        self.player.stop()
        event.Skip()


def enable_hidpi():
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # por monitor: texto nitido
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


if __name__ == "__main__":
    enable_hidpi()
    app = wx.App(False)
    frame = TunerFrame()
    frame.Show(True)
    app.MainLoop()

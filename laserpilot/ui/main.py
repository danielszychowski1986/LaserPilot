"""Okno główne programu."""
from __future__ import annotations

import json
import os
import threading

import numpy as np
from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (QApplication, QDockWidget, QFileDialog, QInputDialog, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPlainTextEdit, QScrollArea, QToolBar)

from .. import APP_NAME, __version__, drivers, i18n
from ..core import geometry as g
from ..core import nest, ops
from ..core.devices import Settings, adopt_grbl, config_dir
from ..core.job import JobError, JobOptions, z_moves
from ..core.model import TOOL_BASE, Cut, Document, Layer, Shape
from ..core.planner import build_plan
from ..core.vision import design_marks
from ..i18n import tr
from ..formats import IMPORT_FILTER, ImportError_, export_dxf, export_svg, import_file
from ..formats.lightburn import SETTINGS_EXT
from ..formats.others import is_whisperer
from ..ruida import protocol as p
from ..grbl.gcode import MAX_RUN
from ..lihuiyu.egv import to_file
from ..lihuiyu.link import NEED_HOME, NOT_HOMED
from ..ruida.rdfile import save_rd
from . import dialogs as dlg
from . import theme
from .about import AboutDialog
from .canvas import Canvas
from .control import Console, FilesDialog, HeadPos, LaserPanel, MovePanel, ParamsDialog
from .layers import LayersPanel, MaterialPanel, Palette
from .lbimport import LightBurnImport
from .machine import Machine, alarm_text
from .preview import PreviewDialog, hull
from .props import NumberBar, PropsPanel, TextDialog
from .vision import MAX_ERROR, MarkJob, VisionDialog
from .widgets import Combo, Form, Int, Num, ask, button, icon, on_change, warn

PROJECT = tr("Projekt LaserPilot (*.lpr)")


class StopKey(QObject):
    """Ctrl+Pauza zatrzymuje maszynę z każdego okna, także gdy otwarty jest dialog."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win

    def eventFilter(self, o, e):
        if e.type() == QEvent.Type.KeyPress and e.key() in (Qt.Key.Key_Pause, Qt.Key.Key_Cancel) \
                and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if o.isWindowType():
                self.win.stop_job()
            return True
        return False


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings | None = None):
        super().__init__()
        self.settings = settings or Settings()
        self.setWindowIcon(icon("app"))
        self.resize(1440, 900)
        self.setDockOptions(QMainWindow.DockOption.AllowTabbedDocks
                            | QMainWindow.DockOption.AllowNestedDocks
                            | QMainWindow.DockOption.AnimatedDocks)
        self.pnc: dict = {}
        self.vis = MarkJob()
        self._z_job = False
        self._z_start = self._z_lost = None          # wysokość osi Z przed zadaniem i przed zadaniem przerwanym
        self.clip: list[Shape] = []
        self._busy = False
        self._wins = []
        self.info = {}
        self.canvas = Canvas(self.settings)
        self.canvas.grid = float(self.settings.ui.get("grid", 10))
        self.setCentralWidget(self.canvas)
        self.machine = Machine()
        self.acts: dict[str, QAction] = {}
        self._actions()
        self._docks()
        self._signals()
        self.panel.load_devices(self.settings)
        self.panel.set_connected(False)
        self._defaults()
        self.new_doc()
        self._abilities()
        self._stopkey = StopKey(self)
        QApplication.instance().installEventFilter(self._stopkey)
        self.autosave = QTimer(self)
        self.autosave.setInterval(90000)
        self.autosave.timeout.connect(self._autosave)
        self.autosave.start()

    # ------------------------------------------------------------ budowa okna
    def act(self, key, text, fn, short=None, ic=None, check=False, tip=""):
        a = QAction(text, self)
        if ic:
            a.setIcon(icon(ic))
        if short:
            a.setShortcuts([QKeySequence(s) for s in ([short] if isinstance(short, str) else short)])
        a.setCheckable(check)
        a.triggered.connect((lambda on: fn(on)) if check else (lambda *_: fn()))
        t = text.replace("&", "").replace("...", "")
        a.setToolTip(tip or (f"{t} ({a.shortcut().toString()})" if short else t))
        self.acts[key] = a
        return a

    def _actions(self):
        A = self.act
        mb = self.menuBar()
        m = mb.addMenu(tr("&Plik"))
        m.addAction(A("new", tr("Nowy"), self.new_file, "Ctrl+N", "new"))
        m.addAction(A("open", tr("Otwórz..."), self.open_file, "Ctrl+O", "open"))
        self.recent = m.addMenu(tr("Ostatnie projekty"))
        m.addAction(A("import", tr("Importuj..."), self.import_dialog, "Ctrl+I", "import"))
        m.addAction(A("lb_import", tr("Importuj ustawienia z innego programu..."), self.lightburn_import))
        m.addSeparator()
        m.addAction(A("save", tr("Zapisz"), self.save_file, "Ctrl+S", "save"))
        m.addAction(A("save_as", tr("Zapisz jako..."), self.save_as, "Ctrl+Shift+S"))
        m.addAction(A("export", tr("Eksportuj SVG / DXF..."), self.export, "Alt+X", "export"))
        m.addSeparator()
        m.addAction(A("notes", tr("Notatki do projektu..."), self.notes, "Ctrl+Alt+N"))
        m.addAction(A("quit", tr("Zakończ"), self.close, "Ctrl+Q"))

        m = mb.addMenu(tr("&Edycja"))
        m.addAction(A("undo", tr("Cofnij"), lambda: self._undo(True), "Ctrl+Z", "undo"))
        m.addAction(A("redo", tr("Ponów"), lambda: self._undo(False), ["Ctrl+Y", "Ctrl+Shift+Z"], "redo"))
        m.addSeparator()
        m.addAction(A("cut", tr("Wytnij"), self.cut, "Ctrl+X"))
        m.addAction(A("copy", tr("Kopiuj"), self.copy, "Ctrl+C", "copy"))
        m.addAction(A("paste", tr("Wklej"), self.paste, "Ctrl+V", "paste"))
        m.addAction(A("duplicate", tr("Duplikuj"), self.duplicate, "Ctrl+D"))
        m.addAction(A("delete", tr("Usuń"), self.delete, "Delete", "delete"))
        m.addSeparator()
        m.addAction(A("all", tr("Zaznacz wszystko"), lambda: self.canvas.set_selection(
            [s for s in self.canvas.doc.shapes if self._visible(s)]), "Ctrl+A"))
        m.addAction(A("invert", tr("Odwróć zaznaczenie"), lambda: self.canvas.set_selection(
            [s for s in self.canvas.doc.shapes if s not in self.canvas.sel]), "Ctrl+Shift+I"))
        m.addAction(A("sel_open", tr("Zaznacz otwarte kształty"), self.select_open))
        m.addSeparator()
        m.addAction(A("to_path", tr("Zamień na ścieżkę"), self.to_path, "Ctrl+Shift+C"))
        m.addAction(A("to_bitmap", tr("Zamień na bitmapę..."), self.to_bitmap, "Ctrl+Shift+B"))
        m.addAction(A("break", tr("Rozdziel ścieżki"), self.break_apart, "Alt+B"))
        m.addAction(A("join", tr("Połącz stykające się końce"), self.join, "Alt+J"))
        m.addAction(A("close_path", tr("Domknij ścieżki..."), self.close_path))
        m.addAction(A("dups", tr("Usuń duplikaty"), self.remove_duplicates, "Alt+D"))
        m.addSeparator()
        m.addAction(A("prefs", tr("Ustawienia programu..."), self.prefs))

        m = mb.addMenu(tr("&Narzędzia"))
        grp = QActionGroup(self)
        self.tools = {}
        for k, t, s in (("select", tr("Zaznaczanie"), "Esc"), ("node", tr("Edycja węzłów"), "Ctrl+`"),
                        ("tabs", tr("Mostki i początek cięcia"), "Ctrl+M"),
                        ("line", tr("Linie"), "Ctrl+L"), ("rect", tr("Prostokąt"), "Ctrl+R"),
                        ("ellipse", tr("Elipsa"), "Ctrl+E"), ("polygon", tr("Wielokąt / gwiazda"), "Ctrl+P"),
                        ("text", tr("Tekst"), "Ctrl+T"), ("measure", tr("Miarka"), "Alt+M"),
                        ("laser", tr("Podjedź laserem do punktu"), "Alt+L")):
            a = A("t_" + k, t, lambda k=k: self.canvas.set_tool(k), None if s == "Esc" else s, k)
            a.setCheckable(True)
            grp.addAction(a)
            self.tools[k] = a
            m.addAction(a)
        self.tools["select"].setChecked(True)
        m.addSeparator()
        m.addAction(A("offset", tr("Offset..."), self.offset, "Alt+O", "offset"))
        m.addAction(A("fillet", tr("Zaokrąglij narożniki..."), self.fillet))
        for k, t, s in (("union", tr("Suma kształtów"), "Alt++"), ("subtract", tr("Różnica kształtów"), "Alt+-"),
                        ("intersect", tr("Część wspólna"), "Alt+*"), ("xor", tr("Suma bez części wspólnej"), None)):
            m.addAction(A(k, t, lambda k=k: self.boolean(k), s, k if k != "xor" else None))
        m.addAction(A("weld", tr("Zespawaj wszystko"), lambda: self.boolean("union"), "Ctrl+W"))
        m.addSeparator()
        m.addAction(A("adjust", tr("Dopasuj obraz..."), self.adjust_image, "Alt+I"))
        m.addAction(A("trace", tr("Trasuj obraz..."), self.trace_dialog, "Alt+T"))
        m.addAction(A("mask", tr("Przytnij obraz kształtem"), self.mask))
        m.addSeparator()
        m.addAction(A("qr", tr("Kod QR..."), self.qr))
        m.addAction(A("vars", tr("Pola zmienne i numeracja..."), self.variables))
        m.addAction(A("mat_test", tr("Test materiału..."), lambda: self.generated(dlg.material_test(self))))
        m.addAction(A("int_test", tr("Test odstępu linii..."), lambda: self.generated(dlg.interval_test(self))))

        m = mb.addMenu(tr("&Rozmieść"))
        m.addAction(A("group", tr("Grupuj"), self.group, "Ctrl+G", "group"))
        m.addAction(A("ungroup", tr("Rozgrupuj"), self.ungroup, "Ctrl+U", "ungroup"))
        m.addAction(A("lock", tr("Zablokuj / odblokuj"), self.lock, None, "lock"))
        m.addSeparator()
        for k, t, s in (("left", tr("Wyrównaj do lewej"), "Alt+Left"), ("right", tr("Wyrównaj do prawej"), "Alt+Right"),
                        ("top", tr("Wyrównaj do góry"), "Alt+Up"), ("bottom", tr("Wyrównaj do dołu"), "Alt+Down"),
                        ("hcenter", tr("Wyrównaj środki w poziomie"), None),
                        ("vcenter", tr("Wyrównaj środki w pionie"), None)):
            m.addAction(A("al_" + k, t, lambda k=k: self.align(k), None, k))
        m.addAction(A("disth", tr("Rozłóż równo w poziomie"), lambda: self.distribute(False), None, "disth"))
        m.addAction(A("distv", tr("Rozłóż równo w pionie"), lambda: self.distribute(True), None, "distv"))
        m.addSeparator()
        m.addAction(A("fliph", tr("Odbij w poziomie"), lambda: self.flip(True), "Ctrl+Shift+H", "fliph"))
        m.addAction(A("flipv", tr("Odbij w pionie"), lambda: self.flip(False), "Ctrl+Shift+V", "flipv"))
        m.addAction(A("rotl", tr("Obróć o 90° w lewo"), lambda: self.rotate(-90), ",", "rotl"))
        m.addAction(A("rotr", tr("Obróć o 90° w prawo"), lambda: self.rotate(90), ".", "rotr"))
        m.addSeparator()
        m.addAction(A("center", tr("Na środek stołu"), self.center, "P", "center"))
        m.addAction(A("to_laser", tr("Przesuń do pozycji lasera"), self.to_laser))
        m.addAction(A("pack", tr("Ułóż ciasno na stole..."), self.pack))
        m.addSeparator()
        m.addAction(A("array", tr("Szyk prostokątny..."), self.grid_array, "Ctrl+Alt+A", "array"))
        m.addAction(A("circ", tr("Szyk kołowy..."), self.circular_array, None, "circ"))
        m.addAction(A("along", tr("Kopie wzdłuż ścieżki..."), self.copy_along))
        m.addSeparator()
        m.addAction(A("front", tr("Na wierzch / wykonaj na końcu"), lambda: self.order(True), "Ctrl+PgUp"))
        m.addAction(A("back", tr("Na spód / wykonaj najpierw"), lambda: self.order(False), "Ctrl+PgDown"))

        m = mb.addMenu(tr("&Laser"))
        m.addAction(A("connect", tr("Połącz / rozłącz"), self.toggle_connection, "Ctrl+K"))
        m.addAction(A("preview", tr("Podgląd..."), self.preview, "Alt+P", "preview"))
        m.addAction(A("start", tr("Start"), self.start_job, "Alt+S", "start"))
        m.addAction(A("pause", tr("Pauza / wznów"), self.pause_job, "Alt+Pause", "pause"))
        m.addAction(A("stop", "STOP", self.stop_job, None, "stop", tip=tr("STOP (Ctrl+Pauza)")))
        m.addAction(A("frame", tr("Ramka"), lambda: self.frame_job(False), "Alt+F", "frame"))
        m.addAction(A("send", tr("Wyślij plik do sterownika..."), self.send_file, None, "send"))
        m.addAction(A("save_rd", tr("Zapisz plik RD..."), self.save_rd, "Alt+Shift+L"))
        m.addSeparator()
        m.addAction(A("vision", tr("Znaczniki druku (kamera na głowicy)..."), self.vision, "Alt+K", "marks"))
        m.addAction(A("pnc", tr("Drukuj i tnij bez kamery..."), self.print_cut))
        m.addAction(A("camera", tr("Kamera nad stołem..."), self.camera, None, "camera"))
        m.addAction(A("optimize", tr("Optymalizacja cięcia..."), self.optimize_dialog))
        m.addSeparator()
        m.addAction(A("devices", tr("Urządzenia..."), self.device_dialog, None, "settings"))
        m.addAction(A("drivers", tr("Zainstaluj sterownik lasera..."), lambda: self.device_dialog(True)))
        m.addAction(A("files", tr("Pliki w sterowniku..."), self.controller_files))
        m.addAction(A("params", tr("Parametry sterownika..."), self.params))

        m = mb.addMenu(tr("&Widok"))
        m.addAction(A("fit", tr("Pokaż cały stół"), self.canvas.fit, "Ctrl+0", "fit"))
        m.addAction(A("fitsel", tr("Pokaż zaznaczenie"), self.canvas.fit_selection, "Ctrl+Shift+A", "fitsel"))
        m.addAction(A("filled", tr("Pełne wypełnienia"), self._filled, "Alt+Shift+W", check=True))
        m.addAction(A("snap_grid", tr("Przyciągaj do siatki"),
                      lambda on: setattr(self.canvas, "snap_grid", on), check=True))
        m.addAction(A("snap_obj", tr("Przyciągaj do obiektów"),
                      lambda on: setattr(self.canvas, "snap_obj", on), check=True))
        self.acts["snap_grid"].setChecked(True)
        self.acts["snap_obj"].setChecked(True)
        self.win_menu = m.addMenu(tr("Panele"))
        m = mb.addMenu(tr("Pomo&c"))
        m.addAction(A("keys", tr("Skróty klawiszowe"), self.show_keys, "F1"))
        m.addAction(A("licence", tr("Licencja (freeware)..."), lambda: self.about(1)))
        m.addAction(A("about", tr("O programie..."), self.about))

        def bar(title, name, keys, area=Qt.ToolBarArea.TopToolBarArea):
            b = QToolBar(title)
            b.setObjectName(name)
            for k in keys:
                b.addSeparator() if k is None else b.addAction(self.acts[k])
            self.addToolBar(area, b)
            return b
        bar(tr("Plik"), "tb_plik", ["new", "open", "save", "import", None, "undo", "redo", None, "copy",
                                "paste", "delete", None, "fit", "fitsel", None, "preview", "vision", "camera", "devices"])
        bar(tr("Rozmieszczanie"), "tb_uklad", [
            "group", "ungroup", None, "fliph", "flipv", "rotl", "rotr", None, "al_left", "al_hcenter",
            "al_right", "al_top", "al_vcenter", "al_bottom", "disth", "distv", "center"])
        self.addToolBarBreak()
        self.numbers = NumberBar(self)
        self.addToolBar(self.numbers)
        self.optbar = QToolBar(tr("Opcje narzędzia"))
        self.optbar.setObjectName("tb_opcje")
        self.addToolBar(self.optbar)
        bar(tr("Narzędzia"), "tb_narz", ["t_select", "t_node", "t_tabs", "t_line", "t_rect", "t_ellipse", "t_polygon",
                                    "t_text", "t_measure", "t_laser", None, "offset", "union", "subtract",
                                    "intersect", None, "array", "circ"], Qt.ToolBarArea.LeftToolBarArea)

    def _docks(self):
        self.layers = LayersPanel(self)
        self.panel = LaserPanel(self)
        self.move_panel = MovePanel(self)
        self.console = Console(self)
        self.props = PropsPanel(self)
        self.materials = MaterialPanel(self)
        R = Qt.DockWidgetArea.RightDockWidgetArea
        self.docks = {}

        def dock(key, title, w, scroll=True):
            d = QDockWidget(title, self)
            d.setObjectName("dok_" + key)
            if scroll:
                s = QScrollArea()
                s.setWidgetResizable(True)
                s.setFrameShape(QScrollArea.Shape.NoFrame)
                s.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
                s.setWidget(w)
                w = s
            d.setWidget(w)
            self.addDockWidget(R, d)
            self.docks[key] = d
            self.win_menu.addAction(d.toggleViewAction())
            return d
        dock("warstwy", tr("Cięcia / Warstwy"), self.layers)
        dock("laser", tr("Laser"), self.panel)
        dock("ruch", tr("Ruch"), self.move_panel)
        dock("wlasc", tr("Właściwości"), self.props)
        dock("konsola", tr("Konsola"), self.console, False)
        dock("mat", tr("Biblioteka materiałów"), self.materials)
        self.palette_bar = Palette()
        tb = QToolBar(tr("Kolory"))
        tb.setObjectName("tb_kolory")
        tb.addWidget(self.palette_bar)
        self.addToolBar(Qt.ToolBarArea.BottomToolBarArea, tb)
        self.coord = QLabel("")
        self.coord.setMinimumWidth(170)
        self.hint = QLabel("")
        self.head = HeadPos()
        self.statusBar().addWidget(self.head)
        self.statusBar().addWidget(self.hint, 1)
        self.statusBar().addPermanentWidget(self.coord)
        self._arranged = False
        if geom := self.settings.ui.get("geom"):
            self.restoreGeometry(QByteArray.fromBase64(geom.encode()))

    def showEvent(self, e):
        super().showEvent(e)
        if not self._arranged:
            self._arranged = True
            QTimer.singleShot(0, self._arrange)

    def _arrange(self):
        """Układ paneli. Qt 6.12 gubi paski zakładek, gdy panele łączy się przed pokazaniem okna."""
        st = self.settings.ui.get("state")
        if not (st and self.restoreState(QByteArray.fromBase64(st.encode()))):
            d = self.docks
            for a, b in (("warstwy", "ruch"), ("ruch", "wlasc"), ("wlasc", "konsola"), ("laser", "mat")):
                self.tabifyDockWidget(d[a], d[b])
            d["warstwy"].raise_()
            d["laser"].raise_()
            self.resizeDocks([d["warstwy"], d["laser"]], [420, 430], Qt.Orientation.Vertical)
            self.resizeDocks([d["warstwy"]], [400], Qt.Orientation.Horizontal)
        QTimer.singleShot(0, self.canvas.fit)

    def _signals(self):
        c, m = self.canvas, self.machine
        c.changed.connect(self._doc_changed)
        c.selection_changed.connect(self._sel_changed)
        c.cursor_moved.connect(lambda x, y: self.coord.setText(f"X {x:.2f}   Y {y:.2f} mm"))
        c.tool_changed.connect(self._tool)
        c.hint.connect(self.hint.setText)
        c.text_edit.connect(self.edit_text)
        c.files_dropped.connect(self.drop_files)
        c.laser_goto.connect(lambda x, y: self.move_panel.goto(*self.settings.device.to_machine(x, y)))
        self.palette_bar.picked.connect(self.pick_layer)
        m.connected.connect(self._connected)
        m.disconnected.connect(self._disconnected)
        m.status.connect(self._status)
        m.log.connect(self.console.add)
        m.error.connect(self._error)
        m.progress.connect(self._progress)
        m.done.connect(self._done)
        m.result.connect(self._result)

    # ------------------------------------------------------------ zdarzenia
    def say(self, t):
        self.hint.setText(t)
        self.console.add(t)

    def _visible(self, s):
        return not s.locked and all(self.canvas.doc.layer(q.layer).show for q, _ in s.leaves())

    def _doc_changed(self):
        self.layers.refresh()
        self._title()
        d = self.canvas.doc
        self.acts["undo"].setEnabled(bool(d._undo))
        self.acts["redo"].setEnabled(bool(d._redo))

    def _sel_changed(self):
        c = self.canvas
        self.numbers.refresh()
        self.props.refresh()
        if c.sel:
            la = next(c.sel[0].leaves(), (None,))[0]
            if la:
                self.palette_bar.set(la.layer)
                self.layers.select_layer(la.layer)
        else:
            self.palette_bar.set(c.cur_layer)
        n = len(c.sel)
        for k in ("cut", "copy", "duplicate", "delete", "to_path", "to_bitmap", "break", "join",
                  "close_path", "offset", "fillet", "lock", "fliph", "flipv", "rotl", "rotr", "center",
                  "to_laser", "array", "circ", "front", "back", "group", "ungroup"):
            self.acts[k].setEnabled(n > 0)
        for k in ("union", "subtract", "intersect", "xor", "weld", "along", "mask", "al_left", "al_right",
                  "al_top", "al_bottom", "al_hcenter", "al_vcenter"):
            self.acts[k].setEnabled(n > 1)
        for k in ("disth", "distv"):
            self.acts[k].setEnabled(n > 2)
        img = n == 1 and c.sel[0].kind == "image"
        self.acts["trace"].setEnabled(img)
        self.acts["adjust"].setEnabled(img)

    def _tool(self, t):
        if t in self.tools:
            self.tools[t].setChecked(True)
        b, o = self.optbar, self.canvas.draw_opts
        b.clear()
        if t == "rect":
            w = Num(o["radius"], -1000, 1000, 2, 1, " mm")
            on_change(w, lambda: o.update(radius=w.value()))
            b.addWidget(QLabel(tr(" Promień narożników ")))
            b.addWidget(w)
        elif t == "polygon":
            w, s = Int(o["sides"], 3, 200), Num(o["star"], 0, 0.99, 2, 0.05)
            on_change(w, lambda: o.update(sides=w.value()))
            on_change(s, lambda: o.update(star=s.value()))
            b.addWidget(QLabel(tr(" Boki ")))
            b.addWidget(w)
            b.addWidget(QLabel(tr(" Gwiazda (0 = brak) ")))
            b.addWidget(s)
        elif t == "tabs":
            n = Int(self._tabs_n, 1, 100)
            on_change(n, lambda: setattr(self, "_tabs_n", n.value()))
            b.addWidget(QLabel(tr(" Mostków na kontur ")))
            b.addWidget(n)
            b.addWidget(button(tr("Rozłóż równo"), fn=self.spread_tabs))
            b.addWidget(button(tr("Usuń mostki"), fn=lambda: self.canvas.clear_marks("tabs")))
            b.addWidget(button(tr("Początek wybierze program"), fn=lambda: self.canvas.clear_marks("start")))

    _tabs_n = 4

    def spread_tabs(self):
        c = self.canvas
        if not c.sel:
            self.say(tr("Najpierw zaznacz kształty, które mają dostać mostki."))
        elif not c.spread_tabs(self._tabs_n):
            self.say(tr("Zaznaczenie nie ma zamkniętych konturów."))

    def pick_layer(self, i):
        c = self.canvas
        self.palette_bar.set(i)
        if c.sel:
            c.doc.checkpoint()
            for s in c.sel:
                s.set_layer(i)
            c.doc.layer(i)
            c.doc_changed()
            c.selection_changed.emit()
        c.cur_layer = i

    # ------------------------------------------------------------ plik
    def _title(self):
        d = self.canvas.doc
        n = os.path.basename(d.path) or tr("Bez nazwy")
        self.setWindowTitle(f"{n}{' *' if d.dirty else ''} - {APP_NAME} - {self.settings.device.name}")

    def set_doc(self, d: Document):
        self.vis = MarkJob()                       # odczyt znaczników dotyczył poprzedniego projektu
        self.canvas.marks = []
        self.canvas.set_doc(d)
        self.panel.load_doc(d)
        for w in self._wins:
            if isinstance(w, VisionDialog):
                w.refresh()
        self._title()

    def new_doc(self):
        self.set_doc(Document())

    def _defaults(self):
        """Ustawienia warstw i optymalizacji, z którymi powstają nowe projekty."""
        ui, Document.defaults = self.settings.ui, {}
        for k, v in ui.get("layers", {}).items():
            try:
                Document.defaults[int(k)] = Layer.from_dict(v)
            except (ValueError, KeyError, TypeError):
                continue
        Document.default_opt = dict(ui.get("optimize", {}))

    def set_default_layer(self, la: Layer):
        """Zapamiętuje ustawienia warstwy dla nowych projektów; fabryczne kasują wpis."""
        d = self.settings.ui.setdefault("layers", {})
        if la.cuts == [Cut()] and not la.name:
            d.pop(str(la.index), None)
        else:
            d[str(la.index)] = la.to_dict()
        self.settings.save()
        self._defaults()

    def lightburn_import(self, files=()):
        LightBurnImport(self, files).exec()

    def settings_imported(self, devices: bool):
        """Po imporcie: nowe domyślne ustawienia działają od razu, także w pustym projekcie."""
        self._defaults()
        self.canvas.grid = float(self.settings.ui.get("grid", 10))
        d = self.canvas.doc
        if not d.shapes and not d.dirty:
            self.new_doc()
        if devices:
            self.panel.load_devices(self.settings)
            self._device_changed()
        else:
            self.move_panel.load()
        self.canvas.update()

    def _lost(self, layers):
        """Mówi, których ustawień z projektu LightBurna nie przeniesiono."""
        t = [f"• {la.title}: {'; '.join(la.lost)}" for la in layers if getattr(la, "lost", None)]
        if t:
            warn(self, tr("Projekt wczytano, ale tych ustawień LightBurna program nie przeniósł:\n{a}",
                          a="\n".join(t)))

    def _ok_to_drop(self) -> bool:
        d = self.canvas.doc
        if not d.dirty or not d.shapes:
            return True
        m = QMessageBox(QMessageBox.Icon.Question, APP_NAME, tr("Zapisać zmiany w projekcie?"), parent=self)
        s = m.addButton(tr("Zapisz"), QMessageBox.ButtonRole.AcceptRole)
        n = m.addButton(tr("Nie zapisuj"), QMessageBox.ButtonRole.DestructiveRole)
        c = m.addButton(tr("Anuluj"), QMessageBox.ButtonRole.RejectRole)
        m.setEscapeButton(c)
        m.exec()
        if m.clickedButton() is s:
            return self.save_file()
        return m.clickedButton() is n

    def new_file(self):
        if self._ok_to_drop():
            self.new_doc()

    def open_file(self):
        if self._ok_to_drop():
            fn, _ = QFileDialog.getOpenFileName(self, tr("Otwórz projekt"), self.settings.ui.get("dir", ""),
                                                tr("Projekty (*.lpr *.lbrn *.lbrn2);;") + PROJECT)
            if fn:
                self.open_path(fn)

    def open_path(self, fn):
        try:
            if fn.lower().endswith((".lbrn", ".lbrn2")):
                shapes, layers = import_file(fn, self.settings.device)
                d = Document()
                d.shapes = shapes
                for i, la in layers.items():
                    d.layers[i] = la
                    d.layer_order.append(i)
            else:
                d = Document.load(fn)
        except (OSError, ValueError, KeyError, TypeError, ImportError_) as e:
            warn(self, tr("Nie udało się otworzyć pliku:\n{e}", e=e))
            return
        self._remember(fn)
        self.set_doc(d)
        self._lost(d.layers.values())

    def _remember(self, fn):
        ui = self.settings.ui
        ui["dir"] = os.path.dirname(fn)
        ui["recent"] = ([fn] + [r for r in ui.get("recent", []) if r != fn])[:10]
        self._recent()

    def _recent(self):
        self.recent.clear()
        for fn in self.settings.ui.get("recent", []):
            self.recent.addAction(fn, lambda fn=fn: self._ok_to_drop() and self.open_path(fn))

    def save_file(self) -> bool:
        d = self.canvas.doc
        return self._save(d.path) if d.path else self.save_as()

    def save_as(self) -> bool:
        fn, _ = QFileDialog.getSaveFileName(self, tr("Zapisz projekt"), self.canvas.doc.path or
                                            os.path.join(self.settings.ui.get("dir", ""), "projekt.lpr"),
                                            PROJECT)
        return self._save(fn) if fn else False

    def _save(self, fn) -> bool:
        try:
            self.canvas.doc.save(fn)
        except OSError as e:
            warn(self, tr("Nie udało się zapisać: {e}", e=e))
            return False
        self._remember(fn)
        self._title()
        self.say(tr("Zapisano {fn}", fn=fn))
        return True

    def import_dialog(self):
        fns, _ = QFileDialog.getOpenFileNames(self, tr("Importuj"), self.settings.ui.get("dir", ""), IMPORT_FILTER)
        self.import_paths(fns)

    def drop_files(self, fns):
        if len(fns) == 1 and fns[0].lower().endswith(".lpr"):
            if self._ok_to_drop():
                self.open_path(fns[0])
            return
        self.import_paths(fns)

    def import_paths(self, fns):
        if sets := [f for f in fns if f.lower().endswith(SETTINGS_EXT) or f.lower().endswith(".txt") and is_whisperer(f)]:
            self.lightburn_import(sets)
            fns = [f for f in fns if f not in sets]
        doc, dev = self.canvas.doc, self.settings.device
        new = []
        for fn in fns:
            try:
                shapes, layers = import_file(fn, dev)
            except ImportError_ as e:
                warn(self, str(e))
                continue
            if not shapes:
                warn(self, tr("Plik {a} nie zawiera żadnych kształtów.", a=os.path.basename(fn)))
                continue
            self.settings.ui["dir"] = os.path.dirname(fn)
            b = ops.union_bbox(shapes)
            if b and (b[0] < 0 or b[1] < 0 or b[2] > dev.width or b[3] > dev.height):
                m = g.translate((dev.width - b[0] - b[2]) / 2, (dev.height - b[1] - b[3]) / 2)
                for s in shapes:
                    s.transform(m)
            if len(shapes) > 1 and not layers:
                shapes = [Shape.group(shapes)]
            new.append((shapes, layers))
        if not new:
            return
        doc.checkpoint()
        used = set(doc.used_layers())
        allnew = []
        for shapes, layers in new:
            for i, la in layers.items():
                if i not in used:
                    if i not in doc.layers:
                        doc.layer_order.append(i)
                    doc.layers[i] = la
            for s in shapes:
                for q, _ in s.leaves():
                    fresh = q.layer not in doc.layers
                    lay = doc.layer(q.layer)
                    if q.kind == "image" and fresh:
                        lay.cuts[0].mode = "image"
            allnew += shapes
        doc.shapes += allnew
        self.canvas.doc_changed()
        self.canvas.set_tool("select")
        self.canvas.set_selection(allnew)
        self._images_layer(allnew)
        self._lost([la for _, layers in new for la in layers.values()])

    def _images_layer(self, shapes):
        """Obraz na warstwie w trybie Linia nie zostałby wygrawerowany - przenieś go na wolną."""
        doc = self.canvas.doc
        for s in shapes:
            for q, _ in s.leaves():
                if q.kind == "image" and all(c.mode == "line" for c in doc.layer(q.layer).cuts):
                    free = next(i for i in range(TOOL_BASE) if i not in doc.used_layers())
                    q.layer = free
                    doc.layer(free).cuts[0].mode = "image"
        self.canvas.doc_changed()

    def export(self):
        fn, _ = QFileDialog.getSaveFileName(self, tr("Eksportuj"), "", "SVG (*.svg);;DXF (*.dxf)")
        if not fn:
            return
        try:
            (export_dxf if fn.lower().endswith(".dxf") else export_svg)(
                self.canvas.doc, fn, self.canvas.sel or None)
            self.say(tr("Wyeksportowano {fn}", fn=fn))
        except (OSError, ImportError_) as e:
            warn(self, tr("Eksport nie powiódł się: {e}", e=e))

    def notes(self):
        f = Form(self, tr("Notatki do projektu"))
        t = QPlainTextEdit(self.canvas.doc.notes)
        t.setMinimumSize(420, 220)
        f.add("n", "", t)
        if f.ask():
            self.canvas.doc.notes = f.val("n")
            self.canvas.doc.dirty = True

    def _autosave(self):
        d = self.canvas.doc
        if d.dirty and d.shapes and not self._busy:
            try:
                tmp = config_dir() / "autozapis.tmp"
                tmp.write_text(json.dumps({"path": d.path, "doc": d.to_dict()}, ensure_ascii=False),
                               encoding="utf-8")
                os.replace(tmp, config_dir() / "autozapis.json")
            except OSError as e:
                self.console.add(tr("Autozapis nie powiódł się: {e}", e=e))

    def offer_recovery(self):
        f = config_dir() / "autozapis.json"
        if not f.exists():
            return
        if ask(self, tr("Odzyskiwanie"), tr("Program nie został poprzednio poprawnie zamknięty. Odzyskać "
                                     "niezapisany projekt?"), tr("Odzyskaj"), tr("Pomiń")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                doc = Document.from_dict(d["doc"])
                doc.path, doc.dirty = d["path"], True
                self.set_doc(doc)
            except (OSError, ValueError, KeyError, TypeError) as e:
                warn(self, tr("Nie udało się odzyskać projektu: {e}", e=e))
        f.unlink(missing_ok=True)

    def closeEvent(self, e):
        if self.machine.busy and self.machine.is_connected and not ask(
                self, APP_NAME, tr("Trwa wysyłanie do sterownika. Przerwać i zamknąć program?"), tr("Zamknij"),
                danger=True):
            e.ignore()
            return
        if not self._ok_to_drop():
            e.ignore()
            return
        ui = self.settings.ui
        ui["geom"] = self.saveGeometry().toBase64().data().decode()
        ui["state"] = self.saveState().toBase64().data().decode()
        self.settings.save()
        (config_dir() / "autozapis.json").unlink(missing_ok=True)
        QApplication.instance().removeEventFilter(self._stopkey)
        self.autosave.stop()
        self.machine.shutdown()
        super().closeEvent(e)

    # ------------------------------------------------------------ edycja
    def _undo(self, back):
        c = self.canvas
        idx = [c.doc.shapes.index(s) for s in c.sel if s in c.doc.shapes]
        if c.doc.undo() if back else c.doc.redo():
            c.doc_changed()
            c.reselect_by_index(idx)

    def add_shapes(self, shapes, select=True):
        d = self.canvas.doc
        d.checkpoint()
        for s in shapes:
            for q, _ in s.leaves():
                d.layer(q.layer)
        d.shapes += shapes
        self.canvas.doc_changed()
        if select:
            self.canvas.set_selection(shapes)

    def _replace(self, old, new):
        """Podmienia kształty z zachowaniem kolejności."""
        d = self.canvas.doc
        d.checkpoint()
        at = min((d.shapes.index(s) for s in old), default=len(d.shapes))
        d.shapes = [s for s in d.shapes if s not in old]
        d.shapes[at:at] = new
        self.canvas.doc_changed()
        self.canvas.set_selection(new)

    def copy(self):
        self.clip = [s.clone() for s in self.canvas.sel]
        self._pasted = 0

    def cut(self):
        self.copy()
        self.delete()

    def paste(self):
        md = QApplication.clipboard().mimeData()
        if not self.clip and md.hasImage():
            import io

            from PIL import Image
            from PySide6.QtCore import QBuffer
            buf = QBuffer()
            buf.open(QBuffer.OpenModeFlag.WriteOnly)
            QApplication.clipboard().image().save(buf, "PNG")
            im = Image.open(io.BytesIO(bytes(buf.data())))
            d = self.settings.device
            w, h = im.width * 25.4 / 96, im.height * 25.4 / 96
            k = min(1.0, d.width * .9 / w, d.height * .9 / h)
            s = Shape.image(bytes(buf.data()), w * k, h * k, d.width / 2, d.height / 2, self.canvas.cur_layer)
            self.add_shapes([s])
            self._images_layer([s])
            return
        if self.clip:
            self._pasted = getattr(self, "_pasted", 0) + 1
            new = [s.clone() for s in self.clip]
            for s in new:
                s.transform(g.translate(5 * self._pasted, 5 * self._pasted))
            self.add_shapes(new)

    def duplicate(self):
        self.add_shapes([s.clone() for s in self.canvas.sel])

    def delete(self):
        c = self.canvas
        if c.sel:
            c.doc.checkpoint()
            c.doc.shapes = [s for s in c.doc.shapes if s not in c.sel]
            c.set_selection([])
            c.doc_changed()

    def select_open(self):
        o = ops.open_shapes(self.canvas.doc.shapes)
        self.canvas.set_selection(o)
        self.say(tr("Otwartych kształtów: {a}", a=len(o)))

    def to_path(self):
        self._replace(list(self.canvas.sel), [q for s in self.canvas.sel for q in (
            [Shape.group(ops.to_paths(s))] if s.kind == "group" else ops.to_paths(s))])

    def break_apart(self):
        self._replace(list(self.canvas.sel), [q for s in self.canvas.sel for q in ops.break_apart(s)])

    def join(self):
        n = len(self.canvas.sel)
        new = ops.join(self.canvas.sel)
        self._replace(list(self.canvas.sel), new)
        self.say(tr("Połączono: {n} → {a}, otwartych: {b}", n=n, a=len(new), b=len(ops.open_shapes(new))))

    def close_path(self):
        v, ok = QInputDialog.getDouble(self, tr("Domknij ścieżki"), tr("Domknij, gdy końce są bliżej niż [mm]:"),
                                       1, 0.001, 10000, 3)
        if ok:
            self._replace(list(self.canvas.sel), [ops.close_paths(s, v) for s in self.canvas.sel])

    def remove_duplicates(self):
        c = self.canvas
        dup = ops.duplicates(c.sel or c.doc.shapes)
        if dup:
            c.doc.checkpoint()
            c.doc.shapes = [s for s in c.doc.shapes if s not in dup]
            c.set_selection([])
            c.doc_changed()
        self.say(tr("Usunięto duplikatów: {a}", a=len(dup)))

    def to_bitmap(self):
        f = Form(self, tr("Zamień na bitmapę"))
        f.add("dpi", tr("Rozdzielczość"), Num(254, 20, 1200, 0, 50, " DPI"))
        f.add("fill", tr("Rysuj"), Combo({True: tr("wypełnione"), False: tr("same kontury")}))
        f.add("keep", tr("Oryginał"), Combo({False: tr("usuń"), True: tr("zachowaj")}))
        if not f.ask():
            return
        try:
            s = ops.to_bitmap(self.canvas.sel, f.val("dpi"), f.val("fill"), self.canvas.cur_layer)
        except ValueError as e:
            warn(self, str(e))
            return
        self.add_shapes([s]) if f.val("keep") else self._replace(list(self.canvas.sel), [s])
        self._images_layer([s])

    def _geo(self, fn, *a, **k):
        """Operacje geometryczne: błąd biblioteki zgłoś zamiast wywracać program."""
        try:
            return fn(*a, **k)
        except (ValueError, ZeroDivisionError) as e:
            warn(self, tr("Operacja nie powiodła się: {e}", e=e))
            return None

    def offset(self):
        if not (o := dlg.offset_dialog(self)):
            return
        sel, new = list(self.canvas.sel), []
        for inward in {"out": [False], "in": [True], "both": [False, True]}[o["dir"]]:
            new += self._geo(ops.offset, sel, o["dist"], inward, o["corners"], None, o["together"]) or []
        if not new:
            warn(self, tr("Offset nie dał wyniku - kształt jest za mały albo otwarty."))
        elif o["delete"]:
            self._replace(sel, new)
        else:
            self.add_shapes(new)

    def fillet(self):
        r, ok = QInputDialog.getDouble(self, tr("Zaokrąglij narożniki"), tr("Promień [mm]:"), 3, 0.01, 1000, 2)
        if ok:
            self._replace(list(self.canvas.sel), [q for s in self.canvas.sel for q in ops.fillet(s, r)])

    def boolean(self, op):
        sel = list(self.canvas.sel)
        r = self._geo(ops.boolean, sel, op)
        if r is None:
            warn(self, tr("Wynik jest pusty. Kształty muszą być zamknięte i nachodzić na siebie."))
        else:
            self._replace(sel, [r])

    def _image(self):
        s = self.canvas.sel
        return s[0] if len(s) == 1 and s[0].kind == "image" else None

    def trace_dialog(self):
        if (s := self._image()) is None:
            return
        d = dlg.TraceDialog(self, s)
        if d.ask():
            d._calc()
            if d.view.rings:
                n = Shape.path_shape(g.transform_path(g.rings_to_path(d.view.rings), s.m), self.canvas.cur_layer
                                     if self.canvas.cur_layer != s.layer else (s.layer + 1) % TOOL_BASE)
                self._replace([s], [n]) if d.val("delete") else self.add_shapes([n])

    def adjust_image(self):
        if self._image():
            self.docks["wlasc"].show()
            self.docks["wlasc"].raise_()

    def mask(self):
        im = [s for s in self.canvas.sel if s.kind == "image"]
        mk = [s for s in self.canvas.sel if s.kind != "image"]
        if len(im) != 1 or len(mk) != 1 or not ops.rings_of(mk[0]):
            warn(self, tr("Zaznacz jeden obraz i jeden zamknięty kształt."))
            return
        self._replace([im[0]], [ops.mask_image(im[0], mk[0])])

    def edit_text(self, s, x, y):
        c = self.canvas
        d = TextDialog(self, s.p if s else {"font": self.settings.ui.get("font", "Arial")}, c.doc.variables)
        if not d.ask():
            return
        pr = d.params()
        if not pr["text"].strip():
            return
        self.settings.ui["font"] = pr["font"]
        if s:
            c.doc.checkpoint()
            s.set_param(**pr)
            c.doc_changed()
            c.selection_changed.emit()
        else:
            c.set_tool("select")
            self.add_shapes([Shape("text", c.cur_layer, g.translate(x, y), pr)])

    def qr(self):
        if o := dlg.qr_dialog(self):
            s = self._geo(ops.qr_code, o["text"], o["size"], self.canvas.cur_layer, o["level"])
            if s:
                d = self.settings.device
                s.transform(g.translate(d.width / 2, d.height / 2))
                self.add_shapes([s])

    def variables(self):
        c = self.canvas
        if dlg.variables_dialog(self, c.doc):
            c.doc.dirty = True
            ops.refresh_text(c.doc)
            c.doc_changed()

    def generated(self, doc):
        """Test materiału otwiera się jako nowy projekt na środku stołu."""
        if doc and self._ok_to_drop():
            b, d = doc.bbox(), self.settings.device
            if b[2] - b[0] > d.width or b[3] - b[1] > d.height:
                warn(self, tr("Test nie mieści się na stole. Zmniejsz pola albo ich liczbę."))
                return
            for s in doc.shapes:
                s.transform(g.translate((d.width - b[0] - b[2]) / 2, (d.height - b[1] - b[3]) / 2))
            self.set_doc(doc)
            self.canvas.fit(self.canvas.fast_bbox(doc.shapes))

    def group(self):
        if len(self.canvas.sel) > 1:
            order = [s for s in self.canvas.doc.shapes if s in self.canvas.sel]
            self._replace(order, [Shape.group(order)])

    def ungroup(self):
        new = []
        for s in self.canvas.sel:
            if s.kind == "group":
                for c in s.children:
                    q = c.clone()
                    q.m = g.mul(s.m, c.m)
                    new.append(q)
            else:
                new.append(s)
        self._replace(list(self.canvas.sel), new)

    def lock(self):
        c = self.canvas
        c.doc.checkpoint()
        v = not all(s.locked for s in c.sel)
        for s in c.sel:
            s.locked = v
        c.doc_changed()
        c.selection_changed.emit()

    def _tr(self, fn):
        c = self.canvas
        if any(s.locked for s in c.sel):
            self.say(tr("Zaznaczenie zawiera zablokowane kształty."))
            return
        c.doc.checkpoint()
        fn()
        c.doc_changed()
        c.selection_changed.emit()

    def _each(self, m):
        self._tr(lambda: [s.transform(m) for s in self.canvas.sel])

    def align(self, how):
        self._tr(lambda: ops.align(self.canvas.sel, how))

    def distribute(self, vertical):
        self._tr(lambda: ops.distribute(self.canvas.sel, vertical))

    def _mid(self):
        b = self.canvas.fast_bbox(self.canvas.sel)
        return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

    def flip(self, h):
        self._each(g.scale_at(-1 if h else 1, 1 if h else -1, *self._mid()))

    def rotate(self, a):
        self._each(g.rotate_at(a, *self._mid()))

    def center(self):
        d, (x, y) = self.settings.device, self._mid()
        self._each(g.translate(d.width / 2 - x, d.height / 2 - y))

    def to_laser(self):
        q = self.canvas.laser_pos
        if not q:
            self.say(tr("Nieznana pozycja głowicy."))
            return
        x, y = self._mid()
        self._each(g.translate(q[0] - x, q[1] - y))

    def pack(self):
        c, d = self.canvas, self.settings.device
        if self._busy or not (o := dlg.pack_dialog(self)):
            return
        shapes = [s for s in c.sel or c.doc.shapes if not s.locked
                  and (c.sel or any(q.layer < TOOL_BASE for q, _ in s.leaves()))]
        if o["how"] == "rect":
            if not shapes:
                self.say(tr("Nie ma czego układać."))
                return
            c.doc.checkpoint()
            n = ops.pack(shapes, d.width, d.height, o["gap"])
            c.doc_changed()
            if n:
                warn(self, tr("Nie zmieściło się elementów: {n}", n=n))
            return
        room = None
        if o["where"] == "last":
            room = shapes.pop() if len(shapes) > 1 else None
            if room is None or not ops.rings_of(room):
                warn(self, tr("Zaznacz części, a na końcu zamknięty kształt, w którym mają się zmieścić."))
                return
        if not shapes:
            self.say(tr("Nie ma czego układać."))
            return
        fixed = [s for s in c.doc.shapes if s.locked and s not in shapes and s is not room]
        for s in (*shapes, *fixed, *([room] if room else ())):      # czcionki tylko w wątku okna
            for q, _ in s.leaves():
                q.path()
        area = (0.0, 0.0, d.width, d.height)

        def work():
            parts = nest.parts_of(shapes)
            hole = nest.parts_of([room])[0].outline if room else None
            n = nest.Nester(parts, area, o["gap"], o["margin"], nest.ANGLES[o["rotate"]], d.origin_right, d.origin_front,
                            [p.outline for p in nest.parts_of(fixed)], hole)
            return n.solve(o["seconds"])
        r = self.background(tr("Układam części..."), work)
        c.doc.checkpoint()
        for q in r.placed:
            for s in q.part.shapes:
                s.transform(q.matrix())
        nest.set_aside(r.left, area, d.origin_front)
        c.doc_changed()
        c.selection_changed.emit()
        self.say(tr("Ułożono części: {a}. Zajęty pas ma {b:.0f} mm głębokości.", a=len(r.placed), b=r.depth))
        if r.left:
            c.set_selection([s for p in r.left for s in p.shapes])
            warn(self, tr("Nie zmieściło się części: {n}. Leżą obok stołu i są zaznaczone.", n=len(r.left)))

    def grid_array(self):
        if o := dlg.grid_array(self):
            sel = list(self.canvas.sel)
            if o["nx"] * o["ny"] * len(sel) > 20000:
                warn(self, tr("Za dużo kopii (najwyżej 20 000)."))
                return
            new = ops.grid_array(sel, o["nx"], o["ny"], o["dx"], o["dy"], self.canvas.doc.variables,
                                 o["gap"], o["shift"], o["mirror"])
            if o["group"]:
                self._replace(sel, [Shape.group(sel + new)])
            else:
                self.add_shapes(new)

    def circular_array(self):
        if o := dlg.circular_array(self):
            self.add_shapes(ops.circular_array(self.canvas.sel, o["n"], o["cx"], o["cy"], o["total"],
                                               o["rotate"], self.canvas.doc.variables))

    def copy_along(self):
        n, ok = QInputDialog.getInt(self, tr("Kopie wzdłuż ścieżki"),
                                    tr("Ścieżką jest ostatnio zaznaczony kształt.\nLiczba kopii:"), 10, 1, 2000)
        if ok:
            *src, guide = self.canvas.sel
            self.add_shapes(ops.copy_along(src, guide, n, True, self.canvas.doc.variables))

    def order(self, front):
        c = self.canvas
        c.doc.checkpoint()
        a = [s for s in c.doc.shapes if s in c.sel]
        b = [s for s in c.doc.shapes if s not in c.sel]
        c.doc.shapes = b + a if front else a + b
        c.doc_changed()

    def _filled(self, on):
        self.canvas.filled = on
        self.canvas.update()

    def prefs(self):
        ui = self.settings.ui
        f = Form(self, tr("Ustawienia programu"))
        f.add("grid", tr("Siatka na ekranie"), Num(ui.get("grid", 10), 0.1, 500, 2, 1, " mm"))
        f.add("snap", tr("Krok przyciągania"), Num(ui.get("snap", 1), 0.001, 100, 3, 0.5, " mm"))
        f.add("theme", tr("Motyw"), Combo({"auto": tr("jak w systemie"), "light": tr("jasny"), "dark": tr("ciemny")},
                                      ui.get("theme", "auto")))
        langs = i18n.available()
        f.add("lang", tr("Język (Language)"), Combo({"auto": tr("jak w systemie"), **langs},
                                                    ui.get("lang", "auto")))
        f.extra.addWidget(button(tr("Pliki tłumaczeń..."), fn=self.translations))
        if f.ask():
            if f.val("lang") != ui.get("lang", "auto"):
                self.say(tr("Język zmieni się po ponownym uruchomieniu programu."))
            if f.val("theme") != ui.get("theme", "auto"):
                self.say(tr("Ikony zmienią kolor po ponownym uruchomieniu programu."))
            ui.update({k: f.val(k) for k in f.f})
            self.canvas.grid = ui["grid"]
            theme.apply(QApplication.instance(), ui["theme"])
            self.settings.save()
            self.canvas.update()

    def translations(self):
        """Tworzy plik nowego tłumaczenia w folderze użytkownika i otwiera ten folder."""
        have = i18n.available()
        f = Form(self, tr("Pliki tłumaczeń"), tr("Program można przetłumaczyć na dowolny język. Powstanie plik "
                                                 "z listą tekstów, który uzupełnisz w Notatniku albo w darmowym "
                                                 "programie Poedit. Po ponownym uruchomieniu programu język "
                                                 "pojawi się w ustawieniach."))
        f.add("code", tr("Kod języka"), QLineEdit("de"))
        f.add("name", tr("Nazwa języka"), QLineEdit("Deutsch"))
        if not f.ask():
            return
        code, name = f.val("code").strip(), f.val("name").strip()
        try:
            p = i18n.new_file(code, name)
        except ValueError as e:
            warn(self, str(e))
            return
        self.say(tr("Plik tłumaczenia: {p}", p=p) + (f"  ({have[code]})" if code in have else ""))
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.parent)))

    # ------------------------------------------------------------ praca lasera
    def background(self, text, fn):
        """Liczy fn w wątku; okno żyje, a STOP działa przez cały czas."""
        res = {}

        def run():
            try:
                res["v"] = fn()
            except Exception as e:      # noqa: BLE001 - przekazujemy do wątku okna
                res["e"] = e
        th = threading.Thread(target=run, daemon=True)
        th.start()
        th.join(0.12)
        if th.is_alive():
            self._lock(True)
            self.hint.setText(text)
            self.panel.bar.setFormat(text)
            self.panel.bar.setRange(0, 0)
            self.panel.bar.show()
            while th.is_alive():
                QApplication.processEvents()
                th.join(0.02)
            self.panel.bar.setRange(0, 100)
            self.panel.bar.hide()
            self.hint.setText("")
            self._lock(False)
        if "e" in res:
            raise res["e"]
        return res["v"]

    def _lock(self, on):
        self._busy = on
        self.canvas.setEnabled(not on)
        self.menuBar().setEnabled(not on)
        for t in self.findChildren(QToolBar):
            t.setEnabled(not on)
        for k, d in self.docks.items():
            if k != "laser":
                d.setEnabled(not on)
        for a in self.acts.values():
            a.blockSignals(on)

    def pnc_matrix(self, force=False):
        c = self.pnc
        if not (c.get("on") or force) or any((k, i) not in c for k in "dm" for i in (0, 1)):
            return None
        return ops.similarity(c["d", 0], c["d", 1], c["m", 0], c["m", 1], c.get("scale", True))

    def placement(self):
        """(funkcja projekt -> stół, uwaga dla operatora) z odczytanych znaczników albo (None, "")."""
        if not self.settings.device.can("motion"):       # odczyt pochodził z innej maszyny
            return None, ""
        j = self.vis
        if j.on and j.fit:
            d = self.settings.device
            if j.auto:
                now = [(x, y) for x, y, _ in design_marks(self.canvas.doc.shapes, d.mark_kind, d.mark_size)]
                if any(min((abs(x - a) + abs(y - b) for a, b in now), default=9) > 0.02 for x, y in j.design):
                    raise JobError(tr("Znaczniki w projekcie zmieniły się od odczytu. Odczytaj je ponownie."))
            j.fit.shift = d.cut_dx, d.cut_dy
            note = ""
            if j.fit.max_error > MAX_ERROR:
                note = tr("Znaczniki nie pasują dokładnie do projektu (błąd {e:.2f} mm).", e=j.fit.max_error)
            elif j.used:
                note = tr("Ten odczyt znaczników posłużył już do jednego zadania. Jeśli leży nowy arkusz, "
                          "odczytaj znaczniki ponownie.")
            return j.fit.map, note
        m = self.pnc_matrix()
        if m:
            return (lambda q: g.apply_np(m, q)), tr("Włączone dopasowanie „Drukuj i tnij”.")
        return None, ""

    def job_shapes(self):
        c = self.canvas
        if self.panel.only_sel.isChecked():
            return list(c.sel)
        return list(c.doc.shapes)

    def anchor(self):
        """Punkt projektu odpowiadający pozycji głowicy w trybach względnych."""
        d = self.canvas.doc
        if d.start_from == "absolute":
            return None
        sel = self.panel.only_sel.isChecked() and self.panel.sel_origin.isChecked()
        b = self.canvas.fast_bbox(ops.output_shapes(d, self.canvas.sel if sel else None))
        if not b:
            return None
        c, r = d.job_origin
        return b[0] + (b[2] - b[0]) * c / 2, b[1] + (b[3] - b[1]) * r / 2

    def options(self, live=True) -> JobOptions:
        d, how, last = self.settings.device, self.canvas.doc.start_from, self.machine.last
        at = None
        if d.soft_origin and live:                 # GRBL i M2 dostają gotowe współrzędne, w pliku punkt startu jest otwarty
            at = tuple(d.grbl_origin) or None if how == "origin" else (last["x"], last["y"]) if "x" in last else None
        return JobOptions(how, self.anchor(), at=at, name=os.path.splitext(
            os.path.basename(self.canvas.doc.path))[0])

    def _start_pos(self):
        return self.canvas.laser_pos or self.settings.device.from_machine(0, 0)

    def make_plan(self):
        doc = self.canvas.doc
        if ops.refresh_text(doc):
            self.canvas.doc_changed()
        for s in doc.shapes:                   # czcionki tylko w wątku okna
            for q, _ in s.leaves():
                q.path()
        shapes = self.job_shapes()
        if self.panel.only_sel.isChecked() and not shapes:
            raise JobError(tr("Zaznaczono „Wykonaj tylko zaznaczone”, ale nic nie jest zaznaczone."))
        start = self._start_pos()
        plan = self.background(tr("Obliczam ścieżki..."), lambda: build_plan(doc, shapes, start))
        fn, note = self.placement()
        plan.warnings += drivers.notes(plan, self.settings.device)
        if fn:
            if doc.start_from != "absolute":
                raise JobError(tr("Dopasowanie do wydruku działa tylko z „Współrzędne bezwzględne”."))
            plan = plan.map_points(fn)
            if note:
                plan.warnings.append(note)
        if not plan.ops:
            raise JobError(tr("Brak elementów do wycięcia. Sprawdź, czy warstwy mają włączone Wyjście.")
                           + ("\n" + "\n".join(plan.warnings) if plan.warnings else ""))
        return plan

    def _where(self, pts):
        """Punkty dokumentu -> pozycje maszyny z uwzględnieniem trybu startu (None = nieznane)."""
        d, doc = self.settings.device, self.canvas.doc
        q = np.array([d.to_machine(*v) for v in pts], float)
        k = np.ones(2)
        if d.rotary:
            k["xy".index(d.rotary_axis)] = d.rotary_scale()
        if doc.start_from == "absolute":
            return q * k
        a, last = self.anchor(), self.machine.last
        if doc.start_from == "origin" and d.soft_origin:
            if not d.grbl_origin:
                raise JobError(tr("Najpierw ustaw punkt użytkownika: najedź głowicą i naciśnij „Ustaw Origin”."))
            return (q - d.to_machine(*a)) * k + d.grbl_origin
        if doc.start_from == "origin" or a is None or "x" not in last:
            return None
        return (q - d.to_machine(*a)) * k + [last["x"], last["y"]]

    def _outside(self, q) -> bool:
        d = self.settings.device
        if not d.bounded and self.canvas.doc.start_from != "absolute":
            return False                           # bez bazowania nikt nie wie, gdzie głowica stoi na stole
        ok = [True, True]
        if d.rotary:
            ok["xy".index(d.rotary_axis)] = False
        lim = (d.width, d.height)
        return any(ok[i] and (q[:, i].min() < -0.01 or q[:, i].max() > lim[i] + 0.01) for i in (0, 1))

    def _no_runway(self, plan):
        """Sterownik sam dodaje rozbieg poza grawerowanym polem - musi się zmieścić na stole."""
        d = self.settings.device
        if not d.bounded:
            return None
        for o in plan.ops:
            if o.kind == "vector" or d.rotary:
                continue
            b = o.bbox()
            w = self._where([(b[0], b[1]), (b[2], b[3])])
            if w is None:
                continue
            i = 0 if o.kind == "hscan" else 1
            run = d.scan_run(o.cut.speed, o.kind == "hscan")
            if d.kind == "grbl":
                run = min(run, MAX_RUN)
            if w[:, i].min() < run or w[:, i].max() > (d.width, d.height)[i] - run:
                return o
        return None

    def make_job(self, live: bool):
        """Lista poleceń albo None, gdy użytkownik zrezygnował lub jest błąd."""
        if self._busy:
            return None
        try:
            plan = self.make_plan()
            d = self.settings.device
            if live and d.kind == "m2" and self.canvas.doc.start_from != "current" and self.machine.last.get("alarm"):
                raise JobError(NEED_HOME)
            b = plan.bbox()
            w = self._where([(b[0], b[1]), (b[2], b[3])]) if live else None
            if w is not None and self._outside(w):
                raise JobError(tr("Projekt wychodzi poza pole robocze maszyny.")
                               + ("" if self.canvas.doc.start_from == "absolute" else
                                  tr(" Przesuń głowicę albo zmień punkt początku zadania.")))
            hot = max((o.cut.laser(n)[2] * o.power_scale for o in plan.ops
                       for n in range(1, (d.lasers if d.kind == "ruida" else 1) + 1) if o.cut.laser(n)[0]), default=0)
            notes = list(plan.warnings)
            self._z_job = live and z_moves(plan, d) is not None
            if self._z_job and (left := self._z_left()):
                notes.append(tr("Po przerwanym zadaniu oś Z stoi na {a:.2f} mm, a przed nim stała na {b:.2f} mm. "
                                "Najpierw ustaw ją z powrotem w panelu Ruch albo ustaw ostrość na nowo.",
                                a=left[0], b=left[1]))
            if hot > d.max_power + 1e-6 and not (d.kind == "m2" and d.m2_power == "knob"):
                notes.append(tr("Moc {hot:g} % przekracza limit {a:g} % ustawiony dla tej maszyny "
                                "(praca na pełnej mocy skraca życie rury).", hot=hot, a=d.max_power))
            if live and d.can("motion") and (o := self._no_runway(plan)):
                notes.append(tr("{a}: grawerowanie kończy się za blisko krawędzi stołu i głowicy "
                                "może zabraknąć miejsca na rozpęd. Odsuń projekt albo zmniejsz "
                                "prędkość.", a=o.name))
            if live and not self.machine.laser_mode:
                notes.append(tr("Tryb lasera jest wyłączony w sterowniku ($32=0): moc nie dopasuje się do "
                                "prędkości, a narożniki mogą się przypalać."))
            if d.rotary:
                notes.append(tr("Obrotnica jest włączona (oś {a}).", a=d.rotary_axis.upper()))
            if notes and not ask(self, tr("Sprawdź przed startem"), "• " + "\n• ".join(notes), tr("Kontynuuj"),
                                 danger=True):
                return None
            opt = self.options(live)
            self._at = opt.at if opt.start_from == "current" else None
            return self.background(tr("Przygotowuję zadanie..."), lambda: drivers.build_job(plan, d, opt))
        except (JobError, ValueError) as e:
            warn(self, str(e))
            return None

    def _z_left(self):
        """(wysokość teraz, wysokość przed przerwanym zadaniem), jeśli oś Z została w innym miejscu."""
        now = self.machine.last.get("z")
        if self._z_lost is None or now is None or abs(now - self._z_lost) < 0.05:
            return None
        return now, self._z_lost

    def _ready(self) -> bool:
        if not self.machine.is_connected:
            warn(self, tr("Najpierw połącz się ze sterownikiem."))
            return False
        if self.machine.busy or self.machine.last.get("running") or self.machine.last.get("paused"):
            self.say(tr("Sterownik jest zajęty."))
            return False
        return True

    def start_job(self):
        if not self._ready():
            return
        cmds = self.make_job(True)
        if cmds:
            self._z_start, self._z_lost = self.machine.last.get("z") if self._z_job else None, None
            self.machine.run_job(cmds, self._short_name(), self._at)
            self.vis.used = self.vis.on
            self._advance()

    def _advance(self):
        v = self.canvas.doc.variables
        if v.get("auto"):
            v["serial"] = int(v["serial"]) + int(v["serial_inc"])
            v["row"] = int(v["row"]) + 1
            self.canvas.doc.dirty = True
            if ops.refresh_text(self.canvas.doc):
                self.canvas.doc_changed()

    def pause_job(self):
        if self.machine.is_connected:
            self.machine.resume() if self.machine.last.get("paused") else self.machine.pause()

    def stop_job(self):
        if self.machine.is_connected:
            work = self.machine.busy or self.machine.last.get("running") or self.machine.last.get("paused")
            self.machine.stop()
            if work and self._z_start is not None:
                self._z_lost = self._z_start
                self.say(tr("Oś Z mogła zatrzymać się w połowie drogi. Przed zadaniem stała na {a:.2f} mm, sprawdź ją "
                            "przed następnym.", a=self._z_start))

    def frame_job(self, rubber):
        if not self._ready():
            return
        sh = ops.output_shapes(self.canvas.doc, self.job_shapes())
        b = self.canvas.fast_bbox(sh)
        if not b:
            self.say(tr("Nie ma czego obrysować."))
            return
        d, doc = self.settings.device, self.canvas.doc
        q = np.array([[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]]], float)
        if rubber:
            q = hull(np.vstack([a for s in sh for x, m in s.leaves() for a, _ in g.flatten(x.path(), m, 0.1)]))
        try:
            fn, _ = self.placement()
            if fn:
                if doc.start_from != "absolute":
                    raise JobError(tr("Dopasowanie do wydruku działa tylko z „Współrzędne bezwzględne”."))
                q = fn(q)
            if not d.can("motion"):                # ramka jako osobne zadanie bez lasera
                self.machine.run_job(drivers.frame_job(b, d, self.options(), q), "RAMKA")
                return
            w = self._where(q)
            if w is None:
                if doc.start_from != "origin" and d.kind != "m2":
                    raise JobError(tr("Nieznana pozycja głowicy."))
                # punkt Origin zna tylko sterownik - wysyłamy zadanie z mocą 0 i samymi przejazdami
                self.machine.run_job(drivers.frame_job(b, d, self.options(), q))
                return
            if self._outside(w):
                raise JobError(tr("Ramka wychodzi poza pole robocze maszyny."))
        except (JobError, ValueError) as e:
            warn(self, str(e))
            return
        if d.bounded:
            w[:, 0], w[:, 1] = np.clip(w[:, 0], 0, None), np.clip(w[:, 1], 0, None)
        pts = [tuple(v) for v in w]
        if doc.start_from == "current":
            pts.append((self.machine.last["x"], self.machine.last["y"]))
        self.machine.frame(pts, d.frame_speed)

    def preview(self):
        if self._busy:
            return
        try:
            plan = self.make_plan()
        except (JobError, ValueError) as e:
            warn(self, str(e))
            return
        self._show(PreviewDialog(self, plan, self.settings.device, self._start_pos()))

    def _show(self, w):
        """Okna niemodalne, żeby przycisk STOP zawsze był dostępny."""
        w.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._wins.append(w)
        w.destroyed.connect(lambda *_: self._wins.remove(w) if w in self._wins else None)
        w.show()
        return w

    def send_file(self):
        if not self._ready():
            return
        n, ok = QInputDialog.getText(self, tr("Wyślij do sterownika"), tr("Nazwa pliku (do 8 znaków A-Z, 0-9):"),
                                     text=self._short_name())
        if ok and n.strip():
            cmds = self.make_job(False)
            if cmds:
                self.machine.upload(n.strip(), cmds)

    def _short_name(self):
        n = os.path.splitext(os.path.basename(self.canvas.doc.path))[0].upper()
        return "".join(c for c in n if c.isascii() and c.isalnum())[:8] or "PLIK1"

    def magic(self) -> int:
        d = self.settings.device
        if d.magic >= 0:
            return d.magic
        return self.info.get("magic") or p.MODELS.get(d.model) or p.MAGIC_DEFAULT

    def save_rd(self):
        cmds = self.make_job(False)
        if not cmds:
            return
        kind = self.settings.device.kind
        title, ext, flt = {"gcc": (tr("Zapisz plik zadania GCC"), ".prn", "GCC LaserPro (*.prn)"),
                           "grbl": (tr("Zapisz plik G-code"), ".gcode", "G-code (*.gcode *.nc)"),
                           "m2": (tr("Zapisz plik EGV"), ".egv", "LHYMICRO-GL (*.egv)")}.get(
            kind, (tr("Zapisz plik RD"), ".rd", "Ruida (*.rd)"))
        fn, _ = QFileDialog.getSaveFileName(
            self, title, os.path.join(self.settings.ui.get("dir", ""), self._short_name() + ext), flt)
        if fn:
            try:
                if kind != "ruida":
                    with open(fn, "wb") as f:
                        f.write(to_file(cmds) if kind == "m2" else b"".join(cmds))
                else:
                    save_rd(fn, cmds, self.magic())
                self.say(tr("Zapisano {fn}", fn=fn))
            except OSError as e:
                warn(self, tr("Nie udało się zapisać: {e}", e=e))

    # ------------------------------------------------------------ okna maszyny
    def print_cut(self):
        self._show(dlg.PrintCutDialog(self))

    def vision(self):
        for w in self._wins:                       # jedno okno, bo kamera jest jedna
            if isinstance(w, VisionDialog):
                w.raise_()
                w.activateWindow()
                return w
        return self._show(VisionDialog(self))

    def camera(self):
        self._show(dlg.CameraDialog(self))

    def controller_files(self):
        if self._ready():
            self._show(FilesDialog(self))

    def params(self):
        if self._ready():
            self._show(ParamsDialog(self))

    def optimize_dialog(self):
        if dlg.optimize_dialog(self, self.canvas.doc):
            self.canvas.doc.dirty = True
            self._title()

    def device_dialog(self, driver=False):
        if self.machine.is_connected:
            self.say(tr("Rozłącz się, aby zmienić ustawienia urządzenia."))
            return
        d = dlg.DeviceDialog(self, driver)
        if d.exec():
            self.settings.devices, self.settings.current = d.devs, d.cur
            self.settings.save()
            self.panel.load_devices(self.settings)
            self._device_changed()

    def select_device(self, i):
        if i >= 0:
            self.settings.current = i
            self.settings.save()
            self.panel.load_devices(self.settings)
            self._device_changed()

    def _device_changed(self):
        self.info = {}
        self._abilities()
        self.move_panel.load()
        self._z_start = self._z_lost = None
        self.canvas.laser_pos = None
        self.canvas.fit()
        self.numbers.refresh()
        self._title()

    def _abilities(self):
        """Wyłącza to, czego wybrany sterownik nie potrafi."""
        d = self.settings.device
        for k, need in (("pause", "control"), ("send", "files"), ("files", "files"), ("params", "params"),
                        ("vision", "motion"), ("pnc", "motion"), ("t_laser", "motion")):
            self.acts[k].setEnabled(d.can(need))
        if self.tools["laser"].isChecked() and not d.can("motion"):
            self.canvas.set_tool("select")
        self.acts["save_rd"].setText(tr("Zapisz plik zadania GCC (PRN)...") if d.kind == "gcc"
                                     else tr("Zapisz plik G-code...") if d.kind == "grbl"
                                     else tr("Zapisz plik EGV...") if d.kind == "m2"
                                     else tr("Zapisz plik RD..."))
        self.acts["start"].setText(tr("Wyślij do maszyny") if d.kind == "gcc" else tr("Start"))
        self.head.set_device(d)
        self.layers.device_changed()
        self.console.device_changed()
        self.materials.refresh()

    def _printer_ok(self) -> bool:
        """Zadanie wysłane do zwykłej drukarki zadrukowałoby stos kartek, więc pytamy przy każdej nowej."""
        d = self.settings.device
        if d.kind != "gcc" or d.link != "printer" or not d.printer or d.printer_ok == d.printer:
            return True
        if not ask(self, tr("Drukarka lasera"), tr("Zadania będą wysyłane do drukarki „{a}”. Czy to na pewno "
                                                   "laser GCC, a nie zwykła drukarka?", a=d.printer),
                   tr("Tak, to laser"), danger=True):
            return False
        d.printer_ok = d.printer
        self.settings.save()
        return True

    def toggle_connection(self):
        if self.machine.is_connected:
            self.machine.disconnect_from()
        elif self._printer_ok():
            self.panel.conn.setEnabled(False)
            self.panel.set_state(tr("Łączę..."), "#fff1c9")
            self.machine.connect_to(self.settings.device)

    # ------------------------------------------------------------ sygnały sterownika
    def _connected(self, info):
        self.info = info
        self.panel.conn.setEnabled(True)
        self.panel.set_connected(True)
        if info.get("oneway"):
            self.console.add(tr("Wybrano: {a}, {b}. Maszyna nie odsyła swojego stanu.", a=info["model"],
                                b=info["transport"]))
            self.panel.set_state(tr("Gotowy do wysyłania - {a}", a=info["transport"]), "#cdeed4")
            return
        if info.get("grbl"):
            self._grbl_connected(info)
            return
        if info.get("m2"):
            self.console.add(tr("Połączono: {a}, {b}", a=info["model"], b=info["transport"]))
            return
        self.console.add(tr("Połączono: {a}, {b}, wariant 0x{c:02X}", a=info['model'], b=info['transport'], c=info['magic'])
                         + (tr(", wersja {a}", a=info['version']) if info.get("version") else ""))
        d, bed = self.settings.device, info.get("bed")
        if bed and (abs(bed[0] - d.width) > 1 or abs(bed[1] - d.height) > 1):
            QTimer.singleShot(0, lambda: self._bed(bed))

    def _grbl_connected(self, info):
        d, bed = self.settings.device, info["bed"]
        self.console.add(tr("Połączono: {a}, {b}", a=info["model"], b=info["transport"]))
        for t in adopt_grbl(d, info["settings"]):
            self.console.add(tr("Przejęto ze sterownika: {a}", a=t))
        self.settings.save()
        self.panel.load_devices(self.settings)
        if bed and (abs(bed[0] - d.width) > 1 or abs(bed[1] - d.height) > 1):
            QTimer.singleShot(0, lambda: self._bed(bed))
        if not info["laser_mode"]:
            QTimer.singleShot(0, self._laser_mode)

    def _laser_mode(self):
        if self.machine.is_connected and ask(self, tr("Tryb lasera"), tr(
                "Sterownik ma wyłączony tryb lasera ($32=0). Bez niego moc nie dopasowuje się do prędkości, a "
                "narożniki się przypalają. Włączyć go? Zmienię w sterowniku tylko to jedno ustawienie."), tr("Włącz")):
            self.machine.write_params({32: 1000})

    def _result(self, kind, data):
        if kind != "corner":
            return
        d = self.settings.device
        if ask(self, tr("Współrzędne maszyny"), tr(
                "Po bazowaniu ta maszyna liczy współrzędne od przeciwległego rogu, więc zero stołu ma u niej "
                "X {a:g}, Y {b:g}. Przyjąć te wartości do profilu? Bez tego zadania z „Współrzędne bezwzględne” "
                "wyjdą poza stół.", a=data[0], b=data[1]), tr("Przyjmij")):
            d.grbl_x0, d.grbl_y0 = data
            self.settings.save()

    def _bed(self, bed):
        d = self.settings.device
        if ask(self, tr("Rozmiar stołu"), tr("Sterownik podaje pole robocze {a:g} × {b:g} mm, a w "
                                         "profilu jest {c:g} × {d:g} mm. Przyjąć wartości "
                                         "sterownika?", a=bed[0], b=bed[1], c=d.width, d=d.height)):
            d.width, d.height = bed
            self.settings.save()
            self.canvas.fit()

    def _disconnected(self, why):
        self.panel.conn.setEnabled(True)
        self.panel.set_connected(False)
        self.panel.set_state(why or tr("Rozłączony"))
        self.panel.bar.hide()
        self.canvas.laser_pos = None
        self.head.show_pos(None)
        self.canvas.update()
        if why:
            self.console.add(why)

    def _status(self, st):
        self.canvas.laser_pos = self.settings.device.from_machine(st["x"], st["y"]) if "x" in st else None
        self.canvas.update()
        self.move_panel.show_pos(st)
        self.head.show_pos(st)
        self.panel.pause.setText(tr("Wznów") if st["paused"] else tr("Pauza"))
        if st.get("alarm") == NOT_HOMED and not st["running"]:
            self.panel.set_state(tr("Ruch głowicy") if st["moving"] else tr(
                "Połączony. Zbazuj głowicę (przycisk z domkiem w panelu Ruch)."), "#fff1c9")
        elif st.get("alarm") and st["alarm"] != NOT_HOMED:
            self.panel.set_state(tr("Zablokowana: {a}. Zbazuj ją albo odblokuj w panelu Ruch.",
                                    a=alarm_text(st["alarm"])), "#ffd5d1")
        elif st["paused"]:
            self.panel.set_state(tr("Wstrzymany"), "#ffe2b0")
        elif st["running"]:
            self.panel.set_state(tr("Pracuje - laser aktywny"), "#ffc9c4")
        elif st["moving"]:
            self.panel.set_state(tr("Ruch głowicy"), "#fff1c9")
        else:
            self.panel.set_state(tr("Gotowy - {a}", a=self.info.get('model', '')), "#cdeed4")

    def _error(self, t):
        self.panel.conn.setEnabled(True)
        self.panel.bar.hide()
        self.console.add(tr("BŁĄD: ") + t)
        if not self.machine.is_connected:
            self.panel.set_state(t, "#ffd5d1")
        else:
            self.panel.set_state(t, "#ffd5d1")
            self.hint.setText(t)

    def _progress(self, what, a, b):
        self.panel.bar.setRange(0, max(1, b))
        self.panel.bar.setValue(a)
        self.panel.bar.setFormat(f"{what} %p%")
        self.panel.bar.setVisible(a < b)

    def _done(self, t):
        self.panel.bar.hide()
        if self.info.get("oneway"):                # dalszy ciąg należy do operatora przy maszynie
            self.panel.set_state(t, "#fff1c9")
        self.say(t)

    # ------------------------------------------------------------ pomoc
    def show_keys(self):
        rows = "".join(f"<tr><td>{a.text().replace('&', '')}</td><td>&nbsp;&nbsp;<b>"
                       f"{', '.join(s.toString() for s in a.shortcuts())}</b></td></tr>"
                       for a in self.acts.values() if a.shortcuts())
        m = QMessageBox(self)
        m.setWindowTitle(tr("Skróty klawiszowe"))
        m.setText(tr("<table><tr><td>STOP z każdego "
                     "okna</td><td>&nbsp;&nbsp;<b>Ctrl+Pauza</b></td></tr>{rows}</table>", rows=rows))
        m.exec()

    def about(self, tab=0):
        self._show(AboutDialog(self, tab))

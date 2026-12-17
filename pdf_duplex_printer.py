#!/usr/bin/env python3
"""
Visor PDF con impresión manual a doble cara guiada (Impares -> Pausa -> Pares).
Diseñado para impresoras sin dúplex automático (ej. Epson L3250).
"""

import os
import re
import subprocess
import sys
import tempfile
from PyQt5.QtCore import QEvent, QSize, Qt, QThread, pyqtSignal
from PyQt5.QtGui import QFont, QIcon, QKeySequence, QPixmap
from PyQt5.QtWidgets import (
    QAction,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QShortcut,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QStyle,
    QTabWidget,
    QToolBar,
    QToolButton,
    QGridLayout,
    QVBoxLayout,
    QWidget,
)
from pypdf import PdfReader, PdfWriter


def get_printers():
    """Obtiene las impresoras configuradas en CUPS y la predeterminada."""
    printers = []
    default_printer = None
    try:
        out_d = subprocess.check_output(["lpstat", "-d"], text=True, stderr=subprocess.DEVNULL)
        m = re.search(r":\s*(\S+)", out_d)
        if m:
            default_printer = m.group(1)
    except Exception:
        pass

    try:
        out_p = subprocess.check_output(["lpstat", "-a"], text=True, stderr=subprocess.DEVNULL)
        for line in out_p.splitlines():
            parts = line.split()
            if parts:
                printers.append(parts[0])
    except Exception:
        pass

    return printers, default_printer


def parse_page_range(text, total_pages):
    """Convierte un texto como '1-5, 8, 10-12' en lista ordenada de índices 0-based."""
    pages = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(f"Rango inválido: '{part}'")
            start, end = int(bounds[0].strip()), int(bounds[1].strip())
            if start > end:
                start, end = end, start
            for p in range(max(1, start), min(total_pages, end) + 1):
                pages.add(p - 1)
        else:
            if not part.isdigit():
                raise ValueError(f"Página inválida: '{part}'")
            p = int(part)
            if 1 <= p <= total_pages:
                pages.add(p - 1)
    result = sorted(pages)
    if not result:
        raise ValueError("No hay páginas válidas en el rango especificado.")
    return result


class RenderWorker(QThread):
    """Renderiza una página del PDF a PNG en alta nitidez usando pdftoppm."""
    rendered = pyqtSignal(int, int, QPixmap)
    failed = pyqtSignal(str)

    def __init__(self, pdf_path, page_num_1based, dpi=150):
        super().__init__()
        self.pdf_path = pdf_path
        self.page_num = page_num_1based
        self.dpi = dpi

    def run(self):
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                prefix = os.path.join(tmpdir, "page")
                cmd = [
                    "pdftoppm",
                    "-png",
                    "-r", str(self.dpi),
                    "-f", str(self.page_num),
                    "-l", str(self.page_num),
                    "-singlefile",
                    self.pdf_path,
                    prefix,
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                png_path = prefix + ".png"
                if res.returncode == 0 and os.path.exists(png_path):
                    pix = QPixmap(png_path)
                    self.rendered.emit(self.page_num, self.dpi, pix)
                else:
                    self.failed.emit(res.stderr or "Error al renderizar la página.")
        except Exception as exc:
            self.failed.emit(str(exc))


class ThumbnailWorker(QThread):
    """Genera miniaturas de todas las páginas del PDF a baja resolución sin bloquear la UI."""
    thumb_ready = pyqtSignal(int, QPixmap)

    def __init__(self, pdf_path, total_pages, dpi=36):
        super().__init__()
        self.pdf_path = pdf_path
        self.total_pages = total_pages
        self.dpi = dpi
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                prefix = os.path.join(tmpdir, "th")
                cmd = [
                    "pdftoppm",
                    "-png",
                    "-r", str(self.dpi),
                    self.pdf_path,
                    prefix,
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode != 0 or self._cancelled:
                    return
                for page_num in range(1, self.total_pages + 1):
                    if self._cancelled:
                        return
                    # pdftoppm rellena con ceros según el total de dígitos
                    digits = len(str(self.total_pages))
                    candidates = [
                        f"{prefix}-{str(page_num).zfill(digits)}.png",
                        f"{prefix}-{page_num}.png",
                    ]
                    for path in candidates:
                        if os.path.exists(path):
                            pix = QPixmap(path)
                            if not pix.isNull():
                                self.thumb_ready.emit(page_num, pix)
                            break
        except Exception:
            pass


class PdfDuplexWindow(QMainWindow):
    def __init__(self, initial_pdf=None):
        super().__init__()
        self.setWindowTitle("PDF Duplex Print — Visor e Impresión Doble Cara")
        screen = QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            w = min(1450, avail.width())
            x = avail.x() + max(0, (avail.width() - w) // 2)
            self.setGeometry(x, avail.y(), w, avail.height())
        else:
            self.resize(1450, 900)
        self.setAcceptDrops(True)

        self.pdf_path = None
        self.reader = None
        self.total_pages = 0
        self.current_page = 1
        self.zoom_pct = 100
        self.zoom_dpi = 140
        self.active_workers = []
        self.thumb_worker = None
        self.thumb_buttons = {}
        self.page_cache = {}

        # Estado de impresión dúplex pendiente
        self.pending_even_pdf = None
        self.pending_printer = None
        self.pending_copies = 1
        self.pending_even_count = 0

        self._apply_dark_theme()
        self._build_ui()
        self._load_printers()

        if initial_pdf and os.path.isfile(initial_pdf):
            self.open_pdf(initial_pdf)

    def _apply_dark_theme(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #0f172a;
                color: #e2e8f0;
                font-family: 'Segoe UI', 'Ubuntu', sans-serif;
                font-size: 13px;
            }
            QToolBar {
                background-color: #1e293b;
                border-bottom: 1px solid #334155;
                padding: 6px 10px;
                spacing: 8px;
            }
            QGroupBox {
                background-color: #1e293b;
                border: 1px solid #334155;
                border-radius: 10px;
                margin-top: 14px;
                padding: 14px 12px 12px 12px;
                font-weight: 600;
                color: #93c5fd;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
            }
            QPushButton {
                background-color: #334155;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 7px;
                padding: 7px 14px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #475569;
            }
            QPushButton:disabled {
                background-color: #1e293b;
                color: #64748b;
                border-color: #334155;
            }
            QPushButton#btnPrimary {
                background-color: #2563eb;
                border-color: #3b82f6;
                color: white;
                padding: 11px 16px;
                font-size: 14px;
            }
            QPushButton#btnPrimary:hover {
                background-color: #1d4ed8;
            }
            QPushButton#btnPrimary:disabled {
                background-color: #1e293b;
                color: #64748b;
                border-color: #334155;
            }
            QPushButton#btnSuccess {
                background-color: #059669;
                border-color: #10b981;
                color: white;
                padding: 12px 16px;
                font-size: 14px;
            }
            QPushButton#btnSuccess:hover {
                background-color: #047857;
            }
            QPushButton#btnSuccess:disabled {
                background-color: #1e293b;
                color: #64748b;
                border-color: #334155;
            }
            QPushButton#btnDanger {
                background-color: #991b1b;
                border-color: #dc2626;
                color: white;
            }
            QPushButton#btnDanger:hover {
                background-color: #7f1d1d;
            }
            QComboBox, QLineEdit, QSpinBox {
                background-color: #0f172a;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 6px;
                padding: 6px 10px;
            }
            QScrollArea {
                background-color: #0b1120;
                border: 1px solid #1e293b;
                border-radius: 8px;
            }
            QStatusBar {
                background-color: #1e293b;
                color: #94a3b8;
                border-top: 1px solid #334155;
            }
        """)

    def _build_ui(self):
        # Barra superior
        self.tb = QToolBar("Barra de herramientas")
        self.tb.setMovable(False)
        self.addToolBar(self.tb)
        tb = self.tb

        self.act_toggle_tb = QAction("Mostrar barra de herramientas", self, checkable=True)
        self.act_toggle_tb.setChecked(True)
        self.act_toggle_tb.setShortcut("Ctrl+T")
        self.act_toggle_tb.toggled.connect(self.tb.setVisible)
        self.tb.visibilityChanged.connect(self.act_toggle_tb.setChecked)
        self.addAction(self.act_toggle_tb)

        self.btn_open = QPushButton("Abrir PDF")
        self.btn_open.setIcon(self.style().standardIcon(QStyle.SP_DialogOpenButton))
        self.btn_open.clicked.connect(self.choose_pdf)
        tb.addWidget(self.btn_open)

        self.btn_close_pdf = QPushButton("Cerrar PDF")
        self.btn_close_pdf.setIcon(self.style().standardIcon(QStyle.SP_DialogCloseButton))
        self.btn_close_pdf.clicked.connect(self.close_pdf)
        self.btn_close_pdf.setEnabled(False)
        tb.addWidget(self.btn_close_pdf)

        self.btn_reload_pdf = QPushButton("Recargar")
        self.btn_reload_pdf.setIcon(self.style().standardIcon(QStyle.SP_BrowserReload))
        self.btn_reload_pdf.setToolTip("Volver a leer el PDF desde el disco")
        self.btn_reload_pdf.clicked.connect(self.reload_pdf)
        self.btn_reload_pdf.setEnabled(False)
        tb.addWidget(self.btn_reload_pdf)

        tb.addSeparator()

        self.btn_prev = QPushButton("Anterior")
        self.btn_prev.setIcon(self.style().standardIcon(QStyle.SP_ArrowLeft))
        self.btn_prev.clicked.connect(self.prev_page)
        self.btn_prev.setEnabled(False)
        tb.addWidget(self.btn_prev)

        self.lbl_page = QLabel("Página 0 / 0")
        self.lbl_page.setStyleSheet("padding: 0 10px; font-weight: 600;")
        tb.addWidget(self.lbl_page)

        self.btn_next = QPushButton("Siguiente")
        self.btn_next.setIcon(self.style().standardIcon(QStyle.SP_ArrowRight))
        self.btn_next.clicked.connect(self.next_page)
        self.btn_next.setEnabled(False)
        tb.addWidget(self.btn_next)

        tb.addSeparator()

        self.btn_zoom_out = QPushButton("Zoom -")
        self.btn_zoom_out.clicked.connect(lambda: self.change_zoom(-15))
        tb.addWidget(self.btn_zoom_out)

        self.lbl_zoom = QLabel("100%")
        self.lbl_zoom.setStyleSheet("padding: 0 6px;")
        tb.addWidget(self.lbl_zoom)

        self.btn_zoom_in = QPushButton("Zoom +")
        self.btn_zoom_in.clicked.connect(lambda: self.change_zoom(15))
        tb.addWidget(self.btn_zoom_in)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)

        self.btn_exit = QPushButton("Salir")
        self.btn_exit.setIcon(self.style().standardIcon(QStyle.SP_TitleBarCloseButton))
        self.btn_exit.setToolTip("Cerrar la aplicación")
        self.btn_exit.clicked.connect(self.close)
        tb.addWidget(self.btn_exit)

        # Contenido principal con Splitter (Miniaturas | Visor | Panel)
        splitter = QSplitter(Qt.Horizontal)
        self.setCentralWidget(splitter)

        # Izquierda: Panel de miniaturas (2 páginas por fila)
        self.thumb_scroll = QScrollArea()
        self.thumb_scroll.setWidgetResizable(True)
        self.thumb_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.thumb_scroll.setMinimumWidth(264)
        self.thumb_scroll.setMaximumWidth(320)
        self.thumb_scroll.setFocusPolicy(Qt.StrongFocus)
        self.thumb_scroll.installEventFilter(self)
        self.thumb_scroll.setStyleSheet(
            "QScrollArea { background-color: #0b1120; border: 1px solid #1e293b; border-radius: 8px; }"
        )
        self.thumb_container = QWidget()
        self.thumb_container.setStyleSheet("background-color: #0b1120;")
        self.thumb_grid = QGridLayout(self.thumb_container)
        self.thumb_grid.setContentsMargins(8, 8, 8, 8)
        self.thumb_grid.setSpacing(8)
        self.thumb_grid.setAlignment(Qt.AlignTop)
        self.thumb_scroll.setWidget(self.thumb_container)
        splitter.addWidget(self.thumb_scroll)

        # Centro: Visor PDF
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setAcceptDrops(False)
        self.scroll.installEventFilter(self)
        self.scroll.viewport().installEventFilter(self)

        self.page_label = QLabel("Abre o arrastra aquí un archivo PDF para previsualizarlo e imprimirlo.")
        self.page_label.setAlignment(Qt.AlignCenter)
        self.page_label.setStyleSheet("color: #64748b; font-size: 16px; padding: 40px;")
        self.page_label.installEventFilter(self)
        self.scroll.setWidget(self.page_label)
        splitter.addWidget(self.scroll)

        # Derecha: Panel con pestañas
        panel = QWidget()
        panel.setMinimumWidth(340)
        panel.setMaximumWidth(440)
        p_layout = QVBoxLayout(panel)
        p_layout.setContentsMargins(14, 14, 14, 14)
        p_layout.setSpacing(10)

        title = QLabel("Impresión Doble Cara Guiada")
        title.setFont(QFont("Segoe UI", 13, QFont.Bold))
        title.setStyleSheet("color: #f8fafc; margin-bottom: 2px;")
        p_layout.addWidget(title)

        self.lbl_doc_info = QLabel("Ningún documento cargado")
        self.lbl_doc_info.setWordWrap(True)
        self.lbl_doc_info.setStyleSheet("color: #94a3b8; font-size: 12px;")
        p_layout.addWidget(self.lbl_doc_info)

        tabs = QTabWidget()
        tabs.setStyleSheet("""
            QTabWidget::pane {
                border: 1px solid #334155;
                border-radius: 8px;
                background-color: #0f172a;
                padding: 8px;
            }
            QTabBar::tab {
                background-color: #1e293b;
                color: #94a3b8;
                border: 1px solid #334155;
                border-bottom: none;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                padding: 7px 14px;
                margin-right: 4px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                background-color: #2563eb;
                color: #ffffff;
                border-color: #3b82f6;
            }
        """)

        # Pestaña 1: Imprimir (Páginas + Flujo)
        tab_print = QWidget()
        tp_lay = QVBoxLayout(tab_print)
        tp_lay.setSpacing(10)

        grp_pages = QGroupBox("Páginas y Copias")
        gpag_lay = QVBoxLayout(grp_pages)

        self.rad_all = QRadioButton("Todas las páginas")
        self.rad_all.setChecked(True)
        self.rad_range = QRadioButton("Rango específico (ej: 1-8, 10):")
        self.txt_range = QLineEdit()
        self.txt_range.setPlaceholderText("1-10")
        self.txt_range.setEnabled(False)
        self.rad_range.toggled.connect(self.txt_range.setEnabled)

        gpag_lay.addWidget(self.rad_all)
        gpag_lay.addWidget(self.rad_range)
        gpag_lay.addWidget(self.txt_range)

        row_cp = QHBoxLayout()
        row_cp.addWidget(QLabel("Copias:"))
        self.spn_copies = QSpinBox()
        self.spn_copies.setRange(1, 99)
        self.spn_copies.setValue(1)
        row_cp.addWidget(self.spn_copies)
        row_cp.addStretch()
        gpag_lay.addLayout(row_cp)
        tp_lay.addWidget(grp_pages)

        # Grupo: Control de Pasadas
        grp_steps = QGroupBox("Flujo de Impresión")
        gs_lay = QVBoxLayout(grp_steps)

        self.btn_step1 = QPushButton("1. Imprimir Páginas Impares")
        self.btn_step1.setObjectName("btnPrimary")
        self.btn_step1.setToolTip("Atajo: Ctrl+1")
        self.btn_step1.setEnabled(False)
        self.btn_step1.clicked.connect(self.start_print_step1)
        gs_lay.addWidget(self.btn_step1)

        self.status_box = QFrame()
        self.status_box.setStyleSheet(
            "background-color: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 8px;"
        )
        sb_lay = QVBoxLayout(self.status_box)
        self.lbl_step_info = QLabel("Listo para imprimir.")
        self.lbl_step_info.setWordWrap(True)
        self.lbl_step_info.setStyleSheet("color: #cbd5e1; font-size: 12.5px;")
        sb_lay.addWidget(self.lbl_step_info)
        gs_lay.addWidget(self.status_box)

        self.btn_step2 = QPushButton("2. Ya terminó — Imprimir Páginas Pares")
        self.btn_step2.setObjectName("btnSuccess")
        self.btn_step2.setToolTip("Atajo: Ctrl+2")
        self.btn_step2.setEnabled(False)
        self.btn_step2.clicked.connect(self.finish_print_step2)
        gs_lay.addWidget(self.btn_step2)

        self.btn_cancel_duplex = QPushButton("Cancelar 2ª pasada")
        self.btn_cancel_duplex.setObjectName("btnDanger")
        self.btn_cancel_duplex.setVisible(False)
        self.btn_cancel_duplex.clicked.connect(self.cancel_duplex)
        gs_lay.addWidget(self.btn_cancel_duplex)

        self.btn_direct_step2 = QPushButton("Imprimir solo 2ª pasada (Pares) directo")
        self.btn_direct_step2.setToolTip("Atajo: Ctrl+3")
        self.btn_direct_step2.setEnabled(False)
        self.btn_direct_step2.clicked.connect(self.print_step2_direct)
        gs_lay.addWidget(self.btn_direct_step2)

        self.btn_print_current = QPushButton("Imprimir página actual")
        self.btn_print_current.setToolTip("Atajo: Ctrl+P")
        self.btn_print_current.setEnabled(False)
        self.btn_print_current.clicked.connect(self.print_current_page)
        gs_lay.addWidget(self.btn_print_current)

        # Atajos de impresión globales en la ventana
        self.sc_step1 = QShortcut(QKeySequence("Ctrl+1"), self)
        self.sc_step1.activated.connect(self.btn_step1.click)
        self.sc_step2 = QShortcut(QKeySequence("Ctrl+2"), self)
        self.sc_step2.activated.connect(self.btn_step2.click)
        self.sc_step3 = QShortcut(QKeySequence("Ctrl+3"), self)
        self.sc_step3.activated.connect(self.btn_direct_step2.click)
        self.sc_print_cur = QShortcut(QKeySequence("Ctrl+P"), self)
        self.sc_print_cur.activated.connect(self.btn_print_current.click)

        tp_lay.addWidget(grp_steps)
        tp_lay.addStretch()

        # Pestaña 2 (a la derecha): Opciones de Impresora y Orden
        tab_opts = QWidget()
        to_lay = QVBoxLayout(tab_opts)
        to_lay.setSpacing(10)

        grp_printer = QGroupBox("Impresora y Ajuste")
        gp_lay = QVBoxLayout(grp_printer)

        row_pr = QHBoxLayout()
        self.cmb_printer = QComboBox()
        self.btn_refresh_printers = QPushButton("↻")
        self.btn_refresh_printers.setFixedWidth(36)
        self.btn_refresh_printers.setToolTip("Actualizar lista de impresoras")
        self.btn_refresh_printers.clicked.connect(self._load_printers)
        row_pr.addWidget(self.cmb_printer)
        row_pr.addWidget(self.btn_refresh_printers)
        gp_lay.addWidget(QLabel("Impresora destino:"))
        gp_lay.addLayout(row_pr)

        self.chk_fit_to_page = QCheckBox("Ajustar al área de impresión (escalar a la hoja)")
        self.chk_fit_to_page.setChecked(True)
        gp_lay.addWidget(self.chk_fit_to_page)
        to_lay.addWidget(grp_printer)

        grp_mode = QGroupBox("Orden de Apilado de tu Impresora")
        gm_lay = QVBoxLayout(grp_mode)

        self.mode_group = QButtonGroup(self)
        self.rad_face_up = QRadioButton("Boca arriba — Orden normal (Epson L3250)")
        self.rad_face_up.setChecked(True)
        self.rad_face_down = QRadioButton("Boca abajo — Invertir 2ª pasada")
        self.rad_single = QRadioButton("Una sola cara (impresión normal)")

        self.mode_group.addButton(self.rad_face_up)
        self.mode_group.addButton(self.rad_face_down)
        self.mode_group.addButton(self.rad_single)

        gm_lay.addWidget(self.rad_face_up)
        gm_lay.addWidget(self.rad_face_down)
        gm_lay.addWidget(self.rad_single)

        self.chk_invert_direct_step2 = QCheckBox("Invertir 2ª pasada directa (de mayor a menor)")
        self.chk_invert_direct_step2.setChecked(False)
        gm_lay.addWidget(self.chk_invert_direct_step2)

        hint = QLabel(
            "• Boca arriba — Orden normal: envía las pares de menor a mayor (2, 4, 6...) y "
            "agrega la hoja en blanco al final si el total de páginas es impar.\n\n"
            "• Boca abajo — Invertir 2ª pasada: envía las pares al revés (...6, 4, 2) y "
            "agrega la hoja en blanco al inicio si el total de páginas es impar.\n\n"
            "• Una sola cara: imprime todas las páginas seleccionadas de corrido, sin doble cara."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 11.5px; margin-top: 4px;")
        gm_lay.addWidget(hint)
        to_lay.addWidget(grp_mode)
        to_lay.addStretch()

        tabs.addTab(tab_print, "Imprimir")
        tabs.addTab(tab_opts, "Impresora y Orden")

        # Pestaña 3: Opciones (Mantenimiento de cabezales)
        tab_maint = QWidget()
        tm_lay = QVBoxLayout(tab_maint)
        tm_lay.setSpacing(10)

        grp_maint = QGroupBox("Mantenimiento de Cabezales (Epson / CUPS)")
        gmnt_lay = QVBoxLayout(grp_maint)

        self.lbl_maint_printer = QLabel("Impresora activa: —")
        self.lbl_maint_printer.setWordWrap(True)
        self.lbl_maint_printer.setStyleSheet("color: #93c5fd; font-weight: 600;")
        gmnt_lay.addWidget(self.lbl_maint_printer)

        self.btn_nozzle_check = QPushButton("Comprobar cabezales (Test de inyectores)")
        self.btn_nozzle_check.clicked.connect(self.run_nozzle_check)
        gmnt_lay.addWidget(self.btn_nozzle_check)

        self.btn_clean_head = QPushButton("Limpieza de cabezal")
        self.btn_clean_head.setObjectName("btnPrimary")
        self.btn_clean_head.clicked.connect(self.run_clean_head)
        gmnt_lay.addWidget(self.btn_clean_head)

        self.btn_epson_util = QPushButton("Abrir Epson Printer Utility")
        self.btn_epson_util.clicked.connect(self.open_epson_utility)
        gmnt_lay.addWidget(self.btn_epson_util)

        self.btn_cancel_all_jobs = QPushButton("Cancelar todas las tareas de impresión")
        self.btn_cancel_all_jobs.setObjectName("btnDanger")
        self.btn_cancel_all_jobs.clicked.connect(self.cancel_all_print_jobs)
        gmnt_lay.addWidget(self.btn_cancel_all_jobs)

        self.lbl_maint_status = QLabel("Selecciona una impresora Epson para ejecutar mantenimiento.")
        self.lbl_maint_status.setWordWrap(True)
        self.lbl_maint_status.setStyleSheet(
            "background-color: #1e293b; border: 1px solid #334155; border-radius: 8px; "
            "padding: 8px; color: #cbd5e1; font-size: 12px;"
        )
        gmnt_lay.addWidget(self.lbl_maint_status)
        tm_lay.addWidget(grp_maint)
        tm_lay.addStretch()

        tabs.addTab(tab_maint, "Opciones")
        self.cmb_printer.currentTextChanged.connect(
            lambda txt: self.lbl_maint_printer.setText(f"Impresora activa: {txt or '—'}")
        )
        p_layout.addWidget(tabs)

        splitter.addWidget(panel)
        splitter.setSizes([264, 616, 360])

        self.setStatusBar(QStatusBar())
        self.rad_single.toggled.connect(self._update_step1_label)

    def _update_step1_label(self, is_single):
        if is_single:
            self.btn_step1.setText("Imprimir Documento Completo")
            self.btn_direct_step2.setEnabled(False)
        else:
            self.btn_step1.setText("1. Imprimir Páginas Impares")
            self.btn_direct_step2.setEnabled(self.total_pages > 0)

    def _load_printers(self):
        self.cmb_printer.clear()
        printers, default_p = get_printers()
        for p in printers:
            self.cmb_printer.addItem(p)
        if default_p and default_p in printers:
            self.cmb_printer.setCurrentText(default_p)
        if not printers:
            self.cmb_printer.addItem("Sin impresoras detectadas")
        self.lbl_maint_printer.setText(f"Impresora activa: {self.cmb_printer.currentText() or '—'}")

    def _run_escputil(self, flag, action_name):
        printer = self.cmb_printer.currentText()
        if not printer or "Sin impresoras" in printer:
            QMessageBox.warning(self, "Impresora", "Selecciona una impresora válida.")
            return
        try:
            cmd = ["escputil", flag, "-q", "-P", printer]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if res.returncode == 0:
                msg = res.stdout.strip() or f"Comando '{action_name}' enviado a '{printer}'."
                self.lbl_maint_status.setStyleSheet(
                    "background-color: #1e293b; border: 1px solid #10b981; border-radius: 8px; "
                    "padding: 8px; color: #34d399; font-size: 12px; font-weight: 600;"
                )
                self.lbl_maint_status.setText(msg)
                self.statusBar().showMessage(f"{action_name} enviado a {printer}.")
            else:
                err = res.stderr.strip() or res.stdout.strip() or f"Error al ejecutar {action_name}."
                self.lbl_maint_status.setStyleSheet(
                    "background-color: #1e293b; border: 1px solid #ef4444; border-radius: 8px; "
                    "padding: 8px; color: #fca5a5; font-size: 12px;"
                )
                self.lbl_maint_status.setText(err)
        except Exception as exc:
            QMessageBox.critical(self, action_name, str(exc))

    def run_nozzle_check(self):
        self._run_escputil("-n", "Comprobar cabezales")

    def run_clean_head(self):
        printer = self.cmb_printer.currentText()
        if not printer or "Sin impresoras" in printer:
            QMessageBox.warning(self, "Impresora", "Selecciona una impresora válida.")
            return
        resp = QMessageBox.question(
            self,
            "Limpieza de cabezal",
            f"¿Enviar orden de limpieza de cabezal a '{printer}'?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if resp == QMessageBox.Yes:
            self._run_escputil("-c", "Limpieza de cabezal")

    def open_epson_utility(self):
        try:
            subprocess.Popen(["epson-printer-utility"])
        except Exception as exc:
            QMessageBox.warning(self, "Epson Printer Utility", f"No se pudo abrir: {exc}")

    def choose_pdf(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Seleccionar archivo PDF", os.path.expanduser("~"), "Archivos PDF (*.pdf)"
        )
        if path:
            self.open_pdf(path)

    def open_pdf(self, path):
        try:
            reader = PdfReader(path)
            if reader.is_encrypted:
                QMessageBox.warning(self, "PDF Protegido", "El PDF está protegido con contraseña.")
                return
            self.pdf_path = path
            self.reader = reader
            self.total_pages = len(reader.pages)
            self.current_page = 1
            self.page_cache.clear()
            self.cancel_duplex()
            self._fit_zoom_to_height()

            fname = os.path.basename(path)
            self.setWindowTitle(f"{fname} — PDF Duplex Print")
            self.lbl_doc_info.setText(f"Archivo: {fname}\nTotal de páginas: {self.total_pages}")
            self.txt_range.setText(f"1-{self.total_pages}")
            self.btn_step1.setEnabled(self.total_pages > 0)
            self.btn_direct_step2.setEnabled(self.total_pages > 0 and not self.rad_single.isChecked())
            self.btn_print_current.setEnabled(self.total_pages > 0)
            self.btn_close_pdf.setEnabled(True)
            self.btn_reload_pdf.setEnabled(True)
            self._populate_thumbnails()
            self._render_current_page()
            self.statusBar().showMessage(f"Cargado: {path} ({self.total_pages} páginas)")
        except Exception as exc:
            QMessageBox.critical(self, "Error al abrir PDF", str(exc))

    def reload_pdf(self):
        if not self.pdf_path or not os.path.isfile(self.pdf_path):
            QMessageBox.warning(self, "Recargar PDF", "El archivo ya no existe en el disco.")
            return
        prev_page = self.current_page
        self.open_pdf(self.pdf_path)
        if 1 <= prev_page <= self.total_pages and prev_page != self.current_page:
            self.current_page = prev_page
            self._render_current_page()
        self.statusBar().showMessage(f"Recargado desde disco: {os.path.basename(self.pdf_path)} ({self.total_pages} páginas)")

    def _clear_thumbnails(self):
        if self.thumb_worker and self.thumb_worker.isRunning():
            self.thumb_worker.cancel()
            self.thumb_worker.wait(500)
        self.thumb_worker = None
        self.thumb_buttons.clear()
        while self.thumb_grid.count():
            item = self.thumb_grid.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def _populate_thumbnails(self):
        self._clear_thumbnails()
        for page_num in range(1, self.total_pages + 1):
            btn = QToolButton()
            btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            btn.setText(f"Pág. {page_num}")
            btn.setIconSize(QSize(92, 124))
            btn.setFixedSize(108, 152)
            btn.installEventFilter(self)
            btn.clicked.connect(lambda _chk=False, p=page_num: self.go_to_page(p))
            row = (page_num - 1) // 2
            col = (page_num - 1) % 2
            self.thumb_grid.addWidget(btn, row, col)
            self.thumb_buttons[page_num] = btn

        self._highlight_current_thumbnail()
        self.thumb_worker = ThumbnailWorker(self.pdf_path, self.total_pages)
        self.thumb_worker.thumb_ready.connect(self._on_thumb_ready)
        self.thumb_worker.start()

    def _on_thumb_ready(self, page_num, pixmap):
        btn = self.thumb_buttons.get(page_num)
        if btn:
            scaled = pixmap.scaled(92, 124, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            btn.setIcon(QIcon(scaled))

    def _highlight_current_thumbnail(self):
        for p_num, btn in self.thumb_buttons.items():
            if p_num == self.current_page:
                btn.setStyleSheet(
                    "QToolButton { background-color: #1e3a8a; color: #ffffff; "
                    "border: 2px solid #3b82f6; border-radius: 6px; padding: 4px; font-weight: 700; }"
                )
                self.thumb_scroll.ensureWidgetVisible(btn, 10, 10)
            else:
                btn.setStyleSheet(
                    "QToolButton { background-color: #1e293b; color: #cbd5e1; "
                    "border: 1px solid #334155; border-radius: 6px; padding: 4px; font-weight: 600; }"
                    "QToolButton:hover { background-color: #334155; }"
                )

    def go_to_page(self, page_num):
        if 1 <= page_num <= self.total_pages and page_num != self.current_page:
            self.current_page = page_num
            self._render_current_page()

    def close_pdf(self):
        self._clear_thumbnails()
        for w in list(self.active_workers):
            if w.isRunning():
                w.wait(500)
        self.cancel_duplex()
        self.pdf_path = None
        self.reader = None
        self.total_pages = 0
        self.current_page = 1
        self.page_cache.clear()

        self.setWindowTitle("PDF Duplex Print — Visor e Impresión Doble Cara")
        self.lbl_doc_info.setText("Ningún documento cargado")
        self.lbl_page.setText("Página 0 / 0")
        self.txt_range.clear()
        self.rad_all.setChecked(True)
        self.btn_prev.setEnabled(False)
        self.btn_next.setEnabled(False)
        self.btn_step1.setEnabled(False)
        self.btn_direct_step2.setEnabled(False)
        self.btn_print_current.setEnabled(False)
        self.btn_close_pdf.setEnabled(False)
        self.btn_reload_pdf.setEnabled(False)

        self.page_label.clear()
        self.page_label.setText("Abre o arrastra aquí un archivo PDF para previsualizarlo e imprimirlo.")
        self.statusBar().showMessage("Documento cerrado.")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf"):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf"):
                self.open_pdf(url.toLocalFile())
                event.acceptProposedAction()
                return
        event.ignore()

    def closeEvent(self, event):
        self._clear_thumbnails()
        self.cancel_duplex()
        for w in list(self.active_workers):
            if w.isRunning():
                w.wait(500)
        event.accept()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.addAction(self.act_toggle_tb)
        menu.exec_(event.globalPos())

    def _handle_nav_key(self, key, modifiers=Qt.NoModifier):
        if self.total_pages == 0:
            return False
        ctrl = bool(modifiers & Qt.ControlModifier)
        if key == Qt.Key_PageUp:
            step = 2 if ctrl else 1
            self.go_to_page(max(1, self.current_page - step))
            return True
        if key == Qt.Key_PageDown:
            step = 2 if ctrl else 1
            self.go_to_page(min(self.total_pages, self.current_page + step))
            return True
        if key == Qt.Key_Left:
            self.go_to_page(self.current_page - 1)
            return True
        if key == Qt.Key_Right:
            self.go_to_page(self.current_page + 1)
            return True
        if key == Qt.Key_Up:
            if self.current_page > 2:
                self.go_to_page(self.current_page - 2)
            return True
        if key == Qt.Key_Down:
            if self.current_page + 2 <= self.total_pages:
                self.go_to_page(self.current_page + 2)
            elif self.current_page < self.total_pages:
                self.go_to_page(self.total_pages)
            return True
        if key == Qt.Key_Home:
            self.go_to_page(1)
            return True
        if key == Qt.Key_F and not (modifiers & (Qt.ControlModifier | Qt.AltModifier)):
            self._fit_zoom_to_height()
            self._render_current_page()
            return True
        if key == Qt.Key_W and not (modifiers & (Qt.ControlModifier | Qt.AltModifier)):
            self._fit_zoom_to_width()
            self._render_current_page()
            return True
        if key == Qt.Key_End:
            self.go_to_page(self.total_pages)
            return True
        return False

    def keyPressEvent(self, event):
        fw = self.focusWidget()
        if not isinstance(fw, (QLineEdit, QSpinBox, QComboBox)):
            if self._handle_nav_key(event.key(), event.modifiers()):
                event.accept()
                return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress:
            if obj in (self.thumb_scroll, self.scroll, self.scroll.viewport(), self.page_label) or obj in self.thumb_buttons.values():
                if self._handle_nav_key(event.key(), event.modifiers()):
                    event.accept()
                    return True
        if event.type() == QEvent.Wheel and obj in (self.scroll.viewport(), self.page_label):
            mods = event.modifiers()
            if mods & Qt.ControlModifier:
                delta = event.angleDelta().y()
                if delta > 0:
                    self.change_zoom(10)
                elif delta < 0:
                    self.change_zoom(-10)
                event.accept()
                return True
            if mods & Qt.ShiftModifier:
                delta = event.angleDelta().y() or event.angleDelta().x()
                if delta > 0:
                    self.prev_page()
                elif delta < 0:
                    self.next_page()
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def _fit_zoom_to_height(self):
        if not self.reader or self.total_pages == 0:
            return
        page = self.reader.pages[self.current_page - 1]
        rot = int(page.get("/Rotate", 0) or 0) % 360
        if rot in (90, 270):
            pt_h = float(page.mediabox.width)
        else:
            pt_h = float(page.mediabox.height)
        if pt_h <= 0:
            return
        avail_h = max(240, self.scroll.viewport().height() - 24)
        fit_dpi = avail_h / (pt_h / 72.0)
        self.zoom_pct = max(10, min(300, int(round((fit_dpi / 140) * 100))))
        self.zoom_dpi = max(14, int(round(140 * self.zoom_pct / 100)))
        self.lbl_zoom.setText(f"{self.zoom_pct}%")

    def _fit_zoom_to_width(self):
        if not self.reader or self.total_pages == 0:
            return
        page = self.reader.pages[self.current_page - 1]
        rot = int(page.get("/Rotate", 0) or 0) % 360
        if rot in (90, 270):
            pt_w = float(page.mediabox.height)
        else:
            pt_w = float(page.mediabox.width)
        if pt_w <= 0:
            return
        avail_w = max(240, self.scroll.viewport().width() - 24)
        fit_dpi = avail_w / (pt_w / 72.0)
        self.zoom_pct = max(10, min(300, int(round((fit_dpi / 140) * 100))))
        self.zoom_dpi = max(14, int(round(140 * self.zoom_pct / 100)))
        self.lbl_zoom.setText(f"{self.zoom_pct}%")

    def _render_current_page(self):
        if not self.pdf_path or self.total_pages == 0:
            return
        self.lbl_page.setText(f"Página {self.current_page} / {self.total_pages}")
        self.btn_prev.setEnabled(self.current_page > 1)
        self.btn_next.setEnabled(self.current_page < self.total_pages)
        self._highlight_current_thumbnail()

        key = (self.current_page, self.zoom_dpi)
        if key in self.page_cache:
            self.page_label.setPixmap(self.page_cache[key])
            return

        self.page_label.setText(f"Renderizando página {self.current_page}...")
        worker = RenderWorker(self.pdf_path, self.current_page, self.zoom_dpi)
        worker.rendered.connect(self._on_rendered)
        worker.failed.connect(lambda err: self.page_label.setText(f"Error: {err}"))
        worker.finished.connect(lambda w=worker: self.active_workers.remove(w) if w in self.active_workers else None)
        self.active_workers.append(worker)
        worker.start()

    def _on_rendered(self, page_num, dpi, pixmap):
        self.page_cache[(page_num, dpi)] = pixmap
        if page_num == self.current_page and dpi == self.zoom_dpi:
            self.page_label.setPixmap(pixmap)

    def prev_page(self):
        if self.current_page > 1:
            self.current_page -= 1
            self._render_current_page()

    def next_page(self):
        if self.current_page < self.total_pages:
            self.current_page += 1
            self._render_current_page()

    def change_zoom(self, delta_pct):
        new_pct = max(10, min(300, self.zoom_pct + delta_pct))
        if new_pct != self.zoom_pct:
            self.zoom_pct = new_pct
            self.zoom_dpi = max(14, int(round(140 * self.zoom_pct / 100)))
            self.lbl_zoom.setText(f"{self.zoom_pct}%")
            self._render_current_page()

    def _send_to_lp(self, pdf_file, printer, copies, job_title):
        cmd = ["lp", "-d", printer, "-n", str(copies), "-t", job_title]
        if self.chk_fit_to_page.isChecked():
            cmd.extend(["-o", "fit-to-page"])
        cmd.append(pdf_file)
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "Falló el comando lp al enviar a imprimir.")
        return res.stdout.strip()

    def _build_even_pdf(self, selected, reverse=None):
        """Genera el PDF temporal para la 2ª pasada (pares) respetando el orden y página en blanco."""
        odd_indices = selected[0::2]
        even_list = list(selected[1::2])
        if not even_list:
            return None, []

        if reverse is None:
            reverse = self.rad_face_down.isChecked()

        writer_even = PdfWriter()
        even_pages = [self.reader.pages[i] for i in even_list]

        has_trailing_blank = len(odd_indices) > len(even_list)
        blank_dims = None
        if has_trailing_blank:
            ref_page = self.reader.pages[odd_indices[-1]]
            blank_dims = (float(ref_page.mediabox.width), float(ref_page.mediabox.height))

        order_labels = [str(i + 1) for i in even_list]
        if reverse:
            if blank_dims:
                writer_even.add_blank_page(width=blank_dims[0], height=blank_dims[1])
            for p in reversed(even_pages):
                writer_even.add_page(p)
            order_labels = (["Blanco"] if blank_dims else []) + list(reversed(order_labels))
        else:
            for p in even_pages:
                writer_even.add_page(p)
            if blank_dims:
                writer_even.add_blank_page(width=blank_dims[0], height=blank_dims[1])
            if blank_dims:
                order_labels.append("Blanco")

        fd2, even_tmp = tempfile.mkstemp(prefix="duplex_even_", suffix=".pdf")
        os.close(fd2)
        with open(even_tmp, "wb") as f:
            writer_even.write(f)
        return even_tmp, order_labels

    def print_step2_direct(self):
        if not self.reader:
            return
        printer = self.cmb_printer.currentText()
        if not printer or "Sin impresoras" in printer:
            QMessageBox.warning(self, "Impresora", "Selecciona una impresora válida.")
            return
        try:
            if self.rad_all.isChecked():
                selected = list(range(self.total_pages))
            else:
                selected = parse_page_range(self.txt_range.text(), self.total_pages)
        except ValueError as err:
            QMessageBox.warning(self, "Rango de páginas", str(err))
            return

        even_list = list(selected[1::2])
        if not even_list:
            QMessageBox.information(self, "Sin páginas pares", "El rango seleccionado solo tiene 1 página impar.")
            return

        use_reverse = self.chk_invert_direct_step2.isChecked()

        def fmt(lbls):
            return ", ".join(lbls[:8]) + (f"... ({len(lbls)} caras)" if len(lbls) > 8 else "")

        try:
            even_tmp, order_labels = self._build_even_pdf(selected, reverse=use_reverse)
            out = self._send_to_lp(even_tmp, printer, self.spn_copies.value(), "PDF_Pasada2_Pares_Directo")
            self.lbl_step_info.setStyleSheet("color: #34d399; font-size: 12.5px; font-weight: 600;")
            self.lbl_step_info.setText(
                f"2ª pasada directa enviada a '{printer}' ({len(even_list)} pares).\n"
                f"Orden enviado: [{fmt(order_labels)}]\n{out}"
            )
            self.statusBar().showMessage(f"2ª pasada directa enviada a {printer}.")
        except Exception as exc:
            QMessageBox.critical(self, "Error en 2ª pasada directa", str(exc))

    def print_current_page(self):
        if not self.reader or self.total_pages == 0:
            return
        printer = self.cmb_printer.currentText()
        if not printer or "Sin impresoras" in printer:
            QMessageBox.warning(self, "Impresora", "Selecciona una impresora válida.")
            return
        try:
            writer = PdfWriter()
            writer.add_page(self.reader.pages[self.current_page - 1])
            fd, tmp_path = tempfile.mkstemp(prefix="duplex_page_", suffix=".pdf")
            os.close(fd)
            with open(tmp_path, "wb") as f:
                writer.write(f)
            out = self._send_to_lp(
                tmp_path,
                printer,
                self.spn_copies.value(),
                f"PDF_Pagina_{self.current_page}",
            )
            self.lbl_step_info.setStyleSheet("color: #34d399; font-size: 12.5px; font-weight: 600;")
            self.lbl_step_info.setText(
                f"Página {self.current_page} enviada a '{printer}'.\n{out}"
            )
            self.statusBar().showMessage(f"Página {self.current_page} enviada a {printer}.")
        except Exception as exc:
            QMessageBox.critical(self, "Error al imprimir página actual", str(exc))

    def start_print_step1(self):
        if not self.reader:
            return
        printer = self.cmb_printer.currentText()
        if not printer or "Sin impresoras" in printer:
            QMessageBox.warning(self, "Impresora", "Selecciona una impresora válida.")
            return

        try:
            if self.rad_all.isChecked():
                selected = list(range(self.total_pages))
            else:
                selected = parse_page_range(self.txt_range.text(), self.total_pages)
        except ValueError as err:
            QMessageBox.warning(self, "Rango de páginas", str(err))
            return

        copies = self.spn_copies.value()

        # Modo una sola cara
        if self.rad_single.isChecked():
            try:
                writer = PdfWriter()
                for idx in selected:
                    writer.add_page(self.reader.pages[idx])
                fd, tmp_path = tempfile.mkstemp(prefix="duplex_single_", suffix=".pdf")
                os.close(fd)
                with open(tmp_path, "wb") as f:
                    writer.write(f)
                out = self._send_to_lp(tmp_path, printer, copies, "PDF_Una_Cara")
                self.lbl_step_info.setText(f"✅ Enviado a '{printer}' ({len(selected)} páginas).\n{out}")
                self.statusBar().showMessage(f"Impresión enviada a {printer}")
            except Exception as exc:
                QMessageBox.critical(self, "Error al imprimir", str(exc))
            return

        # Modo doble cara manual: Pasada 1 = posiciones impares (0, 2, 4...)
        odd_indices = selected[0::2]
        even_indices = selected[1::2]

        try:
            writer_odd = PdfWriter()
            for idx in odd_indices:
                writer_odd.add_page(self.reader.pages[idx])
            fd1, odd_tmp = tempfile.mkstemp(prefix="duplex_odd_", suffix=".pdf")
            os.close(fd1)
            with open(odd_tmp, "wb") as f:
                writer_odd.write(f)

            odd_human = ", ".join(str(i + 1) for i in odd_indices[:8])
            if len(odd_indices) > 8:
                odd_human += f"... ({len(odd_indices)} hojas)"

            self._send_to_lp(odd_tmp, printer, copies, "PDF_Pasada1_Impares")

            if not even_indices:
                self.lbl_step_info.setText(
                    f"✅ Solo había 1 hoja impar ({odd_human}). Enviada a '{printer}'."
                )
                return

            # Preparar Pasada 2 (pares)
            even_tmp, order_labels = self._build_even_pdf(selected)

            self.pending_even_pdf = even_tmp
            self.pending_printer = printer
            self.pending_copies = copies
            self.pending_even_count = len(even_indices)

            self.btn_step1.setEnabled(False)
            self.btn_step2.setEnabled(True)
            self.btn_cancel_duplex.setVisible(True)
            self.lbl_step_info.setStyleSheet("color: #fde047; font-size: 12.5px; font-weight: 600;")
            self.lbl_step_info.setText(
                f"🖨️ Pasada 1 enviada a '{printer}': páginas [{odd_human}].\n\n"
                "1) Espera a que terminen de salir todas las hojas.\n"
                "2) Da la vuelta al fajo completo y vuelve a colocarlo en la bandeja.\n"
                "3) Presiona '2. Ya terminó — Imprimir Páginas Pares'."
            )
            self.statusBar().showMessage("Esperando confirmación para imprimir páginas pares...")
        except Exception as exc:
            QMessageBox.critical(self, "Error en Pasada 1", str(exc))

    def finish_print_step2(self):
        if not self.pending_even_pdf:
            return
        try:
            out = self._send_to_lp(
                self.pending_even_pdf,
                self.pending_printer,
                self.pending_copies,
                "PDF_Pasada2_Pares",
            )
            even_cnt = self.pending_even_count
            printer = self.pending_printer
            self.cancel_duplex()
            self.lbl_step_info.setStyleSheet("color: #34d399; font-size: 12.5px; font-weight: 600;")
            self.lbl_step_info.setText(
                f"✅ Pasada 2 ({even_cnt} páginas pares) enviada a '{printer}'.\n{out}"
            )
            self.statusBar().showMessage("Impresión doble cara completada.")
        except Exception as exc:
            QMessageBox.critical(self, "Error en Pasada 2", str(exc))

    def cancel_all_print_jobs(self):
        printer = self.cmb_printer.currentText()
        target_desc = f"'{printer}'" if printer and "Sin impresoras" not in printer else "todas las impresoras"
        resp = QMessageBox.question(
            self,
            "Cancelar tareas de impresión",
            f"¿Enviar a {target_desc} la orden de eliminar todas las tareas de impresión pendientes?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if resp != QMessageBox.Yes:
            return
        try:
            cmds = []
            if printer and "Sin impresoras" not in printer:
                cmds.append(["lprm", "-P", printer, "-"])
                cmds.append(["cancel", "-a", printer])
            cmds.append(["cancel", "-a"])

            errors = []
            for cmd in cmds:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
                if res.returncode != 0 and res.stderr.strip():
                    errors.append(res.stderr.strip())

            self.cancel_duplex()
            if not errors:
                msg_ok = f"Orden de eliminar tareas enviada a {target_desc}."
                self.lbl_maint_status.setStyleSheet(
                    "background-color: #1e293b; border: 1px solid #ef4444; border-radius: 8px; "
                    "padding: 8px; color: #fca5a5; font-size: 12px; font-weight: 600;"
                )
                self.lbl_maint_status.setText(msg_ok)
                self.statusBar().showMessage(f"Tareas eliminadas en {target_desc}.")
            else:
                QMessageBox.warning(self, "Cancelar tareas", "\n".join(errors))
        except Exception as exc:
            QMessageBox.critical(self, "Error al cancelar tareas", str(exc))

    def cancel_duplex(self):
        if self.pending_even_pdf and os.path.exists(self.pending_even_pdf):
            try:
                os.remove(self.pending_even_pdf)
            except OSError:
                pass
        self.pending_even_pdf = None
        self.pending_printer = None
        self.btn_step2.setEnabled(False)
        self.btn_cancel_duplex.setVisible(False)
        self.btn_step1.setEnabled(self.total_pages > 0)
        self.lbl_step_info.setStyleSheet("color: #cbd5e1; font-size: 12.5px;")
        self.lbl_step_info.setText("Listo para imprimir.")


def main():
    app = QApplication(sys.argv)
    initial_pdf = sys.argv[1] if len(sys.argv) > 1 else None
    win = PdfDuplexWindow()
    win.show()
    if initial_pdf and os.path.isfile(initial_pdf):
        win.open_pdf(initial_pdf)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

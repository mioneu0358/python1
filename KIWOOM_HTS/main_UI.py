import sys
import os
import math
import json
from datetime import datetime
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QDockWidget, QLabel, QLineEdit, QTreeWidget, QTreeWidgetItem,
    QTableWidget, QTabWidget, QComboBox, QSpinBox, QDoubleSpinBox,
    QPushButton, QStatusBar, QDialog, QGroupBox, QHeaderView, QToolBar,
    QColorDialog, QCheckBox, QMessageBox, QFrame, QGridLayout,
    QTableWidgetItem, QCompleter, QAbstractItemView, QMenu,
    QScrollArea, QInputDialog, QLayout, QSizePolicy,
    QStyledItemDelegate, QStyle
)

from PySide6.QtCore import Qt, QTimer, QStringListModel, QRectF, QPointF, QRect, QSize, QPoint
from PySide6.QtGui import QAction, QColor, QPainter, QPicture, QCursor, QPixmap, QFont
import pyqtgraph as pg
from dotenv import load_dotenv, set_key

from kiwoom_api import KiwoomRestAPI
from Workers import (
    SystemInitWorker, ChartDataWorker, KiwoomWebSocketWorker,
    HogaDataWorker, BalanceDataWorker, OrderWorker
)


# ==============================================================================
# 1. 설정 파일 경로 및 기본값 관리
# ==============================================================================
CONFIG_DIR = "config"
CHART_CONFIG_PATH = os.path.join(CONFIG_DIR, "chart_settings.json")
WATCHLIST_CONFIG_PATH = os.path.join(CONFIG_DIR, "watchlist.json")

DEFAULT_CHART_SETTINGS = {
    "sma": {
        "enabled": True,
        "lines": {
            "5": "#ff4c4c",
            "10": "#4c8cff",
            "20": "#ffcc00",
            "60": "#4cff4c",
            "120": "#ff4cff"
        }
    },
    "bb": {"enabled": False, "period": 20, "mult": 2.0, "color": "#00d4ff"},
    "vwap": {"enabled": False, "color": "#ff9900"},
    "vol_ma": {"enabled": True, "periods": [5, 20], "colors": ["#ffcc00", "#ff4cff"]},
    "macd": {"enabled": False, "fast": 12, "slow": 26, "signal": 9},
    "rsi": {"enabled": False, "period": 14, "overbought": 70, "oversold": 30},
    "stoch": {"enabled": False, "period": 12, "k": 5, "d": 5}
}


def load_chart_settings():
    """저장된 차트 지표 설정을 불러오며, 누락된 항목은 기본값으로 보완합니다."""
    if os.path.exists(CHART_CONFIG_PATH):
        try:
            with open(CHART_CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                for key, default_val in DEFAULT_CHART_SETTINGS.items():
                    if key not in data:
                        data[key] = default_val
                return data
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_CHART_SETTINGS))


def save_chart_settings(settings):
    """차트 지표 설정을 JSON 파일로 영구 저장합니다."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CHART_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=4, ensure_ascii=False)


def load_watchlist():
    """계층형 관심종목 폴더 구조를 불러오며, 구버전 포맷일 경우 자동 변환합니다."""
    if os.path.exists(WATCHLIST_CONFIG_PATH):
        try:
            with open(WATCHLIST_CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    migrated = []
                    for grp_name, stocks in data.items():
                        children = [
                            {"type": "stock", "name": s["name"], "code": s["code"]}
                            for s in stocks
                        ]
                        migrated.append({
                            "type": "folder",
                            "name": grp_name,
                            "expanded": True,
                            "children": children
                        })
                    return migrated if migrated else [
                        {"type": "folder", "name": "기본 그룹", "expanded": True, "children": []}
                    ]
                if isinstance(data, list) and data:
                    return data
        except Exception:
            pass
    return [{"type": "folder", "name": "기본 그룹", "expanded": True, "children": []}]


def save_watchlist(watchlist_tree_data):
    """계층형 관심종목 폴더 및 종목 리스트를 JSON 파일로 저장합니다."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(WATCHLIST_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(watchlist_tree_data, f, indent=4, ensure_ascii=False)


# ==============================================================================
# 2. 수치 포맷터 및 보조지표 계산 함수
# ==============================================================================
def format_volume(v):
    """거래량 수치를 가독성 높은 단위(10만 이상 K, M, B)로 변환합니다."""
    if v < 100_000:
        return f"{int(v):,}"
    if v < 1_000_000:
        return f"{v / 1_000:.1f}K"
    if v < 1_000_000_000:
        return f"{v / 1_000_000:.2f}M"
    return f"{v / 1_000_000_000:.2f}B"


def get_krx_tick_size(price):
    """KRX 국내주식 가격대별 호가 단위(틱 사이즈)를 반환합니다."""
    if price < 2_000:
        return 1
    if price < 5_000:
        return 5
    if price < 20_000:
        return 10
    if price < 50_000:
        return 50
    if price < 200_000:
        return 100
    if price < 500_000:
        return 500
    return 1_000



def calc_sma(values, period):
    """단순이동평균(SMA) 계산"""
    res = []
    for i in range(len(values)):
        if i < period - 1:
            res.append(None)
        else:
            res.append(sum(values[i - period + 1:i + 1]) / period)
    return res


def calc_ema(values, period):
    """지수이동평균(EMA) 계산"""
    res = []
    k = 2 / (period + 1)
    for i, val in enumerate(values):
        if i == 0:
            res.append(val)
        else:
            res.append(val * k + res[-1] * (1 - k))
    return res


def calc_bollinger(closes, period=20, mult=2.0):
    """볼린저 밴드(중심선, 상한선, 하한선) 계산"""
    mid, upper, lower = [], [], []
    for i in range(len(closes)):
        if i < period - 1:
            mid.append(None)
            upper.append(None)
            lower.append(None)
        else:
            window = closes[i - period + 1:i + 1]
            m = sum(window) / period
            var = sum((x - m) ** 2 for x in window) / period
            std = math.sqrt(var)
            mid.append(m)
            upper.append(m + mult * std)
            lower.append(m - mult * std)
    return mid, upper, lower


def calc_vwap(highs, lows, closes, vols):
    """거래량가중평균가(VWAP) 계산"""
    res = []
    cum_pv, cum_v = 0.0, 0.0
    for h, l, c, v in zip(highs, lows, closes, vols):
        typical = (h + l + c) / 3.0
        cum_pv += typical * v
        cum_v += v
        res.append(cum_pv / cum_v if cum_v > 0 else c)
    return res


def calc_macd(closes, fast=12, slow=26, signal=9):
    """MACD선, 시그널선, 히스토그램 계산"""
    if not closes:
        return [], [], []
    ema_fast = calc_ema(closes, fast)
    ema_slow = calc_ema(closes, slow)
    macd_line = [f - s for f, s in zip(ema_fast, ema_slow)]
    signal_line = calc_ema(macd_line, signal)
    hist = [m - s for m, s in zip(macd_line, signal_line)]
    return macd_line, signal_line, hist


def calc_rsi(closes, period=14):
    """상대강도지수(RSI, Wilder 평활 방식) 계산"""
    if len(closes) < period + 1:
        return [None] * len(closes)
    res = [None] * period
    gains, losses = [], []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0))
        losses.append(abs(min(diff, 0)))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    rs = avg_gain / avg_loss if avg_loss != 0 else 100
    res.append(100 - (100 / (1 + rs)))

    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        g = max(diff, 0)
        l = abs(min(diff, 0))
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
        rs = avg_gain / avg_loss if avg_loss != 0 else 100
        res.append(100 - (100 / (1 + rs)))
    return res


def calc_stochastic_slow(highs, lows, closes, period=12, k_period=5, d_period=5):
    """스토캐스틱 Slow(%K, %D) 계산"""
    fast_k = []
    for i in range(len(closes)):
        if i < period - 1:
            fast_k.append(50.0)
        else:
            hh = max(highs[i - period + 1:i + 1])
            ll = min(lows[i - period + 1:i + 1])
            fast_k.append(((closes[i] - ll) / (hh - ll) * 100) if hh != ll else 50.0)
    slow_k = calc_sma(fast_k, k_period)
    slow_k_clean = [v if v is not None else 50.0 for v in slow_k]
    slow_d = calc_sma(slow_k_clean, d_period)
    return slow_k, slow_d


# ==============================================================================
# 3. 공통 다이얼로그 및 UI 컴포넌트
# ==============================================================================
class LoginDialog(QDialog):
    """키움 REST API 인증 토큰 발급 및 .env 키 저장 로그인 창"""

    def __init__(self, api_handler):
        super().__init__()
        self.api = api_handler
        self.setWindowTitle("HTS API 로그인")
        self.resize(350, 200)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("APP KEY:"))
        self.key_input = QLineEdit()
        layout.addWidget(self.key_input)

        layout.addWidget(QLabel("APP SECRET:"))
        self.secret_input = QLineEdit()
        self.secret_input.setEchoMode(QLineEdit.Password)
        layout.addWidget(self.secret_input)

        self.remember_cb = QCheckBox("Key 기억하기")
        layout.addWidget(self.remember_cb)

        self.login_btn = QPushButton("로그인 (토큰 발급)")
        self.login_btn.clicked.connect(self.attempt_login)
        layout.addWidget(self.login_btn)

        self.load_env()

    def load_env(self):
        load_dotenv()
        appkey = os.getenv("APPKEY", "")
        secret = os.getenv("APPSECRET", "")
        if appkey and secret:
            self.key_input.setText(appkey)
            self.secret_input.setText(secret)
            self.remember_cb.setChecked(True)

    def attempt_login(self):
        appkey = self.key_input.text().strip()
        secret = self.secret_input.text().strip()

        if not appkey or not secret:
            QMessageBox.warning(self, "입력 오류", "APP KEY와 SECRET KEY를 모두 입력해주세요.")
            return

        if self.remember_cb.isChecked():
            env_file = ".env"
            if not os.path.exists(env_file):
                open(env_file, "w").close()
            set_key(env_file, "APPKEY", appkey)
            set_key(env_file, "APPSECRET", secret)

        self.api.app_key = appkey
        self.api.app_secret = secret

        self.login_btn.setText("토큰 발급 요청 중...")
        self.login_btn.setEnabled(False)

        success, msg = self.api.issue_token()
        if success:
            self.accept()
        else:
            QMessageBox.critical(self, "인증 실패", f"토큰 발급에 실패했습니다.\n{msg}")
            self.login_btn.setText("로그인 (토큰 발급)")
            self.login_btn.setEnabled(True)


class AlgoSettingsDialog(QDialog):
    """자동매매 알고리즘 및 접속 서버 설정 팝업창"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("알고리즘 및 서버 설정")
        self.resize(450, 200)
        layout = QVBoxLayout(self)

        server_group = QGroupBox("매매 서버 접속 설정")
        server_layout = QHBoxLayout()

        server_layout.addWidget(QLabel("서버 위치:"))
        self.server_combo = QComboBox()
        self.server_combo.addItems(["메인 서버", "서브 서버 A", "서브 서버 B"])
        self.server_combo.setEditable(False)
        server_layout.addWidget(self.server_combo)

        server_layout.addWidget(QLabel("서버 번호:"))
        self.server_spinbox = QSpinBox()
        self.server_spinbox.setRange(1, 99)
        server_layout.addWidget(self.server_spinbox)

        server_group.setLayout(server_layout)
        layout.addWidget(server_group)

        algo_group = QGroupBox("매매 로직")
        algo_layout = QHBoxLayout()

        self.algo_combo = QComboBox()
        self.algo_combo.addItems(["볼린저밴드 돌파", "이동평균 크로스오버", "VWAP 스캘핑"])
        self.algo_combo.setEditable(False)
        algo_layout.addWidget(self.algo_combo)

        edit_logic_btn = QPushButton("⚙️ 로직 상세 설정")
        algo_layout.addWidget(edit_logic_btn)

        start_btn = QPushButton("자동매매 시작")
        start_btn.setStyleSheet("background-color: #2b5797; color: white; font-weight: bold;")
        algo_layout.addWidget(start_btn)

        algo_group.setLayout(algo_layout)
        layout.addWidget(algo_group)


class BalanceDialog(QDialog):
    """계좌 잔고, 예수금, 실현손익 및 보유 종목 현황을 조회하는 독립 팝업창"""

    def __init__(self, parent, api_handler):
        super().__init__(parent)
        self.api = api_handler
        self.setWindowTitle("내 잔고 및 평가 현황")
        self.resize(800, 400)

        self.layout = QVBoxLayout(self)

        self.status_label = QLabel("데이터를 불러오는 중입니다...")
        self.status_label.setStyleSheet("color: #ff9900; font-weight: bold;")
        self.layout.addWidget(self.status_label)

        # 상단 요약 그리드
        summary_widget = QWidget()
        summary_widget.setStyleSheet("background-color: #555555; border: none;")
        summary_grid = QGridLayout(summary_widget)
        summary_grid.setSpacing(1)
        summary_grid.setContentsMargins(1, 1, 1, 1)

        def create_grid_label(text, is_title=False):
            lbl = QLabel(text)
            if is_title:
                lbl.setStyleSheet("background-color: #2d2d30; color: #d4d4d4; padding: 5px; font-weight: bold;")
                lbl.setAlignment(Qt.AlignCenter)
            else:
                lbl.setStyleSheet("background-color: #1e1e1e; color: #ffffff; padding: 5px;")
                lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            return lbl

        summary_grid.addWidget(create_grid_label("총 손익", True), 0, 0)
        self.lbl_total_pl = create_grid_label("0원 (0.00%)")
        summary_grid.addWidget(self.lbl_total_pl, 0, 1)

        summary_grid.addWidget(create_grid_label("예수금", True), 0, 2)
        self.lbl_deposit = create_grid_label("0원")
        summary_grid.addWidget(self.lbl_deposit, 0, 3)

        summary_grid.addWidget(create_grid_label("총 매입", True), 1, 0)
        self.lbl_total_buy = create_grid_label("0원")
        summary_grid.addWidget(self.lbl_total_buy, 1, 1)

        summary_grid.addWidget(create_grid_label("총 평가", True), 1, 2)
        self.lbl_total_eval = create_grid_label("0원")
        summary_grid.addWidget(self.lbl_total_eval, 1, 3)

        summary_grid.addWidget(create_grid_label("실현손익", True), 2, 0)
        self.lbl_realized_pl = create_grid_label("0원")
        summary_grid.addWidget(self.lbl_realized_pl, 2, 1)

        summary_grid.addWidget(create_grid_label("D+2 추정금", True), 2, 2)
        self.lbl_d2_deposit = create_grid_label("0원")
        summary_grid.addWidget(self.lbl_d2_deposit, 2, 3)

        self.layout.addWidget(summary_widget)

        # 하단 보유 종목 테이블
        self.balance_table = QTableWidget(0, 6)
        self.balance_table.setHorizontalHeaderLabels([
            "종목명", "매입가/현재가", "보유수량", "평가손익(수익률)", "매입/평가금액", "수수료/세금"
        ])
        self.balance_table.setShowGrid(True)
        self.balance_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.balance_table.setSelectionBehavior(QAbstractItemView.SelectRows)

        self.balance_table.setStyleSheet("""
            QTableWidget { gridline-color: #555555; border: 1px solid #555555; background-color: #1e1e1e; color: #ffffff; }
            QHeaderView::section { background-color: #2d2d30; color: #d4d4d4; border: 1px solid #555555; padding: 4px; font-weight: bold; }
            QTableWidget::item { border-right: 1px solid #333333; border-bottom: 1px solid #333333; padding: 4px; }
        """)
        self.balance_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.layout.addWidget(self.balance_table)

        self.fetch_balance_data()

    def fetch_balance_data(self):
        self.worker = BalanceDataWorker(self.api)
        self.worker.finished.connect(self.update_ui)
        self.worker.start()

    def get_color_by_value(self, value):
        try:
            val = float(value)
            if val > 0:
                return QColor("#ff4c4c")
            if val < 0:
                return QColor("#4c8cff")
            return QColor("#ffffff")
        except ValueError:
            return QColor("#ffffff")

    def update_ui(self, success, data):
        if not success:
            self.status_label.setText(f"데이터 조회 실패: {data.get('return_msg', '알 수 없는 오류')}")
            return

        self.status_label.setText("잔고 및 평가 현황 갱신 완료")

        tot_pl = int(data.get("tot_evlt_pl", 0))
        tot_rt = float(data.get("tot_prft_rt", 0.0))
        tot_buy = int(data.get("tot_pur_amt", 0))
        tot_eval = int(data.get("tot_evlt_amt", 0))
        deposit = int(data.get("prsm_dpst_aset_amt", 0))
        realized_pl = int(data.get("rlzt_pl", 0))

        self.lbl_total_buy.setText(f"{tot_buy:,}원")
        self.lbl_total_eval.setText(f"{tot_eval:,}원")
        self.lbl_deposit.setText(f"{deposit:,}원")
        self.lbl_d2_deposit.setText(f"{deposit:,}원")

        self.lbl_total_pl.setText(f"{tot_pl:,}원 ({tot_rt}%)")
        self.lbl_total_pl.setStyleSheet(
            f"background-color: #1e1e1e; color: {self.get_color_by_value(tot_pl).name()}; padding: 5px;"
        )

        self.lbl_realized_pl.setText(f"{realized_pl:,}원")
        self.lbl_realized_pl.setStyleSheet(
            f"background-color: #1e1e1e; color: {self.get_color_by_value(realized_pl).name()}; padding: 5px;"
        )

        stock_list = data.get("acnt_evlt_remn_indv_tot", [])
        self.balance_table.setRowCount(len(stock_list))

        for row, stock in enumerate(stock_list):
            stk_nm = stock.get("stk_nm", "")
            pur_pric = int(stock.get("pur_pric", 0))
            cur_prc = int(stock.get("cur_prc", 0))
            qty = int(stock.get("rmnd_qty", 0))
            evltv_prft = int(stock.get("evltv_prft", 0))
            prft_rt = float(stock.get("prft_rt", 0.0))
            pur_amt = int(stock.get("pur_amt", 0))
            evlt_amt = int(stock.get("evlt_amt", 0))
            sum_cmsn = int(stock.get("sum_cmsn", 0))
            tax = int(stock.get("tax", 0))

            items = [
                QTableWidgetItem(stk_nm),
                QTableWidgetItem(f"{pur_pric:,} / {cur_prc:,}"),
                QTableWidgetItem(f"{qty:,}"),
                QTableWidgetItem(f"{evltv_prft:,} ({prft_rt}%)"),
                QTableWidgetItem(f"{pur_amt:,} / {evlt_amt:,}"),
                QTableWidgetItem(f"{sum_cmsn:,} / {tax:,}")
            ]
            items[3].setForeground(self.get_color_by_value(evltv_prft))

            for col, item in enumerate(items):
                item.setTextAlignment(
                    Qt.AlignCenter if col == 0 else (Qt.AlignRight | Qt.AlignVCenter)
                )
                self.balance_table.setItem(row, col, item)


class CollapsibleBox(QWidget):
    """체크박스(활성화 여부)와 접이식 본문을 갖춘 아코디언 위젯"""

    def __init__(self, title="", checked=False, parent=None):
        super().__init__(parent)
        header = QWidget()
        header.setStyleSheet("background-color: #333333; border: 1px solid #555;")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(6, 4, 6, 4)

        self.checkbox = QCheckBox()
        self.checkbox.setChecked(checked)
        self.toggle_button = QPushButton(f"{title}  ▼")
        self.toggle_button.setStyleSheet(
            "text-align: left; border: none; font-weight: bold; color: white; background: transparent;"
        )
        self.toggle_button.clicked.connect(self.on_toggle)

        h_layout.addWidget(self.checkbox)
        h_layout.addWidget(self.toggle_button, stretch=1)

        self.content_area = QWidget()
        self.content_layout = QVBoxLayout(self.content_area)
        self.content_layout.setContentsMargins(10, 8, 10, 8)

        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(header)
        layout.addWidget(self.content_area)

        self.is_collapsed = True
        self.content_area.setVisible(False)
        self.title = title

    def on_toggle(self):
        self.is_collapsed = not self.is_collapsed
        self.content_area.setVisible(not self.is_collapsed)
        arrow = "▲" if not self.is_collapsed else "▼"
        self.toggle_button.setText(f"{self.title}  {arrow}")


class IndicatorSettingsDialog(QDialog):
    """7종 보조지표의 활성화, 기간, 색상 등을 설정하고 config/chart_settings.json에 저장하는 팝업"""

    def __init__(self, parent_tab):
        super().__init__(parent_tab)
        self.parent_tab = parent_tab
        self.cfg = json.loads(json.dumps(parent_tab.indicator_settings))
        self.setWindowTitle("차트 지표 상세 설정")
        self.resize(420, 560)
        self.setStyleSheet("background-color: #1e1e1e; color: white;")

        main_layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_content = QWidget()
        self.scroll_layout = QVBoxLayout(scroll_content)
        self.scroll_layout.setAlignment(Qt.AlignTop)

        # 1. 이동평균선
        self.sma_box = CollapsibleBox("이동평균선 (SMA)", self.cfg["sma"]["enabled"])
        self.sma_rows_layout = QVBoxLayout()
        self.sma_box.content_layout.addLayout(self.sma_rows_layout)
        for p, c in self.cfg["sma"]["lines"].items():
            self.add_sma_row(p, c)
        add_sma_btn = QPushButton("+ 선 추가하기")
        add_sma_btn.setStyleSheet("background-color: #2b5797; padding: 5px;")
        add_sma_btn.clicked.connect(lambda: self.add_sma_row("", "#ffffff"))
        self.sma_box.content_layout.addWidget(add_sma_btn)

        # 2. 볼린저 밴드
        self.bb_box = CollapsibleBox("볼린저 밴드 (Bollinger Bands)", self.cfg["bb"]["enabled"])
        bb_grid = QGridLayout()
        self.bb_period = QSpinBox()
        self.bb_period.setRange(2, 200)
        self.bb_period.setValue(self.cfg["bb"]["period"])
        self.bb_mult = QLineEdit(str(self.cfg["bb"]["mult"]))
        self.bb_color_btn = self._make_color_btn(self.cfg["bb"]["color"])
        bb_grid.addWidget(QLabel("기간:"), 0, 0)
        bb_grid.addWidget(self.bb_period, 0, 1)
        bb_grid.addWidget(QLabel("승수:"), 0, 2)
        bb_grid.addWidget(self.bb_mult, 0, 3)
        bb_grid.addWidget(QLabel("색상:"), 1, 0)
        bb_grid.addWidget(self.bb_color_btn, 1, 1)
        self.bb_box.content_layout.addLayout(bb_grid)

        # 3. VWAP
        self.vwap_box = CollapsibleBox("VWAP (거래량가중평균가)", self.cfg["vwap"]["enabled"])
        vwap_row = QHBoxLayout()
        self.vwap_color_btn = self._make_color_btn(self.cfg["vwap"]["color"])
        vwap_row.addWidget(QLabel("선 색상:"))
        vwap_row.addWidget(self.vwap_color_btn)
        self.vwap_box.content_layout.addLayout(vwap_row)

        # 4. 거래량 이평선
        self.vol_ma_box = CollapsibleBox("거래량 이평선 (5 / 20)", self.cfg["vol_ma"]["enabled"])
        self.vol_ma_box.content_layout.addWidget(
            QLabel("거래량 차트 위에 5봉(노랑), 20봉(보라) 이동평균선 표시")
        )

        # 5. MACD
        self.macd_box = CollapsibleBox("MACD (하단 차트)", self.cfg["macd"]["enabled"])
        macd_grid = QGridLayout()
        self.macd_fast = QSpinBox()
        self.macd_fast.setRange(2, 100)
        self.macd_fast.setValue(self.cfg["macd"]["fast"])
        self.macd_slow = QSpinBox()
        self.macd_slow.setRange(2, 200)
        self.macd_slow.setValue(self.cfg["macd"]["slow"])
        self.macd_sig = QSpinBox()
        self.macd_sig.setRange(2, 100)
        self.macd_sig.setValue(self.cfg["macd"]["signal"])
        macd_grid.addWidget(QLabel("단기:"), 0, 0)
        macd_grid.addWidget(self.macd_fast, 0, 1)
        macd_grid.addWidget(QLabel("장기:"), 0, 2)
        macd_grid.addWidget(self.macd_slow, 0, 3)
        macd_grid.addWidget(QLabel("시그널:"), 1, 0)
        macd_grid.addWidget(self.macd_sig, 1, 1)
        self.macd_box.content_layout.addLayout(macd_grid)

        # 6. RSI
        self.rsi_box = CollapsibleBox("RSI (하단 차트)", self.cfg["rsi"]["enabled"])
        rsi_grid = QGridLayout()
        self.rsi_period = QSpinBox()
        self.rsi_period.setRange(2, 100)
        self.rsi_period.setValue(self.cfg["rsi"]["period"])
        self.rsi_ob = QSpinBox()
        self.rsi_ob.setRange(50, 95)
        self.rsi_ob.setValue(self.cfg["rsi"]["overbought"])
        self.rsi_os = QSpinBox()
        self.rsi_os.setRange(5, 50)
        self.rsi_os.setValue(self.cfg["rsi"]["oversold"])
        rsi_grid.addWidget(QLabel("기간:"), 0, 0)
        rsi_grid.addWidget(self.rsi_period, 0, 1)
        rsi_grid.addWidget(QLabel("과매수:"), 1, 0)
        rsi_grid.addWidget(self.rsi_ob, 1, 1)
        rsi_grid.addWidget(QLabel("과매도:"), 1, 2)
        rsi_grid.addWidget(self.rsi_os, 1, 3)
        self.rsi_box.content_layout.addLayout(rsi_grid)

        # 7. 스토캐스틱 Slow
        self.stoch_box = CollapsibleBox("스토캐스틱 Slow (하단 차트)", self.cfg["stoch"]["enabled"])
        st_grid = QGridLayout()
        self.st_p = QSpinBox()
        self.st_p.setRange(2, 100)
        self.st_p.setValue(self.cfg["stoch"]["period"])
        self.st_k = QSpinBox()
        self.st_k.setRange(2, 50)
        self.st_k.setValue(self.cfg["stoch"]["k"])
        self.st_d = QSpinBox()
        self.st_d.setRange(2, 50)
        self.st_d.setValue(self.cfg["stoch"]["d"])
        st_grid.addWidget(QLabel("기간:"), 0, 0)
        st_grid.addWidget(self.st_p, 0, 1)
        st_grid.addWidget(QLabel("%K:"), 0, 2)
        st_grid.addWidget(self.st_k, 0, 3)
        st_grid.addWidget(QLabel("%D:"), 1, 0)
        st_grid.addWidget(self.st_d, 1, 1)
        self.stoch_box.content_layout.addLayout(st_grid)

        for box in [
            self.sma_box, self.bb_box, self.vwap_box, self.vol_ma_box,
            self.macd_box, self.rsi_box, self.stoch_box
        ]:
            self.scroll_layout.addWidget(box)

        scroll.setWidget(scroll_content)
        main_layout.addWidget(scroll)

        btn_layout = QHBoxLayout()
        save_btn = QPushButton("설정 저장")
        save_btn.setStyleSheet("background-color: #2b5797; font-weight: bold; padding: 10px;")
        save_btn.clicked.connect(self.save_settings)
        cancel_btn = QPushButton("설정 취소")
        cancel_btn.setStyleSheet("background-color: #555555; padding: 10px;")
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(save_btn)
        btn_layout.addWidget(cancel_btn)
        main_layout.addLayout(btn_layout)

    def _make_color_btn(self, color):
        btn = QPushButton("■ 색상")
        btn.setStyleSheet(f"color: {color}; font-weight: bold;")
        btn.setProperty("selected_color", color)

        def pick():
            c = QColorDialog.getColor(QColor(btn.property("selected_color")))
            if c.isValid():
                btn.setStyleSheet(f"color: {c.name()}; font-weight: bold;")
                btn.setProperty("selected_color", c.name())

        btn.clicked.connect(pick)
        return btn

    def add_sma_row(self, period, color):
        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        p_input = QLineEdit(str(period))
        p_input.setMaximumWidth(60)
        color_btn = self._make_color_btn(color)
        del_btn = QPushButton("X")
        del_btn.setStyleSheet("background-color: #8c2a2a; color: white; max-width: 30px;")
        del_btn.clicked.connect(lambda: row_widget.deleteLater())
        row_layout.addWidget(p_input)
        row_layout.addWidget(QLabel("일선"))
        row_layout.addWidget(color_btn)
        row_layout.addWidget(del_btn)
        self.sma_rows_layout.addWidget(row_widget)

    def save_settings(self):
        new_sma = {}
        for i in range(self.sma_rows_layout.count()):
            w = self.sma_rows_layout.itemAt(i).widget()
            if w:
                p_str = w.findChild(QLineEdit).text().strip()
                c_btn = w.findChildren(QPushButton)[0]
                if p_str.isdigit():
                    new_sma[p_str] = c_btn.property("selected_color")

        try:
            mult_val = float(self.bb_mult.text())
        except ValueError:
            mult_val = 2.0

        new_cfg = {
            "sma": {"enabled": self.sma_box.checkbox.isChecked(), "lines": new_sma},
            "bb": {
                "enabled": self.bb_box.checkbox.isChecked(),
                "period": self.bb_period.value(),
                "mult": mult_val,
                "color": self.bb_color_btn.property("selected_color")
            },
            "vwap": {
                "enabled": self.vwap_box.checkbox.isChecked(),
                "color": self.vwap_color_btn.property("selected_color")
            },
            "vol_ma": {
                "enabled": self.vol_ma_box.checkbox.isChecked(),
                "periods": [5, 20],
                "colors": ["#ffcc00", "#ff4cff"]
            },
            "macd": {
                "enabled": self.macd_box.checkbox.isChecked(),
                "fast": self.macd_fast.value(),
                "slow": self.macd_slow.value(),
                "signal": self.macd_sig.value()
            },
            "rsi": {
                "enabled": self.rsi_box.checkbox.isChecked(),
                "period": self.rsi_period.value(),
                "overbought": self.rsi_ob.value(),
                "oversold": self.rsi_os.value()
            },
            "stoch": {
                "enabled": self.stoch_box.checkbox.isChecked(),
                "period": self.st_p.value(),
                "k": self.st_k.value(),
                "d": self.st_d.value()
            }
        }
        save_chart_settings(new_cfg)
        self.parent_tab.indicator_settings = new_cfg
        self.parent_tab.draw_chart(
            True, self.parent_tab.stock_code, self.parent_tab.chart_data, keep_range=True
        )
        self.accept()


# ==============================================================================
# 4. PyQtGraph 커스텀 그래픽 아이템 및 차트 오버레이
# ==============================================================================
pg.setConfigOption("background", "#1e1e1e")
pg.setConfigOption("foreground", "#d4d4d4")


class CandlestickItem(pg.GraphicsObject):
    """캔들스틱 렌더링 아이템 (도지 봉은 직전 종가 대비 색상 및 1px 가로선으로 표현)"""

    def __init__(self, data):
        super().__init__()
        self.data = data  # [(t, open, high, low, close, volume), ...]
        self.generatePicture()

    def generatePicture(self):
        self.picture = QPicture()
        p = QPainter(self.picture)
        w = 0.3
        prev_close = None

        for (t, open_p, high_p, low_p, close_p, volume) in self.data:
            if close_p > open_p:
                color = "#ff4c4c"
                is_doji = False
            elif close_p < open_p:
                color = "#4c8cff"
                is_doji = False
            else:
                is_doji = True
                if prev_close is not None and close_p > prev_close:
                    color = "#ff4c4c"
                elif prev_close is not None and close_p < prev_close:
                    color = "#4c8cff"
                else:
                    color = "#888888"

            p.setPen(pg.mkPen(color))
            p.drawLine(QPointF(t, low_p), QPointF(t, high_p))

            if is_doji:
                p.drawLine(QPointF(t - w, close_p), QPointF(t + w, close_p))
            else:
                p.setBrush(pg.mkBrush(color))
                p.drawRect(QRectF(t - w, open_p, w * 2, close_p - open_p))

            prev_close = close_p

        p.end()

    def paint(self, p, *args):
        p.drawPicture(0, 0, self.picture)

    def boundingRect(self):
        return QRectF(self.picture.boundingRect())


class TimeAxisItem(pg.AxisItem):
    """데이터 인덱스를 시간/날짜 문자열로 매핑하는 X축"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.x_labels = {}

    def update_labels(self, labels_dict):
        self.x_labels = labels_dict

    def tickStrings(self, values, scale, spacing):
        return [self.x_labels.get(int(value), "") for value in values]


class PriceAxisItem(pg.AxisItem):
    """천 단위 콤마 포맷을 적용하는 가격 Y축"""

    def tickStrings(self, values, scale, spacing):
        return [f"{int(value):,}" for value in values]


class VolumeAxisItem(pg.AxisItem):
    """거래량 수치를 K, M, B 단위로 포맷하는 거래량 Y축"""

    def tickStrings(self, values, scale, spacing):
        return [format_volume(value) for value in values]


class FlowLayout(QLayout):
    """항목이 많아져 가용 너비를 초과할 때 자동으로 다음 줄로 감싸는 레이아웃"""

    def __init__(self, parent=None, margin=0, h_spacing=8, v_spacing=2):
        super().__init__(parent)
        self.setContentsMargins(margin, margin, margin, margin)
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self._items = []

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if next_x - self._h_spacing > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0

            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))

            x = next_x
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y() + m.bottom()


class ChartLegendOverlay(QFrame):
    """가격 차트 우측 상단에 고정되는 1행 가로 나열(폭 초과 시 자동 줄바꿈) 및 접이식 범례"""

    def __init__(self, parent_widget):
        super().__init__(parent_widget)
        self.is_collapsed = False
        self.setStyleSheet("""
            QFrame {
                background-color: rgba(24, 24, 27, 205);
                border: 1px solid #444444;
                border-radius: 4px;
            }
            QLabel {
                background: transparent;
                border: none;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton {
                background-color: #38383c;
                color: #dddddd;
                border: none;
                border-radius: 3px;
                padding: 2px 6px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #505055;
            }
        """)
        self.main_layout = QHBoxLayout(self)
        self.main_layout.setContentsMargins(6, 3, 6, 3)
        self.main_layout.setSpacing(6)

        self.items_container = QWidget()
        self.items_container.setStyleSheet("background: transparent; border: none;")
        self.items_layout = FlowLayout(self.items_container, margin=0, h_spacing=8, v_spacing=2)

        self.toggle_btn = QPushButton("◀")
        self.toggle_btn.setToolTip("범례 접기/펼치기")
        self.toggle_btn.clicked.connect(self.toggle_collapse)

        self.main_layout.addWidget(self.items_container)
        self.main_layout.addWidget(self.toggle_btn, 0, Qt.AlignTop)

    def set_items(self, legend_entries):
        """legend_entries: [(라벨명, 색상코드), ...]"""
        while self.items_layout.count():
            child = self.items_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        for text, color in legend_entries:
            lbl = QLabel(f"■ {text}")
            lbl.setStyleSheet(f"color: {color};")
            self.items_layout.addWidget(lbl)

        self.setVisible(len(legend_entries) > 0)
        self.reposition()

    def toggle_collapse(self):
        self.is_collapsed = not self.is_collapsed
        self.items_container.setVisible(not self.is_collapsed)
        self.toggle_btn.setText("범례 ▶" if self.is_collapsed else "◀")
        self.reposition()

    def reposition(self):
        if not self.parent():
            return
        pw = self.parent().width()
        # 좌측 Y축(65px)과 우측 여백을 침범하지 않도록 최대 너비 제한
        max_w = max(140, pw - 105)
        self.setMaximumWidth(max_w)
        self.items_container.setMaximumWidth(max(80, max_w - 42))
        self.adjustSize()
        self.move(max(80, pw - self.width() - 16), 8)


class CursorHoverTooltip(QLabel):
    """마우스 커서 바로 옆에 날짜/시간과 현재 차트 Y축 수치를 함께 띄우는 Plotly형 호버 툴팁"""

    def __init__(self, parent_widget):
        super().__init__(parent_widget)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setTextFormat(Qt.RichText)
        self.setStyleSheet("""
            QLabel {
                background-color: rgba(24, 24, 27, 232);
                border: 1px solid #555555;
                border-radius: 5px;
                padding: 5px 8px;
                color: #f4f4f5;
                font-size: 11px;
            }
        """)
        self.hide()

    def update_tooltip(self, widget_pos, html_text):
        self.setText(html_text)
        self.adjustSize()

        if not self.parent():
            return

        pw = self.parent().width()
        ph = self.parent().height()
        tw = self.width()
        th = self.height()

        # 기본은 커서 우측에 배치하고, 우측 경계에 가까우면 커서 좌측으로 자동 반전
        x = widget_pos.x() + 14
        if x + tw > pw - 8:
            x = max(8, widget_pos.x() - tw - 14)

        y = widget_pos.y() - th // 2
        y = max(6, min(y, max(6, ph - th - 6)))

        self.move(int(x), int(y))
        if not self.isVisible():
            self.show()
        self.raise_()


# ==============================================================================
# 5. 개별 종목 차트 탭 (캔들, 거래량, 동적 서브차트, 인라인 헤더, 추세선)
# ==============================================================================
class SingleChartTab(QWidget):
    """종목별로 독립 동작하는 멀티 플롯 차트 탭 위젯"""

    LEFT_AXIS_WIDTH = 72

    def __init__(self, parent_main, stock_code, initial_tf="분봉(5분)"):
        super().__init__()
        self.main_ui = parent_main
        self.stock_code = stock_code
        self.chart_data = []
        self.x_labels = {}
        self.indicator_settings = load_chart_settings()

        # 플롯 및 오버레이 상태 관리
        self.sub_plots = []
        self.bottom_axes = []
        self.plot_crosshairs = {}
        self.plot_headers = {}
        self.indicator_series = {}
        self.p_macd = None
        self.macd_series = None

        # 추세선 그리기 상태 관리
        self.is_drawing_trend = False
        self.trend_start_point = None
        self.preview_trend_line = None
        self.drawn_trend_lines = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # 1) 탭 전용 툴바
        self.toolbar = QToolBar()
        self.tf_combo = QComboBox()
        self.tf_combo.addItems(["일봉", "주봉", "월봉", "분봉(1분)", "분봉(3분)", "분봉(5분)", "틱(10틱)"])
        self.tf_combo.setCurrentText(initial_tf)
        self.tf_combo.setMinimumWidth(100)
        self.tf_combo.currentTextChanged.connect(self.request_new_data)
        self.toolbar.addWidget(self.tf_combo)
        self.toolbar.addSeparator()

        self.btn_trendline = QPushButton("✏️ 추세선 긋기")
        self.btn_trendline.setCheckable(True)
        self.btn_trendline.clicked.connect(self.toggle_trendline_mode)
        self.toolbar.addWidget(self.btn_trendline)
        self.toolbar.addSeparator()

        btn_indicator = QPushButton("⚙️ 지표 설정")
        btn_indicator.clicked.connect(self.open_indicator_settings)
        self.toolbar.addWidget(btn_indicator)
        self.toolbar.addSeparator()

        self.btn_toggle_headers = QPushButton("📊 수치헤더")
        self.btn_toggle_headers.setCheckable(True)
        self.btn_toggle_headers.setChecked(True)
        self.btn_toggle_headers.setToolTip("하단 차트 좌측 상단 실시간 수치 표시 켜기/끄기")
        self.btn_toggle_headers.clicked.connect(self._toggle_inline_headers)
        self.toolbar.addWidget(self.btn_toggle_headers)

        # 거래량 이상치(동시호가 등) Y축 상한 보정 토글 버튼
        self.btn_vol_clip = QPushButton("📏 거래량 보정")
        self.btn_vol_clip.setCheckable(True)
        self.btn_vol_clip.setChecked(True)
        self.btn_vol_clip.setToolTip("극단적 거래량 제외 후 상위 95% 기준으로 Y축 높이 자동 보정")
        self.btn_vol_clip.clicked.connect(self.update_y_auto_scale)
        self.toolbar.addWidget(self.btn_vol_clip)


        # 상단 OHLCV 요약 정보 바
        self.info_label = QLabel(" 차트에 마우스를 올리면 정보가 표시됩니다.")
        self.info_label.setStyleSheet(
            "color: #ffcc00; font-weight: bold; padding: 4px; font-size: 14px;"
        )

        layout.addWidget(self.toolbar)
        layout.addWidget(self.info_label)

        # 2) 다중 플롯 컨테이너
        self.layout_widget = pg.GraphicsLayoutWidget()
        layout.addWidget(self.layout_widget)

        self.price_plot = self.layout_widget.addPlot(
            row=0,
            col=0,
            axisItems={
                "bottom": TimeAxisItem(orientation="bottom"),
                "left": PriceAxisItem(orientation="left")
            }
        )
        self.price_plot.showGrid(x=True, y=True, alpha=0.3)
        self.price_plot.hideAxis("bottom")
        self.price_plot.getAxis("left").setWidth(self.LEFT_AXIS_WIDTH)

        self.vol_axis = VolumeAxisItem(orientation="left")
        self.vol_plot = self.layout_widget.addPlot(
            row=1,
            col=0,
            axisItems={
                "bottom": TimeAxisItem(orientation="bottom"),
                "left": self.vol_axis
            }
        )
        self.vol_plot.showGrid(x=True, y=True, alpha=0.3)
        self.vol_plot.setMaximumHeight(200)
        self.vol_plot.getAxis("left").setWidth(self.LEFT_AXIS_WIDTH)
        self.vol_plot.setLabel("left", "거래량")
        self.vol_plot.setXLink(self.price_plot)

        self.price_plot.getViewBox().setMouseEnabled(x=True, y=False)
        self.vol_plot.getViewBox().setMouseEnabled(x=True, y=False)
        self.price_plot.getViewBox().sigXRangeChanged.connect(self.update_y_auto_scale)
        self.price_plot.setMenuEnabled(False)
        self.vol_plot.setMenuEnabled(False)

        self.layout_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.layout_widget.customContextMenuRequested.connect(self.show_custom_context_menu)

        # 가격 차트 우측 상단 범례 및 커서 추적 호버 툴팁 오버레이
        self.legend_overlay = ChartLegendOverlay(self.layout_widget)
        self.cursor_tooltip = CursorHoverTooltip(self.layout_widget)
        self.layout_widget.installEventFilter(self)

        # 전체 씬 마우스 이동/클릭 이벤트 연결
        self.proxy_move = pg.SignalProxy(
            self.layout_widget.scene().sigMouseMoved, rateLimit=60, slot=self.mouseMoved
        )
        self.proxy_click = pg.SignalProxy(
            self.price_plot.scene().sigMouseClicked, rateLimit=60, slot=self.mouseClicked
        )
         # 실시간 틱 누적 및 캔들 자동 생성 / 렌더링 스로틀링 상태
        self.current_tick_count = 0
        self._pending_new_candle = False
        self._redraw_timer = QTimer(self)
        self._redraw_timer.setSingleShot(True)
        self._redraw_timer.timeout.connect(self._flush_realtime_chart)

        self.request_new_data()

    def eventFilter(self, obj, event):
        if obj == self.layout_widget:
            if event.type() == event.Type.Resize:
                if hasattr(self, "legend_overlay"):
                    self.legend_overlay.reposition()
                self._reposition_headers()
            elif event.type() == event.Type.Leave:
                if hasattr(self, "cursor_tooltip"):
                    self.cursor_tooltip.hide()
                for ch in self.plot_crosshairs.values():
                    ch["hLine"].setVisible(False)
        return super().eventFilter(obj, event)

    def _toggle_inline_headers(self):
        visible = self.btn_toggle_headers.isChecked()
        for header in self.plot_headers.values():
            header.setVisible(visible)
        if visible:
            self._reposition_headers()

    def _register_plot_overlays(self, plt, title, y_formatter, accent_color="#f4f4f5", with_header=True):
        """각 플롯에 동기화 수직선, 활성 수평선, 호버 메타데이터, 인라인 헤더를 등록합니다."""
        v_line = pg.InfiniteLine(
            angle=90, movable=False, pen=pg.mkPen(color="#888888", style=Qt.DashLine)
        )
        h_line = pg.InfiniteLine(
            angle=0, movable=False, pen=pg.mkPen(color="#888888", style=Qt.DashLine)
        )
        h_line.setVisible(False)
        plt.addItem(v_line, ignoreBounds=True)
        plt.addItem(h_line, ignoreBounds=True)

        self.plot_crosshairs[plt] = {
            "vLine": v_line,
            "hLine": h_line,
            "title": title,
            "color": accent_color,
            "formatter": y_formatter
        }

        if with_header:
            header = pg.TextItem(anchor=(0, 0), fill=pg.mkBrush(22, 22, 25, 185))
            header.setVisible(self.btn_toggle_headers.isChecked())
            plt.addItem(header, ignoreBounds=True)
            self.plot_headers[plt] = header

    def _reposition_headers(self):
        """인라인 헤더를 각 플롯 좌측 상단에 고정하고, 가용 폭에 맞춰 자동 줄바꿈을 적용합니다."""
        if not self.btn_toggle_headers.isChecked():
            return
        for plt, header in self.plot_headers.items():
            vr = plt.viewRect()
            avail_px = max(140, plt.vb.width() - 24)
            header.setTextWidth(avail_px)
            header.setPos(vr.left(), vr.top())

    def create_pencil_cursor(self):
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setFont(QFont("Segoe UI Emoji", 18))
        painter.drawText(pixmap.rect(), Qt.AlignCenter, "✏️")
        painter.end()
        return QCursor(pixmap, 2, 28)

    def open_indicator_settings(self):
        dialog = IndicatorSettingsDialog(self)
        dialog.exec()

    def toggle_trendline_mode(self):
        self.is_drawing_trend = self.btn_trendline.isChecked()
        if self.is_drawing_trend:
            self.btn_trendline.setStyleSheet(
                "background-color: #d97706; color: white; font-weight: bold;"
            )
            self.layout_widget.setCursor(self.create_pencil_cursor())
        else:
            self.btn_trendline.setStyleSheet("")
            self.layout_widget.unsetCursor()
            self.trend_start_point = None
            if self.preview_trend_line:
                self.price_plot.removeItem(self.preview_trend_line)
                self.preview_trend_line = None

    def mouseClicked(self, evt):
        evt = evt[0]
        if not self.is_drawing_trend or evt.button() != Qt.LeftButton:
            return

        pos = evt.scenePos()
        if self.price_plot.sceneBoundingRect().contains(pos):
            mousePoint = self.price_plot.vb.mapSceneToView(pos)

            if not self.trend_start_point:
                self.trend_start_point = (mousePoint.x(), mousePoint.y())
                self.preview_trend_line = pg.PlotDataItem(
                    [self.trend_start_point[0], self.trend_start_point[0]],
                    [self.trend_start_point[1], self.trend_start_point[1]],
                    pen=pg.mkPen("#ff9900", width=2)
                )
                self.price_plot.addItem(self.preview_trend_line)
            else:
                final_line = pg.PlotDataItem(
                    [self.trend_start_point[0], mousePoint.x()],
                    [self.trend_start_point[1], mousePoint.y()],
                    pen=pg.mkPen("#ff9900", width=2)
                )
                self.price_plot.addItem(final_line)
                self.drawn_trend_lines.append(final_line)

                self.price_plot.removeItem(self.preview_trend_line)
                self.preview_trend_line = None
                self.trend_start_point = None

    def show_custom_context_menu(self, pos):
        # 추세선 첫 점만 찍은 상태에서 우클릭하면 그리기 취소
        if self.is_drawing_trend and self.trend_start_point is not None:
            self.trend_start_point = None
            if self.preview_trend_line:
                self.price_plot.removeItem(self.preview_trend_line)
                self.preview_trend_line = None
            return

        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #2d2d30; color: white; border: 1px solid #555; } "
            "QMenu::item:selected { background-color: #3e3e42; }"
        )

        # 추세선 모드 활성화 상태에서만 추세선 색상 변경/삭제 노출
        if self.is_drawing_trend:
            scene_pos = self.layout_widget.mapToScene(pos)
            target_line = self.find_clicked_trendline(scene_pos)
            if target_line:
                c_act = QAction("🎨 이 추세선 색상 변경", self)
                c_act.triggered.connect(lambda: self.change_trendline_color(target_line))
                d_act = QAction("🗑️ 이 추세선 삭제", self)
                d_act.triggered.connect(lambda: self.delete_trendline(target_line))
                menu.addAction(c_act)
                menu.addAction(d_act)
                menu.addSeparator()

        fav_menu = menu.addMenu(f"⭐ '{self.stock_code}' 관심종목에 추가")
        self.main_ui.populate_watchlist_menu(fav_menu, self.stock_code)

        menu.exec(QCursor.pos())

    def mouseMoved(self, evt):
        pos = evt[0]

        # 추세선 미리보기 선 갱신
        if self.is_drawing_trend and self.trend_start_point and self.preview_trend_line:
            if self.price_plot.vb.sceneBoundingRect().contains(pos):
                p_pt = self.price_plot.vb.mapSceneToView(pos)
                self.preview_trend_line.setData(
                    [self.trend_start_point[0], p_pt.x()],
                    [self.trend_start_point[1], p_pt.y()]
                )

        # 마우스 포인터가 올라간 활성 플롯 탐색
        active_plot = None
        for plt in self.plot_crosshairs.keys():
            if plt.vb.sceneBoundingRect().contains(pos):
                active_plot = plt
                break

        if active_plot is None:
            self.cursor_tooltip.hide()
            for ch in self.plot_crosshairs.values():
                ch["hLine"].setVisible(False)
            return

        mousePoint = active_plot.vb.mapSceneToView(pos)
        x_val = mousePoint.x()
        y_val = mousePoint.y()
        index = int(round(x_val))

        # 모든 차트 수직선 동기화 및 활성 차트 수평선 표시
        for plt, ch in self.plot_crosshairs.items():
            ch["vLine"].setPos(x_val)
            if plt is active_plot:
                ch["hLine"].setVisible(True)
                ch["hLine"].setPos(y_val)
            else:
                ch["hLine"].setVisible(False)

        # 커서 기준 날짜/시간 + Y축 수치 호버 툴팁 업데이트
        active_meta = self.plot_crosshairs[active_plot]
        time_val = self.x_labels.get(index, "")
        y_text = active_meta["formatter"](y_val)
        tooltip_lines = []
        if time_val:
            tooltip_lines.append(f"<span style='color:#a1a1aa;'>{time_val}</span>")
        tooltip_lines.append(
            f"<span style='color:{active_meta['color']}; font-weight:bold;'>"
            f"{active_meta['title']}: {y_text}</span>"
        )
        widget_pos = self.layout_widget.mapFromScene(pos)
        self.cursor_tooltip.update_tooltip(widget_pos, "<br>".join(tooltip_lines))

        if 0 <= index < len(self.chart_data):
            self._update_hover_readouts(index)

    def _update_hover_readouts(self, index):
        """선택된 캔들 인덱스를 기준으로 상단 OHLCV와 모든 서브 차트 인라인 헤더를 갱신합니다."""
        if not (0 <= index < len(self.chart_data)):
            return

        time_val = self.x_labels.get(index, "")
        _, o, h, l, c, v, _ = self.chart_data[index]
        self.info_label.setText(
            f"[{time_val}]  시가: {o:,}  고가: {h:,}  저가: {l:,}  종가: {c:,}  거래량: {format_volume(v)}"
        )

        # 1) 거래량 차트 인라인 헤더
        if self.vol_plot in self.plot_headers:
            parts = [
                f"<span style='color:#1DD498; font-weight:bold;'>거래량: {format_volume(v)}</span>"
            ]
            for p, (vma_arr, col) in self.indicator_series.get("vol_ma", {}).items():
                val = vma_arr[index] if index < len(vma_arr) else None
                if val is not None:
                    parts.append(f"<span style='color:{col};'>MA{p}: {format_volume(val)}</span>")
            html = "<div style='font-size:11px;'>" + " &nbsp; ".join(parts) + "</div>"
            self.plot_headers[self.vol_plot].setHtml(html)

        # 2) MACD 인라인 헤더
        if "macd" in self.indicator_series:
            p_macd, m_line, s_line, hist = self.indicator_series["macd"]
            cfg_m = self.indicator_settings["macd"]
            html = (
                f"<div style='font-size:11px;'>"
                f"<span style='color:#aaaaaa;'>MACD({cfg_m['fast']},{cfg_m['slow']},{cfg_m['signal']})</span> &nbsp; "
                f"<span style='color:#ff4c4c; font-weight:bold;'>MACD: {m_line[index]:,.1f}</span> &nbsp; "
                f"<span style='color:#4c8cff; font-weight:bold;'>Sig: {s_line[index]:,.1f}</span> &nbsp; "
                f"<span style='color:#cccccc;'>Hist: {hist[index]:,.1f}</span>"
                f"</div>"
            )
            self.plot_headers[p_macd].setHtml(html)

        # 3) RSI 인라인 헤더
        if "rsi" in self.indicator_series:
            p_rsi, rsi_vals = self.indicator_series["rsi"]
            r_val = rsi_vals[index]
            r_str = f"{r_val:.2f}" if r_val is not None else "-"
            html = (
                f"<div style='font-size:11px;'>"
                f"<span style='color:#aaaaaa;'>RSI({self.indicator_settings['rsi']['period']})</span> &nbsp; "
                f"<span style='color:#c084fc; font-weight:bold;'>{r_str}</span>"
                f"</div>"
            )
            self.plot_headers[p_rsi].setHtml(html)

        # 4) 스토캐스틱 인라인 헤더
        if "stoch" in self.indicator_series:
            p_st, sk, sd = self.indicator_series["stoch"]
            cfg_s = self.indicator_settings["stoch"]
            k_val, d_val = sk[index], sd[index]
            k_str = f"{k_val:.2f}" if k_val is not None else "-"
            d_str = f"{d_val:.2f}" if d_val is not None else "-"
            html = (
                f"<div style='font-size:11px;'>"
                f"<span style='color:#aaaaaa;'>Stoch({cfg_s['period']},{cfg_s['k']},{cfg_s['d']})</span> &nbsp; "
                f"<span style='color:#ffcc00; font-weight:bold;'>%K: {k_str}</span> &nbsp; "
                f"<span style='color:#4c8cff; font-weight:bold;'>%D: {d_str}</span>"
                f"</div>"
            )
            self.plot_headers[p_st].setHtml(html)

        self._reposition_headers()

    def update_y_auto_scale(self):
        """현재 화면에 보이는 X축 구간에 맞춰 가격, 거래량, MACD의 Y축 범위를 자동 보정합니다."""
        if not self.chart_data:
            return
        view_range = self.price_plot.viewRange()
        x_min = max(0, math.floor(view_range[0][0]))
        x_max = min(len(self.chart_data) - 1, math.ceil(view_range[0][1]))

        if x_min >= x_max:
            return

        visible_data = self.chart_data[x_min:x_max + 1]

        # 가격 차트 Y축 보정
        max_price = max(row[2] for row in visible_data)
        min_price = min(row[3] for row in visible_data)
        margin = (max_price - min_price) * 0.06
        if margin == 0:
            margin = max_price * 0.01
        self.price_plot.getViewBox().setYRange(min_price - margin, max_price + margin, padding=0)

        # 거래량 차트 Y축 보정 (상단 인라인 헤더 공간을 위해 상단 여유 22% 확보)
        max_vol = max(row[5] for row in visible_data)
        normal_top = max_vol * 1.22

        if hasattr(self, "btn_vol_clip") and self.btn_vol_clip.isChecked():
            non_zero_vols = sorted(row[5] for row in visible_data if row[5] > 0)
            if len(non_zero_vols) >= 10:
                p95_idx = int((len(non_zero_vols) - 1) * 0.95)
                p95_vol = non_zero_vols[p95_idx]
                # 이상치가 있을 때만 상한을 줄이고, 평소 구간에서는 기존 최대치 기준 유지
                vol_top = min(normal_top, p95_vol * 2.0)
            else:
                vol_top = normal_top
        else:
            vol_top = normal_top

        self.vol_plot.getViewBox().setYRange(0, max(vol_top, 10), padding=0)

        # MACD 서브 차트 Y축 보정
        if self.p_macd is not None and self.macd_series is not None:
            m_line, s_line, hist = self.macd_series
            vis_vals = (
                m_line[x_min:x_max + 1]
                + s_line[x_min:x_max + 1]
                + hist[x_min:x_max + 1]
            )
            if vis_vals:
                m_max, m_min = max(vis_vals), min(vis_vals)
                m_margin = (m_max - m_min) * 0.15 if m_max != m_min else 1.0
                self.p_macd.getViewBox().setYRange(
                    m_min - m_margin, m_max + m_margin * 1.3, padding=0
                )

        self._reposition_headers()

    def apply_zoom_limits(self, total_len):
        """모든 상·하단 차트에 동일한 확대/축소 한계, X축 링크, 최하단 시간축 표시를 적용합니다."""
        x_lower = -5
        x_upper = total_len + 8
        min_candles = 15
        max_candles = min(max(total_len + 10, 60), 250)

        all_plots = [self.price_plot, self.vol_plot] + self.sub_plots
        for idx, plt in enumerate(all_plots):
            vb = plt.getViewBox()
            vb.setMouseEnabled(x=True, y=False)
            vb.setLimits(
                xMin=x_lower,
                xMax=x_upper,
                minXRange=min_candles,
                maxXRange=max_candles
            )
            if plt is not self.price_plot:
                plt.setXLink(self.price_plot)

            # 가로 틱 라벨(날짜/시간)은 항상 가장 아래에 위치한 차트에만 표시
            if idx == len(all_plots) - 1:
                plt.showAxis("bottom")
            else:
                plt.hideAxis("bottom")

    def request_new_data(self):
        self.current_tick_count = 0
        self._pending_new_candle = False
        selected_tf = self.tf_combo.currentText()
        self.worker = ChartDataWorker(self.main_ui.api, self.stock_code, selected_tf)
        self.worker.finished.connect(self.draw_chart)
        self.worker.start()

    def draw_chart(self, success, stock_code, chart_data, keep_range=False):
        if not success or not chart_data:
            return
        self.chart_data = chart_data

        # 기존 동적 서브 플롯 초기화
        for sp in self.sub_plots:
            self.layout_widget.removeItem(sp)
        self.sub_plots = []
        self.bottom_axes = [
            self.price_plot.getAxis("bottom"),
            self.vol_plot.getAxis("bottom")
        ]
        self.plot_crosshairs.clear()
        self.plot_headers.clear()
        self.indicator_series = {}
        self.p_macd = None
        self.macd_series = None

        self.price_plot.clear()
        self.vol_plot.clear()

        self.price_plot.getAxis("left").setWidth(self.LEFT_AXIS_WIDTH)
        self.vol_plot.getAxis("left").setWidth(self.LEFT_AXIS_WIDTH)
        self.vol_plot.setLabel("left", "거래량")

        for line in self.drawn_trend_lines:
            self.price_plot.addItem(line)

        x_dict = {}
        highs, lows, closes, vols = [], [], [], []
        for (i, o, h, l, c, v, dt_str) in chart_data:
            highs.append(h)
            lows.append(l)
            closes.append(c)
            vols.append(v)
            x_dict[i] = (
                f"{dt_str[4:6]}/{dt_str[6:8]} {dt_str[8:10]}:{dt_str[10:12]}"
                if len(dt_str) >= 12
                else f"{dt_str[0:4]}/{dt_str[4:6]}/{dt_str[6:8]}"
            )
        self.x_labels = x_dict

        x_idx = list(range(len(closes)))
        pure_ohlc = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in chart_data]
        self.candlestick_item = CandlestickItem(pure_ohlc)
        self.price_plot.addItem(self.candlestick_item)

        cfg = self.indicator_settings
        legend_entries = []

        # 오버레이 1: 이동평균선
        if cfg["sma"]["enabled"]:
            for p_str in sorted(cfg["sma"]["lines"].keys(), key=lambda x: int(x)):
                p, color = int(p_str), cfg["sma"]["lines"][p_str]
                vals = calc_sma(closes, p)
                vx = [x for x, y in zip(x_idx, vals) if y is not None]
                vy = [y for y in vals if y is not None]
                if vy:
                    self.price_plot.plot(vx, vy, pen=pg.mkPen(color, width=1.5))
                    legend_entries.append((f"{p}일선", color))

        # 오버레이 2: 볼린저 밴드 (상·하한선 및 반투명 영역 채우기)
        if cfg["bb"]["enabled"]:
            mid, up, lo = calc_bollinger(closes, cfg["bb"]["period"], cfg["bb"]["mult"])
            c = cfg["bb"]["color"]
            valid_data = [
                (x, u, m, l)
                for x, u, m, l in zip(x_idx, up, mid, lo)
                if u is not None and l is not None
            ]
            if valid_data:
                vx = [d[0] for d in valid_data]
                v_up = [d[1] for d in valid_data]
                v_mid = [d[2] for d in valid_data]
                v_lo = [d[3] for d in valid_data]

                up_curve = self.price_plot.plot(
                    vx, v_up, pen=pg.mkPen(c, width=1.2, style=Qt.DashLine)
                )
                lo_curve = self.price_plot.plot(
                    vx, v_lo, pen=pg.mkPen(c, width=1.2, style=Qt.DashLine)
                )
                self.price_plot.plot(
                    vx, v_mid, pen=pg.mkPen(c, width=1.0, style=Qt.DotLine)
                )

                fill_color = QColor(c)
                fill_color.setAlpha(35)
                self.price_plot.addItem(
                    pg.FillBetweenItem(up_curve, lo_curve, brush=pg.mkBrush(fill_color))
                )
                legend_entries.append((f"BB({cfg['bb']['period']},{cfg['bb']['mult']})", c))

        # 오버레이 3: VWAP
        if cfg["vwap"]["enabled"]:
            vwap_vals = calc_vwap(highs, lows, closes, vols)
            self.price_plot.plot(x_idx, vwap_vals, pen=pg.mkPen(cfg["vwap"]["color"], width=1.8))
            legend_entries.append(("VWAP", cfg["vwap"]["color"]))

        self.legend_overlay.set_items(legend_entries)
        self._register_plot_overlays(
            self.price_plot,
            title="가격",
            y_formatter=lambda y: f"{int(round(y)):,}",
            accent_color="#ffcc00",
            with_header=False
        )

        # 거래량 및 거래량 이동평균선
        self.vol_bar = pg.BarGraphItem(
            x=x_idx, height=vols, width=0.6, brush="#1DD498", pen="#1DD498"
        )
        self.vol_plot.addItem(self.vol_bar)
        vol_ma_dict = {}
        if cfg["vol_ma"]["enabled"]:
            for p, c in zip(cfg["vol_ma"]["periods"], cfg["vol_ma"]["colors"]):
                vma = calc_sma(vols, p)
                vol_ma_dict[p] = (vma, c)
                vx = [x for x, y in zip(x_idx, vma) if y is not None]
                vy = [y for y in vma if y is not None]
                if vy:
                    self.vol_plot.plot(vx, vy, pen=pg.mkPen(c, width=1.2))
        self.indicator_series["vol_ma"] = vol_ma_dict
        self._register_plot_overlays(
            self.vol_plot,
            title="거래량",
            y_formatter=lambda y: format_volume(max(0, y)),
            accent_color="#1DD498",
            with_header=True
        )

        # 동적 하단 서브 플롯 배치
        next_row = 2

        if cfg["macd"]["enabled"]:
            macd_x_axis = TimeAxisItem(orientation="bottom")
            p_macd = self.layout_widget.addPlot(
                row=next_row, col=0, axisItems={"bottom": macd_x_axis}
            )
            p_macd.setMaximumHeight(130)
            p_macd.showGrid(x=True, y=True, alpha=0.3)
            p_macd.setMenuEnabled(False)
            p_macd.getAxis("left").setWidth(self.LEFT_AXIS_WIDTH)
            p_macd.setLabel("left", "MACD")
            m_line, s_line, hist = calc_macd(
                closes, cfg["macd"]["fast"], cfg["macd"]["slow"], cfg["macd"]["signal"]
            )
            p_macd.addItem(pg.BarGraphItem(x=x_idx, height=hist, width=0.5, brush="#666666"))
            p_macd.plot(x_idx, m_line, pen=pg.mkPen("#ff4c4c", width=1.3))
            p_macd.plot(x_idx, s_line, pen=pg.mkPen("#4c8cff", width=1.3))
            self.p_macd = p_macd
            self.macd_series = (m_line, s_line, hist)
            self.indicator_series["macd"] = (p_macd, m_line, s_line, hist)
            self.sub_plots.append(p_macd)
            self.bottom_axes.append(macd_x_axis)
            self._register_plot_overlays(
                p_macd,
                title="MACD",
                y_formatter=lambda y: f"{y:,.1f}",
                accent_color="#ff4c4c",
                with_header=True
            )
            next_row += 1

        if cfg["rsi"]["enabled"]:
            rsi_x_axis = TimeAxisItem(orientation="bottom")
            p_rsi = self.layout_widget.addPlot(
                row=next_row, col=0, axisItems={"bottom": rsi_x_axis}
            )
            p_rsi.setMaximumHeight(120)
            p_rsi.showGrid(x=True, y=True, alpha=0.3)
            p_rsi.setMenuEnabled(False)
            p_rsi.getAxis("left").setWidth(self.LEFT_AXIS_WIDTH)
            p_rsi.setYRange(0, 112)
            p_rsi.setLabel("left", "RSI")
            rsi_vals = calc_rsi(closes, cfg["rsi"]["period"])
            vx = [x for x, y in zip(x_idx, rsi_vals) if y is not None]
            vy = [y for y in rsi_vals if y is not None]
            p_rsi.plot(vx, vy, pen=pg.mkPen("#c084fc", width=1.5))
            p_rsi.addItem(
                pg.InfiniteLine(
                    pos=cfg["rsi"]["overbought"],
                    angle=0,
                    pen=pg.mkPen("#ff4c4c", style=Qt.DashLine)
                )
            )
            p_rsi.addItem(
                pg.InfiniteLine(
                    pos=cfg["rsi"]["oversold"],
                    angle=0,
                    pen=pg.mkPen("#4c8cff", style=Qt.DashLine)
                )
            )
            self.indicator_series["rsi"] = (p_rsi, rsi_vals)
            self.sub_plots.append(p_rsi)
            self.bottom_axes.append(rsi_x_axis)
            self._register_plot_overlays(
                p_rsi,
                title="RSI",
                y_formatter=lambda y: f"{y:.1f}",
                accent_color="#c084fc",
                with_header=True
            )
            next_row += 1

        if cfg["stoch"]["enabled"]:
            st_x_axis = TimeAxisItem(orientation="bottom")
            p_st = self.layout_widget.addPlot(
                row=next_row, col=0, axisItems={"bottom": st_x_axis}
            )
            p_st.setMaximumHeight(120)
            p_st.showGrid(x=True, y=True, alpha=0.3)
            p_st.setMenuEnabled(False)
            p_st.getAxis("left").setWidth(self.LEFT_AXIS_WIDTH)
            p_st.setYRange(0, 112)
            p_st.setLabel("left", "Stoch")
            sk, sd = calc_stochastic_slow(
                highs, lows, closes,
                cfg["stoch"]["period"], cfg["stoch"]["k"], cfg["stoch"]["d"]
            )
            vx_k = [x for x, y in zip(x_idx, sk) if y is not None]
            vy_k = [y for y in sk if y is not None]
            vx_d = [x for x, y in zip(x_idx, sd) if y is not None]
            vy_d = [y for y in sd if y is not None]
            p_st.plot(vx_k, vy_k, pen=pg.mkPen("#ffcc00", width=1.3))
            p_st.plot(vx_d, vy_d, pen=pg.mkPen("#4c8cff", width=1.3))
            p_st.addItem(
                pg.InfiniteLine(pos=80, angle=0, pen=pg.mkPen("#ff4c4c", style=Qt.DashLine))
            )
            p_st.addItem(
                pg.InfiniteLine(pos=20, angle=0, pen=pg.mkPen("#4c8cff", style=Qt.DashLine))
            )
            self.indicator_series["stoch"] = (p_st, sk, sd)
            self.sub_plots.append(p_st)
            self.bottom_axes.append(st_x_axis)
            self._register_plot_overlays(
                p_st,
                title="Stoch",
                y_formatter=lambda y: f"{y:.1f}",
                accent_color="#ffcc00",
                with_header=True
            )
            next_row += 1

        # 모든 하단 시간축에 날짜/시간 매핑 동기화
        for ax in self.bottom_axes:
            if isinstance(ax, TimeAxisItem):
                ax.update_labels(x_dict)

        total_len = len(chart_data)
        self.apply_zoom_limits(total_len)

        if not keep_range:
            self.price_plot.setXRange(max(0, total_len - 80), total_len + 3, padding=0)
        self.update_y_auto_scale()
        self._update_hover_readouts(total_len - 1)

    def _calc_candle_bucket(self, timeframe, exec_time, last_dt_str):
        """현재 주기(timeframe)와 체결시간(HHMMSS)을 바탕으로 (새 봉 생성 여부, 새 타임스탬프)를 판별합니다."""
        today_str = datetime.now().strftime("%Y%m%d")
        hhmmss = exec_time.zfill(6)[:6]

        # 1) 분봉 (1분 / 3분 / 5분)
        if timeframe.startswith("분봉("):
            minute_unit = int(timeframe.replace("분봉(", "").replace("분)", ""))
            hh = hhmmss[0:2]
            mm = int(hhmmss[2:4])
            bucket_mm = (mm // minute_unit) * minute_unit
            bucket_dt = f"{today_str}{hh}{bucket_mm:02d}00"

            # 마지막 봉의 YYYYMMDDHHMM(12자리)와 비교
            last_key = last_dt_str[:12]
            curr_key = bucket_dt[:12]
            if curr_key > last_key:
                return True, bucket_dt
            return False, last_dt_str

        # 2) 틱봉 (10틱)
        if timeframe.startswith("틱("):
            tick_unit = int(timeframe.replace("틱(", "").replace("틱)", ""))
            self.current_tick_count += 1
            if self.current_tick_count > tick_unit:
                self.current_tick_count = 1
                return True, f"{today_str}{hhmmss}"
            return False, last_dt_str

        # 3) 일봉
        if timeframe == "일봉":
            if today_str > last_dt_str[:8]:
                return True, today_str
            return False, last_dt_str

        # 4) 주봉 (ISO 연도-주차 비교)
        if timeframe == "주봉":
            try:
                last_week = datetime.strptime(last_dt_str[:8], "%Y%m%d").isocalendar()[:2]
                curr_week = datetime.strptime(today_str, "%Y%m%d").isocalendar()[:2]
                if curr_week > last_week:
                    return True, today_str
            except ValueError:
                pass
            return False, last_dt_str

        # 5) 월봉 (YYYYMM 비교)
        if timeframe == "월봉":
            if today_str[:6] > last_dt_str[:6]:
                return True, today_str
            return False, last_dt_str

        return False, last_dt_str

    def update_realtime_tick(self, price, tick_vol, exec_time):
        """웹소켓 실시간 체결 데이터를 마지막 봉에 반영하거나 주기 경계에서 새 캔들을 생성합니다."""
        if not self.chart_data:
            return

        idx, o, h, l, c, v, last_dt_str = self.chart_data[-1]
        timeframe = self.tf_combo.currentText()

        is_new_candle, target_dt = self._calc_candle_bucket(timeframe, exec_time, last_dt_str)

        if is_new_candle:
            new_idx = idx + 1
            self.chart_data.append((new_idx, price, price, price, price, tick_vol, target_dt))
            self._pending_new_candle = True
        else:
            new_h = max(h, price)
            new_l = min(l, price)
            new_v = v + tick_vol
            self.chart_data[-1] = (idx, o, new_h, new_l, price, new_v, last_dt_str)

        # 고빈도 체결 시 UI 과부하를 막기 위해 최대 250ms 간격으로 묶어서 렌더링
        if not self._redraw_timer.isActive():
            self._redraw_timer.start(250)

    def _flush_realtime_chart(self):
        """버퍼링된 실시간 틱 변경 사항을 차트에 반영하고, 최신 구간 조회 중이면 X축을 1칸 추적합니다."""
        if not self.chart_data:
            return

        prev_x_min, prev_x_max = self.price_plot.viewRange()[0]
        last_idx = len(self.chart_data) - 1
        was_following_latest = prev_x_max >= (last_idx - 3)

        self.draw_chart(True, self.stock_code, self.chart_data, keep_range=True)

        if self._pending_new_candle and was_following_latest:
            self.price_plot.setXRange(prev_x_min + 1, prev_x_max + 1, padding=0)
        self._pending_new_candle = False

    def find_clicked_trendline(self, scene_pos, threshold_px=10.0):
        """화면 픽셀 좌표 기준으로 클릭 지점 10px 이내의 추세선을 탐색합니다."""
        vb = self.price_plot.getViewBox()
        px, py = scene_pos.x(), scene_pos.y()

        for line in self.drawn_trend_lines:
            x_data, y_data = line.getData()
            if x_data is None or len(x_data) < 2:
                continue

            p1 = vb.mapViewToScene(pg.Point(x_data[0], y_data[0]))
            p2 = vb.mapViewToScene(pg.Point(x_data[1], y_data[1]))
            x1, y1, x2, y2 = p1.x(), p1.y(), p2.x(), p2.y()

            dx, dy = x2 - x1, y2 - y1
            if dx == 0 and dy == 0:
                dist = math.hypot(px - x1, py - y1)
            else:
                t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
                proj_x = x1 + t * dx
                proj_y = y1 + t * dy
                dist = math.hypot(px - proj_x, py - proj_y)

            if dist <= threshold_px:
                return line
        return None

    def change_trendline_color(self, line_item):
        color = QColorDialog.getColor()
        if color.isValid():
            line_item.setPen(pg.mkPen(color.name(), width=2))

    def delete_trendline(self, line_item):
        self.price_plot.removeItem(line_item)
        if line_item in self.drawn_trend_lines:
            self.drawn_trend_lines.remove(line_item)


# ==============================================================================
# 6. 관심종목 계층형 트리 위젯
# ==============================================================================
class WatchlistTreeWidget(QTreeWidget):
    """다단계 하위 폴더, 드래그 앤 드롭 계층 보호, 우클릭 관리를 지원하는 관심종목 트리"""

    ROLE_TYPE = Qt.UserRole       # "folder" 또는 "stock"
    ROLE_CODE = Qt.UserRole + 1   # 종목코드

    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)
        self.itemDoubleClicked.connect(self.on_double_click)
        self.itemExpanded.connect(lambda _: self.main_window.sync_and_save_watchlist())
        self.itemCollapsed.connect(lambda _: self.main_window.sync_and_save_watchlist())

    def _is_descendant(self, ancestor, node):
        curr = node
        while curr is not None:
            if curr == ancestor:
                return True
            curr = curr.parent()
        return False

    def dropEvent(self, event):
        dragged = self.currentItem()
        if not dragged:
            event.ignore()
            return

        drag_type = dragged.data(0, self.ROLE_TYPE)
        target = self.itemAt(event.position().toPoint())
        drop_pos = self.dropIndicatorPosition()

        if target and self._is_descendant(dragged, target):
            event.ignore()
            return

        # 빈 공간 드롭: 폴더만 최상위로 이동 허용
        if target is None or drop_pos == QAbstractItemView.OnViewport:
            if drag_type == "folder":
                old_parent = dragged.parent()
                if old_parent:
                    old_parent.removeChild(dragged)
                    self.addTopLevelItem(dragged)
                    self.main_window.sync_and_save_watchlist()
                event.accept()
            else:
                event.ignore()
            return

        # 대상 아이템 위로 직접 드롭
        if drop_pos == QAbstractItemView.OnItem:
            dest_folder = (
                target if target.data(0, self.ROLE_TYPE) == "folder" else target.parent()
            )
            if dest_folder:
                old_parent = dragged.parent()
                if old_parent:
                    old_parent.removeChild(dragged)
                else:
                    self.takeTopLevelItem(self.indexOfTopLevelItem(dragged))
                dest_folder.addChild(dragged)
                dest_folder.setExpanded(True)
                self.main_window.sync_and_save_watchlist()
            event.accept()
            return

        # 아이템 위/아래 순서 이동
        dest_parent = target.parent()
        if dest_parent is None and drag_type == "stock":
            event.ignore()
            return

        old_parent = dragged.parent()
        if old_parent:
            old_parent.removeChild(dragged)
        else:
            self.takeTopLevelItem(self.indexOfTopLevelItem(dragged))

        if dest_parent is None:
            idx = self.indexOfTopLevelItem(target)
            if drop_pos == QAbstractItemView.BelowItem:
                idx += 1
            self.insertTopLevelItem(idx, dragged)
        else:
            idx = dest_parent.indexOfChild(target)
            if drop_pos == QAbstractItemView.BelowItem:
                idx += 1
            dest_parent.insertChild(idx, dragged)

        self.main_window.sync_and_save_watchlist()
        event.accept()

    def on_double_click(self, item, column):
        if item.data(0, self.ROLE_TYPE) == "stock":
            stock_code = item.data(0, self.ROLE_CODE)
            stock_name = item.text(0).split(" (")[0]
            if stock_code:
                self.main_window.open_or_focus_chart_tab(stock_code, stock_name)

    def show_context_menu(self, pos):
        item = self.itemAt(pos)
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #2d2d30; color: white; border: 1px solid #555; } "
            "QMenu::item:selected { background-color: #3e3e42; }"
        )

        if not item:
            add_top_act = QAction("📁 새 최상위 폴더 추가", self)
            add_top_act.triggered.connect(self.main_window.add_watchlist_group)
            menu.addAction(add_top_act)
            menu.exec(QCursor.pos())
            return

        if item.data(0, self.ROLE_TYPE) == "folder":
            sub_act = QAction("📁 하위 폴더 추가", self)
            sub_act.triggered.connect(lambda: self.add_subfolder(item))
            rename_act = QAction("✏️ 폴더 이름 변경", self)
            rename_act.triggered.connect(lambda: self.rename_folder(item))
            del_act = QAction("🗑️ 폴더 삭제", self)
            del_act.triggered.connect(lambda: self.delete_item(item))
            menu.addAction(sub_act)
            menu.addAction(rename_act)
            menu.addAction(del_act)
        else:
            del_act = QAction("🗑️ 종목 제거", self)
            del_act.triggered.connect(lambda: self.delete_item(item))
            menu.addAction(del_act)
        menu.exec(QCursor.pos())

    def add_subfolder(self, parent_folder):
        name, ok = QInputDialog.getText(self, "하위 폴더 추가", "하위 폴더 이름:")
        if ok and name.strip():
            sub = QTreeWidgetItem(parent_folder, [f"📁 {name.strip()}"])
            sub.setData(0, self.ROLE_TYPE, "folder")
            parent_folder.setExpanded(True)
            self.main_window.sync_and_save_watchlist()

    def rename_folder(self, item):
        curr_name = item.text(0).replace("📁 ", "", 1)
        new_name, ok = QInputDialog.getText(self, "폴더 이름 변경", "새 폴더명:", text=curr_name)
        if ok and new_name.strip():
            item.setText(0, f"📁 {new_name.strip()}")
            self.main_window.sync_and_save_watchlist()

    def delete_item(self, item):
        if item.parent() is None:
            self.takeTopLevelItem(self.indexOfTopLevelItem(item))
        else:
            item.parent().removeChild(item)
        self.main_window.sync_and_save_watchlist()

class HogaVolumeBarDelegate(QStyledItemDelegate):
    """매도/매수 잔량 셀에 양 끝에서 중앙 호가 열로 향하는 가로막대와 수치를 함께 렌더링합니다."""

    ROLE_VOL_RATIO = Qt.UserRole + 10
    ROLE_BAR_SIDE = Qt.UserRole + 11    # "ask" 또는 "bid"
    ROLE_HOGA_PRICE = Qt.UserRole + 12  # 해당 행의 호가 정수값

    ASK_BAR_COLOR = QColor(76, 140, 255, 68)   # 매도 잔량 막대 (수치보다 연한 파랑)
    BID_BAR_COLOR = QColor(255, 76, 76, 68)    # 매수 잔량 막대 (수치보다 연한 빨강)
    ASK_TEXT_COLOR = QColor("#8cc2ff")
    BID_TEXT_COLOR = QColor("#ff8a8a")
    BASE_BG_COLOR = QColor("#1e1e1e")
    SELECT_OVERLAY = QColor(255, 255, 255, 22)

    def paint(self, painter, option, index):
        side = index.data(self.ROLE_BAR_SIDE)
        ratio = index.data(self.ROLE_VOL_RATIO)

        if side in ("ask", "bid") and ratio is not None:
            painter.save()

            cell_rect = option.rect
            painter.fillRect(cell_rect, self.BASE_BG_COLOR)

            if option.state & QStyle.State_Selected:
                painter.fillRect(cell_rect, self.SELECT_OVERLAY)

            inner = cell_rect.adjusted(1, 2, -1, -2)
            clamped = max(0.0, min(1.0, float(ratio)))
            bar_w = int(round(inner.width() * clamped))

            if bar_w > 0:
                if side == "ask":
                    bar_rect = QRect(inner.left(), inner.top(), bar_w, inner.height())
                    painter.fillRect(bar_rect, self.ASK_BAR_COLOR)
                else:
                    bar_rect = QRect(
                        inner.right() - bar_w + 1, inner.top(), bar_w, inner.height()
                    )
                    painter.fillRect(bar_rect, self.BID_BAR_COLOR)

            text = index.data(Qt.DisplayRole) or ""
            if text:
                text_rect = inner.adjusted(5, 0, -5, 0)
                if side == "ask":
                    painter.setPen(self.ASK_TEXT_COLOR)
                    painter.drawText(text_rect, Qt.AlignRight | Qt.AlignVCenter, text)
                else:
                    painter.setPen(self.BID_TEXT_COLOR)
                    painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, text)

            painter.restore()
            return

        super().paint(painter, option, index)


# ==============================================================================
# 7. 메인 HTS 윈도우
# ==============================================================================
class HTSMainWindow(QMainWindow):
    """개인용 HTS 메인 프레임 (중앙 멀티 차트 탭 + 우측 검색/관심종목/호가/주문/미체결 패널)"""

    def __init__(self, api_handler):
        super().__init__()
        self.api = api_handler
        self.setWindowTitle("개인용 HTS 프로토타입 v2")
        self.resize(1350, 860)

        self.right_dock = None
        self.stock_dict = {}
        self.current_balance_data = {}

        # 현재 활성 차트 탭과 동기화되는 호가/주문 상태
        self.current_hoga_code = None
        self.current_hoga_name = ""
        self.latest_hoga_data = {}
        self._price_initialized_for_stock = False
        self._last_limit_price = 0

        self.setup_menus()
        self.setup_right_panel()
        self.setup_central_chart()
        self.setup_bottom_ticker()

    def setup_menus(self):
        menubar = self.menuBar()

        view_menu = menubar.addMenu("보기(V)")
        show_right_action = QAction("종목 검색 및 주문 패널 열기", self)
        show_right_action.triggered.connect(
            lambda: self.right_dock.show() if self.right_dock else None
        )
        view_menu.addAction(show_right_action)

        sys_menu = menubar.addMenu("시스템(S)")
        update_action = QAction("수동 버전 확인 및 업데이트", self)
        sys_menu.addAction(update_action)

        algo_action = QAction("알고리즘 및 서버 설정", self)
        algo_action.triggered.connect(self.open_algo_settings)
        sys_menu.addAction(algo_action)

    def setup_central_chart(self):
        central_widget = QWidget()
        central_layout = QVBoxLayout(central_widget)
        central_layout.setContentsMargins(0, 0, 0, 0)

        main_toolbar = QToolBar("메인 도구")
        main_toolbar.setMovable(False)
        main_toolbar.setStyleSheet("background-color: #252526; border-bottom: 1px solid #333;")

        balance_btn = QPushButton("💲내 잔고 현황 ")
        balance_btn.setStyleSheet(
            "background-color: #2b5797; color: white; font-weight: bold; padding: 6px 12px; margin: 2px;"
        )
        balance_btn.clicked.connect(self.open_balance_dialog)
        main_toolbar.addWidget(balance_btn)

        central_layout.addWidget(main_toolbar)
        
        self.chart_tabs = QTabWidget()
        self.chart_tabs.setTabsClosable(True)
        self.chart_tabs.tabCloseRequested.connect(self.close_chart_tab)
        self.chart_tabs.currentChanged.connect(self.on_chart_tab_changed)


        central_layout.addWidget(self.chart_tabs)
        self.setCentralWidget(central_widget)

    def close_chart_tab(self, index):
        tab = self.chart_tabs.widget(index)
        closed_code = tab.stock_code if isinstance(tab, SingleChartTab) else None
        self.chart_tabs.removeTab(index)

        # 동일 종목의 다른 탭이 없으면 실시간 웹소켓 구독 해지
        if closed_code and hasattr(self, "ws_worker"):
            still_open = any(
                isinstance(self.chart_tabs.widget(i), SingleChartTab)
                and self.chart_tabs.widget(i).stock_code == closed_code
                for i in range(self.chart_tabs.count())
            )
            if not still_open:
                self.ws_worker.unsubscribe(closed_code)
        if self.chart_tabs.count() == 0:    
            self._clear_active_stock_panel()

    def open_balance_dialog(self):
        dialog = BalanceDialog(self, self.api)
        dialog.exec()

    def setup_right_panel(self):
        self.right_dock = QDockWidget("종목 검색 및 주문", self)
        self.right_dock.setAllowedAreas(Qt.RightDockWidgetArea)
        self.right_dock.setMinimumWidth(460)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setSpacing(10)

        # 1. 종목 검색 및 계층형 관심종목
        search_layout = QHBoxLayout()
        search_layout.addWidget(QLabel("종목검색:"))
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("종목명 또는 코드 검색 후 Enter")
        self.search_box.returnPressed.connect(self.search_stock_action)
        search_layout.addWidget(self.search_box)
        layout.addLayout(search_layout)

        fav_header = QHBoxLayout()
        fav_header.addWidget(QLabel("관심종목 그룹"))
        add_grp_btn = QPushButton("+")
        add_grp_btn.setFixedSize(24, 24)
        add_grp_btn.setToolTip("새 최상위 관심종목 폴더 추가")
        add_grp_btn.clicked.connect(self.add_watchlist_group)
        fav_header.addStretch()
        fav_header.addWidget(add_grp_btn)
        layout.addLayout(fav_header)

        self.fav_tree = WatchlistTreeWidget(self)
        self.fav_tree.setMaximumHeight(150)
        layout.addWidget(self.fav_tree)
        self.load_watchlist_to_tree()

        # 2. 5호가창 및 매수/매도 주문 패널 병렬 배치
                # 2. 실시간 5호가창(잔량 가로막대 포함) 및 [일반주문 | 소수점] 주문 패널 병렬 배치
        hoga_order_layout = QHBoxLayout()

        self.hoga_table = QTableWidget(10, 3)
        self.hoga_table.setHorizontalHeaderLabels(["매도잔량", "호가", "매수잔량"])
        self.hoga_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.hoga_table.verticalHeader().setVisible(False)
        self.hoga_table.verticalHeader().setDefaultSectionSize(25)
        self.hoga_table.setShowGrid(True)
        self.hoga_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.hoga_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.hoga_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.hoga_table.setStyleSheet("""
            QTableWidget {
                background-color: #1e1e1e;
                gridline-color: #333336;
                border: 1px solid #444444;
                font-size: 12px;
            }
            QHeaderView::section {
                background-color: #2d2d30;
                color: #d4d4d4;
                border: 1px solid #444444;
                padding: 3px;
                font-weight: bold;
            }
        """)
        self.hoga_delegate = HogaVolumeBarDelegate(self.hoga_table)
        self.hoga_table.setItemDelegate(self.hoga_delegate)
        self.hoga_table.cellClicked.connect(self.on_hoga_cell_clicked)
        hoga_order_layout.addWidget(self.hoga_table, stretch=11)

        # 우측 주문 패널 (상단 종목 표시 + 일반주문 / 소수점 탭)
        order_group = QGroupBox("주문")
        order_group_layout = QVBoxLayout(order_group)
        order_group_layout.setContentsMargins(8, 8, 8, 8)
        order_group_layout.setSpacing(6)

        self.lbl_order_stock = QLabel("종목: 미선택")
        self.lbl_order_stock.setStyleSheet(
            "color: #ffcc00; font-weight: bold; font-size: 12px; padding: 2px 0;"
        )
        order_group_layout.addWidget(self.lbl_order_stock)

        self.order_mode_tabs = QTabWidget()
        self.order_mode_tabs.setStyleSheet("""
            QTabWidget::pane {
                border: 1px solid #444444;
                background-color: #1e1e1e;
                top: -1px;
            }
            QTabBar::tab {
                background-color: #252528;
                color: #8e8e93;
                border: 1px solid #3c3c3f;
                border-bottom: none;
                border-top-left-radius: 4px;
                border-top-right-radius: 4px;
                padding: 6px 14px;
                margin-right: 2px;
                font-weight: bold;
            }
            QTabBar::tab:hover:!selected {
                background-color: #323236;
                color: #d4d4d8;
            }
            QTabBar::tab:selected {
                background-color: #2b5797;
                color: #ffffff;
                border: 1px solid #4c8cff;
                border-top: 2px solid #60a5fa;
                border-bottom: none;
            }
        """)

        def make_field_label(text):
            lbl = QLabel(text)
            lbl.setFixedWidth(46)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet(
                "background-color: #2d2d30; color: #d4d4d4; border: 1px solid #444444; "
                "border-radius: 2px; padding: 4px 2px; font-size: 11px; font-weight: bold;"
            )
            return lbl
        
        # --- 탭 1: 일반주문 (온주 정수 매매) ---
        regular_tab = QWidget()
        regular_layout = QVBoxLayout(regular_tab)
        regular_layout.setContentsMargins(6, 8, 6, 6)
        regular_layout.setSpacing(6)

        reg_grid = QGridLayout()
        reg_grid.setHorizontalSpacing(6)
        reg_grid.setVerticalSpacing(6)

        # 행 0: 주문 유형
        self.order_type = QComboBox()
        self.order_type.addItems(["지정가", "시장가", "조건부지정가"])
        self.order_type.currentTextChanged.connect(self.on_order_type_changed)
        reg_grid.addWidget(make_field_label("유형"), 0, 0)
        reg_grid.addWidget(self.order_type, 0, 1)

        # 행 1: 단가 (제목 셀과 숫자/단위 셀 분리)
        self.price_spin = QSpinBox()
        self.price_spin.setSuffix(" 원")
        self.price_spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.price_spin.setRange(0, 10_000_000)
        self.price_spin.setSingleStep(100)
        self.price_spin.setGroupSeparatorShown(True)
        self.price_spin.valueChanged.connect(self.on_order_price_changed)
        reg_grid.addWidget(make_field_label("단가"), 1, 0)
        reg_grid.addWidget(self.price_spin, 1, 1)

        # 행 2: 호가 원클릭 맞춤 버튼 (숫자 셀 폭에 맞춰 정렬)
        quick_price_row = QHBoxLayout()
        quick_price_row.setSpacing(4)
        self.btn_set_ask1 = QPushButton("매도1호가")
        self.btn_set_ask1.setStyleSheet(
            "background-color: #1f2d42; color: #8cc2ff; padding: 3px; font-size: 11px;"
        )
        self.btn_set_ask1.clicked.connect(lambda: self._apply_quick_hoga("ask1"))

        self.btn_set_bid1 = QPushButton("매수1호가")
        self.btn_set_bid1.setStyleSheet(
            "background-color: #421f24; color: #ff8a8a; padding: 3px; font-size: 11px;"
        )
        self.btn_set_bid1.clicked.connect(lambda: self._apply_quick_hoga("bid1"))
        quick_price_row.addWidget(self.btn_set_ask1)
        quick_price_row.addWidget(self.btn_set_bid1)
        reg_grid.addLayout(quick_price_row, 2, 1)

        # 행 3: 수량 (제목 셀과 숫자/단위 셀 분리)
        self.qty_spin = QSpinBox()
        self.qty_spin.setSuffix(" 주")
        self.qty_spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.qty_spin.setRange(1, 1_000_000)
        self.qty_spin.setGroupSeparatorShown(True)
        self.qty_spin.valueChanged.connect(self.on_order_qty_changed)
        reg_grid.addWidget(make_field_label("수량"), 3, 0)
        reg_grid.addWidget(self.qty_spin, 3, 1)

        regular_layout.addLayout(reg_grid)

        self.lbl_est_amount = QLabel("예상금액: 0원")
        self.lbl_est_amount.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_est_amount.setStyleSheet(
            "color: #d4d4d8; font-size: 11px; font-weight: bold; padding: 2px;"
        )
        regular_layout.addWidget(self.lbl_est_amount)

        order_btn_row = QHBoxLayout()
        order_btn_row.setSpacing(6)
        self.buy_btn = QPushButton("매 수")
        self.buy_btn.setStyleSheet(
            "background-color: #3b1e1e; color: #ff4c4c; font-weight: bold; padding: 10px;"
        )
        self.sell_btn = QPushButton("매 도")
        self.sell_btn.setStyleSheet(
            "background-color: #1e253b; color: #4c8cff; font-weight: bold; padding: 10px;"
        )
        self.buy_btn.clicked.connect(lambda: self.submit_regular_order("buy"))
        self.sell_btn.clicked.connect(lambda: self.submit_regular_order("sell"))


        order_btn_row.addWidget(self.buy_btn)
        order_btn_row.addWidget(self.sell_btn)
        regular_layout.addLayout(order_btn_row)
        regular_layout.addStretch()

        self.order_mode_tabs.addTab(regular_tab, "일반주문")

        # --- 탭 2: 소수점 주문 (제목 셀과 금액/수량 숫자 셀 분리) ---
        fractional_tab = QWidget()
        frac_layout = QVBoxLayout(fractional_tab)
        frac_layout.setContentsMargins(6, 8, 6, 6)
        frac_layout.setSpacing(6)

        frac_grid = QGridLayout()
        frac_grid.setHorizontalSpacing(6)
        frac_grid.setVerticalSpacing(6)

        # 행 0: 기준 선택
        self.frac_unit_combo = QComboBox()
        self.frac_unit_combo.addItems(["금액 기준 (1,000원)", "수량 기준 (0.001주)"])
        self.frac_unit_combo.currentIndexChanged.connect(self.on_fractional_mode_changed)
        frac_grid.addWidget(make_field_label("기준"), 0, 0)
        frac_grid.addWidget(self.frac_unit_combo, 0, 1)

        # 행 1: 동적 제목 셀("금액" <-> "수량") + 숫자 입력 셀
        self.lbl_frac_field = make_field_label("금액")
        frac_grid.addWidget(self.lbl_frac_field, 1, 0)

        self.frac_amount_spin = QSpinBox()
        self.frac_amount_spin.setSuffix(" 원")
        self.frac_amount_spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.frac_amount_spin.setRange(1_000, 100_000_000)
        self.frac_amount_spin.setSingleStep(1_000)
        self.frac_amount_spin.setValue(10_000)
        self.frac_amount_spin.setGroupSeparatorShown(True)
        self.frac_amount_spin.valueChanged.connect(self.update_order_summary)
        frac_grid.addWidget(self.frac_amount_spin, 1, 1)

        self.frac_qty_spin = QDoubleSpinBox()
        self.frac_qty_spin.setSuffix(" 주")
        self.frac_qty_spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.frac_qty_spin.setDecimals(3)
        self.frac_qty_spin.setRange(0.001, 10_000.000)
        self.frac_qty_spin.setSingleStep(0.100)
        self.frac_qty_spin.setValue(0.500)
        self.frac_qty_spin.valueChanged.connect(self.update_order_summary)
        self.frac_qty_spin.hide()
        frac_grid.addWidget(self.frac_qty_spin, 1, 1)

        frac_layout.addLayout(frac_grid)

        self.lbl_frac_est = QLabel("예상 환산: 호가 수신 대기 중")
        self.lbl_frac_est.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_frac_est.setStyleSheet("color: #d4d4d8; font-size: 11px;")
        frac_layout.addWidget(self.lbl_frac_est)

        frac_notice = QLabel("※ 소수점 매매는 실전 계좌 전용 TR 연동 단계에서 활성화됩니다.")
        frac_notice.setWordWrap(True)
        frac_notice.setStyleSheet("color: #9ca3af; font-size: 10px;")
        frac_layout.addWidget(frac_notice)

        frac_btn_row = QHBoxLayout()
        frac_btn_row.setSpacing(6)
        self.frac_buy_btn = QPushButton("소수점 매수")
        self.frac_buy_btn.setEnabled(False)
        self.frac_buy_btn.setStyleSheet(
            "background-color: #2d2424; color: #8c5a5a; font-weight: bold; padding: 8px;"
        )
        self.frac_sell_btn = QPushButton("소수점 매도")
        self.frac_sell_btn.setEnabled(False)
        self.frac_sell_btn.setStyleSheet(
            "background-color: #242833; color: #5a708c; font-weight: bold; padding: 8px;"
        )
        frac_btn_row.addWidget(self.frac_buy_btn)
        frac_btn_row.addWidget(self.frac_sell_btn)
        frac_layout.addLayout(frac_btn_row)
        frac_layout.addStretch()

        self.order_mode_tabs.addTab(fractional_tab, "소수점")

        order_group_layout.addWidget(self.order_mode_tabs)
        hoga_order_layout.addWidget(order_group, stretch=10)
        layout.addLayout(hoga_order_layout)


        # 3. 미체결 내역 테이블
        self.unfilled_tabs = QTabWidget()
        self.unfilled_table = QTableWidget(1, 7)
        self.unfilled_table.setHorizontalHeaderLabels([
            "주문번호", "종목명", "구분", "단가", "잔량", "상태", "작업"
        ])
        self.unfilled_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.unfilled_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.unfilled_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.unfilled_table.verticalHeader().setVisible(False)

        btn_widget = QWidget()
        btn_layout = QHBoxLayout(btn_widget)
        btn_layout.setContentsMargins(2, 2, 2, 2)
        btn_layout.setSpacing(4)

        modify_btn = QPushButton("정정")
        modify_btn.setStyleSheet(
            "background-color: #3a5c43; color: #a4d4b4; border-radius: 2px;"
        )
        cancel_btn = QPushButton("취소")
        cancel_btn.setStyleSheet(
            "background-color: #5c553a; color: #d4c8a4; border-radius: 2px;"
        )
        btn_layout.addWidget(modify_btn)
        btn_layout.addWidget(cancel_btn)

        self.unfilled_table.setCellWidget(0, 6, btn_widget)
        self.unfilled_tabs.addTab(self.unfilled_table, "미체결 내역")
        layout.addWidget(self.unfilled_tabs)

        self.right_dock.setWidget(container)
        self.addDockWidget(Qt.RightDockWidgetArea, self.right_dock)

    def setup_bottom_ticker(self):
        self.statusbar = QStatusBar()
        self.setStatusBar(self.statusbar)

        self.ticker_label = QLabel()
        self.ticker_label.setStyleSheet("color: #ff9900; font-weight: bold; font-size: 13px;")
        self.statusbar.addWidget(self.ticker_label)

        self.ticker_messages = []
        self.current_ticker_idx = 0
        self.update_ticker()

        self.ticker_timer = QTimer(self)
        self.ticker_timer.timeout.connect(self.update_ticker)
        self.ticker_timer.start(3000)

    def update_ticker(self):
        if self.ticker_messages:
            self.ticker_label.setText("  ▶  " + self.ticker_messages[self.current_ticker_idx])
            self.current_ticker_idx = (self.current_ticker_idx + 1) % len(self.ticker_messages)

    def open_algo_settings(self):
        dialog = AlgoSettingsDialog(self)
        dialog.exec()

    # --------------------------------------------------------------------------
    # 관심종목 계층 구조 동기화 및 메뉴 빌더
    # --------------------------------------------------------------------------
    def load_watchlist_to_tree(self):
        self.fav_tree.clear()
        nodes = load_watchlist()

        def build_nodes(parent_widget, node_list):
            for node in node_list:
                if node.get("type") == "folder":
                    item = QTreeWidgetItem(parent_widget, [f"📁 {node['name']}"])
                    item.setData(0, WatchlistTreeWidget.ROLE_TYPE, "folder")
                    build_nodes(item, node.get("children", []))
                    item.setExpanded(node.get("expanded", True))
                elif node.get("type") == "stock":
                    item = QTreeWidgetItem(parent_widget, [f"{node['name']} ({node['code']})"])
                    item.setData(0, WatchlistTreeWidget.ROLE_TYPE, "stock")
                    item.setData(0, WatchlistTreeWidget.ROLE_CODE, node["code"])

        build_nodes(self.fav_tree, nodes)

    def sync_and_save_watchlist(self):
        def serialize_children(parent_item):
            res = []
            count = (
                parent_item.topLevelItemCount()
                if parent_item is self.fav_tree
                else parent_item.childCount()
            )
            for i in range(count):
                child = (
                    parent_item.topLevelItem(i)
                    if parent_item is self.fav_tree
                    else parent_item.child(i)
                )
                n_type = child.data(0, WatchlistTreeWidget.ROLE_TYPE)
                if n_type == "folder":
                    res.append({
                        "type": "folder",
                        "name": child.text(0).replace("📁 ", "", 1),
                        "expanded": child.isExpanded(),
                        "children": serialize_children(child)
                    })
                elif n_type == "stock":
                    res.append({
                        "type": "stock",
                        "name": child.text(0).split(" (")[0],
                        "code": child.data(0, WatchlistTreeWidget.ROLE_CODE)
                    })
            return res

        save_watchlist(serialize_children(self.fav_tree))

    def add_watchlist_group(self):
        name, ok = QInputDialog.getText(self, "폴더 추가", "새 관심종목 폴더 이름:")
        if ok and name.strip():
            item = QTreeWidgetItem(self.fav_tree, [f"📁 {name.strip()}"])
            item.setData(0, WatchlistTreeWidget.ROLE_TYPE, "folder")
            self.sync_and_save_watchlist()

    def populate_watchlist_menu(self, target_menu, stock_code):
        """하위 폴더 계층 구조를 그대로 반영한 차트 우클릭 추가 메뉴를 구성합니다."""
        def build_menu(menu, parent_item):
            count = (
                parent_item.topLevelItemCount()
                if parent_item is self.fav_tree
                else parent_item.childCount()
            )
            for i in range(count):
                child = (
                    parent_item.topLevelItem(i)
                    if parent_item is self.fav_tree
                    else parent_item.child(i)
                )
                if child.data(0, WatchlistTreeWidget.ROLE_TYPE) == "folder":
                    has_subfolders = any(
                        child.child(j).data(0, WatchlistTreeWidget.ROLE_TYPE) == "folder"
                        for j in range(child.childCount())
                    )
                    folder_title = child.text(0)
                    if has_subfolders:
                        sub_menu = menu.addMenu(folder_title)
                        add_here = QAction("📥 이 폴더에 바로 추가", self)
                        add_here.triggered.connect(
                            lambda checked=False, f=child: self.add_stock_to_folder_item(f, stock_code)
                        )
                        sub_menu.addAction(add_here)
                        sub_menu.addSeparator()
                        build_menu(sub_menu, child)
                    else:
                        act = QAction(folder_title, self)
                        act.triggered.connect(
                            lambda checked=False, f=child: self.add_stock_to_folder_item(f, stock_code)
                        )
                        menu.addAction(act)

        build_menu(target_menu, self.fav_tree)

    def add_stock_to_folder_item(self, folder_item, stock_code):
        stock_name = stock_code
        for k, v in self.stock_dict.items():
            if v == stock_code and " (" not in k and k != stock_code:
                stock_name = k
                break

        for j in range(folder_item.childCount()):
            ch = folder_item.child(j)
            if (
                ch.data(0, WatchlistTreeWidget.ROLE_TYPE) == "stock"
                and ch.data(0, WatchlistTreeWidget.ROLE_CODE) == stock_code
            ):
                return

        ch = QTreeWidgetItem(folder_item, [f"{stock_name} ({stock_code})"])
        ch.setData(0, WatchlistTreeWidget.ROLE_TYPE, "stock")
        ch.setData(0, WatchlistTreeWidget.ROLE_CODE, stock_code)
        folder_item.setExpanded(True)
        self.sync_and_save_watchlist()
        folder_name = folder_item.text(0).replace("📁 ", "", 1)
        self.statusbar.showMessage(f"[{folder_name}] 폴더에 {stock_name} 추가 완료", 3000)

    # --------------------------------------------------------------------------
    # 초기화, 검색, 차트 탭 전환 및 실시간 데이터 연동
    # --------------------------------------------------------------------------
    def fetch_initial_data(self):
        """앱 시작 시 잔고와 전 종목 마스터 리스트를 백그라운드에서 불러옵니다."""
        self.statusbar.showMessage("시스템 초기화 및 데이터 로딩 중...")
        self.init_worker = SystemInitWorker(self.api)
        self.init_worker.finished.connect(self.update_initial_ui)
        self.init_worker.start()

    def update_initial_ui(self, success, balance_data, master_list):
        if not success:
            self.statusbar.showMessage("초기화 통신 에러 발생", 5000)
            return

        self.current_balance_data = balance_data
        self.stock_dict = {}

        for stock_str in master_list:
            try:
                name, code_with_bracket = stock_str.split(" (")
                code = code_with_bracket.replace(")", "")
                self.stock_dict[stock_str] = code
                self.stock_dict[name] = code
                self.stock_dict[code] = code
            except ValueError:
                continue

        if master_list:
            model = QStringListModel(master_list)
            completer = QCompleter()
            completer.setModel(model)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            completer.setFilterMode(Qt.MatchContains)
            self.search_box.setCompleter(completer)
            self.statusbar.showMessage(f"초기화 완료 (종목 {len(master_list)}개 로드)", 3000)



    def _resolve_stock_name(self, stock_code):
        for k, v in self.stock_dict.items():
            if v == stock_code and " (" not in k and k != stock_code:
                return k
        return stock_code

    def search_stock_action(self):
        search_text = self.search_box.text().strip()
        if not search_text:
            return

        stock_code = self.stock_dict.get(search_text)
        if stock_code:
            self.statusbar.showMessage(f"[{stock_code}] 데이터 조회 중...", 3000)
            self.search_box.clearFocus()
            stock_name = search_text.split(" (")[0]
            if stock_name == stock_code:
                stock_name = self._resolve_stock_name(stock_code)
            self.open_or_focus_chart_tab(stock_code, stock_name)
        else:
            self.statusbar.showMessage(f"해당 종목을 찾을 수 없습니다: {search_text}", 5000)

    def open_or_focus_chart_tab(self, stock_code, stock_name):
        """이미 열린 탭이 있으면 포커스만 이동하고, 없으면 5분봉 기본 탭을 생성합니다."""
        if hasattr(self, "ws_worker"):
            self.ws_worker.subscribe(stock_code)

        prev_idx = self.chart_tabs.currentIndex()
        target_idx = -1

        for i in range(self.chart_tabs.count()):
            tab = self.chart_tabs.widget(i)
            if isinstance(tab, SingleChartTab) and tab.stock_code == stock_code:
                target_idx = i
                break

        if target_idx == -1:
            new_tab = SingleChartTab(self, stock_code, initial_tf="분봉(5분)")
            target_idx = self.chart_tabs.addTab(new_tab, f"{stock_name} ({stock_code})")

        self.chart_tabs.setCurrentIndex(target_idx)

        if prev_idx == target_idx and self.current_hoga_code != stock_code:
            self.sync_active_stock(stock_code, stock_name)

    def on_chart_tab_changed(self, index):
        """차트 탭 전환 시 우측 호가창, 주문 종목, 실시간 호가(0D) 구독을 자동 동기화합니다."""
        if index < 0:
            self._clear_active_stock_panel()
            return

        tab = self.chart_tabs.widget(index)
        if not isinstance(tab, SingleChartTab):
            return

        tab_title = self.chart_tabs.tabText(index)
        stock_name = tab_title.split(" (")[0]
        self.sync_active_stock(tab.stock_code, stock_name)

    def sync_active_stock(self, stock_code, stock_name):
        """활성 종목 변경 시 1회성 초기 호가 스냅샷 조회와 실시간 0D 호가 구독을 교체합니다."""
        self.current_hoga_code = stock_code
        self.current_hoga_name = stock_name
        self.latest_hoga_data = {}
        self._price_initialized_for_stock = False
        self._last_limit_price = 0

        self.lbl_order_stock.setText(f"종목: {stock_name} ({stock_code})")
        self.hoga_table.clearContents()

        if self.order_type.currentText() != "시장가":
            self._set_order_price(0)
        self.update_order_summary()

        if hasattr(self, "ws_worker"):
            self.ws_worker.subscribe_hoga(stock_code)

        self.request_hoga_snapshot(stock_code)

    def _clear_active_stock_panel(self):
        """모든 차트 탭이 닫혔을 때 우측 호가창과 주문 패널을 초기화합니다."""
        self.current_hoga_code = None
        self.current_hoga_name = ""
        self.latest_hoga_data = {}
        self._price_initialized_for_stock = False
        self._last_limit_price = 0

        self.lbl_order_stock.setText("종목: 미선택")
        self.hoga_table.clearContents()
        if self.order_type.currentText() != "시장가":
            self._set_order_price(0)
        self.update_order_summary()

        if hasattr(self, "ws_worker"):
            self.ws_worker.unsubscribe_hoga()

    def _get_reference_hoga_price(self, side="ask1"):
        ask_prices = self.latest_hoga_data.get("ask_prices", [])
        bid_prices = self.latest_hoga_data.get("bid_prices", [])
        ask1 = ask_prices[-1] if ask_prices else 0
        bid1 = bid_prices[0] if bid_prices else 0

        if side == "bid1":
            return bid1 if bid1 > 0 else ask1
        return ask1 if ask1 > 0 else bid1

    def _set_order_price(self, price):
        price = max(0, int(price))
        self.price_spin.blockSignals(True)
        self.price_spin.setSingleStep(get_krx_tick_size(price) if price > 0 else 100)
        self.price_spin.setValue(price)
        self.price_spin.blockSignals(False)
        if price > 0:
            self._last_limit_price = price
        self.update_order_summary()

    def _apply_quick_hoga(self, side):
        ref_price = self._get_reference_hoga_price(side)
        if ref_price <= 0:
            return
        if self.order_type.currentText() == "시장가":
            self.order_type.setCurrentText("지정가")
        self._price_initialized_for_stock = True
        self._set_order_price(ref_price)

    def on_hoga_cell_clicked(self, row, col):
        price_item = self.hoga_table.item(row, 1)
        if not price_item:
            return
        clicked_price = price_item.data(HogaVolumeBarDelegate.ROLE_HOGA_PRICE)
        if not clicked_price or clicked_price <= 0:
            return

        if self.order_type.currentText() == "시장가":
            self.order_type.setCurrentText("지정가")

        self._price_initialized_for_stock = True
        self._set_order_price(clicked_price)

    def on_order_type_changed(self, order_type_text):
        is_market = (order_type_text == "시장가")
        if is_market:
            if self.price_spin.value() > 0:
                self._last_limit_price = self.price_spin.value()
            self.price_spin.blockSignals(True)
            self.price_spin.setSpecialValueText("시장가")
            self.price_spin.setValue(0)
            self.price_spin.setEnabled(False)
            self.price_spin.blockSignals(False)
        else:
            restore_price = self._last_limit_price or self._get_reference_hoga_price("ask1")
            self.price_spin.blockSignals(True)
            self.price_spin.setSpecialValueText("")
            self.price_spin.setEnabled(True)
            self.price_spin.setSingleStep(
                get_krx_tick_size(restore_price) if restore_price > 0 else 100
            )
            self.price_spin.setValue(restore_price)
            self.price_spin.blockSignals(False)

        self.update_order_summary()

    def on_order_price_changed(self, value):
        if value > 0:
            self._last_limit_price = value
            self._price_initialized_for_stock = True
            self.price_spin.setSingleStep(get_krx_tick_size(value))
        self.update_order_summary()

    def on_order_qty_changed(self, qty):
        if self.order_type.currentText() != "시장가" and self.price_spin.value() == 0:
            ref_price = self._get_reference_hoga_price("ask1")
            if ref_price > 0:
                self._price_initialized_for_stock = True
                self._set_order_price(ref_price)
                return
        self.update_order_summary()

    def on_fractional_mode_changed(self, idx):
        is_amount_mode = (idx == 0)
        self.lbl_frac_field.setText("금액" if is_amount_mode else "수량")
        self.frac_amount_spin.setVisible(is_amount_mode)
        self.frac_qty_spin.setVisible(not is_amount_mode)
        self.update_order_summary()

    def update_order_summary(self):
        qty = self.qty_spin.value()
        ref_price = self._get_reference_hoga_price("ask1")

        if self.order_type.currentText() == "시장가":
            if ref_price > 0:
                self.lbl_est_amount.setText(f"예상금액: 약 {ref_price * qty:,}원 (시장가)")
            else:
                self.lbl_est_amount.setText("예상금액: 시장가 체결")
        else:
            unit_price = self.price_spin.value()
            self.lbl_est_amount.setText(f"예상금액: {unit_price * qty:,}원")

        if ref_price > 0:
            if self.frac_unit_combo.currentIndex() == 0:
                est_shares = self.frac_amount_spin.value() / ref_price
                self.lbl_frac_est.setText(f"예상 수량: 약 {est_shares:.3f}주 (기준 {ref_price:,}원)")
            else:
                est_won = int(round(self.frac_qty_spin.value() * ref_price))
                self.lbl_frac_est.setText(f"예상 금액: 약 {est_won:,}원 (기준 {ref_price:,}원)")
        else:
            self.lbl_frac_est.setText("예상 환산: 호가 수신 대기 중")

    def _push_ticker_notice(self, message): 
        """하단 티커 및 상태바에 최신 주문/체결 알림을 즉시 반영합니다."""
        self.ticker_messages.insert(0, message)
        self.ticker_messages = self.ticker_messages[:15]
        self.current_ticker_idx = 0
        self.ticker_label.setText("  ▶  " + message)
        self.statusbar.showMessage(message, 6000)

    def submit_regular_order(self, side):
        """일반주문(온주) 유효성 검사 후 확인 팝업을 거쳐 매수/매도 주문을 전송합니다."""
        if not self.current_hoga_code:
            QMessageBox.warning(self, "주문 불가", "먼저 차트 탭에서 주문할 종목을 선택해 주세요.")
            return

        order_type_text = self.order_type.currentText()
        trde_tp_map = {"지정가": "0", "시장가": "3", "조건부지정가": "5"}
        trde_tp = trde_tp_map.get(order_type_text, "0")

        qty = self.qty_spin.value()
        price = 0 if trde_tp == "3" else self.price_spin.value()

        # 지정가/조건부지정가 단가 및 KRX 호가단위 검증
        if trde_tp != "3":
            if price <= 0:
                QMessageBox.warning(self, "단가 오류", "주문 단가는 0원보다 커야 합니다.")
                return
            tick = get_krx_tick_size(price)
            if price % tick != 0:
                QMessageBox.warning(
                    self,
                    "호가 단위 오류",
                    f"{price:,}원은 KRX 호가 단위({tick:,}원)에 맞지 않습니다.\n"
                    f"호가 단위에 맞춰 단가를 조정해 주세요."
                )
                return

        side_kor = "매수" if side == "buy" else "매도"
        price_desc = "시장가" if trde_tp == "3" else f"{price:,}원"
        est_desc = (
            "시장가 체결"
            if trde_tp == "3"
            else f"{price * qty:,}원"
        )

        confirm = QMessageBox.question(
            self,
            f"{side_kor} 주문 확인",
            f"종목: {self.current_hoga_name} ({self.current_hoga_code})\n"
            f"구분: {side_kor} ({order_type_text})\n"
            f"단가: {price_desc}\n"
            f"수량: {qty:,}주\n"
            f"예상금액: {est_desc}\n\n"
            f"주문을 전송하시겠습니까?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        if confirm != QMessageBox.Yes:
            return

        # 중복 주문 방지 잠금
        self.buy_btn.setEnabled(False)
        self.sell_btn.setEnabled(False)
        self.statusbar.showMessage(
            f"[주문전송] {self.current_hoga_name} {side_kor} {qty:,}주 요청 중..."
        )

        self.order_worker = OrderWorker(
            self.api,
            side=side,
            stock_code=self.current_hoga_code,
            stock_name=self.current_hoga_name,
            qty=qty,
            price=price,
            trde_tp=trde_tp
        )
        self.order_worker.finished.connect(self.on_order_result)
        self.order_worker.start()

    def on_order_result(self, success, info):
        """REST 주문 요청 결과를 UI에 통보하고 버튼 잠금을 해제합니다."""
        self.buy_btn.setEnabled(True)
        self.sell_btn.setEnabled(True)

        side_kor = "매수" if info["side"] == "buy" else "매도"
        stk_nm = info["stock_name"]
        qty = info["qty"]
        price_txt = "시장가" if info["trde_tp"] == "3" else f"{info['price']:,}원"

        if success:
            ord_no = info.get("ord_no", "")
            msg = f"[주문접수] {stk_nm} {side_kor} {qty:,}주 @ {price_txt} (주문번호: {ord_no})"
            self._push_ticker_notice(msg)
        else:
            err_msg = info.get("return_msg") or "알 수 없는 오류"
            msg = f"[주문실패] {stk_nm} {side_kor} 거절: {err_msg}"
            self._push_ticker_notice(msg)
            QMessageBox.warning(self, "주문 실패", f"{stk_nm} {side_kor} 주문이 거절되었습니다.\n\n사유: {err_msg}")

    def on_order_notice(self, notice):
        """웹소켓 00(주문체결) 실시간 통보를 하단 티커 및 상태바에 즉시 표시합니다."""
        status = notice.get("ord_status", "")
        gubun = notice.get("ord_gubun", "")
        stk_nm = notice.get("stk_nm", "")
        ord_no = notice.get("ord_no", "")
        exec_qty = notice.get("exec_qty", 0)
        exec_price = notice.get("exec_price", 0)
        unfilled = notice.get("unfilled_qty", 0)

        if status == "체결" and exec_qty > 0:
            msg = (
                f"[체결통보] {stk_nm} {gubun} {exec_qty:,}주 @ {exec_price:,}원 "
                f"(잔량: {unfilled:,}주 | 주문번호: {ord_no})"
            )
        else:
            ord_qty = notice.get("ord_qty", 0)
            ord_price = notice.get("ord_price", 0)
            msg = (
                f"[주문통보:{status}] {stk_nm} {gubun} {ord_qty:,}주 @ {ord_price:,}원 "
                f"(주문번호: {ord_no})"
            )
        self._push_ticker_notice(msg)


    def on_realtime_tick(self, stock_code, price, tick_vol, exec_time):
        for i in range(self.chart_tabs.count()):
            tab = self.chart_tabs.widget(i)
            if isinstance(tab, SingleChartTab) and tab.stock_code == stock_code:
                tab.update_realtime_tick(price, tick_vol, exec_time)

    def on_realtime_hoga(self, stock_code, data):
        """웹소켓 실시간 호가(0D) 패킷을 호가 테이블에 반영합니다."""
        self.update_hoga_table_ui(True, stock_code, data)

    def on_ws_status_changed(self, msg):
        self.statusbar.showMessage(msg, 4000)

    def closeEvent(self, event):
        if hasattr(self, "ws_worker"):
            self.ws_worker.stop()
            self.ws_worker.wait(2000)
        super().closeEvent(event)

    def request_hoga_snapshot(self, stock_code):
        if not stock_code:
            return
        self.hoga_worker = HogaDataWorker(self.api, stock_code)
        self.hoga_worker.finished.connect(self.update_hoga_table_ui)
        self.hoga_worker.start()

    def update_hoga_table_ui(self, success, stock_code, data):
        """5호가(총 10행) 기준으로 셀을 재사용하고 잔량 가로막대 비율을 갱신합니다."""
        if not success or not data or stock_code != self.current_hoga_code:
            return

        DISPLAY_LEVELS = 5
        TOTAL_ROWS = DISPLAY_LEVELS * 2

        ask_prices = data.get("ask_prices", [])
        ask_vols = data.get("ask_vols", [])
        bid_prices = data.get("bid_prices", [])
        bid_vols = data.get("bid_vols", [])

        if len(ask_prices) < DISPLAY_LEVELS or len(bid_prices) < DISPLAY_LEVELS:
            return

        self.latest_hoga_data = data

        if self.hoga_table.rowCount() != TOTAL_ROWS:
            self.hoga_table.setRowCount(TOTAL_ROWS)
            self.hoga_table.clearContents()

        disp_ask_prices = ask_prices[-DISPLAY_LEVELS:]
        disp_ask_vols = ask_vols[-DISPLAY_LEVELS:]
        disp_bid_prices = bid_prices[:DISPLAY_LEVELS]
        disp_bid_vols = bid_vols[:DISPLAY_LEVELS]

        max_vol = max(disp_ask_vols + disp_bid_vols + [1])

        def set_cell(
            row, col, text, align, fg_color=None, bg_color=None,
            vol_ratio=None, bar_side=None, hoga_price=0, bold=False
        ):
            item = self.hoga_table.item(row, col)
            if not item:
                item = QTableWidgetItem(text)
                self.hoga_table.setItem(row, col, item)
            else:
                item.setText(text)

            item.setTextAlignment(align)
            if fg_color:
                item.setForeground(QColor(fg_color))
            if bg_color:
                item.setBackground(QColor(bg_color))
            else:
                item.setBackground(QColor("#1e1e1e"))

            font = item.font()
            font.setBold(bold)
            item.setFont(font)

            item.setData(HogaVolumeBarDelegate.ROLE_VOL_RATIO, vol_ratio)
            item.setData(HogaVolumeBarDelegate.ROLE_BAR_SIDE, bar_side)
            item.setData(HogaVolumeBarDelegate.ROLE_HOGA_PRICE, hoga_price)

        for i in range(DISPLAY_LEVELS):
            p = disp_ask_prices[i]
            v = disp_ask_vols[i]
            set_cell(
                i, 0, (f"{v:,}" if v > 0 else ""), Qt.AlignRight | Qt.AlignVCenter,
                vol_ratio=(v / max_vol if v > 0 else 0.0), bar_side="ask", hoga_price=p
            )
            set_cell(
                i, 1, (f"{p:,}" if p > 0 else ""), Qt.AlignCenter,
                fg_color="#dbeafe", bg_color="#1a2b4c", hoga_price=p,
                bold=(i == DISPLAY_LEVELS - 1)
            )
            set_cell(i, 2, "", Qt.AlignCenter, hoga_price=p)

        for i in range(DISPLAY_LEVELS):
            row = i + DISPLAY_LEVELS
            p = disp_bid_prices[i]
            v = disp_bid_vols[i]
            set_cell(row, 0, "", Qt.AlignCenter, hoga_price=p)
            set_cell(
                row, 1, (f"{p:,}" if p > 0 else ""), Qt.AlignCenter,
                fg_color="#fee2e2", bg_color="#4c1a1a", hoga_price=p,
                bold=(i == 0)
            )
            set_cell(
                row, 2, (f"{v:,}" if v > 0 else ""), Qt.AlignLeft | Qt.AlignVCenter,
                vol_ratio=(v / max_vol if v > 0 else 0.0), bar_side="bid", hoga_price=p
            )

        self.hoga_table.viewport().update()

        default_price = self._get_reference_hoga_price("ask1")
        if not self._price_initialized_for_stock and default_price > 0:
            self._price_initialized_for_stock = True
            self._last_limit_price = default_price
            if self.order_type.currentText() != "시장가":
                self._set_order_price(default_price)
            else:
                self.update_order_summary()
        else:
            self.update_order_summary()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    app.setStyleSheet("""
        QWidget { background-color: #1e1e1e; color: #ffffff; }
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
            background-color: #2d2d30;
            border: 1px solid #555555;
            color: #ffffff;
        }
        QDockWidget::title { background-color: #2d2d30; text-align: center; padding: 4px; }
    """)

    kiwoom_api = KiwoomRestAPI(app_key="", app_secret="", is_mock=True)
    login_dialog = LoginDialog(kiwoom_api)

    if login_dialog.exec() == QDialog.Accepted:
        window = HTSMainWindow(api_handler=kiwoom_api)
        window.fetch_initial_data()

        window.ws_worker = KiwoomWebSocketWorker(
            token=kiwoom_api.access_token,
            is_mock=kiwoom_api.is_mock
        )

        window.ws_worker.tick_received.connect(window.on_realtime_tick)
        window.ws_worker.hoga_received.connect(window.on_realtime_hoga)
        window.ws_worker.order_notice_received.connect(window.on_order_notice)        
        window.ws_worker.status_changed.connect(window.on_ws_status_changed)
        window.ws_worker.start()

        window.show()
        sys.exit(app.exec())
    else:
        sys.exit()

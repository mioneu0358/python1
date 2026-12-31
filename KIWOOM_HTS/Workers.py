import asyncio
import json
from datetime import datetime
from queue import Queue, Empty
from PySide6.QtCore import QThread, Signal
import websockets


def _parse_abs_int(value, default=0):
    """부호(+, -)나 콤마가 포함된 문자열 수치를 양의 정수로 안전하게 변환합니다."""
    if value is None:
        return default
    text = str(value).replace(",", "").strip()
    if not text:
        return default
    try:
        return abs(int(float(text)))
    except ValueError:
        return default


class SystemInitWorker(QThread):
    """앱 초기 실행 시 잔고, 실현손익, 코스피/코스닥 전 종목 마스터 리스트를 수집합니다."""

    # (성공여부, 잔고데이터, 종목리스트) 반환
    finished = Signal(bool, dict, list)

    def __init__(self, api_handler):
        super().__init__()
        self.api = api_handler

    def run(self):
        try:
            balance_result = self.api.get_account_balance()
            today_str = datetime.now().strftime("%Y%m%d")
            realized_result = self.api.get_daily_realized_pl(today_str, today_str)

            if balance_result.get("return_code") == 0:
                balance_result["rlzt_pl"] = (
                    realized_result.get("rlzt_pl", "0")
                    if realized_result.get("return_code") == 0
                    else "0"
                )

            kospi_res = self.api.get_stock_info_list(mrkt_tp="0")
            kosdaq_res = self.api.get_stock_info_list(mrkt_tp="10")

            master_list = []
            for res in (kospi_res, kosdaq_res):
                if res.get("return_code") == 0:
                    for stock in res.get("list", []):
                        master_list.append(f"{stock['name']} ({stock['code']})")

            self.finished.emit(True, balance_result, master_list)
        except Exception as e:
            self.finished.emit(False, {"return_msg": str(e)}, [])


class KiwoomWebSocketWorker(QThread):
    """단일 웹소켓 연결에서 실시간 체결(0B, grp_no=1)과 실시간 호가(0D, grp_no=2)를 동시 수신합니다."""

    # 실시간 체결 시그널: (종목코드, 현재가, 체결량, 체결시간 HHMMSS)
    tick_received = Signal(str, int, int, str)
    # 실시간 호가 시그널: (종목코드, 호가 딕셔너리)
    hoga_received = Signal(str, dict)
    # 연결 상태 안내 시그널 (상태바 표시용)
    status_changed = Signal(str)    
    # 실시간 주문/체결 통보 시그널 (00): 파싱된 통보 딕셔너리
    order_notice_received = Signal(dict)

    REAL_WS_URL = "wss://api.kiwoom.com:10000/api/dostk/websocket"
    MOCK_WS_URL = "wss://mockapi.kiwoom.com:10000/api/dostk/websocket"

    def __init__(self, token, is_mock=True):
        super().__init__()
        self.token = token
        self.is_mock = is_mock
        self.ws_url = self.MOCK_WS_URL if is_mock else self.REAL_WS_URL

        self.subscribed_stocks = set()   # grp_no "1": 열린 모든 차트 탭의 0B 체결 구독
        self.current_hoga_stock = None   # grp_no "2": 현재 활성 탭 1개 종목의 0D 호가 구독
        self.cmd_queue = Queue()
        self.is_running = True

    def subscribe(self, stock_code):
        """새 차트 탭이 열릴 때 실시간 체결(0B) 구독 대상에 추가합니다."""
        if stock_code and stock_code not in self.subscribed_stocks:
            self.subscribed_stocks.add(stock_code)
            self.cmd_queue.put(("REG_TICK", stock_code))

    def unsubscribe(self, stock_code):
        """차트 탭을 닫을 때 실시간 체결(0B) 구독을 해지합니다."""
        if stock_code in self.subscribed_stocks:
            self.subscribed_stocks.remove(stock_code)
            self.cmd_queue.put(("REMOVE_TICK", stock_code))

    def subscribe_hoga(self, stock_code):
        """현재 보고 있는 차트 탭 종목으로 실시간 호가(0D, grp_no=2) 구독을 교체합니다."""
        if not stock_code:
            self.unsubscribe_hoga()
            return
        if stock_code != self.current_hoga_stock:
            self.current_hoga_stock = stock_code
            self.cmd_queue.put(("REG_HOGA", stock_code))

    def unsubscribe_hoga(self):
        """모든 차트 탭이 닫혔을 때 실시간 호가(0D) 구독을 해지합니다."""
        if self.current_hoga_stock:
            prev_code = self.current_hoga_stock
            self.current_hoga_stock = None
            self.cmd_queue.put(("REMOVE_HOGA", prev_code))

    def stop(self):
        """프로그램 종료 시 웹소켓 루프를 안전하게 종료합니다."""
        self.is_running = False
        self.cmd_queue.put(("STOP", None))

    def run(self):
        """QThread 내부에 독립 asyncio 이벤트 루프를 생성해 웹소켓을 실행합니다."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._connect_loop())
        finally:
            loop.close()

    async def _connect_loop(self):
        """연결 끊김 시 3초 간격으로 자동 재연결하고 구독 상태를 일괄 복구합니다."""
        while self.is_running:
            try:
                self.status_changed.emit("[웹소켓] 키움 실시간 서버 연결 시도 중...")
                async with websockets.connect(
                    self.ws_url,
                    ping_interval=None,
                    close_timeout=3
                ) as ws:
                    login_ok = await self._login(ws)
                    if not login_ok:
                        self.status_changed.emit("[웹소켓] 로그인 인증 실패 (3초 후 재시도)")
                        await asyncio.sleep(3)
                        continue

                    self.status_changed.emit("[웹소켓] 실시간 시세 서버 연결 완료")

                    # 재연결 또는 초기 접속 시 기존 구독 목록(체결 0B + 활성 호가 0D) 복원
                    self._drain_stale_commands()
                    if self.subscribed_stocks:
                        await self._send_reg_tick(ws, list(self.subscribed_stocks), refresh="1")
                    if self.current_hoga_stock:
                        await self._send_reg_hoga(ws, self.current_hoga_stock)
                    # 그룹 3: 내 계좌 실시간 주문/체결 통보(00) 자동 등록
                    await self._send_reg_order_notice(ws)

                    recv_task = asyncio.create_task(self._recv_loop(ws))
                    send_task = asyncio.create_task(self._cmd_sender_loop(ws))

                    done, pending = await asyncio.wait(
                        [recv_task, send_task],
                        return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in pending:
                        task.cancel()

            except Exception as e:
                if self.is_running:
                    self.status_changed.emit(f"[웹소켓] 연결 끊김 ({e}) - 3초 후 재연결")
                    await asyncio.sleep(3)
    async def _send_reg_order_notice(self, ws):
        """그룹 3: 계좌 실시간 주문체결 통보(00) 등록"""
        packet = {
            "trnm": "REG",
            "grp_no": "3",
            "refresh": "1",
            "data": [{"item": [""], "type": ["00"]}]
        }
        await ws.send(json.dumps(packet))


    async def _login(self, ws):
        """접속 직후 토큰 기반 LOGIN 패킷을 전송하고 인증 응답을 검증합니다."""
        login_packet = {"trnm": "LOGIN", "token": self.token}
        await ws.send(json.dumps(login_packet))

        raw_resp = await asyncio.wait_for(ws.recv(), timeout=10)
        resp = json.loads(raw_resp)
        return resp.get("trnm") == "LOGIN" and resp.get("return_code") == 0

    def _drain_stale_commands(self):
        """재연결 직후 일괄 재등록하므로 큐에 누적된 이전 구독 명령을 비웁니다."""
        while True:
            try:
                action, _ = self.cmd_queue.get_nowait()
                if action == "STOP":
                    self.is_running = False
            except Empty:
                break

    async def _send_reg_tick(self, ws, stock_codes, refresh="1"):
        """그룹 1: 실시간 체결(0B) 구독 등록"""
        packet = {
            "trnm": "REG",
            "grp_no": "1",
            "refresh": refresh,
            "data": [{"item": stock_codes, "type": ["0B"]}]
        }
        await ws.send(json.dumps(packet))

    async def _send_remove_tick(self, ws, stock_codes):
        """그룹 1: 실시간 체결(0B) 구독 해지"""
        packet = {
            "trnm": "REMOVE",
            "grp_no": "1",
            "data": [{"item": stock_codes, "type": ["0B"]}]
        }
        await ws.send(json.dumps(packet))

    async def _send_reg_hoga(self, ws, stock_code):
        """그룹 2: 실시간 호가잔량(0D) 단일 종목 교체 등록 (refresh='0')"""
        packet = {
            "trnm": "REG",
            "grp_no": "2",
            "refresh": "0",
            "data": [{"item": [stock_code], "type": ["0D"]}]
        }
        await ws.send(json.dumps(packet))

    async def _send_remove_hoga(self, ws, stock_code):
        """그룹 2: 실시간 호가잔량(0D) 구독 해지"""
        packet = {
            "trnm": "REMOVE",
            "grp_no": "2",
            "data": [{"item": [stock_code], "type": ["0D"]}]
        }
        await ws.send(json.dumps(packet))

    async def _cmd_sender_loop(self, ws):
        """UI 스레드가 큐에 넣은 구독/해지 명령을 감지해 웹소켓으로 송신합니다."""
        while self.is_running:
            try:
                action, stock_code = self.cmd_queue.get_nowait()
                if action == "STOP":
                    await ws.close()
                    return
                if action == "REG_TICK" and stock_code:
                    await self._send_reg_tick(ws, [stock_code], refresh="1")
                elif action == "REMOVE_TICK" and stock_code:
                    await self._send_remove_tick(ws, [stock_code])
                elif action == "REG_HOGA" and stock_code:
                    await self._send_reg_hoga(ws, stock_code)
                elif action == "REMOVE_HOGA" and stock_code:
                    await self._send_remove_hoga(ws, stock_code)
            except Empty:
                await asyncio.sleep(0.05)

    async def _recv_loop(self, ws):
        """서버에서 내려오는 PING 및 REAL(0B 주식체결 / 0D 주식호가잔량) 패킷을 처리합니다."""
        async for raw_msg in ws:
            if not self.is_running:
                break

            msg = json.loads(raw_msg)
            trnm = msg.get("trnm")

            if trnm == "PING":
                await ws.send(raw_msg)
                continue

            if trnm == "REAL":
                for row in msg.get("data", []):
                    rtype = row.get("type")
                    stk_cd = row.get("item", "").strip()
                    values = row.get("values", {})
                    if not stk_cd or not isinstance(values, dict):
                        continue

                    if rtype == "0B":
                        self._handle_realtime_tick(stk_cd, values)
                    elif rtype == "0D":
                        self._handle_realtime_hoga(stk_cd, values)
                    elif rtype == "00":
                        self._handle_order_notice(values)

    def _handle_order_notice(self, values):
        """00(주문체결) 실시간 통보 FID를 파싱해 UI 알림용 딕셔너리로 방출합니다."""
        raw_code = str(values.get("9001", "")).strip()
        stk_cd = raw_code[1:] if raw_code.startswith("A") else raw_code

        notice = {
            "ord_no": str(values.get("9203", "")).strip(),          # 주문번호
            "stk_cd": stk_cd,                                        # 종목코드
            "stk_nm": str(values.get("302", "")).strip() or stk_cd,  # 종목명
            "ord_gubun": str(values.get("905", "")).strip(),         # 주문구분 (+매수, -매도 등)
            "ord_status": str(values.get("913", "")).strip(),        # 주문상태 (접수, 체결, 확인)
            "ord_qty": _parse_abs_int(values.get("900"), 0),         # 주문수량
            "ord_price": _parse_abs_int(values.get("901"), 0),       # 주문단가
            "unfilled_qty": _parse_abs_int(values.get("902"), 0),    # 미체결수량
            "exec_price": _parse_abs_int(values.get("910"), 0),      # 체결가
            "exec_qty": _parse_abs_int(values.get("911"), 0),        # 체결량
            "exec_time": str(values.get("908", "")).strip()          # 주문/체결시간(HHMMSS)
        }
        self.order_notice_received.emit(notice)

    def _handle_realtime_tick(self, stk_cd, values):
        raw_price = values.get("10")
        raw_vol = values.get("15")
        if raw_price is None or raw_vol is None:
            return

        price = _parse_abs_int(raw_price, default=0)
        tick_vol = _parse_abs_int(raw_vol, default=0)
        if price <= 0:
            return

        exec_time = str(values.get("20", "")).strip() or datetime.now().strftime("%H%M%S")
        self.tick_received.emit(stk_cd, price, tick_vol, exec_time)

    def _handle_realtime_hoga(self, stk_cd, values):
        """0D(주식호가잔량) FID 41~80을 파싱해 REST 호가 포맷과 동일한 구조로 방출합니다."""
        # 매도호가 10~1호가 (FID 50 -> 41), 매도잔량 10~1호가 (FID 70 -> 61)
        ask_prices = [_parse_abs_int(values.get(str(fid))) for fid in range(50, 40, -1)]
        ask_vols = [_parse_abs_int(values.get(str(fid))) for fid in range(70, 60, -1)]

        # 매수호가 1~10호가 (FID 51 -> 60), 매수잔량 1~10호가 (FID 71 -> 80)
        bid_prices = [_parse_abs_int(values.get(str(fid))) for fid in range(51, 61)]
        bid_vols = [_parse_abs_int(values.get(str(fid))) for fid in range(71, 81)]

        if not any(ask_prices) and not any(bid_prices):
            return

        parsed_data = {
            "ask_prices": ask_prices,
            "ask_vols": ask_vols,
            "bid_prices": bid_prices,
            "bid_vols": bid_vols
        }
        self.hoga_received.emit(stk_cd, parsed_data)


class HogaDataWorker(QThread):
    """탭 전환 직후 1회성 초기 호가 스냅샷(REST ka10004)을 조회합니다."""

    finished = Signal(bool, str, dict)

    def __init__(self, api_handler, stock_code):
        super().__init__()
        self.api = api_handler
        self.stock_code = stock_code

    def run(self):
        try:
            result = self.api.get_stock_hoga(self.stock_code)

            if result.get("return_code") == 0:
                ask_prices, ask_vols = [], []
                bid_prices, bid_vols = [], []

                # 매도 호가 (10호가 -> 1호가 순서)
                for i in range(10, 1, -1):
                    ask_prices.append(_parse_abs_int(result.get(f"sel_{i}th_pre_bid", 0)))
                    ask_vols.append(_parse_abs_int(result.get(f"sel_{i}th_pre_req", 0)))

                ask_prices.append(_parse_abs_int(result.get("sel_fpr_bid", 0)))
                ask_vols.append(_parse_abs_int(result.get("sel_fpr_req", 0)))

                # 매수 호가 (1호가 -> 10호가 순서)
                bid_prices.append(_parse_abs_int(result.get("buy_fpr_bid", 0)))
                bid_vols.append(_parse_abs_int(result.get("buy_fpr_req", 0)))

                for i in range(2, 11):
                    bid_prices.append(_parse_abs_int(result.get(f"buy_{i}th_pre_bid", 0)))
                    bid_vols.append(_parse_abs_int(result.get(f"buy_{i}th_pre_req", 0)))

                parsed_data = {
                    "ask_prices": ask_prices,
                    "ask_vols": ask_vols,
                    "bid_prices": bid_prices,
                    "bid_vols": bid_vols
                }
                self.finished.emit(True, self.stock_code, parsed_data)
            else:
                self.finished.emit(False, self.stock_code, {})

        except Exception:
            self.finished.emit(False, self.stock_code, {})


class BalanceDataWorker(QThread):
    """잔고 및 당일 실현손익만 빠르게 조회하는 전용 워커입니다."""

    finished = Signal(bool, dict)

    def __init__(self, api_handler):
        super().__init__()
        self.api = api_handler

    def run(self):
        try:
            balance_result = self.api.get_account_balance()
            today_str = datetime.now().strftime("%Y%m%d")
            realized_result = self.api.get_daily_realized_pl(today_str, today_str)

            if balance_result.get("return_code") == 0:
                balance_result["rlzt_pl"] = (
                    realized_result.get("rlzt_pl", "0")
                    if realized_result.get("return_code") == 0
                    else "0"
                )
                self.finished.emit(True, balance_result)
            else:
                self.finished.emit(False, balance_result)
        except Exception as e:
            self.finished.emit(False, {"return_msg": str(e)})


class ChartDataWorker(QThread):
    """틱/분/일/주/월봉 과거 차트 데이터를 조회하고 오름차순으로 정렬해 반환합니다."""

    finished = Signal(bool, str, list)

    def __init__(self, api_handler, stock_code, timeframe):
        super().__init__()
        self.api = api_handler
        self.stock_code = stock_code
        self.timeframe = timeframe

    def run(self):
        try:
            result, api_id = self.api.get_chart_data(self.stock_code, self.timeframe)

            if result.get("return_code") == 0:
                key_map = {
                    "ka10079": "stk_tic_chart_qry",
                    "ka10080": "stk_min_pole_chart_qry",
                    "ka10081": "stk_dt_pole_chart_qry",
                    "ka10082": "stk_stk_pole_chart_qry"
                }

                target_key = key_map.get(api_id, "stk_dt_pole_chart_qry")
                raw_list = result.get(target_key, [])

                parsed_data = []
                for t, item in enumerate(raw_list):
                    o = _parse_abs_int(item.get("open_pric", 0))
                    h = _parse_abs_int(item.get("high_pric", 0))
                    l = _parse_abs_int(item.get("low_pric", 0))
                    c = _parse_abs_int(item.get("cur_prc", 0))
                    v = _parse_abs_int(item.get("trde_qty", 0))
                    time_str = item.get("dt", item.get("cntr_tm", ""))
                    parsed_data.append((t, o, h, l, c, v, time_str))

                parsed_data.reverse()
                reindexed_data = [
                    (i, row[1], row[2], row[3], row[4], row[5], row[6])
                    for i, row in enumerate(parsed_data)
                ]

                self.finished.emit(True, self.stock_code, reindexed_data)
            else:
                self.finished.emit(False, self.stock_code, [])
        except Exception:
            self.finished.emit(False, self.stock_code, [])

class OrderWorker(QThread):
    """주식 매수/매도 주문을 백그라운드에서 전송하고 결과를 반환하는 워커"""

    finished = Signal(bool, dict)

    def __init__(self, api_handler, side, stock_code, stock_name, qty, price, trde_tp):
        super().__init__()
        self.api = api_handler
        self.side = side
        self.stock_code = stock_code
        self.stock_name = stock_name
        self.qty = qty
        self.price = price
        self.trde_tp = trde_tp

    def run(self):
        payload = {
            "side": self.side,
            "stock_code": self.stock_code,
            "stock_name": self.stock_name,
            "qty": self.qty,
            "price": self.price,
            "trde_tp": self.trde_tp,
            "ord_no": "",
            "return_msg": ""
        }
        try:
            result = self.api.send_order(
                side=self.side,
                stk_cd=self.stock_code,
                ord_qty=self.qty,
                ord_uv=self.price,
                trde_tp=self.trde_tp
            )
            ok = (result.get("return_code") == 0)
            payload["ord_no"] = str(result.get("ord_no", "")).strip()
            payload["return_msg"] = str(result.get("return_msg", "")).strip()
            payload["raw"] = result
            self.finished.emit(ok, payload)
        except Exception as e:
            payload["return_msg"] = str(e)
            self.finished.emit(False, payload)

# Workers.py
import json, asyncio,websockets
from datetime import datetime
from queue import Queue, Empty
from PySide6.QtCore import QThread, Signal

class SystemInitWorker(QThread):
    # (성공여부, 잔고데이터, 종목리스트) 반환
    finished = Signal(bool, dict, list)

    def __init__(self, api_handler):
        super().__init__()
        self.api = api_handler

    def run(self):
        try:
            # 1. 잔고 및 실현손익 조회 (기존 로직)
            balance_result = self.api.get_account_balance()
            today_str = datetime.now().strftime("%Y%m%d")
            realized_result = self.api.get_daily_realized_pl(today_str, today_str)
            
            if balance_result.get("return_code") == 0:
                balance_result["rlzt_pl"] = realized_result.get("rlzt_pl", "0") if realized_result.get("return_code") == 0 else "0"
            
            # 2. 종목 마스터 데이터 수집 (코스피: '0', 코스닥: '10')
            kospi_res = self.api.get_stock_info_list(mrkt_tp='0')
            kosdaq_res = self.api.get_stock_info_list(mrkt_tp='10')
            # print(f"kosdaq_res: {kosdaq_res}")

            master_list = []
            # 응답받은 두 시장의 리스트를 순회하며 "종목명 (종목코드)" 형태의 문자열 리스트 생성
            for res in (kospi_res, kosdaq_res):
                if res.get("return_code") == 0:
                    for stock in res.get("list", []):
                        # 예: "삼성전자 (005930)"
                        master_list.append(f"{stock['name']} ({stock['code']})")
            # print(f"SystemInitWorker - master_list:{master_list}")
            self.finished.emit(True, balance_result, master_list)
                
        except Exception as e:
            self.finished.emit(False, {"return_msg": str(e)}, [])


class ChartDataWorker(QThread):
    # (성공여부, 종목코드, 차트데이터리스트) 반환
    finished = Signal(bool, str, list)

    def __init__(self, api_handler, stock_code, timeframe):
        super().__init__()
        self.api = api_handler
        self.stock_code = stock_code
        self.timeframe = timeframe # "일봉", "분봉(1분)" 등

    def run(self):
        try:
            # TODO: 키움 API 차트 데이터 조회 TR 호출 (예: opt10081 등)
            # chart_result = self.api.get_chart_data(self.stock_code, self.timeframe)
            
            # if chart_result.get("return_code") == 0:
            #     candle_list = chart_result.get("list", [])
            #     self.finished.emit(True, self.stock_code, candle_list)
            # else:
            #     self.finished.emit(False, self.stock_code, [])
            
            # 임시 더미 데이터 발사
            self.finished.emit(True, self.stock_code, []) 
        except Exception as e:
            self.finished.emit(False, self.stock_code, [])

# 스레드 간 공유될 실시간 호가 버퍼 (가장 최신 호가 상태만 유지)
realtime_hoga_buffer = {}


class KiwoomWebSocketWorker(QThread):
    # 실시간 체class KiwoomWebSocketWorker(QThread):
    # 실시간 체결 시그널: (종목코드, 현재가, 체결량, 체결시간 HHMMSS)
    tick_received = Signal(str, int, int, str)
    # 연결 상태 안내 시그널 (상태바 표시용)
    status_changed = Signal(str)

    REAL_WS_URL = "wss://api.kiwoom.com:10000/api/dostk/websocket"
    MOCK_WS_URL = "wss://mockapi.kiwoom.com:10000/api/dostk/websocket"

    def __init__(self, token, is_mock=True):
        super().__init__()
        self.token = token
        self.is_mock = is_mock
        self.ws_url = self.MOCK_WS_URL if is_mock else self.REAL_WS_URL

        self.subscribed_stocks = set()
        self.cmd_queue = Queue()
        self.is_running = True

    def subscribe(self, stock_code):
        """새 차트 탭이 열릴 때 호출하여 실시간 체결(0B) 구독 대상에 추가"""
        if stock_code and stock_code not in self.subscribed_stocks:
            self.subscribed_stocks.add(stock_code)
            self.cmd_queue.put(("REG", stock_code))

    def unsubscribe(self, stock_code):
        """차트 탭을 닫을 때 호출하여 실시간 구독 해지"""
        if stock_code in self.subscribed_stocks:
            self.subscribed_stocks.remove(stock_code)
            self.cmd_queue.put(("REMOVE", stock_code))

    def stop(self):
        """프로그램 종료 시 웹소켓 루프 안전 종료"""
        self.is_running = False
        self.cmd_queue.put(("STOP", None))

    def run(self):
        """QThread 내부에 독립 asyncio 이벤트 루프를 생성해 웹소켓 실행"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._connect_loop())
        finally:
            loop.close()

    async def _connect_loop(self):
        """연결 끊김 시 3초 간격으로 자동 재연결하는 메인 루프"""
        while self.is_running:
            try:
                self.status_changed.emit("[웹소켓] 키움 실시간 서버 연결 시도 중...")
                async with websockets.connect(
                    self.ws_url,
                    ping_interval=None,   # 키움 자체 PING 패킷을 사용하므로 라이브러리 기본 ping 비활성화
                    close_timeout=3
                ) as ws:
                    # 1. 로그인 인증
                    login_ok = await self._login(ws)
                    if not login_ok:
                        self.status_changed.emit("[웹소켓] 로그인 인증 실패 (3초 후 재시도)")
                        await asyncio.sleep(3)
                        continue

                    self.status_changed.emit("[웹소켓] 실시간 시세 서버 연결 완료")

                    # 2. 접속 전 대기 중이거나 재연결 전 구독 중이던 종목 일괄 복구
                    self._drain_stale_commands()
                    if self.subscribed_stocks:
                        await self._send_reg(ws, list(self.subscribed_stocks), refresh="1")

                    # 3. 수신 태스크와 명령 송신 태스크를 단일 스레드에서 동시 실행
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

    async def _login(self, ws):
        """접속 직후 토큰 기반 LOGIN 패킷 전송 및 응답 검증"""
        login_packet = {"trnm": "LOGIN", "token": self.token}
        await ws.send(json.dumps(login_packet))

        raw_resp = await asyncio.wait_for(ws.recv(), timeout=10)
        resp = json.loads(raw_resp)
        return resp.get("trnm") == "LOGIN" and resp.get("return_code") == 0

    def _drain_stale_commands(self):
        """재연결 직후 일괄 재등록하므로 큐에 쌓여 있던 이전 REG/REMOVE 명령 비우기"""
        while True:
            try:
                action, _ = self.cmd_queue.get_nowait()
                if action == "STOP":
                    self.is_running = False
            except Empty:
                break

    async def _send_reg(self, ws, stock_codes, refresh="1"):
        """실시간 체결(0B) 구독 등록 패킷 전송"""
        packet = {
            "trnm": "REG",
            "grp_no": "1",
            "refresh": refresh,
            "data": [{"item": stock_codes, "type": ["0B"]}]
        }
        await ws.send(json.dumps(packet))

    async def _send_remove(self, ws, stock_codes):
        """실시간 체결(0B) 구독 해지 패킷 전송"""
        packet = {
            "trnm": "REMOVE",
            "grp_no": "1",
            "data": [{"item": stock_codes, "type": ["0B"]}]
        }
        await ws.send(json.dumps(packet))

    async def _cmd_sender_loop(self, ws):
        """UI 스레드가 넣은 구독/해지 명령을 감지해 웹소켓으로 즉시 송신"""
        while self.is_running:
            try:
                action, stock_code = self.cmd_queue.get_nowait()
                if action == "STOP":
                    await ws.close()
                    return
                elif action == "REG" and stock_code:
                    await self._send_reg(ws, [stock_code], refresh="1")
                elif action == "REMOVE" and stock_code:
                    await self._send_remove(ws, [stock_code])
            except Empty:
                await asyncio.sleep(0.05)

    async def _recv_loop(self, ws):
        """서버에서 내려오는 PING 및 REAL(0B 주식체결) 패킷 수신 처리"""
        async for raw_msg in ws:
            if not self.is_running:
                break

            msg = json.loads(raw_msg)
            trnm = msg.get("trnm")

            # 서버 생존 확인 PING은 받은 그대로 되돌려 전송
            if trnm == "PING":
                await ws.send(raw_msg)
                continue

            if trnm == "REAL":
                for row in msg.get("data", []):
                    if row.get("type") != "0B":
                        continue

                    stk_cd = row.get("item", "").strip()
                    values = row.get("values", {})

                    raw_price = values.get("10")
                    raw_vol = values.get("15")
                    exec_time = str(values.get("20", "")).strip()

                    if not stk_cd or raw_price is None or raw_vol is None:
                        continue

                    try:
                        price = abs(int(str(raw_price).replace(",", "")))
                        tick_vol = abs(int(str(raw_vol).replace(",", "")))
                    except ValueError:
                        continue

                    if not exec_time:
                        exec_time = datetime.now().strftime("%H%M%S")

                    self.tick_received.emit(stk_cd, price, tick_vol, exec_time)


class HogaDataWorker(QThread):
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
                
                # --- 매도 호가 (10호가 -> 1호가 순서로 쌓기 : 가장 높은 가격이 위로 가도록) ---
                for i in range(10, 1, -1):
                    # 호가에 포함된 부호(+, -)를 제거하기 위해 abs() 사용
                    ask_prices.append(abs(int(result.get(f"sel_{i}th_pre_bid", 0))))
                    ask_vols.append(int(result.get(f"sel_{i}th_pre_req", 0)))
                
                # 매도 1호가 (키 이름이 다름)
                ask_prices.append(abs(int(result.get("sel_fpr_bid", 0))))
                ask_vols.append(int(result.get("sel_fpr_req", 0)))
                
                # --- 매수 호가 (1호가 -> 10호가 순서로 쌓기 : 가장 높은 가격이 위로 가도록) ---
                # 매수 1호가
                bid_prices.append(abs(int(result.get("buy_fpr_bid", 0))))
                bid_vols.append(int(result.get("buy_fpr_req", 0)))
                
                for i in range(2, 11):
                    bid_prices.append(abs(int(result.get(f"buy_{i}th_pre_bid", 0))))
                    bid_vols.append(int(result.get(f"buy_{i}th_pre_req", 0)))

                parsed_data = {
                    "ask_prices": ask_prices,
                    "ask_vols": ask_vols,
                    "bid_prices": bid_prices,
                    "bid_vols": bid_vols
                }
                self.finished.emit(True, self.stock_code, parsed_data)
            else:
                self.finished.emit(False, self.stock_code, {})
                
        except Exception as e:
            self.finished.emit(False, self.stock_code, {})

class BalanceDataWorker(QThread):
    """잔고 및 실현손익만 빠르고 가볍게 가져오는 전용 워커"""
    finished = Signal(bool, dict) # 성공여부, 잔고데이터 반환

    def __init__(self, api_handler):
        super().__init__()
        self.api = api_handler

    def run(self):
        try:
            balance_result = self.api.get_account_balance()
            today_str = datetime.now().strftime("%Y%m%d")
            realized_result = self.api.get_daily_realized_pl(today_str, today_str)
            
            if balance_result.get("return_code") == 0:
                balance_result["rlzt_pl"] = realized_result.get("rlzt_pl", "0") if realized_result.get("return_code") == 0 else "0"
                self.finished.emit(True, balance_result)
            else:
                self.finished.emit(False, balance_result)
                
        except Exception as e:
            self.finished.emit(False, {"return_msg": str(e)})

class ChartDataWorker(QThread):
    finished = Signal(bool, str, list) # 성공여부, 종목코드, 차트데이터 배열

    def __init__(self, api_handler, stock_code, timeframe):
        super().__init__()
        self.api = api_handler
        self.stock_code = stock_code
        self.timeframe = timeframe 

    def run(self):
        try:
            result, api_id = self.api.get_chart_data(self.stock_code, self.timeframe)
            
            if result.get("return_code") == 0:
                # 응답 형태에 맞춘 데이터 키 맵핑[cite: 8]
                key_map = {
                    'ka10079': 'stk_tic_chart_qry',
                    'ka10080': 'stk_min_pole_chart_qry',
                    'ka10081': 'stk_dt_pole_chart_qry',
                    'ka10082': 'stk_stk_pole_chart_qry'
                }
                
                target_key = key_map.get(api_id, 'stk_dt_pole_chart_qry')
                raw_list = result.get(target_key, [])
                
                parsed_data = []
                for t, item in enumerate(raw_list):
                    o = abs(int(item.get("open_pric", 0)))
                    h = abs(int(item.get("high_pric", 0)))
                    l = abs(int(item.get("low_pric", 0)))
                    c = abs(int(item.get("cur_prc", 0)))
                    v = int(item.get("trde_qty", 0))
                    
                    # 일봉은 'dt', 분봉/틱봉은 'cntr_tm'을 키로 사용함
                    time_str = item.get("dt", item.get("cntr_tm", ""))
                    
                    parsed_data.append((t, o, h, l, c, v, time_str)) # time_str 추가!
                
                parsed_data.reverse()
                # 인덱스를 0부터 다시 정렬하며 time_str도 포함하여 반환
                reindexed_data = [(i, row[1], row[2], row[3], row[4], row[5], row[6]) for i, row in enumerate(parsed_data)]
                
                self.finished.emit(True, self.stock_code, reindexed_data)
            else:
                self.finished.emit(False, self.stock_code, [])
        except Exception as e:
            self.finished.emit(False, self.stock_code, [])
# -*- coding: utf-8 -*-
"""
모모톡 위젯 실행 진입점.

실행:  (이 폴더 안에서)  python main.py

구조:
  - data_loader : dialogues.json 을 읽어 캐릭터/스케줄 데이터로 변환
  - scheduler   : 요일/시각이 되면 message_ready 신호 발생
  - icon_widget : 우측 하단 떠다니는 아이콘 (배지/드래그/더블클릭)
  - chat_window : 더블클릭 시 열리는 채팅창
  - MomoApp     : 위 조각들을 연결하고 메시지 저장소(store)를 관리
"""

import sys
import os
import json
import random
import datetime
import time
import subprocess
import ctypes
from ctypes import wintypes

from PyQt5.QtCore import (
    Qt, QRect, QTimer, QPropertyAnimation, QEasingCurve, QParallelAnimationGroup
)
from PyQt5.QtWidgets import QApplication

from momotalk.paths import get_base_dir
from momotalk import theme
from momotalk import persona_loader
from momotalk import history_store
from momotalk import anniversary_loader
from momotalk import weather
from momotalk.fonts import load_app_font
from momotalk.data_loader import load_characters
from momotalk.scheduler import Scheduler
from momotalk.icon_widget import MomoTalkIcon
from momotalk.chat_window import ChatWindow
from momotalk.gemini_client import GeminiWorker, load_config, correct_student_messages, REPLY_TIMEOUT_MS
from momotalk.openai_client import OpenAIWorker
from momotalk.student_state import StudentStateMachine
from momotalk import autostart
from momotalk import notify_settings
from momotalk.toast import ToastManager
from momotalk import voice
from momotalk import sfx


def _taskbar_center():
    """실제 Windows 작업표시줄(Shell_TrayWnd) 화면 좌표의 중앙점을 돌려준다.
    최소화 애니메이션이 크롬처럼 진짜 작업표시줄 쪽으로 모이게 하려는 용도.
    ponytail: 앱 자신의 taskbar 버튼 정확한 좌표는 Windows 11에서 셸 내부(UI Automation)
    없인 못 구함(버전마다 구조 다르고 불안정) — 작업표시줄 전체의 중앙으로 근사."""
    try:
        hwnd = ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None)
        if not hwnd:
            return None
        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    except Exception:
        return None


class MomoApp:
    def __init__(self):
        self.config = load_config()
        self._first_run_gate()

        self.characters = load_characters()
        print("[모모톡] 캐릭터 로드:", [c["name"] for c in self.characters])
        sfx.preload()
        voice.preload([c["key"] for c in self.characters])
        # 캐릭터별 대화 저장소: key -> [(sender, text), ...]
        self.store = {c["key"]: [] for c in self.characters}
        # 학생별 안 읽은 메시지 수 (목록 배지용)
        self.unread = {c["key"]: 0 for c in self.characters}

        # 학생이 자는 동안 보낸 메시지 대기함: key -> [{"text":..., "at": ISO시각}, ...]
        self.pending = {c["key"]: [] for c in self.characters}

        # 저장된 이전 대화 복원 (현재 존재하는 학생 key 만)
        saved_store, saved_unread, saved_pending = history_store.load()
        if saved_store is not None:
            for k in self.store:
                if k in saved_store:
                    self.store[k] = saved_store[k]
            for k in self.unread:
                if isinstance(saved_unread, dict) and k in saved_unread:
                    self.unread[k] = saved_unread[k]
            for k in self.pending:
                if isinstance(saved_pending, dict) and k in saved_pending:
                    self.pending[k] = saved_pending[k]
            print("[모모톡] 이전 대화를 불러왔어요.")

            # 과거에 어떤 이유로든 대화 기록에 쌓인 '학생 발화 반복'을 시작 시 1회 청소한다.
            # (반복된 기록이 다음 프롬프트에 들어가 또 반복을 유발하는 악순환을 끊기 위함)
            cleaned = history_store.clean_repeated_recv(self.store)
            if cleaned:
                print("[모모톡] 반복된 과거 답장 %d개를 정리했어요." % cleaned)
                history_store.save(self.store, self.unread, self.pending)

        self.icon = MomoTalkIcon()
        self.icon.open_requested.connect(self.open_chat)
        self.icon.hide_requested.connect(self.hide_icon)
        self.icon.reload_requested.connect(self._reload_data)
        self.icon.settings_requested.connect(self.open_settings)

        self.window = None
        self._open_anim = None
        self._close_anim = None
        self._minimize_target = None   # 최소화 시 줄어든 좌표(복원 애니메이션 시작점)
        self._pre_minimize_geo = None  # 최소화 전 원래 좌표(복원 애니메이션 도착점)
        self._tray = None

        self._setup_tray()
        self._toast = ToastManager()

        # Gemini 답장 관련
        self._workers = []          # QThread 참조 보관(GC 방지)
        self.GEMINI_TIMEOUT_MS = REPLY_TIMEOUT_MS  # API 재시도와 말투 교정 한 번까지 기다린다.
        self._abandoned_workers = set()      # 타임아웃으로 포기한 워커(뒤늦게 응답 와도 무시하기 위함)

        # ── 학생별 동시성 상태(상태머신) ──
        # 예전의 _waiting(전역)·_proactive_busy(set)를 하나로 통합.
        # "이 학생에게 지금 새 요청을 걸어도 되는가"는 오직 이 상태로만 판정한다.
        # 서로 다른 학생은 서로를 막지 않는다(A 답장 대기 중에도 B에겐 말 걸 수 있음).
        self.state = StudentStateMachine([c["key"] for c in self.characters])

        # 여러 톡이 한꺼번에 오지 않도록: 큐에 넣고 [입력중...] 표시 후 하나씩
        self._msg_queue = []
        self._delivering = False
        self.TYPING_MS = 1800        # 한 톡당 '입력 중' 표시 시간(간격)
        # 선생님이 톡을 연달아 보내거나(또는 다음 말을 타이핑 중) 이 시간(ms) 동안 조용해지면
        # 그제서야 학생이 답장을 시작한다. 그 사이 온 톡은 전부 한 번에 맥락으로 반영됨.
        self.BATCH_QUIET_MS = 5000
        self._batch_timers = {}     # char_key -> QTimer (5초 조용함 대기용)
        # 완전히 동일한 메시지 묶음이 이 시간(초) 안에 다시 배달되면 중복으로 보고 막는다.
        # 예전엔 20초였는데, 원인 불명의 근접/원거리 중복 재발 방지를 위해 넉넉하게 늘림.
        self.DEDUPE_WINDOW_SEC = 120
        self._last_delivered = {}    # key -> (직전에 배달한 메시지 묶음(tuple), 배달 시각) 중복 방지용
        self._last_spoken = {}       # key -> 마지막으로 그 학생 톡이 온 시각 (선톡 쿨다운용)
        self.PROACTIVE_COOLDOWN_SEC = 5 * 60   # 방금 무슨 톡이든 받은 학생은 이 시간 동안 선톡 쉼

        # persona(prompts/<key>.json)에 'activity' 가 있는 학생은 B안(활동 전환 시 AI 선톡)이 전담.
        # 없는 학생만 예전처럼 dialogues.json 의 고정 스케줄을 그대로 쓴다(호환 유지).
        # (구) 활동이 바뀔 때마다 매번 50% 확률로 선톡 → 하루에 너무 많이 쌓이는 문제가 있었음.
        # (신) 학생별로 하루 총 발송 개수(0~1개)를 기상 시점에 한 번만 추첨하고, 그 개수만큼만
        # 활동 전환 시점들 중에서 나눠 보낸다. F8 디버그 트리거는 테스트 목적상 이 확률을 그대로 씀.
        self.PROACTIVE_PROB = 0.50     # [디버그 전용] F8 강제 선톡에서만 사용
        self.PROACTIVE_DAILY_QUOTA_WEIGHTS = {0: 0.35, 1: 0.65}  # 하루 발송 개수 확률(최대 1개)
        self._proactive_quota_day = {}    # key -> 마지막으로 쿼터를 뽑은 날짜(datetime.date)
        self._proactive_quota = {}        # key -> 오늘 보낼 수 있는 총 개수(0~1)
        self._proactive_sent_count = {}   # key -> 오늘 이미 보낸 개수
        # 학생이 10명으로 늘면서 전원이 매일 각자 선톡을 굴리면 하루 총량이 너무 커진다.
        # 그래서 그날 선톡 '자격' 자체를 하루 4~5명으로 먼저 추려두고, 그 안에 든 학생만
        # 위 쿼터(0~1개) 추첨 대상이 된다 — 나머지는 그날 아예 선톡을 안 함.
        self.PROACTIVE_DAILY_ELIGIBLE_SIZES = (4, 5)
        self._proactive_eligible_day = None       # 마지막으로 명단을 뽑은 날짜
        self._proactive_eligible_today = set()    # 오늘 선톡 자격이 있는 학생 key 집합
        # 앱을 껐다 켜도 '오늘 몇 개 보냈는지'가 유지되도록 파일로 남긴다(날짜가 바뀌면 자동 폐기).
        self.PROACTIVE_STATE_PATH = os.path.join(get_base_dir(), "proactive_state.json")
        self._load_proactive_state()
        self._activity_keys = set()
        for c in self.characters:
            p = persona_loader.load_persona(c["key"])
            if p is not None and p.get("activity"):
                self._activity_keys.add(c["key"])
        legacy_keys = {c["key"] for c in self.characters if c["key"] not in self._activity_keys}
        print("[모모톡] AI 선톡(B안) 대상:", sorted(self._activity_keys) or "없음")
        print("[모모톡] 기존 고정 스케줄 대상:", sorted(legacy_keys) or "없음")

        self.scheduler = Scheduler(self.characters, enabled_keys=legacy_keys)
        self.scheduler.message_ready.connect(
            lambda k, m: self.on_message(k, m, reason="legacy_schedule")
        )
        self.scheduler.start()

        # 자는 동안 쌓인 톡 → 기상 후 학생별로 순서대로(겹치면 한 명씩 텀 두고) 일괄 답장
        self._wake_queue = []
        self._wake_processing = False
        self._wake_timer = QTimer()
        self._wake_timer.setInterval(60 * 1000)     # 1분마다 '방금 깬 학생 있는지' 체크
        self._wake_timer.timeout.connect(self._check_wakeups)
        self._wake_timer.start()
        QTimer.singleShot(1500, self._check_wakeups)  # 앱을 켰을 때 이미 깨어있는 학생도 체크

        # B안: 활동 구간이 바뀌면 확률적으로 AI가 먼저 말을 건다
        self._last_activity_slot = {}   # key -> (시작시각, 설명)  직전에 기록해둔 활동 구간
        self._proactive_log = []        # [(보낸시각, 학생key), ...] 최근 1시간 내 선톡 기록(인원 제한용)
        # 굴러가는 1시간 동안 선톡을 보낼 수 있는 서로 다른 학생 수 상한.
        # 예전 4명일 땐 하교(18:00)·저녁(19:00)처럼 활동 전환이 몰리는 시각에 15분 안에
        # 4명이 우르르 톡을 보내는 일이 실제로 있었다(하루 총량은 지켰지만 체감이 몰림).
        # 2명으로 낮춰서 시간대를 자연스럽게 흩는다.
        self.PROACTIVE_MAX_PER_HOUR = 2
        # 활동이 바뀐 걸 감지해도 정각에 우르르 몰리지 않도록, 그 활동 구간 시작 후
        # 이 범위(초) 안에서 학생별로 랜덤한 시점에 (그때 조건을 다시 확인하고) 선톡을 시도한다.
        self.PROACTIVE_DELAY_MIN_SEC = 15 * 60
        self.PROACTIVE_DELAY_MAX_SEC = 45 * 60
        self._activity_timer = QTimer()
        self._activity_timer.setInterval(60 * 1000)   # 1분마다 활동 전환 체크
        self._activity_timer.timeout.connect(self._check_activity_transitions)
        self._activity_timer.start()
        QTimer.singleShot(1500, self._check_activity_transitions)  # 시작 시 기준점만 세팅(선톡 X)

        # 기념일(생일/세계 기념일): 매일 자정에 오늘의 대상/랜덤 발송 시각을 다시 뽑는다
        self.EVENT_RETRY_DELAY_MIN = 30   # 발송 실패/타임아웃 시 이만큼(분) 뒤에 재시도
        self.EVENT_MAX_RETRIES = 3        # 하루에 이 횟수만큼만 재시도(계속 실패하면 그날은 포기)
        self._event_day = None                # 마지막으로 이벤트를 계산해둔 날짜(datetime.date)
        self._event_schedule = {}             # key -> {"kind","extra","at","sent","retry_count"}
        self._event_participants_today = set()  # 오늘 기념일 대상인 학생 key
        self._event_cancelled = set()         # 본인 생일인데 선생님이 먼저 축하해서 예약 발송이 취소된 key
        self._event_timer = QTimer()
        self._event_timer.setInterval(60 * 1000)   # 1분마다 '오늘의 기념일 발송 시각' 체크
        self._event_timer.timeout.connect(self._check_daily_events)
        self._event_timer.start()
        QTimer.singleShot(1500, self._check_daily_events)

        # 날씨: 00시 기준 3시간 블록마다 한 번 + 앱 시작 시 한 번 조회해서 캐싱.
        # (학생 답장마다 부르는 게 아니라 캐시를 재사용 → 하루 8~10회 수준)
        self._weather_worker = None
        self._weather_timer = QTimer()
        self._weather_timer.setInterval(10 * 60 * 1000)   # 10분마다 '블록 바뀌었나' 확인
        self._weather_timer.timeout.connect(self._refresh_weather_if_needed)
        self._weather_timer.start()
        QTimer.singleShot(2000, self._refresh_weather_if_needed)   # 켤 때 1회

        # 안전망: end() 호출이 어쩌다 누락돼 학생이 영영 GENERATING 으로 굳는 사고 방지.
        # 타임아웃(25초)보다 넉넉히 오래 굳어있으면 강제로 IDLE 로 되돌린다.
        self._reaper_timer = QTimer()
        self._reaper_timer.setInterval(30 * 1000)
        self._reaper_timer.timeout.connect(self._reap_stalled_states)
        self._reaper_timer.start()

        # [상태 점등] 학생소개 탭 아바타의 초록/회색/빨강 점을 주기적으로 최신화.
        # Gemini 호출 없는 순수 로컬 계산이라 가볍게 자주 돌려도 됨.
        self._presence_timer = QTimer()
        self._presence_timer.setInterval(30 * 1000)
        self._presence_timer.timeout.connect(self._update_presence_dots)
        self._presence_timer.start()

        self.UI_STATE_PATH = os.path.join(get_base_dir(), "ui_state.json")
        if not self._load_icon_hidden_state():
            self.icon.show()
            self.icon.raise_()
            self.icon.activateWindow()
            self.icon.animate_pop_in()
            sfx.play("on")

        geo = QApplication.primaryScreen().availableGeometry()
        print("[모모톡] 화면 영역  : x=%d y=%d w=%d h=%d"
              % (geo.x(), geo.y(), geo.width(), geo.height()))
        print("[모모톡] 아이콘 위치: x=%d y=%d (크기 %dx%d)"
              % (self.icon.x(), self.icon.y(), self.icon.width(), self.icon.height()))
        print("[모모톡] 준비 완료! 화면 '우측 하단'을 확인하세요.")
        print("[모모톡] (종료: 아이콘 우클릭 → 종료  /  또는 이 터미널에서 Ctrl+C)")

        # 새로고침(재시작) 직후라면: 알림을 남기고, 대화창이 열려 있었다면 같은 학생 대화로 다시 연다.
        if os.environ.pop("MOMOTALK_RELOADED", None):
            reopen_key = os.environ.pop("MOMOTALK_REOPEN_KEY", "")
            QTimer.singleShot(400, lambda: self._notify_near_icon("새로고침 완료"))
            if reopen_key:
                QTimer.singleShot(400, lambda: self._reopen_after_reload(reopen_key))

    def _notify_near_icon(self, text):
        """Windows 시스템 토스트 대신 아이콘 옆에 뜨는 가벼운 말풍선 툴팁."""
        from PyQt5.QtWidgets import QToolTip
        QToolTip.showText(self.icon.mapToGlobal(self.icon.rect().topLeft()), text, self.icon)

    def _reopen_after_reload(self, char_key):
        self.open_chat(None)
        if self.window is not None and any(c["key"] == char_key for c in self.characters):
            self.window._select(char_key)

    # ─────────────── 시스템 트레이 (상시 상주) ───────────────
    def _setup_tray(self):
        import os
        from PyQt5.QtWidgets import QSystemTrayIcon, QMenu
        from PyQt5.QtGui import QIcon

        # ▼▼ 트레이 아이콘 이미지: 여기를 바꾸면 트레이 그림이 바뀝니다 ▼▼
        tray_png = os.path.join(
            get_base_dir(), "assets", "momotalk.png"
        )
        # ▲▲ 기본값: assets/momotalk.png ▲▲

        icon = QIcon(tray_png) if os.path.exists(tray_png) else QIcon()
        self._tray = QSystemTrayIcon(icon)
        self._tray.setToolTip("모모톡")

        menu = QMenu()
        self._show_icon_action = menu.addAction("아이콘 보이기", self.show_icon)
        menu.addAction("채팅창 열기", lambda: self.open_chat(None))
        menu.addSeparator()
        menu.addAction("새로고침", self._reload_data)
        self._autostart_action = menu.addAction("", self._toggle_autostart)
        menu.aboutToShow.connect(self._refresh_autostart_label)
        menu.aboutToShow.connect(self._refresh_show_icon_action)
        self._refresh_autostart_label()
        menu.addSeparator()
        menu.addAction("종료", self._confirm_quit)
        # setContextMenu()로 붙여두면 Windows가(특히 '숨겨진 아이콘' 팝업에서) 더블클릭
        # 도중에도 메뉴를 자동으로 띄워버려서, 두 번째 클릭이 메뉴 항목(심하면 '종료')을
        # 잘못 찍는 사고가 났다. 자동 연결을 빼고, 우클릭(Context)일 때만 직접 팝업시킨다.
        self._tray_menu = menu
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _confirm_quit(self):
        """트레이 메뉴 맨 아래 '종료' — 실수로 눌러도(특히 Windows 숨겨진 아이콘 팝업에서
        더블클릭 중 잘못 찍히는 경우) 바로 꺼지지 않게 한 번 확인한다."""
        from PyQt5.QtWidgets import QMessageBox
        from PyQt5.QtGui import QCursor
        box = QMessageBox(QMessageBox.Question, "모모톡 종료",
                           "정말 모모톡을 종료할까요?",
                           QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        # 항상 위 아이콘/트레이보다 뒤에 그려지던 문제 — 이 창도 최상단 고정.
        box.setWindowFlags(box.windowFlags() | Qt.WindowStaysOnTopHint)
        pos = QCursor.pos()
        size = box.sizeHint()
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        x = min(pos.x() - size.width() - 12, avail.right() - size.width())
        y = min(pos.y() - size.height(), avail.bottom() - size.height())
        box.move(max(x, avail.left()), max(y, avail.top()))
        box.show()
        box.raise_()
        box.activateWindow()
        if box.exec_() == QMessageBox.Yes:
            QApplication.quit()

    def _refresh_show_icon_action(self):
        """아이콘이 이미 화면에 보이는 중이면 '아이콘 보이기' 항목을 눌러도 의미가 없으니 비활성화."""
        self._show_icon_action.setEnabled(not self.icon.isVisible())

    def _refresh_autostart_label(self):
        """라벨은 지금 상태가 아니라 '눌렀을 때 뭐가 되는지'를 보여준다.
        켜져 있으면 (off)(누르면 꺼짐), 꺼져 있으면 (on)(누르면 켜짐)."""
        state = "(off)" if autostart.is_enabled() else "(on)"
        self._autostart_action.setText("시작 시 자동 실행 %s" % state)

    def _toggle_autostart(self):
        if autostart.is_enabled():
            autostart.disable()
            msg = "자동 시작을 껐어요."
        else:
            autostart.enable()
            msg = "컴퓨터를 켜면 모모톡이 자동으로 시작돼요."
        self._refresh_autostart_label()
        self._toast.show_status_toast(msg)

    def _first_run_gate(self):
        """API 키가 하나도 없으면(=첫 실행) 위젯을 띄우기 전에 초기 설정창부터 강제로 띄운다.
        여기서 저장 안 하고 닫으면(취소/X) 아무것도 못 할 게 뻔하므로 앱을 바로 종료한다."""
        if self.config.get("gemini_api_key") or self.config.get("openai_api_key"):
            return
        from PyQt5.QtWidgets import QDialog
        from momotalk.settings_dialog import SettingsDialog
        anniv = anniversary_loader.load()
        dlg = SettingsDialog(self.config, anniv.get("user_birthday", ""), is_first_run=True)
        if dlg.exec_() != QDialog.Accepted:
            print("[모모톡] 초기 설정을 완료하지 않아 종료합니다.")
            sys.exit(0)

    def open_settings(self):
        """우클릭 메뉴 '초기 설정' — 생일 + API 키 2개 입력/수정 화면.
        저장되면 self.config 를 그 자리에서 갱신하므로 재시작 없이 다음 Gemini/날씨
        호출부터 바로 새 키가 쓰인다."""
        from momotalk.settings_dialog import SettingsDialog
        anniv = anniversary_loader.load()
        dlg = SettingsDialog(self.config, anniv.get("user_birthday", ""))
        dlg.exec_()

    def _reload_data(self):
        """디버깅용: 수정한 .py 코드까지 반영하려면 파이썬 특성상 프로세스를 통째로
        다시 시작하는 것 말고는 방법이 없다(모듈 부분 재로드는 실행 중인 QThread/타이머와
        얽혀 훨씬 더 잘 깨진다). 재시작 자체는 안 보이게 할 수 없지만, 대화 기록을 먼저
        저장해두고 재시작 직후 채팅창을 자동으로 다시 열어 체감 단절을 최소화한다."""
        print("[모모톡] 새로고침: 재시작합니다.")
        self._save_history()

        os.environ["MOMOTALK_RELOADED"] = "1"
        if self.window is not None and self.window.isVisible():
            os.environ["MOMOTALK_REOPEN_KEY"] = self.window.selected_key or ""

        python = sys.executable
        if getattr(sys, "frozen", False):
            args = [python] + sys.argv[1:]
        else:
            args = [python, os.path.abspath(__file__)] + sys.argv[1:]
        # os.execv는 윈도우에서 경로에 공백(예: "바탕 화면")이 있으면 인자 quoting이 깨져
        # 새 프로세스가 스크립트 경로를 못 찾고 죽는다. subprocess.Popen은 인자 리스트를
        # 안전하게 quoting해서 넘기므로 이 문제가 없다.
        subprocess.Popen(args, cwd=get_base_dir())
        QApplication.quit()

    def _on_tray_activated(self, reason):
        from PyQt5.QtWidgets import QSystemTrayIcon
        from PyQt5.QtGui import QCursor
        # 트레이 더블클릭 → 떠다니는 아이콘 다시 표시 (A안 1번)
        if reason == QSystemTrayIcon.DoubleClick:
            self.show_icon()
        elif reason == QSystemTrayIcon.Context:
            # 우클릭일 때만 여기서 직접 메뉴를 띄운다(setContextMenu 자동 연결 안 씀).
            self._tray_menu.popup(QCursor.pos())

    def hide_icon(self):
        """바탕화면의 떠다니는 아이콘만 숨김(줄어드는 애니메이션 후). 앱·트레이는 계속 살아있음."""
        sfx.play("off")
        self.icon.animate_pop_out()
        self._save_icon_hidden_state(True)
        self._toast.show_status_toast("아이콘을 숨겼어요. 트레이 아이콘을 더블클릭하면 다시 나타나요.")

    def show_icon(self):
        """숨긴 떠다니는 아이콘을 다시 표시."""
        self.icon.show()
        self.icon.raise_()
        self.icon.activateWindow()
        self.icon.animate_pop_in()
        sfx.play("on")
        self._save_icon_hidden_state(False)
        self._update_tray_tooltip()

    def _load_icon_hidden_state(self):
        """지난번에 아이콘을 숨긴 채로 껐으면 True(=이번에도 숨김 유지)."""
        try:
            with open(self.UI_STATE_PATH, encoding="utf-8") as f:
                return bool(json.load(f).get("icon_hidden", False))
        except Exception:
            return False

    def _save_icon_hidden_state(self, hidden):
        try:
            with open(self.UI_STATE_PATH, "w", encoding="utf-8") as f:
                json.dump({"icon_hidden": hidden}, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print("[모모톡] 아이콘 숨김 상태 저장 실패:", repr(e))

    def _update_tray_tooltip(self):
        """트레이 아이콘에 마우스를 올렸을 때 안 읽은 메시지 수가 보이게 툴팁을 갱신."""
        if self._tray is None:
            return
        total = sum(self.unread.values())
        self._tray.setToolTip("모모톡 (안 읽은 메시지 %d)" % total if total > 0 else "모모톡")

    def _notify_tray_message(self, char_key, text, is_first):
        """플로팅 아이콘이 숨겨져 있을 때도 놓치지 않도록, 새 메시지를 커스텀 알림 팝업으로 띄운다.
        아이콘 메뉴에서 알림을 꺼뒀으면(notify_settings) 팝업과 그에 딸린 효과음/보이스도
        함께 조용히 건너뛴다(안읽음 배지는 그대로 남으므로 나중에 직접 확인할 수 있다)."""
        if not notify_settings.is_enabled():
            return
        char = next((c for c in self.characters if c["key"] == char_key), None)
        if char is None:
            return

        def _play_sounds():
            # 알림음/보이스는 큐에 넣는 지금이 아니라, 실제로 토스트가 화면에 뜨는 순간(스택
            # 밀림/STAGGER_MS 대기 이후일 수 있음)에 맞춰 재생해야 싱크가 맞는다.
            sfx.play("on")
            if is_first:
                voice.play_sensei_voice(char_key)

        self._toast.show_chat_toast(
            char_key, char["name"], char.get("profile_img", ""), text,
            on_click=lambda: self.open_chat(char_key=char_key),
            on_shown=_play_sounds,
        )

    def _window_active(self):
        """대화창이 화면에 떠 있고 '최소화되지 않은' 상태인가(=유저가 지금 실제로 보고 있을 수 있는가).
        최소화된 창도 isVisible()은 True를 반환하므로, 안읽음 배지 판정엔 이 함수를 써야 한다."""
        return (self.window is not None and self.window.isVisible()
                and not self.window.isMinimized())

    def _save_history(self):
        """대화/안읽음/대기메시지를 파일로 저장."""
        history_store.save(self.store, self.unread, self.pending)

    # ───────────────── 날씨 캐싱 ─────────────────
    def _refresh_weather_if_needed(self):
        """3시간 블록이 바뀌었거나 아직 한 번도 못 받았으면 백그라운드로 날씨를 다시 가져온다.
        키가 없으면 아무것도 하지 않는다(날씨 기능만 조용히 꺼지고 앱은 정상 동작)."""
        api_key = self.config.get("weather_api_key", "").strip()
        if not api_key:
            return
        if self._weather_worker is not None and self._weather_worker.isRunning():
            return
        if not weather.needs_refresh():
            return
        worker = weather.WeatherWorker(api_key)
        worker.done.connect(weather.set_cache)
        worker.finished.connect(lambda: setattr(self, "_weather_worker", None))
        self._weather_worker = worker
        worker.start()

    def _sync_icon_badge(self):
        """플로팅 아이콘 배지를 실제 안읽음 합계로 맞춘다.
        대화창이 열려 있는 동안엔 배지를 올리지 않으므로, 창을 닫는 시점에
        그동안 쌓인 안읽음을 여기서 한 번에 반영해줘야 숫자가 맞는다."""
        self.icon.unread_count = sum(self.unread.values())
        self.icon.update()
        self._update_tray_tooltip()


    def on_message(self, char_key, messages, reason="unknown"):
        persona = persona_loader.load_persona(char_key)
        context_text = persona_loader.latest_teacher_input(self.store.get(char_key, [])) if reason in ('live', 'wake') else ''
        messages = correct_student_messages(char_key, messages, context_text=context_text)
        if reason in persona_loader.NON_DIALOGUE_REASONS:
            policy = persona_loader.register_policy(persona)
            if policy and policy['mode'] == 'informal':
                fallback = {'지금은 답장하기 어려워요.': '지금은 답장하기 어려워.',
                            '잠시 후 다시 말 걸어줘요.': '잠시 후 다시 말 걸어줘.'}
                messages = [fallback.get(text, text) for text in messages]
            elif policy and (policy['formal_declaratives'] or policy['formal_register']):
                fallback = {'지금은 답장하기 어려워요.': '지금은 답장하기 어렵습니다.',
                            '잠시 후 다시 말 걸어줘요.': '잠시 후 다시 말 걸어주십시오.' if policy['formal_register'] else '잠시 후 다시 말 걸어주세요.'}
                messages = [fallback.get(text, text) for text in messages]
        if reason in ("live", "wake"):
            delivery_now = datetime.datetime.now()
            messages = persona_loader.filter_repeated_nickname_reactions(
                persona, self.store.get(char_key, []), messages, now=delivery_now)
            messages = persona_loader.filter_unconfirmed_waiting_acknowledgements(
                persona, self.store.get(char_key, []), messages, now=delivery_now)
            messages = persona_loader.filter_overstated_casual_reactions(
                persona, self.store.get(char_key, []), messages)
            messages = persona_loader.filter_reply_state_mistakes(
                persona, self.store.get(char_key, []), messages)
        # 어떤 경로로든(선톡/기상답장/기념일 등이 겹치는 등) 방금 배달한 것과 완전히 같은
        # 메시지 묶음이 짧은 시간 안에 다시 들어오면 중복으로 보고 무시한다.
        now_ts = time.time()
        batch = tuple(messages)
        if reason == "event" and batch:
            # 기념일 발송은 몇 시간 전 일반 답장을 복사해도 새 메시지로 전달하지 않는다.
            today = datetime.datetime.now().date().isoformat()
            recent = []
            for row in self.store.get(char_key, []):
                if row[0] != "recv" or len(row) < 3 or not str(row[2]).startswith(today):
                    recent = []
                    continue
                recent = (recent + [row[1]])[-len(batch):]
                if tuple(recent) == batch:
                    print("[모모톡] 오늘 이미 전달한 기념일 대사 묶음 → 무시:", char_key)
                    return
        last = self._last_delivered.get(char_key)
        failure_notice = reason in ('live_failed', 'live_timeout', 'wake_failed', 'wake_timeout')
        request_id = next((tuple(row[:3]) for row in reversed(self.store.get(char_key, []))
                           if row[0] == 'send'), None) if failure_notice else None
        # A new request needs its own error notice; duplicate callbacks for one request do not.
        same_request = not failure_notice or (last is not None and len(last) > 2 and last[2] == request_id)
        if last is not None and last[0] == batch and same_request and (now_ts - last[1]) < self.DEDUPE_WINDOW_SEC:
            print("[모모톡] 중복 메시지 감지 → 무시:", char_key, "| 이유:", reason,
                  "| 이전 배달과의 간격: %.1f초" % (now_ts - last[1]))
            return
        self._last_delivered[char_key] = (batch, now_ts, request_id)
        self._last_spoken[char_key] = now_ts   # 선톡 쿨다운 판정용

        idle = (len(self._msg_queue) == 0 and not self._delivering)
        for m in messages:
            self._msg_queue.append((char_key, m, reason))
        if idle:
            self._begin_typing()

    def _begin_typing(self):
        if not self._msg_queue:
            self._delivering = False
            return
        self._delivering = True
        char_key = self._msg_queue[0][0]
        # 지금 그 학생 대화를 보고 있을 때만 '입력 중...' 점이 화면에 보임
        if self._window_active() and getattr(self.window, "selected_key", None) == char_key:
            self.window.set_typing(char_key)
        QTimer.singleShot(self.TYPING_MS, self._deliver_after_typing)

    def _deliver_after_typing(self):
        if not self._msg_queue:
            self._delivering = False
            if self.window is not None:
                self.window.clear_typing()
            return
        char_key, text, reason = self._msg_queue.pop(0)
        if self.window is not None:
            self.window._typing_key = None        # 점 제거(아래 refresh가 새로 그림)
        self.store.setdefault(char_key, []).append(
            ("recv", text, datetime.datetime.now().isoformat(), reason)
        )

        # 지금 그 학생 대화를 직접 보고 있으면 안읽음 자체가 안 생긴다.
        # (창이 최소화돼 있으면 '보고 있는' 게 아니므로 window_open=False 취급 → 배지 올라감)
        viewing = self._window_active() and getattr(self.window, "selected_key", None) == char_key
        # 대화창이 열려 있기만 해도(다른 학생을 보고 있어도) 플로팅 아이콘 배지는 띄우지 않는다.
        # 채팅을 이미 보고 있는 중인데 떠다니는 아이콘에까지 빨간 숫자가 뜨는 게 부자연스럽기 때문.
        # 대신 왼쪽 학생 목록의 그 학생 배지는 그대로 올라가서 '누가 톡을 보냈는지'는 알 수 있다.
        window_open = self._window_active()
        window_minimized = self.window is not None and self.window.isMinimized()
        if not viewing:
            self.unread[char_key] = self.unread.get(char_key, 0) + 1
            if not window_open:
                self.icon.receive_message(1)
                self._update_tray_tooltip()
                # 창이 최소화된 것뿐이면 굳이 토스트까진 안 띄운다(작업표시줄에 이미 떠 있어서 배지로 충분).
                # 창이 아예 닫혀있으면 플로팅 아이콘이 보이든 숨겨져 있든 토스트로 알려준다
                # (배지는 계속 남는 카운트, 토스트는 방금 온 내용 미리보기라 역할이 다르다).
                if not window_minimized and reason not in persona_loader.NON_DIALOGUE_REASONS:
                    self._notify_tray_message(char_key, text, is_first=(self.unread[char_key] == 1))

        if self.window is not None and self.window.isVisible():
            self.window.refresh()

        self._save_history()                      # 대화 변동 저장

        if self._msg_queue:
            self._begin_typing()                  # 다음 톡도 입력중 → 전달
        else:
            self._delivering = False

    # ───────────────── 내가 보낸 톡 → Gemini 답장 ─────────────────
    def on_user_message(self, char_key):
        """선생님이 톡을 보낼 때마다 호출됨. 바로 답장을 부르지 않고,
        5초간 조용해질 때까지(추가 전송·타이핑 모두) 기다렸다가 한 번에 처리한다.
        그 사이 저장은 즉시 하므로 대화창엔 보낸 순서대로 바로바로 뜬다."""
        self._save_history()                       # 방금 보낸 내 톡 저장(화면 표시는 즉시)
        self._arm_batch_timer(char_key)

    def _arm_batch_timer(self, char_key):
        """이 학생에 대한 '5초 조용함' 타이머를 (재)시작한다.
        이미 돌고 있으면 처음부터 다시 5초 카운트(= 매번 활동이 있을 때마다 연장)."""
        timer = self._batch_timers.get(char_key)
        if timer is None:
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(lambda k=char_key: self._process_user_message(k))
            self._batch_timers[char_key] = timer
        timer.start(self.BATCH_QUIET_MS)

    def _on_typing_activity(self, char_key):
        """선생님이 입력창에 실제로 타이핑 중(텍스트 변경)이면, 아직 전송 전이라도
        그 학생에 대한 답장 타이머를 계속 연장한다(= 다 쓰기 전엔 학생이 안 옴)."""
        # 이 학생에게 아직 처리 대기 중인 배치가 있을 때만 연장 의미가 있음.
        # (배치가 없는데 그냥 타이핑만 하는 경우까지 타이머를 새로 만들 필요는 없음)
        if char_key in self._batch_timers and self._batch_timers[char_key].isActive():
            self._arm_batch_timer(char_key)

    def _process_user_message(self, char_key):
        """5초간 조용해진 뒤 실제로 실행되는 처리부(예전 on_user_message 본문 그대로)."""
        if not self.state.is_idle(char_key):
            # 이 학생에 대해 이미 요청이 진행 중(이전 답장/선톡/기상/기념일 중 무엇이든).
            # 겹쳐서 두 번 호출되면 답장이 겹쳐 보이니, 살짝 기다렸다 한 번 다시 시도한다.
            # (다른 학생은 여기에 걸리지 않는다 — 학생별 상태이므로.)
            QTimer.singleShot(800, lambda: self._process_user_message(char_key))
            return

        persona = persona_loader.load_persona(char_key)
        if persona is None:
            self.on_message(char_key, ["(prompts/%s.json 이 없어요.)" % char_key], reason="live_error")
            return

        now = datetime.datetime.now()
        status = persona_loader.availability_status(persona, now)
        if status is not None:
            self._queue_pending(char_key, now, reason=status)   # 취침/부재중: 호출 안 하고 대기함에 저장
            return

        if persona_loader.mark_request_end(self.store.get(char_key, [])):
            self._save_history()
        WorkerCls, api_key, model = self._provider_worker_args()
        if not api_key:
            self.on_message(char_key, ["(config.json 에 API 키를 넣어주세요.)"], reason="live_error")
            return

        self._refresh_daily_events()   # 혹시 아직 오늘 기념일 계산 전이면 지금 해둠
        event_note = ""
        ev = self._event_schedule.get(char_key)
        if ev is not None:
            event_note = persona_loader.build_event_note(
                ev["kind"], ev.get("extra"), persona=persona, already_sent=ev.get("sent", False)
            )

        system_prompt, contents = persona_loader.assemble(
            char_key, self.store.get(char_key, []), now=now, event_note=event_note
        )
        if system_prompt is None:
            self.on_message(char_key, ["(prompts/%s.json 이 없어요.)" % char_key], reason="live_error")
            return

        self.state.begin(char_key, "live")
        self._sync_input_lock()                    # 보고 있는 학생이면 입력창 잠금
        if self.window is not None:
            if self._window_active() and self.window.selected_key == char_key:
                self.window.set_typing(char_key)   # 응답 기다리는 동안 입력중 점

        worker = WorkerCls(
            char_key, api_key, model, system_prompt, contents
        )
        worker.done.connect(lambda k, m, w=worker: self._on_reply(k, m, w))
        worker.failed.connect(lambda k, e, w=worker: self._on_reply_failed(k, e, w))
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._workers.append(worker)
        worker.start()
        QTimer.singleShot(
            self.GEMINI_TIMEOUT_MS, lambda w=worker, k=char_key: self._check_live_timeout(w, k)
        )

    def _on_reply(self, char_key, messages, worker=None):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)   # 타임아웃 처리 후 뒤늦게 온 응답 → 무시
            return
        self.state.end(char_key)
        self._sync_input_lock()
        if self.window is not None:
            self.window._typing_key = None
        self.on_message(char_key, messages, reason="live")         # 기존 입력중→간격 전달로 출력

    def _on_reply_failed(self, char_key, error, worker=None):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)
            return
        print("[Gemini 실패]", char_key, error)
        self.state.end(char_key)
        self._sync_input_lock()
        if self.window is not None:
            self.window._typing_key = None
        if error == "SAFETY_BLOCKED":
            self.on_message(char_key, ["(부적절한 내용이 감지되어 응답할 수 없어요.)"], reason="live_blocked")
        else:
            self.on_message(char_key, ["지금은 답장하기 어려워요.", "잠시 후 다시 말 걸어줘요."], reason="live_failed")

    def _check_live_timeout(self, worker, char_key):
        """일정 시간 안에 응답이 없으면 응답을 포기하고 UI 잠금을 풀어준다(무한 로딩 방지)."""
        if worker not in self._workers:
            return   # 이미 끝났음 → 정상 처리된 것이니 아무 것도 안 함
        print("[모모톡] 응답 시간 초과 →", char_key)
        self._abandoned_workers.add(worker)
        self.state.end(char_key)
        self._sync_input_lock()
        if self.window is not None:
            self.window._typing_key = None
            if self.window.isVisible():
                self.window.clear_typing()
        self.on_message(char_key, ["지금은 답장하기 어려워요.", "잠시 후 다시 말 걸어줘요."], reason="live_timeout")

    def _cleanup_worker(self, worker):
        try:
            self._workers.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    def _sync_input_lock(self):
        """입력창 잠금을 '지금 보고 있는 학생'의 상태에 맞춘다.
        예전처럼 앱 전체를 잠그는 게 아니라, 지금 화면에 열려 있는 학생이 답장 생성 중일 때만 잠근다.
        → 시로코 답장을 기다리는 동안에도 호시노 대화로 넘어가면 입력이 가능하다."""
        if self.window is None:
            return
        key = getattr(self.window, "selected_key", None)
        locked = key is not None and self.state.is_generating(key)
        self.window.set_input_enabled(not locked)

    def _reap_stalled_states(self):
        """혹시 end() 가 누락돼 학생이 영영 GENERATING 으로 굳었으면 자동 해제(안전망)."""
        freed = self.state.reap_stalled(self.GEMINI_TIMEOUT_MS / 1000 + 15)
        if freed:
            print("[모모톡] 상태 스톨 자동 해제 →", freed)
            self._sync_input_lock()

    def _update_presence_dots(self):
        """학생소개 탭의 초록/회색/빨강 상태점을 최신 availability_status 로 갱신.
        Gemini 호출 없는 로컬 계산이라 부담 없이 자주 돌린다."""
        if self.window is None:
            return
        now = datetime.datetime.now()
        for key in self._activity_keys:
            persona = persona_loader.load_persona(key)
            if persona is None:
                continue
            status = persona_loader.availability_status(persona, now)
            self.window.set_presence(key, status)

    # ───────────────── 취침/부재중: 대기 저장 + 안내 표시 ─────────────────
    ABSENT_LABELS = {"sleep": "(취침중)", "busy": "(부재중)"}

    def _queue_pending(self, char_key, now, reason="sleep"):
        """학생이 취침/부재중일 때 온 톡: API 호출 없이 대기함에 저장하고 상태별 안내만 띄운다.
        reason: 'sleep'(취침중) 또는 'busy'(부재중, 일하는 중)."""
        last_text = ""
        conv = self.store.get(char_key, [])
        if conv and conv[-1][0] == "send":
            last_text = conv[-1][1]
        self.pending.setdefault(char_key, []).append(
            {"text": last_text, "at": now.isoformat(), "reason": reason}
        )
        self._deliver_absent_notice(char_key, reason)
        self._save_history()

    def _deliver_absent_notice(self, char_key, reason="sleep"):
        """'(취침중)' 또는 '(부재중)' 안내를 즉시(타이핑 표시 없이) 붙인다. API 실패 폴백과는 별개."""
        label = self.ABSENT_LABELS.get(reason, self.ABSENT_LABELS["sleep"])
        self.store.setdefault(char_key, []).append(
            ("absent", label, datetime.datetime.now().isoformat(), reason)
        )

        viewing = self._window_active() and getattr(self.window, "selected_key", None) == char_key
        window_open = self._window_active()
        if not viewing:
            self.unread[char_key] = self.unread.get(char_key, 0) + 1
            if not window_open:   # 대화창이 열려 있으면 플로팅 배지는 올리지 않는다
                self.icon.receive_message(1)
        if self.window is not None and self.window.isVisible():
            self.window.refresh()

    # ───────────── 기상 감지 → 밀린 톡 학생별로 순서대로 일괄 답장 ─────────────
    def _check_wakeups(self):
        """1분마다(및 시작 시 한 번) 지금 깨어있고 대기 메시지가 있는 학생을 찾아 순서대로 처리."""
        if self._wake_processing:
            return
        now = datetime.datetime.now()
        ready = []
        for key, msgs in self.pending.items():
            if not msgs:
                continue
            persona = persona_loader.load_persona(key)
            # 지금 다른 요청(실시간 답장 등)이 진행 중인 학생은 이번엔 건너뛴다(다음 체크 때 다시).
            # '완전히 가능한' 상태(취침도 부재중도 아님)여야 밀린 톡을 처리한다.
            if (persona is not None
                    and persona_loader.availability_status(persona, now) is None
                    and self.state.is_idle(key)):
                ready.append(key)
        if not ready:
            return
        self._wake_queue = ready
        self._process_next_wake()

    def _process_next_wake(self):
        if not self._wake_queue:
            self._wake_processing = False
            return
        self._wake_processing = True
        char_key = self._wake_queue.pop(0)
        msgs = self.pending.get(char_key, [])
        if not msgs:
            self._process_next_wake()
            return
        # 이 학생이 그새 다른 요청 중이 되었으면(예: 실시간 답장 시작) 이번엔 건너뛴다.
        # pending 은 건드리지 않으므로 다음 _check_wakeups(1분) 때 다시 처리된다.
        if not self.state.begin(char_key, "wake"):
            self._process_next_wake()
            return
        self.pending[char_key] = []
        persona_loader.mark_request_end(self.store.get(char_key, []))
        self._save_history()

        WorkerCls, api_key, model = self._provider_worker_args()
        if not api_key:
            self.on_message(char_key, ["(어, 미안. 이제 봤어. 근데 config.json에 키가 없어서 답장을 못 만들겠어.)"], reason="wake_error")
            QTimer.singleShot(1200, self._process_next_wake)
            return

        wake_reason = msgs[-1].get("reason", "sleep") if msgs else "sleep"
        wake_note = persona_loader.build_wake_note(msgs, reason=wake_reason)
        self._refresh_daily_events()
        event_note = ""
        ev = self._event_schedule.get(char_key)
        if ev is not None:
            persona = persona_loader.load_persona(char_key)
            event_note = persona_loader.build_event_note(
                ev["kind"], ev.get("extra"), persona=persona, already_sent=ev.get("sent", False)
            )

        system_prompt, contents = persona_loader.assemble(
            char_key, self.store.get(char_key, []), wake_note=wake_note, event_note=event_note
        )
        if system_prompt is None:
            self._process_next_wake()
            return

        worker = WorkerCls(
            char_key, api_key, model, system_prompt, contents
        )
        worker.done.connect(lambda k, m, w=worker: self._on_wake_reply(k, m, w))
        worker.failed.connect(lambda k, e, w=worker: self._on_wake_reply_failed(k, e, w))
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._workers.append(worker)
        worker.start()
        QTimer.singleShot(
            self.GEMINI_TIMEOUT_MS, lambda w=worker, k=char_key: self._check_wake_timeout(w, k)
        )

    def _on_wake_reply(self, char_key, messages, worker=None):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)
            return
        self.state.end(char_key)
        self.on_message(char_key, messages, reason="wake")
        self._poll_wake_continue()

    def _on_wake_reply_failed(self, char_key, error, worker=None):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)
            return
        print("[기상 답장 실패]", char_key, error)
        self.state.end(char_key)
        if error == "SAFETY_BLOCKED":
            self.on_message(char_key, ["(부적절한 내용이 감지되어 응답할 수 없어요.)"], reason="wake_blocked")
        else:
            self.on_message(char_key, ["지금은 답장하기 어려워요.", "잠시 후 다시 말 걸어줘요."], reason="wake_failed")
        self._poll_wake_continue()

    def _check_wake_timeout(self, worker, char_key):
        if worker not in self._workers:
            return
        print("[모모톡] 기상 답장 시간 초과 →", char_key)
        self._abandoned_workers.add(worker)
        self.state.end(char_key)
        print("[기상 답장 실패]", char_key, "시간 초과")
        self.on_message(char_key, ["지금은 답장하기 어려워요.", "잠시 후 다시 말 걸어줘요."], reason="wake_timeout")
        self._poll_wake_continue()

    def _poll_wake_continue(self):
        """지금 학생의 톡 전달(타이핑 간격 포함)이 다 끝난 뒤에야 다음 학생으로 넘어간다."""
        if self._delivering or self._msg_queue:
            QTimer.singleShot(400, self._poll_wake_continue)
        else:
            QTimer.singleShot(1200, self._process_next_wake)   # 학생 사이 텀

    # ───────── B안: 활동 전환 시 확률적으로 AI가 먼저 말을 건다 ─────────
    def _proactive_window_allows(self, char_key, now):
        """굴러가는 1시간 동안 이미 PROACTIVE_MAX_PER_HOUR 명이 다 찼거나,
        이 학생이 그 시간 안에 이미 한 번 보냈으면 이번엔 보내지 않는다(대상은 매번 달라야 함)."""
        cutoff = now - datetime.timedelta(hours=1)
        self._proactive_log = [(t, k) for (t, k) in self._proactive_log if t >= cutoff]
        senders = {k for _, k in self._proactive_log}
        if char_key in senders:
            return False
        if len(senders) >= self.PROACTIVE_MAX_PER_HOUR:
            return False
        return True

    def _draw_daily_proactive_quota(self):
        """오늘 하루 이 학생에게 보낼 선톡 총 개수(0~1)를 확률에 따라 뽑는다."""
        weights = self.PROACTIVE_DAILY_QUOTA_WEIGHTS
        return random.choices(list(weights.keys()), weights=list(weights.values()))[0]

    def _ensure_daily_eligible_pool(self):
        """오늘 선톡 자격이 있는 학생 4~5명을 하루에 한 번만 뽑아둔다(날짜 바뀌면 다시 뽑음)."""
        today = datetime.date.today()
        if self._proactive_eligible_day == today:
            return
        self._proactive_eligible_day = today
        size = min(random.choice(self.PROACTIVE_DAILY_ELIGIBLE_SIZES), len(self._activity_keys))
        self._proactive_eligible_today = set(random.sample(sorted(self._activity_keys), size))
        print("[모모톡] 오늘의 선톡 자격 학생(%d명):" % size, sorted(self._proactive_eligible_today))

    # ── 선톡 쿼터 저장/복원 ──
    # 예전엔 쿼터가 메모리에만 있어서, 앱을 껐다 켤 때마다 '오늘 몇 개 보냈는지'가 0으로
    # 리셋되고 쿼터도 새로 뽑혔다. 하루에 세 번 재시작하면 학생당 최대 6개까지 올 수 있어
    # 하루 총량 제한이 사실상 무의미했다. 그래서 날짜와 함께 파일로 남긴다.
    def _load_proactive_state(self):
        today = datetime.date.today()
        try:
            with open(self.PROACTIVE_STATE_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return   # 파일이 없거나 깨졌으면 그냥 새로 시작(정상 동작)
        if data.get("date") != today.isoformat():
            return   # 어제 것이면 버리고 오늘 새로 뽑게 둔다
        for key, n in (data.get("quota") or {}).items():
            self._proactive_quota_day[key] = today
            self._proactive_quota[key] = int(n)
        for key, n in (data.get("sent") or {}).items():
            self._proactive_sent_count[key] = int(n)
        if self._proactive_quota:
            print("[모모톡] 오늘의 선톡 쿼터를 이어받았습니다:",
                  {k: "%d/%d" % (self._proactive_sent_count.get(k, 0), v)
                   for k, v in sorted(self._proactive_quota.items())})

    def _save_proactive_state(self):
        today = datetime.date.today()
        payload = {
            "date": today.isoformat(),
            "quota": {k: v for k, v in self._proactive_quota.items()
                      if self._proactive_quota_day.get(k) == today},
            "sent": dict(self._proactive_sent_count),
        }
        try:
            with open(self.PROACTIVE_STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print("[모모톡] 선톡 쿼터 저장 실패:", repr(e))

    def _check_activity_transitions(self):
        today = datetime.date.today()
        self._ensure_daily_eligible_pool()
        for key in self._activity_keys:
            # 기념일 대상이어도 평소 잡담 선톡(B안)을 그대로 돌린다 — 기념일 톡은 그 위에
            # '한 번 더' 얹히는 보너스 발화 기회다(원래 쿼터가 0이면 오늘은 1, 1이면 2).
            persona = persona_loader.load_persona(key)
            if persona is None:
                continue
            now = datetime.datetime.now()

            # 이 학생이 '오늘' 처음으로 깨어있는 게 확인된 시점에 하루 쿼터를 한 번만 뽑는다
            # (자는 동안엔 뽑지 않음 → 결과적으로 기상 시점에 추첨하는 것과 동일한 효과).
            if (self._proactive_quota_day.get(key) != today
                    and persona_loader.availability_status(persona, now) is None):
                self._proactive_quota_day[key] = today
                if key in self._proactive_eligible_today:
                    self._proactive_quota[key] = self._draw_daily_proactive_quota()
                else:
                    self._proactive_quota[key] = 0   # 오늘 선톡 자격 명단에 없음
                self._proactive_sent_count[key] = 0
                print("[모모톡] %s 오늘의 선톡 쿼터:" % key, self._proactive_quota[key])
                self._save_proactive_state()

            slot = persona_loader.current_activity(persona, now)
            if slot[0] is None:
                continue

            prev = self._last_activity_slot.get(key)
            self._last_activity_slot[key] = slot
            if prev is None or prev == slot:
                continue   # 첫 기준점이거나 아직 같은 활동 구간 → 발신 안 함

            # 활동이 막 바뀐 순간 발견. 여기서 바로 보내지 않고, 정각에 여러 학생이
            # 한꺼번에 몰리는 걸 피하기 위해 15~45분 사이 랜덤한 시점으로 미뤄서 시도한다.
            # (조건 재확인은 그 예약된 시각에 전부 다시 함 — 아래 _attempt_delayed_proactive)
            delay_sec = random.uniform(self.PROACTIVE_DELAY_MIN_SEC, self.PROACTIVE_DELAY_MAX_SEC)
            QTimer.singleShot(
                int(delay_sec * 1000),
                lambda k=key, s=slot: self._attempt_delayed_proactive(k, s)
            )

    def _attempt_delayed_proactive(self, key, slot):
        """_check_activity_transitions 에서 예약해둔 지연 선톡 시도.
        15~45분이나 지난 뒤라 상황이 달라졌을 수 있으니, 보내도 되는지 조건을 전부 다시 확인한다."""
        persona = persona_loader.load_persona(key)
        if persona is None:
            return
        now = datetime.datetime.now()
        # 예약해둔 그 활동 구간이 지금도 유효한지(그 사이 다음 구간으로 넘어가지 않았는지) 확인.
        # 넘어갔다면 이제 와서 그 얘기를 하면 어색하므로 이번 선톡은 조용히 포기한다.
        current_slot = persona_loader.current_activity(persona, now)
        if current_slot != slot:
            return
        # 활동이 바뀌는 순간 발견. 이런저런 이유로 지금은 선톡을 보내면 안 되는 경우들 거르기.
        # 취침중이든 부재중(W)이든 지금은 응답 불가 상태이므로 선톡도 쉰다.
        if persona_loader.availability_status(persona, now) is not None:
            return
        # 이 학생이 지금 다른 요청(실시간 답장/기상/기념일/이전 선톡) 중이면 건너뜀.
        # (다른 학생이 바쁜 것과는 무관 — 학생별 상태이므로.)
        if not self.state.is_idle(key):
            return
        last_spoken = self._last_spoken.get(key)
        if last_spoken is not None and (time.time() - last_spoken) < self.PROACTIVE_COOLDOWN_SEC:
            return   # 방금 무슨 톡이든(실시간 답장/기상 답장 등) 받은 학생은 잠깐 쉼
        if not self._proactive_window_allows(key, now):
            return
        if self._proactive_sent_count.get(key, 0) >= self._proactive_quota.get(key, 0):
            return   # 오늘 쿼터를 이미 다 썼음

        self._send_proactive(key, slot[1], now)

    def _send_proactive(self, char_key, activity_desc, now, debug=False):
        WorkerCls, api_key, model = self._provider_worker_args()
        if not api_key:
            return   # 선톡은 조용히 스킵(키 없다고 안내문까지 띄울 필요는 없음)

        persona = persona_loader.load_persona(char_key)
        schedule_context = persona_loader.recent_schedule_context(persona, now, hours=12) if persona else ""
        proactive_note = persona_loader.build_proactive_note(activity_desc, schedule_context, persona=persona)
        # 선톡은 대화 원문(build_history)을 넘기지 않는다 — 73분 전 실시간답장 문구를
        # 그대로 재활용해 반복하는 사고가 실제로 있었음(라이브 확인됨). 애정도/기억은
        # chat_history.json 파일엔 그대로 남으니, 다음 실시간 답장 때는 정상적으로 다시 쓰인다.
        # 선톡은 이제 recent_schedule_context(스케줄 사실)만으로 판단하므로, 구조적으로
        # 과거 대화 문구를 재사용할 수 있는 재료 자체가 없다.
        system_prompt, contents = persona_loader.assemble(
            char_key, [], now=now, proactive_note=proactive_note
        )
        if system_prompt is None:
            return

        if not self.state.begin(char_key, "proactive"):
            return   # 그새 다른 요청이 시작됐으면 이번 선톡은 포기(중복 방지)
        worker = WorkerCls(
            char_key, api_key, model, system_prompt, contents
        )
        worker.done.connect(lambda k, m, w=worker: self._on_proactive_reply(k, m, w, debug=debug))
        worker.failed.connect(lambda k, e, w=worker: self._on_proactive_failed(k, e, w))
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._workers.append(worker)
        worker.start()
        QTimer.singleShot(
            self.GEMINI_TIMEOUT_MS, lambda w=worker, k=char_key: self._check_proactive_timeout(w, k)
        )

    def _on_proactive_reply(self, char_key, messages, worker=None, debug=False):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)
            return
        self.state.end(char_key)
        self._proactive_log.append((datetime.datetime.now(), char_key))
        if not debug:
            self._proactive_sent_count[char_key] = self._proactive_sent_count.get(char_key, 0) + 1
            self._save_proactive_state()   # 재시작해도 오늘 보낸 개수가 유지되도록 즉시 기록
        self.on_message(char_key, messages, reason="proactive_debug" if debug else "proactive")

    def _on_proactive_failed(self, char_key, error, worker=None):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)
            return
        print("[선톡 실패]", char_key, error)
        self.state.end(char_key)
        # 선톡은 실패해도 사용자에게 폴백 문구를 띄우지 않는다(원래 없던 톡이니 조용히 스킵).

    def _check_proactive_timeout(self, worker, char_key):
        # 타임아웃 시 busy 를 꼭 풀어줘야 한다. 안 풀면 그 학생은 이후 선톡/실시간 답장 모두
        # 영영 막혀버린다(on_user_message 가 proactive_busy 를 보고 계속 양보만 하게 됨).
        if worker not in self._workers:
            return
        print("[모모톡] 선톡 시간 초과 →", char_key)
        self._abandoned_workers.add(worker)
        print("[선톡 실패]", char_key, "시간 초과")
        self.state.end(char_key)

    # ───────── 기념일(학생 생일 / 선생님 생일 / 세계 기념일) ─────────
    def _refresh_daily_events(self):
        """날짜가 바뀌면 오늘 누가 기념일 대상인지, 각자 몇 시에 보낼지 다시 뽑는다."""
        today = datetime.date.today()
        if self._event_day == today:
            return
        self._event_day = today
        self._event_schedule = {}
        self._event_participants_today = set()
        self._event_cancelled = set()

        anniversaries = anniversary_loader.load()
        is_user_bday = anniversary_loader.is_user_birthday_today(anniversaries)
        holiday_name = anniversary_loader.todays_world_holiday(anniversaries)

        for c in self.characters:
            key = c["key"]
            persona = persona_loader.load_persona(key)
            if persona is None:
                continue
            if persona_loader.is_persona_birthday(persona):
                kind, extra = "own_birthday", None
            elif is_user_bday:
                kind, extra = "teacher_birthday", None
            elif holiday_name:
                kind, extra = "world_holiday", holiday_name
            else:
                continue

            self._event_participants_today.add(key)
            if kind == "own_birthday":
                # 자기 생일은 선제적으로 선톡하지 않는다(실시간 답장에서만 다룸) —
                # 그래도 [오늘의 특별한 날] 사실은 필요하니 스케줄엔 등록해둔다(발송 시각은 의미 없음).
                self._event_schedule[key] = {
                    "kind": kind, "extra": extra, "at": None, "sent": True, "retry_count": 0,
                }
                continue
            # 공식/단체 일정 중이거나 취침 직전, 23:00 이후는 피해서 발송 시각을 고른다
            # (일정에 신경 써야 할 시간엔 선생님보다 그 일정이 우선이라는 설정).
            at = persona_loader.pick_event_send_datetime(persona, today)
            if at is not None:
                self._event_schedule[key] = {
                    "kind": kind, "extra": extra, "at": at, "sent": False, "retry_count": 0,
                }

        if self._event_participants_today:
            print("[모모톡] 오늘의 기념일 대상:", sorted(self._event_participants_today))

    def _check_daily_events(self):
        self._refresh_daily_events()
        now = datetime.datetime.now()
        for key, ev in list(self._event_schedule.items()):
            if ev["sent"] or key in self._event_cancelled:
                continue
            if now < ev["at"]:
                continue
            persona = persona_loader.load_persona(key)
            if persona is None or persona_loader.availability_status(persona, now) is not None:
                continue   # 아직 취침/부재중이면 다음에 가능해질 때 다시 시도
            if not self.state.is_idle(key):
                continue   # 이 학생이 지금 다른 요청 중이면 다음 체크 때 다시
            self._send_event_message(key, ev)

    def _send_event_message(self, char_key, ev):
        now = datetime.datetime.now()
        today = now.date().isoformat()
        # 기존 기록을 사용해 재시작 뒤에도 같은 날 기념일 톡을 다시 생성하지 않는다.
        if any(row[0] == "recv" and len(row) > 3 and row[3] == "event"
               and str(row[2]).startswith(today) for row in self.store.get(char_key, [])):
            ev["sent"] = True
            return
        WorkerCls, api_key, model = self._provider_worker_args()
        if not api_key:
            ev["sent"] = True
            return

        persona = persona_loader.load_persona(char_key)
        note = persona_loader.build_event_note(
            ev["kind"], ev.get("extra"), persona=persona, already_sent=ev.get("sent", False)
        )
        proactive_note = (
            "[기념일 선톡] 선생님이 새 메시지를 보낸 상황이 아니다. 오늘의 기념일을 계기로 네가 먼저 연락한다."
            " 예전 질문에 다시 답하거나 답장받았다고 감사하지 않는다. 현재 시각·활동에 맞는 새 인사나 화제를 꺼낸다."
        )
        # 일반 선톡과 같이 과거 대사를 현재 요청으로 재생하지 않는다. 실제 답장 경로는 기록을 유지한다.
        system_prompt, contents = persona_loader.assemble(
            char_key, [], now=now, event_note=note, proactive_note=proactive_note
        )
        if system_prompt is None:
            ev["sent"] = True
            return

        if not self.state.begin(char_key, "event"):
            return   # 그새 다른 요청이 시작됐으면 sent 표시하지 말고 다음 체크 때 다시 시도
        ev["sent"] = True   # begin 성공 후에만 표시(재시도로 인한 중복 발송 방지)
        worker = WorkerCls(
            char_key, api_key, model, system_prompt, contents
        )
        worker.done.connect(lambda k, m, w=worker: self._on_event_reply(k, m, w))
        worker.failed.connect(lambda k, e, w=worker: self._on_event_failed(k, e, w))
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._workers.append(worker)
        worker.start()
        QTimer.singleShot(
            self.GEMINI_TIMEOUT_MS, lambda w=worker, k=char_key: self._check_event_timeout(w, k)
        )

    def _on_event_reply(self, char_key, messages, worker=None):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)
            return
        self.state.end(char_key)
        self.on_message(char_key, messages, reason="event")

    def _on_event_failed(self, char_key, error, worker=None):
        if worker is not None and worker in self._abandoned_workers:
            self._abandoned_workers.discard(worker)
            return
        print("[기념일 메시지 실패]", char_key, error)
        self.state.end(char_key)
        if error != "REGISTER_CORRECTION_FAILED":
            self._retry_event_if_possible(char_key)

    def _check_event_timeout(self, worker, char_key):
        if worker not in self._workers:
            return
        print("[모모톡] 기념일 메시지 시간 초과 →", char_key)
        self._abandoned_workers.add(worker)
        print("[기념일 메시지 실패]", char_key, "시간 초과")
        self.state.end(char_key)
        self._retry_event_if_possible(char_key)

    def _retry_event_if_possible(self, char_key):
        """기념일 메시지 발송 실패/타임아웃 시, 조건을 지켜서 나중에 다시 시도한다.
        own_birthday는애초에 예약 발송 자체를 안 하므로 대상이 아니다."""
        ev = self._event_schedule.get(char_key)
        if ev is None or ev["kind"] == "own_birthday" or ev.get("sent") is not True:
            return
        ev["retry_count"] = ev.get("retry_count", 0) + 1
        if ev["retry_count"] > self.EVENT_MAX_RETRIES:
            print("[기념일] 재시도 한도(%d회) 초과, 오늘은 포기 →" % self.EVENT_MAX_RETRIES, char_key)
            return
        persona = persona_loader.load_persona(char_key)
        if persona is None:
            return
        retry_after = datetime.datetime.now() + datetime.timedelta(minutes=self.EVENT_RETRY_DELAY_MIN)
        next_at = persona_loader.next_allowed_event_datetime(persona, datetime.date.today(), retry_after)
        if next_at is None:
            print("[기념일] 오늘 남은 발송 허용 시간대 없음, 포기 →", char_key)
            return
        ev["at"] = next_at
        ev["sent"] = False
        print("[기념일] 재시도 예약 →", char_key, next_at.strftime("%H:%M"),
              "(%d/%d회)" % (ev["retry_count"], self.EVENT_MAX_RETRIES))

    def _provider_worker_args(self):
        """config.json의 "provider"(gemini/openai)에 맞는 (워커 클래스, api_key, model)을 돌려준다.
        OpenAIWorker는 GeminiWorker와 신호(done/failed)가 동일해서 호출부는 이 셋만 바꿔 쓰면 됨."""
        if self.config.get("provider") == "openai":
            return OpenAIWorker, self.config.get("openai_api_key", "").strip(), self.config.get("openai_model", "")
        return GeminiWorker, self.config.get("gemini_api_key", "").strip(), self.config.get("model", "")

    # ───────────────── 채팅창 열기 ─────────────────
    def open_chat(self, origin=None, char_key=None):
        self.icon.mark_as_read()

        if self.window is None:
            self._refresh_daily_events()   # 오늘 생일 대상이 아직 계산 안 됐으면 지금 해둠
            birthday_keys = {
                k for k, ev in self._event_schedule.items() if ev["kind"] == "own_birthday"
            }
            self.window = ChatWindow(self.characters, self.store, self.unread, birthday_keys)
            self.window.message_sent.connect(self.on_user_message)
            # 학생 전환 시 입력창 잠금을 새 학생 상태에 맞춰 갱신
            self.window.selection_changed.connect(lambda k: self._sync_input_lock())
            self.window.typing_changed.connect(self._on_typing_activity)
            self.window.window_hidden.connect(self._sync_icon_badge)
            self.window.minimize_requested.connect(self._animate_minimize)
            self.window.close_requested.connect(self._animate_close)
            # 작업표시줄 아이콘을 눌러 복원했을 때도(플로팅 아이콘 복원과 동일하게)
            # 축소됐던 자리에서 자라나는 트랜지션이 붙도록.
            self.window.restore_requested.connect(self._animate_restore)
            self._update_presence_dots()   # 창 만들자마자 상태점 첫 반영(30초 타이머 기다리지 않게)

        win = self.window
        if char_key is not None:
            win._select(char_key)
        if win.selected_key is not None:
            self.unread[win.selected_key] = 0    # 보고 있는 학생은 읽음
        win.refresh()
        self._sync_input_lock()                  # 열 때 현재 학생 상태에 맞춰 입력창 잠금 동기화
        self._update_tray_tooltip()
        if win.isVisible():
            if win.isMinimized():
                # showNormal() 이 상태전환을 일으키면 win 의 changeEvent 가
                # restore_requested 를 쏴서 _animate_restore 가 실행됨(작업표시줄
                # 아이콘 클릭으로 복원할 때와 같은 경로).
                win.showNormal()
            else:
                win.raise_()
                win.activateWindow()
            return

        sfx.play("momotalk")
        screen = QApplication.primaryScreen().availableGeometry()
        w = min(theme.CHAT_W, screen.width() - 40)
        h = min(theme.CHAT_H, screen.height() - 40)

        icon_center = self.icon.frameGeometry().center()
        # 더블클릭한 좌표를 확대 기준점으로 사용 (없으면 아이콘 중심)
        if origin is None:
            origin = icon_center

        on_left = icon_center.x() < screen.center().x()
        margin = 24
        x = screen.left() + margin if on_left else screen.right() - w - margin
        y = int(screen.center().y() - h / 2)
        y = max(screen.top() + margin, min(y, screen.bottom() - h - margin))
        final = QRect(x, y, w, h)

        # 최종 중앙을 기준으로 작게 시작 → 확대 (슬라이드 없이 zoom)
        sw, sh = int(w * 0.62), int(h * 0.62)
        cx, cy = final.center().x(), final.center().y()
        start = QRect(int(cx - sw / 2), int(cy - sh / 2), sw, sh)
        win.setGeometry(start)
        win.setWindowOpacity(0.0)
        win.show()
        win.raise_()
        win.activateWindow()
        self._animate_open(win, start, final)

    def _animate_open(self, win, start, final):
        win.suspend_mask()   # 애니메이션 중 매 프레임 마스크 재계산 끔(잔상 방지)
        geo = QPropertyAnimation(win, b"geometry")
        geo.setDuration(300)
        geo.setStartValue(start)
        geo.setEndValue(final)
        curve = QEasingCurve(QEasingCurve.OutBack)   # 살짝 튀어나왔다 안착(back out)
        curve.setOvershoot(1.4)
        geo.setEasingCurve(curve)

        fade = QPropertyAnimation(win, b"windowOpacity")
        fade.setDuration(160)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.OutCubic)

        group = QParallelAnimationGroup()
        group.addAnimation(geo)
        group.addAnimation(fade)
        group.finished.connect(win.resume_mask)
        group.start()
        self._open_anim = group

    def _animate_minimize(self):
        """'−' 클릭: 화면 하단(작업표시줄 방향)으로 줄어들며 사라진 뒤 진짜 OS 최소화.
        showMinimized() 를 써서 작업표시줄에 아이콘으로 남는다(hide() 아님).
        복원(플로팅 아이콘 더블클릭 / 작업표시줄 아이콘 클릭 둘 다)은 _animate_restore 가
        여기서 기억해 둔 target/원래 좌표를 그대로 역재생한다.
        목표 좌표는 _taskbar_center() (실제 작업표시줄 중앙, ctypes) — 못 구하면 화면 우하단 근사."""
        win = self.window
        if win is None or not win.isVisible():
            return
        start = win.geometry()
        screen = QApplication.primaryScreen().availableGeometry()
        sw, sh = int(start.width() * 0.1), int(start.height() * 0.1)
        center = _taskbar_center() or (screen.right() - 40, screen.bottom())
        target = QRect(center[0] - sw // 2, center[1] - sh // 2, sw, sh)
        self._pre_minimize_geo = start
        self._minimize_target = target

        def finish():
            win.showMinimized()

        self._run_collapse_anim(win, target, finish)

    def _animate_close(self):
        """'✕' 클릭: 열릴 때(_animate_open)의 역재생 — 창 자기 중심으로 모이며 꺼짐."""
        win = self.window
        if win is None or not win.isVisible():
            return
        sfx.play("off")
        current = win.geometry()
        cx, cy = current.center().x(), current.center().y()
        sw, sh = int(current.width() * 0.62), int(current.height() * 0.62)
        target = QRect(cx - sw // 2, cy - sh // 2, sw, sh)

        def finish():
            win.hide()
            win.setWindowOpacity(1.0)   # 다음에 다시 보일 때 투명하지 않게 복구
            win.resume_mask()

        self._run_collapse_anim(win, target, finish)

    def _animate_restore(self):
        """최소화 해제(플로팅 아이콘 더블클릭이든 작업표시줄 아이콘 클릭이든)를
        _animate_minimize 가 줄여놨던 자리에서 원래 자리로 자라나는 트랜지션으로 보여준다.
        win.showNormal() 이 이미 실행돼 창이 막 보이려는 시점에 changeEvent 가 이걸 부르므로,
        아직 화면에 실제로 그려지기 전에 작은 크기/투명으로 스냅해서 그 상태부터 키운다."""
        win = self.window
        if win is None or self._minimize_target is None:
            return
        start = self._minimize_target
        final = self._pre_minimize_geo
        self._minimize_target = None
        self._pre_minimize_geo = None

        win.suspend_mask()
        win.setGeometry(start)
        win.setWindowOpacity(0.0)

        geo = QPropertyAnimation(win, b"geometry")
        geo.setDuration(300)
        geo.setStartValue(start)
        geo.setEndValue(final)
        curve = QEasingCurve(QEasingCurve.OutBack)
        curve.setOvershoot(1.4)
        geo.setEasingCurve(curve)

        fade = QPropertyAnimation(win, b"windowOpacity")
        fade.setDuration(160)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.OutCubic)

        def finish():
            win.resume_mask()
            win.raise_()
            win.activateWindow()

        group = QParallelAnimationGroup()
        group.addAnimation(geo)
        group.addAnimation(fade)
        group.finished.connect(finish)
        group.start()
        self._open_anim = group

    def _run_collapse_anim(self, win, target, on_finished):
        win.suspend_mask()   # 애니메이션 중 매 프레임 마스크 재계산 끔(잔상 방지)
        geo = QPropertyAnimation(win, b"geometry")
        geo.setDuration(220)
        geo.setStartValue(win.geometry())
        geo.setEndValue(target)
        geo.setEasingCurve(QEasingCurve.InCubic)

        fade = QPropertyAnimation(win, b"windowOpacity")
        fade.setDuration(220)
        fade.setStartValue(win.windowOpacity())
        fade.setEndValue(0.0)
        fade.setEasingCurve(QEasingCurve.InCubic)

        group = QParallelAnimationGroup()
        group.addAnimation(geo)
        group.addAnimation(fade)
        group.finished.connect(on_finished)
        group.start()
        self._close_anim = group


def _setup_logging():
    """pythonw로 실행되면(예: '새로고침' 재시작) 콘솔이 아예 없어서 print 가 어디에도
    안 남는다 — 그래서 표준출력/에러를 파일로 돌려 항상 momotalk.log 에서 확인 가능하게 한다.
    실행할 때마다 새로 덮어써서 항상 '가장 최근 실행' 로그만 남는다."""
    log_path = os.path.join(get_base_dir(), "momotalk.log")
    try:
        log_file = open(log_path, "w", encoding="utf-8", buffering=1)
        sys.stdout = log_file
        sys.stderr = log_file
    except Exception:
        pass   # 로그 파일을 못 열어도 앱 자체는 계속 동작해야 함


def _install_crash_logger():
    """PyQt5는 슬롯(메뉴 클릭 등) 안에서 터진 예외를 sys.excepthook 으로 넘긴 뒤 앱을 그대로
    죽여버린다 — 이때 로그 파일이 line-buffered라도 그 즉시 flush 안 하면 죽는 속도가 더 빨라서
    트레이스백이 파일에 안 남고 사라지는 경우가 있었다(원인 불명 침묵 종료). 여기서 확실히
    flush까지 해서 다음에 또 이런 일이 생기면 momotalk.log 에 무조건 남게 한다."""
    import traceback

    def _hook(exc_type, exc_value, exc_tb):
        traceback.print_exception(exc_type, exc_value, exc_tb)
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass

    sys.excepthook = _hook


def main():
    _setup_logging()
    _install_crash_logger()
    import platform
    from PyQt5.QtCore import QT_VERSION_STR

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    # [UX] 작업표시줄에 '파이썬'이 아니라 모모톡으로 뜨게 하기.
    # Windows는 taskbar 항목을 실행파일(python.exe) 기준으로 묶기 때문에,
    # AppUserModelID를 직접 지정해줘야 별도의 앱으로 인식하고 아이콘도 따로 표시한다.
    if platform.system() == "Windows":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("momotalk.widget")
        except Exception as e:
            print("[모모톡] 작업표시줄 아이콘 설정 실패(무시 가능):", e)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("모모톡")
    _icon_path = os.path.join(get_base_dir(), "assets", "momotalk.png")
    if os.path.exists(_icon_path):
        from PyQt5.QtGui import QIcon
        app.setWindowIcon(QIcon(_icon_path))

    # 앱 전용 폰트 로드 후 전체 기본 폰트로 지정
    from PyQt5.QtGui import QFont
    family = load_app_font()
    app.setFont(QFont(family))

    print("[모모톡] 시작합니다... (Python %s / Qt %s)"
          % (platform.python_version(), QT_VERSION_STR))
    try:
        # ★ 중요: 반드시 변수에 담아둔다.
        #   담지 않으면 객체가 곧바로 가비지 컬렉션되어 아이콘 창이 사라진다.
        controller = MomoApp()
    except Exception:
        import traceback
        print("[모모톡] !! 시작 중 오류가 발생했습니다 !!")
        traceback.print_exc()
        input("Enter 키를 누르면 종료합니다...")
        return

    app.aboutToQuit.connect(controller._save_history)   # 종료 시 대화 저장
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

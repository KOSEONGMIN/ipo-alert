# 이 코드가 보여주는 것: (1) fcntl 파일 락으로 멀티프로세스 환경에서 스케줄러
# 단일 실행을 보장하는 패턴, (2) "크롤링 완료를 기다렸다가 목표 시각과 완료 시각 중
# 늦은 쪽에 알림을 발송"하는 마감일 알림 타이밍 패턴.
#
# 배경: uvicorn reload 워커·재시작 겹침으로 스케줄러가 프로세스마다 떠서
# 같은 알림이 2~3번 발송되던 문제를 이 락으로 해결했다.
# 구체적 cron 시각과 추천 판단 기준은 [비공개] 처리했다.
import os
import time
import fcntl
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

# 달력 판정(마감일 여부 등)은 서버가 어느 시간대에 떠 있든 KST 고정.
# 타임스탬프 저장은 UTC — 저장과 판정의 시간대를 분리하는 것이 핵심이다.
KST = ZoneInfo("Asia/Seoul")

LOCK_PATH = "/tmp/ipo_scheduler.lock"


def final_crawl_and_notify():
    """
    청약 마감일 최종 처리.
    1) 마지막 경쟁률 크롤링을 실행하고 완료될 때까지 대기 (내부 HTTP 호출 = 블로킹)
    2) 크롤링이 목표 시각 이전에 끝나면 목표 시각까지 대기 후 발송,
       늦게 끝나면 완료 즉시 발송
    → 항상 '가장 최신 데이터'로, 마감에 최대한 가깝게 알림을 보낸다.
    """
    run_final_competition_crawl()  # [비공개: 수집 상세]

    now = datetime.now(KST)
    notify_floor = now.replace(
        # [비공개: 알림 목표 시각] — 청약 마감 몇 분 전으로 설정
        second=0, microsecond=0,
    )
    if now < notify_floor:
        wait_seconds = (notify_floor - now).total_seconds()
        print(f"⏳ Crawl finished early. Waiting {int(wait_seconds)}s for the freshest notification...")
        time.sleep(wait_seconds)

    send_recommendation_notification()  # [비공개: 최적 증권사 선정·알림 구성 로직]


def start_scheduler():
    pid = os.getpid()

    # 0. 중복 실행 방지 (배타적 파일 락)
    #    - 락을 잡은 첫 프로세스만 스케줄러를 등록한다.
    #    - 프로세스가 죽으면 OS가 락을 자동 해제하므로 정리 코드가 필요 없다.
    #    - lock_file 핸들은 프로세스 수명 동안 열려 있어야 하므로 지역변수로 두지 않는다.
    try:
        lock_file = open(LOCK_PATH, "w")
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(f"[PID:{pid}] 🔒 Scheduler lock acquired. Starting...")
    except (IOError, OSError):
        print(f"[PID:{pid}] ⚠️  Scheduler already running in another process. Skipping.")
        return

    scheduler = BackgroundScheduler()

    # 1. 일일 배치: 전체 목록 갱신 (새벽) / 오래된 데이터 정리
    scheduler.add_job(
        daily_ipo_list_refresh,
        CronTrigger(hour=2, minute=0, timezone="Asia/Seoul"),
        id="daily_ipo_list_refresh",
    )
    scheduler.add_job(
        cleanup_old_data,
        CronTrigger(hour=4, minute=0, timezone="Asia/Seoul"),
        id="daily_cleanup",
    )

    # 2. 장중 추적: 청약 진행 중인 종목만 정시 단위 경쟁률 갱신
    scheduler.add_job(
        realtime_competition_update,
        CronTrigger(day_of_week="mon-fri", hour="9-16", minute="0", timezone="Asia/Seoul"),
        id="hourly_competition_update",
    )

    # 3. 마감일 집중: 마감 임박 시간대에 분 단위로 수집 간격을 좁힌다.
    #    정시 잡과 겹치는 슬롯, 최종 크롤링이 담당하는 슬롯은 제외해 중복 수집을 막는다.
    #    [비공개: 집중 수집 시간대·간격]

    # 4. 마감일 최종 크롤링 + 추천 알림
    #    [비공개: 트리거 시각] — final_crawl_and_notify 참고
    scheduler.add_job(
        final_crawl_and_notify,
        CronTrigger(day_of_week="mon-fri", timezone="Asia/Seoul"),  # [비공개: hour/minute]
        id="final_crawl_and_notify",
    )

    scheduler.start()
    print("✅ Scheduler started (single-instance guaranteed by file lock)")
